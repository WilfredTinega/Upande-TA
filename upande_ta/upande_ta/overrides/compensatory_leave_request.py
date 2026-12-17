# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""Compensatory Leave Requests raised by the Overtime Leave Bank.

HRMS's request is built for whole days worked on a holiday: every work date
must be a holiday the employee was present on, and the days credited are the
number of dates in the range. Banked overtime is neither. It is hours worked
after ordinary shifts, and the days owed come from the hours (8h a day, 4h a
half day), not from how many dates they were spread over.

So a request that carries ``custom_overtime_leave_bank`` skips the holiday,
attendance and overlap checks and credits ``custom_leave_days``. Every other
request is untouched: each method hands straight to the class below it.

Wired through ``extend_doctype_class``, not ``override_doctype_class``, so it
sits on top of any other app's override of the same doctype (upande_hr has
one for weekly-off attendance) instead of replacing it.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate
from hrms.hr.utils import create_additional_leave_ledger_entry, get_leave_period, validate_active_employee

BANK_FIELD = "custom_overtime_leave_bank"


def from_bank(doc) -> bool:
	return bool(doc.get(BANK_FIELD))


class OvertimeBankCompensatoryLeaveRequest:
	def validate(self):
		if not from_bank(self):
			return super().validate()
		validate_active_employee(self.employee)
		if getdate(self.work_from_date) > getdate(self.work_end_date):
			frappe.throw(_("Work From Date cannot be after Work End Date."))
		if not self.leave_type:
			frappe.throw(_("Leave Type is mandatory"))
		if flt(self.custom_leave_days) <= 0:
			frappe.throw(_("A request from the Overtime Leave Bank needs Leave Days above 0."))
		# the days come from the bank, never from a half-day tick
		self.half_day = 0
		self.half_day_date = None

	def on_submit(self):
		if not from_bank(self):
			return super().on_submit()
		allocation = self._credit(flt(self.custom_leave_days))
		self.db_set("leave_allocation", allocation.name)

	def on_cancel(self):
		if not from_bank(self):
			return super().on_cancel()
		if self.leave_allocation:
			self._debit(flt(self.custom_leave_days))
		from upande_ta.upande_ta.doctype.overtime_leave_bank.overtime_leave_bank import return_hours

		return_hours(self, _("Compensatory Leave Request cancelled"))

	# ── leave ───────────────────────────────────────────────────────────

	def _valid_from(self):
		# as HRMS does: the leave is usable from the day after the work
		return add_days(self.work_end_date, 1)

	def _credit(self, days):
		"""Add the days to the allocation covering the valid-from date, or create
		one to the end of its Leave Period. Increment, never replace."""
		valid_from = self._valid_from()
		company = frappe.db.get_value("Employee", self.employee, "company")
		leave_period = get_leave_period(valid_from, valid_from, company)
		if not leave_period:
			frappe.throw(
				_(
					"This leave would be usable from {0}, and no active Leave Period covers that date. "
					"Create a {1} first."
				).format(
					frappe.bold(frappe.format(valid_from, "Date")),
					f"""<a href="/app/leave-period">{_("Leave Period")}</a>""",
				),
				title=_("No Leave Period Found"),
			)

		allocation = self.get_existing_allocation(valid_from)
		if allocation:
			allocation.new_leaves_allocated = flt(allocation.new_leaves_allocated) + days
			allocation.validate()
			allocation.db_set("new_leaves_allocated", allocation.new_leaves_allocated)
			allocation.db_set("total_leaves_allocated", allocation.total_leaves_allocated)
			create_additional_leave_ledger_entry(allocation, days, valid_from)
			return allocation

		allocation = frappe.get_doc(
			{
				"doctype": "Leave Allocation",
				"employee": self.employee,
				"employee_name": self.employee_name,
				"leave_type": self.leave_type,
				"from_date": valid_from,
				"to_date": leave_period[0].to_date,
				"carry_forward": cint(frappe.db.get_value("Leave Type", self.leave_type, "is_carry_forward")),
				"new_leaves_allocated": days,
				"total_leaves_allocated": days,
				"description": self.reason,
			}
		)
		allocation.insert(ignore_permissions=True)
		allocation.submit()
		return allocation

	def _debit(self, days):
		allocation = frappe.get_doc("Leave Allocation", self.leave_allocation)
		if allocation.docstatus != 1:
			return
		new_leaves = max(flt(allocation.new_leaves_allocated) - days, 0)
		# not allocation.validate(): it can refuse a total of 0, which would make
		# the request impossible to cancel
		allocation.db_set("new_leaves_allocated", new_leaves)
		allocation.db_set("total_leaves_allocated", flt(allocation.unused_leaves) + new_leaves)
		create_additional_leave_ledger_entry(allocation, -days, self._valid_from())


# ── doc_events ──────────────────────────────────────────────────────────


def on_update(doc, method=None):
	"""A rejected request hands its hours back to the bank."""
	if from_bank(doc) and doc.docstatus == 0 and doc.get("workflow_state") == "Rejected":
		from upande_ta.upande_ta.doctype.overtime_leave_bank.overtime_leave_bank import return_hours

		return_hours(doc, _("Compensatory Leave Request rejected"))


def on_trash(doc, method=None):
	"""A draft deleted before approval hands its hours back too."""
	if from_bank(doc) and doc.docstatus == 0:
		from upande_ta.upande_ta.doctype.overtime_leave_bank.overtime_leave_bank import return_hours

		return_hours(doc, _("Compensatory Leave Request deleted"))
