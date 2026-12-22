"""Tornado request handlers (ported from the Flask routes in app.py)."""
import functools
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from markupsafe import Markup
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from tornado.ioloop import IOLoop
from tornado.web import RequestHandler

import settings
from grading import (GROUPS, apply_plan, assign_positions, attach_highest, build_exam_history, class_has_groups,
                     group_label, group_regex, make_row, normalize_group, result_parts, student_plan, student_takes,
                     subject_components, subject_in_group)
from security import DUMMY_HASH, hash_password, verify_password
from security import password_problems as _password_problems


def password_problems(password):
    """Web-facing (Bengali) version of security.password_problems."""
    return ([f"পাসওয়ার্ড কমপক্ষে {6} অক্ষরের হতে হবে।"] if _password_problems(password) else [])

SESSION_COOKIE = "ems_session"
FLASH_COOKIE = "ems_flash"

HOME_BY_ROLE = {"student": "/student/portal", "teacher": "/marks-entry", "admin": "/admin/students"}
LOGIN_BY_ROLE = {"student": "/student/login", "teacher": "/teacher/login", "admin": "/admin/login"}
COLLECTION_BY_ROLE = {"student": "students", "teacher": "teachers", "admin": "admins"}
ID_FIELD_BY_ROLE = {"student": "student_id", "teacher": "teacher_id", "admin": "username"}

PRIORITIES = ("Normal", "Medium", "High")


def utcnow():
    return datetime.now(timezone.utc)


try:
    from zoneinfo import ZoneInfo
    LOCAL_TZ = ZoneInfo(settings.TIMEZONE)
except Exception:                                   # tz database missing -> Bangladesh time
    LOCAL_TZ = timezone(timedelta(hours=6))


def as_utc(dt):
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def fmt_local(dt):
    return as_utc(dt).astimezone(LOCAL_TZ).strftime("%d-%m-%Y %I:%M %p")


def parse_local(text):
    """'2026-10-12T15:30' (as typed in the school's time zone) -> aware UTC datetime, or None."""
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    except ValueError:
        return None


def publication_state(pub, now=None):
    """Is this exam's result visible to students for a class?  No record = visible (old behaviour)."""
    now = now or utcnow()
    if not pub or pub.get("mode") == "now":
        return {"mode": "now", "published": True, "text": "প্রকাশিত", "student_text": "", "at": ""}
    if pub["mode"] == "hold":
        return {"mode": "hold", "published": False, "at": "",
                "text": "প্রকাশ বন্ধ আছে — শিক্ষার্থীরা দেখতে পাচ্ছে না",
                "student_text": "এই পরীক্ষার ফলাফল এখনো প্রকাশ করা হয়নি।"}
    at = as_utc(pub["publish_at"])
    at_input = at.astimezone(LOCAL_TZ).strftime("%Y-%m-%dT%H:%M")
    if at <= now:
        return {"mode": "scheduled", "published": True, "at": at_input,
                "text": f"প্রকাশিত ({fmt_local(at)})", "student_text": ""}
    return {"mode": "scheduled", "published": False, "at": at_input,
            "text": f"{fmt_local(at)}-এ স্বয়ংক্রিয়ভাবে প্রকাশিত হবে",
            "student_text": f"এই পরীক্ষার ফলাফল {fmt_local(at)}-এ প্রকাশিত হবে।"}


def class_sort_key(name):
    return (0, int(name)) if str(name).isdigit() else (1, str(name))


def optional_map(class_map):
    """{class_name: [optional subject names]} - what the student edit panel offers."""
    return {c: [s["name"] for s in subs if s.get("is_optional")] for c, subs in class_map.items()}


def alt_map(class_map):
    """{class_name: {alt_group: [subject names]}} - the either/or sets (e.g. Biology OR Higher Maths)."""
    out = {}
    for c, subs in class_map.items():
        sets = {}
        for sub in subs:
            if sub.get("alt_group"):
                sets.setdefault(sub["alt_group"], []).append(sub["name"])
        out[c] = {k: v for k, v in sets.items() if len(v) > 1}
    return out


async def run_blocking(func, *args):
    """Run CPU-heavy work (password hashing) off the event loop."""
    return await IOLoop.current().run_in_executor(None, func, *args)


# ---------------------------------------------------------------------------
# Base handler: sessions, flash messages, Jinja2 rendering, role guards
# ---------------------------------------------------------------------------
class BaseHandler(RequestHandler):
    role = None
    user = None
    _flashes = None

    @property
    def db(self):
        return self.application.db

    # --- cookies -----------------------------------------------------------
    def _cookie_kwargs(self):
        return {"httponly": True, "samesite": "Lax", "secure": settings.COOKIE_SECURE}

    def start_session(self, role, uid):
        payload = json.dumps({"role": role, "uid": uid})
        self.set_secure_cookie(SESSION_COOKIE, payload, expires_days=None, **self._cookie_kwargs())

    def end_session(self):
        self.clear_cookie(SESSION_COOKIE)
        self.role = self.user = None

    def _read_session(self):
        raw = self.get_secure_cookie(SESSION_COOKIE, max_age_days=1)
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data["role"], data["uid"]
        except (ValueError, KeyError, TypeError):
            return None

    # --- flash messages ----------------------------------------------------
    def _load_flashes(self):
        if self._flashes is None:
            self._flashes = []
            raw = self.get_secure_cookie(FLASH_COOKIE, max_age_days=1)
            if raw:
                try:
                    self._flashes = [tuple(item) for item in json.loads(raw)]
                except (ValueError, TypeError):
                    pass
        return self._flashes

    def flash(self, message, category="info"):
        flashes = self._load_flashes()
        flashes.append((category, message))
        self.set_secure_cookie(FLASH_COOKIE, json.dumps(flashes), expires_days=None,
                               **self._cookie_kwargs())

    def _pop_flashes(self):
        flashes = list(self._load_flashes())
        if flashes:
            self.clear_cookie(FLASH_COOKIE)
            self._flashes = []
        return flashes

    # --- current user ------------------------------------------------------
    async def load_user(self):
        """Resolve the signed session cookie to a DB document (or None)."""
        session = self._read_session()
        if not session:
            return None
        role, uid = session
        if role not in COLLECTION_BY_ROLE:
            return None
        doc = await self.db[COLLECTION_BY_ROLE[role]].find_one({ID_FIELD_BY_ROLE[role]: uid})
        if not doc or (role == "student" and doc.get("status") != "Active") or (
                role == "teacher" and doc.get("is_active") is False):
            self.clear_cookie(SESSION_COOKIE)
            return None
        self.role, self.user = role, doc
        return doc

    # --- rendering ---------------------------------------------------------
    def render_page(self, template_name, **context):
        context.update(
            role=self.role,
            user=self.user,
            flashes=self._pop_flashes(),
            csrf=Markup(self.xsrf_form_html()),
            current_path=self.request.path,
            tz_name=settings.TIMEZONE,
            school={"name": settings.SCHOOL_NAME, "tagline": settings.SCHOOL_TAGLINE,
                    "address": settings.SCHOOL_ADDRESS, "eiin": settings.SCHOOL_EIIN},
        )
        template = self.application.jinja.get_template(template_name)
        self.set_header("Content-Type", "text/html; charset=UTF-8")
        self.finish(template.render(**context))

    # --- PDF export ----------------------------------------------------------
    async def render_or_pdf(self, template_name, filename, **context):
        """The page as HTML, or - with ?format=pdf - as a real PDF file (WeasyPrint)."""
        if self.get_query_argument("format", "") != "pdf":
            return self.render_page(template_name, **context)
        try:
            pdf = await run_blocking(self._build_pdf, template_name, context)
        except Exception as exc:        # ImportError, OSError (Pango missing), rendering errors ...
            logging.getLogger("ems.pdf").exception("PDF generation failed for %s", template_name)
            if isinstance(exc, (ImportError, OSError)):
                self.flash("পিডিএফ এক্সপোর্টের জন্য সার্ভারে WeasyPrint (ও Pango লাইব্রেরি) ইনস্টল নেই। "
                           "আপাতত প্রিন্ট বাটন ব্যবহার করুন।", "danger")
            else:
                self.flash("পিডিএফ তৈরি করা যায়নি। প্রিন্ট বাটন ব্যবহার করুন অথবা আবার চেষ্টা করুন।", "danger")
            args = {k: v[-1].decode() for k, v in self.request.query_arguments.items() if k != "format"}
            return self.redirect(self.request.path + ("?" + urlencode(args) if args else ""))
        self.set_header("Content-Type", "application/pdf")
        self.set_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.finish(pdf)

    def _build_pdf(self, template_name, context):
        """HTML -> PDF. Runs in a worker thread.

        Only files under /static are ever loaded: Google Fonts / CDN links are not fetched (a
        server without internet used to hang or fail here), so the PDF uses the Bengali fonts
        installed on the server, or any .ttf/.otf dropped into static/fonts/.
        """
        from urllib.parse import unquote, urlparse
        from weasyprint import HTML

        static_dir = os.path.join(settings.BASE_DIR, "static")
        font_dir = os.path.join(static_dir, "fonts")
        fonts = sorted(f for f in (os.listdir(font_dir) if os.path.isdir(font_dir) else [])
                       if f.lower().endswith((".ttf", ".otf")))
        context = {**context, "pdf": True, "role": self.role, "user": self.user, "flashes": [],
                   "csrf": Markup(""), "current_path": self.request.path, "tz_name": settings.TIMEZONE,
                   "local_fonts": fonts,
                   "school": {"name": settings.SCHOOL_NAME, "tagline": settings.SCHOOL_TAGLINE,
                              "address": settings.SCHOOL_ADDRESS, "eiin": settings.SCHOOL_EIIN}}
        html = self.application.jinja.get_template(template_name).render(**context)

        def fetch(url, *args, **kwargs):
            if url.startswith("http://ems.local/static/"):
                path = unquote(urlparse(url).path[len("/static/"):])
                local = os.path.normpath(os.path.join(static_dir, path))
                if local.startswith(static_dir + os.sep) and os.path.isfile(local):
                    import mimetypes
                    with open(local, "rb") as fh:
                        return {"string": fh.read(), "mime_type": mimetypes.guess_type(local)[0]}
            raise ValueError("external resources are not loaded in PDFs: " + url)
        return HTML(string=html, base_url="http://ems.local/", url_fetcher=fetch).write_pdf()

    # --- class / division / section selection -------------------------------
    def selection(self):
        """class_name / group (division) / section picked in the query string, as plain strings."""
        group = normalize_group(self.get_query_argument("group", ""))
        return (self.get_query_argument("class_name", "").strip(), group,
                self.get_query_argument("section", "").strip())

    @staticmethod
    def student_conditions(class_name="", group="", section=""):
        """Mongo conditions for 'every student of this class / division / section'.

        A division covers all sections of it: Science of class 10 = Science-A + Science-B + ...
        An empty section means every section."""
        conds = []
        if class_name:
            conds.append({"current_class": class_name})
        if group:
            conds.append({"group": {"$regex": group_regex(group), "$options": "i"}})
        if section:
            conds.append({"section": section})
        return conds

    async def selection_sections(self, class_name):
        """Sections to offer in a filter: the class's own, or all sections of every class."""
        sec_map = await self.class_sections()
        if class_name:
            return list(sec_map.get(class_name, []))
        return sorted({x for v in sec_map.values() for x in v})

    def sheets_context(self, **context):
        query = {k: v[-1].decode("utf-8", "replace") for k, v in self.request.query_arguments.items()
                 if k != "format"}
        context["pdf_url"] = self.request.path + "?" + urlencode({**query, "format": "pdf"})
        return context

    # --- pagination --------------------------------------------------------
    def paginate(self, total, per_page=30, page=None):
        """Page info for a list of `total` items. Links keep every other query argument."""
        pages = max(1, -(-total // per_page))
        try:
            page = int(page if page is not None else self.get_query_argument("page", "1"))
        except ValueError:
            page = 1
        page = min(max(page, 1), pages)
        args = {k: v[-1].decode("utf-8", "replace") for k, v in self.request.query_arguments.items()
                if k != "page"}

        def url(n):
            return self.request.path + "?" + urlencode({**args, "page": n})

        shown = sorted({1, pages, *range(page - 2, page + 3)} & set(range(1, pages + 1)))
        links, last = [], 0
        for n in shown:
            if n - last > 1:
                links.append(None)                      # gap -> "..."
            links.append({"n": n, "url": url(n), "current": n == page})
            last = n
        first = (page - 1) * per_page
        return {"page": page, "pages": pages, "total": total, "per_page": per_page, "skip": first,
                "from": first + 1 if total else 0, "to": min(first + per_page, total), "links": links,
                "prev": url(page - 1) if page > 1 else None, "next": url(page + 1) if page < pages else None}

    # --- shared data helpers -----------------------------------------------
    async def class_subjects(self):
        """{class_name: [subject, ...]} ordered by class number."""
        docs = await self.db.class_subjects.find({}).to_list(None)
        docs.sort(key=lambda d: class_sort_key(d["class_name"]))
        return {d["class_name"]: d["subjects"] for d in docs}

    async def class_sections(self):
        """{class_name: [section, ...]}"""
        docs = await self.db.class_subjects.find({}).to_list(None)
        return {d["class_name"]: d.get("sections", []) for d in docs}

    async def publication(self, class_name, exam_title):
        pub = await self.db.publications.find_one({"class_name": class_name, "exam_title": exam_title})
        return publication_state(pub)

    async def class_rows(self, class_name, exam_title, class_map=None, years=None):
        """Every active student of the class with their result summary + merit positions."""
        class_map = class_map or await self.class_subjects()
        years = years or await self.exam_years()
        subjects = class_map.get(class_name, [])
        order = [x["name"] for x in subjects]
        students = await self.db.students.find(
            {"current_class": class_name, "status": "Active"}).sort("student_id", 1).to_list(None)
        docs = []
        if students:
            docs = await self.db.results.find({
                "exam_title": exam_title,
                "student_id": {"$in": [st["student_id"] for st in students]}}).to_list(None)
        by_student = {}
        for d in docs:
            by_student.setdefault(d["student_id"], []).append(d)
        rows = []
        for st in students:
            entry = None
            plan = student_plan(subjects, st)
            if st["student_id"] in by_student:
                mine, opt = apply_plan(by_student[st["student_id"]], subjects, st)
                entry = build_exam_history(mine, years, opt).get(exam_title)
            rows.append(make_row(st, entry, order, plan["compulsory"]))
        return attach_highest(assign_positions(rows))

    async def attach_positions(self, student, exam_history):
        """Add class / section position to every exam in a student's history."""
        class_map, years = await self.class_subjects(), await self.exam_years()
        for title, entry in exam_history.items():
            mine = next((r for r in await self.class_rows(student["current_class"], title, class_map, years)
                         if r["student"]["student_id"] == student["student_id"]), None)
            entry["rank"] = mine

    async def exam_years(self):
        exams = await self.db.exams.find({}).to_list(None)
        return {e["title"]: e["year"] for e in exams}

    async def next_id(self, counter, prefix, first_number):
        doc = await self.db.counters.find_one_and_update(
            {"_id": counter}, {"$inc": {"seq": 1}}, upsert=True,
            return_document=ReturnDocument.AFTER)
        return f"{prefix}-{first_number + doc['seq'] - 1}"

    def body(self, name, default=""):
        return self.get_body_argument(name, default).strip()

    def safe_next(self, default):
        """Redirect target from a hidden `next` field - only our own /admin/teacher(s) pages."""
        target = self.body("next")
        return target if re.match(r"^/admin/teachers?(/[A-Za-z0-9_-]+)?$", target) else default


def require_role(*roles):
    """Decorator: only the given roles may call the handler method."""
    def decorator(method):
        @functools.wraps(method)
        async def wrapper(self, *args, **kwargs):
            await self.load_user()
            if self.role not in roles:
                if self.request.method == "GET":
                    self.redirect(LOGIN_BY_ROLE[roles[0]])
                else:
                    self.flash("চালিয়ে যেতে অনুগ্রহ করে লগইন করুন।", "warning")
                    self.redirect(LOGIN_BY_ROLE[roles[0]])
                return
            return await method(self, *args, **kwargs)
        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# Home / login / logout
# ---------------------------------------------------------------------------
class HomeHandler(BaseHandler):
    async def get(self):
        await self.load_user()
        self.redirect(HOME_BY_ROLE.get(self.role, "/student/login"))


class LoginHandler(BaseHandler):
    login_role = None
    template = None
    id_form_field = None
    welcome_field = "name"

    async def get(self):
        await self.load_user()
        if self.role:
            return self.redirect(HOME_BY_ROLE[self.role])
        self.render_page(self.template)

    # --- brute-force protection: N wrong passwords in a row lock that login ID for a while.
    # Tracked per role + ID in `login_attempts` (also for IDs that don't exist, so the lock
    # message doesn't reveal which IDs are real).
    def _attempt_key(self, ident):
        return f"{self.login_role}:{ident.lower()}"

    async def _locked_minutes(self, key):
        att = await self.db.login_attempts.find_one({"key": key})
        if att and att.get("locked_until"):
            left = (as_utc(att["locked_until"]) - utcnow()).total_seconds()
            if left > 0:
                return max(1, int(-(-left // 60)))
        return 0

    async def _record_failure(self, key):
        """Count a failed attempt; returns the attempts left before the lock (0 = just locked)."""
        now = utcnow()
        att = await self.db.login_attempts.find_one({"key": key})
        fresh = (att and att.get("last_at")
                 and now - as_utc(att["last_at"]) <= timedelta(minutes=settings.LOGIN_WINDOW_MINUTES))
        count = (att.get("count", 0) if fresh else 0) + 1
        update = {"count": count, "last_at": now, "ip": self.request.remote_ip}
        left = settings.LOGIN_MAX_ATTEMPTS - count
        if left <= 0:
            update.update(count=0, locked_until=now + timedelta(minutes=settings.LOGIN_LOCK_MINUTES))
            left = 0
        await self.db.login_attempts.update_one({"key": key}, {"$set": update}, upsert=True)
        return left

    async def post(self):
        ident = self.body(self.id_form_field)
        password = self.get_body_argument("password", "")
        key = self._attempt_key(ident)

        minutes = await self._locked_minutes(key)
        if minutes:
            self.set_status(429)
            self.flash(f"অনেকবার ভুল পাসওয়ার্ড দেওয়া হয়েছে। নিরাপত্তার জন্য এই অ্যাকাউন্টে "
                       f"লগইন {minutes} মিনিটের জন্য বন্ধ আছে।", "danger")
            return self.render_page(self.template)

        collection = COLLECTION_BY_ROLE[self.login_role]
        doc = await self.db[collection].find_one({ID_FIELD_BY_ROLE[self.login_role]: ident})

        encoded = doc["password_hash"] if doc else DUMMY_HASH
        valid = await run_blocking(verify_password, password, encoded)

        if doc and valid:
            if self.login_role == "student" and doc.get("status") != "Active":
                self.flash("এই শিক্ষার্থীর অ্যাকাউন্ট নিষ্ক্রিয়। অনুগ্রহ করে অফিসে যোগাযোগ করুন।", "warning")
                return self.render_page(self.template)
            if self.login_role == "teacher" and doc.get("is_active") is False:
                self.flash("এই শিক্ষকের অ্যাকাউন্ট নিষ্ক্রিয়। অনুগ্রহ করে অ্যাডমিনের সাথে যোগাযোগ করুন।", "warning")
                return self.render_page(self.template)
            await self.db.login_attempts.delete_one({"key": key})
            self.start_session(self.login_role, ident)
            return self.redirect(HOME_BY_ROLE[self.login_role])

        left = await self._record_failure(key)
        if left == 0:
            self.set_status(429)
            self.flash(f"অনেকবার ভুল পাসওয়ার্ড দেওয়া হয়েছে। নিরাপত্তার জন্য লগইন "
                       f"{settings.LOGIN_LOCK_MINUTES} মিনিটের জন্য বন্ধ করা হলো।", "danger")
        else:
            hint = f" আর {left} বার ভুল হলে অ্যাকাউন্ট সাময়িকভাবে বন্ধ হবে।" if left <= 2 else ""
            self.flash(self.error_message + hint, "danger")
        self.render_page(self.template)


class StudentLoginHandler(LoginHandler):
    login_role = "student"
    template = "login_student.html"
    id_form_field = "student_id"
    error_message = "শিক্ষার্থী আইডি বা পাসওয়ার্ড সঠিক নয়।"


class TeacherLoginHandler(LoginHandler):
    login_role = "teacher"
    template = "login_teacher.html"
    id_form_field = "teacher_id"
    error_message = "শিক্ষক আইডি বা পাসওয়ার্ড সঠিক নয়।"


class AdminLoginHandler(LoginHandler):
    login_role = "admin"
    template = "login_admin.html"
    id_form_field = "username"
    welcome_field = "username"
    error_message = "ইউজারনেম বা পাসওয়ার্ড সঠিক নয়।"


class LogoutHandler(BaseHandler):
    async def post(self):
        self.end_session()
        self.flash("আপনি লগআউট করেছেন।", "info")
        self.redirect("/student/login")


# ---------------------------------------------------------------------------
# Student portal
# ---------------------------------------------------------------------------
class StudentPortalHandler(BaseHandler):
    @require_role("student")
    async def get(self):
        student = self.user
        docs = await self.db.results.find({"student_id": student["student_id"]}).to_list(None)
        subjects = (await self.class_subjects()).get(student["current_class"], [])
        docs, opt = apply_plan(docs, subjects, student)
        history = build_exam_history(docs, await self.exam_years(), opt)
        pubs = {p["exam_title"]: p for p in await self.db.publications.find(
            {"class_name": student["current_class"]}).to_list(None)}
        visible, waiting = {}, []
        for title, entry in history.items():
            state = publication_state(pubs.get(title))
            if state["published"]:
                visible[title] = entry
            else:
                waiting.append({"title": title, "text": state["student_text"]})
        await self.attach_positions(student, visible)
        self.render_page("student_portal.html", student=student, exam_history=visible, waiting=waiting)


class StudentResultSheetHandler(BaseHandler):
    @require_role("student")
    async def get(self):
        student = self.user
        exam_title = self.get_query_argument("exam", "")
        state = await self.publication(student["current_class"], exam_title)
        rows = await self.class_rows(student["current_class"], exam_title) if state["published"] else []
        rows = [r for r in rows if r["student"]["student_id"] == student["student_id"] and r["has_result"]]
        if not rows:
            self.flash("এই পরীক্ষার ফলাফল পাওয়া যায়নি বা এখনো প্রকাশ করা হয়নি।", "warning")
            return self.redirect("/student/portal")
        exam = await self.db.exams.find_one({"title": exam_title})
        await self.render_or_pdf("result_sheets.html", f"marksheet-{student['student_id']}.pdf",
                                 **self.sheets_context(sheets=rows, exam=exam, back_url="/student/portal",
                                                       issued=fmt_local(utcnow()).split()[0], title="মার্কশিট"))


# ---------------------------------------------------------------------------
# Marks entry (teachers: scoped + year-locked, admins: unrestricted)
# ---------------------------------------------------------------------------
def parse_mark(raw):
    """Blank -> 0. Returns None for anything that isn't a whole number >= 0."""
    raw = (raw or "").strip()
    if raw == "":
        return 0
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


class MarksEntryHandler(BaseHandler):
    async def _active_students(self, class_name):
        return await self.db.students.find(
            {"current_class": class_name, "status": "Active"}).sort("student_id", 1).to_list(None)

    async def _exams_for_class(self, class_name):
        return await self.db.exams.find(
            {"target_class": {"$in": ["Universal", class_name]}}
        ).sort([("year", -1), ("title", 1)]).to_list(None)

    @staticmethod
    def _takes(subjects, student, meta):
        if meta.get("alt_group") or normalize_group(meta.get("group")):
            return student_takes(subjects, student, meta["name"])
        if meta.get("is_optional"):
            return student.get("optional_subject") == meta["name"]
        return True

    @staticmethod
    def _teacher_subjects(teacher, class_name):
        return {a["subject_name"] for a in teacher["assignments"] if a["class_name"] == class_name}

    @staticmethod
    def _teacher_sections(teacher, class_name, subject_name):
        """Sections a teacher may mark for this class + subject. An empty set means every section
        (an assignment with no section - including old ones saved before sections existed)."""
        secs = {a.get("section") or "" for a in teacher["assignments"]
                if a["class_name"] == class_name and a["subject_name"] == subject_name}
        return set() if "" in secs else secs

    @classmethod
    def _teacher_students(cls, teacher, class_name, subject_name, students):
        secs = cls._teacher_sections(teacher, class_name, subject_name)
        return [st for st in students if (st.get("section") or "") in secs] if secs else students

    @require_role("teacher", "admin")
    async def get(self):
        is_admin = self.role == "admin"
        teacher = None if is_admin else self.user
        class_map = await self.class_subjects()

        all_classes = list(class_map)
        if teacher:
            allowed = {a["class_name"] for a in teacher["assignments"]}
            all_classes = [c for c in all_classes if c in allowed]

        selected_class = self.get_query_argument("class_name", "") or None
        if selected_class not in all_classes:
            selected_class = None
        selected_exam = self.get_query_argument("exam_title", "") or None
        selected_subject = self.get_query_argument("subject_name", "") or None

        available_exams, available_subjects, class_students = [], [], []
        if selected_class:
            available_exams = await self._exams_for_class(selected_class)
            available_subjects = class_map[selected_class]
            if teacher:
                mine = self._teacher_subjects(teacher, selected_class)
                available_subjects = [s for s in available_subjects if s["name"] in mine]
            class_students = await self._active_students(selected_class)

        exam_obj = next((e for e in available_exams if e["title"] == selected_exam), None)
        if not exam_obj:
            selected_exam = None
        subject_meta = next((s for s in available_subjects if s["name"] == selected_subject), None)
        if not subject_meta:
            selected_subject = None
        else:
            subject_meta = {**subject_meta, "components": subject_components(subject_meta)}
        if subject_meta:
            # Only students who study the subject: right department; for an optional subject only
            # those who chose it; for an either/or subject the one who picked it or has it as 4th.
            class_students = [s for s in class_students
                              if self._takes(class_map[selected_class], s, subject_meta)]
        my_sections = []
        if teacher and subject_meta:
            # Teachers only see (and can only mark) the sections they were assigned.
            my_sections = sorted(self._teacher_sections(teacher, selected_class, selected_subject))
            class_students = self._teacher_students(teacher, selected_class, selected_subject, class_students)

        # Optional section filter (a teacher can only pick sections they are assigned to).
        section_options = []
        if selected_class:
            section_options = (await self.class_sections()).get(selected_class, [])
            if teacher and my_sections:
                section_options = [x for x in section_options if x in my_sections]
        selected_section = self.get_query_argument("section", "")
        selected_section = selected_section if selected_section in section_options else ""
        if selected_section:
            class_students = [x for x in class_students if (x.get("section") or "") == selected_section]
        pager = self.paginate(len(class_students), 40)
        student_total = len(class_students)
        class_students = class_students[pager["skip"]:pager["skip"] + pager["per_page"]]

        publication = await self.publication(selected_class, selected_exam) \
            if (selected_class and selected_exam) else None

        is_year_locked = bool(teacher and exam_obj
                              and exam_obj["year"] not in settings.TEACHER_EDITABLE_YEARS)

        existing = {}
        if selected_exam and selected_subject and class_students:
            rows = await self.db.results.find({
                "exam_title": selected_exam, "subject_name": selected_subject,
                "student_id": {"$in": [s["student_id"] for s in class_students]},
            }).to_list(None)
            existing = {r["student_id"]: result_parts(r["data"]) for r in rows}

        self.render_page(
            "enter_marks.html",
            teacher=teacher, is_admin=is_admin,
            is_year_locked_for_teacher=is_year_locked,
            available_exams=available_exams, class_students=class_students,
            available_subjects=available_subjects, subject_meta=subject_meta,
            selected_class=selected_class, selected_exam=selected_exam,
            selected_subject=selected_subject, all_classes=all_classes,
            editable_years=settings.TEACHER_EDITABLE_YEARS, existing=existing,
            publication=publication, return_to="marks", my_sections=my_sections,
            section_options=section_options, selected_section=selected_section,
            pager=pager, student_total=student_total,
        )

    @require_role("teacher", "admin")
    async def post(self):
        teacher = self.user if self.role == "teacher" else None
        exam_title = self.body("exam_title")
        target_class = self.body("target_class")
        subject_name = self.body("subject_name")

        def back(**extra):
            params = {"class_name": target_class, "exam_title": exam_title,
                      "subject_name": subject_name, "section": self.body("section"),
                      "page": self.body("page"), **extra}
            self.redirect("/marks-entry?" + urlencode({k: v for k, v in params.items() if v}))

        class_map = await self.class_subjects()
        subject_meta = next((s for s in class_map.get(target_class, []) if s["name"] == subject_name), None)
        exam_obj = await self.db.exams.find_one({"title": exam_title})
        if (not subject_meta or not exam_obj
                or exam_obj["target_class"] not in ("Universal", target_class)):
            self.flash("শ্রেণি, বিষয় বা পরীক্ষাটি সঠিক নয়।", "danger")
            return self.redirect("/marks-entry")

        if teacher:
            if exam_obj["year"] not in settings.TEACHER_EDITABLE_YEARS:
                self.flash(f"পুরনো রেকর্ড লক করা আছে। শিক্ষকগণ শুধু চলতি ({settings.CURRENT_YEAR}) "
                           f"বা আসন্ন ({settings.CURRENT_YEAR + 1}) শিক্ষাবর্ষের নম্বর দিতে পারবেন।", "danger")
                return back()
            if subject_name not in self._teacher_subjects(teacher, target_class):
                self.flash("এই বিষয়ে নম্বর দেওয়ার অনুমতি আপনার নেই।", "danger")
                return self.redirect("/marks-entry")

        # Full marks and the number structure come from the subject setup
        # (Admin > Subjects), so they are the same for every teacher and every exam.
        components = subject_components(subject_meta)
        full_marks = sum(c["max"] for c in components)
        is_optional = bool(subject_meta.get("is_optional"))
        class_subjects = class_map[target_class]

        students = await self._active_students(target_class)
        students = [s for s in students if self._takes(class_subjects, s, subject_meta)]
        if teacher:
            students = self._teacher_students(teacher, target_class, subject_name, students)
        # The form lists one page of students; only those are saved (nobody else is touched).
        # Without a list (older clients) every allowed student is processed.
        submitted = set(self.get_body_arguments("sid"))
        if submitted:
            students = [x for x in students if x["student_id"] in submitted]
        operations, errors, audit = [], [], []
        now = utcnow()
        actor = self.user.get("teacher_id") or self.user.get("username")
        old_rows = {}
        if students:
            for r in await self.db.results.find({
                    "exam_title": exam_title, "subject_name": subject_name,
                    "student_id": {"$in": [x["student_id"] for x in students]}}).to_list(None):
                old_rows[r["student_id"]] = result_parts(r["data"])
        for student in students:
            sid = student["student_id"]
            parts = {}
            for comp in components:
                raw = self.body(f"part_{comp['key']}_{sid}")
                value = parse_mark(raw)
                if value is None:
                    errors.append(f"{sid} ({comp['label']}): শুধু পূর্ণ সংখ্যা (০ বা তার বেশি) দিন।")
                elif value > comp["max"]:
                    errors.append(f"{sid} ({comp['label']}): সর্বোচ্চ {comp['max']} দেওয়া যাবে, আপনি {value} দিয়েছেন।")
                else:
                    parts[comp["key"]] = value
            if len(parts) != len(components):
                continue
            data = {"parts": parts, "components": components, "full_marks": full_marks}
            student_optional = is_optional
            if subject_meta.get("alt_group"):          # compulsory for one student, 4th for another
                student_optional = student_plan(class_subjects, student)["optional"] == subject_name
            operations.append((
                {"student_id": sid, "exam_title": exam_title, "subject_name": subject_name},
                {"$set": {"is_optional": student_optional, "data": data, "updated_at": now,
                          "updated_by": actor}}))
            if old_rows.get(sid) != parts:             # full history, not just the latest editor
                audit.append({"student_id": sid, "class_name": target_class, "exam_title": exam_title,
                              "subject_name": subject_name, "action": "create" if sid not in old_rows else "update",
                              "old_parts": old_rows.get(sid), "new_parts": parts,
                              "labels": {c["key"]: c["label"] for c in components},
                              "changed_by": actor, "role": self.role, "at": now,
                              "ip": self.request.remote_ip})

        if errors:
            self.flash("কোনো নম্বর সংরক্ষণ হয়নি। " + " ".join(errors[:5])
                       + (f" ...আরও {len(errors) - 5}টি ভুল আছে।" if len(errors) > 5 else ""), "danger")
            return back()

        for query, update in operations:
            await self.db.results.update_one(query, update, upsert=True)
        if audit:
            await self.db.result_audit.insert_many(audit)
        self.flash(f"‘{subject_name}’ ({exam_title}) বিষয়ের নম্বর সংরক্ষণ করা হয়েছে।", "success")
        back()


# ---------------------------------------------------------------------------
# Admin: students
# ---------------------------------------------------------------------------
STUDENT_FIELDS = ("name", "phone", "dob", "father_name", "mother_name", "current_class", "group")


def check_student_fields(fields, class_map):
    """Validate the student form. Returns a list of problems and normalises fields["group"].

    The division (Science / Arts / Commerce) is required from class 9 up; lower classes have no
    division and are stored as "General" (common subjects only).
    """
    problems = []
    if not all(v for k, v in fields.items() if k != "group"):
        problems.append("সব তথ্য পূরণ করা আবশ্যক।")
    class_name = fields["current_class"]
    if class_name not in class_map:
        problems.append("সঠিক শ্রেণি নির্বাচন করুন।")
    elif class_has_groups(class_name, class_map[class_name]):
        group = normalize_group(fields["group"])
        if group:
            fields["group"] = group
        else:
            problems.append("এই শ্রেণির জন্য বিভাগ (বিজ্ঞান / মানবিক / ব্যবসায় শিক্ষা) নির্বাচন করুন।")
    else:
        fields["group"] = "General"
    return problems


class AdminStudentsHandler(BaseHandler):
    @require_role("admin")
    async def get(self):
        filter_class, filter_group, filter_section = self.selection()
        search_query = self.get_query_argument("q", "").strip() or None
        show_all = self.get_query_argument("show_all", "") == "1"

        conds = self.student_conditions(filter_class, filter_group, filter_section)
        if search_query:
            pattern = {"$regex": re.escape(search_query), "$options": "i"}
            conds.append({"$or": [{"student_id": pattern}, {"name": pattern}, {"phone": pattern},
                                  {"father_name": pattern}, {"roll": pattern}]})
        query, is_searched = None, False
        if conds:
            query, is_searched = ({"$and": conds} if len(conds) > 1 else conds[0]), True
        elif show_all:
            query, is_searched = {}, True

        students, pager = [], None
        if query is not None:
            pager = self.paginate(await self.db.students.count_documents(query), 30)
            order = [("section", 1), ("student_id", 1)] if filter_class else [("student_id", 1)]
            students = await self.db.students.find(query).sort(order) \
                .skip(pager["skip"]).limit(pager["per_page"]).to_list(None)

        class_map = await self.class_subjects()
        self.render_page(
            "admin_students.html", students=students, is_searched=is_searched, pager=pager,
            selected_class=filter_class or None, selected_group=filter_group, selected_section=filter_section,
            search_query=search_query, all_classes=list(class_map), current_year=settings.CURRENT_YEAR,
            section_map=await self.class_sections(), group_classes=[c for c, subs in class_map.items()
                                                                    if class_has_groups(c, subs)],
            print_query=urlencode({k: v for k, v in (("class_name", filter_class), ("group", filter_group),
                                                     ("section", filter_section)) if v}),
        )

    @require_role("admin")
    async def post(self):
        if not self.body("add_student"):
            return self.redirect("/admin/students")

        fields = {f: self.body(f) for f in STUDENT_FIELDS}
        password = self.get_body_argument("password", "")
        problems = check_student_fields(fields, await self.class_subjects())
        problems += password_problems(password)
        if problems:
            self.flash(" ".join(problems), "danger")
            return self.redirect("/admin/students")

        password_hash = await run_blocking(hash_password, password)
        for _ in range(5):
            student_id = await self.next_id("student", "STD", 1001)
            try:
                await self.db.students.insert_one({
                    "student_id": student_id, **fields, "status": "Active", "optional_subject": "", "section": "",
                    "password_hash": password_hash, "created_at": utcnow()})
                break
            except DuplicateKeyError:
                continue
        else:
            self.flash("শিক্ষার্থী আইডি তৈরি করা যায়নি, আবার চেষ্টা করুন।", "danger")
            return self.redirect("/admin/students")
        self.flash(f"শিক্ষার্থী {fields['name']} যোগ হয়েছে। আইডি: {student_id}", "success")
        self.redirect(f"/admin/student/view/{student_id}")


class AdminViewStudentHandler(BaseHandler):
    @require_role("admin")
    async def get(self, student_id):
        student = await self.db.students.find_one({"student_id": student_id})
        if not student:
            self.flash("এই আইডির শিক্ষার্থী পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/students")
        docs = await self.db.results.find({"student_id": student_id}).to_list(None)
        subjects = (await self.class_subjects()).get(student["current_class"], [])
        docs, opt = apply_plan(docs, subjects, student)
        exam_history = build_exam_history(docs, await self.exam_years(), opt)
        await self.attach_positions(student, exam_history)
        self.render_page("admin_view_student.html", student=student, exam_history=exam_history,
                         plan=student_plan(subjects, student))


class AdminEditStudentHandler(BaseHandler):
    @require_role("admin")
    async def get(self, student_id):
        student = await self.db.students.find_one({"student_id": student_id})
        if not student:
            self.flash("এই আইডির শিক্ষার্থী পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/students")
        class_map = await self.class_subjects()
        self.render_page("edit_student.html", student=student, all_classes=list(class_map),
                         group_classes=[c for c, subs in class_map.items() if class_has_groups(c, subs)],
                         group_value=normalize_group(student.get("group")),
                         optional_map=optional_map(class_map),
                         alt_map=alt_map(class_map),
                         section_map=await self.class_sections())

    @require_role("admin")
    async def post(self, student_id):
        student = await self.db.students.find_one({"student_id": student_id})
        if not student:
            self.flash("এই আইডির শিক্ষার্থী পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/students")

        fields = {f: self.body(f) for f in STUDENT_FIELDS}
        status = self.body("status")
        new_password = self.get_body_argument("password", "")
        class_map = await self.class_subjects()
        problems = check_student_fields(fields, class_map)
        if status not in ("Active", "Inactive"):
            problems.append("অবস্থা সঠিক নয়।")
        if new_password:
            problems += password_problems(new_password)

        optional_subject = self.body("optional_subject")
        if optional_subject and optional_subject not in optional_map(class_map).get(
                fields["current_class"], []):
            problems.append("নির্বাচিত ঐচ্ছিক বিষয়টি এই শ্রেণিতে নেই।")
        alt_choices = {}
        for alt, names in alt_map(class_map).get(fields["current_class"], {}).items():
            pick = self.body("alt_" + alt)
            if pick and pick not in names:
                problems.append(f"‘{alt}’-এর জন্য নির্বাচিত বিষয়টি সঠিক নয়।")
            elif pick:
                alt_choices[alt] = pick
        if problems:
            self.flash(" ".join(problems), "danger")
            return self.redirect(f"/admin/student/edit/{student_id}")

        section = self.body("section")
        if section and section not in (await self.class_sections()).get(fields["current_class"], []):
            problems.append("নির্বাচিত শাখাটি এই শ্রেণিতে নেই।")
        if problems:
            self.flash(" ".join(problems), "danger")
            return self.redirect(f"/admin/student/edit/{student_id}")

        roll = self.body("roll")
        if len(roll) > 10:
            self.flash("রোল নম্বর সর্বোচ্চ ১০ অক্ষরের হতে পারে।", "danger")
            return self.redirect(f"/admin/student/edit/{student_id}")
        update = {**fields, "status": status, "optional_subject": optional_subject, "section": section,
                  "roll": roll, "alt_choices": alt_choices}
        if new_password:
            update["password_hash"] = await run_blocking(hash_password, new_password)
        await self.db.students.update_one({"student_id": student_id}, {"$set": update})
        self.flash(f"{student_id}-এর তথ্য হালনাগাদ করা হয়েছে।", "success")
        self.redirect(f"/admin/student/view/{student_id}")


class AdminDeleteStudentHandler(BaseHandler):
    @require_role("admin")
    async def post(self, student_id):
        result = await self.db.students.delete_one({"student_id": student_id})
        if result.deleted_count:
            await self.db.results.delete_many({"student_id": student_id})
            self.flash(f"{student_id} এবং তার সব ফলাফল মুছে ফেলা হয়েছে।", "info")
        else:
            self.flash("এই আইডির শিক্ষার্থী পাওয়া যায়নি।", "danger")
        self.redirect("/admin/students")


class AdminAdmitCardHandler(BaseHandler):
    """Admit card of one student."""
    @require_role("admin")
    async def get(self, student_id):
        student = await self.db.students.find_one({"student_id": student_id})
        if not student:
            self.flash("এই আইডির শিক্ষার্থী পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/students")
        exams = await self.db.exams.find(
            {"target_class": {"$in": ["Universal", student["current_class"]]}}
        ).sort([("year", -1), ("title", 1)]).to_list(None)
        chosen = self.get_query_argument("exam", "")
        exam = next((e for e in exams if e["title"] == chosen), None) or (exams[0] if exams else None)
        cards = admit_cards_for([student], await self.class_subjects())
        await self.render_or_pdf("admit_card.html", f"admit-card-{student_id}.pdf", **self.sheets_context(
            cards=cards, exam=exam, exams=exams,
            back_url=("/admin/admit-card-section" if self.get_query_argument("from", "") == "section"
                      else f"/admin/student/view/{student_id}"),
            issued=fmt_local(utcnow()).split()[0], batch=False))


class AdminAdmitCardSectionHandler(BaseHandler):
    """Admit Card section: pick exam + class / division / section, then print one card or the whole list."""
    @require_role("admin")
    async def get(self):
        class_name, group, section = self.selection()
        class_map = await self.class_subjects()
        if class_name not in class_map:
            class_name = ""
        exams = await self.db.exams.find({}).sort([("year", -1), ("title", 1)]).to_list(None)
        exam_title = self.get_query_argument("exam", "")
        if exam_title not in {e["title"] for e in exams}:
            exam_title = exams[0]["title"] if exams else ""
        students, pager = [], None
        if class_name:
            conds = self.student_conditions(class_name, group, section) + [{"status": "Active"}]
            total = await self.db.students.count_documents({"$and": conds})
            pager = self.paginate(total, 30)
            students = await self.db.students.find({"$and": conds}).sort([("section", 1), ("roll", 1), ("student_id", 1)]) \
                .skip(pager["skip"]).limit(pager["per_page"]).to_list(None)
        sel = {k: v for k, v in (("exam", exam_title), ("class_name", class_name), ("group", group),
                                 ("section", section)) if v}
        self.render_page(
            "admin_admit_cards.html", students=students, pager=pager, exams=exams, selected_exam=exam_title,
            selected_class=class_name, selected_group=group, selected_section=section,
            all_classes=list(class_map), section_map=await self.class_sections(),
            group_classes=[c for c, subs in class_map.items() if class_has_groups(c, subs)],
            print_query=urlencode({**sel, "from": "section"}))


class AdminAdmitCardsHandler(BaseHandler):
    """Admit cards of a whole class, division (Science / Arts / Commerce - all its sections) or one section."""
    @require_role("admin")
    async def get(self):
        class_name, group, section = self.selection()
        class_map = await self.class_subjects()
        if class_name and class_name not in class_map:
            self.flash("শ্রেণি সঠিক নয়।", "danger")
            return self.redirect("/admin/students")
        conds = self.student_conditions(class_name, group, section) + [{"status": "Active"}]
        students = await self.db.students.find({"$and": conds}).to_list(None)
        if not students:
            self.flash("এই নির্বাচনে কোনো সক্রিয় শিক্ষার্থী নেই।", "warning")
            return self.redirect("/admin/students")

        def order(st):
            roll = str(st.get("roll") or "")
            return (class_sort_key(st["current_class"]), normalize_group(st.get("group")),
                    st.get("section") or "", int(roll) if roll.isdigit() else 10 ** 9, st["student_id"])
        students.sort(key=order)

        classes = {st["current_class"] for st in students}
        exams = await self.db.exams.find(
            {"target_class": {"$in": ["Universal", *classes]}}).sort([("year", -1), ("title", 1)]).to_list(None)
        chosen = self.get_query_argument("exam", "")
        exam = next((e for e in exams if e["title"] == chosen), None) or (exams[0] if exams else None)

        show_all = self.get_query_argument("all", "") == "1"
        total = len(students)
        pager = None if show_all else self.paginate(total, 20)
        if pager:
            students = students[pager["skip"]:pager["skip"] + pager["per_page"]]
        query = {k: v[-1].decode() for k, v in self.request.query_arguments.items() if k not in ("page", "all", "format")}
        await self.render_or_pdf("admit_card.html", "admit-cards.pdf", **self.sheets_context(
            cards=admit_cards_for(students, class_map), exam=exam, exams=exams, batch=True,
            pager=pager, sheet_total=total, show_all=show_all,
            all_url=self.request.path + "?" + urlencode({**query, "all": 1}),
            paged_url=self.request.path + "?" + urlencode(query),
            back_url=(("/admin/admit-card-section?" + urlencode({k: v for k, v in query.items() if k != "from"}))
                      if query.get("from") == "section"
                      else "/admin/students?" + urlencode({k: v for k, v in query.items() if k not in ("exam", "from")})),
            issued=fmt_local(utcnow()).split()[0]))


def admit_cards_for(students, class_map):
    """[{student, subjects, optional}] - the subject names each student sits (compulsory + own 4th subject).
    Names only: no dates or times."""
    cards = []
    for st in students:
        plan = student_plan(class_map.get(st["current_class"], []), st)
        cards.append({"student": st, "subjects": plan["compulsory"] + ([plan["optional"]] if plan["optional"] else []),
                      "optional": plan["optional"]})
    return cards


# ---------------------------------------------------------------------------
# Admin: subjects per class (name, full marks, MCQ / practical split, optional)
# ---------------------------------------------------------------------------
class AdminSubjectsHandler(BaseHandler):
    async def _class_student_ids(self, class_name):
        docs = await self.db.students.find({"current_class": class_name}, {"student_id": 1}).to_list(None)
        return [d["student_id"] for d in docs]

    async def _has_results(self, class_name, subject_name):
        ids = await self._class_student_ids(class_name)
        return bool(ids) and await self.db.results.count_documents(
            {"subject_name": subject_name, "student_id": {"$in": ids}}) > 0

    @require_role("admin")
    async def get(self):
        class_map = await self.class_subjects()
        classes = list(class_map)
        selected = self.get_query_argument("class_name", "")
        if selected not in class_map:
            selected = classes[0] if classes else None
        sections = (await self.class_sections()).get(selected, [])
        counts = {}
        for sec in sections:
            counts[sec] = await self.db.students.count_documents(
                {"current_class": selected, "section": sec})
        subjects = [{**sub, "components": subject_components(sub),
                     "full_marks": sum(c["max"] for c in subject_components(sub))}
                    for sub in class_map.get(selected, [])]
        self.render_page("admin_subjects.html", all_classes=classes, selected_class=selected,
                         subjects=subjects, sections=sections, section_counts=counts)

    @require_role("admin")
    async def post(self):
        action = self.body("action")
        class_name = self.body("class_name")

        def back(cls=None):
            self.redirect("/admin/subjects?" + urlencode({"class_name": cls or class_name}))

        if action == "add_class":
            if (not class_name or len(class_name) > 20
                    or class_name.lower() in ("all", "universal")):
                self.flash("শ্রেণির নাম দিন (সর্বোচ্চ ২০ অক্ষর)।", "danger")
                return self.redirect("/admin/subjects")
            try:
                await self.db.class_subjects.insert_one({"class_name": class_name, "subjects": []})
                self.flash(f"শ্রেণি {class_name} যোগ হয়েছে। এখন এর বিষয়গুলো যোগ করুন।", "success")
            except DuplicateKeyError:
                self.flash(f"শ্রেণি {class_name} আগেই আছে।", "warning")
            return back()

        doc = await self.db.class_subjects.find_one({"class_name": class_name})
        if not doc:
            self.flash("শ্রেণিটি পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/subjects")
        subjects = doc["subjects"]
        orig = self.body("orig_name")

        if action == "add_section":
            section = self.body("section_name")
            if not section or len(section) > 20:
                self.flash("শাখার নাম দিন (সর্বোচ্চ ২০ অক্ষর)।", "danger")
            elif section in doc.get("sections", []):
                self.flash(f"শ্রেণি {class_name}-এ ‘{section}’ শাখা আগেই আছে।", "warning")
            else:
                await self.db.class_subjects.update_one({"class_name": class_name},
                                                        {"$push": {"sections": section}})
                self.flash(f"শ্রেণি {class_name}-এ ‘{section}’ শাখা যোগ হয়েছে। "
                           f"এখন শিক্ষার্থীর সম্পাদনা পাতা থেকে শাখা নির্বাচন করুন।", "success")
            return back()

        if action == "delete_section":
            section = self.body("section_name")
            if await self.db.students.count_documents({"current_class": class_name, "section": section}):
                self.flash(f"‘{section}’ শাখায় শিক্ষার্থী আছে। আগে তাদের শাখা বদলান, তারপর মুছুন।", "danger")
            else:
                await self.db.class_subjects.update_one({"class_name": class_name},
                                                        {"$pull": {"sections": section}})
                self.flash(f"শ্রেণি {class_name} থেকে ‘{section}’ শাখা মুছে ফেলা হয়েছে।", "info")
            return back()

        if action == "save_subject":
            name = self.body("name")
            is_optional = self.body("is_optional") == "1"
            labels = [x.strip() for x in self.get_body_arguments("comp_label")]
            maxes = [parse_mark(x) for x in self.get_body_arguments("comp_max")]
            keys = [x.strip() for x in self.get_body_arguments("comp_key")]
            keys += [""] * (len(labels) - len(keys))
            if not name or len(name) > 80:
                self.flash("বিষয়ের নাম দিন (সর্বোচ্চ ৮০ অক্ষর)।", "danger")
                return back()
            if not labels or len(labels) != len(maxes) or len(labels) > 8:
                self.flash("নম্বর কাঠামোতে কমপক্ষে ১টি এবং সর্বোচ্চ ৮টি অংশ থাকতে হবে।", "danger")
                return back()
            if not all(labels) or len(set(labels)) != len(labels):
                self.flash("প্রতিটি অংশের একটি আলাদা নাম দিন (যেমন তত্ত্বীয়, এমসিকিউ, ব্যবহারিক)।", "danger")
                return back()
            if not all(maxes):
                self.flash("প্রতিটি অংশের পূর্ণমান ১ বা তার বেশি পূর্ণ সংখ্যা হতে হবে।", "danger")
                return back()
            used = {k for k in keys if k}
            components, counter = [], 0
            for key, label, mx in zip(keys, labels, maxes):
                if not key:
                    counter += 1
                    while f"c{counter}" in used:
                        counter += 1
                    key = f"c{counter}"
                    used.add(key)
                components.append({"key": key, "label": label, "max": mx})
            full_marks = sum(c["max"] for c in components)
            if full_marks > 1000:
                self.flash("মোট পূর্ণমান ১০০০-এর বেশি হতে পারবে না।", "danger")
                return back()
            if any(s["name"] == name and s["name"] != orig for s in subjects):
                self.flash(f"শ্রেণি {class_name}-এ ‘{name}’ নামে বিষয় আগেই আছে।", "warning")
                return back()
            group = self.body("group")
            if group and group not in GROUPS:
                self.flash("বিভাগ সঠিক নয় (Science / Arts / Commerce)।", "danger")
                return back()
            alt_group = self.body("alt_group")
            if len(alt_group) > 40:
                self.flash("বিকল্প সেটের নাম সর্বোচ্চ ৪০ অক্ষরের হতে পারে।", "danger")
                return back()
            if alt_group and is_optional:
                self.flash("বিকল্প সেটের বিষয় ‘ঐচ্ছিক’ চিহ্নিত করতে হয় না — একটি আবশ্যিক হলে অন্যটি নিজে থেকেই ৪র্থ বিষয় হবে।", "danger")
                return back()
            entry = {"name": name, "full_marks": full_marks, "components": components,
                     "is_optional": is_optional, "group": group, "alt_group": alt_group}

            if not orig:                                            # add
                subjects.append(entry)
                self.flash(f"শ্রেণি {class_name}-এ ‘{name}’ যোগ হয়েছে।", "success")
            else:                                                   # edit
                idx = next((i for i, s in enumerate(subjects) if s["name"] == orig), None)
                if idx is None:
                    self.flash("বিষয়টি পাওয়া যায়নি।", "danger")
                    return back()
                if (subject_components(subjects[idx]) != components
                        and await self._has_results(class_name, orig)):
                    self.flash("এই বিষয়ে নম্বর সংরক্ষিত আছে, তাই নম্বর কাঠামো (অংশ ও পূর্ণমান) বদলানো যাবে না।", "danger")
                    return back()
                if name != orig and await self._has_results(class_name, orig):
                    self.flash("এই বিষয়ে নম্বর সংরক্ষিত আছে, তাই নাম বদলানো যাবে না।", "danger")
                    return back()
                was_optional = bool(subjects[idx].get("is_optional"))
                if (subjects[idx].get("group") or "") != group or (subjects[idx].get("alt_group") or "") != alt_group:
                    if await self._has_results(class_name, orig):
                        self.flash("এই বিষয়ে নম্বর সংরক্ষিত আছে, তাই বিভাগ বা বিকল্প সেট বদলানো যাবে না।", "danger")
                        return back()
                subjects[idx] = entry
                ids = await self._class_student_ids(class_name)
                if name != orig:
                    for t in await self.db.teachers.find({"assignments.subject_name": orig}).to_list(None):
                        fixed = [{**a, "subject_name": name} if (a["class_name"] == class_name
                                 and a["subject_name"] == orig) else a for a in t["assignments"]]
                        await self.db.teachers.update_one({"_id": t["_id"]}, {"$set": {"assignments": fixed}})
                    await self.db.students.update_many(
                        {"student_id": {"$in": ids}, "optional_subject": orig},
                        {"$set": {"optional_subject": name if is_optional else ""}})
                if was_optional and not is_optional:
                    await self.db.students.update_many(
                        {"student_id": {"$in": ids}, "optional_subject": name},
                        {"$set": {"optional_subject": ""}})
                if was_optional != is_optional:
                    await self.db.results.update_many(
                        {"student_id": {"$in": ids}, "subject_name": name},
                        {"$set": {"is_optional": is_optional}})
                self.flash(f"‘{name}’ হালনাগাদ করা হয়েছে।", "success")
            await self.db.class_subjects.update_one({"class_name": class_name}, {"$set": {"subjects": subjects}})
            return back()

        if action == "delete_subject":
            if not any(s["name"] == orig for s in subjects):
                self.flash("বিষয়টি পাওয়া যায়নি।", "danger")
            elif await self._has_results(class_name, orig):
                self.flash("এই বিষয়ে নম্বর সংরক্ষিত আছে, তাই মোছা যাবে না।", "danger")
            else:
                await self.db.class_subjects.update_one(
                    {"class_name": class_name},
                    {"$set": {"subjects": [s for s in subjects if s["name"] != orig]}})
                await self.db.teachers.update_many(
                    {}, {"$pull": {"assignments": {"class_name": class_name, "subject_name": orig}}})
                await self.db.students.update_many(
                    {"current_class": class_name, "optional_subject": orig}, {"$set": {"optional_subject": ""}})
                self.flash(f"শ্রেণি {class_name} থেকে ‘{orig}’ মুছে ফেলা হয়েছে।", "info")
            return back()

        self.redirect("/admin/subjects")

# ---------------------------------------------------------------------------
# Publishing schedule (teacher or admin) - per exam and class
# ---------------------------------------------------------------------------
class PublishResultsHandler(BaseHandler):
    @require_role("teacher", "admin")
    async def post(self):
        is_admin = self.role == "admin"
        class_name, exam_title = self.body("class_name"), self.body("exam_title")
        mode = self.body("mode")
        to_results = is_admin and self.body("return_to") == "results"

        def back():
            params = {"class_name": class_name, "exam": exam_title} if to_results else \
                     {"class_name": class_name, "exam_title": exam_title}
            self.redirect(("/admin/results?" if to_results else "/marks-entry?") + urlencode(params))

        exam = await self.db.exams.find_one({"title": exam_title})
        if (class_name not in await self.class_subjects() or not exam
                or exam["target_class"] not in ("Universal", class_name)):
            self.flash("শ্রেণি বা পরীক্ষাটি সঠিক নয়।", "danger")
            return self.redirect("/admin/results" if to_results else "/marks-entry")
        if not is_admin:
            if class_name not in {a["class_name"] for a in self.user["assignments"]}:
                self.flash("এই শ্রেণির ফলাফল প্রকাশের অনুমতি আপনার নেই।", "danger")
                return self.redirect("/marks-entry")
            if exam["year"] not in settings.TEACHER_EDITABLE_YEARS:
                self.flash("পুরনো রেকর্ড লক করা আছে, প্রকাশের সময় বদলানো যাবে না।", "danger")
                return back()

        now = utcnow()
        doc = {"mode": mode, "publish_at": None, "updated_at": now,
               "updated_by": self.user.get("teacher_id") or self.user.get("username")}
        if mode == "now":
            doc["publish_at"] = now
        elif mode == "scheduled":
            doc["publish_at"] = parse_local(self.body("publish_at"))
            if not doc["publish_at"]:
                self.flash("প্রকাশের তারিখ ও সময় সঠিকভাবে দিন।", "danger")
                return back()
        elif mode != "hold":
            self.flash("প্রকাশের ধরন সঠিক নয়।", "danger")
            return back()

        await self.db.publications.update_one(
            {"exam_title": exam_title, "class_name": class_name}, {"$set": doc}, upsert=True)
        state = publication_state(doc)
        self.flash(f"শ্রেণি {class_name} — {exam_title}: {state['text']}", "success")
        back()


# ---------------------------------------------------------------------------
# Admin: result sheets (single / batch / class list) and class results page
# ---------------------------------------------------------------------------
class AdminResultsBase(BaseHandler):
    async def exams(self):
        return await self.db.exams.find({}).sort([("year", -1), ("title", 1)]).to_list(None)

    async def collect(self, class_name, section, exam_title, group=""):
        """Rows (students with results) for one class or, if class_name is empty, every class.

        `group` limits it to one division (all its sections); `section` to one section."""
        class_map, years = await self.class_subjects(), await self.exam_years()
        sec_map = await self.class_sections()
        classes = [class_name] if class_name in class_map else list(class_map)
        groups = []
        for c in classes:
            rows = await self.class_rows(c, exam_title, class_map, years)
            if section:
                rows = [r for r in rows if r["student"].get("section") == section]
            if group:
                rows = [r for r in rows if normalize_group(r["student"].get("group")) == group]
            rows.sort(key=lambda r: (r["position"] is None, r["position"] or 0,
                                     not r["has_result"], r["student"]["student_id"]))
            # Subject columns of the result list: only subjects somebody in this list actually sat.
            used = set()
            for r in rows:
                if r["has_result"]:
                    used |= {n for n, _, _ in r["subject_rows"]}
                    if r["entry"]["optional_subject"]:
                        used.add(r["entry"]["optional_subject"]["name"])
            columns = [x for x in class_map[c] if x["name"] in used
                       and (not group or subject_in_group(x, group))]
            groups.append({"class_name": c, "rows": rows, "subjects": columns or class_map[c],
                           "sections": sec_map.get(c, []), "group": group,
                           "show_group": not group and any(group_label(r["student"].get("group")) for r in rows)})
        return groups


class AdminResultsHandler(AdminResultsBase):
    @require_role("admin")
    async def get(self):
        class_map = await self.class_subjects()
        exams = await self.exams()
        class_name = self.get_query_argument("class_name", "")
        class_name = class_name if class_name in class_map else ""
        exam_title = self.get_query_argument("exam", "")
        if exam_title not in {e["title"] for e in exams}:
            exam_title = exams[0]["title"] if exams else ""
        sections = (await self.class_sections()).get(class_name, []) if class_name else []
        section = self.get_query_argument("section", "")
        section = section if section in sections else ""
        group = self.selection()[1]
        if class_name and not class_has_groups(class_name, class_map[class_name]):
            group = ""

        groups = await self.collect(class_name, section, exam_title, group) if (exam_title and class_name) else []
        all_rows = groups[0]["rows"] if groups else []
        pager = self.paginate(len(all_rows), 30)
        rows = all_rows[pager["skip"]:pager["skip"] + pager["per_page"]]
        publication = await self.publication(class_name, exam_title) if (class_name and exam_title) else None
        self.render_page("admin_results.html", exams=exams, pager=pager, row_total=len(all_rows), all_classes=list(class_map), sections=sections,
                         selected_class=class_name, selected_section=section, selected_exam=exam_title,
                         selected_group=group, has_groups=bool(class_name) and class_has_groups(class_name, class_map[class_name]),
                         rows=rows, publication=publication, return_to="results")


class AdminResultSheetsHandler(AdminResultsBase):
    """Batch marksheets: one A4 page per student (a class, a section, or the whole school)."""
    @require_role("admin")
    async def get(self):
        exam_title = self.get_query_argument("exam", "")
        exam = await self.db.exams.find_one({"title": exam_title})
        if not exam:
            self.flash("পরীক্ষাটি পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/results")
        class_name, group, section = self.selection()
        groups = await self.collect(class_name, section, exam_title, group)
        sheets = [r for g in groups for r in g["rows"] if r["has_result"]]
        if not sheets:
            self.flash("এই নির্বাচনে ছাপানোর মতো কোনো ফলাফল পাওয়া যায়নি।", "warning")
            return self.redirect("/admin/results?" + urlencode(
                {"exam": exam_title, "class_name": class_name, "group": group}))

        def print_order(r):                       # class, section, roll, then ID - the order they are handed out
            st = r["student"]
            roll = str(st.get("roll") or "")
            return (class_sort_key(st["current_class"]), normalize_group(st.get("group")), st.get("section") or "",
                    int(roll) if roll.isdigit() else 10 ** 9, st["student_id"])
        sheets.sort(key=print_order)

        # Printing hundreds of A4 pages in one go is slow, so show 20 per page (or everything with ?all=1).
        show_all = self.get_query_argument("all", "") == "1"
        pager = None if show_all else self.paginate(len(sheets), 20)
        total = len(sheets)
        if pager:
            sheets = sheets[pager["skip"]:pager["skip"] + pager["per_page"]]
        query = {k: v[-1].decode() for k, v in self.request.query_arguments.items() if k not in ("page", "all")}
        await self.render_or_pdf(
            "result_sheets.html", "marksheets.pdf",
            **self.sheets_context(
                sheets=sheets, exam=exam, title="মার্কশিট", pager=pager, sheet_total=total, show_all=show_all,
                all_url=self.request.path + "?" + urlencode({**query, "all": 1}),
                paged_url=self.request.path + "?" + urlencode(query),
                issued=fmt_local(utcnow()).split()[0],
                back_url="/admin/results?" + urlencode(
                    {"exam": exam_title, "class_name": class_name, "group": group, "section": section})))


class AdminResultSheetHandler(AdminResultsBase):
    """One student's marksheet."""
    @require_role("admin")
    async def get(self, student_id):
        student = await self.db.students.find_one({"student_id": student_id})
        if not student:
            self.flash("এই আইডির শিক্ষার্থী পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/students")
        exam_title = self.get_query_argument("exam", "")
        if not exam_title:
            docs = await self.db.results.find({"student_id": student_id}).to_list(None)
            history = build_exam_history(docs, await self.exam_years(), student.get("optional_subject"))
            exam_title = next(iter(history), "")
        rows = await self.class_rows(student["current_class"], exam_title) if exam_title else []
        rows = [r for r in rows if r["student"]["student_id"] == student_id and r["has_result"]]
        if not rows:
            self.flash("এই শিক্ষার্থীর এই পরীক্ষার কোনো ফলাফল পাওয়া যায়নি।", "warning")
            return self.redirect(f"/admin/student/view/{student_id}")
        exam = await self.db.exams.find_one({"title": exam_title})
        await self.render_or_pdf("result_sheets.html", f"marksheet-{student_id}.pdf",
                                 **self.sheets_context(sheets=rows, exam=exam, title="মার্কশিট",
                                                       issued=fmt_local(utcnow()).split()[0],
                                                       back_url=f"/admin/student/view/{student_id}"))


class AdminResultSummaryHandler(AdminResultsBase):
    """Class result list / tabulation sheet with merit positions."""
    @require_role("admin")
    async def get(self):
        exam_title = self.get_query_argument("exam", "")
        exam = await self.db.exams.find_one({"title": exam_title})
        if not exam:
            self.flash("পরীক্ষাটি পাওয়া যায়নি।", "danger")
            return self.redirect("/admin/results")
        class_name, group, section = self.selection()
        groups = [g for g in await self.collect(class_name, section, exam_title, group) if g["rows"]]
        await self.render_or_pdf("result_summary.html", "result-list.pdf", **self.sheets_context(
            groups=groups, exam=exam, section=section, group=group, issued=fmt_local(utcnow()).split()[0],
            back_url="/admin/results?" + urlencode(
                {"exam": exam_title, "class_name": class_name, "group": group, "section": section})))


# ---------------------------------------------------------------------------
# Admin: exams
# ---------------------------------------------------------------------------
class AdminExamsHandler(BaseHandler):
    @require_role("admin")
    async def post(self):
        title = self.body("title")
        target_class = self.body("target_class", "Universal")
        year = parse_mark(self.body("year", str(settings.CURRENT_YEAR)))
        class_map = await self.class_subjects()

        if not title or not year or (target_class != "Universal" and target_class not in class_map):
            self.flash("পরীক্ষার নাম, সঠিক সাল ও শ্রেণির পরিধি দিন।", "danger")
        else:
            try:
                await self.db.exams.insert_one({"title": title, "year": year, "target_class": target_class})
                self.flash(f"পরীক্ষা নিবন্ধিত হয়েছে: ‘{title}’ ({year})", "success")
            except DuplicateKeyError:
                self.flash(f"‘{title}’ নামে পরীক্ষা আগেই আছে।", "warning")
        self.redirect("/admin/students")


# ---------------------------------------------------------------------------
# Admin: teachers
# ---------------------------------------------------------------------------
class AdminTeachersHandler(BaseHandler):
    @require_role("admin")
    async def get(self):
        all_teachers = await self.db.teachers.find({}).sort("teacher_id", 1).to_list(None)
        search_query = self.get_query_argument("q", "").strip()
        shown = all_teachers
        if search_query:
            needle = search_query.lower()
            shown = [t for t in all_teachers if needle in " ".join(
                str(t.get(k, "")) for k in ("teacher_id", "name", "phone")).lower()]
        pager = self.paginate(len(shown), 12)
        teachers = shown[pager["skip"]:pager["skip"] + pager["per_page"]]
        class_subjects = await self.class_subjects()
        self.render_page("admin_teachers.html", teachers=teachers, all_teachers=all_teachers, pager=pager,
                         search_query=search_query,
                         class_subjects=class_subjects, class_sections=await self.class_sections(),
                         class_subjects_names={c: [x["name"] for x in subs] for c, subs in class_subjects.items()})

    @require_role("admin")
    async def post(self):
        if self.body("add_teacher"):
            name, phone = self.body("name"), self.body("phone")
            password = self.get_body_argument("password", "")
            problems = password_problems(password)
            if not name or not phone:
                problems.append("নাম ও ফোন নম্বর আবশ্যক।")
            if problems:
                self.flash(" ".join(problems), "danger")
                return self.redirect("/admin/teachers")

            password_hash = await run_blocking(hash_password, password)
            for _ in range(5):
                teacher_id = await self.next_id("teacher", "TCH", 101)
                try:
                    await self.db.teachers.insert_one({
                        "teacher_id": teacher_id, "name": name, "phone": phone, "is_active": True,
                        "password_hash": password_hash, "assignments": [], "created_at": utcnow()})
                    break
                except DuplicateKeyError:
                    continue
            else:
                self.flash("শিক্ষক আইডি তৈরি করা যায়নি, আবার চেষ্টা করুন।", "danger")
                return self.redirect("/admin/teachers")
            self.flash(f"শিক্ষকের অ্যাকাউন্ট তৈরি হয়েছে। আইডি: {teacher_id}", "success")

        elif self.body("add_assignment"):
            teacher_id = self.body("teacher_id")
            class_name, section, subject_name = (self.body("class_name"), self.body("section"),
                                                 self.body("subject_name"))
            if not class_name and self.body("assignment"):       # old combined "class::subject" form
                class_name, _, subject_name = self.body("assignment").partition("::")
            teacher = await self.db.teachers.find_one({"teacher_id": teacher_id})
            subjects = (await self.class_subjects()).get(class_name, [])
            sections = (await self.class_sections()).get(class_name, [])
            if (not teacher or subject_name not in {s["name"] for s in subjects}
                    or (section and section not in sections)):
                self.flash("শিক্ষক, শ্রেণি, শাখা বা বিষয়টি সঠিক নয়।", "danger")
                return self.redirect("/admin/teachers")

            label = f"শ্রেণি {class_name}" + (f" ({section} শাখা)" if section else "")
            current = teacher.get("assignments", [])
            same = [a for a in current
                    if a["class_name"] == class_name and a["subject_name"] == subject_name]
            have = {a.get("section") or "" for a in same}
            if section in have:
                self.flash("এই বরাদ্দ শিক্ষকের জন্য আগেই আছে।", "warning")
            elif "" in have:
                self.flash(f"{teacher['name']}-এর শ্রেণি {class_name}-এর {subject_name} সব শাখার জন্যই বরাদ্দ আছে।", "warning")
            else:
                if not section:        # "all sections" replaces any single-section entries
                    current = [a for a in current if a not in same]
                current = current + [{"class_name": class_name, "section": section, "subject_name": subject_name}]
                await self.db.teachers.update_one({"teacher_id": teacher_id}, {"$set": {"assignments": current}})
                self.flash(f"{teacher['name']}-কে {label}-এর {subject_name} বরাদ্দ করা হয়েছে।", "success")
        self.redirect(self.safe_next("/admin/teachers"))


class AdminEditTeacherHandler(BaseHandler):
    """Profile (name, phone, password, active/blocked) and the classes/sections/subjects a teacher may mark."""
    async def _load(self, teacher_id):
        teacher = await self.db.teachers.find_one({"teacher_id": teacher_id})
        if not teacher:
            self.flash("এই আইডির শিক্ষক পাওয়া যায়নি।", "danger")
            self.redirect("/admin/teachers")
        return teacher

    @require_role("admin")
    async def get(self, teacher_id):
        teacher = await self._load(teacher_id)
        if not teacher:
            return
        class_subjects = await self.class_subjects()
        self.render_page("edit_teacher.html", teacher=teacher, class_sections=await self.class_sections(),
                         class_subjects_names={c: [x["name"] for x in subs] for c, subs in class_subjects.items()})

    @require_role("admin")
    async def post(self, teacher_id):
        teacher = await self._load(teacher_id)
        if not teacher:
            return
        name, phone = self.body("name"), self.body("phone")
        is_active = self.body("is_active") == "1"
        new_password = self.get_body_argument("password", "")
        problems = []
        if not name or not phone:
            problems.append("নাম ও ফোন নম্বর আবশ্যক।")
        if len(name) > 80 or len(phone) > 30:
            problems.append("নাম বা ফোন নম্বর অনেক বড়।")
        if new_password:
            problems += password_problems(new_password)
        if problems:
            self.flash(" ".join(problems), "danger")
            return self.redirect(f"/admin/teacher/edit/{teacher_id}")
        update = {"name": name, "phone": phone, "is_active": is_active}
        if new_password:
            update["password_hash"] = await run_blocking(hash_password, new_password)
        await self.db.teachers.update_one({"teacher_id": teacher_id}, {"$set": update})
        self.flash(f"{teacher_id}-এর তথ্য হালনাগাদ করা হয়েছে।", "success")
        self.redirect(f"/admin/teacher/edit/{teacher_id}")


class AdminDeleteTeacherHandler(BaseHandler):
    @require_role("admin")
    async def post(self, teacher_id):
        result = await self.db.teachers.delete_one({"teacher_id": teacher_id})
        if result.deleted_count:
            await self.db.login_attempts.delete_one({"key": f"teacher:{teacher_id.lower()}"})
            self.flash(f"শিক্ষক {teacher_id} মুছে ফেলা হয়েছে। (তাঁর দেওয়া নম্বর অপরিবর্তিত আছে।)", "info")
        else:
            self.flash("এই আইডির শিক্ষক পাওয়া যায়নি।", "danger")
        self.redirect("/admin/teachers")


class AdminDeleteAssignmentHandler(BaseHandler):
    @require_role("admin")
    async def post(self):
        teacher_id, class_name = self.body("teacher_id"), self.body("class_name")
        section, subject_name = self.body("section"), self.body("subject_name")
        teacher = await self.db.teachers.find_one({"teacher_id": teacher_id})
        if teacher:
            kept = [a for a in teacher.get("assignments", [])
                    if not (a["class_name"] == class_name and a["subject_name"] == subject_name
                            and (a.get("section") or "") == section)]
            if len(kept) != len(teacher.get("assignments", [])):
                await self.db.teachers.update_one({"teacher_id": teacher_id}, {"$set": {"assignments": kept}})
                self.flash("বিষয়ের অনুমতি বাতিল করা হয়েছে।", "info")
        self.redirect(self.safe_next("/admin/teachers"))


# ---------------------------------------------------------------------------
# Notices
# ---------------------------------------------------------------------------
class NoticesHandler(BaseHandler):
    @require_role("student", "teacher", "admin")
    async def get(self):
        class_map = await self.class_subjects()
        selected_class = self.get_query_argument("class", "All")
        if selected_class not in class_map:
            selected_class = "All"
        conds = [] if selected_class == "All" else [{"target_class": {"$in": ["All", selected_class]}}]
        search_query = self.get_query_argument("q", "").strip()
        if search_query:
            pattern = {"$regex": re.escape(search_query), "$options": "i"}
            conds.append({"$or": [{"title": pattern}, {"content": pattern}]})
        query = {"$and": conds} if len(conds) > 1 else (conds[0] if conds else {})
        pager = self.paginate(await self.db.notices.count_documents(query), 15)
        notices = await self.db.notices.find(query).sort("created_at", -1).skip(pager["skip"]) \
            .limit(pager["per_page"]).to_list(None)
        self.render_page("notices.html", notices=notices, selected_class=selected_class,
                         all_classes=list(class_map), pager=pager, search_query=search_query)

    @require_role("admin")
    async def post(self):
        title, content = self.body("title"), self.body("content")
        target_class = self.body("target_class", "All")
        priority = self.body("priority", "Normal")
        if not title or not content or priority not in PRIORITIES or (
                target_class != "All" and target_class not in await self.class_subjects()):
            self.flash("নোটিশের শিরোনাম, বিবরণ ও সঠিক লক্ষ্য শ্রেণি দিন।", "danger")
            return self.redirect("/notices")
        now = utcnow()
        await self.db.notices.insert_one({
            "title": title, "content": content, "target_class": target_class,
            "target_group": self.body("target_group", "All"), "priority": priority,
            "date": now.strftime("%Y-%m-%d"), "created_at": now, "posted_by": self.user["username"]})
        self.flash("নোটিশ প্রকাশ করা হয়েছে।", "success")
        self.redirect("/notices")


class DeleteNoticeHandler(BaseHandler):
    @require_role("admin")
    async def post(self, notice_id):
        from bson import ObjectId
        from bson.errors import InvalidId
        try:
            result = await self.db.notices.delete_one({"_id": ObjectId(notice_id)})
        except InvalidId:
            result = None
        if result and result.deleted_count:
            self.flash("নোটিশটি মুছে ফেলা হয়েছে।", "info")
        else:
            self.flash("নোটিশটি পাওয়া যায়নি।", "danger")
        self.redirect("/notices")


# ---------------------------------------------------------------------------
# Admin: marks change history (who changed which mark, and when)
# ---------------------------------------------------------------------------
class AdminAuditLogHandler(BaseHandler):
    @require_role("admin")
    async def get(self):
        q = self.get_query_argument("q", "").strip()
        exam = self.get_query_argument("exam", "").strip()
        conds = []
        if q:
            pattern = {"$regex": re.escape(q), "$options": "i"}
            conds.append({"$or": [{"student_id": pattern}, {"changed_by": pattern},
                                  {"subject_name": pattern}]})
        if exam:
            conds.append({"exam_title": exam})
        query = {"$and": conds} if len(conds) > 1 else (conds[0] if conds else {})
        pager = self.paginate(await self.db.result_audit.count_documents(query), 30)
        entries = await self.db.result_audit.find(query).sort("at", -1).skip(pager["skip"]) \
            .limit(pager["per_page"]).to_list(None)
        for e in entries:
            e["at_text"] = fmt_local(e["at"])
            labels = e.get("labels", {})
            show = lambda parts: ("—" if parts is None else
                                  ", ".join(f"{labels.get(k, k)} {v}" for k, v in parts.items()))
            e["old_text"], e["new_text"] = show(e.get("old_parts")), show(e.get("new_parts"))
        exams = [x["title"] for x in await self.db.exams.find({}).sort("title", 1).to_list(None)]
        self.render_page("admin_audit.html", entries=entries, pager=pager, search_query=q,
                         selected_exam=exam, exams=exams)
