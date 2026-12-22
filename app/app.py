"""EMS Portal - Tornado + MongoDB + Jinja2.

Run with:  python manage.py runserver     (or: python app.py)
"""
import asyncio
import logging
import sys
import tornado.autoreload
import jinja2
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from tornado.web import Application
import tornado
import handlers as h
from grading import (GRADE_SCALE, group_label, letter_for_gpa, marks_columns, part_cells, parts_list,
                     remark_for, subject_lines)
import settings
from db import ensure_indexes

ROUTES = [
	(r"/", h.HomeHandler),
	(r"/student/login", h.StudentLoginHandler),
	(r"/student/portal", h.StudentPortalHandler),
	(r"/teacher/login", h.TeacherLoginHandler),
	(r"/marks-entry", h.MarksEntryHandler),
	(r"/admin/login", h.AdminLoginHandler),
	(r"/admin/students", h.AdminStudentsHandler),
	(r"/admin/student/view/([^/]+)", h.AdminViewStudentHandler),
	(r"/admin/student/edit/([^/]+)", h.AdminEditStudentHandler),
	(r"/admin/student/delete/([^/]+)", h.AdminDeleteStudentHandler),
	(r"/admin/admit-card/([^/]+)", h.AdminAdmitCardHandler),
	(r"/admin/admit-cards", h.AdminAdmitCardsHandler),
	(r"/admin/admit-card-section", h.AdminAdmitCardSectionHandler),
	(r"/admin/teachers", h.AdminTeachersHandler),
	(r"/admin/teacher/edit/([^/]+)", h.AdminEditTeacherHandler),
	(r"/admin/teacher/delete/([^/]+)", h.AdminDeleteTeacherHandler),
	(r"/admin/teacher/delete-assignment", h.AdminDeleteAssignmentHandler),
	(r"/admin/audit-log", h.AdminAuditLogHandler),
	(r"/admin/subjects", h.AdminSubjectsHandler),
	(r"/admin/exams", h.AdminExamsHandler),
	(r"/admin/results", h.AdminResultsHandler),
	(r"/admin/result-sheets", h.AdminResultSheetsHandler),
	(r"/admin/result-sheet/([^/]+)", h.AdminResultSheetHandler),
	(r"/admin/result-summary", h.AdminResultSummaryHandler),
	(r"/results/publish", h.PublishResultsHandler),
	(r"/student/result-sheet", h.StudentResultSheetHandler),
	(r"/notices", h.NoticesHandler),
	(r"/notices/delete/([0-9a-fA-F]{24})", h.DeleteNoticeHandler),
	(r"/logout", h.LogoutHandler),
]


def make_app(db):
	app = Application(
		ROUTES,
		cookie_secret=settings.COOKIE_SECRET,
		xsrf_cookies=True,
		xsrf_cookie_kwargs={"httponly": True, "samesite": "Lax", "secure": settings.COOKIE_SECURE},
		debug=settings.DEBUG,
		static_path="static",
	)
	app.db = db
	app.jinja = jinja2.Environment(
		loader=jinja2.FileSystemLoader(settings.TEMPLATE_DIR),
		autoescape=True,
		auto_reload=settings.DEBUG,
	)
	app.jinja.globals.update(parts_list=parts_list, letter_for_gpa=letter_for_gpa,
	                         remark_for=remark_for, grade_scale=GRADE_SCALE, marks_columns=marks_columns,
	                         part_cells=part_cells, group_label=group_label,
	                         subject_lines=subject_lines)
	return app


async def main():
	logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
	if settings.COOKIE_SECRET_IS_RANDOM:
		logging.warning("EMS_COOKIE_SECRET is not set - using a random secret, so everyone is "
						"logged out on every restart. Set a fixed value for real use.")
	client = AsyncMongoClient(settings.MONGO_URI, serverSelectionTimeoutMS=5000)
	db = client[settings.MONGO_DB_NAME]
	try:
		await ensure_indexes(db)
		has_admin = await db.admins.find_one({}, {"_id": 1})
	except PyMongoError as exc:
		sys.exit(f"Can't reach MongoDB at {settings.MONGO_URI}\n  {str(exc).split(' (configured')[0]}")
	if not has_admin:
		logging.warning("No admin account exists yet. Create one with:  python manage.py createsuperuser")

	tornado.autoreload.watch(__file__)
	tornado.autoreload.start()   

	app = make_app(db)
	app.listen(settings.PORT, address=settings.HOST)
	
 
	logging.info("EMS Portal running at http://%s:%s  (Ctrl+C to stop)", settings.HOST, settings.PORT)
	await asyncio.Event().wait()


if __name__ == "__main__":
	try:
		asyncio.run(main())
	except KeyboardInterrupt:
		pass
