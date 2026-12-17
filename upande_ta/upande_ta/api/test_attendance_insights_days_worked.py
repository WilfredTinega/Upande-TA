# Copyright (c) 2026, Upande LTD and Contributors

import datetime
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from upande_ta.upande_ta.api import attendance_insights as ai

# Days Worked (casual / temporary, start and end date): punches are grouped into
# shifts, each shift counts once on the date it started, hours run from its first
# to its last punch, a lone punch is a day with no hours. The database is mocked:
# these run on a bare site (CI) as well.


def _dt(s):
	return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M")


def _run(punches, present=(), from_date="2026-11-01", to_date="2026-11-03"):
	emps = [frappe._dict(employee="C1", employee_name="Casual One", farm="", department="", employment_type="Casual")]
	rows_punch = [frappe._dict(employee="C1", time=_dt(t)) for t in punches]
	rows_present = [frappe._dict(employee="C1", days=d) for d in present]
	with (
		patch.object(ai, "scope_where", return_value=("", {})),
		patch.object(ai.frappe.db, "sql", side_effect=[emps, rows_punch, rows_present]),
	):
		return ai.days_worked(from_date, to_date, "", "", "Casual,On Call Casual", None)["rows"][0]


class UnitTestDaysWorked(UnitTestCase):
	def test_day_shifts_count_once_each(self):
		r = _run(["2026-11-01 07:00", "2026-11-01 16:00", "2026-11-02 07:30", "2026-11-02 16:30"], present=[2])
		self.assertEqual((r["days_clocked"], r["hours"], r["single_punch"], r["days_present"]), (2, 18.0, 0, 2.0))
		self.assertEqual((r["first_in"], r["last_out"]), ("2026-11-01 07:00", "2026-11-02 16:30"))

	def test_night_shift_clock_out_is_not_a_second_day(self):
		r = _run(["2026-11-01 21:00", "2026-11-02 06:00"])
		self.assertEqual((r["days_clocked"], r["hours"]), (1, 9.0))

	def test_single_punch_is_a_day_without_hours(self):
		r = _run(["2026-11-01 07:00", "2026-11-01 16:00", "2026-11-02 07:00"])
		self.assertEqual((r["days_clocked"], r["hours"], r["single_punch"]), (2, 9.0, 1))
		self.assertEqual(r["last_out"], "2026-11-01 16:00")

	def test_shift_starting_after_the_end_date_is_left_out(self):
		r = _run(["2026-11-03 21:00", "2026-11-04 06:00", "2026-11-04 21:00"], to_date="2026-11-03")
		self.assertEqual((r["days_clocked"], r["hours"]), (1, 9.0))

	def test_dates_given_backwards_are_swapped(self):
		r = _run(["2026-11-02 07:00", "2026-11-02 15:00"], from_date="2026-11-03", to_date="2026-11-01")
		self.assertEqual(r["days_clocked"], 1)


class UnitTestShiftClock(UnitTestCase):
	def test_times_compare_as_text_once_zero_padded(self):
		self.assertEqual(ai.clock(datetime.timedelta(hours=6)), "06:00:00")
		self.assertEqual(ai.clock("21:30:00"), "21:30:00")
		self.assertEqual(ai.clock(None), None)
		self.assertTrue("15:57:00" >= ai.clock(datetime.timedelta(hours=6)))
