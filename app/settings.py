"""Configuration. Everything can be overridden with environment variables."""
import os
import secrets
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(BASE_DIR, "templates")




MONGO_URI = os.environ.get("EMS_MONGO_URI", "")
MONGO_DB_NAME = os.environ.get("EMS_DB_NAME", "ems_portal_2")

HOST = os.environ.get("EMS_HOST", "0.0.0.0")
PORT = int(os.environ.get("EMS_PORT", "8888"))
#DEBUG = os.environ.get("EMS_DEBUG", "0").lower() in ("1", "true", "yes")
DEBUG = True
# Set EMS_COOKIE_SECURE=1 when serving over HTTPS.
COOKIE_SECURE = os.environ.get("EMS_COOKIE_SECURE", "0").lower() in ("1", "true", "yes")

COOKIE_SECRET = os.environ.get("EMS_COOKIE_SECRET")
COOKIE_SECRET_IS_RANDOM = not COOKIE_SECRET
if COOKIE_SECRET_IS_RANDOM:
    COOKIE_SECRET = secrets.token_hex(32)

# Teachers may only edit marks for exams in the current or the next year.
CURRENT_YEAR = int(os.environ.get("EMS_CURRENT_YEAR", datetime.now().year))
TEACHER_EDITABLE_YEARS = [CURRENT_YEAR, CURRENT_YEAR + 1]

# School time zone: scheduled result-publish times are entered and shown in this zone.
TIMEZONE = os.environ.get("EMS_TIMEZONE", "Asia/Dhaka")

# Printed on marksheets and admit cards.
SCHOOL_NAME = os.environ.get("EMS_SCHOOL_NAME", "প্রতিষ্ঠানের নাম")   # set EMS_SCHOOL_NAME to your institute's name
SCHOOL_TAGLINE = os.environ.get("EMS_SCHOOL_TAGLINE", "")           # e.g. a motto or "স্থাপিত ১৯৯০"
SCHOOL_ADDRESS = os.environ.get("EMS_SCHOOL_ADDRESS", "")
SCHOOL_EIIN = os.environ.get("EMS_SCHOOL_EIIN", "")                  # shown as "EIIN" when set

# Login security: after LOGIN_MAX_ATTEMPTS wrong passwords in a row (counted within
# LOGIN_WINDOW_MINUTES) that login ID is locked for LOGIN_LOCK_MINUTES.
LOGIN_MAX_ATTEMPTS = int(os.environ.get("EMS_LOGIN_MAX_ATTEMPTS", "5"))
LOGIN_LOCK_MINUTES = int(os.environ.get("EMS_LOGIN_LOCK_MINUTES", "15"))
LOGIN_WINDOW_MINUTES = int(os.environ.get("EMS_LOGIN_WINDOW_MINUTES", "15"))
