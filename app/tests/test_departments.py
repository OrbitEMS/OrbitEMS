"""Department subjects and either/or optional subjects (pure grading logic, no database needed)."""
import unittest

from grading import (apply_plan, build_exam_history, normalize_group, student_plan, student_takes)


def subject(name, **extra):
    return {"name": name, "full_marks": 100, "components": [{"key": "m", "label": "নম্বর", "max": 100}], **extra}


def result(name, marks, optional=False):
    return {"student_id": "S", "exam_title": "E", "subject_name": name, "is_optional": optional,
            "data": {"parts": {"m": marks}, "components": [{"key": "m", "label": "নম্বর", "max": 100}],
                     "full_marks": 100}}


SUBJECTS = [subject("Bangla"), subject("Physics", group="Science"), subject("Accounting", group="Commerce"),
            subject("Biology", group="Science", alt_group="bio-hm"),
            subject("Higher Math", group="Science", alt_group="bio-hm"),
            subject("Agriculture", is_optional=True)]


class DepartmentTests(unittest.TestCase):
    def test_group_names(self):
        self.assertEqual(normalize_group("বিজ্ঞান"), "Science")
        self.assertEqual(normalize_group("commerce"), "Commerce")
        self.assertEqual(normalize_group("General"), "")

    def test_each_department_sees_its_own_subjects(self):
        sci = student_plan(SUBJECTS, {"group": "Science", "optional_subject": ""})
        com = student_plan(SUBJECTS, {"group": "Commerce", "optional_subject": ""})
        self.assertIn("Physics", sci["compulsory"])
        self.assertNotIn("Accounting", sci["compulsory"])
        self.assertEqual(com["compulsory"], ["Bangla", "Accounting"])

    def test_either_or_subject(self):
        default = student_plan(SUBJECTS, {"group": "Science"})
        self.assertEqual((default["compulsory"][-1], default["optional"]), ("Biology", "Higher Math"))
        swapped = student_plan(SUBJECTS, {"group": "Science", "alt_choices": {"bio-hm": "Higher Math"}})
        self.assertEqual((swapped["compulsory"][-1], swapped["optional"]), ("Higher Math", "Biology"))

    def test_plain_optional_wins_over_alternative(self):
        plan = student_plan(SUBJECTS, {"group": "Science", "optional_subject": "Agriculture"})
        self.assertEqual(plan["optional"], "Agriculture")

    def test_marks_entry_list(self):
        st = {"group": "Science", "alt_choices": {"bio-hm": "Higher Math"}}
        self.assertTrue(student_takes(SUBJECTS, st, "Biology"))      # as the 4th subject
        self.assertFalse(student_takes(SUBJECTS, st, "Accounting"))

    def test_gpa_uses_the_students_own_plan(self):
        st = {"group": "Science", "optional_subject": "", "alt_choices": {"bio-hm": "Higher Math"}}
        docs = [result("Bangla", 90), result("Physics", 80), result("Higher Math", 85), result("Biology", 70),
                result("Accounting", 99)]
        mine, opt = apply_plan(docs, SUBJECTS, st)
        self.assertNotIn("Accounting", [d["subject_name"] for d in mine])
        entry = build_exam_history(mine, {"E": 2026}, opt)["E"]
        self.assertEqual(entry["optional_subject"]["name"], "Biology")
        self.assertEqual(sorted(entry["subjects"]), ["Bangla", "Higher Math", "Physics"])


if __name__ == "__main__":
    unittest.main()
