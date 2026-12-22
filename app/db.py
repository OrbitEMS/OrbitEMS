"""MongoDB schema helpers shared by the web app (async) and manage.py (sync).

Collections
-----------
admins          {username, password_hash, is_superuser, created_at}
teachers        {teacher_id, name, phone, is_active, password_hash, assignments: [{class_name, section ("" = all sections), subject_name}]}
students        {student_id, name, phone, dob, father_name, mother_name, status,
                 current_class, section, roll, optional_subject, alt_choices: {alt_group: subject}, group, password_hash, created_at}
class_subjects  {class_name, sections: [name], subjects: [{name, full_marks, is_optional, group: ""|Science|Arts|Commerce,
                 alt_group: "" or a set name (subjects sharing it are either/or), components: [{key, label, max}]}]}
                (older subjects may have has_mcq/has_practical instead of components; see grading.subject_components)
exams           {title, year, target_class}
results         {student_id, exam_title, subject_name, is_optional, updated_at, updated_by,
                 data: {parts: {key: marks}, components: [...], full_marks}}
publications    {exam_title, class_name, mode: now|scheduled|hold, publish_at, updated_by, updated_at}
                -- no row = results are visible as soon as they are saved
result_audit    {student_id, class_name, exam_title, subject_name, action: create|update, old_parts, new_parts,
                 labels, changed_by, role, at, ip}   -- one row per changed mark (full history)
login_attempts  {key: "role:id", count, last_at, locked_until, ip}   -- failed-login counter / lock-out
notices         {title, content, target_class, target_group, priority, date, created_at, posted_by}
counters        {_id, seq}   -- used to generate STD-xxxx / TCH-xxx IDs
"""
from pymongo import ASCENDING, DESCENDING

INDEXES = [
    ("admins", [("username", ASCENDING)], {"unique": True}),
    ("teachers", [("teacher_id", ASCENDING)], {"unique": True}),
    ("students", [("student_id", ASCENDING)], {"unique": True}),
    ("students", [("current_class", ASCENDING), ("status", ASCENDING)], {}),
    ("class_subjects", [("class_name", ASCENDING)], {"unique": True}),
    ("exams", [("title", ASCENDING)], {"unique": True}),
    ("results", [("student_id", ASCENDING), ("exam_title", ASCENDING),
                 ("subject_name", ASCENDING)], {"unique": True}),
    ("results", [("exam_title", ASCENDING), ("subject_name", ASCENDING)], {}),
    ("publications", [("exam_title", ASCENDING), ("class_name", ASCENDING)], {"unique": True}),
    ("notices", [("created_at", DESCENDING)], {}),
    ("result_audit", [("at", DESCENDING)], {}),
    ("result_audit", [("student_id", ASCENDING), ("at", DESCENDING)], {}),
    ("login_attempts", [("key", ASCENDING)], {"unique": True}),
]


async def ensure_indexes(db):
    for collection, keys, kwargs in INDEXES:
        await db[collection].create_index(keys, **kwargs)


def ensure_indexes_sync(db):
    for collection, keys, kwargs in INDEXES:
        db[collection].create_index(keys, **kwargs)
