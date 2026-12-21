# Copyright (c) 2026, Upande LTD and Contributors
# See license.txt

import unittest

import frappe
from frappe.tests import IntegrationTestCase

from upande_ta.upande_ta.doctype.bulk_week_off.bulk_week_off import employee_has_farm, get_farms


# On IntegrationTestCase, the doctype test records and all
# link-field test record dependencies are recursively loaded
# Use these module variables to add/remove to/from that list
EXTRA_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]
IGNORE_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]



class IntegrationTestBulkWeekOff(IntegrationTestCase):
	"""
	Integration tests for BulkWeekOff.
	Use this class for testing interactions between multiple components.
	"""

	def employee_with_farm(self):
		if not employee_has_farm():
			self.skipTest("this site's employees have no farm")
		row = frappe.db.get_value("Employee", {"status": "Active", "custom_farm": ["is", "set"]},
		                          ["company", "custom_farm"], as_dict=True)
		if not row:
			self.skipTest("no active employee has a farm")
		return row

	def test_farm_filter_keeps_only_that_farms_employees(self):
		row = self.employee_with_farm()
		doc = frappe.get_doc({"doctype": "Bulk Week Off", "company": row.company, "farm": row.custom_farm})
		got = doc.get_employees()
		self.assertTrue(got)
		farms = set(frappe.get_all("Employee", filters={"name": ["in", [e.employee for e in got]]}, pluck="custom_farm"))
		self.assertEqual(farms, {row.custom_farm})

	def test_no_farm_means_every_farm(self):
		row = self.employee_with_farm()
		every = frappe.get_doc({"doctype": "Bulk Week Off", "company": row.company}).get_employees()
		one = frappe.get_doc({"doctype": "Bulk Week Off", "company": row.company, "farm": row.custom_farm}).get_employees()
		self.assertGreaterEqual(len(every), len(one))
		farms = set(frappe.get_all("Employee", filters={"name": ["in", [e.employee for e in every]]}, pluck="custom_farm"))
		self.assertTrue(len(farms) >= 1)

	def test_get_farms_lists_the_company_farms(self):
		row = self.employee_with_farm()
		self.assertIn(row.custom_farm, get_farms(row.company))


WOP = "_Test BWO"
WO_YEAR = 2031
WEEK_OFFS = {"Monday": 0, "Tuesday": 1, "Wednesday": 2}


def _week_off_list(day):
	from frappe.utils import add_days, getdate

	name = f"{WOP} {day} {WO_YEAR}"
	if frappe.db.exists("Holiday List", name):
		return name
	holidays, date = [], getdate(f"{WO_YEAR}-01-01")
	while date.year == WO_YEAR:
		if date.weekday() == WEEK_OFFS[day]:
			holidays.append({"holiday_date": date, "description": day, "weekly_off": 1})
		date = add_days(date, 1)
	frappe.get_doc(
		{
			"doctype": "Holiday List",
			"holiday_list_name": name,
			"from_date": f"{WO_YEAR}-01-01",
			"to_date": f"{WO_YEAR}-12-31",
			"holidays": holidays,
		}
	).insert(ignore_permissions=True)
	return name


class IntegrationTestBulkWeekOffChanges(IntegrationTestCase):
	"""HR moving the same people's week off again and again from one date."""

	SAVEPOINT = "bulk_week_off_changes"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = frappe.db.get_value("Company", {}, "name")
		gender = frappe.db.get_value("Gender", {}, "name")
		if not (cls.company and gender):
			raise unittest.SkipTest("needs a Company and a Gender")
		cls.lists = {day: _week_off_list(day) for day in WEEK_OFFS}
		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": f"{WOP} Employee",
				"company": cls.company,
				"gender": gender,
				"status": "Active",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2030-01-01",
				"holiday_list": cls.lists["Monday"],
			}
		)
		cls.employee = employee.insert(ignore_permissions=True, ignore_mandatory=True, ignore_links=True).name

	def setUp(self):
		super().setUp()
		frappe.db.savepoint(self.SAVEPOINT)
		self.addCleanup(lambda: frappe.db.rollback(save_point=self.SAVEPOINT))

	def _assign(self, day, from_date):
		hla = frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": self.employee,
				"holiday_list": self.lists[day],
				"from_date": from_date,
			}
		)
		hla.insert(ignore_permissions=True)
		hla.submit()
		return hla.name

	def _on(self, date):
		from hrms.utils.holiday_list import get_assigned_holiday_list

		return get_assigned_holiday_list(self.employee, as_on=date)

	def _submit(self, day, from_date, to_date=None):
		doc = frappe.get_doc(
			{
				"doctype": "Bulk Week Off",
				"company": self.company,
				"holiday_list": self.lists[day],
				"from_date": from_date,
				"to_date": to_date,
				"employees": [{"employee": self.employee, "assigned_off_day": self.lists[day]}],
			}
		)
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc.employees[0]

	def _status(self, name):
		return frappe.db.get_value("Holiday List Assignment", name, "docstatus")

	def test_same_start_date_is_replaced_not_linked(self):
		from upande_ta.upande_ta.doctype.bulk_week_off.bulk_week_off import put_on_week_off

		tuesday = self._assign("Tuesday", f"{WO_YEAR}-03-03")
		result = put_on_week_off(self.employee, self.lists["Monday"], self.lists["Wednesday"], f"{WO_YEAR}-03-03")

		self.assertEqual(result.action, "Changed")
		self.assertNotEqual(result.assignment, tuesday)
		self.assertEqual(result.cancelled, [tuesday])
		self.assertEqual(self._status(tuesday), 2)
		self.assertEqual(self._on(f"{WO_YEAR}-03-03"), self.lists["Wednesday"])

	def test_later_assignments_are_cancelled(self):
		from upande_ta.upande_ta.doctype.bulk_week_off.bulk_week_off import put_on_week_off

		monday = self._assign("Monday", f"{WO_YEAR}-03-09")
		result = put_on_week_off(self.employee, self.lists["Monday"], self.lists["Tuesday"], f"{WO_YEAR}-03-03")

		self.assertEqual(result.action, "Created")
		self.assertEqual(result.cancelled, [monday])
		self.assertEqual(self._on(f"{WO_YEAR}-03-20"), self.lists["Tuesday"])

	def test_same_week_off_same_day_is_kept(self):
		from upande_ta.upande_ta.doctype.bulk_week_off.bulk_week_off import put_on_week_off

		tuesday = self._assign("Tuesday", f"{WO_YEAR}-03-03")
		result = put_on_week_off(self.employee, self.lists["Tuesday"], self.lists["Tuesday"], f"{WO_YEAR}-03-03")

		self.assertEqual((result.action, result.assignment, result.cancelled), ("Kept", tuesday, []))
		self.assertEqual(self._status(tuesday), 1)

	def test_repeated_bulk_week_offs_end_on_the_last_one(self):
		"""Monday from the 9th, then Tuesday and Wednesday from the 3rd: the
		employee is on Wednesday from the 3rd and stays on it."""
		monday = self._submit("Monday", f"{WO_YEAR}-03-09")
		tuesday = self._submit("Tuesday", f"{WO_YEAR}-03-03")
		wednesday = self._submit("Wednesday", f"{WO_YEAR}-03-03")

		self.assertEqual(tuesday.week_off_change, "Created")
		self.assertIn(monday.holiday_list_assignment, tuesday.cancelled_assignments)
		self.assertEqual(wednesday.week_off_change, "Changed")
		self.assertEqual(wednesday.cancelled_assignments, tuesday.holiday_list_assignment)
		for date in ("03-03", "03-09", "06-01"):
			self.assertEqual(self._on(f"{WO_YEAR}-{date}"), self.lists["Wednesday"])

	def test_preview_lists_what_it_cancels(self):
		from upande_ta.upande_ta.holiday_overlap import preview

		self._assign("Tuesday", f"{WO_YEAR}-03-03")
		monday = self._assign("Monday", f"{WO_YEAR}-03-09")
		found = preview(
			[
				{
					"employee": self.employee,
					"holiday_list": self.lists["Wednesday"],
					"from_date": f"{WO_YEAR}-03-03",
					"to_date": None,
					"replace_from": True,
				}
			]
		)["employees"][0]
		self.assertEqual(len(found["cancelled"]), 2)
		self.assertIn(monday, [c["name"] for c in found["cancelled"]])
		self.assertEqual(found["later"], [])

	def test_an_end_date_hands_back_to_the_earlier_week_off(self):
		self._assign("Monday", f"{WO_YEAR}-01-01")
		later = self._assign("Wednesday", f"{WO_YEAR}-06-01")
		row = self._submit("Tuesday", f"{WO_YEAR}-03-03", f"{WO_YEAR}-03-15")

		self.assertEqual(self._on(f"{WO_YEAR}-03-15"), self.lists["Tuesday"])
		self.assertEqual(self._on(f"{WO_YEAR}-03-16"), self.lists["Monday"])
		self.assertTrue(row.return_assignment)
		self.assertEqual(self._status(later), 1, "an assignment after the end date stays")
		self.assertEqual(self._on(f"{WO_YEAR}-06-02"), self.lists["Wednesday"])

	def test_no_employee_transfer_is_made(self):
		before = frappe.db.get_value("Employee", self.employee, "holiday_list")
		row = self._submit("Tuesday", f"{WO_YEAR}-03-03")

		self.assertFalse(row.employee_transfer)
		self.assertFalse(frappe.db.exists("Employee Transfer", {"employee": self.employee}))
		self.assertEqual(frappe.db.get_value("Employee", self.employee, "holiday_list"), before)

	def test_the_sheet_endpoints(self):
		from upande_ta.upande_ta.doctype.bulk_week_off import bulk_week_off as bwo

		self.assertIn(self.employee, bwo.employee_details([self.employee])["employees"])
		preview = bwo.preview_from_sheet(
			self.company, self.lists["Tuesday"], f"{WO_YEAR}-03-03", [self.employee], f"{WO_YEAR}-03-15"
		)
		self.assertIn("employees", preview)
		result = bwo.submit_from_sheet(
			self.company, self.lists["Tuesday"], f"{WO_YEAR}-03-03", [self.employee], f"{WO_YEAR}-03-15"
		)
		self.assertEqual(result["rows"][0]["change"], "Created")
		self.assertTrue(result["rows"][0]["returned"])
		self.assertEqual(self._on(f"{WO_YEAR}-03-10"), self.lists["Tuesday"])

	def test_absent_on_the_new_week_off_is_cleared(self):
		"""An Absent marked when the day was a working day goes once it is a
		week off; a Present on the new week off stays."""

		def mark(date, status):
			attendance = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": self.employee,
					"company": self.company,
					"attendance_date": date,
					"status": status,
				}
			)
			# the test year is in the future, which Attendance's own checks refuse
			attendance.db_insert()
			return attendance.name

		absent = mark(f"{WO_YEAR}-03-04", "Absent")  # a Tuesday
		present = mark(f"{WO_YEAR}-03-11", "Present")  # a Tuesday
		working = mark(f"{WO_YEAR}-03-05", "Absent")  # a Wednesday

		self._submit("Tuesday", f"{WO_YEAR}-03-03")

		self.assertFalse(frappe.db.exists("Attendance", absent))
		self.assertTrue(frappe.db.exists("Attendance", present))
		self.assertTrue(frappe.db.exists("Attendance", working))
