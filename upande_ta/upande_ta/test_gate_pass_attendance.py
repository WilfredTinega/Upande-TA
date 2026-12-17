# Copyright (c) 2026, Upande LTD and Contributors

"""An approved end-of-day Gate Pass ends the workday (gate_pass_attendance).

Self-contained: builds its own shifts, holiday list, employees and passes, runs HRMS's
real auto attendance over them, and rolls everything back after each test. Passes are
inserted already Approved instead of walking the approval chain, and their on_submit
is run as the workflow would.
"""

import unittest
from unittest.mock import patch

import frappe
from frappe.client import set_value
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_datetime, getdate, nowdate

from upande_ta.upande_ta import gate_pass_attendance as gpa

DAY_SHIFT = "_Test GPA Day 07:10-16:10"
CHEF_SHIFT = "_Test GPA Chef 05:00-14:00"
HOLIDAYS = "_Test GPA Holidays"
STRICT = "Strictly based on Log Type in Employee Checkin"
ALTERNATING = "Alternating entries as IN and OUT during the same shift"

DAY = add_days(getdate(nowdate()), -10)


def at(time):
	return get_datetime(f"{DAY} {time}")


class IntegrationTestGatePassAttendance(IntegrationTestCase):
	def setUp(self):
		frappe.db.savepoint("gpa_test")
		frappe.set_user("Administrator")
		company = frappe.get_all("Company", limit=1, pluck="name")
		gender = frappe.get_all("Gender", limit=1, pluck="name")
		if not company or not gender:
			raise unittest.SkipTest("site has no Company / Gender")
		self.company, self.gender = company[0], gender[0]

		make_masters()
		self.day_emp = self.make_employee("Day", DAY_SHIFT)
		self.chef_emp = self.make_employee("Chef", CHEF_SHIFT)
		configure(enabled=1, no_clock_in=0, types="")

		self.hr_manager = make_hr_manager()
		self.sent = []
		mailer = patch("frappe.sendmail", side_effect=lambda **kw: self.sent.append(kw))
		mailer.start()
		self.addCleanup(mailer.stop)

	def tearDown(self):
		frappe.db.rollback(save_point="gpa_test")

	# --- helpers -------------------------------------------------------------

	def make_employee(self, label, shift):
		employee = (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": f"_Test GPA {label}",
					"company": self.company,
					"gender": self.gender,
					"date_of_birth": "1990-01-01",
					"date_of_joining": add_days(DAY, -365),
					"status": "Active",
					"default_shift": shift,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": employee,
				"holiday_list": HOLIDAYS,
				"from_date": add_days(DAY, -60),
			}
		).submit()
		return employee

	def scan(self, employee, time, log_type, device_id="DEVICE-1"):
		doc = frappe.get_doc(
			{
				"doctype": "Employee Checkin",
				"employee": employee,
				"time": at(time),
				"log_type": log_type,
				"device_id": device_id,
			}
		)
		doc.insert(ignore_permissions=True)
		return doc.name

	def gate_pass(
		self, employee, time_out, actual_time_out=None, returning=0, pass_type="Personal", state="Approved"
	):
		"""An approved pass, with on_submit run as the workflow runs it."""
		doc = frappe.get_doc(
			{
				"doctype": "Gate Pass",
				"employee": employee,
				"employee_name": frappe.db.get_value("Employee", employee, "employee_name"),
				"company": self.company,
				"date": DAY,
				"pass_type": pass_type,
				"time_out": time_out,
				"actual_time_out": actual_time_out,
				"returning_same_day": returning,
				"expected_time_in": "15:00:00" if returning else None,
				"reason": "Target done",
				"supervisor": "Administrator",
				"hod": "Administrator",
				"workflow_state": state,
				"docstatus": 1,
			}
		)
		doc.name = f"_Test GPA {frappe.generate_hash(length=8)}"
		doc.db_insert()
		doc = frappe.get_doc("Gate Pass", doc.name)
		doc.run_method("on_submit")
		return doc

	def record_exit(self, gate_pass, time):
		"""The gate's Record Exit button: frappe.client.set_value on actual_time_out."""
		set_value("Gate Pass", gate_pass.name, {"actual_time_out": time})
		return frappe.get_doc("Gate Pass", gate_pass.name)

	def synthetic(self, gate_pass):
		return frappe.get_all(
			"Employee Checkin",
			filters={gpa.LINK_FIELD: gate_pass.name},
			fields=["name", "time", "log_type", "device_id", "attendance"],
		)

	def auto_attendance(self, shift):
		frappe.get_doc("Shift Type", shift).process_auto_attendance()

	def attendance(self, employee):
		name = gpa.get_attendance(employee, DAY)
		return name and frappe.get_doc("Attendance", name)

	def comments(self, attendance):
		return frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Attendance",
				"reference_name": attendance,
				"comment_type": "Comment",
			},
			pluck="content",
		)

	# --- switch --------------------------------------------------------------

	def test_setting_off_is_a_noop(self):
		configure(enabled=0)
		self.scan(self.chef_emp, "05:00:00", "IN")
		self.scan(self.chef_emp, "07:00:00", "OUT")
		gp = self.gate_pass(self.chef_emp, "08:30:00", actual_time_out="08:40:00")
		self.assertEqual(self.synthetic(gp), [])

		self.auto_attendance(CHEF_SHIFT)
		self.assertEqual(self.attendance(self.chef_emp).status, "Absent")  # 2h < 4h, as before

	# --- synthetic clock-out -------------------------------------------------

	def test_device_in_only_gets_an_out_at_the_actual_time_and_is_present(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "13:00:00", actual_time_out="13:20:00")

		[checkin] = self.synthetic(gp)
		self.assertEqual(
			(get_datetime(checkin.time), checkin.log_type, checkin.device_id),
			(at("13:20:00"), "OUT", gpa.DEVICE_ID),
		)

		self.auto_attendance(DAY_SHIFT)
		att = self.attendance(self.day_emp)
		self.assertEqual((att.status, att.early_exit), ("Present", 0))
		self.assertEqual(get_datetime(att.out_time), at("13:20:00"))
		self.assertAlmostEqual(att.working_hours, 6.25, places=2)

	def test_falls_back_to_the_approved_time_out(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "13:00:00")
		[checkin] = self.synthetic(gp)
		self.assertEqual(get_datetime(checkin.time), at("13:00:00"))

	def test_officer_changing_the_time_moves_the_same_checkin(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "13:00:00")
		[before] = self.synthetic(gp)

		gp = self.record_exit(gp, "13:45:00")
		[moved] = self.synthetic(gp)
		self.assertEqual((moved.name, get_datetime(moved.time)), (before.name, at("13:45:00")))

		# Again after auto attendance linked it: the record follows.
		self.auto_attendance(DAY_SHIFT)
		gp = self.record_exit(gp, "14:00:00")
		[moved] = self.synthetic(gp)
		att = self.attendance(self.day_emp)
		self.assertEqual(
			(moved.name, get_datetime(moved.time), moved.attendance), (before.name, at("14:00:00"), att.name)
		)
		self.assertEqual(get_datetime(att.out_time), at("14:00:00"))
		self.assertAlmostEqual(att.working_hours, 6.92, places=2)

	def test_no_double_synthetic_checkins_on_repeated_saves(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "13:00:00")
		for _i in range(3):
			gp = self.record_exit(gp, "13:20:00")
			gpa.on_gate_pass_change(gp)
		self.assertEqual(len(self.synthetic(gp)), 1)

	def test_a_later_device_clock_out_wins(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		self.scan(self.day_emp, "16:15:00", "OUT")
		gp = self.gate_pass(self.day_emp, "13:00:00")
		self.assertEqual(self.synthetic(gp), [])

	def test_never_later_than_the_shift_end(self):
		# A gate pass is an early release: it must not create overtime.
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "18:00:00", actual_time_out="18:30:00")
		[checkin] = self.synthetic(gp)
		self.assertEqual(get_datetime(checkin.time), at("16:10:00"))

	def test_returning_same_day_pass_does_nothing(self):
		self.scan(self.chef_emp, "05:00:00", "IN")
		self.scan(self.chef_emp, "07:00:00", "OUT")
		gp = self.gate_pass(self.chef_emp, "08:30:00", returning=1)
		self.assertEqual(self.synthetic(gp), [])
		self.auto_attendance(CHEF_SHIFT)
		self.assertEqual(self.attendance(self.chef_emp).status, "Absent")

	def test_rejected_pass_does_nothing(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "13:00:00", state="Rejected")
		self.assertEqual(self.synthetic(gp), [])

	def test_pass_type_filter(self):
		configure(types="Official\nMedical")
		self.scan(self.day_emp, "07:05:00", "IN")
		personal = self.gate_pass(self.day_emp, "12:00:00", pass_type="Personal")
		self.assertEqual(self.synthetic(personal), [])
		official = self.gate_pass(self.day_emp, "13:00:00", pass_type="Official")
		self.assertEqual(len(self.synthetic(official)), 1)

	# --- attendance ----------------------------------------------------------

	def test_chef_shift_under_four_hours_is_still_present(self):
		self.scan(self.chef_emp, "05:00:00", "IN")
		self.gate_pass(self.chef_emp, "08:30:00")
		self.auto_attendance(CHEF_SHIFT)

		att = self.attendance(self.chef_emp)
		self.assertEqual((att.status, att.early_exit), ("Present", 0))
		self.assertAlmostEqual(att.working_hours, 3.5, places=2)  # computed hours kept
		self.assertTrue(any("Gate Pass" in c for c in self.comments(att.name)))

	def test_approved_after_absent_is_corrected_in_place(self):
		self.scan(self.chef_emp, "05:00:00", "IN")
		self.scan(self.chef_emp, "07:30:00", "OUT")
		self.auto_attendance(CHEF_SHIFT)
		before = self.attendance(self.chef_emp)
		self.assertEqual(before.status, "Absent")

		gp = self.gate_pass(self.chef_emp, "08:30:00")
		att = self.attendance(self.chef_emp)
		self.assertEqual(att.name, before.name)
		self.assertEqual((att.status, att.early_exit, att.docstatus), ("Present", 0, 1))
		self.assertEqual(get_datetime(att.out_time), at("08:30:00"))
		self.assertAlmostEqual(att.working_hours, 3.5, places=2)
		[comment] = [c for c in self.comments(att.name) if gp.name in c]
		self.assertIn("Was Absent", comment)

		# The synthetic checkin is linked, so auto attendance does not reprocess it.
		[checkin] = self.synthetic(gp)
		self.assertEqual(checkin.attendance, att.name)
		self.auto_attendance(CHEF_SHIFT)
		self.assertEqual(frappe.db.get_value("Employee Checkin", checkin.name, "skip_auto_attendance"), 0)

	def test_on_leave_attendance_is_untouched(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		leave = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.day_emp,
				"attendance_date": DAY,
				"status": "On Leave",
				"company": self.company,
				"docstatus": 1,
			}
		)
		leave.name = f"_Test GPA {frappe.generate_hash(length=8)}"
		leave.db_insert()

		self.gate_pass(self.day_emp, "13:00:00")
		att = frappe.get_doc("Attendance", leave.name)
		self.assertEqual((att.status, att.out_time, att.working_hours), ("On Leave", None, 0))

	# --- no clock-in ---------------------------------------------------------

	def test_no_clock_in_with_the_setting_off_creates_nothing(self):
		gp = self.gate_pass(self.day_emp, "13:00:00")
		self.assertEqual(self.synthetic(gp), [])
		self.auto_attendance(DAY_SHIFT)
		self.assertEqual(self.attendance(self.day_emp).status, "Absent")

	def test_no_clock_in_with_the_setting_on_is_present_with_a_comment(self):
		configure(no_clock_in=1)
		gp = self.gate_pass(self.chef_emp, "08:30:00")
		self.assertEqual(len(self.synthetic(gp)), 1)
		self.auto_attendance(CHEF_SHIFT)

		att = self.attendance(self.chef_emp)
		self.assertEqual(att.status, "Present")
		# HRMS would read the lone OUT as an 08:30 clock-in on an Alternating shift.
		self.assertEqual((att.in_time, get_datetime(att.out_time)), (None, at("08:30:00")))
		self.assertTrue(any("No clock-in recorded" in c for c in self.comments(att.name)))

	def test_no_clock_in_on_a_day_shift_is_present_with_a_comment(self):
		configure(no_clock_in=1)
		self.gate_pass(self.day_emp, "13:00:00")
		self.auto_attendance(DAY_SHIFT)
		att = self.attendance(self.day_emp)
		self.assertEqual((att.status, att.early_exit), ("Present", 0))
		self.assertTrue(any("No clock-in recorded" in c for c in self.comments(att.name)))

	# --- cancel --------------------------------------------------------------

	def test_cancel_removes_the_checkin_keeps_attendance_and_tells_hr(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "13:00:00")
		self.auto_attendance(DAY_SHIFT)
		att = self.attendance(self.day_emp)

		gp.cancel()
		self.assertEqual(self.synthetic(gp), [])
		self.assertEqual(frappe.db.get_value("Attendance", att.name, ["status", "docstatus"]), ("Present", 1))
		self.assertTrue(any("cancelled" in c for c in self.comments(att.name)))
		[mail] = self.sent
		self.assertIn(self.hr_manager, mail["recipients"])
		self.assertIn(gp.name, mail["subject"])

	def test_cancel_works_with_the_setting_switched_off(self):
		self.scan(self.day_emp, "07:05:00", "IN")
		gp = self.gate_pass(self.day_emp, "13:00:00")
		configure(enabled=0)
		gp.cancel()
		self.assertEqual(self.synthetic(gp), [])

	# --- IN/OUT normalizer ---------------------------------------------------

	def test_normalizer_never_relabels_a_gate_pass_checkin(self):
		from upande_ta.upande_ta.overrides.employee_checkin import normalize_checkin_directions

		gp = self.gate_pass(self.day_emp, "13:00:00")  # no scan yet: nothing made
		configure(no_clock_in=1)
		gpa.on_gate_pass_change(gp)
		self.scan(self.day_emp, "15:00:00", "IN")  # a device scan after the gate

		with patch.object(frappe.db, "commit"):
			normalize_checkin_directions(target_date=DAY, days=1)

		[checkin] = self.synthetic(gp)
		self.assertEqual(checkin.log_type, "OUT")


# --- setup -----------------------------------------------------------------------


def configure(enabled=None, no_clock_in=None, types=None):
	for field, value in (
		(gpa.ENABLED_FIELD, enabled),
		(gpa.NO_CLOCK_IN_FIELD, no_clock_in),
		(gpa.PASS_TYPES_FIELD, types),
	):
		if value is not None:
			frappe.db.set_single_value(gpa.SETTINGS_DOCTYPE, field, value)


def make_hr_manager():
	email = "_test_gpa_hr@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "_Test GPA HR", "send_welcome_email": 0}
		).insert(ignore_permissions=True)
	frappe.get_doc("User", email).add_roles("HR Manager")
	return email


def make_masters():
	if not frappe.db.exists("Holiday List", HOLIDAYS):
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": HOLIDAYS,
				"from_date": add_days(DAY, -90),
				"to_date": add_days(DAY, 90),
				"holidays": [{"holiday_date": add_days(DAY, 60), "description": "Far away"}],
			}
		).insert(ignore_permissions=True)

	for name, start, end, mode, basis, absent_below in (
		(DAY_SHIFT, "07:10:00", "16:10:00", STRICT, "Every Valid Check-in and Check-out", 0),
		(CHEF_SHIFT, "05:00:00", "14:00:00", ALTERNATING, "First Check-in and Last Check-out", 4),
	):
		if frappe.db.exists("Shift Type", name):
			frappe.delete_doc("Shift Type", name, force=True, ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Shift Type",
				"__newname": name,
				"start_time": start,
				"end_time": end,
				"determine_check_in_and_check_out": mode,
				"working_hours_calculation_based_on": basis,
				"working_hours_threshold_for_absent": absent_below,
				"begin_check_in_before_shift_start_time": 60,
				"allow_check_out_after_shift_end_time": 60,
				"enable_auto_attendance": 1,
				"enable_early_exit_marking": 1,
				"holiday_list": HOLIDAYS,
				"process_attendance_after": DAY,
				"last_sync_of_checkin": f"{add_days(DAY, 1)} 00:00:00",
			}
		).insert(ignore_permissions=True)
