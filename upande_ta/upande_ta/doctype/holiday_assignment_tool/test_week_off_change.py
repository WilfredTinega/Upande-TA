# Copyright (c) 2026, Upande LTD and Contributors
# See license.txt

"""End-to-end tests for changing a week off from the Monthly Attendance Sheet,
checked through HRMS' own resolver.

    employee is on a Thursday week off, with a public holiday on a Friday
      change: from Friday F to E

    as_on F .. E   -> the shared Friday list, public holiday kept
    as_on E + 1    -> the Thursday list again

No list is ever made: the shared lists below are the ones a change assigns.
"""

import unittest

try:
	import frappe
except ImportError:  # pragma: no cover
	frappe = None

try:  # frappe v16+
	from frappe.tests import IntegrationTestCase as _TestCase
except ImportError:  # pragma: no cover
	try:
		from frappe.tests.utils import FrappeTestCase as _TestCase
	except ImportError:
		_TestCase = unittest.TestCase

EXTRA_TEST_RECORD_DEPENDENCIES = []
IGNORE_TEST_RECORD_DEPENDENCIES = ["Company", "Department", "Designation", "Employee", "Farm", "Holiday List"]

PREFIX = "_Test WOC"
BASE = f"{PREFIX} Thursday Week Off"
#: Mondays through Sundays of two weeks in March 2030; 7 and 14 are Thursdays.
YEAR = 2030
PUBLIC_HOLIDAY = "2030-03-15"  # a Friday
#: the shared lists a change can land on, by the weekdays they keep off
SHARED = {
	f"{PREFIX} Friday Week Off {YEAR}": (4,),
	f"{PREFIX} Saturday Week Off {YEAR}": (5,),
	f"{PREFIX} Tuesday Week Off {YEAR}": (1,),
	f"{PREFIX} Tuesday & Wednesday Week Off {YEAR}": (1, 2),
	f"{PREFIX} No Week Off {YEAR}": (),
}
FRIDAY = f"{PREFIX} Friday Week Off {YEAR}"
NO_WEEK_OFF = f"{PREFIX} No Week Off {YEAR}"


def _make_shared(name, weekdays):
	from frappe.utils import add_days, getdate

	holidays, date = [], getdate(f"{YEAR}-01-01")
	while date.year == YEAR:
		if str(date) == PUBLIC_HOLIDAY:
			holidays.append({"holiday_date": date, "description": "Public Holiday", "weekly_off": 0})
		elif date.weekday() in weekdays:
			holidays.append({"holiday_date": date, "description": date.strftime("%A"), "weekly_off": 1})
		date = add_days(date, 1)
	frappe.get_doc(
		{
			"doctype": "Holiday List",
			"holiday_list_name": name,
			"from_date": f"{YEAR}-01-01",
			"to_date": f"{YEAR}-12-31",
			"holidays": holidays,
		}
	).insert(ignore_permissions=True)


def _site_connected() -> bool:
	if frappe is None:
		return False
	try:
		return bool(getattr(frappe.local, "site", None)) and frappe.db is not None
	except Exception:
		return False


class IntegrationTestWeekOffChange(_TestCase):
	@classmethod
	def setUpClass(cls):
		if not _site_connected():
			raise unittest.SkipTest("week-off change tests need a site")
		super().setUpClass()

		from frappe.utils import add_days, getdate

		cls.company = frappe.db.get_value("Company", {}, "name")
		gender = frappe.db.get_value("Gender", {}, "name")
		if not (cls.company and gender):
			raise unittest.SkipTest("needs a Company and a Gender")

		if not frappe.db.exists("Holiday List", BASE):
			holidays, date = [], getdate(f"{YEAR}-01-03")  # the first Thursday
			while date.year == YEAR:
				holidays.append({"holiday_date": date, "description": "Thursday", "weekly_off": 1})
				date = add_days(date, 7)
			holidays.append(
				{"holiday_date": PUBLIC_HOLIDAY, "description": "Public Holiday", "weekly_off": 0}
			)
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": BASE,
					"from_date": f"{YEAR}-01-01",
					"to_date": f"{YEAR}-12-31",
					"holidays": sorted(holidays, key=lambda h: str(h["holiday_date"])),
				}
			).insert(ignore_permissions=True)

		for name, weekdays in SHARED.items():
			if not frappe.db.exists("Holiday List", name):
				_make_shared(name, weekdays)

		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": f"{PREFIX} Employee",
				"company": cls.company,
				"gender": gender,
				"status": "Active",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2029-01-01",
			}
		)
		for field in employee.meta.fields:
			if field.reqd and not employee.get(field.fieldname):
				if field.fieldtype in ("Data", "Small Text", "Text"):
					employee.set(field.fieldname, f"{PREFIX}-{frappe.generate_hash(length=8)}")
				elif field.fieldtype in ("Int", "Float", "Currency"):
					employee.set(field.fieldname, 1)
		cls.employee = employee.insert(ignore_permissions=True, ignore_mandatory=True, ignore_links=True).name

		assignment = frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": cls.employee,
				"holiday_list": BASE,
				"from_date": f"{YEAR}-01-01",
			}
		)
		assignment.insert(ignore_permissions=True)
		assignment.submit()

	SAVEPOINT = "week_off_change_test"

	def setUp(self):
		super().setUp()
		frappe.db.savepoint(self.SAVEPOINT)
		self.addCleanup(self._rollback)

	def _rollback(self):
		try:
			frappe.db.rollback(save_point=self.SAVEPOINT)
		except Exception:
			pass

	def _change(self, from_date, to_date):
		from upande_ta.upande_ta.week_off_change import change_week_off

		return change_week_off(self.employee, from_date, to_date)

	def _on(self, date):
		from hrms.utils.holiday_list import get_holiday_list_for_employee

		return get_holiday_list_for_employee(self.employee, raise_exception=False, as_on=date)

	def _week_offs(self, holiday_list, start, end):
		return [
			str(d)
			for d in frappe.get_all(
				"Holiday",
				filters={"parent": holiday_list, "weekly_off": 1, "holiday_date": ["between", [start, end]]},
				pluck="holiday_date",
				order_by="holiday_date",
			)
		]

	def test_the_clicked_weekday_is_the_only_week_off_in_the_window(self):
		result = self._change("2030-03-08", "2030-03-24")  # Friday .. Sunday
		shared = result["holiday_list"]

		self.assertEqual(result["weekday"], "Friday")
		self.assertEqual(shared, FRIDAY)
		self.assertEqual(self._week_offs(shared, "2030-03-08", "2030-03-24"), ["2030-03-08", "2030-03-22"])
		self.assertTrue(
			frappe.db.exists("Holiday", {"parent": shared, "holiday_date": PUBLIC_HOLIDAY, "weekly_off": 0}),
			"the public holiday on Friday 15th is kept, as a public holiday",
		)

	def test_hrms_resolves_the_window_and_the_return(self):
		result = self._change("2030-03-08", "2030-03-24")

		# widened to the whole weeks, Monday 4th to Sunday 24th
		self.assertEqual((result["from_date"], result["to_date"]), ("2030-03-04", "2030-03-24"))
		self.assertEqual(self._on("2030-03-03"), BASE)
		self.assertEqual(self._on("2030-03-04"), result["holiday_list"])
		self.assertEqual(self._on("2030-03-24"), result["holiday_list"])
		self.assertEqual(self._on("2030-03-25"), BASE)
		self.assertEqual(result["restored_to"], BASE)

	def test_no_end_date_runs_on_and_cancels_later_changes(self):
		"""Open-ended: the new week off holds from the week clicked on, and a
		change already planned after it is cancelled, not left to take over."""
		later = self._change("2030-06-07", "2030-06-30")  # a Friday window in June

		result = self._change("2030-03-08", None)

		self.assertIsNone(result["to_date"])
		self.assertEqual(result["from_date"], "2030-03-04")
		for date in ("2030-03-04", "2030-06-10", "2030-12-31"):
			self.assertEqual(self._on(date), FRIDAY)
		self.assertTrue(set(result["replaced"]) >= set(n for n in frappe.get_all(
			"Holiday List Assignment",
			filters={"assigned_to": self.employee, "from_date": [">", "2030-03-04"], "docstatus": 2},
			pluck="name",
		)))
		self.assertFalse(frappe.db.exists(
			"Holiday List Assignment",
			{"assigned_to": self.employee, "from_date": [">", "2030-03-04"], "docstatus": 1},
		), "nothing later is left to take over")
		self.assertTrue(later["created"])

	def test_changing_the_same_window_again_replaces_it(self):
		first = self._change("2030-03-08", "2030-03-24")
		second = self._change("2030-03-09", "2030-03-24")  # Saturday instead

		self.assertEqual(second["weekday"], "Saturday")
		self.assertEqual(self._on("2030-03-10"), second["holiday_list"])
		# both cover the same whole weeks, so the second replaces the first
		self.assertEqual(self._on("2030-03-08"), second["holiday_list"])
		self.assertNotEqual(first["holiday_list"], second["holiday_list"])
		self.assertEqual(self._on("2030-03-25"), BASE)

	def test_a_wider_window_cancels_a_change_inside_it(self):
		first = self._change("2030-03-15", "2030-03-24")  # Friday
		second = self._change("2030-03-09", "2030-03-31")  # Saturday, around it

		replaced_lists = {
			frappe.db.get_value("Holiday List Assignment", name, "holiday_list")
			for name in second["replaced"]
		}
		self.assertEqual(replaced_lists, {first["holiday_list"], BASE}, "the change and its return")
		self.assertEqual(self._on("2030-03-20"), second["holiday_list"])
		self.assertEqual(self._on("2030-04-01"), BASE)

	def test_the_same_change_again_is_refused(self):
		"""Nothing in the window would change."""
		self._change("2030-03-08", "2030-03-24")
		with self.assertRaises(frappe.ValidationError):
			self._change("2030-03-08", "2030-03-24")

	def test_the_current_week_off_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self._change("2030-03-07", "2030-03-20")  # a Thursday

	def test_an_end_before_the_start_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self._change("2030-03-08", "2030-03-01")

	def test_a_single_day(self):
		result = self._change("2030-03-09", "2030-03-09")
		self.assertEqual(self._week_offs(result["holiday_list"], "2030-03-04", "2030-03-10"), ["2030-03-09"])
		self.assertEqual(self._on("2030-03-10"), result["holiday_list"])
		self.assertEqual(self._on("2030-03-11"), BASE)

	def test_the_old_week_off_in_the_same_week_is_cleared(self):
		"""Thursday to Friday, clicked on Friday 8th: Thursday 7th of that
		week stops being a week off, so the week has only the new day."""
		self._change("2030-03-08", "2030-03-08")
		self.assertEqual(self._on("2030-03-07"), FRIDAY)
		self.assertEqual(self._week_offs(FRIDAY, "2030-03-04", "2030-03-10"), ["2030-03-08"])
		self.assertEqual(self._on("2030-03-11"), BASE)

	def test_no_holiday_list_is_made(self):
		lists = frappe.db.count("Holiday List")
		self._change("2030-03-08", "2030-03-24")
		self._remove("2030-04-04", "2030-04-17")
		self.assertEqual(frappe.db.count("Holiday List"), lists)

	def test_a_window_past_the_year_is_assigned_up_to_its_end(self):
		result = self._change("2030-12-06", "2031-01-31")  # a Friday

		self.assertEqual(result["holiday_list"], FRIDAY)
		self.assertEqual(self._on("2030-12-31"), FRIDAY)

	def test_a_week_off_no_list_keeps_is_refused(self):
		from upande_ta.upande_ta.week_off_change import change_week_off

		lists = frappe.db.count("Holiday List")
		with self.assertRaises(frappe.ValidationError) as caught:
			change_week_off(self.employee, "2030-03-11", "2030-03-24", '["Monday"]')
		self.assertIn("No holiday list", str(caught.exception))
		self.assertEqual(frappe.db.count("Holiday List"), lists)

	def test_a_holiday_list_can_be_assigned_from_the_sheet(self):
		from upande_ta.upande_ta.week_off_change import assign_holiday_list, holiday_list_on

		self.assertEqual(holiday_list_on(self.employee, "2030-04-01"), BASE)
		assign_holiday_list(self.employee, FRIDAY, "2030-04-01")
		self.assertEqual(holiday_list_on(self.employee, "2030-04-01"), FRIDAY)
		self.assertEqual(self._on("2030-12-31"), FRIDAY)
		self.assertEqual(self._on("2030-03-31"), BASE)

	def test_the_setting_switches_it_off(self):
		frappe.db.set_single_value("Biometric Setting", "disable_week_off_change", 1)
		with self.assertRaises(frappe.ValidationError) as caught:
			self._change("2030-03-08", "2030-03-24")
		self.assertIn("disabled", frappe.utils.strip_html(str(caught.exception)))
		with self.assertRaises(frappe.ValidationError):
			self._remove("2030-03-07", "2030-03-20")

	def test_two_days_can_be_chosen(self):
		from upande_ta.upande_ta.week_off_change import change_week_off

		result = change_week_off(self.employee, "2030-03-12", "2030-03-24", '["Wednesday", "Tuesday"]')

		self.assertEqual(result["weekday"], "Tuesday & Wednesday")
		self.assertEqual(
			self._week_offs(result["holiday_list"], "2030-03-12", "2030-03-24"),
			["2030-03-12", "2030-03-13", "2030-03-19", "2030-03-20"],
		)
		self.assertIn("Tuesday & Wednesday", result["holiday_list"])

	def test_an_unknown_weekday_is_refused(self):
		from upande_ta.upande_ta.week_off_change import change_week_off

		with self.assertRaises(frappe.ValidationError):
			change_week_off(self.employee, "2030-03-12", "2030-03-24", '["Funday"]')

	def test_a_one_day_change_can_be_widened(self):
		"""What 200875 hit: Tuesday was set for one day, and setting it again
		from the same day to a later End Date said it already was."""
		self._change("2030-03-12", "2030-03-12")  # Tuesday, one day
		wider = self._change("2030-03-12", "2030-03-31")

		self.assertEqual(
			self._week_offs(wider["holiday_list"], "2030-03-12", "2030-03-31"),
			["2030-03-12", "2030-03-19", "2030-03-26"],
		)
		self.assertTrue(
			frappe.db.exists("Holiday", {"parent": wider["holiday_list"], "holiday_date": PUBLIC_HOLIDAY}),
			"the public holiday after the one-day change is still read from the list beyond it",
		)
		self.assertEqual(self._on("2030-03-20"), wider["holiday_list"])
		self.assertEqual(self._on("2030-04-01"), BASE)

	def test_absent_on_the_new_week_off_is_cancelled_and_deleted(self):
		absent = self._mark("2030-03-08", "Absent")  # the Friday about to become the week off
		present = self._mark("2030-03-22", "Present")

		result = self._change("2030-03-08", "2030-03-24")

		self.assertEqual(result["absent_removed"], ["2030-03-08"])
		self.assertFalse(frappe.db.exists("Attendance", absent))
		self.assertTrue(frappe.db.exists("Attendance", present), "a day worked is left alone")

	def _mark(self, date, status):
		attendance = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": date,
				"status": status,
				"company": self.company,
			}
		)
		# the fixture's year is in the future, where HRMS refuses attendance
		attendance.flags.ignore_validate = True
		attendance.insert(ignore_permissions=True)
		attendance.submit()
		return attendance.name

	# ──────────────────────────────────────────────────────────────────────
	# Removing a week off
	# ──────────────────────────────────────────────────────────────────────

	def _remove(self, from_date, to_date, weekdays=None):
		from upande_ta.upande_ta.week_off_change import remove_week_off

		return remove_week_off(self.employee, from_date, to_date, weekdays)

	def _move_to_thursday_and_friday(self, from_date):
		"""A two-day list from ``from_date``, for this test only."""
		from frappe.utils import add_days, getdate

		name = f"{PREFIX} Thursday & Friday Week Off"
		if not frappe.db.exists("Holiday List", name):
			holidays, date = [], getdate(f"{YEAR}-01-03")
			while date.year == YEAR:
				holidays.append({"holiday_date": date, "description": "Thursday", "weekly_off": 1})
				if add_days(date, 1).year == YEAR:
					holidays.append(
						{"holiday_date": add_days(date, 1), "description": "Friday", "weekly_off": 1}
					)
				date = add_days(date, 7)
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": name,
					"from_date": f"{YEAR}-01-01",
					"to_date": f"{YEAR}-12-31",
					"holidays": holidays,
				}
			).insert(ignore_permissions=True)
		assignment = frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": self.employee,
				"holiday_list": name,
				"from_date": from_date,
			}
		)
		assignment.insert(ignore_permissions=True)
		assignment.submit()
		return name

	def test_removing_the_only_week_off_leaves_none_in_the_window(self):
		result = self._remove("2030-03-07", "2030-03-20")  # Thursdays 7 and 14

		self.assertEqual(result["holiday_list"], NO_WEEK_OFF)
		self.assertEqual(self._week_offs(result["holiday_list"], "2030-03-07", "2030-03-20"), [])
		self.assertTrue(
			frappe.db.exists("Holiday", {"parent": result["holiday_list"], "holiday_date": PUBLIC_HOLIDAY}),
			"public holidays are kept",
		)
		self.assertEqual(self._on("2030-03-10"), result["holiday_list"])
		# widened to whole weeks: Thursday 21st goes too, Monday 25th is back
		self.assertEqual(self._on("2030-03-21"), result["holiday_list"])
		self.assertEqual(self._on("2030-03-25"), BASE)

	def _add(self, from_date, to_date, weekdays):
		from upande_ta.upande_ta.week_off_change import add_week_off

		return add_week_off(self.employee, from_date, to_date, weekdays)

	def test_adding_a_week_off_keeps_the_one_already_there(self):
		two_day = self._move_to_thursday_and_friday("2030-12-31")  # only the list is needed
		result = self._add("2030-03-08", "2030-03-17", '["Friday"]')

		self.assertEqual(result["holiday_list"], two_day)
		self.assertEqual((result["from_date"], result["to_date"]), ("2030-03-04", "2030-03-17"))
		self.assertEqual(self._on("2030-03-07"), two_day)
		self.assertEqual(self._on("2030-03-18"), BASE)

	def test_adding_a_week_off_already_there_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self._add("2030-03-07", "2030-03-17", '["Thursday"]')

	def test_removing_the_ticked_days(self):
		two_day = self._move_to_thursday_and_friday("2030-06-01")
		result = self._remove("2030-06-05", "2030-06-16", '["Thursday", "Friday"]')

		self.assertEqual(result["holiday_list"], NO_WEEK_OFF)
		self.assertEqual(self._on("2030-06-17"), two_day)

	def test_removing_one_day_of_two_keeps_the_other(self):
		two_day = self._move_to_thursday_and_friday("2030-06-01")
		result = self._remove("2030-06-07", "2030-06-16")  # Fridays 7 and 14

		self.assertEqual(
			result["holiday_list"], BASE, "Thursday only is what the Thursday list already reads"
		)
		self.assertEqual(self._on("2030-06-17"), two_day)

	def test_removing_a_day_that_is_not_a_week_off_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self._remove("2030-03-08", "2030-03-20")  # a Friday

	def test_changing_a_two_day_week_off_leaves_one(self):
		self._move_to_thursday_and_friday("2030-06-01")
		result = self._change("2030-06-06", "2030-06-16")  # Thursday

		self.assertEqual(
			result["holiday_list"], BASE, "Thursday only is what the Thursday list already reads"
		)

	# ──────────────────────────────────────────────────────────────────────
	# What a Holiday Assignment Tool run or a Bulk Week Off would overlap
	# ──────────────────────────────────────────────────────────────────────

	def _list(self, name, weekday=None):
		from frappe.utils import add_days, getdate

		holidays = []
		if weekday is not None:
			date = getdate(f"{YEAR}-01-01")
			while date.weekday() != weekday:
				date = add_days(date, 1)
			while date.year == YEAR:
				holidays.append({"holiday_date": date, "description": date.strftime("%A"), "weekly_off": 1})
				date = add_days(date, 7)
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": name,
				"from_date": f"{YEAR}-01-01",
				"to_date": f"{YEAR}-12-31",
				"holidays": holidays,
			}
		).insert(ignore_permissions=True)
		return name

	def _preview(self, **change):
		from upande_ta.upande_ta.holiday_overlap import preview

		result = preview([{"employee": self.employee, **change}])
		return result["employees"][0] if result["employees"] else None

	def test_a_tool_window_reports_the_days_it_replaces(self):
		friday = self._list(f"{PREFIX} Friday", weekday=4)
		found = self._preview(
			holiday_list=friday,
			from_date="2030-03-01",
			to_date="2030-03-31",
			restore_to=BASE,
			cancel_in_window=True,
		)
		self.assertEqual(
			found["replaced"],
			[
				{
					"holiday_list": BASE,
					"new": friday,
					"from_date": "2030-03-01",
					"to_date": "2030-03-31",
					"backdated": False,
				}
			],
		)
		self.assertEqual((found["blank_days"], found["weeks_without_week_off"], found["later"]), ([], [], []))

	def test_bulk_week_off_reports_a_later_assignment_taking_over(self):
		friday = self._list(f"{PREFIX} Friday", weekday=4)
		monday = self._list(f"{PREFIX} Monday", weekday=0)
		self._assign(monday, "2030-06-01")

		found = self._preview(
			holiday_list=friday, from_date="2030-05-01", to_date=None, cancel_in_window=False
		)

		self.assertEqual(found["later"], [{"from_date": "2030-06-01", "holiday_list": monday}])
		self.assertEqual(found["replaced"][0]["to_date"], "2030-05-31", "only until the later one starts")

	def test_a_list_without_week_offs_is_reported(self):
		empty = self._list(f"{PREFIX} No Week Off")
		found = self._preview(
			holiday_list=empty,
			from_date="2030-03-04",
			to_date="2030-03-17",
			restore_to=BASE,
			cancel_in_window=True,
		)
		self.assertEqual(found["weeks_without_week_off"], ["2030-03-04", "2030-03-11"])

	def test_a_change_touching_nothing_else_is_not_reported(self):
		"""Only a change that reaches past what is already there is worth a
		warning — putting someone on the list they are on changes no day."""
		self.assertIsNone(
			self._preview(holiday_list=BASE, from_date="2030-03-01", to_date=None, cancel_in_window=False)
		)

	def test_past_days_are_flagged_back_dated(self):
		from frappe.utils import getdate

		from upande_ta.upande_ta.holiday_overlap import _replaced

		before = {getdate("2030-03-01"): "A", getdate("2030-03-02"): "A"}
		after = {getdate("2030-03-01"): "B", getdate("2030-03-02"): "B"}
		runs = _replaced(before, after, today_date=getdate("2030-03-02"))
		self.assertEqual(len(runs), 1)
		self.assertTrue(runs[0]["backdated"])

	def _assign(self, holiday_list, from_date):
		assignment = frappe.get_doc(
			{
				"doctype": "Holiday List Assignment",
				"applicable_for": "Employee",
				"assigned_to": self.employee,
				"holiday_list": holiday_list,
				"from_date": from_date,
			}
		)
		assignment.insert(ignore_permissions=True)
		assignment.submit()


if __name__ == "__main__":
	unittest.main()
