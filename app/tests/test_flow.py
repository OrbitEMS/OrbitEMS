"""End-to-end test: manage.py commands + the real Tornado server over HTTP.

Uses an in-memory MongoDB mock (mongomock) so no database is needed:
    pip install -r requirements-dev.txt
    python -m unittest discover -s tests -v
"""
import asyncio
import os
import re
import sys
import threading
import unittest
from unittest import mock

os.environ.setdefault("EMS_COOKIE_SECRET", "test-secret-not-for-production")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mongomock
import requests
from mongomock_motor import AsyncMongoMockClient
from tornado.httpserver import HTTPServer
from tornado.netutil import bind_sockets

import manage
import security
import settings
from app import make_app
from db import ensure_indexes_sync

security.ITERATIONS = 1000  # fast hashing for tests only


class Server:
    def __init__(self, db):
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            sockets = bind_sockets(0, "127.0.0.1")
            self.port = sockets[0].getsockname()[1]
            self.http = HTTPServer(make_app(db))
            self.http.add_sockets(sockets)
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        ready.wait(5)
        self.base = f"http://127.0.0.1:{self.port}"

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)


class Browser:
    """requests.Session that handles Tornado's XSRF token like a browser form would."""

    def __init__(self, base):
        self.base, self.s = base, requests.Session()

    def get(self, path, **kw):
        return self.s.get(self.base + path, allow_redirects=False, **kw)

    def follow(self, path):
        return self.s.get(self.base + path)

    def post(self, path, data=None, xsrf=True, follow=True):
        data = dict(data or {})
        if xsrf:
            if "_xsrf" not in self.s.cookies:
                self.s.get(self.base + "/student/login")
            data["_xsrf"] = self.s.cookies["_xsrf"]
        return self.s.post(self.base + path, data=data, allow_redirects=follow)


class FlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sync_client = mongomock.MongoClient()
        cls.sync_db = cls.sync_client["ems_test"]
        ensure_indexes_sync(cls.sync_db)
        cls.get_db_patch = mock.patch.object(manage, "get_db", return_value=cls.sync_db)
        cls.get_db_patch.start()

        # CLI: reference + demo data, then the superuser, exactly as an operator would.
        manage.cmd_seed(mock.Mock(demo=True))
        with mock.patch.dict(os.environ, {"EMS_SUPERUSER_PASSWORD": "S3cure-pass!"}):
            manage.cmd_createsuperuser(mock.Mock(noinput=True, username="boss"))

        async_db = AsyncMongoMockClient(mock_mongo_client=cls.sync_client)["ems_test"]
        cls.server = Server(async_db)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.get_db_patch.stop()

    def browser(self):
        return Browser(self.server.base)

    def login(self, role_path, **creds):
        b = self.browser()
        r = b.post(role_path, creds)
        return b, r

    # ------------------------------------------------------------------ CLI
    def test_00_superuser_cli(self):
        admin = self.sync_db.admins.find_one({"username": "boss"})
        self.assertTrue(admin["is_superuser"])
        self.assertNotIn("S3cure-pass!", str(admin))
        self.assertTrue(admin["password_hash"].startswith("pbkdf2_sha256$"))

        # duplicate / weak passwords are refused
        with mock.patch.dict(os.environ, {"EMS_SUPERUSER_PASSWORD": "S3cure-pass!"}), \
                self.assertRaises(SystemExit):
            manage.cmd_createsuperuser(mock.Mock(noinput=True, username="boss"))
        with mock.patch.dict(os.environ, {"EMS_SUPERUSER_PASSWORD": "12345678"}), \
                self.assertRaises(SystemExit):
            manage.cmd_createsuperuser(mock.Mock(noinput=True, username="other"))

    def test_01_superuser_interactive_prompts(self):
        answers = iter(["terminal_admin"])
        passwords = iter(["short", "12345678", "Good-pass-1", "mismatch", "Good-pass-1", "Good-pass-1"])
        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("builtins.input", lambda prompt="": next(answers)), \
                mock.patch("getpass.getpass", lambda prompt="": next(passwords)):
            manage.cmd_createsuperuser(mock.Mock(noinput=False, username=None))
        self.assertIsNotNone(self.sync_db.admins.find_one({"username": "terminal_admin"}))
        b, r = self.login("/admin/login", username="terminal_admin", password="Good-pass-1")
        self.assertIn("Students Directory", r.text)

    # ------------------------------------------------------------ security
    def test_10_access_control_and_csrf(self):
        b = self.browser()
        for path, login in [("/admin/students", "/admin/login"), ("/admin/teachers", "/admin/login"),
                            ("/marks-entry", "/teacher/login"), ("/student/portal", "/student/login"),
                            ("/notices", "/student/login"), ("/admin/admit-card/STD-1001", "/admin/login")]:
            r = b.get(path)
            self.assertEqual((r.status_code, r.headers["Location"]), (302, login), path)

        self.assertEqual(b.post("/admin/login", {"username": "boss", "password": "S3cure-pass!"},
                                xsrf=False).status_code, 403)

        _, r = self.login("/admin/login", username="boss", password="wrong")
        self.assertIn("Invalid Master Credentials!", r.text)
        _, r = self.login("/student/login", student_id="STD-9999", password="x")
        self.assertIn("Invalid Student ID or Password!", r.text)

        # teacher / student sessions can't reach admin pages
        t, _ = self.login("/teacher/login", teacher_id="TCH-101", password="teacherpass123")
        self.assertEqual(t.get("/admin/students").headers["Location"], "/admin/login")
        self.assertEqual(t.post("/admin/exams", {"title": "x", "year": "2026"}, follow=False).status_code, 302)
        self.assertIsNone(self.sync_db.exams.find_one({"title": "x"}))

        # forged session cookie is rejected
        b2 = self.browser()
        b2.s.cookies.set("ems_session", '"2|1:0|10:1|11:ems_session|0:|deadbeef"')
        self.assertEqual(b2.get("/admin/students").status_code, 302)

    # --------------------------------------------------------- full journey
    def test_20_full_journey(self):
        year = settings.CURRENT_YEAR
        exam = f"Annual Examination {year}"
        old_exam = f"Class 10 Assessment {year - 1}"

        admin, r = self.login("/admin/login", username="boss", password="S3cure-pass!")
        self.assertIn("Admin Master Dashboard", r.text)

        # ---- teacher + student management (IDs continue after the demo data)
        r = admin.post("/admin/teachers", {"add_teacher": "1", "name": "Ms. Sultana",
                                           "password": "tpass123", "phone": "01900000000"})
        self.assertIn("TCH-102", r.text)
        r = admin.post("/admin/teachers", {"add_assignment": "1", "teacher_id": "TCH-102",
                                           "assignment": "6::Bangla"})
        self.assertIn("Assigned Bangla (Class 6) to Ms. Sultana", r.text)
        r = admin.post("/admin/teachers", {"add_assignment": "1", "teacher_id": "TCH-102",
                                           "assignment": "6::Bangla"})
        self.assertIn("Assignment already exists", r.text)
        r = admin.post("/admin/teachers", {"add_assignment": "1", "teacher_id": "TCH-102",
                                           "assignment": "6::Nonexistent"})
        self.assertIn("Unknown teacher, class or subject", r.text)

        r = admin.post("/admin/students", {
            "add_student": "1", "name": "<script>alert(1)</script>", "password": "newpass1",
            "phone": "017", "dob": "2011-01-01", "father_name": "F", "mother_name": "M",
            "current_class": "10", "group": "Science"})
        self.assertIn("STD-1003", r.text)
        self.assertNotIn("<script>alert(1)</script>", r.text)           # autoescaped
        self.assertIn("&lt;script&gt;", r.text)
        r = admin.post("/admin/students", {"add_student": "1", "name": "N", "password": "abc",
                                           "phone": "1", "dob": "2011-01-01", "father_name": "F",
                                           "mother_name": "M", "current_class": "99", "group": "G"})
        self.assertIn("Choose a valid class", r.text)

        r = admin.follow("/admin/students?show_all=1")
        self.assertIn("STD-1001", r.text)
        self.assertNotIn("pbkdf2", r.text)
        self.assertNotIn("pass123", r.text)                              # no password display any more
        r = admin.follow("/admin/students?q=tanvir")
        self.assertIn("STD-1002", r.text)
        self.assertNotIn("STD-1001", r.text)
        r = admin.follow("/admin/students?class_name=6")
        self.assertIn("STD-1001", r.text)
        self.assertNotIn("STD-1002", r.text)

        # ---- teacher marks entry: scope + lock + validation
        teacher, r = self.login("/teacher/login", teacher_id="TCH-101", password="teacherpass123")
        self.assertIn("Teacher Session: Dr. Rafiqul Islam", r.text)
        r = teacher.follow(f"/marks-entry?class_name=10&exam_title={exam}&subject_name=Physics")
        self.assertIn("STD-1002", r.text)
        r = teacher.follow("/marks-entry?class_name=6")                  # not one of his classes
        self.assertNotIn("STD-1001", r.text)

        def marks(**extra):
            base = {"target_class": "10", "exam_title": exam, "subject_name": "Physics", "full_marks": "100",
                    "has_mcq": "1", "has_practical": "1"}
            base.update(extra)
            return base

        r = teacher.post("/marks-entry", marks(**{"theory_STD-1002": "45", "mcq_STD-1002": "20",
                                                 "practical_STD-1002": "20", "theory_STD-1003": "1",
                                                 "mcq_STD-1003": "1", "practical_STD-1003": "1"}))
        self.assertIn("Marks saved for &#39;Physics&#39;", r.text)

        r = teacher.post("/marks-entry", marks(subject_name="Chemistry"))        # not assigned
        self.assertIn("Unauthorized operation!", r.text)
        r = teacher.post("/marks-entry", marks(exam_title=old_exam))             # past year
        self.assertIn("Lock Policy", r.text)
        r = teacher.post("/marks-entry", marks(**{"theory_STD-1002": "99", "mcq_STD-1002": "20"}))
        self.assertIn("above full marks", r.text)
        r = teacher.post("/marks-entry", marks(**{"theory_STD-1002": "abc"}))
        self.assertIn("whole numbers", r.text)
        self.assertEqual(self.sync_db.results.count_documents({"subject_name": "Chemistry"}), 0)
        # failed submissions did not clobber the saved Physics marks
        saved = self.sync_db.results.find_one({"student_id": "STD-1002", "subject_name": "Physics"})
        self.assertEqual(saved["data"]["theory"], 45)

        r = teacher.post("/marks-entry", marks(subject_name="General Mathematics", has_practical="",
                                              **{"theory_STD-1002": "60", "mcq_STD-1002": "20"}))
        self.assertIn("Marks saved", r.text)
        # saved marks are prefilled when the roster is reopened
        r = teacher.follow(f"/marks-entry?class_name=10&exam_title={exam}&subject_name=Physics")
        self.assertRegex(r.text, r'name="theory_STD-1002"[^>]*value="45"')

        # ---- admin enters the rest, incl. the additional subject
        def admin_marks(subject, **fields):
            data = {"target_class": "10", "exam_title": exam, "subject_name": subject,
                    "full_marks": "100", "has_mcq": "", "has_practical": ""}
            data.update(fields)
            r = admin.post("/marks-entry", data)
            self.assertIn("Marks saved", r.text, subject)

        admin_marks("Bangla", has_mcq="1", **{"theory_STD-1002": "50", "mcq_STD-1002": "25"})
        admin_marks("English", **{"theory_STD-1002": "55"})
        admin_marks("Chemistry", has_mcq="1", has_practical="1",
                    **{"theory_STD-1002": "30", "mcq_STD-1002": "15", "practical_STD-1002": "15"})
        admin_marks("Higher Mathematics (Additional)", has_mcq="1", has_practical="1", is_optional="1",
                    **{"theory_STD-1002": "35", "mcq_STD-1002": "17", "practical_STD-1002": "18"})

        # Class 6 'simple' subject (the old Flask code saved these as 0)
        data = {"target_class": "6", "exam_title": exam, "subject_name": "English", "full_marks": "100",
                "theory_STD-1001": "77"}
        self.assertIn("Marks saved", admin.post("/marks-entry", data).text)

        # ---- student portal + admin view show the same computed GPA
        student, r = self.login("/student/login", student_id="STD-1002", password="pass123")
        self.assertIn("Tanvir Ahmed", r.text)
        # (4.0 + 3.0 + 5.0 + 5.0 + 3.5) / 5 = 4.10, + (4.0-2.0)/5 for the additional subject = 4.50
        self.assertIn("GPA: 4.50", r.text)
        r = admin.follow("/admin/student/view/STD-1002")
        self.assertIn("GPA: 4.50", r.text)
        self.assertNotIn("Account Password", r.text)

        s6, r = self.login("/student/login", student_id="STD-1001", password="pass123")
        self.assertRegex(r.text, r"<strong>77</strong>")

        # student can't write marks
        r = student.post("/marks-entry", marks(), follow=False)
        self.assertEqual(r.headers["Location"], "/teacher/login")

        # ---- edit: blank password keeps it, new password replaces it, inactive blocks login
        form = {"name": "Tanvir Ahmed", "password": "", "phone": "01822000222", "dob": "2010-08-20",
                "father_name": "Rafiqul Islam", "mother_name": "Nasima Begum",
                "current_class": "10", "group": "Science", "status": "Active"}
        admin.post("/admin/student/edit/STD-1002", form)
        self.login("/student/login", student_id="STD-1002", password="pass123")  # still valid
        admin.post("/admin/student/edit/STD-1002", {**form, "password": "brandnew9"})
        _, r = self.login("/student/login", student_id="STD-1002", password="pass123")
        self.assertIn("Invalid Student ID", r.text)
        b, r = self.login("/student/login", student_id="STD-1002", password="brandnew9")
        self.assertIn("Tanvir Ahmed", r.text)
        admin.post("/admin/student/edit/STD-1002", {**form, "status": "Inactive"})
        self.assertEqual(student.get("/student/portal").status_code, 302)       # live session dropped
        _, r = self.login("/student/login", student_id="STD-1002", password="brandnew9")
        self.assertIn("inactive", r.text)

        # ---- admit card, notices, exams
        r = admin.follow("/admin/admit-card/STD-1002")
        self.assertIn("প্রবেশপত্র", r.text)
        self.assertIn("Physics", r.text)
        self.assertNotIn("পরীক্ষার রুটিন", r.text)
        # Admit Card section page + results page has no admit card button
        r = admin.follow("/admin/admit-card-section?class_name=10")
        self.assertEqual(r.status_code, 200)
        self.assertIn("/admin/admit-card/STD-1002", r.text)
        r = admin.follow("/admin/results?class_name=10")
        self.assertNotIn("/admin/admit-cards", r.text)

        r = admin.post("/notices", {"title": "Holiday", "content": "School closed", "target_class": "10",
                                    "target_group": "All", "priority": "High"})
        self.assertIn("Notice published", r.text)
        r = s6.follow("/notices?class=10")
        self.assertIn("School closed", r.text)
        self.assertNotIn("Post New Notice", r.text)                              # admin-only
        self.assertEqual(s6.post("/notices", {"title": "x", "content": "y"}, follow=False).status_code, 302)
        self.assertIn("No notices", s6.follow("/notices?class=6").text)

        r = admin.post("/admin/exams", {"title": "Mid Term", "year": str(year), "target_class": "Universal"})
        self.assertIn("Registered Exam Title", r.text)
        r = admin.post("/admin/exams", {"title": "Mid Term", "year": str(year), "target_class": "Universal"})
        self.assertIn("already exists", r.text)

        # ---- revoke assignment + delete student (cascade) + logout
        r = admin.post("/admin/teacher/delete-assignment",
                       {"teacher_id": "TCH-102", "class_name": "6", "subject_name": "Bangla"})
        self.assertIn("Subject assignment revoked", r.text)
        admin.post("/admin/student/delete/STD-1002")
        self.assertEqual(self.sync_db.results.count_documents({"student_id": "STD-1002"}), 0)
        self.assertIsNone(self.sync_db.students.find_one({"student_id": "STD-1002"}))

        admin.post("/logout")
        self.assertEqual(admin.get("/admin/students").status_code, 302)

    def test_30_changepassword_cli(self):
        with mock.patch("getpass.getpass", side_effect=["Another-pass-9", "Another-pass-9"]):
            manage.cmd_changepassword(mock.Mock(username="boss"))
        _, r = self.login("/admin/login", username="boss", password="S3cure-pass!")
        self.assertIn("Invalid Master Credentials!", r.text)
        _, r = self.login("/admin/login", username="boss", password="Another-pass-9")
        self.assertIn("Students Directory", r.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
