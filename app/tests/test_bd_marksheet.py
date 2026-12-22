"""Generated Bangladesh-style data, pagination and the marksheet."""
import re
import unittest

import test_flow as flow
from test_flow import settings

import seed_random


class BdMarksheetTest(flow.FlowTest):
    test_00_superuser_cli = test_01_superuser_interactive_prompts = None
    test_10_access_control_and_csrf = test_20_full_journey = test_30_changepassword_cli = None

    def test_generated_data_pages_and_marksheet(self):
        db = self.sync_db
        args = seed_random.build_parser().parse_args(["--seed", "3", "--students", "140", "--teachers", "12"])
        seed_random.run(db, args)
        year = settings.CURRENT_YEAR

        # Class 9-10 students always have a 4th subject and its marks exist
        seniors = list(db.students.find({"_fake": True, "current_class": {"$in": ["9", "10"]}, "status": "Active"}))
        self.assertTrue(seniors)
        for st in seniors:
            self.assertIn(st["optional_subject"], ("উচ্চতর গণিত", "কৃষিশিক্ষা"))
            self.assertEqual(db.results.count_documents({
                "student_id": st["student_id"], "exam_title": f"অর্ধবার্ষিক পরীক্ষা {year}",
                "is_optional": True, "subject_name": st["optional_subject"]}), 1)
        # two-paper subjects are 200 marks graded as one
        bn = db.class_subjects.find_one({"class_name": "10"})["subjects"][0]
        self.assertEqual((bn["name"], bn["full_marks"], len(bn["components"])), ("বাংলা", 200, 4))

        admin, _ = self.login("/admin/login", username="boss", password="S3cure-pass!")

        # pagination
        r = admin.follow("/admin/students?show_all=1")
        self.assertEqual(r.status_code, 200)
        self.assertIn("pager", r.text)
        self.assertIn("page=2", r.text)
        r2 = admin.follow("/admin/students?show_all=1&page=2")
        self.assertNotEqual(re.findall(r"STD-\d+", r.text)[:3], re.findall(r"STD-\d+", r2.text)[:3])
        self.assertEqual(admin.follow("/admin/students?show_all=1&page=999").status_code, 200)   # clamps
        self.assertEqual(admin.follow("/admin/teachers?page=2").status_code, 200)

        # class results list is paged, the batch marksheets are paged and a student's sheet renders
        exam = f"অর্ধবার্ষিক পরীক্ষা {year}"
        from urllib.parse import quote
        r = admin.follow(f"/admin/results?exam={quote(exam)}&class_name=10")
        self.assertEqual(r.status_code, 200)
        r = admin.follow(f"/admin/result-sheets?exam={quote(exam)}&class_name=10")
        self.assertEqual(r.status_code, 200)
        self.assertIn("একাডেমিক ট্রান্সক্রিপ্ট", r.text)
        self.assertLessEqual(r.text.count('class="sheet '), 20)
        st = seniors[0]
        r = admin.follow(f"/admin/result-sheet/{st['student_id']}?exam={quote(exam)}")
        self.assertEqual(r.status_code, 200)
        for needle in ("৪র্থ (অতিরিক্ত) বিষয়", st["optional_subject"], "শ্রেণিতে সর্বোচ্চ", "জিপিএ", "গ্রেডিং পদ্ধতি",
                       "১ম পত্র", "রোল নম্বর"):
            self.assertIn(needle, r.text)

        # marks entry: section filter + only the submitted page is saved
        teacher = db.teachers.find_one({"assignments": {"$elemMatch": {"class_name": "7", "section": ""}}}) \
            or db.teachers.find_one({"assignments.class_name": "7"})
        self.assertIsNotNone(teacher)
        a = next(x for x in teacher["assignments"] if x["class_name"] == "7")
        t, _ = self.login("/teacher/login", teacher_id=teacher["teacher_id"], password="teacher123")
        title = f"প্রথম সাময়িক পরীক্ষা {year}"
        q = f"/marks-entry?class_name=7&exam_title={quote(title)}&subject_name={quote(a['subject_name'])}"
        r = t.follow(q)
        self.assertEqual(r.status_code, 200)
        shown = re.findall(r'name="sid" value="(STD-\d+)"', r.text)
        self.assertTrue(shown)
        subj = next(x for x in db.class_subjects.find_one({"class_name": "7"})["subjects"] if x["name"] == a["subject_name"])
        key = subj["components"][0]["key"]
        t.post("/marks-entry", {"target_class": "7", "exam_title": title, "subject_name": a["subject_name"],
                                "sid": shown[0], f"part_{key}_{shown[0]}": "5"})
        saved = list(db.results.find({"exam_title": title, "subject_name": a["subject_name"]}))
        self.assertEqual([x["student_id"] for x in saved], [shown[0]])             # nobody else touched


if __name__ == "__main__":
    unittest.main()
