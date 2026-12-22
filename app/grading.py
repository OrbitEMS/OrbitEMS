"""Grading engine.

A subject's number structure is a list of components, each with its own maximum
(e.g. Theory 50 + MCQ 25 + Practical 25, or Written 70 + Oral 10 + Class test 20).
Full marks is always the sum of the components.
"""

import re

PASS_PERCENT = 0.33
LEGACY_LABELS = {"marks": "নম্বর", "theory": "তত্ত্বীয়", "mcq": "এমসিকিউ", "practical": "ব্যবহারিক"}


def subject_components(subject):
    """[{key, label, max}] for a subject; older subjects (has_mcq / has_practical flags)
    are converted using the split the old pass rules assumed (70/30 and 50/25/25)."""
    comps = subject.get("components")
    if comps:
        return [{"key": c["key"], "label": c["label"], "max": int(c["max"])} for c in comps]
    full = int(subject.get("full_marks", 100))
    mcq, prac = subject.get("has_mcq"), subject.get("has_practical")
    if mcq and prac:
        theory, m = round(full * 0.50), round(full * 0.25)
        split = [("theory", theory), ("mcq", m), ("practical", full - theory - m)]
    elif mcq:
        theory = round(full * 0.70)
        split = [("theory", theory), ("mcq", full - theory)]
    elif prac:
        theory = round(full * 0.75)
        split = [("theory", theory), ("practical", full - theory)]
    else:
        split = [("marks", full)]
    return [{"key": k, "label": LEGACY_LABELS[k], "max": v} for k, v in split]


def result_parts(data):
    """{component key: marks} from a saved result (new `parts` format or the old flat keys)."""
    if "parts" in data:
        return dict(data["parts"])
    return {k: data[k] for k in LEGACY_LABELS if k in data}


GPA_BANDS = [(5.00, "A+"), (4.00, "A"), (3.50, "A-"), (3.00, "B"), (2.00, "C"), (1.00, "D"), (0.0, "F")]
GRADE_SCALE = [("A+", "৮০ – ১০০", "5.00"), ("A", "৭০ – ৭৯", "4.00"), ("A-", "৬০ – ৬৯", "3.50"),
               ("B", "৫০ – ৫৯", "3.00"), ("C", "৪০ – ৪৯", "2.00"), ("D", "৩৩ – ৩৯", "1.00"),
               ("F", "০ – ৩২", "0.00")]


def letter_for_gpa(gpa):
    """Letter grade for a final GPA (5.00 = A+, 4.00-4.99 = A, 3.50-3.99 = A- ...)."""
    for floor, letter in GPA_BANDS:
        if gpa >= floor:
            return letter
    return "F"


def remark_for(gpa, failed, complete=True):
    """Short Bangla remark printed on the marksheet."""
    if not complete:
        return "ফলাফল অসম্পূর্ণ — কিছু বিষয়ের নম্বর এখনো প্রবেশ করানো হয়নি।"
    if failed:
        return "এক বা একাধিক বিষয়ে উত্তীর্ণ হতে পারেনি। পরবর্তী পরীক্ষায় আরও মনোযোগী হওয়া প্রয়োজন।"
    if gpa >= 5.0:
        return "অসাধারণ ফলাফল! এই ধারা বজায় রাখুন।"
    if gpa >= 4.0:
        return "অত্যন্ত ভালো ফলাফল। চালিয়ে যান।"
    if gpa >= 3.5:
        return "ভালো ফলাফল। আরও উন্নতির সুযোগ আছে।"
    if gpa >= 3.0:
        return "সন্তোষজনক ফলাফল। দুর্বল বিষয়গুলোতে আরও মনোযোগ দিন।"
    return "উত্তীর্ণ। ফলাফল আরও ভালো করার জন্য নিয়মিত অনুশীলন করুন।"


def parts_list(info):
    """[{label, got, max, low}] - the number split of one processed subject (for the marksheet)."""
    comps = info.get("components") or subject_components(info)
    parts = result_parts(info)
    return [{"label": c["label"], "got": parts.get(c["key"], 0), "max": c["max"],
             "low": len(comps) > 1 and parts.get(c["key"], 0) < PASS_PERCENT * c["max"]} for c in comps]


def evaluate_subject(subject_data):
    if "components" in subject_data:
        full_marks = subject_data["full_marks"]
        parts = subject_data.get("parts", {})
        comps = subject_data["components"]
        obtained = sum(parts.get(c["key"], 0) for c in comps)
        passed = True
        if len(comps) > 1:
            passed = all(parts.get(c["key"], 0) >= PASS_PERCENT * c["max"] for c in comps)
        return _grade(obtained, full_marks, passed)
    return _evaluate_legacy(subject_data)


def _grade(obtained, full_marks, passed):
    percentage = (obtained / full_marks) * 100 if full_marks > 0 else 0
    if percentage < 33:
        passed = False
    status = "Pass" if passed else "Fail"
    if not passed:
        return {"obtained": obtained, "full_marks": full_marks, "grade": "F", "gp": 0.00, "status": status}

    if percentage >= 80: grade, gp = "A+", 5.00
    elif percentage >= 70: grade, gp = "A", 4.00
    elif percentage >= 60: grade, gp = "A-", 3.50
    elif percentage >= 50: grade, gp = "B", 3.00
    elif percentage >= 40: grade, gp = "C", 2.00
    elif percentage >= 33: grade, gp = "D", 1.00
    else: grade, gp = "F", 0.00
    return {"obtained": obtained, "full_marks": full_marks, "grade": grade, "gp": gp, "status": status}


def _evaluate_legacy(subject_data):
    full_marks = subject_data.get("full_marks", 100)
    has_mcq = subject_data.get("has_mcq", False)
    has_practical = subject_data.get("has_practical", False)
    passed = True

    if not has_mcq and not has_practical:
        obtained = subject_data.get("marks", 0)
    else:
        theory = subject_data.get("theory", 0)
        mcq = subject_data.get("mcq", 0)
        practical = subject_data.get("practical", 0)
        obtained = theory + mcq + practical

        if has_mcq and not has_practical:
            if theory < (0.33 * 0.70 * full_marks) or mcq < (0.33 * 0.30 * full_marks):
                passed = False
        elif has_mcq and has_practical:
            if (theory < (0.33 * 0.50 * full_marks)
                    or mcq < (0.33 * 0.25 * full_marks)
                    or practical < (0.33 * 0.25 * full_marks)):
                passed = False

    return _grade(obtained, full_marks, passed)


def build_exam_history(result_docs, exam_years=None, optional_subject=None):
    """Turn per-subject result documents into {exam_title: summary}.

    `optional_subject` limits which "is_optional" row counts as the student's additional subject.
    `result_docs` are rows from the `results` collection (one per student /
    exam / subject). This replaces the block that was copy-pasted in the
    student portal and the admin student view.
    """
    exam_years = exam_years or {}
    grouped = {}
    for doc in result_docs:
        bucket = grouped.setdefault(doc["exam_title"], {"subjects": {}, "optional": None})
        if doc.get("is_optional"):
            # `optional_subject` is the student's own choice (set by the admin in the student
            # edit panel). "" = no optional subject. None = field never set (older records),
            # which keeps the old behaviour of accepting whichever optional row exists.
            if optional_subject is None or doc["subject_name"] == optional_subject:
                bucket["optional"] = doc
        else:
            bucket["subjects"][doc["subject_name"]] = doc["data"]

    history = {}
    # Newest exam year first, then alphabetical.
    for exam_title in sorted(grouped, key=lambda t: (-exam_years.get(t, 0), t)):
        raw = grouped[exam_title]
        processed_subjects = {}
        total_gp = 0.0
        has_failed = False

        for subj_name in sorted(raw["subjects"]):
            subj_data = raw["subjects"][subj_name]
            info = evaluate_subject(subj_data)
            processed_subjects[subj_name] = {**subj_data, **info}
            total_gp += info["gp"]
            if info["status"] == "Fail":
                has_failed = True

        processed_opt = None
        gp_above_2 = 0.0
        if raw["optional"]:
            opt_data = raw["optional"]["data"]
            opt_info = evaluate_subject(opt_data)
            gp_above_2 = max(0.0, opt_info["gp"] - 2.00)
            processed_opt = {**opt_data, **opt_info, "gp_above_2": gp_above_2,
                             "name": raw["optional"]["subject_name"]}

        num_compulsory = len(processed_subjects)
        if has_failed or num_compulsory == 0:
            gpa_without_opt, final_gpa = 0.00, 0.00
        else:
            gpa_without_opt = round(total_gp / num_compulsory, 2)
            final_gpa = (min(5.00, round((total_gp + gp_above_2) / num_compulsory, 2))
                         if processed_opt else gpa_without_opt)

        history[exam_title] = {
            "subjects": processed_subjects,
            "optional_subject": processed_opt,
            "gpa_without_additional": gpa_without_opt,
            "final_gpa": final_gpa,
            "gp_above_2": gp_above_2,
            "has_failed": has_failed,
        }
    return history


# ---------------------------------------------------------------------------
# Result sheets: per-student rows and class / section positions
# ---------------------------------------------------------------------------
def parts_text(info):
    """'তত্ত্বীয় 45 · এমসিকিউ 20' for a processed subject result (empty if it has one part)."""
    comps = info.get("components") or subject_components(info)
    if len(comps) <= 1:
        return ""
    parts = result_parts(info)
    return " · ".join(f"{c['label']} {parts.get(c['key'], 0)}" for c in comps)


def make_row(student, entry, class_order, compulsory):
    """One line of a class result list. `entry` is build_exam_history()[exam] or None."""
    row = {"student": student, "entry": entry, "has_result": bool(entry), "complete": False,
           "failed": False, "gpa": 0.0, "total": 0, "subject_rows": [],
           "position": None, "section_position": None, "class_total": 0, "section_total": 0,
           "full_total": 0, "percent": 0.0, "failed_subjects": [], "highest": {}}
    if not entry:
        return row
    subs = entry["subjects"]
    opt = entry["optional_subject"]
    names = [n for n in class_order if n in subs] + sorted(n for n in subs if n not in class_order)
    row.update(
        complete=set(compulsory) <= set(subs), failed=entry["has_failed"], gpa=entry["final_gpa"],
        total=sum(i["obtained"] for i in subs.values()) + (opt["obtained"] if opt else 0),
        subject_rows=[(n, subs[n], parts_text(subs[n])) for n in names])
    row["full_total"] = sum(i["full_marks"] for i in subs.values()) + (opt["full_marks"] if opt else 0)
    row["percent"] = round(row["total"] * 100 / row["full_total"], 2) if row["full_total"] else 0.0
    row["failed_subjects"] = [n for n in names if subs[n]["grade"] == "F"]
    return row


def attach_highest(rows):
    """Highest mark scored in each subject by anyone in this list (printed beside a student's mark)."""
    best = {}
    for r in rows:
        if not r["has_result"]:
            continue
        for name, info, _ in r["subject_rows"]:
            best[name] = max(best.get(name, 0), info["obtained"])
        opt = r["entry"]["optional_subject"]
        if opt:
            best[opt["name"]] = max(best.get(opt["name"], 0), opt["obtained"])
    for r in rows:
        r["highest"] = best
    return rows


def assign_positions(rows):
    """Merit position in class and in section (only if the student has a section).

    Only students who passed every subject and have all compulsory marks entered get a
    position. Order: higher GPA, then higher total marks, then lower student ID.
    """
    with_result = [r for r in rows if r["has_result"]]
    sections = {}
    for r in with_result:
        sec = r["student"].get("section") or ""
        sections.setdefault(sec, []).append(r)
    for r in with_result:
        r["class_total"] = len(with_result)
        sec = r["student"].get("section") or ""
        r["section_total"] = len(sections[sec]) if sec else 0

    def key(r):
        return (-r["gpa"], -r["total"], r["student"]["student_id"])

    ranked = sorted((r for r in with_result if r["complete"] and not r["failed"]), key=key)
    for i, r in enumerate(ranked, 1):
        r["position"] = i
    for sec, members in sections.items():
        if not sec:
            continue
        for i, r in enumerate(sorted((m for m in members if m["position"]), key=key), 1):
            r["section_position"] = i
    return rows


# ---------------------------------------------------------------------------
# Department (group) subjects and alternative optional subjects
# ---------------------------------------------------------------------------
GROUP_ALIASES = {
    "science": "Science", "বিজ্ঞান": "Science",
    "arts": "Arts", "humanities": "Arts", "মানবিক": "Arts",
    "commerce": "Commerce", "business": "Commerce", "ব্যবসায় শিক্ষা": "Commerce", "ব্যবসায়": "Commerce",
}
GROUPS = ("Science", "Arts", "Commerce")


def normalize_group(value):
    """'science' / 'বিজ্ঞান' -> 'Science'. '' and unknown values (e.g. 'General') -> ''."""
    return GROUP_ALIASES.get((value or "").strip().lower(), "")


def subject_group(subject):
    """'' = common to every student of the class, else Science / Arts / Commerce."""
    return normalize_group(subject.get("group"))


def subject_in_group(subject, student_group):
    """Does a student of `student_group` study this subject at all?"""
    g = subject_group(subject)
    return not g or g == normalize_group(student_group)


def alt_members(subjects, alt_group, student_group):
    """Subjects of one 'either/or' set that this student's department offers (class order)."""
    return [s for s in subjects
            if s.get("alt_group") == alt_group and subject_in_group(s, student_group)]


def student_plan(subjects, student):
    """What one student studies: {"compulsory": [names], "optional": name or "", "offered": [names]}.

    * A subject of another department is skipped.
    * An alternative set ("Biology OR Higher Maths", subjects sharing `alt_group`) gives the student
      one compulsory subject (`student["alt_choices"][alt_group]`, default: the first one) and the
      other member becomes the 4th (additional) subject.
    * A plain optional subject uses `student["optional_subject"]` as before.
    `optional` is "" when the student has no additional subject.
    """
    group = student.get("group")
    chosen = student.get("alt_choices") or {}
    compulsory, alt_optional, offered = [], [], []
    seen_alt = set()
    for s in subjects:
        if not subject_in_group(s, group):
            continue
        alt = s.get("alt_group")
        if alt:
            if alt in seen_alt:
                continue
            seen_alt.add(alt)
            members = [m["name"] for m in alt_members(subjects, alt, group)]
            pick = chosen.get(alt) if chosen.get(alt) in members else members[0]
            compulsory.append(pick)
            alt_optional += [m for m in members if m != pick]
            offered += members
        elif s.get("is_optional"):
            offered.append(s["name"])
        else:
            compulsory.append(s["name"])
    own = student.get("optional_subject")
    plain = [s["name"] for s in subjects if s.get("is_optional") and not s.get("alt_group")
             and subject_in_group(s, group)]
    if own in plain:
        optional = own
    elif alt_optional:
        optional = alt_optional[0]          # exactly one additional subject per student
    else:
        optional = ""
    return {"compulsory": compulsory, "optional": optional, "offered": list(dict.fromkeys(offered + plain))}


def student_takes(subjects, student, subject_name):
    """True if the student sits this subject (as compulsory or as the 4th subject)."""
    plan = student_plan(subjects, student)
    return subject_name in plan["compulsory"] or subject_name == plan["optional"]


def apply_plan(result_docs, subjects, student):
    """Result rows of one student, re-labelled for his department/choices.

    Rows of subjects the student doesn't study are dropped; `is_optional` is set per student
    (needed for alternative subjects, which are compulsory for one student and 4th for another).
    Returns (rows, optional_subject_name_or_None). Subjects that aren't in the class set-up any more
    are left untouched, and a student without any department/alternative set-up keeps the old rule.
    """
    known = {s["name"] for s in subjects}
    plan = student_plan(subjects, student)
    legacy_optional = student.get("optional_subject")          # None = field never set (old record)
    out = []
    for d in result_docs:
        name = d["subject_name"]
        if name not in known:
            out.append(d)
            continue
        if name not in plan["compulsory"] and name != plan["optional"]:
            continue
        meta = next(s for s in subjects if s["name"] == name)
        if meta.get("alt_group"):
            d = {**d, "is_optional": name == plan["optional"]}
        out.append(d)
    if legacy_optional is None and not plan["optional"]:
        return out, None
    return out, plan["optional"]


# ---------------------------------------------------------------------------
# Divisions (Science / Arts / Commerce) - used from class 9 upwards
# ---------------------------------------------------------------------------
GROUP_LABELS_BN = {"Science": "বিজ্ঞান", "Arts": "মানবিক", "Commerce": "ব্যবসায় শিক্ষা"}
DIVISION_FIRST_CLASS = 9          # classes 9-10 and 11-12 choose a division


def class_has_groups(class_name, subjects=()):
    """True if students of this class choose a division: class 9 and above, or any subject of
    the class is tied to a department."""
    name = str(class_name).strip()
    if name.isdigit() and int(name) >= DIVISION_FIRST_CLASS:
        return True
    return any(subject_group(s) for s in subjects)


def group_label(value):
    """'Science' / 'বিজ্ঞান' -> 'বিজ্ঞান'; unknown or common -> ''."""
    return GROUP_LABELS_BN.get(normalize_group(value), "")


def group_regex(group):
    """Case-insensitive regex matching every spelling of one division stored on students."""
    group = normalize_group(group)
    names = sorted({a for a, g in GROUP_ALIASES.items() if g == group} | {group})
    import re as _re
    return "^\\s*(" + "|".join(_re.escape(n) for n in names) + ")\\s*$"


# ---------------------------------------------------------------------------
# Marksheet layout: papers (১ম পত্র / ২য় পত্র) go down the page, not across it
# ---------------------------------------------------------------------------
# A subject is "two-paper" when its parts are named like "১ম পত্র সৃজনশীল" / "২য় পত্র" (or "1st Paper CQ").
# It is printed as ONE main row with a sub-row per paper and a combined row at the end; every other
# part split (সৃজনশীল / বহুনির্বাচনি / ব্যবহারিক ...) stays as a shared column, so all subjects line up.
PAPER_NUMBERS = {"১ম": 1, "প্রথম": 1, "1st": 1, "first": 1, "২য়": 2, "দ্বিতীয়": 2, "2nd": 2, "second": 2,
                 "৩য়": 3, "তৃতীয়": 3, "3rd": 3, "third": 3}
PAPER_TITLES = {1: "১ম পত্র", 2: "২য় পত্র", 3: "৩য় পত্র"}
_PAPER_RE = re.compile(r"^\s*(" + "|".join(map(re.escape, PAPER_NUMBERS)) + r")\s*(?:পত্র|paper)\s*[-–—:,]*\s*(.*)$",
                       re.IGNORECASE)


def split_paper(label):
    """'১ম পত্র সৃজনশীল' -> (1, 'সৃজনশীল'); '২য় পত্র' -> (2, ''); 'সৃজনশীল' -> (0, 'সৃজনশীল')."""
    m = _PAPER_RE.match(label or "")
    if not m:
        return 0, (label or "").strip()
    return PAPER_NUMBERS[m.group(1).lower()], m.group(2).strip()


def _paper_split(info):
    """(components, {paper no: [component, ...]}) - papers is empty unless the subject has 2+ papers."""
    comps = info.get("components") or subject_components(info)
    papers = {}
    for c in comps:
        n, _ = split_paper(c["label"])
        if n:
            papers.setdefault(n, []).append(c)
    return comps, (papers if len(papers) >= 2 else {})


def _column_key(comp, papered):
    """The column a part belongs to: its label, minus the paper prefix in a two-paper subject."""
    return split_paper(comp["label"])[1] if papered and split_paper(comp["label"])[0] else comp["label"]


def marks_columns(infos):
    """Column plan for the marksheet table.

    `infos` = processed subjects (compulsory + 4th) of one student. Returns the ordered unique
    part labels (e.g. ['সৃজনশীল', 'বহুনির্বাচনি', 'ব্যবহারিক']) used by subjects that split their
    number. The paper prefix is dropped, so '১ম পত্র সৃজনশীল' and '২য় পত্র সৃজনশীল' share one column.
    Subjects with a single part need no extra column, so a school that never splits marks gets a
    plain table.
    """
    labels = []
    for info in infos:
        comps, papers = _paper_split(info)
        if len(comps) > 1:
            for c in comps:
                key = _column_key(c, bool(papers))
                if key and key not in labels:
                    labels.append(key)
    return labels


def _cells(comps, parts, labels, papered, flag_low=True):
    """One cell per label column: {'got', 'max', 'low'} or None when `comps` has no such part."""
    out = []
    for label in labels:
        group = [c for c in comps if _column_key(c, papered) == label]
        if not group:
            out.append(None)
            continue
        got, mx = sum(parts.get(c["key"], 0) for c in group), sum(c["max"] for c in group)
        low = flag_low and any(parts.get(c["key"], 0) < PASS_PERCENT * c["max"] for c in group)
        out.append({"got": got, "max": mx, "low": low})
    return out


def part_cells(info, labels):
    """One cell per label column: {'got', 'max', 'low'} or None when the subject has no such part."""
    comps, papers = _paper_split(info)
    if len(comps) <= 1:
        return [None] * len(labels)
    return _cells(comps, result_parts(info), labels, bool(papers))


def subject_lines(info, labels):
    """Printed lines of one subject: [{kind, title, full, got, cells}].

    * one-paper subject: a single line (kind 'single').
    * two-paper subject: a line per paper (kind 'paper', e.g. '১ম পত্র', '২য় পত্র'), then any part that
      belongs to no paper, then the combined line (kind 'total') - the grade and GP belong to that last line.
    """
    comps, papers = _paper_split(info)
    parts = result_parts(info)
    if not papers:
        return [{"kind": "single", "title": "", "full": info.get("full_marks", 0), "got": info.get("obtained", 0),
                 "cells": part_cells(info, labels)}]
    lines = []
    for n in sorted(papers):
        group = papers[n]
        lines.append({"kind": "paper", "title": PAPER_TITLES.get(n, f"{n}ম পত্র"),
                      "full": sum(c["max"] for c in group), "got": sum(parts.get(c["key"], 0) for c in group),
                      "cells": _cells(group, parts, labels, True)})
    in_paper = {c["key"] for g in papers.values() for c in g}
    for c in comps:
        if c["key"] not in in_paper:
            lines.append({"kind": "paper", "title": c["label"], "full": c["max"], "got": parts.get(c["key"], 0),
                          "cells": _cells([c], parts, labels, True)})
    lines.append({"kind": "total", "title": "একত্রে", "full": info.get("full_marks", 0),
                  "got": info.get("obtained", 0), "cells": _cells(comps, parts, labels, True, flag_low=False)})
    return lines
