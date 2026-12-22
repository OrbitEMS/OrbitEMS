## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# MongoDB must be running (default: mongodb://localhost:27017, database "ems_portal")
export EMS_COOKIE_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")

python manage.py createsuperuser   # prompts for username + password
python manage.py runserver         # http://127.0.0.1:8888
```

### Terminal commands (`manage.py`)

| Command | What it does |
|---|---|
| `createsuperuser` | Interactive: asks for username, then password twice (hidden). Min 8 chars, not all digits. `--username NAME` skips the first prompt. `--noinput` reads `EMS_SUPERUSER_USERNAME` / `EMS_SUPERUSER_PASSWORD` (for scripts/Docker). |
| `changepassword <username>` | Reset an admin password. |
| `init_db` | Creates the MongoDB indexes (the server also does this on start). |
| `runserver [--host H] [--port P]` | Starts Tornado. |

### Configuration (environment variables)

`EMS_MONGO_URI` (default `mongodb://localhost:27017`), `EMS_DB_NAME` (`ems_portal`), `EMS_HOST` (`127.0.0.1`),
`EMS_PORT` (`8888`), `EMS_COOKIE_SECRET` (**set this**), `EMS_COOKIE_SECURE=1` (when behind HTTPS),
`EMS_CURRENT_YEAR` (defaults to the system year — drives the teacher edit-lock), `EMS_DEBUG=1`.

## Layout

```
app.py          Tornado application + routes + startup
handlers.py     All request handlers (sessions, flash, role guards, Jinja2 rendering)
grading.py      evaluate_subject() + GPA/optional-subject calculation
security.py     PBKDF2 password hashing
db.py           Collection docs + indexes
manage.py       createsuperuser / changepassword / seed / init_db / runserver
templates/      Jinja2 templates
tests/          End-to-end tests (in-memory Mongo mock): python -m unittest discover -s tests
```

## MongoDB collections

`admins`, `teachers`, `students` (incl. `optional_subject`), `class_subjects`, `exams`, `results` (one document per student + exam + subject),
`notices`, `counters` (for STD-/TCH- IDs). See `db.py`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

## Subjects and optional subjects

* **Admin > বিষয় (Subjects)** (`/admin/subjects`): pick a class (or add a new one), then add each subject with its
  full marks ("number"), whether it has an MCQ and/or practical part, and whether it is **optional**.
  This setup is the single source of truth: marks entry no longer asks teachers for full marks / MCQ / practical.
* **Student edit panel**: the admin picks which of the class's optional subjects the student took
  (`students.optional_subject`; empty = none).
* **Marks entry**: compulsory subjects list every active student; an optional subject lists only the students who chose it.
* **Results / GPA**: only the student's chosen optional subject counts as the additional subject. Admit cards list the
  subject names (compulsory + the student's own optional one) - no dates, times or routine.
* A subject with saved marks can't be renamed or deleted. Making a subject compulsory clears students' choices of it.
* Students created before this feature have no `optional_subject` field and keep the old behaviour (any optional marks
  row counts) until their edit panel is saved.

## Sections, publishing and result sheets

* **Sections**: Admin > বিষয় > a class > "শাখা" card. Add as many sections as the class has (A, B, ...). Then pick each
  student's section in the student edit panel. A section can't be deleted while students are in it.
  Classes without sections only get a class position.
* **Scheduled publishing**: on the marks-entry page (teacher or admin) and on Admin > ফলাফল ও মার্কশিট, pick an exam and a class
  and choose *publish now*, *publish at a date and time*, or *hold*. Students see nothing (and can't print the marksheet) until
  it is published; the portal tells them when it will be. With no setting the result is visible as soon as it is saved
  (the old behaviour). Times use `EMS_TIMEZONE` (default `Asia/Dhaka`). Teachers can only change this for their own classes
  and only for the current / next year's exams.
* **Positions**: ordered by GPA, then total marks, then student ID. Only students who passed every subject and have all
  compulsory marks entered get a position (class position, and section position if the class has sections).
* **Result sheets** (Admin > ফলাফল ও মার্কশিট): one student's marksheet, all marksheets of a section / class / whole school
  (one A4 page each) and a class result list (tabulation sheet with merit positions). Students can print their own
  marksheet once it is published.



## Newer features

* **Departments (বিভাগ)**: a subject can belong to Science / Arts / Commerce (Admin > বিষয় > subject form). Subjects with no
  department are common. Marks entry, class result lists and GPA only use the subjects of the student's own
  department (`students.group`; Bangla names such as বিজ্ঞান are understood; "General" = common subjects only).
* **Either/or subjects**: give two subjects the same *বিকল্প সেট* name (e.g. Biology + Higher Math). In the student edit panel pick
  which one is compulsory; the other becomes the student's 4th subject. A student has only one 4th subject — if a plain
  optional subject is chosen too, that one is used.
* **Login lock-out**: 5 wrong passwords in a row lock that ID for 15 minutes (`EMS_LOGIN_MAX_ATTEMPTS`, `EMS_LOGIN_LOCK_MINUTES`,
  `EMS_LOGIN_WINDOW_MINUTES`). Counted in `login_attempts`; works the same for IDs that don't exist.
* **Marks history**: every changed mark is stored in `result_audit` (old marks, new marks, who, role, when, IP). View it at
  Admin > নম্বর পরিবর্তনের ইতিহাস (`/admin/audit-log`), with search and exam filter.
* **Notices** are paginated (15 per page) and searchable.
* **PDF**: marksheets have a "পিডিএফ ডাউনলোড" button (`?format=pdf`), rendered with WeasyPrint (`pip install -r requirements.txt`;
  it needs the Pango system library and a Bengali font such as Noto Serif Bengali installed on the server).
* **Search**: students (ID, name, phone, father's name, roll — works together with the class filter), teachers, notices, marks history.
* **Teachers**: Admin > শিক্ষক > সম্পাদনা: change name/phone, reset password, deactivate (blocks login), manage class/section/subject
  permissions, or delete the account.

## Printables, PDF and divisions

* **Marksheet / admit card / result list** use the portal palette (primary `#1E3A8A`, ink `#0F1B33`, slate `#475569`) and
  print one student per A4 page. The marksheet is built from the student's own data: the number split of each subject
  (সৃজনশীল / এমসিকিউ / ব্যবহারিক ...) is shown as table columns, the 4th-subject block, section/roll/division fields and the
  failed-subject box only appear when they apply, and rows tighten automatically so even 15 subjects stay on one page.
  There is no comment line on the marksheet.
* **PDF** (`?format=pdf` / the "পিডিএফ ডাউনলোড" button) never fetches Google Fonts or CDN files. Install a Bengali font on the
  server (`apt install fonts-noto-core` or Noto Serif Bengali) **or** copy any `.ttf`/`.otf` into `static/fonts/` - it is picked up
  automatically. If WeasyPrint or Pango is missing the page shows a message instead of a server error (details in the log,
  logger `ems.pdf`).
* **Two-paper subjects on the marksheet**: parts named like `১ম পত্র সৃজনশীল` / `২য় পত্র` are printed vertically - one main row
  (number + subject) with a sub-row for each paper and a combined `একত্রে` row at the end that carries the grade, GP and class
  highest. The shared part columns (সৃজনশীল / বহুনির্বাচনি / ব্যবহারিক) keep every subject aligned.
* **Divisions**: students of class 9 and above (9-10, 11-12) must have a division - Science / Arts / Commerce - chosen from a
  dropdown in the add / edit student forms (lower classes have none and are stored as "General").
* **Division and section views**: Admin > শিক্ষার্থী and Admin > ফলাফল ও মার্কশিট have class / division / section filters.
  Choosing a division shows (and prints) every section of it together; also choosing a section narrows to that section.
  Admit cards live in Admin > শিক্ষার্থী and Admin > প্রবেশপত্র (`/admin/admit-card-section`), not on the result / marksheet page.
  Batch admit cards: `/admin/admit-cards?class_name=10&group=Science[&section=A][&exam=...]`, marksheets
  `/admin/result-sheets?...&group=Science`, result list `/admin/result-summary?...&group=Science` (all support PDF).
