"""Division (Science / Arts / Commerce) for classes 9-12: validation, filters and batch admit cards."""
import test_flow as flow


class DivisionTest(flow.FlowTest):
    test_00_superuser_cli = test_01_superuser_interactive_prompts = None
    test_10_access_control_and_csrf = test_20_full_journey = test_30_changepassword_cli = None

    def test_division_rules_filters_and_batch_admit_cards(self):
        db = self.sync_db
        admin, _ = self.login("/admin/login", username="boss", password="S3cure-pass!")

        def add(name, class_name, group=None):
            data = {"add_student": "1", "name": name, "password": "newpass1", "phone": "01",
                    "dob": "2011-01-01", "father_name": "F", "mother_name": "M", "current_class": class_name}
            if group is not None:
                data["group"] = group
            admin.post("/admin/students", data)
            return db.students.find_one({"name": name})

        sci = add("Sci Student", "10", "বিজ্ঞান")
        art = add("Arts Student", "10", "Arts")
        self.assertEqual((sci["group"], art["group"]), ("Science", "Arts"))     # stored in one spelling
        self.assertIsNone(add("No Division", "10"))                              # required from class 9 up
        low = add("Low Student", "6")                                            # lower classes have none
        self.assertEqual(low["group"], "General")

        # division filter = every section of that division
        r = admin.follow("/admin/students?class_name=10&group=Science")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Sci Student", r.text)
        self.assertNotIn("Arts Student", r.text)
        r = admin.follow("/admin/students?class_name=10&group=Arts")
        self.assertIn("Arts Student", r.text)
        self.assertNotIn("Sci Student", r.text)

        # batch admit cards for a division (and one section of it)
        r = admin.follow("/admin/admit-cards?class_name=10&group=Arts")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Arts Student", r.text)
        self.assertNotIn("Sci Student", r.text)
        self.assertEqual(r.text.count('class="sheet '), 1)
        r = admin.follow("/admin/admit-cards?class_name=10&group=Science&section=Z")   # empty selection
        self.assertNotIn("Sci Student", r.text)

        # editing: a class 9+ student must keep a division
        form = {"name": "Sci Student", "password": "", "phone": "01", "dob": "2011-01-01", "father_name": "F",
                "mother_name": "M", "current_class": "10", "status": "Active", "roll": "", "section": ""}
        admin.post(f"/admin/student/edit/{sci['student_id']}", {**form, "group": ""})
        self.assertEqual(db.students.find_one({"student_id": sci["student_id"]})["group"], "Science")
        admin.post(f"/admin/student/edit/{sci['student_id']}", {**form, "group": "Commerce"})
        self.assertEqual(db.students.find_one({"student_id": sci["student_id"]})["group"], "Commerce")
