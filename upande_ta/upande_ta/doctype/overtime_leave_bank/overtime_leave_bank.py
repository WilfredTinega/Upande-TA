# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""Overtime Leave Bank — one per employee: overtime taken as leave instead of pay.

Hours come in from Bulk Overtime rows ticked **Leave**, as worked (no rate
multiplier): 9.3 hours of overtime bank as 9.3. They are never paid.

As soon as the bank holds a full leave day's worth (8h on Biometric Setting),
a **Compensatory Leave Request** is raised for the employee automatically:
the full days, plus a half day when what is left reaches the half-day hours
(4h). Those hours leave the bank at once, so they are never asked for twice,
and the rest stays here and accumulates with the next overtime. 9.3h raises a
request for 1 day and carries 1.3h; 13h raises 1.5 days and carries 1h.

The request then goes through its own approval. Approving it credits the
leave; rejecting, cancelling or deleting it puts the hours back here.

Nothing here is typed by hand. Every movement is a row with the document that
caused it, and the totals are worked out from the rows on every save. The form
is read-only to everyone; the code writes with ignore_permissions.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, get_link_to_form, getdate, today

BANKED = "Banked"
TO_LEAVE = "Converted to Leave"
REVERSAL = "Reversal"

CLR = "Compensatory Leave Request"
SETTINGS = "Biometric Setting"

DEFAULT_HOURS_PER_DAY = 8.0
DEFAULT_HOURS_PER_HALF_DAY = 4.0
DEFAULT_LEAVE_TYPE = "Compensatory Off"

PRECISION = 2


def raw_setting(fieldname):
	"""What is stored for a Biometric Setting field, or None when nothing is.

	``get_single_value`` casts a missing Float to 0.0, which cannot be told apart
	from a 0 typed in on purpose; the Singles table can."""
	rows = frappe.db.sql("select value from `tabSingles` where doctype = %s and field = %s", (SETTINGS, fieldname))
	return rows[0][0] if rows and rows[0][0] not in (None, "") else None


def bank_settings() -> frappe._dict:
	per_day = flt(raw_setting("leave_bank_hours_per_day")) or DEFAULT_HOURS_PER_DAY
	# nothing stored means the default; a 0 typed in switches half days off
	half = raw_setting("leave_bank_hours_per_half_day")
	per_half_day = DEFAULT_HOURS_PER_HALF_DAY if half is None else flt(half)
	return frappe._dict(
		hours_per_day=per_day,
		hours_per_half_day=per_half_day if 0 < per_half_day < per_day else 0.0,
		leave_type=raw_setting("leave_bank_leave_type") or DEFAULT_LEAVE_TYPE,
	)


def split_hours(hours, settings=None) -> frappe._dict:
	"""How ``hours`` convert: whole days first, then one half day if what is left
	reaches the half-day hours, and the rest is carried.

	9.3h at 8/4 → 1 day, 1.3h carried. 13h → 1 day + 1 half = 1.5 days, 1h carried."""
	settings = settings or bank_settings()
	hours = max(flt(hours, PRECISION), 0.0)
	per_day = settings.hours_per_day
	if per_day <= 0:
		return frappe._dict(full_days=0, half_days=0, leave_days=0.0, leave_hours=0.0, leftover_hours=hours)

	full_days = int(hours // per_day)
	rest = flt(hours - full_days * per_day, PRECISION)
	half_days = 1 if settings.hours_per_half_day and rest >= settings.hours_per_half_day else 0
	leave_hours = flt(full_days * per_day + half_days * settings.hours_per_half_day, PRECISION)
	return frappe._dict(
		full_days=full_days,
		half_days=half_days,
		leave_days=full_days + 0.5 * half_days,
		leave_hours=leave_hours,
		leftover_hours=flt(hours - leave_hours, PRECISION),
	)


class OvertimeLeaveBank(Document):
	def validate(self):
		self.set_totals()

	def set_totals(self):
		"""Totals from the rows. A Reversal counts against the kind of movement
		it undoes, so a cancelled batch or request nets to nothing."""
		rows = self.entries or []

		def net(kind):
			return sum(
				flt(r.hours) for r in rows if r.entry_type == kind or (r.entry_type == REVERSAL and r.reversal_of == kind)
			)

		self.balance_hours = flt(sum(flt(r.hours) for r in rows), PRECISION)
		self.total_banked_hours = flt(net(BANKED), PRECISION)
		self.total_leave_hours = flt(-net(TO_LEAVE), PRECISION)
		self.total_leave_days = flt(sum(flt(r.leave_days) for r in rows), PRECISION)
		self.hours_to_next_day = flt(max(bank_settings().hours_per_day - self.balance_hours, 0), PRECISION)

	@frappe.whitelist()
	def request_leave(self):
		"""Raise the request now: for hours handed back by a rejected request, or
		when an automatic request could not be raised at the time."""
		frappe.only_for(("HR Manager", "HR User", "HR Officer", "Group HR Manager", "System Manager"))
		name = issue_leave_request(self.employee, self.doctype, self.name, today())
		if not name:
			frappe.throw(
				_("{0} has {1}h banked; a request needs {2}h.").format(
					frappe.bold(self.employee_name or self.employee),
					flt(self.balance_hours, PRECISION),
					bank_settings().hours_per_day,
				)
			)
		return name


# ──────────────────────────────────────────────────────────────────────────
# What other documents call
# ──────────────────────────────────────────────────────────────────────────


def get_bank(employee: str, for_update: bool = False):
	"""The employee's bank, created on first use. ``for_update`` locks the row so
	two documents banking for the same person queue up."""
	if not frappe.db.exists("Overtime Leave Bank", employee):
		bank = frappe.get_doc({"doctype": "Overtime Leave Bank", "employee": employee})
		bank.insert(ignore_permissions=True)
	return frappe.get_doc("Overtime Leave Bank", employee, for_update=for_update)


def add_entry(employee, hours, entry_type, posting_date, reference_doctype, reference_name, **extra):
	"""Append one movement and save. Refuses to take the balance below zero."""
	bank = get_bank(employee, for_update=True)
	if flt(hours) < 0 and flt(bank.balance_hours) + flt(hours) < -0.005:
		frappe.throw(
			_(
				"{0} has {1} banked hours, so {2} hours cannot be taken out for {3} {4}. "
				"Hours already in a Compensatory Leave Request come back only when that request is "
				"cancelled, rejected or deleted."
			).format(
				frappe.bold(bank.employee_name or employee),
				frappe.bold(flt(bank.balance_hours, PRECISION)),
				frappe.bold(flt(-flt(hours), PRECISION)),
				_(reference_doctype),
				frappe.bold(reference_name),
			),
			title=_("Not Enough Banked Hours"),
		)
	bank.append(
		"entries",
		{
			"posting_date": getdate(posting_date),
			"entry_type": entry_type,
			"hours": flt(hours, PRECISION),
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			**extra,
		},
	)
	bank.flags.ignore_permissions = True
	# history keeps naming a request or batch after it is deleted; that is a
	# record of what happened, not a link to re-check on every save
	bank.flags.ignore_links = True
	bank.save()
	return bank


def balance_as_on(employee: str, as_on=None) -> float:
	"""Banked hours up to and including ``as_on`` (all of them when None)."""
	conditions = {"parent": employee, "parenttype": "Overtime Leave Bank"}
	if as_on:
		conditions["posting_date"] = ["<=", getdate(as_on)]
	hours = frappe.get_all("Overtime Leave Bank Entry", filters=conditions, pluck="hours")
	return flt(sum(flt(h) for h in hours), PRECISION)


def _unrequested_dates(bank):
	"""First and last overtime date of the hours banked since the last request,
	for the request's Work From / Work End. Rows are in the order written."""
	dates = []
	for row in bank.entries:
		if row.entry_type == TO_LEAVE:
			dates = []
		elif row.entry_type == BANKED:
			dates.append(getdate(row.posting_date))
	return (min(dates), max(dates)) if dates else (None, None)


def issue_leave_request(employee, source_doctype, source_name, posting_date):
	"""Raise a Compensatory Leave Request when the bank holds a full day.

	Returns the request's name, or None when the bank is short of a day. The
	hours it covers leave the bank in the same step, as one Converted to Leave
	row pointing at the request."""
	settings = bank_settings()
	bank = get_bank(employee, for_update=True)
	if flt(bank.balance_hours) < settings.hours_per_day:
		return None

	split = split_hours(bank.balance_hours, settings)
	work_from, work_end = _unrequested_dates(bank)
	work_end = work_end or getdate(posting_date)
	work_from = work_from or work_end

	request = frappe.get_doc(
		{
			"doctype": CLR,
			"employee": employee,
			"leave_type": settings.leave_type,
			"work_from_date": work_from,
			"work_end_date": work_end,
			"reason": _("Overtime taken as leave: {0}h banked ({1} day(s)), {2}h carried forward.").format(
				split.leave_hours, split.leave_days, split.leftover_hours
			),
			"custom_overtime_leave_bank": employee,
			"custom_banked_hours": split.leave_hours,
			"custom_leave_days": split.leave_days,
			"custom_source_doctype": source_doctype,
			"custom_source_name": source_name,
		}
	)
	request.insert(ignore_permissions=True)

	add_entry(
		employee,
		-split.leave_hours,
		TO_LEAVE,
		posting_date,
		CLR,
		request.name,
		leave_days=split.leave_days,
		remarks=_("{0} day(s) requested; {1}h carried").format(split.leave_days, split.leftover_hours),
	)
	return request.name


def return_hours(request, why):
	"""Put a request's hours back in the bank, once. Called when the request is
	rejected, cancelled or deleted."""
	if not request.get("custom_overtime_leave_bank") or request.get("custom_hours_returned"):
		return
	add_entry(
		request.custom_overtime_leave_bank,
		flt(request.custom_banked_hours),
		REVERSAL,
		today(),
		CLR,
		request.name,
		reversal_of=TO_LEAVE,
		leave_days=-flt(request.custom_leave_days),
		remarks=why,
	)
	if not request.is_new() and frappe.db.exists(CLR, request.name):
		request.db_set("custom_hours_returned", 1, update_modified=False)


def issue_for_employees(employees, source_doctype, source_name, posting_date):
	"""Raise what is due for each employee. A request that cannot be raised is
	reported and its hours stay banked, rather than failing the whole batch:
	the bank's Request Leave button raises it once the cause is fixed."""
	raised, failed = [], []
	for employee in sorted(set(employees)):
		savepoint = "ot_leave_request"
		frappe.db.savepoint(savepoint)
		try:
			name = issue_leave_request(employee, source_doctype, source_name, posting_date)
		except Exception as e:
			frappe.db.rollback(save_point=savepoint)
			frappe.clear_last_message()
			failed.append(
				"{0}: {1}".format(
					frappe.db.get_value("Employee", employee, "employee_name") or employee,
					frappe.utils.strip_html(str(e)).splitlines()[0] if str(e) else type(e).__name__,
				)
			)
			continue
		if name:
			raised.append(get_link_to_form(CLR, name))

	if raised:
		frappe.msgprint(
			_("Compensatory Leave Request(s) raised for approval: {0}").format(", ".join(raised)),
			indicator="green",
			alert=True,
		)
	if failed:
		frappe.msgprint(
			_("These hours stay in the Overtime Leave Bank; no request could be raised:<br>{0}").format(
				"<br>".join(failed)
			),
			title=_("Compensatory Leave Request Not Raised"),
			indicator="orange",
		)
	return raised, failed
