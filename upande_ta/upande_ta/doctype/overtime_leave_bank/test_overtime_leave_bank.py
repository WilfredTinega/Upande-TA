# Copyright (c) 2026, Upande LTD and Contributors
# See license.txt

"""Overtime taken as leave, end to end::

    Bulk Overtime row ticked Leave -> Overtime Leave Bank (hours as worked)
        -> every 8h: Compensatory Leave Request raised for approval -> leave credited
        -> what is under a day stays banked, never paid

Runs against the site's own data: two active employees with Basic Pay, the
"Overtime 1.5" type, the Compensatory Leave Request Approval workflow, and a
Leave Period covering December 2026. A test skips when the site lacks them.
Every test runs inside a savepoint that is rolled back, so nothing is left.

Run on a site where allow_tests is off with::

    bench --site <site> execute \
        upande_ta.upande_ta.doctype.overtime_leave_bank.test_overtime_leave_bank.run
"""

import unittest

import frappe
from frappe.model.workflow import apply_workflow
from frappe.utils import add_days, flt, getdate

from upande_ta.upande_ta.doctype.overtime_leave_bank.overtime_leave_bank import (
	CLR,
	balance_as_on,
	bank_settings,
	get_bank,
	split_hours,
)

OT_15 = "Overtime 1.5"
SAVEPOINT = "ot_leave_bank_test"


def _leave_balance(employee, on="2026-12-31"):
	from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on

	return flt(get_leave_balance_on(employee, bank_settings().leave_type, on))


class TestSplitHours(unittest.TestCase):
	S = frappe._dict(hours_per_day=8.0, hours_per_half_day=4.0)

	def check(self, hours, days, carried):
		split = split_hours(hours, self.S)
		self.assertEqual((split.leave_days, split.leftover_hours), (days, carried))

	def test_examples(self):
		self.check(9.3, 1.0, 1.3)  # the example HR gave
		self.check(13, 1.5, 1.0)
		self.check(21, 2.5, 1.0)
		self.check(8, 1.0, 0.0)
		self.check(7.9, 0.5, 3.9)  # splits so, but no request is raised under 8h
		self.check(3.5, 0.0, 3.5)

	def test_site_settings(self):
		settings = bank_settings()
		self.assertEqual((settings.hours_per_day, settings.hours_per_half_day), (8.0, 4.0))


class TestOvertimeLeaveBankFlow(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		# basic pay is another app's Employee field: a site without it has no one to bank overtime for
		has_pay = frappe.db.has_column("Employee", "custom_basic_pay")
		cls.employees = has_pay and frappe.get_all(
			"Employee",
			# employees with no bank yet, so hours or requests a site already
			# holds (real or example data) cannot shift the figures
			filters={
				"status": "Active",
				"custom_basic_pay": [">", 0],
				"name": ["not in", frappe.get_all("Overtime Leave Bank", pluck="name") or [""]],
			},
			fields=["name", "company", "employee_name"],
			order_by="name",
			limit=2,
		) or []
		cls.ready = (
			len(cls.employees) == 2
			and frappe.db.exists("Overtime Type", OT_15)
			and frappe.db.exists("Workflow", {"document_type": CLR, "is_active": 1})
		)
		if cls.ready:
			cls.company = cls.employees[0].company
			cls.ot_date = getdate("2026-12-01")

	def setUp(self):
		if not self.ready:
			self.skipTest("needs two employees with Basic Pay, Overtime 1.5 and the request workflow")
		frappe.set_user("Administrator")
		frappe.db.savepoint(SAVEPOINT)
		self.start = {e.name: self.bank(e) for e in self.employees}

	def tearDown(self):
		frappe.db.rollback(save_point=SAVEPOINT)

	# ── helpers ─────────────────────────────────────────────────────────

	def bank(self, employee):
		return balance_as_on(employee.name) if frappe.db.exists("Overtime Leave Bank", employee.name) else 0.0

	def make_batch(self, rows, start=None):
		"""A submitted Bulk Overtime with exactly these rows: (employee, hours,
		leave). validate (which re-reads attendance) is skipped so the hours are
		the test's; before_submit, slips, banking and requests are the real ones."""
		start = getdate(start or self.ot_date)
		doc = frappe.get_doc(
			{
				"doctype": "Bulk Overtime",
				"company": self.company,
				"from_date": start,
				"to_date": add_days(start, len(rows)),
				"bulk_overtime_entries": [
					{
						"employee": employee.name,
						"employee_name": employee.employee_name,
						"overtime_date": add_days(start, i),
						"overtime_type": OT_15,
						"requested_hours": hours,
						"biometric_hours": hours,
						"approved_hours": hours,
						"shift_hours": 8,
						"status": "Matched",
						"compensate_via_leave": leave,
					}
					for i, (employee, hours, leave) in enumerate(rows)
				],
			}
		)
		doc.set_totals()
		doc.flags.ignore_validate = True
		doc.insert(ignore_permissions=True)
		doc.flags.ignore_validate = True
		doc.submit()
		return doc

	def requests_for(self, employee, source=None):
		filters = {"employee": employee.name, "custom_overtime_leave_bank": employee.name}
		if source:
			filters["custom_source_name"] = source
		return frappe.get_all(CLR, filters=filters, fields=["name", "docstatus", "custom_leave_days", "custom_banked_hours"])

	def approve(self, name):
		doc = apply_workflow(frappe.get_doc(CLR, name), "Send for Approval")
		return apply_workflow(frappe.get_doc(CLR, doc.name), "Approve")

	# ── banking and raising ─────────────────────────────────────────────

	def test_9_3_hours_raise_1_day_and_carry_1_3(self):
		a, b = self.employees
		expected = split_hours(self.start[a.name] + 9.3)
		batch = self.make_batch([(a, 9.3, 1), (b, 2, 0)])
		requests = self.requests_for(a, batch.name)
		self.assertEqual(len(requests), 1)
		self.assertEqual(requests[0].docstatus, 0, "raised as a draft, for approval")
		self.assertEqual(flt(requests[0].custom_leave_days), expected.leave_days)
		self.assertEqual(flt(self.bank(a), 2), expected.leftover_hours)  # 1.3 from an empty bank
		# hours as worked: 9.3, no rate multiplier
		row = next(r for r in batch.bulk_overtime_entries if r.employee == a.name)
		self.assertEqual(flt(row.banked_hours), flt(row.approved_hours))
		# the unticked row is paid as before, the ticked one is not
		slips = frappe.get_all("Overtime Slip", filters={"custom_bulk_overtime": batch.name}, pluck="employee")
		self.assertEqual(slips, [b.name])

	def test_under_a_day_accumulates_then_raises(self):
		a, _b = self.employees
		if self.start[a.name] >= 3:
			self.skipTest("bank already holds hours on this site")
		first = self.make_batch([(a, 5, 1)])
		self.assertFalse(self.requests_for(a, first.name), "5h is short of a day")
		self.assertEqual(flt(self.bank(a) - self.start[a.name], 2), 5.0)

		second = self.make_batch([(a, 4, 1)], start="2026-12-10")  # 9h banked now
		requests = self.requests_for(a, second.name)
		self.assertEqual([flt(r.custom_leave_days) for r in requests], [1.0])
		self.assertEqual(flt(self.bank(a), 2), flt(self.start[a.name] + 1.0, 2))

	def test_half_day_when_4h_left(self):
		a, _b = self.employees
		self.make_batch([(a, 13, 1)])
		request = self.requests_for(a)[-1]
		self.assertEqual(flt(request.custom_leave_days), 1.5)
		self.assertEqual(flt(request.custom_banked_hours), 12.0)

	# ── approval ────────────────────────────────────────────────────────

	def test_approval_credits_the_leave(self):
		a, _b = self.employees
		before = _leave_balance(a.name)
		self.make_batch([(a, 9.3, 1)])
		request = self.approve(self.requests_for(a)[-1].name)
		self.assertEqual(request.docstatus, 1)
		self.assertTrue(request.leave_allocation)
		self.assertEqual(flt(_leave_balance(a.name) - before, 2), 1.0)

	def test_reject_returns_the_hours(self):
		a, _b = self.employees
		self.make_batch([(a, 9.3, 1)])
		held = self.bank(a)
		name = self.requests_for(a)[-1].name
		apply_workflow(frappe.get_doc(CLR, name), "Send for Approval")
		apply_workflow(frappe.get_doc(CLR, name), "Reject")
		self.assertEqual(flt(self.bank(a) - held, 2), 8.0)
		self.assertTrue(frappe.db.get_value(CLR, name, "custom_hours_returned"))
		# raised again from the bank once HR is ready
		again = get_bank(a.name).request_leave()
		self.assertNotEqual(again, name)
		self.assertEqual(flt(self.bank(a), 2), flt(held, 2))

	def test_cancel_returns_leave_and_hours(self):
		a, _b = self.employees
		before = _leave_balance(a.name)
		self.make_batch([(a, 9.3, 1)])
		held = self.bank(a)
		request = self.approve(self.requests_for(a)[-1].name)
		apply_workflow(frappe.get_doc(CLR, request.name), "Cancel")
		self.assertEqual(flt(_leave_balance(a.name), 2), flt(before, 2))
		self.assertEqual(flt(self.bank(a) - held, 2), 8.0)

	def test_deleting_a_draft_returns_the_hours(self):
		a, _b = self.employees
		self.make_batch([(a, 9.3, 1)])
		held = self.bank(a)
		frappe.delete_doc(CLR, self.requests_for(a)[-1].name, ignore_permissions=True)
		self.assertEqual(flt(self.bank(a) - held, 2), 8.0)

	def test_batch_cannot_be_cancelled_while_a_request_holds_its_hours(self):
		a, _b = self.employees
		if self.start[a.name]:
			self.skipTest("bank already holds hours on this site")
		batch = self.make_batch([(a, 9.3, 1)])
		batch.reload()
		# a refused request rolls back whole; do the same here
		frappe.db.savepoint("refused_cancel")
		with self.assertRaises(frappe.ValidationError):
			batch.cancel()
		frappe.db.rollback(save_point="refused_cancel")
		# once the request is gone, the batch cancels and the bank empties
		frappe.delete_doc(CLR, self.requests_for(a)[-1].name, ignore_permissions=True)
		batch.reload()
		batch.cancel()
		self.assertEqual(self.bank(a), 0.0)

	def test_no_leave_period_is_refused_at_approval(self):
		a, _b = self.employees
		self.make_batch([(a, 9.3, 1)], start="2099-01-05")
		name = self.requests_for(a)[-1].name
		apply_workflow(frappe.get_doc(CLR, name), "Send for Approval")
		with self.assertRaises(frappe.ValidationError):
			apply_workflow(frappe.get_doc(CLR, name), "Approve")

	def test_ordinary_requests_keep_hrms_rules(self):
		"""A request typed in by hand still has to be for a holiday."""
		a, _b = self.employees
		request = frappe.get_doc(
			{
				"doctype": CLR,
				"employee": a.name,
				"leave_type": bank_settings().leave_type,
				"work_from_date": "2026-12-08",  # a Tuesday, not a holiday
				"work_end_date": "2026-12-08",
				"reason": "test",
			}
		)
		with self.assertRaises(frappe.ValidationError):
			request.insert(ignore_permissions=True)

	# ── the request tick ────────────────────────────────────────────────

	def test_request_tick_reaches_the_batch(self):
		a, b = self.employees
		day = getdate("2026-12-05")
		request = frappe.get_doc(
			{
				"doctype": "Overtime Request",
				"company": self.company,
				"request_for": "Single Day",
				"request_mode": "Named Employees",
				"overtime_date": day,
				"overtime_type": OT_15,
				"default_requested_hours": 3,
				"reason": "test",
				"employees": [
					{"employee": a.name, "requested_hours": 3, "compensate_via_leave": 1},
					{"employee": b.name, "requested_hours": 3, "compensate_via_leave": 0},
				],
			}
		)
		request.flags.ignore_validate = True
		request.insert(ignore_permissions=True)
		request.db_set("docstatus", 1)
		for row in request.employees:
			row.db_set("docstatus", 1)

		batch = frappe.get_doc({"doctype": "Bulk Overtime", "company": self.company})
		batch.get_overtime(overtime_requests=[request.name])
		self.assertEqual({r.employee: r.compensate_via_leave for r in batch.bulk_overtime_entries}, {a.name: 1, b.name: 0})

		# HR's change on the batch survives fetching again
		for row in batch.bulk_overtime_entries:
			row.compensate_via_leave = 0 if row.employee == a.name else 1
		batch.get_overtime(overtime_requests=[request.name])
		self.assertEqual({r.employee: r.compensate_via_leave for r in batch.bulk_overtime_entries}, {a.name: 0, b.name: 1})


def run():
	"""Run every test here, then roll back whatever is left. Commits are
	blocked for the duration, so a stray one fails loudly instead of saving."""
	real_commit = frappe.db.commit

	def blocked(*args, **kwargs):
		raise RuntimeError("commit attempted during a rolled-back test run")

	frappe.db.commit = blocked
	frappe.flags.mute_emails = True
	try:
		suite = unittest.TestSuite()
		loader = unittest.TestLoader()
		for case in (TestSplitHours, TestOvertimeLeaveBankFlow):
			suite.addTests(loader.loadTestsFromTestCase(case))
		result = unittest.TextTestRunner(verbosity=2).run(suite)
		print(f"ran {result.testsRun}, failures {len(result.failures)}, errors {len(result.errors)}, skipped {len(result.skipped)}")
	finally:
		frappe.db.rollback()
		frappe.db.commit = real_commit
