"""Sections, scheduled publishing, merit positions and result sheets."""
import unittest
from datetime import datetime, timedelta, timezone

import test_flow as flow
from test_flow import settings


class ResultsTest(flow.FlowTest):
    test_00_superuser_cli = test_01_superuser_interactive_prompts = None
    test_10_access_control_and_csrf = test_20_full_journey = test_30_changepassword_cli = None

    def test_sections_publishing_positions_and_sheets(self):
        db = self.sync_db
        admin, _ = self.login("/admin/login", username="boss", password="S3cure-pass!")
        exam = f"Annual Examination {settings.CURRENT_YEAR}"
        qs = f"exam_title={exam.replace(' ', '%20')}"

        # ---- class 8 with sections A / B and two plain subjects
        admin.post("/admin/subjects", {"action": "add_class", "class_name": "8"})
        for name in ("Math", "English"):
            admin.post("/admin/subjects", {"action": "save_subject", "class_name": "8", "name": name,
                                           "comp_label": ["নম্বর"], "comp_max": ["100"], "comp_key": [""]})
        admin.post("/admin/subjects", {"action": "add_section", "class_name": "8", "section_name": "A"})
        admin.post("/admin/subjects", {"action": "add_section", "class_name": "8", "section_name": "B"})
        admin.post("/admin/subjects", {"action": "add_section", "class_name": "8", "section_name": "A"})   # dup
        self.assertEqual(db.class_subjects.find_one({"class_name": "8"})["sections"], ["A", "B"])

        # students: (name, section, math, english)
        spec = [("Amin", "A", 90, 90), ("Babu", "B", 95, 95), ("Chitra", "A", 70, 70),
                ("Dipa", "B", 85, 85), ("Eshita", "A", 10, 90)]            # Eshita fails Math
        ids = {}
        for name, *_ in spec:
            admin.post("/admin/students", {"add_student": "1", "name": name, "password": "newpass1",
                                           "phone": "01", "dob": "2012-01-01", "father_name": "F",
                                           "mother_name": "M", "current_class": "8", "group": "General"})
            ids[name] = db.students.find_one({"name": name})["student_id"]
        form = lambda name, **kw: {"name": name, "password": "", "phone": "01", "dob": "2012-01-01",
                                   "father_name": "F", "mother_name": "M", "current_class": "8",
                                   "group": "General", "status": "Active", **kw}
        for name, sec, *_ in spec:
            admin.post(f"/admin/student/edit/{ids[name]}", form(name, section=sec))
        self.assertEqual(db.students.find_one({"student_id": ids["Babu"]})["section"], "B")
        admin.post(f"/admin/student/edit/{ids['Babu']}", form("Babu", section="Z"))           # no such section
        self.assertEqual(db.students.find_one({"student_id": ids["Babu"]})["section"], "B")
        admin.post("/admin/subjects", {"action": "delete_section", "class_name": "8", "section_name": "A"})
        self.assertIn("A", db.class_subjects.find_one({"class_name": "8"})["sections"])    # has students

        def save(subject, col):
            data = {"target_class": "8", "exam_title": exam, "subject_name": subject}
            for name, _s, m, e in spec:
                data[f"part_{self.key8(subject)}_{ids[name]}"] = str({"Math": m, "English": e}[subject])
            admin.post("/marks-entry", data)
        save("Math", 0)
        save("English", 1)

        # ---- positions: class (all passed students) and section
        r = admin.follow(f"/admin/results?exam={exam}&class_name=8")
        self.assertEqual(r.status_code, 200)
        rows = {x["student"]["name"]: x for x in self.rows("8", exam)}
        self.assertEqual([rows[n]["position"] for n in ("Babu", "Amin", "Dipa", "Chitra")], [1, 2, 3, 4])
        self.assertIsNone(rows["Eshita"]["position"])                                # failed -> no position
        self.assertEqual([rows[n]["section_position"] for n in ("Amin", "Chitra")], [1, 2])   # section A
        self.assertEqual([rows[n]["section_position"] for n in ("Babu", "Dipa")], [1, 2])     # section B

        # ---- scheduled publishing
        stu, r = self.login("/student/login", student_id=ids["Amin"], password="newpass1")
        self.assertIn("5.00", r.text)                                                 # no schedule = visible
        def publish(**kw):
            return admin.post("/results/publish", {"class_name": "8", "exam_title": exam,
                                                   "return_to": "results", **kw})
        publish(mode="hold")
        r = stu.follow("/student/portal")
        self.assertNotIn("শ্রেণিতে অবস্থান", r.text)
        self.assertIn("এখনো প্রকাশ করা হয়নি", r.text)
        self.assertEqual(stu.get(f"/student/result-sheet?{qs}").status_code, 302)    # sheet blocked too
        publish(mode="scheduled", publish_at="")                                     # missing date: rejected
        self.assertEqual(db.publications.find_one({"class_name": "8"})["mode"], "hold")
        future = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
        publish(mode="scheduled", publish_at=future)
        r = stu.follow("/student/portal")
        self.assertIn("প্রকাশিত হবে", r.text)
        self.assertNotIn("শ্রেণিতে অবস্থান", r.text)
        db.publications.update_one({"class_name": "8"},
                                   {"$set": {"publish_at": datetime.now(timezone.utc) - timedelta(minutes=1)}})
        r = stu.follow("/student/portal")                                             # time passed -> visible
        self.assertIn("শ্রেণিতে অবস্থান", r.text)
        self.assertIn("শাখায় অবস্থান", r.text)
        self.assertEqual(stu.follow(f"/student/result-sheet?{qs}").status_code, 200)
        publish(mode="now")
        self.assertIn("শ্রেণিতে অবস্থান", stu.follow("/student/portal").text)

        # teachers: only for their own classes
        teacher, _ = self.login("/teacher/login", teacher_id="TCH-101", password="teacherpass123")
        r = teacher.post("/results/publish", {"class_name": "8", "exam_title": exam, "mode": "hold"})
        self.assertEqual(db.publications.find_one({"class_name": "8"})["mode"], "now")        # not his class
        teacher.post("/results/publish", {"class_name": "10", "exam_title": exam, "mode": "hold"})
        self.assertEqual(db.publications.find_one({"class_name": "10"})["mode"], "hold")
        old = f"Class 10 Assessment {settings.CURRENT_YEAR - 1}"
        teacher.post("/results/publish", {"class_name": "10", "exam_title": old, "mode": "hold"})
        self.assertIsNone(db.publications.find_one({"class_name": "10", "exam_title": old}))   # year lock
        self.assertIn("ফলাফল প্রকাশের সময়সূচি",
                      teacher.follow(f"/marks-entry?class_name=10&{qs}&subject_name=Physics").text)

        # ---- sheets
        r = admin.follow(f"/admin/result-sheets?exam={exam}&class_name=8")
        self.assertEqual(r.text.count('class="sheet '), 5)
        r = admin.follow(f"/admin/result-sheets?exam={exam}&class_name=8&section=B")
        self.assertEqual(r.text.count('class="sheet '), 2)
        self.assertIn("শাখায় অবস্থান (শাখা B)", r.text)
        r = admin.follow(f"/admin/result-sheet/{ids['Babu']}?exam={exam}")
        self.assertEqual(r.text.count('class="sheet '), 1)
        self.assertIn("Babu", r.text)
        self.assertNotIn("Amin", r.text)
        self.assertRegex(r.text, r'শ্রেণিতে অবস্থান</span><b class="">1 / 5<')          # Babu is 1st of 5
        self.assertRegex(r.text, r'শাখায় অবস্থান \(শাখা B\)</span><b class="">1 / 2<')
        r = admin.follow(f"/admin/result-sheet/{ids['Eshita']}?exam={exam}")
        self.assertIn("অনুত্তীর্ণ", r.text)
        self.assertNotIn("শ্রেণিতে অবস্থান</span>", r.text)                               # failed: no position
        r = admin.follow(f"/admin/result-summary?exam={exam}&class_name=8&section=A")
        self.assertIn("Amin", r.text)
        self.assertNotIn("Babu", r.text)
        r = admin.follow(f"/admin/result-sheets?exam={exam}")                          # whole school
        self.assertGreaterEqual(r.text.count('class="sheet '), 5)
        self.assertEqual(self.browser().get(f"/admin/results").status_code, 302)       # admin only
        self.assertEqual(stu.get(f"/admin/result-sheets?exam={exam}").status_code, 302)

    # helpers ---------------------------------------------------------------
    def key8(self, subject):
        doc = self.sync_db.class_subjects.find_one({"class_name": "8"})
        return next(s for s in doc["subjects"] if s["name"] == subject)["components"][0]["key"]

    def rows(self, class_name, exam):
        """Same ranking the pages use, computed straight from the database."""
        from grading import assign_positions, build_exam_history, make_row
        db = self.sync_db
        subs = db.class_subjects.find_one({"class_name": class_name})["subjects"]
        order = [s["name"] for s in subs]
        comp = [s["name"] for s in subs if not s.get("is_optional")]
        years = {e["title"]: e["year"] for e in db.exams.find({})}
        out = []
        for st in db.students.find({"current_class": class_name, "status": "Active"}):
            docs = list(db.results.find({"student_id": st["student_id"], "exam_title": exam}))
            entry = build_exam_history(docs, years, st.get("optional_subject")).get(exam) if docs else None
            out.append(make_row(st, entry, order, comp))
        return assign_positions(out)


if __name__ == "__main__":
    unittest.main()
