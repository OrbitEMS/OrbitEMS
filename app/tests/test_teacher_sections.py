"""Teacher assignments are class + section + subject (section blank = every section)."""
import unittest

import test_flow as flow
from test_flow import settings


class TeacherSectionsTest(flow.FlowTest):
    test_00_superuser_cli = test_01_superuser_interactive_prompts = None
    test_10_access_control_and_csrf = test_20_full_journey = test_30_changepassword_cli = None

    def test_section_scoped_assignments_and_marks(self):
        db = self.sync_db
        exam = f"Annual Examination {settings.CURRENT_YEAR}"
        comp = [{"key": "w", "label": "Written", "max": 100}]
        db.class_subjects.insert_one({"class_name": "8", "sections": ["A", "B"], "subjects": [
            {"name": "Bangla", "full_marks": 100, "is_optional": False, "components": comp}]})
        for sid, sec in (("S-A1", "A"), ("S-B1", "B")):
            db.students.insert_one({"student_id": sid, "name": sid, "current_class": "8",
                                    "section": sec, "status": "Active", "optional_subject": ""})
        # B1 already has marks; a section-A teacher must never overwrite them
        db.results.insert_one({"student_id": "S-B1", "exam_title": exam, "subject_name": "Bangla",
                               "is_optional": False,
                               "data": {"parts": {"w": 50}, "components": comp, "full_marks": 100}})

        admin, _ = self.login("/admin/login", username="boss", password="S3cure-pass!")
        admin.post("/admin/teachers", {"add_teacher": "1", "name": "Ms Sec", "password": "tpass123",
                                       "phone": "019"})
        tid = db.teachers.find_one({"name": "Ms Sec"})["teacher_id"]

        def assign(section, cls="8"):
            admin.post("/admin/teachers", {"add_assignment": "1", "teacher_id": tid, "class_name": cls,
                                           "section": section, "subject_name": "Bangla"})
            return db.teachers.find_one({"teacher_id": tid})["assignments"]

        self.assertEqual(assign("Z"), [])                                    # unknown section rejected
        self.assertEqual(assign("A"), [{"class_name": "8", "section": "A", "subject_name": "Bangla"}])
        self.assertEqual(len(assign("A")), 1)                                # duplicate ignored

        # section A teacher: sees and saves only section A
        teacher, _ = self.login("/teacher/login", teacher_id=tid, password="tpass123")
        q = f"/marks-entry?class_name=8&exam_title={exam}&subject_name=Bangla"
        r = teacher.follow(q)
        self.assertIn("S-A1", r.text)
        self.assertNotIn("S-B1", r.text)
        teacher.post("/marks-entry", {"target_class": "8", "exam_title": exam, "subject_name": "Bangla",
                                      "part_w_S-A1": "80", "part_w_S-B1": "1"})
        self.assertEqual(db.results.find_one({"student_id": "S-A1"})["data"]["parts"]["w"], 80)
        self.assertEqual(db.results.find_one({"student_id": "S-B1"})["data"]["parts"]["w"], 50)

        # "all sections" replaces the single-section entry, and then both sections are visible
        self.assertEqual(assign(""), [{"class_name": "8", "section": "", "subject_name": "Bangla"}])
        self.assertEqual(len(assign("B")), 1)                                # already covered
        r = teacher.follow(q)
        self.assertIn("S-A1", r.text)
        self.assertIn("S-B1", r.text)

        # assignments saved before sections existed (no "section" key) mean every section
        db.teachers.update_one({"teacher_id": tid}, {"$set": {"assignments": [
            {"class_name": "8", "subject_name": "Bangla"}]}})
        r = teacher.follow(q)
        self.assertIn("S-B1", r.text)

        # revoke one section only
        assign_a = {"class_name": "8", "section": "A", "subject_name": "Bangla"}
        db.teachers.update_one({"teacher_id": tid}, {"$set": {"assignments": [
            assign_a, {**assign_a, "section": "B"}]}})
        admin.post("/admin/teacher/delete-assignment", {"teacher_id": tid, "class_name": "8",
                                                        "section": "A", "subject_name": "Bangla"})
        self.assertEqual(db.teachers.find_one({"teacher_id": tid})["assignments"],
                         [{**assign_a, "section": "B"}])

        # legacy chip (no section) can still be revoked
        db.teachers.update_one({"teacher_id": tid}, {"$set": {"assignments": [
            {"class_name": "8", "subject_name": "Bangla"}]}})
        admin.post("/admin/teacher/delete-assignment", {"teacher_id": tid, "class_name": "8",
                                                        "section": "", "subject_name": "Bangla"})
        self.assertEqual(db.teachers.find_one({"teacher_id": tid})["assignments"], [])

        # the admin page renders the three separate selects
        r = admin.follow("/admin/teachers")
        self.assertEqual(r.status_code, 200)
        self.assertIn('name="section"', r.text)
        self.assertIn('"8": ["A", "B"]', r.text)


if __name__ == "__main__":
    unittest.main()
