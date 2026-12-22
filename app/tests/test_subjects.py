"""Admin subject setup + per-student optional subject (language independent: checks the DB)."""
import json
import unittest

import test_flow as flow
from test_flow import settings


class SubjectsTest(flow.FlowTest):
    # Re-use the harness (server, seed, login) from test_flow; run only our own tests.
    test_00_superuser_cli = test_01_superuser_interactive_prompts = None
    test_10_access_control_and_csrf = test_20_full_journey = test_30_changepassword_cli = None

    def subj(self, cls, name):
        doc = self.sync_db.class_subjects.find_one({"class_name": cls})
        return next((s for s in doc["subjects"] if s["name"] == name), None)

    def test_subject_setup_optional_choice_and_marks(self):
        db = self.sync_db
        admin, _ = self.login("/admin/login", username="boss", password="S3cure-pass!")
        year = settings.CURRENT_YEAR
        exam = f"Annual Examination {year}"

        # flash messages are shown as Bengali toasts (data for the toast stack is in the page)
        r = admin.post("/admin/subjects", {"action": "add_class", "class_name": ""})
        self.assertIn("toast-stack", r.text)
        self.assertIn('"type": "error"', r.text)
        self.assertIn(json.dumps("শ্রেণির নাম দিন")[1:-1], r.text)                 # Bengali text, not English
        self.assertNotIn("Enter a class name", r.text)

        # only admins can reach the page
        self.assertEqual(self.browser().get("/admin/subjects").status_code, 302)
        self.assertEqual(admin.get("/admin/subjects").status_code, 200)

        # new class + subjects, one optional
        admin.post("/admin/subjects", {"action": "add_class", "class_name": "7"})
        self.assertIsNotNone(db.class_subjects.find_one({"class_name": "7"}))
        def save_subject(name, comps, **extra):
            data = {"action": "save_subject", "class_name": "7", "name": name,
                    "comp_label": [c[0] for c in comps], "comp_max": [str(c[1]) for c in comps],
                    "comp_key": [c[2] if len(c) > 2 else "" for c in comps], **extra}
            return admin.post("/admin/subjects", data)

        save_subject("Bangla", [("তত্ত্বীয়", 70), ("এমসিকিউ", 20), ("মৌখিক", 10)])
        save_subject("Arts", [("নম্বর", 50)], is_optional="1")
        save_subject("Music", [("তত্ত্বীয়", 30), ("ব্যবহারিক", 20)], is_optional="1")
        bangla = self.subj("7", "Bangla")
        self.assertEqual(bangla["full_marks"], 100)                      # = sum of the parts
        self.assertEqual([c["max"] for c in bangla["components"]], [70, 20, 10])
        self.assertEqual(len({c["key"] for c in bangla["components"]}), 3)
        self.assertEqual(self.subj("7", "Arts")["is_optional"], True)
        self.assertEqual(self.subj("7", "Music")["full_marks"], 50)
        self.assertEqual(self.subj("7", "Bangla")["is_optional"], False)
        save_subject("Arts", [("নম্বর", 60)])                                  # duplicate name
        self.assertEqual(len(db.class_subjects.find_one({"class_name": "7"})["subjects"]), 3)
        save_subject("X", [("নম্বর", 0)])                                      # bad max
        save_subject("X", [("ক", 10), ("ক", 10)])                              # duplicate part name
        save_subject("X", [])                                                  # no parts
        self.assertIsNone(self.subj("7", "X"))
        bkeys = [c["key"] for c in bangla["components"]]

        # two students in class 7
        for n in ("Rima", "Sabbir"):
            admin.post("/admin/students", {
                "add_student": "1", "name": n, "password": "newpass1", "phone": "01", "dob": "2012-01-01",
                "father_name": "F", "mother_name": "M", "current_class": "7", "group": "General"})
        ids = sorted(s["student_id"] for s in db.students.find({"current_class": "7"}))
        rima, sabbir = ids
        self.assertEqual(db.students.find_one({"student_id": rima})["optional_subject"], "")

        # student edit panel shows the class's optional subjects and saves the pick
        r = admin.follow(f"/admin/student/edit/{rima}")
        self.assertIn("Arts", r.text)
        self.assertIn("Music", r.text)
        form = lambda **kw: {"name": "Rima", "password": "", "phone": "01", "dob": "2012-01-01",
                             "father_name": "F", "mother_name": "M", "current_class": "7",
                             "group": "General", "status": "Active", **kw}
        admin.post(f"/admin/student/edit/{rima}", form(optional_subject="Arts"))
        self.assertEqual(db.students.find_one({"student_id": rima})["optional_subject"], "Arts")
        admin.post(f"/admin/student/edit/{sabbir}", form(name="Sabbir", optional_subject="Bangla"))  # not optional
        self.assertEqual(db.students.find_one({"student_id": sabbir})["optional_subject"], "")
        admin.post(f"/admin/student/edit/{sabbir}", form(name="Sabbir", optional_subject="Physics"))  # other class
        self.assertEqual(db.students.find_one({"student_id": sabbir})["optional_subject"], "")

        # marks entry: optional subject lists only the students who chose it
        q = f"/marks-entry?class_name=7&exam_title={exam}"
        r = admin.follow(q + "&subject_name=Arts")
        self.assertIn(rima, r.text)
        self.assertNotIn(sabbir, r.text)
        r = admin.follow(q + "&subject_name=Bangla")                    # compulsory: everyone
        self.assertIn(rima, r.text)
        self.assertIn(sabbir, r.text)

        akey = self.subj("7", "Arts")["components"][0]["key"]

        def save(subject, **marks):
            return admin.post("/marks-entry", {"target_class": "7", "exam_title": exam,
                                               "subject_name": subject, **marks,
                                               # attempts to override the configured structure are ignored
                                               "full_marks": "1", "is_optional": ""})
        # range check: every part is limited by its own maximum; nothing is saved on any error
        bad = {f"part_{bkeys[0]}_{rima}": "71", f"part_{bkeys[1]}_{rima}": "10", f"part_{bkeys[2]}_{rima}": "5"}
        r = save("Bangla", **bad)
        self.assertIn("সর্বোচ্চ 70", r.text)
        self.assertEqual(db.results.count_documents({"subject_name": "Bangla"}), 0)
        for v in ("-1", "abc", "5.5"):
            save("Bangla", **{**bad, f"part_{bkeys[0]}_{rima}": v})
        self.assertEqual(db.results.count_documents({"subject_name": "Bangla"}), 0)
        # the browser also limits the inputs
        r = admin.follow(q + "&subject_name=Bangla")
        self.assertRegex(r.text, rf'name="part_{bkeys[0]}_{rima}"')
        self.assertIn('max="70"', r.text)
        self.assertIn("সর্বোচ্চ 20", r.text)

        def ok(sid, a, b, c):
            return {f"part_{bkeys[0]}_{sid}": str(a), f"part_{bkeys[1]}_{sid}": str(b), f"part_{bkeys[2]}_{sid}": str(c)}
        save("Bangla", **ok(rima, 60, 12, 8), **ok(sabbir, 70, 20, 10))      # exactly at the limits is fine
        saved = db.results.find_one({"student_id": sabbir, "subject_name": "Bangla"})["data"]
        self.assertEqual(saved["parts"][bkeys[0]], 70)
        self.assertEqual(saved["full_marks"], 100)
        r = admin.follow(q + "&subject_name=Bangla")                           # prefilled on reopen
        self.assertRegex(r.text, rf'name="part_{bkeys[0]}_{rima}"[^>]*value="60"')

        save("Arts", **{f"part_{akey}_{rima}": "45", f"part_{akey}_{sabbir}": "45"})
        arts = db.results.find_one({"student_id": rima, "subject_name": "Arts"})
        self.assertTrue(arts["is_optional"])
        self.assertEqual(arts["data"]["full_marks"], 50)
        self.assertIsNone(db.results.find_one({"student_id": sabbir, "subject_name": "Arts"}))
        save("Arts", **{f"part_{akey}_{rima}": "51"})                           # over the 50 limit
        self.assertEqual(db.results.find_one({"student_id": rima, "subject_name": "Arts"})["data"]["parts"][akey], 45)

        # a part below 33% of its own maximum fails the subject even if the total is high
        save("Bangla", **ok(sabbir, 70, 20, 1))
        stu2, r = self.login("/student/login", student_id=sabbir, password="newpass1")
        self.assertIn("F", r.text)
        save("Bangla", **ok(sabbir, 70, 20, 10))

        # GPA: Bangla 80% = 5.0; Arts 90% = 5.0 -> +3.0 above 2, capped at 5.00
        stu, r = self.login("/student/login", student_id=rima, password="newpass1")
        self.assertIn("5.00", r.text)
        self.assertIn("Arts", r.text)

        # changing the choice hides the old optional subject from the result
        admin.post(f"/admin/student/edit/{rima}", form(optional_subject="Music"))
        r = stu.follow("/student/portal")
        self.assertNotIn("Arts", r.text)

        # admit card: subject names only (compulsory + the chosen optional), no routine
        r = admin.follow(f"/admin/admit-card/{rima}")
        self.assertIn("Bangla", r.text)
        self.assertIn("Music", r.text)
        self.assertNotIn("Arts", r.text)
        self.assertNotIn("পরীক্ষার রুটিন", r.text)

        # rename blocked once marks exist; allowed otherwise and propagates
        save_subject("Fine Arts", [("নম্বর", 50, akey)], orig_name="Arts", is_optional="1")
        self.assertIsNotNone(self.subj("7", "Arts"))
        save_subject("Arts", [("নম্বর", 80, akey)], orig_name="Arts", is_optional="1")      # structure locked
        self.assertEqual(self.subj("7", "Arts")["full_marks"], 50)
        mkeys = [c["key"] for c in self.subj("7", "Music")["components"]]
        save_subject("Songs", [("তত্ত্বীয়", 40, mkeys[0]), ("ব্যবহারিক", 20, mkeys[1])],
                     orig_name="Music", is_optional="1")                               # no marks yet: can change
        self.assertEqual(self.subj("7", "Songs")["full_marks"], 60)
        self.assertEqual(db.students.find_one({"student_id": rima})["optional_subject"], "Songs")

        # making a subject compulsory clears students' choices; delete respects saved marks
        save_subject("Songs", [("তত্ত্বীয়", 40, mkeys[0]), ("ব্যবহারিক", 20, mkeys[1])], orig_name="Songs")
        self.assertEqual(db.students.find_one({"student_id": rima})["optional_subject"], "")
        admin.post("/admin/subjects", {"action": "delete_subject", "class_name": "7", "orig_name": "Arts"})
        self.assertIsNotNone(self.subj("7", "Arts"))                    # has marks -> kept
        admin.post("/admin/subjects", {"action": "delete_subject", "class_name": "7", "orig_name": "Songs"})
        self.assertIsNone(self.subj("7", "Songs"))


if __name__ == "__main__":
    unittest.main()
