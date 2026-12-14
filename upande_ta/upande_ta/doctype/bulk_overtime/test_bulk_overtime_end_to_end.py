# Copyright (c) 2026, Upande LTD and Contributors
# See license.txt

"""End-to-end tests for the overtime chain::

    Overtime Request (approved) -> Bulk Overtime -> Overtime Slip -> Additional Salary

``test_bulk_overtime.py`` next door proves the arithmetic in isolation and needs
no site. This file proves the wiring: that an approved request is found, checked
against the right attendance record, classified by the holiday list in force on
that date, paid the lower of requested and worked, and turned into a submitted
Overtime Slip that creates the Additional Salary payroll reads.

Needs a database, so the class is skipped when this process is not attached to a
site. Everything it creates is rolled back by IntegrationTestCase.
"""

import unittest

try:
	import frappe
except ImportError:  # pragma: no cover — bare stdlib run, outside a bench
	frappe = None

try:  # frappe v16+
	from frappe.tests import IntegrationTestCase as _TestCase
except ImportError:  # pragma: no cover
	try:  # frappe v15
		from frappe.tests.utils import FrappeTestCase as _TestCase
	except ImportError:
		_TestCase = unittest.TestCase

EXTRA_TEST_RECORD_DEPENDENCIES = []
IGNORE_TEST_RECORD_DEPENDENCIES = [
	"Additional Salary",
	"Attendance",
	"Bulk Overtime",
	"Company",
	"Department",
	"Designation",
	"Employee",
	"Farm",
	"Gender",
	"Holiday List",
	"Overtime Request",
	"Overtime Slip",
	"Overtime Type",
	"Salary Component",
	"Salary Structure",
	"Shift Type",
]

PREFIX = "_Test BOT"
SHIFT = f"{PREFIX} Shift"
HOLIDAY_LIST = f"{PREFIX} Holidays"
#: One type carries every rate: 1.5x normally, 2x on a weekly off or a public
#: holiday. That is what the Overtime Slip pays by.
OT_TYPE = f"{PREFIX} Overtime Type"
COMPONENT = f"{PREFIX} Overtime"

#: Shift is 08:00-17:00, so nine hours cover the day and anything beyond is
#: overtime on a working day.
SHIFT_HOURS = 9.0


def _site_connected() -> bool:
	if frappe is None:
		return False
	try:
		return bool(getattr(frappe.local, "site", None)) and frappe.db is not None
	except Exception:
		return False


class IntegrationTestBulkOvertimeEndToEnd(_TestCase):
	# ──────────────────────────────────────────────────────────────────────
	# Fixtures
	# ──────────────────────────────────────────────────────────────────────

	@classmethod
	def setUpClass(cls):
		if not _site_connected():
			raise unittest.SkipTest("Bulk Overtime end-to-end tests need a site; none is configured.")

		super().setUpClass()

		from frappe.utils import add_days, getdate, nowdate

		companies = frappe.get_all("Company", limit=1, pluck="name")
		if not companies:
			raise unittest.SkipTest("no Company on this site")
		cls.company = companies[0]

		genders = frappe.get_all("Gender", limit=1, pluck="name")
		if not genders:
			raise unittest.SkipTest("no Gender records on this site")

		today = getdate(nowdate())
		# A closed period in the past: overtime is paid once it has been worked.
		cls.to_date = add_days(today, -1)
		cls.from_date = add_days(cls.to_date, -6)
		cls.working_day = cls.from_date  # attendance: 11.5h on a 9h shift
		cls.rest_day = add_days(cls.from_date, 1)  # weekly off, 4h worked
		cls.public_holiday = add_days(cls.from_date, 2)  # holiday, 5h worked
		cls.short_day = add_days(cls.from_date, 3)  # 10h: less OT than requested
		cls.no_punch_day = add_days(cls.from_date, 4)  # Present, no working hours

		cls._quieten_workflow_emails("Overtime Request", "Bulk Overtime")

		cls._make_shift()
		cls._make_holiday_list()
		cls._make_overtime_type()
		cls.employee = cls._make_employee(add_days(today, -400), genders[0])
		cls._assign_holiday_list(cls.employee, HOLIDAY_LIST, add_days(today, -365))
		# Additional Salary refuses an employee with no salary structure, so the
		# pay-out half of the chain needs one even on a Fixed Hourly Rate type.
		cls._assign_salary_structure(add_days(today, -365))

		cls._mark_attendance(cls.working_day, 11.5)
		cls._mark_attendance(cls.rest_day, 4)
		cls._mark_attendance(cls.public_holiday, 5)
		cls._mark_attendance(cls.short_day, 10)
		cls._mark_attendance(cls.no_punch_day, 0)

	@classmethod
	def _quieten_workflow_emails(cls, *doctypes):
		"""Stop the approval workflow's e-mail from taking the submit with it.

		``process_workflow_actions`` enqueues the approver e-mail with
		``now=frappe.in_test`` (frappe/workflow/doctype/workflow_action), so
		under the test runner it runs inline inside this transaction rather
		than in a worker after commit — and when it unwinds, the submit that
		triggered it is rolled back with it, leaving a document that reports
		docstatus 1 in memory and 0 in the database.

		Production is unaffected: there the job is enqueued after commit. The
		workflow itself stays active, so these tests still exercise the part
		that matters — Approved mapping to docstatus 1.
		"""
		for doctype in doctypes:
			for name in frappe.get_all(
				"Workflow", filters={"document_type": doctype, "is_active": 1}, pluck="name"
			):
				frappe.db.set_value("Workflow", name, "send_email_alert", 0)
				frappe.clear_document_cache("Workflow", name)

	@classmethod
	def _make_shift(cls):
		if frappe.db.exists("Shift Type", SHIFT):
			return
		frappe.get_doc(
			{"doctype": "Shift Type", "name": SHIFT, "start_time": "08:00:00", "end_time": "17:00:00"}
		).insert(ignore_permissions=True)

	@classmethod
	def _make_holiday_list(cls):
		from frappe.utils import add_days, getdate, nowdate

		if frappe.db.exists("Holiday List", HOLIDAY_LIST):
			frappe.delete_doc("Holiday List", HOLIDAY_LIST, force=True, ignore_permissions=True)

		today = getdate(nowdate())
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": HOLIDAY_LIST,
				"from_date": add_days(today, -365),
				"to_date": add_days(today, 365),
				"holidays": [
					{"holiday_date": cls.rest_day, "description": "Weekly Off", "weekly_off": 1},
					{"holiday_date": cls.public_holiday, "description": "Public Holiday", "weekly_off": 0},
				],
			}
		).insert(ignore_permissions=True)

	@classmethod
	def _make_overtime_type(cls):
		if not frappe.db.exists("Salary Component", COMPONENT):
			frappe.get_doc(
				{
					"doctype": "Salary Component",
					"salary_component": COMPONENT,
					"type": "Earning",
					"salary_component_abbr": "TOT",
				}
			).insert(ignore_permissions=True)

		# Fixed Hourly Rate keeps the test independent of Salary Structures:
		# the amount is rate x multiplier x hours, nothing else.
		if frappe.db.exists("Overtime Type", OT_TYPE):
			frappe.db.set_value("Overtime Type", OT_TYPE, "maximum_overtime_hours_allowed", 0)
			return
		frappe.get_doc(
			{
				"doctype": "Overtime Type",
				"name": OT_TYPE,
				"overtime_salary_component": COMPONENT,
				"standard_multiplier": 1.5,
				"applicable_for_weekend": 1,
				"weekend_multiplier": 2.0,
				"applicable_for_public_holiday": 1,
				"public_holiday_multiplier": 2.0,
				"overtime_calculation_method": "Fixed Hourly Rate",
				"hourly_rate": 100,
			}
		).insert(ignore_permissions=True)

	@classmethod
	def _make_employee(cls, date_of_joining, gender) -> str:
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": f"{PREFIX} Employee",
				"company": cls.company,
				"gender": gender,
				"status": "Active",
				"date_of_birth": "1990-01-01",
				"date_of_joining": date_of_joining,
				"default_shift": SHIFT,
			}
		)
		cls._fill_mandatory_fields(employee)
		# upande_payroll prices overtime off the employee's Basic Pay, and
		# refuses rather than paying nothing for hours actually worked
		if employee.meta.has_field("basic_pay"):
			employee.basic_pay = 50000
		return employee.insert(ignore_permissions=True).name

	@classmethod
	def _fill_mandatory_fields(cls, doc):
		"""Sites make their own Employee fields mandatory — an Employee Number,
		a Unit/Division, an Employee Category — through Custom Fields and
		Property Setters alike, so the meta is what to read. None of them are
		what this file tests, so anything still empty gets a plausible value
		rather than one hard-coded for a single site."""
		for df in doc.meta.fields:
			if not df.reqd or doc.get(df.fieldname):
				continue
			if df.fieldtype == "Link":
				value = frappe.db.get_value(df.options, {}, "name")
				if not value:
					raise unittest.SkipTest(f"no {df.options} to satisfy {doc.doctype}.{df.fieldname}")
				doc.set(df.fieldname, value)
			elif df.fieldtype == "Select":
				doc.set(df.fieldname, (df.options or "").split("\n")[0])
			elif df.fieldtype in ("Int", "Float", "Currency"):
				doc.set(df.fieldname, 1)
			elif df.fieldtype in ("Date", "Datetime"):
				doc.set(df.fieldname, frappe.utils.nowdate())
			else:
				doc.set(df.fieldname, frappe.generate_hash(length=10))

	@classmethod
	def _basic_component(cls) -> str:
		"""ERPNext ships a "Basic" earning, but not every site keeps that name."""
		basic = f"{PREFIX} Basic"
		if frappe.db.exists("Salary Component", "Basic"):
			return "Basic"
		if not frappe.db.exists("Salary Component", basic):
			frappe.get_doc(
				{
					"doctype": "Salary Component",
					"salary_component": basic,
					"type": "Earning",
					"salary_component_abbr": "TBAS",
				}
			).insert(ignore_permissions=True)
		return basic

	@classmethod
	def _assign_salary_structure(cls, from_date):
		structure_name = f"{PREFIX} Structure"
		currency = frappe.db.get_value("Company", cls.company, "default_currency")

		if not frappe.db.exists("Salary Structure", structure_name):
			structure = frappe.get_doc(
				{
					"doctype": "Salary Structure",
					"name": structure_name,
					"company": cls.company,
					"payroll_frequency": "Monthly",
					"currency": currency,
					"earnings": [
						{
							"salary_component": cls._basic_component(),
							"amount": 50000,
							"amount_based_on_formula": 0,
						}
					],
				}
			)
			structure.insert(ignore_permissions=True)
			structure.submit()

		assignment = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": cls.employee,
				"salary_structure": structure_name,
				"company": cls.company,
				"currency": currency,
				"from_date": from_date,
				"base": 50000,
			}
		)
		assignment.insert(ignore_permissions=True)
		assignment.submit()

	@classmethod
	def _assign_holiday_list(cls, employee, holiday_list, from_date):
		assignment = frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": employee,
				"holiday_list": holiday_list,
				"from_date": from_date,
			}
		)
		assignment.insert(ignore_permissions=True)
		assignment.submit()

	@classmethod
	def _mark_attendance(cls, date, working_hours):
		attendance = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": cls.employee,
				"attendance_date": date,
				"status": "Present",
				"company": cls.company,
				"shift": SHIFT,
				"working_hours": working_hours,
			}
		)
		attendance.insert(ignore_permissions=True)
		attendance.submit()

	#: IntegrationTestCase rolls back once at class cleanup, not between tests.
	SAVEPOINT = "bulk_overtime_end_to_end"

	def setUp(self):
		super().setUp()
		frappe.db.savepoint(self.SAVEPOINT)
		self.addCleanup(self._rollback_to_savepoint)
		# most tests submit a batch directly; approval has its own tests below
		frappe.db.set_single_value("Biometric Setting", "limit_overtime_approval", 1)
		# The fixture's week has working days with no attendance (and a Present
		# day with no hours), which swapped_rest_days reads as the rest day
		# moved, so the rest day worked here would pay as a working day. These
		# tests are about the rest of the chain; the swap has its own tests in
		# test_bulk_overtime.TestSwappedRestDays.
		from unittest.mock import patch

		from upande_ta.upande_ta.doctype.bulk_overtime.bulk_overtime import BulkOvertime

		no_swaps = patch.object(BulkOvertime, "swapped_rest_days", return_value={})
		no_swaps.start()
		self.addCleanup(no_swaps.stop)

	def _rollback_to_savepoint(self):
		try:
			frappe.db.rollback(save_point=self.SAVEPOINT)
		except Exception:
			pass

	# ──────────────────────────────────────────────────────────────────────
	# Helpers
	# ──────────────────────────────────────────────────────────────────────

	def make_request(self, dates_and_hours: dict, submit: bool = True):
		"""One Overtime Request per date, as the desk creates them."""
		names = []
		for date, hours in dates_and_hours.items():
			request = frappe.get_doc(
				{
					"doctype": "Overtime Request",
					"company": self.company,
					"overtime_date": date,
					"reason": "Peak season",
					"overtime_type": OT_TYPE,
					"default_requested_hours": hours,
					"employees": [{"employee": self.employee, "requested_hours": hours}],
				}
			)
			# one employee on several requests a week is what these tests
			# need; the weekly limit has its own tests with the request
			request.flags.ignore_weekly_limit = True
			request.insert(ignore_permissions=True)
			if submit:
				request.submit()
			names.append(request.name)
		return names

	def make_range_request(self, from_date, to_date, hours, submit: bool = True):
		"""One request covering a range, the way the Week and Month pickers save
		it. Its hours are *per day*: the range says which days are covered, not
		how the hours are shared out over them."""
		request = frappe.get_doc(
			{
				"doctype": "Overtime Request",
				"company": self.company,
				"request_for": "Date Range",
				"overtime_date": from_date,
				"to_date": to_date,
				"reason": "Peak season",
				"overtime_type": OT_TYPE,
				"default_requested_hours": hours,
				"employees": [{"employee": self.employee, "requested_hours": hours}],
			}
		)
		request.flags.ignore_weekly_limit = True
		request.insert(ignore_permissions=True)
		if submit:
			request.submit()
		return request

	def make_bulk_overtime_for(self, requests):
		"""A batch that pays only the requests named, the way the picker does."""
		doc = frappe.get_doc(
			{
				"doctype": "Bulk Overtime",
				"company": self.company,
				"from_date": self.from_date,
				"to_date": self.to_date,
			}
		)
		doc.get_overtime(overtime_requests=requests)
		return doc

	def make_bulk_overtime(self):
		doc = frappe.get_doc(
			{
				"doctype": "Bulk Overtime",
				"company": self.company,
				"from_date": self.from_date,
				"to_date": self.to_date,
			}
		)
		doc.get_overtime()
		return doc

	def rows_by_date(self, doc):
		from frappe.utils import getdate

		return {getdate(row.overtime_date): row for row in self.own_rows(doc)}

	def own_rows(self, doc) -> list:
		"""Only this test's employee. These run against a working site, which
		has approved requests of its own that Bulk Overtime rightly picks up."""
		return [row for row in doc.bulk_overtime_entries if row.employee == self.employee]

	# ──────────────────────────────────────────────────────────────────────
	# Tests
	# ──────────────────────────────────────────────────────────────────────

	def test_only_approved_requests_are_picked_up(self):
		self.make_request({self.working_day: 2}, submit=False)
		doc = self.make_bulk_overtime()
		self.assertEqual(len(self.own_rows(doc)), 0, "a draft request must not be paid")

		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()
		self.assertEqual(len(self.own_rows(doc)), 1)

	def test_a_week_is_paid_on_the_hours_past_the_weekly_base(self):
		"""Worked 25.5h on the week's other days against a 20h base -> 5.5h
		overtime; the 5h on the public holiday count on their own date. Of
		the 8h requested the holiday is paid first, the 3h left on the last
		day worked."""
		from frappe.utils import getdate

		self.make_range_request(self.from_date, self.to_date, 1)
		doc = self.make_bulk_overtime()
		doc.refresh_entries()
		rows = self.rows_by_date(doc)
		days = [rows[d] for d in (self.working_day, self.rest_day, self.public_holiday, self.short_day)]
		week = frappe._dict(requested=8.0, elsewhere=0.0, from_date=self.from_date, to_date=self.to_date)

		doc.settle_week_over_base(week, days, 20, 0.0)

		self.assertEqual(
			{getdate(r.overtime_date): r.approved_hours for r in days},
			{self.working_day: 0, self.rest_day: 0, self.public_holiday: 5, self.short_day: 3},
		)
		self.assertEqual({r.status for r in days}, {"Capped at Request"})

	def test_a_week_cut_by_the_payroll_period_is_counted_whole(self):
		"""Each half of a week the payroll period splits is paid only what
		lands on its own dates, out of the whole week's hours past the base,
		so the two halves pay what the uncut week would."""
		from frappe.utils import add_days, getdate

		monday = add_days(self.working_day, -getdate(self.working_day).weekday())
		sunday = add_days(monday, 6)
		self.make_range_request(monday, sunday, 1)
		doc = self.make_bulk_overtime()
		doc.from_date, doc.to_date = monday, sunday
		doc.refresh_entries()

		def settle(start, end):
			days = [r for d, r in sorted(self.rows_by_date(doc).items()) if start <= d <= end]
			if not days:
				return {}
			week = frappe._dict(requested=100.0, elsewhere=0.0, from_date=start, to_date=end)
			doc.settle_week_over_base(week, days, 1, 0.0)
			return {getdate(r.overtime_date): r.approved_hours for r in days}

		whole = settle(monday, sunday)
		first = settle(monday, self.working_day)
		second = settle(add_days(self.working_day, 1), sunday)

		self.assertTrue(sum(whole.values()) > 0)
		self.assertEqual({**first, **second}, whole)

	def test_the_weekly_base_is_the_companys_own(self):
		from upande_ta.upande_ta.doctype.bulk_overtime.bulk_overtime import weekly_base_hours

		settings = frappe.get_single("Biometric Setting")
		# a bare site has no device server set, which the form requires
		settings.flags.ignore_mandatory = True
		before = (settings.enable_weekly_overtime, [r.as_dict() for r in settings.weekly_overtime_companies])
		try:
			settings.enable_weekly_overtime = 1
			settings.set("weekly_overtime_companies", [{"company": self.company, "weekly_hours": 46}])
			settings.save(ignore_permissions=True)
			self.assertEqual(weekly_base_hours(self.company), 46)
			self.assertEqual(weekly_base_hours("_No Such Company"), 0)

			settings.enable_weekly_overtime = 0
			settings.save(ignore_permissions=True)
			self.assertEqual(weekly_base_hours(self.company), 0)
		finally:
			settings.reload()
			settings.flags.ignore_mandatory = True
			settings.enable_weekly_overtime = before[0]
			settings.set(
				"weekly_overtime_companies",
				[{"company": r.company, "weekly_hours": r.weekly_hours} for r in before[1]],
			)
			settings.save(ignore_permissions=True)

	def test_hours_and_day_types_across_the_period(self):
		self.make_request(
			{
				self.working_day: 2,  # worked 2.5 over the shift -> capped at 2
				self.rest_day: 6,  # worked 4 on a weekly off -> all 4 paid
				self.public_holiday: 5,  # worked 5 on a holiday -> all 5 paid
				self.short_day: 3,  # worked 1 over the shift -> 1 paid
				self.no_punch_day: 2,  # Present, no hours -> nothing
			}
		)
		rows = self.rows_by_date(self.make_bulk_overtime())

		self.assertEqual(
			(
				rows[self.working_day].day_type,
				rows[self.working_day].biometric_hours,
				rows[self.working_day].approved_hours,
				rows[self.working_day].status,
			),
			("Working Day", 2.5, 2, "Capped at Request"),
		)
		self.assertEqual(
			(rows[self.rest_day].day_type, rows[self.rest_day].approved_hours, rows[self.rest_day].status),
			("Rest Day", 4, "Worked Less"),
		)
		self.assertEqual(
			(
				rows[self.public_holiday].day_type,
				rows[self.public_holiday].approved_hours,
				rows[self.public_holiday].status,
			),
			("Public Holiday", 5, "Matched"),
		)
		self.assertEqual(rows[self.short_day].approved_hours, 1)
		self.assertEqual(
			(rows[self.no_punch_day].approved_hours, rows[self.no_punch_day].status), (0, "No Clock-Out")
		)

	def test_overtime_type_comes_from_the_request(self):
		self.make_request({self.working_day: 2, self.rest_day: 4})
		rows = self.rows_by_date(self.make_bulk_overtime())

		self.assertEqual(rows[self.working_day].overtime_type, OT_TYPE)
		self.assertEqual(rows[self.rest_day].overtime_type, OT_TYPE)

	def test_daily_cap_comes_from_the_overtime_type(self):
		self.make_request({self.working_day: 3})  # 2.5 hours of overtime worked

		frappe.db.set_value("Overtime Type", OT_TYPE, "maximum_overtime_hours_allowed", 1)
		rows = self.rows_by_date(self.make_bulk_overtime())
		self.assertEqual(rows[self.working_day].biometric_hours, 1, "the type's daily cap applies")

		frappe.db.set_value("Overtime Type", OT_TYPE, "maximum_overtime_hours_allowed", 0)
		rows = self.rows_by_date(self.make_bulk_overtime())
		self.assertEqual(rows[self.working_day].biometric_hours, 2.5)

	def test_approved_hours_cannot_be_typed_in(self):
		"""Hours come from the attendance only: a figure typed into Approved,
		or a row marked as overridden, goes back to what was worked."""
		self.make_request({self.no_punch_day: 2})
		doc = self.make_bulk_overtime()
		row = self.own_rows(doc)[0]
		row.manual_override = 1
		row.approved_hours = 2
		doc.refresh_entries()

		row = self.own_rows(doc)[0]
		self.assertEqual((row.manual_override, row.approved_hours), (0, 0))

	def test_submit_creates_a_slip_and_an_additional_salary(self):
		self.make_request({self.working_day: 2, self.rest_day: 4})
		doc = self.make_bulk_overtime()
		doc.insert(ignore_permissions=True)
		doc.submit()

		slips = frappe.get_all(
			"Overtime Slip",
			filters={"custom_bulk_overtime": doc.name, "docstatus": 1},
			fields=["name", "employee", "total_overtime_duration"],
		)
		self.assertEqual(len(slips), 1, "one slip per employee")
		self.assertEqual(slips[0].employee, self.employee)
		self.assertEqual(slips[0].total_overtime_duration, 6, "2 working-day hours + 4 rest-day hours")

		details = frappe.get_all(
			"Overtime Details",
			filters={"parent": slips[0].name},
			fields=["date", "overtime_type", "overtime_duration", "reference_document"],
			order_by="date asc",
		)
		self.assertEqual([d.overtime_type for d in details], [OT_TYPE, OT_TYPE])
		self.assertTrue(all(d.reference_document for d in details), "each line links its attendance")

		amounts = frappe.get_all(
			"Additional Salary",
			filters={"ref_doctype": "Overtime Slip", "ref_docname": slips[0].name, "docstatus": 1},
			fields=["salary_component", "amount"],
		)
		# This chain carries hours, not money: the Additional Salary must exist
		# and name the right component, but what it is worth is priced by the
		# payroll formula that owns that rule, and is not asserted here.
		self.assertEqual(len(amounts), 1)
		self.assertEqual(amounts[0].salary_component, COMPONENT)

	def test_a_day_is_not_paid_twice(self):
		self.make_request({self.working_day: 2})
		first = self.make_bulk_overtime()
		first.insert(ignore_permissions=True)

		second = self.make_bulk_overtime()
		self.assertEqual(len(self.own_rows(second)), 0)

	def test_a_range_leaves_a_day_already_requested_to_the_other_request(self):
		first = self.make_request({self.working_day: 2})[0]
		self.make_range_request(self.from_date, self.to_date, 1)
		rows = [r for r in self.own_rows(self.make_bulk_overtime()) if r.overtime_date == self.working_day]
		self.assertEqual([(r.overtime_request, r.requested_hours) for r in rows], [(first, 2)])

	def test_cancel_unwinds_the_slip_and_the_additional_salary(self):
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()
		doc.insert(ignore_permissions=True)
		doc.submit()
		doc.cancel()

		self.assertFalse(
			frappe.get_all("Overtime Slip", filters={"custom_bulk_overtime": doc.name, "docstatus": 1})
		)
		self.assertFalse(
			frappe.get_all(
				"Additional Salary",
				filters={"ref_doctype": "Overtime Slip", "docstatus": 1, "employee": self.employee},
			)
		)

	# ──────────────────────────────────────────────────────────────────────
	# A request that covers a range, expanded one day at a time
	# ──────────────────────────────────────────────────────────────────────

	def test_a_range_becomes_one_row_per_attended_day(self):
		"""The five days with attendance each get a row of their own; the two
		with none are dropped, because a range is a standing permission rather
		than a promise about each day."""
		self.make_range_request(self.from_date, self.to_date, 2)
		doc = self.make_bulk_overtime()

		self.assertEqual(
			sorted(self.rows_by_date(doc)),
			sorted([self.working_day, self.rest_day, self.public_holiday, self.short_day, self.no_punch_day]),
		)

	def test_a_range_requests_its_hours_every_day(self):
		"""Requested hours are per day, so each expanded row carries the whole
		amount rather than a share of it — and each day is still settled
		against its own attendance."""
		self.make_range_request(self.from_date, self.to_date, 2)
		doc = self.make_bulk_overtime()

		rows = self.rows_by_date(doc)
		self.assertEqual([row.requested_hours for row in rows.values()], [2] * len(rows))
		self.assertEqual(rows[self.working_day].approved_hours, 2)  # 11.5h on a 9h shift, capped
		self.assertEqual(rows[self.short_day].status, "Worked Less")  # 10h on a 9h shift
		self.assertEqual(rows[self.no_punch_day].status, "No Clock-Out")

	def test_a_range_is_clipped_to_the_period(self):
		"""The request may run well past the batch; only the days inside it are
		paid here, and the rest wait for the batch that covers them."""
		from frappe.utils import add_days, getdate

		self.make_range_request(add_days(self.from_date, -10), add_days(self.to_date, 10), 2)
		doc = self.make_bulk_overtime()

		dates = sorted(self.rows_by_date(doc))
		self.assertGreaterEqual(dates[0], getdate(self.from_date))
		self.assertLessEqual(dates[-1], getdate(self.to_date))

	def test_a_single_day_keeps_its_row_without_attendance(self):
		"""A day asked for by name is reported either way: a missing clock-in on
		that day is exactly what HR needs to see."""
		from frappe.utils import add_days, getdate

		bare_day = add_days(self.from_date, 5)  # no attendance of any kind
		self.make_request({bare_day: 2})
		doc = self.make_bulk_overtime()

		rows = self.rows_by_date(doc)
		self.assertIn(getdate(bare_day), rows)
		self.assertEqual(rows[getdate(bare_day)].status, "No Attendance")

	def test_a_range_covering_that_same_day_drops_it(self):
		"""The other side of the rule above, so the two cannot drift apart."""
		from frappe.utils import add_days

		bare_day = add_days(self.from_date, 5)
		self.make_range_request(bare_day, add_days(bare_day, 1), 2)
		doc = self.make_bulk_overtime()

		self.assertEqual(len(self.own_rows(doc)), 0)

	# ──────────────────────────────────────────────────────────────────────
	# Get from Overtime Request: paying the requests HR picks
	# ──────────────────────────────────────────────────────────────────────

	def test_the_picker_offers_the_approved_requests(self):
		names = self.make_request({self.working_day: 2, self.short_day: 3})
		doc = self.make_bulk_overtime()

		offered = {r.name: r for r in doc.get_approved_requests()}
		for name in names:
			self.assertIn(name, offered)
			self.assertEqual(offered[name].employees, 1)
			self.assertEqual(offered[name].days, 1)

	def test_the_picker_counts_only_the_days_already_worked(self):
		"""A request still running is offered for the part already worked, not
		for its whole length — overtime is paid against attendance."""
		from frappe.utils import add_days, getdate, today

		request = self.make_range_request(self.from_date, add_days(getdate(today()), 10), 2)
		doc = self.make_bulk_overtime()

		offered = {r.name: r for r in doc.get_approved_requests()}[request.name]
		self.assertEqual(getdate(offered.payable_to), getdate(today()))
		self.assertLess(offered.payable_days, offered.days)

	def test_the_picker_ignores_the_batch_dates(self):
		"""The dates come from the requests, so a request outside whatever the
		batch currently says is still offered."""
		from frappe.utils import add_days

		names = self.make_request({self.working_day: 2})
		doc = frappe.get_doc(
			{
				"doctype": "Bulk Overtime",
				"company": self.company,
				"from_date": add_days(self.to_date, 30),
				"to_date": add_days(self.to_date, 40),
			}
		)
		self.assertIn(names[0], [r.name for r in doc.get_approved_requests()])

	def test_a_request_not_yet_worked_is_not_offered(self):
		from frappe.utils import add_days, getdate, today

		future = add_days(getdate(today()), 5)
		names = self.make_request({future: 2})
		doc = self.make_bulk_overtime()
		self.assertNotIn(names[0], [r.name for r in doc.get_approved_requests()])

	def test_a_request_already_paid_is_not_offered_again(self):
		"""A day is paid once, so a request with nothing left to add is not put
		in front of anyone — picking it could only produce an empty batch."""
		names = self.make_request({self.working_day: 2})
		first = self.make_bulk_overtime()
		first.insert(ignore_permissions=True)

		offered = [r.name for r in self.make_bulk_overtime().get_approved_requests()]
		self.assertNotIn(names[0], offered)

	def _pay_first_day(self, request):
		"""A batch that pays only the first day of a request, the way one made
		mid-week does."""
		part = frappe.get_doc(
			{
				"doctype": "Bulk Overtime",
				"company": self.company,
				"from_date": self.from_date,
				"to_date": self.from_date,
			}
		)
		part.get_overtime()
		part.insert(ignore_permissions=True)
		return part

	def test_a_partly_paid_request_is_offered_for_the_rest(self):
		"""A batch that paid only part of a request leaves the rest to pay, so
		the request is offered again — from its first day left."""
		from frappe.utils import getdate

		request = self.make_range_request(self.from_date, self.to_date, 2)
		self._pay_first_day(request)

		offered = {r.name: r for r in self.make_bulk_overtime().get_approved_requests()}
		self.assertIn(request.name, offered)
		self.assertEqual(getdate(offered[request.name].payable_from), getdate(self.rest_day))
		self.assertEqual(offered[request.name].payable_days, 4, "the four other attended days")

	def test_the_rest_of_a_request_starts_after_what_was_paid(self):
		"""The second batch starts at the first unpaid day, so its Overtime
		Slip cannot overlap the first batch's."""
		from frappe.utils import getdate

		request = self.make_range_request(self.from_date, self.to_date, 2)
		first = self._pay_first_day(request)
		self.assertEqual(sorted(self.rows_by_date(first)), [getdate(self.working_day)])

		rest = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		rest.get_overtime(overtime_requests=[request.name])

		self.assertEqual(getdate(rest.from_date), getdate(self.rest_day))
		self.assertEqual(
			sorted(self.rows_by_date(rest)),
			sorted([self.rest_day, self.public_holiday, self.short_day, self.no_punch_day]),
		)

	def test_a_fully_paid_request_cannot_start_another_batch(self):
		name = self.make_request({self.working_day: 2})[0]
		self.make_bulk_overtime().insert(ignore_permissions=True)

		rest = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		with self.assertRaises(frappe.ValidationError) as caught:
			rest.get_overtime(overtime_requests=[name])
		self.assertIn("already in a Bulk Overtime", frappe.utils.strip_html(str(caught.exception)))

	def test_a_cancelled_batch_releases_its_requests(self):
		"""Only an open or submitted batch holds a request: cancelling one puts
		its requests back in the picker."""
		names = self.make_request({self.working_day: 2})
		batch = self.make_bulk_overtime()
		batch.insert(ignore_permissions=True)
		self.assertNotIn(names[0], [r.name for r in self.make_bulk_overtime().get_approved_requests()])

		batch.submit()
		batch.cancel()
		self.assertIn(names[0], [r.name for r in self.make_bulk_overtime().get_approved_requests()])

	def test_a_batch_takes_its_unit_from_the_requests_it_was_fetched_from(self):
		"""Picking the requests says which unit the batch is for, so it is not
		filled in twice."""
		unit = self._a_unit()

		names = self.make_request({self.working_day: 2})
		frappe.db.set_value("Overtime Request", names[0], "custom_farm", unit)

		doc = self.make_bulk_overtime_for(names)
		self.assertEqual(doc.custom_farm, unit)

	def test_a_batch_keeps_a_unit_it_already_has(self):
		units = self._units(2)

		names = self.make_request({self.working_day: 2})
		frappe.db.set_value("Overtime Request", names[0], "custom_farm", units[1])

		doc = frappe.get_doc(
			{
				"doctype": "Bulk Overtime",
				"company": self.company,
				"custom_farm": units[0],
				"from_date": self.from_date,
				"to_date": self.to_date,
			}
		)
		doc.get_overtime(overtime_requests=names)
		self.assertEqual(doc.custom_farm, units[0], "the batch's own unit wins")

	def test_the_batch_takes_its_dates_from_the_requests(self):
		"""The period is not typed in beside the requests that already carry
		it: it spans what was picked."""
		from frappe.utils import getdate

		request = self.make_range_request(self.from_date, self.to_date, 2)
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		doc.get_overtime(overtime_requests=[request.name])

		self.assertEqual(getdate(doc.from_date), getdate(self.from_date))
		self.assertEqual(getdate(doc.to_date), getdate(self.to_date))

	def test_the_period_spans_every_request_picked(self):
		from frappe.utils import getdate

		early = self.make_request({self.working_day: 2})
		late = self.make_request({self.no_punch_day: 2})

		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		doc.get_overtime(overtime_requests=early + late)

		self.assertEqual(getdate(doc.from_date), getdate(self.working_day))
		self.assertEqual(getdate(doc.to_date), getdate(self.no_punch_day))

	def test_the_period_stops_at_today(self):
		"""A request still running is paid up to today, never past it."""
		from frappe.utils import add_days, getdate, today

		request = self.make_range_request(self.from_date, add_days(getdate(today()), 10), 2)
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		doc.get_overtime(overtime_requests=[request.name])

		self.assertEqual(getdate(doc.to_date), getdate(today()))

	def test_a_request_not_yet_worked_cannot_start_a_batch(self):
		"""What Create Bulk Overtime hits when the request is still ahead of
		the clock: there is no period to pay, so it says so rather than
		building an empty batch."""
		from frappe.utils import add_days, getdate, today

		future = add_days(getdate(today()), 5)
		names = self.make_request({future: 2})

		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		with self.assertRaises(frappe.ValidationError) as caught:
			doc.get_overtime(overtime_requests=names)
		self.assertIn("not been worked yet", frappe.utils.strip_html(str(caught.exception)))

	def test_a_fetch_with_nothing_picked_asks_for_a_request(self):
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		with self.assertRaises(frappe.ValidationError):
			doc.get_overtime()

	def test_only_the_picked_request_is_paid(self):
		picked, other = self.make_request({self.working_day: 2}), self.make_request({self.short_day: 3})
		doc = self.make_bulk_overtime_for(picked)

		dates = sorted(self.rows_by_date(doc))
		self.assertEqual(dates, [self.working_day], "the request that was not picked must be left alone")
		self.assertTrue(all(row.overtime_request in picked for row in self.own_rows(doc)))
		self.assertNotIn(other[0], [row.overtime_request for row in self.own_rows(doc)])

	def test_picking_every_request_matches_the_sweep(self):
		names = self.make_request({self.working_day: 2, self.short_day: 3})
		self.assertEqual(
			sorted(self.rows_by_date(self.make_bulk_overtime_for(names))),
			sorted(self.rows_by_date(self.make_bulk_overtime())),
		)

	def test_a_picked_request_is_still_clipped_to_the_period(self):
		"""Picking a request does not let it pay outside the batch's dates."""
		from frappe.utils import add_days, getdate

		request = self.make_range_request(add_days(self.from_date, -10), add_days(self.to_date, 10), 2)
		doc = self.make_bulk_overtime_for([request.name])

		dates = sorted(self.rows_by_date(doc))
		self.assertGreaterEqual(dates[0], getdate(self.from_date))
		self.assertLessEqual(dates[-1], getdate(self.to_date))

	def test_the_desk_sends_its_picks_as_json(self):
		"""What the browser actually puts on the wire is a JSON array, not a
		Python list."""
		import json

		picked = self.make_request({self.working_day: 2})
		self.make_request({self.short_day: 3})

		doc = self.make_bulk_overtime()
		doc.get_overtime(overtime_requests=json.dumps(picked))
		self.assertEqual(sorted(self.rows_by_date(doc)), [self.working_day])

	def test_a_single_request_name_is_accepted(self):
		picked = self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()
		doc.get_overtime(overtime_requests=picked[0])
		self.assertEqual(sorted(self.rows_by_date(doc)), [self.working_day])

	def test_an_unreadable_pick_still_sweeps_the_period(self):
		"""Narrowing that cannot be read as names at all is nothing to narrow
		by, and the fetch still sweeps the period rather than failing."""
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()

		for unreadable in ("[not json", "", 0, {"a": 1}, None):
			with self.subTest(sent=unreadable):
				result = doc.get_overtime(overtime_requests=unreadable)
				self.assertEqual(result["picked"], 0)
				self.assertEqual(len(self.own_rows(doc)), 1, "the period is still swept")

	def test_a_pick_that_is_not_a_request_never_raises(self):
		"""A field handler is called as (frm, doctype, name), so a button that
		took a second argument sent the doctype name here — and `parse_json`
		brought the whole form down with a JSON error. A name is now read as a
		name: this one matches nothing, which is nothing to pay, not a crash."""
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()

		result = doc.get_overtime(overtime_requests="Bulk Overtime")
		self.assertEqual((result["picked"], result["rows"]), (1, 0))

	def test_picking_a_request_outside_the_period_pays_nothing(self):
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()
		result = doc.get_overtime(overtime_requests=["HR-OTR-NOT-A-REQUEST"])

		self.assertEqual(result["rows"], 0)
		self.assertEqual(result["picked"], 1)

	# ──────────────────────────────────────────────────────────────────────
	# The approval workflow
	# ──────────────────────────────────────────────────────────────────────

	def _apply(self, doc, *actions):
		from frappe.model.workflow import apply_workflow

		for action in actions:
			doc = apply_workflow(doc, action)
		return doc

	def _units(self, count=1) -> list:
		"""Unit/Division belongs to upande_kaitet, so it is absent on sites that
		do not install it — doctype and table alike, not just the column."""
		if "custom_farm" not in frappe.db.get_table_columns("Overtime Request"):
			raise unittest.SkipTest("no Unit/Division on this site")
		if not frappe.db.exists("DocType", "Farm"):
			raise unittest.SkipTest("no Farm doctype on this site")
		units = frappe.get_all("Farm", pluck="name", limit=count)
		if len(units) < count:
			raise unittest.SkipTest(f"need {count} Farm record(s); this site has {len(units)}")
		return units

	def _a_unit(self) -> str:
		return self._units(1)[0]

	def _needs_workflow(self, doctype):
		if not frappe.db.exists("Workflow", {"document_type": doctype, "is_active": 1}):
			raise unittest.SkipTest(f"no active Workflow on {doctype} on this site")

	def test_approving_a_request_through_the_workflow_pays_it(self):
		self._needs_workflow("Overtime Request")
		name = self.make_request({self.working_day: 2}, submit=False)[0]

		request = self._apply(frappe.get_doc("Overtime Request", name), "Submit for Approval", "Approve")
		self.assertEqual((request.workflow_state, request.docstatus), ("Approved", 1))
		self.assertEqual(len(self.own_rows(self.make_bulk_overtime())), 1)

	def test_a_rejected_request_is_never_paid(self):
		"""The reason Rejected is docstatus 0 and not 1: Bulk Overtime pays
		from ``docstatus = 1``, so a rejection that submitted the document
		would be paid exactly like an approval."""
		self._needs_workflow("Overtime Request")
		name = self.make_request({self.working_day: 2}, submit=False)[0]

		request = self._apply(frappe.get_doc("Overtime Request", name), "Submit for Approval", "Reject")
		self.assertEqual(request.workflow_state, "Rejected")
		self.assertEqual(request.docstatus, 0, "a rejection must never reach docstatus 1")
		self.assertEqual(len(self.own_rows(self.make_bulk_overtime())), 0)

	def test_a_request_awaiting_approval_is_not_paid(self):
		self._needs_workflow("Overtime Request")
		name = self.make_request({self.working_day: 2}, submit=False)[0]

		request = self._apply(frappe.get_doc("Overtime Request", name), "Submit for Approval")
		self.assertEqual((request.workflow_state, request.docstatus), ("Pending Approval", 0))
		self.assertEqual(len(self.own_rows(self.make_bulk_overtime())), 0)

	def test_a_rejected_batch_cuts_no_slips(self):
		"""The same rule on the payout side: rejecting a batch must not fire
		on_submit and create the Overtime Slips it was refused."""
		self._needs_workflow("Bulk Overtime")
		self.make_request({self.working_day: 2})
		batch = self.make_bulk_overtime()
		batch.insert(ignore_permissions=True)

		batch = self._apply(batch, "Submit for Approval", "Reject")
		self.assertEqual(batch.docstatus, 0, "a rejected batch must never reach docstatus 1")
		self.assertFalse(
			frappe.get_all("Overtime Slip", filters={"custom_bulk_overtime": batch.name}),
			"a rejected batch must cut no slips",
		)

	def test_approving_a_batch_cuts_its_slips(self):
		self._needs_workflow("Bulk Overtime")
		self.make_request({self.working_day: 2})
		batch = self.make_bulk_overtime()
		batch.insert(ignore_permissions=True)

		batch = self._apply(batch, "Submit for Approval", "Approve")
		self.assertEqual((batch.workflow_state, batch.docstatus), ("Approved", 1))
		self.assertTrue(
			frappe.get_all("Overtime Slip", filters={"custom_bulk_overtime": batch.name, "docstatus": 1})
		)

	# ──────────────────────────────────────────────────────────────────────
	# Hours come from the attendance, never from typing
	# ──────────────────────────────────────────────────────────────────────

	def test_typed_biometric_hours_go_back_to_the_attendance(self):
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()
		row = self.own_rows(doc)[0]
		row.manual_biometric_hours = 1  # as a batch saved before the change may carry
		row.biometric_hours = 5
		doc.refresh_entries()

		row = self.own_rows(doc)[0]
		self.assertEqual((row.manual_biometric_hours, row.biometric_hours), (0, 2.5))
		self.assertEqual(row.approved_hours, 2)

	def test_a_missing_clock_out_pays_nothing(self):
		self.make_request({self.no_punch_day: 2})
		row = self.own_rows(self.make_bulk_overtime())[0]
		self.assertEqual((row.status, row.approved_hours), ("No Clock-Out", 0))

	# ──────────────────────────────────────────────────────────────────────
	# Hours typed by hand, where Biometric Setting allows the company
	# ──────────────────────────────────────────────────────────────────────

	def allow_editing(self, *fields, needs_approval=0):
		frappe.db.set_single_value("Biometric Setting", "enable_overtime_editing", 1)
		frappe.get_doc(
			{
				"doctype": "Overtime Edit Company",
				"parenttype": "Biometric Setting",
				"parent": "Biometric Setting",
				"parentfield": "overtime_edit_companies",
				"company": self.company,
				"needs_approval": needs_approval,
				**{field: 1 for field in fields},
			}
		).db_insert()

	def test_a_company_ticked_for_approval_cannot_submit_directly(self):
		if not frappe.model.workflow.get_workflow_name("Bulk Overtime"):
			# the gate is the workflow's; a site without one submits directly
			self.skipTest("no active Bulk Overtime workflow on this site")
		self.allow_editing(needs_approval=1)
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()
		doc.insert(ignore_permissions=True)
		self.assertRaises(frappe.ValidationError, doc.submit)

	def test_a_company_not_ticked_submits_and_shows_no_workflow_actions(self):
		from upande_ta.upande_ta.overrides.workflow import get_transitions

		self.allow_editing()
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()
		doc.insert(ignore_permissions=True)
		if frappe.model.workflow.get_workflow_name("Bulk Overtime"):
			self.assertEqual(get_transitions(frappe.as_json({"doctype": doc.doctype, "name": doc.name})), [])
		doc.submit()
		self.assertEqual(doc.docstatus, 1)

	def test_allowed_biometric_keeps_the_typed_figure(self):
		self.allow_editing("biometric_hours")
		self.make_request({self.no_punch_day: 2})
		doc = self.make_bulk_overtime()
		row = self.own_rows(doc)[0]
		row.manual_biometric_hours = 1
		row.biometric_hours = 1.5
		doc.refresh_entries()

		row = self.own_rows(doc)[0]
		self.assertEqual((row.manual_biometric_hours, row.biometric_hours), (1, 1.5))
		self.assertEqual(row.approved_hours, 1.5, "the typed figure stands in for the missing punch")

	def test_a_field_not_ticked_stays_the_attendance(self):
		self.allow_editing("biometric_hours")
		self.make_request({self.no_punch_day: 2})
		doc = self.make_bulk_overtime()
		row = self.own_rows(doc)[0]
		row.manual_override = 1
		row.approved_hours = 2
		doc.refresh_entries()

		row = self.own_rows(doc)[0]
		self.assertEqual((row.manual_override, row.approved_hours), (0, 0))

	def test_allowed_approved_is_capped_at_the_request_and_needs_a_reason(self):
		self.allow_editing("approved_hours")
		self.make_request({self.no_punch_day: 2})
		doc = self.make_bulk_overtime()
		row = self.own_rows(doc)[0]
		row.manual_override = 1
		row.approved_hours = 3
		self.assertRaises(frappe.ValidationError, doc.refresh_entries)

		row.approved_hours = 2
		doc.refresh_entries()
		self.assertEqual(self.own_rows(doc)[0].approved_hours, 2)
		doc.override_reason = ""
		self.assertRaises(frappe.ValidationError, doc.validate_manual_changes)
		doc.override_reason = "Scanner down"
		doc.validate_manual_changes()

	def test_a_typed_figure_survives_get_overtime(self):
		self.allow_editing("biometric_hours")
		self.make_request({self.no_punch_day: 2})
		doc = self.make_bulk_overtime()
		row = self.own_rows(doc)[0]
		row.manual_biometric_hours = 1
		row.biometric_hours = 1.25
		doc.get_overtime()

		row = self.own_rows(doc)[0]
		self.assertEqual((row.manual_biometric_hours, row.biometric_hours), (1, 1.25))

	def test_untouched_rows_still_come_from_the_biometric(self):
		self.make_request({self.working_day: 2})
		doc = self.make_bulk_overtime()

		row = self.own_rows(doc)[0]
		self.assertEqual(row.biometric_hours, 2.5, "read from the attendance, not typed")

	# ──────────────────────────────────────────────────────────────────────
	# What the Overtime Request form asks before offering its button
	# ──────────────────────────────────────────────────────────────────────

	def _status(self, name):
		from upande_ta.upande_ta.doctype.overtime_request.overtime_request import bulk_overtime_status

		return bulk_overtime_status(name)

	def test_a_batch_paying_nothing_says_why(self):
		"""The refusal names each row and why it pays nothing."""
		self.make_request({self.no_punch_day: 2})
		doc = self.make_bulk_overtime()
		doc.insert(ignore_permissions=True)
		others = [row for row in doc.bulk_overtime_entries if row.employee != self.employee]
		if any(row.approved_hours for row in others):
			self.skipTest("this site has other payable overtime in the period")

		with self.assertRaises(frappe.ValidationError) as caught:
			doc.submit()
		message = frappe.utils.strip_html(str(caught.exception))
		self.assertIn("no approved hours to pay", message)
		self.assertIn("No Clock-Out", message)

	def _punch(self, date, clock, log_type="IN", linked=False):
		"""A check-in on ``date``; ``linked`` ties it to that day's attendance,
		as auto-attendance does with the punches it has when it marks the day."""
		from frappe.utils import get_datetime

		checkin = frappe.get_doc(
			{
				"doctype": "Employee Checkin",
				"employee": self.employee,
				"log_type": log_type,
				"time": get_datetime(f"{date} {clock}"),
			}
		).insert(ignore_permissions=True)
		if linked:
			attendance = frappe.db.get_value(
				"Attendance",
				{"employee": self.employee, "attendance_date": date, "docstatus": 1},
				"name",
			)
			frappe.db.set_value("Employee Checkin", checkin.name, "attendance", attendance)

	def _labels_are_strict(self):
		frappe.db.set_value(
			"Shift Type",
			SHIFT,
			"determine_check_in_and_check_out",
			"Strictly based on Log Type in Employee Checkin",
		)

	def _verified(self, doc, date):
		from frappe.utils import getdate

		return next(
			row
			for row in doc.verify_checkins()
			if row["employee"] == self.employee and getdate(row["overtime_date"]) == getdate(date)
		)

	def test_verify_reads_the_punches_behind_a_row(self):
		"""First and last punch whatever their label, the hours between them,
		and what lies beyond the 9h shift — agreeing with the 11.5h attendance."""
		self._punch(self.working_day, "08:00:00")
		self._punch(self.working_day, "12:30:00")  # a mid-day scan is neither end
		self._punch(self.working_day, "19:30:00")
		self.make_request({self.working_day: 2})
		row = self._verified(self.make_bulk_overtime(), self.working_day)

		self.assertEqual(row["punches"], 3)
		self.assertEqual(str(row["first_in"])[11:16], "08:00")
		self.assertEqual(str(row["last_out"])[11:16], "19:30")
		self.assertEqual(row["punch_hours"], 11.5)
		self.assertEqual(row["beyond_shift"], 2.5)
		self.assertEqual(row["check"], "Agrees")

	def test_verify_flags_a_day_the_scanner_does_not_support(self):
		self._punch(self.working_day, "08:00:00")
		self._punch(self.working_day, "17:30:00")  # 0.5h beyond, attendance says 2.5
		self.make_request({self.working_day: 2})
		self.assertEqual(self._verified(self.make_bulk_overtime(), self.working_day)["check"], "Differs")

	def test_time_before_the_shift_is_not_overtime(self):
		"""In at 07:00 on the 08:00-17:00 shift: of the 11.5h worked, the hour
		before the start is not overtime, so 1.5h is, not 2.5h."""
		attendance = frappe.db.get_value(
			"Attendance",
			{"employee": self.employee, "attendance_date": self.working_day, "docstatus": 1},
			"name",
		)
		frappe.db.set_value("Attendance", attendance, "in_time", f"{self.working_day} 07:00:00")
		self.make_request({self.working_day: 2})
		row = self.rows_by_date(self.make_bulk_overtime())[self.working_day]

		self.assertEqual(
			(row.early_in_hours, row.biometric_hours, row.approved_hours),
			(1, 1.5, 1.5),
		)

	def test_a_late_start_is_made_up_before_overtime(self):
		"""In at 09:00: the attendance's 11.5h already runs from the late
		arrival, so nothing comes off it and 2.5h beyond the shift stands."""
		attendance = frappe.db.get_value(
			"Attendance",
			{"employee": self.employee, "attendance_date": self.working_day, "docstatus": 1},
			"name",
		)
		frappe.db.set_value("Attendance", attendance, "in_time", f"{self.working_day} 09:00:00")
		self.make_request({self.working_day: 3})
		row = self.rows_by_date(self.make_bulk_overtime())[self.working_day]

		self.assertEqual((row.early_in_hours, row.biometric_hours), (0, 2.5))

	def test_verify_leaves_out_punches_before_the_shift(self):
		self._punch(self.working_day, "07:00:00")
		self._punch(self.working_day, "19:30:00")  # 12.5h on the clock, 1h of it early
		self.make_request({self.working_day: 2})
		row = self._verified(self.make_bulk_overtime(), self.working_day)

		self.assertEqual((row["punch_hours"], row["beyond_shift"], row["check"]), (12.5, 2.5, "Agrees"))

	def test_two_ins_are_an_arrival_and_a_departure(self):
		"""A shift that reads labels strictly, punched IN at 07:00 and IN at
		19:30: first punch in, last punch out — 12.5h, 1h before the start, 2.5h over."""
		self._labels_are_strict()
		self._punch(self.working_day, "07:00:00", "IN")
		self._punch(self.working_day, "19:30:00", "IN")
		self.make_request({self.working_day: 3})
		row = self.rows_by_date(self.make_bulk_overtime())[self.working_day]

		self.assertEqual(
			(row.early_in_hours, row.biometric_hours, row.approved_hours),
			(1, 2.5, 2.5),
		)

	def test_two_outs_are_an_arrival_and_a_departure(self):
		"""OUT at 08:00 and OUT at 19:00 on a day the attendance read as no
		hours at all: it is 11h worked, 2h over, not a missing clock-out."""
		self._labels_are_strict()
		self._punch(self.no_punch_day, "08:00:00", "OUT")
		self._punch(self.no_punch_day, "19:00:00", "OUT")
		self.make_request({self.no_punch_day: 2})
		row = self.rows_by_date(self.make_bulk_overtime())[self.no_punch_day]

		self.assertEqual((row.biometric_hours, row.status), (2, "Matched"))

	def test_alternating_shifts_keep_the_attendance_hours(self):
		"""An alternating shift already takes the first punch as IN and the
		last as OUT, so its attendance hours stand."""
		self._punch(self.working_day, "07:00:00", "IN")
		self._punch(self.working_day, "19:30:00", "IN")
		self.make_request({self.working_day: 3})
		row = self.rows_by_date(self.make_bulk_overtime())[self.working_day]

		self.assertEqual(row.biometric_hours, 2.5)

	def test_a_single_punch_on_a_strict_shift_is_still_no_clock_out(self):
		self._labels_are_strict()
		self._punch(self.no_punch_day, "08:00:00", "OUT")
		self.make_request({self.no_punch_day: 2})
		row = self.rows_by_date(self.make_bulk_overtime())[self.no_punch_day]

		self.assertEqual((row.approved_hours, row.status), (0, "No Clock-Out"))

	def test_an_exit_synced_after_the_attendance_is_still_read(self):
		"""The arrival is linked to the attendance, but the exit reached the
		system after auto-attendance had marked the day, so HRMS left it
		unlinked and the attendance shows no hours. The scanner still has it:
		08:00 to 19:00 is 11h, 2h over the 9h shift."""
		self._labels_are_strict()
		self._punch(self.no_punch_day, "08:00:00", "IN", linked=True)
		self._punch(self.no_punch_day, "19:00:00", "IN")
		self.make_request({self.no_punch_day: 2})
		doc = self.make_bulk_overtime()
		row = self.rows_by_date(doc)[self.no_punch_day]

		self.assertEqual((row.biometric_hours, row.approved_hours, row.status), (2, 2, "Matched"))
		verified = self._verified(doc, self.no_punch_day)
		self.assertEqual((verified["punches"], str(verified["last_out"])[11:16]), (2, "19:00"))

	def test_a_late_exit_counts_on_an_alternating_shift_too(self):
		"""An alternating shift's attendance hours stand, unless the exit came
		too late for the attendance to have any."""
		self._punch(self.no_punch_day, "08:00:00", "IN", linked=True)
		self._punch(self.no_punch_day, "18:30:00", "OUT")
		self.make_request({self.no_punch_day: 2})
		row = self.rows_by_date(self.make_bulk_overtime())[self.no_punch_day]

		self.assertEqual((row.biometric_hours, row.approved_hours, row.status), (1.5, 1.5, "Worked Less"))

	def test_a_punch_claimed_by_another_day_is_not_the_exit(self):
		"""Only unlinked punches are added: one already linked to another
		attendance belongs to that day, not this one's departure."""
		from frappe.utils import add_days

		self._labels_are_strict()
		self._punch(self.no_punch_day, "08:00:00", "IN", linked=True)
		next_day = add_days(self.no_punch_day, 1)
		self._mark_attendance(next_day, 0)
		self._punch(self.no_punch_day, "20:00:00", "IN")
		frappe.db.set_value(
			"Employee Checkin",
			{"employee": self.employee, "time": f"{self.no_punch_day} 20:00:00"},
			"attendance",
			frappe.db.get_value(
				"Attendance", {"employee": self.employee, "attendance_date": next_day, "docstatus": 1}
			),
		)
		self.make_request({self.no_punch_day: 2})
		row = self.rows_by_date(self.make_bulk_overtime())[self.no_punch_day]

		self.assertEqual((row.approved_hours, row.status), (0, "No Clock-Out"))

	def test_one_linked_punch_and_no_exit_is_still_no_clock_out(self):
		self._labels_are_strict()
		self._punch(self.no_punch_day, "08:00:00", "IN", linked=True)
		self.make_request({self.no_punch_day: 2})
		row = self.rows_by_date(self.make_bulk_overtime())[self.no_punch_day]

		self.assertEqual((row.approved_hours, row.status), (0, "No Clock-Out"))

	def test_verify_flags_missing_punches(self):
		self.make_request({self.short_day: 2})
		self.assertEqual(self._verified(self.make_bulk_overtime(), self.short_day)["check"], "No Punches")

	def test_a_draft_request_offers_no_batch(self):
		"""Nothing is payable until the last approval: a draft gets no button."""
		name = self.make_request({self.working_day: 2}, submit=False)[0]
		status = self._status(name)
		self.assertEqual((status["approved"], status["batch"]), (False, None))

	def test_an_approved_request_offers_to_create_one(self):
		name = self.make_request({self.working_day: 2})[0]
		status = self._status(name)
		self.assertEqual((status["approved"], status["batch"]), (True, None))

	def test_a_request_awaiting_approval_offers_no_batch(self):
		"""Halfway through the chain is not approved, whatever the stage is
		called — the workflow's own states are what is read."""
		self._needs_workflow("Overtime Request")
		name = self.make_request({self.working_day: 2}, submit=False)[0]
		self._apply(frappe.get_doc("Overtime Request", name), "Submit for Approval")

		self.assertFalse(self._status(name)["approved"])

	def test_a_rejected_request_offers_no_batch(self):
		self._needs_workflow("Overtime Request")
		name = self.make_request({self.working_day: 2}, submit=False)[0]
		self._apply(frappe.get_doc("Overtime Request", name), "Submit for Approval", "Reject")

		self.assertFalse(self._status(name)["approved"])

	def test_a_paid_request_points_at_its_batch(self):
		name = self.make_request({self.working_day: 2})[0]
		batch = self.make_bulk_overtime()
		batch.insert(ignore_permissions=True)

		self.assertEqual(self._status(name)["batch"], batch.name)

	def test_status_counts_the_days_left(self):
		request = self.make_range_request(self.from_date, self.to_date, 2)
		self.assertEqual(self._status(request.name)["days_left"], 5)

		self._pay_first_day(request)
		self.assertEqual(self._status(request.name)["days_left"], 4)

	def test_create_saves_the_batch_with_its_rows(self):
		"""Create > Bulk Overtime stores the batch there and then, rows and
		all, rather than leaving an unsaved form to fill."""
		from frappe.utils import getdate

		from upande_ta.upande_ta.doctype.overtime_request.overtime_request import make_bulk_overtime

		request = self.make_range_request(self.from_date, self.to_date, 2)
		name = make_bulk_overtime(request.name)

		saved = frappe.get_doc("Bulk Overtime", name)
		self.assertEqual(saved.docstatus, 0)
		self.assertEqual(getdate(saved.from_date), getdate(self.from_date))
		self.assertEqual(len(self.own_rows(saved)), 5)
		self.assertEqual({row.overtime_request for row in saved.bulk_overtime_entries}, {request.name})
		self.assertEqual(self._status(request.name)["days_left"], 0)

	def test_create_again_takes_only_the_rest(self):
		from frappe.utils import getdate

		from upande_ta.upande_ta.doctype.overtime_request.overtime_request import make_bulk_overtime

		request = self.make_range_request(self.from_date, self.to_date, 2)
		self._pay_first_day(request)

		saved = frappe.get_doc("Bulk Overtime", make_bulk_overtime(request.name))
		self.assertNotIn(getdate(self.working_day), self.rows_by_date(saved))
		self.assertEqual(len(self.own_rows(saved)), 4)

	def test_a_cancelled_batch_stops_pointing_at_it(self):
		name = self.make_request({self.working_day: 2})[0]
		batch = self.make_bulk_overtime()
		batch.insert(ignore_permissions=True)
		batch.submit()
		batch.cancel()

		self.assertIsNone(self._status(name)["batch"], "a cancelled batch has released it")

	# ──────────────────────────────────────────────────────────────────────
	# Batches built without being asked
	# ──────────────────────────────────────────────────────────────────────

	def _auto(self, name):
		from upande_ta.upande_ta.doctype.bulk_overtime.bulk_overtime import batch_for_request

		return batch_for_request(name)

	def test_an_approved_request_builds_its_own_batch(self):
		name = self.make_request({self.working_day: 2})[0]
		built = self._auto(name)

		self.assertIsNotNone(built)
		batch = frappe.get_doc("Bulk Overtime", built)
		self.assertEqual(batch.docstatus, 0, "built as a draft, for someone to look at")
		self.assertEqual([r.overtime_request for r in batch.bulk_overtime_entries], [name])

	def test_it_takes_the_period_from_the_request(self):
		from frappe.utils import getdate

		request = self.make_range_request(self.from_date, self.to_date, 2)
		batch = frappe.get_doc("Bulk Overtime", self._auto(request.name))

		self.assertEqual(getdate(batch.from_date), getdate(self.from_date))
		self.assertEqual(getdate(batch.to_date), getdate(self.to_date))

	def test_nothing_is_built_when_there_is_nothing_to_pay(self):
		"""The ordinary case at approval time: a request is approved before the
		overtime is worked, so there is no attendance behind it yet."""
		from frappe.utils import add_days, getdate, today

		# a day inside the period with no attendance of any kind
		bare = add_days(getdate(self.from_date), 5)
		self.make_range_request(bare, add_days(bare, 1), 2)
		requests = frappe.get_all(
			"Overtime Request", filters={"docstatus": 1}, pluck="name", order_by="creation desc", limit=1
		)
		self.assertIsNone(self._auto(requests[0]))
		self.assertLessEqual(getdate(bare), getdate(today()))

	def test_a_request_already_in_a_batch_is_left_alone(self):
		name = self.make_request({self.working_day: 2})[0]
		first = self._auto(name)
		self.assertIsNotNone(first)

		self.assertIsNone(self._auto(name), "a day is paid once")

	def test_the_automatic_run_waits_for_a_request_to_finish(self):
		"""A request still being worked is left until its last day has passed,
		so a week becomes one batch rather than one a night."""
		from frappe.utils import add_days, getdate, today

		from upande_ta.upande_ta.doctype.bulk_overtime.bulk_overtime import auto_create_batch

		running = self.make_range_request(self.from_date, add_days(getdate(today()), 2), 2)
		self.assertIsNone(auto_create_batch(running.name))

	def test_the_daily_run_picks_up_what_a_batch_left_behind(self):
		from upande_ta.upande_ta.doctype.bulk_overtime.bulk_overtime import create_pending_batches

		request = self.make_range_request(self.from_date, self.to_date, 2)
		first = self._pay_first_day(request)

		built = create_pending_batches()
		batches = frappe.db.sql_list(
			"""select distinct parent from `tabBulk Overtime Entry`
			   where overtime_request = %s and parent != %s""",
			(request.name, first.name),
		)
		self.assertTrue(set(batches) & set(built), "the rest of the request should have a batch")

	def test_a_draft_request_builds_nothing(self):
		name = self.make_request({self.working_day: 2}, submit=False)[0]
		self.assertIsNone(self._auto(name))

	def test_the_daily_run_picks_up_what_is_payable(self):
		from upande_ta.upande_ta.doctype.bulk_overtime.bulk_overtime import create_pending_batches

		name = self.make_request({self.working_day: 2})[0]
		built = create_pending_batches()

		paying = [
			row.parent
			for row in frappe.db.sql(
				"""select entry.parent from `tabBulk Overtime Entry` entry
				   where entry.overtime_request = %s""",
				name,
				as_dict=True,
			)
		]
		self.assertTrue(paying, "the daily run should have paid it")
		self.assertTrue(set(paying) & set(built))

	# ──────────────────────────────────────────────────────────────────────
	# Hours Budget: approved for a department, allocated from the attendance
	# ──────────────────────────────────────────────────────────────────────

	#: What the fixture attendance works out to beyond the 9h shift: 2.5 on
	#: the working day, 4 on the rest day, 5 on the holiday, 1 on the short day.
	WORKED_OVERTIME = 12.5

	def _budget_department(self) -> str:
		"""A department of this test's own, so the site's real employees in
		it cannot eat into the budgets these tests set."""
		department = frappe.get_doc(
			{"doctype": "Department", "department_name": f"{PREFIX} Budget Dept", "company": self.company}
		).insert(ignore_permissions=True, ignore_if_duplicate=True)
		frappe.db.set_value("Employee", self.employee, "department", department.name)
		return department.name

	def make_budget_request(self, hours, submit=True, weekly_limit=False, to_date=None, **line):
		line.setdefault("department", self._budget_department())
		request = frappe.get_doc(
			{
				"doctype": "Overtime Request",
				"company": self.company,
				"request_mode": "Hours Budget",
				"request_for": "Date Range",
				"overtime_date": self.from_date,
				"to_date": to_date or self.to_date,
				"reason": "Peak season",
				"overtime_type": OT_TYPE,
				"budgets": [dict(budget_hours=hours, **line)],
			}
		)
		request.flags.ignore_weekly_limit = not weekly_limit
		request.insert(ignore_permissions=True)
		if submit:
			request.submit()
		return request

	def test_a_budget_names_nobody(self):
		request = self.make_budget_request(40, submit=False)
		self.assertEqual(request.employees, [])
		self.assertEqual(request.total_requested_hours, 40)
		self.assertEqual(request.number_of_employees, 0)

	def test_a_budget_needs_a_department_or_unit(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_budget_request(40, submit=False, department=None)

	def test_a_department_has_one_budget_a_week(self):
		self.make_budget_request(40, submit=False, weekly_limit=True)
		with self.assertRaises(frappe.ValidationError):
			self.make_budget_request(40, submit=False, weekly_limit=True)

	def test_a_budget_pays_whoever_worked_overtime_in_it(self):
		request = self.make_budget_request(40)
		doc = self.make_bulk_overtime_for([request.name])
		rows = self.rows_by_date(doc)

		self.assertEqual(rows[self.working_day].approved_hours, 2.5)
		self.assertEqual(rows[self.rest_day].approved_hours, 4)
		self.assertEqual(rows[self.public_holiday].approved_hours, 5)
		self.assertEqual(rows[self.short_day].approved_hours, 1)
		for row in rows.values():
			self.assertEqual(row.overtime_request, request.name)
			self.assertEqual(row.overtime_budget, request.budgets[0].name)
			self.assertEqual(
				row.requested_hours,
				row.biometric_hours,
				"nobody named them, so they ask for what they worked",
			)

	def test_a_missing_clock_out_is_not_listed_on_a_budget(self):
		"""Nobody named them and no hours can be typed in, so a day with no
		hours to pay is nothing for HR to act on."""
		doc = self.make_bulk_overtime_for([self.make_budget_request(40).name])
		self.assertNotIn(self.no_punch_day, self.rows_by_date(doc))

	def test_a_day_without_overtime_is_not_listed(self):
		from frappe.utils import add_days

		on_time = add_days(self.from_date, 5)
		self._mark_attendance(on_time, 9)
		doc = self.make_bulk_overtime_for([self.make_budget_request(40).name])
		self.assertNotIn(on_time, self.rows_by_date(doc))

	def test_a_name_on_a_request_wins_over_a_budget(self):
		named = self.make_request({self.working_day: 2})[0]
		budget = self.make_budget_request(40)
		doc = self.make_bulk_overtime_for([named, budget.name])
		row = self.rows_by_date(doc)[self.working_day]
		self.assertEqual(row.overtime_request, named)
		self.assertFalse(row.overtime_budget)
		self.assertEqual(row.approved_hours, 2)

	def test_going_over_budget_is_refused_on_submit(self):
		doc = self.make_bulk_overtime_for([self.make_budget_request(5).name])
		doc.insert(ignore_permissions=True)  # only warned: the rows can still be worked down
		with self.assertRaises(frappe.ValidationError) as caught:
			doc.submit()
		self.assertIn("budget", str(caught.exception).lower())

	def test_removing_rows_to_fit_the_budget_lets_it_through(self):
		doc = self.make_bulk_overtime_for([self.make_budget_request(5).name])
		for row in list(self.own_rows(doc)):
			if row.overtime_date not in (self.working_day, self.short_day):
				doc.remove(row)
		doc.insert(ignore_permissions=True)
		doc.submit()
		self.assertEqual(doc.docstatus, 1)

	def test_submit_records_the_hours_used_and_cancel_gives_them_back(self):
		request = self.make_budget_request(40)
		line = request.budgets[0].name
		doc = self.make_bulk_overtime_for([request.name])
		doc.insert(ignore_permissions=True)
		doc.submit()

		used, left = frappe.db.get_value("Overtime Request Budget", line, ["hours_used", "hours_left"])
		self.assertEqual(used, self.WORKED_OVERTIME)
		self.assertEqual(left, 40 - self.WORKED_OVERTIME)

		doc.reload()
		doc.cancel()
		self.assertEqual(frappe.db.get_value("Overtime Request Budget", line, "hours_used"), 0)

	def test_a_second_batch_counts_what_the_first_paid(self):
		request = self.make_budget_request(5)
		line = request.budgets[0].name
		first = self.make_bulk_overtime_for([request.name])
		for row in list(self.own_rows(first)):
			if row.overtime_date != self.working_day:
				first.remove(row)
		first.insert(ignore_permissions=True)
		first.submit()

		# HRMS allows one Overtime Slip per employee per period, so a later
		# batch is for later days; its row is built directly to test the sum
		second = frappe.get_doc(
			{
				"doctype": "Bulk Overtime",
				"company": self.company,
				"bulk_overtime_entries": [
					{"employee": self.employee, "overtime_budget": line, "approved_hours": 4},
				],
			}
		)
		usage = {u.line.name: u for u in second.budget_usage()}
		self.assertEqual(usage[line].elsewhere, 2.5)
		self.assertEqual(usage[line].here, 4)
		with self.assertRaises(frappe.ValidationError):
			second.check_budgets(throw=True)  # 2.5 + 4 is past the 5 budgeted

	def test_the_picker_offers_a_budget(self):
		request = self.make_budget_request(40)
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		offered = {r.name: r for r in doc.get_approved_requests()}
		self.assertIn(request.name, offered)
		self.assertEqual(offered[request.name].request_mode, "Hours Budget")
		self.assertEqual(offered[request.name].budget_left, 40)

	def test_days_left_on_a_budget_are_only_days_with_overtime(self):
		from frappe.utils import add_days

		from upande_ta.upande_ta.doctype.bulk_overtime.bulk_overtime import outstanding_days

		on_time = add_days(self.from_date, 5)
		self._mark_attendance(on_time, 9)
		request = self.make_budget_request(40)
		dates = {row.overtime_date for row in outstanding_days(request.name) if row.employee == self.employee}
		self.assertNotIn(on_time, dates)
		self.assertIn(self.working_day, dates)

	def test_only_the_employees_chosen_are_paid_from_a_budget(self):
		request = self.make_budget_request(40)
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		doc.get_overtime(overtime_requests=[request.name], budget_employees=[])
		self.assertEqual(self.own_rows(doc), [], "nobody ticked, nobody paid")

		doc.get_overtime(overtime_requests=[request.name], budget_employees=[self.employee])
		self.assertEqual(sum(r.approved_hours for r in self.own_rows(doc)), self.WORKED_OVERTIME)

	def test_the_choice_lists_who_worked_overtime_with_their_hours(self):
		request = self.make_budget_request(40)
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		result = doc.get_budget_candidates(overtime_requests=[request.name])

		mine = [e for e in result["employees"] if e.employee == self.employee]
		self.assertEqual(len(mine), 1)
		self.assertEqual((mine[0].days, mine[0].hours), (4, self.WORKED_OVERTIME))
		self.assertEqual([b.name for b in result["budgets"]], [request.budgets[0].name])
		self.assertEqual(doc.bulk_overtime_entries, [], "choosing leaves the form's table alone")

	def test_a_budget_is_never_batched_automatically(self):
		self.assertIsNone(self._auto(self.make_budget_request(40).name))

	def test_the_request_form_does_not_build_a_budget_batch_itself(self):
		from upande_ta.upande_ta.doctype.overtime_request.overtime_request import make_bulk_overtime

		with self.assertRaises(frappe.ValidationError):
			make_bulk_overtime(self.make_budget_request(40).name)

	def test_a_budget_holds_to_its_max_employees(self):
		from frappe.utils import add_days, getdate, nowdate

		department = self._budget_department()
		gender = frappe.get_all("Gender", limit=1, pluck="name")[0]
		second = self._make_employee(add_days(getdate(nowdate()), -400), gender)
		frappe.db.set_value("Employee", second, "department", department)
		attendance = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": second,
				"attendance_date": self.working_day,
				"status": "Present",
				"company": self.company,
				"shift": SHIFT,
				"working_hours": 11,
			}
		)
		attendance.insert(ignore_permissions=True)
		attendance.submit()

		request = self.make_budget_request(40, department=department, max_employees=1)
		doc = self.make_bulk_overtime_for([request.name])
		self.assertEqual(
			{r.employee for r in doc.bulk_overtime_entries} & {self.employee, second}, {self.employee, second}
		)
		doc.insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError) as caught:
			doc.submit()
		self.assertIn("allows 1", frappe.utils.strip_html(str(caught.exception)))

	# ──────────────────────────────────────────────────────────────────────
	# Leave, and a budget's own period
	# ──────────────────────────────────────────────────────────────────────

	def _on_leave(self, date):
		"""On Leave attendance, written directly: HRMS wants a Leave Type
		with an allocation behind it, which is beside the point here."""
		attendance = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": date,
				"status": "On Leave",
				"company": self.company,
				"docstatus": 1,
			}
		)
		attendance.db_insert()

	def test_a_day_on_leave_is_left_out_not_counted_as_missing(self):
		from frappe.utils import add_days

		leave_day = add_days(self.from_date, 5)
		self._on_leave(leave_day)
		request = self.make_range_request(self.from_date, self.to_date, 2)
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		result = doc.get_overtime(overtime_requests=[request.name])

		self.assertNotIn(leave_day, self.rows_by_date(doc))
		self.assertEqual(result["days_on_leave"], 1)
		# the last day has no attendance at all, and is still reported as such
		self.assertEqual(result["days_without_attendance"], 1)

	def test_a_single_day_on_leave_gets_no_row(self):
		from frappe.utils import add_days

		leave_day = add_days(self.from_date, 5)
		self._on_leave(leave_day)
		self.make_request({leave_day: 2})
		doc = self.make_bulk_overtime()
		self.assertNotIn(leave_day, self.rows_by_date(doc))

	def test_a_budget_batch_takes_the_budget_period(self):
		from frappe.utils import add_days, getdate, nowdate

		ends = add_days(getdate(nowdate()), 3)
		request = self.make_budget_request(40, to_date=ends)
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		doc.get_overtime(overtime_requests=[request.name])
		self.assertEqual((getdate(doc.from_date), getdate(doc.to_date)), (getdate(self.from_date), ends))

		doc.insert(ignore_permissions=True)  # saved early is fine
		with self.assertRaises(frappe.ValidationError) as caught:
			doc.submit()
		self.assertIn("once the period is over", frappe.utils.strip_html(str(caught.exception)))

	def test_the_batch_names_its_week(self):
		doc = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		doc.from_date, doc.to_date = "2026-08-31", "2026-09-06"
		doc.set_week()
		self.assertEqual(doc.week, "Week 36, 2026")
		doc.from_date = "2026-08-24"
		doc.set_week()
		self.assertEqual(doc.week, "Week 35 – 36, 2026")
		doc.from_date, doc.to_date = "2025-12-29", "2026-01-11"
		doc.set_week()
		self.assertEqual(doc.week, "Week 01 – 02, 2026", "ISO week 1 of 2026 starts in December")


if __name__ == "__main__":
	unittest.main()
