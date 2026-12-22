"""Printable documents (marksheet, admit card, result list) and division helpers.

Pure rendering tests: they need Jinja2 only (no Tornado / MongoDB), so they run anywhere:
    python -m unittest tests.test_printables
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jinja2

from grading import (GRADE_SCALE, assign_positions, attach_highest, build_exam_history, class_has_groups,
                     group_label, group_regex, letter_for_gpa, make_row, marks_columns, normalize_group,
                     part_cells, parts_list, remark_for, subject_lines)

TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")
ENV = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True)
ENV.globals.update(parts_list=parts_list, letter_for_gpa=letter_for_gpa, remark_for=remark_for,
                   grade_scale=GRADE_SCALE, marks_columns=marks_columns, part_cells=part_cells,
                   group_label=group_label, subject_lines=subject_lines)
SCHOOL = {"name": "Dhaka Ideal School", "tagline": "", "address": "Mirpur", "eiin": "123456"}
EXAM = {"title": "Annual 2026", "year": 2026}


def comps(*parts):
    return [{"key": f"k{i}", "label": label, "max": mx} for i, (label, mx) in enumerate(parts)]


def make(student, subjects, marks):
    """subjects: [(name, comps, is_optional)], marks: {name: [part marks]} -> result row."""
    docs = []
    for name, cs, optional in subjects:
        got = marks[name]
        docs.append({"exam_title": "Annual 2026", "subject_name": name, "is_optional": optional, "data": {
            "full_marks": sum(c["max"] for c in cs), "components": cs,
            "parts": {c["key"]: got[i] for i, c in enumerate(cs)}}})
    entry = build_exam_history(docs, {"Annual 2026": 2026})["Annual 2026"]
    order = [n for n, _, _ in subjects]
    row = make_row(student, entry, order, [n for n, _, opt in subjects if not opt])
    return attach_highest(assign_positions([row]))[0]


def sheet_html(rows):
    return ENV.get_template("result_sheets.html").render(
        sheets=rows, exam=EXAM, title="Marksheet", back_url="/", issued="10-10-2026", school=SCHOOL,
        pdf=True, local_fonts=[], pager=None, sheet_total=None, show_all=False, pdf_url=None)


PLAIN = [("Bangla", comps(("নম্বর", 100)), False), ("English", comps(("নম্বর", 100)), False)]
SPLIT = [("Bangla", comps(("সৃজনশীল", 70), ("এমসিকিউ", 30)), False),
         ("Physics", comps(("তত্ত্বীয়", 50), ("এমসিকিউ", 25), ("ব্যবহারিক", 25)), False),
         ("Higher Math", comps(("তত্ত্বীয়", 50), ("ব্যবহারিক", 50)), True)]


class DivisionHelpers(unittest.TestCase):
    def test_classes_with_divisions(self):
        for c in ("9", "10", "11", "12"):
            self.assertTrue(class_has_groups(c), c)
        for c in ("6", "7", "8"):
            self.assertFalse(class_has_groups(c), c)
        self.assertTrue(class_has_groups("Ten", [{"name": "Physics", "group": "Science"}]))

    def test_group_names_and_regex(self):
        import re
        self.assertEqual(group_label("বিজ্ঞান"), "বিজ্ঞান")
        self.assertEqual(group_label("Arts"), "মানবিক")
        self.assertEqual(group_label("General"), "")
        rx = re.compile(group_regex("Science"), re.I)
        for value in ("Science", "science", "বিজ্ঞান", " Science "):
            self.assertTrue(rx.match(value), value)
        self.assertFalse(rx.match("Arts"))
        self.assertEqual(normalize_group("commerce"), "Commerce")


class MarksColumns(unittest.TestCase):
    def test_plain_marks_have_no_split_columns(self):
        r = make({"student_id": "S1", "name": "A"}, PLAIN, {"Bangla": [80], "English": [70]})
        infos = [i for _, i, _ in r["subject_rows"]]
        self.assertEqual(marks_columns(infos), [])

    def test_split_columns_are_unique_and_ordered(self):
        r = make({"student_id": "S1", "name": "A"}, SPLIT, {"Bangla": [50, 20], "Physics": [30, 15, 20], "Higher Math": [40, 40]})
        infos = [i for _, i, _ in r["subject_rows"]] + [r["entry"]["optional_subject"]]
        labels = marks_columns(infos)
        self.assertEqual(labels, ["সৃজনশীল", "এমসিকিউ", "তত্ত্বীয়", "ব্যবহারিক"])
        cells = part_cells(r["subject_rows"][1][1], labels)
        self.assertIsNone(cells[0])
        self.assertEqual((cells[2]["got"], cells[2]["max"]), (30, 50))

    def test_low_part_is_flagged(self):
        r = make({"student_id": "S1", "name": "A"}, SPLIT, {"Bangla": [10, 20], "Physics": [30, 15, 20], "Higher Math": [40, 40]})
        cells = part_cells(r["subject_rows"][0][1], ["সৃজনশীল", "এমসিকিউ"])
        self.assertTrue(cells[0]["low"])          # 10 of 70 is below 33%
        self.assertFalse(cells[1]["low"])


TWO_PAPER = [("Bangla", comps(("১ম পত্র সৃজনশীল", 70), ("১ম পত্র বহুনির্বাচনি", 30),
                              ("২য় পত্র সৃজনশীল", 70), ("২য় পত্র বহুনির্বাচনি", 30)), False),
             ("English", comps(("১ম পত্র", 100), ("২য় পত্র", 100)), False),
             ("Math", comps(("সৃজনশীল", 70), ("বহুনির্বাচনি", 30)), False),
             ("ICT", comps(("নম্বর", 100)), False)]
TWO_PAPER_MARKS = {"Bangla": [50, 20, 40, 25], "English": [70, 60], "Math": [55, 25], "ICT": [80]}


class TwoPaperLayout(unittest.TestCase):
    def row(self, marks=None):
        return make({"student_id": "S1", "name": "A", "current_class": "10"}, TWO_PAPER, marks or TWO_PAPER_MARKS)

    def test_paper_prefix_is_split_off(self):
        from grading import split_paper
        self.assertEqual(split_paper("১ম পত্র সৃজনশীল"), (1, "সৃজনশীল"))
        self.assertEqual(split_paper("২য় পত্র"), (2, ""))
        self.assertEqual(split_paper("1st Paper - CQ"), (1, "CQ"))
        self.assertEqual(split_paper("সৃজনশীল"), (0, "সৃজনশীল"))

    def test_papers_share_columns_not_one_column_per_paper(self):
        r = self.row()
        infos = [i for _, i, _ in r["subject_rows"]]
        self.assertEqual(marks_columns(infos), ["সৃজনশীল", "বহুনির্বাচনি"])      # no '১ম পত্র ...' columns

    def test_two_paper_subject_has_paper_rows_then_combined_row(self):
        r = self.row()
        by = {n: i for n, i, _ in r["subject_rows"]}
        labels = ["সৃজনশীল", "বহুনির্বাচনি"]
        lines = subject_lines(by["Bangla"], labels)
        self.assertEqual([l["title"] for l in lines], ["১ম পত্র", "২য় পত্র", "একত্রে"])
        self.assertEqual([l["kind"] for l in lines], ["paper", "paper", "total"])
        self.assertEqual([(l["got"], l["full"]) for l in lines], [(70, 100), (65, 100), (135, 200)])
        self.assertEqual((lines[2]["cells"][0]["got"], lines[2]["cells"][0]["max"]), (90, 140))   # CQ of both papers
        eng = subject_lines(by["English"], labels)                                                # papers with no split
        self.assertEqual([(l["title"], l["got"]) for l in eng], [("১ম পত্র", 70), ("২য় পত্র", 60), ("একত্রে", 130)])
        self.assertEqual([l["kind"] for l in subject_lines(by["Math"], labels)], ["single"])      # one-paper subjects
        self.assertEqual([l["kind"] for l in subject_lines(by["ICT"], labels)], ["single"])

    def test_low_part_is_flagged_on_its_paper_row(self):
        r = self.row({**TWO_PAPER_MARKS, "Bangla": [50, 20, 10, 25]})
        by = {n: i for n, i, _ in r["subject_rows"]}
        lines = subject_lines(by["Bangla"], ["সৃজনশীল", "বহুনির্বাচনি"])
        self.assertFalse(lines[0]["cells"][0]["low"])
        self.assertTrue(lines[1]["cells"][0]["low"])             # 10 of 70 in the 2nd paper

    def test_marksheet_prints_main_row_with_sub_rows_and_combined_row(self):
        html = sheet_html([self.row()])
        self.assertIn("১ম পত্র", html)
        self.assertIn("২য় পত্র", html)
        self.assertIn("একত্রে", html)
        self.assertEqual(html.count("১ম পত্র সৃজনশীল"), 0)       # not a column any more
        self.assertIn('rowspan="3"', html)                       # Bangla & English: main cells span 3 lines
        self.assertEqual(html.count('rowspan="3"'), 4)           # (no. + name) x 2 subjects
        self.assertEqual(html.count("একত্রে"), 2)

    def test_plain_marksheet_is_unchanged(self):
        html = sheet_html([make({"student_id": "S1", "name": "A", "current_class": "7"}, PLAIN,
                                {"Bangla": [80], "English": [70]})])
        self.assertNotIn("একত্রে", html)
        self.assertNotIn('rowspan="3"', html)


class MarksheetIsDynamic(unittest.TestCase):
    def test_lower_class_without_fourth_subject_or_failures(self):
        row = make({"student_id": "S1", "name": "Rakib", "current_class": "7", "section": "", "group": "General"},
                   PLAIN, {"Bangla": [80], "English": [70]})
        html = sheet_html([row])
        self.assertIn("Dhaka Ideal School", html)
        self.assertNotIn("OrbitEms", html)
        self.assertNotIn("৪র্থ", html)                  # no 4th subject anywhere
        self.assertNotIn("অকৃতকার্য বিষয়", html)       # nothing failed -> no failed-subject box
        self.assertNotIn("মন্তব্য", html)               # comment removed
        self.assertNotIn("নম্বরের বিভাজন", html)         # plain marks -> no split columns
        self.assertNotIn("শাখা", html)                  # no section -> no section fields
        self.assertNotIn("বিভাগ", html)                 # General -> no division
        self.assertEqual(html.count('class="sheet '), 1)

    def test_senior_with_split_marks_fourth_subject_and_failure(self):
        row = make({"student_id": "S2", "name": "Tanvir", "current_class": "10", "section": "B", "group": "Science", "roll": "5"},
                   SPLIT, {"Bangla": [5, 5], "Physics": [30, 15, 20], "Higher Math": [40, 40]})
        html = sheet_html([row])
        self.assertIn("নম্বরের বিভাজন", html)
        self.assertIn("সৃজনশীল", html)
        self.assertIn("৪র্থ (অতিরিক্ত) বিষয়", html)
        self.assertIn("অকৃতকার্য বিষয় (1টি)", html)
        self.assertIn("বিজ্ঞান", html)
        self.assertNotIn("মন্তব্য", html)

    def test_every_student_gets_one_page_box(self):
        rows = [make({"student_id": f"S{i}", "name": f"N{i}", "current_class": "7"}, PLAIN,
                     {"Bangla": [60 + i], "English": [50 + i]}) for i in range(4)]
        self.assertEqual(sheet_html(rows).count('class="sheet '), 4)

    def test_pdf_mode_loads_no_remote_resources(self):
        row = make({"student_id": "S1", "name": "A", "current_class": "7"}, PLAIN, {"Bangla": [80], "English": [70]})
        html = sheet_html([row])
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("cdn.jsdelivr.net", html)


class AdmitCardAndList(unittest.TestCase):
    def test_batch_admit_cards(self):
        st = {"student_id": "S1", "name": "Rakib", "current_class": "10", "section": "A", "group": "Science",
              "father_name": "F", "mother_name": "M", "dob": "2011-03-15", "phone": "01"}
        cards = [{"student": st, "subjects": ["Bangla", "English", "Higher Math"], "optional": "Higher Math"},
                 {"student": {**st, "student_id": "S2", "group": "Arts"}, "subjects": ["Bangla"], "optional": ""}]
        html = ENV.get_template("admit_card.html").render(
            cards=cards, exam=EXAM, exams=[EXAM], issued="10-10-2026", school=SCHOOL, pdf=True, local_fonts=[],
            pager=None, sheet_total=None, show_all=False, pdf_url=None, back_url="/")
        self.assertEqual(html.count('class="sheet '), 2)
        self.assertIn("Dhaka Ideal School", html)
        self.assertIn("মানবিক", html)
        self.assertIn("(৪র্থ বিষয়)", html)
        self.assertIn("Higher Math", html)
        self.assertNotIn("পরীক্ষার রুটিন", html)
        self.assertNotIn("OrbitEms", html)

    def test_result_list_uses_institute_name(self):
        r = make({"student_id": "S1", "name": "A", "current_class": "7", "section": "", "group": "General"},
                 PLAIN, {"Bangla": [80], "English": [70]})
        groups = [{"class_name": "7", "rows": [r], "subjects": [{"name": "Bangla", "full_marks": 100},
                                                                {"name": "English", "full_marks": 100}],
                   "sections": [], "group": "", "show_group": False}]
        html = ENV.get_template("result_summary.html").render(
            groups=groups, exam=EXAM, section="", group="", issued="10-10-2026", school=SCHOOL, pdf=True,
            local_fonts=[], pdf_url=None, pager=None, back_url="/")
        self.assertIn("Dhaka Ideal School", html)
        self.assertNotIn("OrbitEms", html)


if __name__ == "__main__":
    unittest.main()
