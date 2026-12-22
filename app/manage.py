#!/usr/bin/env python3
"""Management commands - the equivalent of Django's manage.py.

    python manage.py createsuperuser          # interactive prompts
    python manage.py changepassword <user>    # reset an admin password
    python manage.py init_db                  # create MongoDB indexes
    python manage.py seed [--demo]            # load classes/subjects/exams (+ demo users)
    python manage.py runserver [--port 8888]  # start the web app
"""
import argparse
import getpass
import os
import re
import sys
from datetime import datetime, timezone

from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError

import settings
from db import ensure_indexes_sync
from security import hash_password, password_problems

USERNAME_RE = re.compile(r"^[\w.@+-]{3,150}$")


def get_db():
    """Sync database handle. (Kept in one place so tests can swap it.)"""
    client = MongoClient(settings.MONGO_URI, serverSelectionTimeoutMS=5000)
    db = client[settings.MONGO_DB_NAME]
    try:
        client.admin.command("ping")
    except PyMongoError as exc:
        sys.exit(f"Error: can't reach MongoDB at {settings.MONGO_URI}\n  {str(exc).split(' (configured')[0]}")
    ensure_indexes_sync(db)
    return db


def now():
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# createsuperuser
# --------------------------------------------------------------------------
def username_problem(db, username):
    if not USERNAME_RE.match(username):
        return "Username must be 3-150 characters: letters, digits and . @ + - _ only."
    if db.admins.find_one({"username": username}):
        return "That username is already taken."
    return None


def prompt_new_password(username):
    while True:
        password = getpass.getpass("Password: ")
        problems = password_problems(password, min_length=8, username=username, strict=True)
        if problems:
            print("\n".join(f"  - {p}" for p in problems))
            continue
        if password != getpass.getpass("Password (again): "):
            print("  - Your passwords didn't match.")
            continue
        return password


def cmd_createsuperuser(args):
    db = get_db()

    if args.noinput:
        username = args.username or os.environ.get("EMS_SUPERUSER_USERNAME", "")
        password = os.environ.get("EMS_SUPERUSER_PASSWORD", "")
        if not username or not password:
            sys.exit("--noinput needs a username (--username or EMS_SUPERUSER_USERNAME) "
                     "and EMS_SUPERUSER_PASSWORD in the environment.")
        problem = username_problem(db, username)
        problems = ([problem] if problem else []) + password_problems(
            password, min_length=8, username=username, strict=True)
        if problems:
            sys.exit("Error: " + " ".join(problems))
    else:
        if not sys.stdin.isatty():
            sys.exit("Not a terminal. Use --noinput with EMS_SUPERUSER_* environment variables.")
        try:
            username = args.username
            if username:
                problem = username_problem(db, username)
                if problem:
                    sys.exit(f"Error: {problem}")
            while not username:
                candidate = input("Username: ").strip()
                problem = username_problem(db, candidate)
                if problem:
                    print(f"  - {problem}")
                    continue
                username = candidate
            password = prompt_new_password(username)
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nOperation cancelled.")

    try:
        db.admins.insert_one({
            "username": username,
            "password_hash": hash_password(password),
            "is_superuser": True,
            "created_at": now(),
        })
    except DuplicateKeyError:
        sys.exit("Error: That username is already taken.")
    print("Superuser created successfully.")


# --------------------------------------------------------------------------
# changepassword
# --------------------------------------------------------------------------
def cmd_changepassword(args):
    db = get_db()
    admin = db.admins.find_one({"username": args.username})
    if not admin:
        sys.exit(f"Error: user '{args.username}' does not exist.")
    print(f"Changing password for user '{args.username}'")
    try:
        password = prompt_new_password(args.username)
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nOperation cancelled.")
    db.admins.update_one({"_id": admin["_id"]}, {"$set": {"password_hash": hash_password(password)}})
    print("Password changed successfully.")


# --------------------------------------------------------------------------
# init_db / seed
# --------------------------------------------------------------------------
def cmd_init_db(args):
    get_db()  # get_db() creates the indexes
    print("Indexes are in place.")


def cmd_seed(args):
    import seed_data
    db = get_db()

    for class_name, subjects in seed_data.CLASS_SUBJECTS.items():
        db.class_subjects.update_one(
            {"class_name": class_name},
            {"$setOnInsert": {"class_name": class_name, "subjects": subjects}},
            upsert=True,
        )
    for exam in seed_data.EXAMS:
        db.exams.update_one({"title": exam["title"]}, {"$setOnInsert": exam}, upsert=True)
    print(f"Reference data ready: {db.class_subjects.count_documents({})} classes, "
          f"{db.exams.count_documents({})} exams.")

    if not args.demo:
        print("Tip: add --demo to also create the sample teacher and students.")
        return

    for teacher in seed_data.DEMO_TEACHERS:
        doc = {k: v for k, v in teacher.items() if k != "password"}
        doc["password_hash"] = hash_password(teacher["password"])
        db.teachers.update_one({"teacher_id": doc["teacher_id"]}, {"$setOnInsert": doc}, upsert=True)
    for student in seed_data.DEMO_STUDENTS:
        doc = {k: v for k, v in student.items() if k != "password"}
        doc["password_hash"] = hash_password(student["password"])
        doc["created_at"] = now()
        db.students.update_one({"student_id": doc["student_id"]}, {"$setOnInsert": doc}, upsert=True)

    # Make sure auto-generated IDs continue after the demo ones (TCH-102, STD-1003, ...).
    db.counters.update_one({"_id": "teacher"}, {"$max": {"seq": len(seed_data.DEMO_TEACHERS)}}, upsert=True)
    db.counters.update_one({"_id": "student"}, {"$max": {"seq": len(seed_data.DEMO_STUDENTS)}}, upsert=True)
    print("Demo users ready: TCH-101 / teacherpass123, STD-1001 and STD-1002 / pass123")


# --------------------------------------------------------------------------
# runserver
# --------------------------------------------------------------------------
def cmd_runserver(args):
    import asyncio
    import app as ems_app
    if args.port:
        settings.PORT = args.port
    if args.host:
        settings.HOST = args.host
    try:
        asyncio.run(ems_app.main())
    except KeyboardInterrupt:
        print("\nStopped.")


def build_parser():
    parser = argparse.ArgumentParser(description="EMS Portal management commands")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("createsuperuser", help="Create an admin account (prompts in the terminal)")
    p.add_argument("--username", help="Skip the username prompt")
    p.add_argument("--noinput", action="store_true",
                   help="Non-interactive; reads EMS_SUPERUSER_USERNAME / EMS_SUPERUSER_PASSWORD")
    p.set_defaults(func=cmd_createsuperuser)

    p = sub.add_parser("changepassword", help="Change an admin's password")
    p.add_argument("username")
    p.set_defaults(func=cmd_changepassword)

    p = sub.add_parser("init_db", help="Create MongoDB indexes")
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("seed", help="Load classes, subjects and exam titles")
    p.add_argument("--demo", action="store_true", help="Also create the demo teacher and students")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("runserver", help="Start the web server")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_runserver)
    return parser


if __name__ == "__main__":
    args = build_parser().parse_args()
    args.func(args)
