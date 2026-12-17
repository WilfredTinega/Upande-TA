# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""An approved end-of-day Gate Pass ends the workday.

A gate pass is mostly issued when a worker has finished their work or target for
the day. An approved pass that does not return the same day therefore means the
person is Present that day, is not an early exit, and clocked out when they
went through the gate: the gate officer's actual time out, else the approved
time out.

Switched per site on Biometric Setting ("Gate Pass Ends the Workday", off by
default), so a site that never turns it on sees no change.

What it does, once the pass is Approved (and again whenever the gate officer
records or changes the actual time out):

* **Employee Checkin.** One OUT checkin at the clock-out time, marked
  ``device_id = "GATE PASS"`` and linked to the pass through
  ``custom_gate_pass``, so it can be found, moved and removed. A later
  device clock-out that day wins and no synthetic checkin is made. A new time
  from the gate moves the same checkin; device checkins are never touched.
  The time is never later than the shift's end: a gate pass is an early
  release and must not create overtime (real overtime still needs a device
  clock-out).
* **Attendance not yet marked.** ``on_attendance_validate`` makes the record
  auto attendance writes Present with no early exit, keeping its computed
  hours. Three approvals outrank the working-hours thresholds.
* **Attendance already marked** (the pass was approved after auto attendance
  ran). The record is corrected in place, the way HRMS turns an Absent into On
  Leave: Absent or Half Day becomes Present, in/out time and working hours are
  recomputed from the day's checkins, early exit is cleared and a comment links
  the pass. The synthetic checkin is linked to that record so auto attendance
  does not pick it up a second time.
* **No clock-in that day.** Only with "Mark Present Without a Clock-In" on
  (off by default): then the day is Present with a "no clock-in recorded"
  comment. With it off nothing is created, because on a shift with no hour
  thresholds HRMS would mark the day Present off the synthetic OUT alone.
* **Pass cancelled.** The synthetic checkin is removed. Attendance is left as
  it is, with a comment, and HR Managers are emailed so a person decides.

On Leave and Work From Home attendance is never touched, nor is a Half Day
that comes from a half-day leave. A pass with "Returning Same Day" ticked (an
errand) does nothing.
"""

from types import SimpleNamespace

import frappe
from frappe import _
from frappe.utils import cint, flt, format_datetime, get_datetime, get_link_to_form, getdate

SETTINGS_DOCTYPE = "Biometric Setting"
ENABLED_FIELD = "gate_pass_ends_workday"
NO_CLOCK_IN_FIELD = "gate_pass_no_clock_in_present"
PASS_TYPES_FIELD = "gate_pass_end_of_day_types"

CHECKIN = "Employee Checkin"
DEVICE_ID = "GATE PASS"
LINK_FIELD = "custom_gate_pass"

APPROVED = "Approved"
PRESENT = "Present"
# Attendance a gate pass never overrides.
UNTOUCHED_STATUSES = ("On Leave", "Work From Home")


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #


def get_settings():
	"""Read on every call: the Attendance hook below runs on every Attendance write,
	and three single-value reads are cheaper than being stale."""
	if not frappe.db.exists("DocType", SETTINGS_DOCTYPE):
		return SimpleNamespace(enabled=False, no_clock_in=False, pass_types=[])

	meta = frappe.get_meta(SETTINGS_DOCTYPE)
	if not meta.has_field(ENABLED_FIELD):
		# Code deployed, migrate not yet run.
		return SimpleNamespace(enabled=False, no_clock_in=False, pass_types=[])

	types = frappe.db.get_single_value(SETTINGS_DOCTYPE, PASS_TYPES_FIELD) or ""
	return SimpleNamespace(
		enabled=bool(cint(frappe.db.get_single_value(SETTINGS_DOCTYPE, ENABLED_FIELD))),
		no_clock_in=bool(cint(frappe.db.get_single_value(SETTINGS_DOCTYPE, NO_CLOCK_IN_FIELD))),
		pass_types=[t.strip() for t in types.replace(",", "\n").splitlines() if t.strip()],
	)


def is_end_of_day_pass(gate_pass, settings) -> bool:
	return bool(
		gate_pass.docstatus == 1
		and gate_pass.workflow_state == APPROVED
		and not cint(gate_pass.returning_same_day)
		and gate_pass.employee
		and gate_pass.date
		and (gate_pass.actual_time_out or gate_pass.time_out)
		and (not settings.pass_types or gate_pass.pass_type in settings.pass_types)
	)


def covering_pass(employee, date, settings):
	"""The approved end-of-day pass for this employee and date, latest first."""
	filters = {
		"employee": employee,
		"date": getdate(date),
		"docstatus": 1,
		"workflow_state": APPROVED,
		"returning_same_day": 0,
	}
	if settings.pass_types:
		filters["pass_type"] = ["in", settings.pass_types]
	passes = frappe.get_all(
		"Gate Pass",
		filters=filters,
		fields=["name", "employee", "date", "time_out", "actual_time_out"],
		order_by="time_out desc",
		limit=1,
	)
	return passes[0] if passes else None


# --------------------------------------------------------------------------- #
# Gate Pass events (called from the GatePass controller)
# --------------------------------------------------------------------------- #


def on_gate_pass_change(gate_pass):
	"""Approval, or the gate officer recording / changing the actual time out.

	Never raises: a problem here is logged and shown, and must not stop the
	approval or the gate record itself.
	"""
	settings = get_settings()
	if not (settings.enabled and is_end_of_day_pass(gate_pass, settings)):
		return

	savepoint = "gate_pass_attendance"
	frappe.db.savepoint(savepoint)
	try:
		sync(gate_pass, settings)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(
			title=f"Gate Pass {gate_pass.name}: attendance not updated",
			reference_doctype="Gate Pass",
			reference_name=gate_pass.name,
		)
		frappe.msgprint(
			_(
				"The Gate Pass was saved, but its clock-out and attendance could not be updated. See Error Log."
			),
			indicator="orange",
			alert=True,
		)


def sync(gate_pass, settings):
	shift = get_shift(gate_pass.employee, gate_pass.date, gate_pass.actual_time_out or gate_pass.time_out)
	clock_out = get_clock_out(gate_pass, shift)
	device_logs = get_device_logs(gate_pass.employee, gate_pass.date, shift)

	if any(log.log_type == "OUT" and get_datetime(log.time) >= clock_out for log in device_logs):
		# The device recorded them leaving later: that is the real clock-out.
		remove_synthetic_checkins(gate_pass.name)
	elif not device_logs and not settings.no_clock_in:
		remove_synthetic_checkins(gate_pass.name)
		return
	else:
		upsert_synthetic_checkin(gate_pass, clock_out)

	attendance = get_attendance(gate_pass.employee, gate_pass.date)
	if attendance:
		correct_attendance(attendance, gate_pass, shift)


def on_gate_pass_cancel(gate_pass):
	"""Runs whatever the setting says, so switching it off never strands a
	synthetic checkin."""
	checkins = synthetic_checkins(gate_pass.name)
	attendance = get_attendance(gate_pass.employee, gate_pass.date)
	acted = bool(checkins) or bool(attendance and marked_by(attendance, gate_pass.name))

	remove_synthetic_checkins(gate_pass.name)
	if not (attendance and acted):
		return

	doc = frappe.get_doc("Attendance", attendance)
	note = _(
		"Gate Pass {0} was cancelled after it marked this day {1}. Its clock-out was removed; "
		"this attendance was left as it is for HR to review."
	).format(get_link_to_form("Gate Pass", gate_pass.name), doc.status)
	doc.add_comment("Comment", text=note)
	notify_hr_of_cancel(gate_pass, doc)


# --------------------------------------------------------------------------- #
# Attendance hooks (doc_events)
# --------------------------------------------------------------------------- #


def on_attendance_validate(doc, method=None):
	"""Attendance being written for a day an approved end-of-day pass covers."""
	if doc.docstatus == 2 or not (doc.employee and doc.attendance_date):
		return
	if doc.status in UNTOUCHED_STATUSES or doc.get("leave_type") or doc.get("leave_application"):
		return

	settings = get_settings()
	if not settings.enabled:
		return
	gate_pass = covering_pass(doc.employee, doc.attendance_date, settings)
	if not gate_pass:
		return

	shift = shift_from_name(doc.shift, doc.attendance_date) if doc.shift else None
	shift = shift or get_shift(
		doc.employee, doc.attendance_date, gate_pass.actual_time_out or gate_pass.time_out
	)
	# Device scans only: on an Alternating shift HRMS takes a lone synthetic OUT
	# as the in_time, so doc.in_time cannot tell.
	clocked_in = bool(get_device_logs(doc.employee, doc.attendance_date, shift))
	if not clocked_in and not settings.no_clock_in:
		return

	if not clocked_in:
		synthetic = frappe.db.get_value(CHECKIN, {LINK_FIELD: gate_pass.name}, "time")
		doc.in_time = None
		if synthetic:
			doc.out_time = synthetic

	# Nothing to change. A new record with no clock-in still gets its comment,
	# because HR has to see why a day with no clock-in is Present.
	if doc.status == PRESENT and not cint(doc.early_exit) and (clocked_in or not doc.is_new()):
		return

	was = doc.status
	doc.status = PRESENT
	doc.early_exit = 0
	doc.half_day_status = None
	doc.modify_half_day_status = 0

	note = present_note(gate_pass.name, was, clocked_in)
	if doc.is_new():
		doc.flags.gate_pass_note = note
	else:
		doc.add_comment("Comment", text=note)


def on_attendance_after_insert(doc, method=None):
	if doc.flags.get("gate_pass_note"):
		doc.add_comment("Comment", text=doc.flags.gate_pass_note)


# --------------------------------------------------------------------------- #
# shift and checkins
# --------------------------------------------------------------------------- #


def get_shift(employee, date, at_time):
	"""The employee's shift on `date` (assignment, else default shift), or None."""
	from hrms.hr.doctype.shift_assignment.shift_assignment import get_employee_shift

	timestamp = get_datetime(f"{getdate(date)} {at_time or '00:00:00'}")
	details = get_employee_shift(employee, timestamp, True)
	return details or None


def shift_from_name(shift_type, date):
	from hrms.hr.doctype.shift_assignment.shift_assignment import get_shift_details

	start_time = frappe.db.get_value("Shift Type", shift_type, "start_time")
	if start_time is None:
		return None
	return get_shift_details(shift_type, get_datetime(f"{getdate(date)} {start_time}")) or None


def get_clock_out(gate_pass, shift):
	"""Pass date + actual time out, else approved time out, never after the shift's
	end (a gate pass must not create overtime)."""
	clock_out = get_datetime(f"{getdate(gate_pass.date)} {gate_pass.actual_time_out or gate_pass.time_out}")
	if shift and shift.end_datetime and clock_out > get_datetime(shift.end_datetime):
		clock_out = get_datetime(shift.end_datetime)
	return clock_out


def get_window(date, shift):
	if shift and shift.actual_start:
		return get_datetime(shift.actual_start), get_datetime(shift.actual_end or shift.end_datetime)
	return get_datetime(f"{getdate(date)} 00:00:00"), get_datetime(f"{getdate(date)} 23:59:59")


def get_day_logs(employee, date, shift):
	start, end = get_window(date, shift)
	return frappe.get_all(
		CHECKIN,
		filters={"employee": employee, "time": ["between", [start, end]]},
		fields=["name", "time", "log_type", "device_id", LINK_FIELD],
		order_by="time asc",
	)


def get_device_logs(employee, date, shift):
	return [log for log in get_day_logs(employee, date, shift) if not is_synthetic(log)]


def is_synthetic(log) -> bool:
	return bool(log.get(LINK_FIELD)) or log.get("device_id") == DEVICE_ID


def synthetic_checkins(gate_pass_name):
	if not frappe.get_meta(CHECKIN).has_field(LINK_FIELD):
		return []
	return frappe.get_all(CHECKIN, filters={LINK_FIELD: gate_pass_name}, pluck="name")


def upsert_synthetic_checkin(gate_pass, clock_out):
	"""The pass's one synthetic OUT, created or moved to `clock_out`."""
	existing = synthetic_checkins(gate_pass.name)
	for extra in existing[1:]:
		delete_checkin(extra)

	if existing:
		doc = frappe.get_doc(CHECKIN, existing[0])
		if get_datetime(doc.time) == clock_out:
			return doc
		# HRMS refuses to move a checkin linked to an attendance; unlink, move,
		# and link it back.
		linked = doc.attendance
		if linked:
			doc.db_set("attendance", None, update_modified=False)
			doc.reload()
		doc.time = clock_out
		doc.flags.ignore_permissions = True
		doc.save()
		if linked:
			doc.db_set("attendance", linked, update_modified=False)
		return doc

	doc = frappe.new_doc(CHECKIN)
	doc.update(
		{
			"employee": gate_pass.employee,
			"time": clock_out,
			"log_type": "OUT",
			"device_id": DEVICE_ID,
			LINK_FIELD: gate_pass.name,
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc


def remove_synthetic_checkins(gate_pass_name):
	for name in synthetic_checkins(gate_pass_name):
		delete_checkin(name)


def delete_checkin(name):
	frappe.db.set_value(CHECKIN, name, "attendance", None, update_modified=False)
	frappe.delete_doc(CHECKIN, name, ignore_permissions=True, force=True)


# --------------------------------------------------------------------------- #
# attendance correction
# --------------------------------------------------------------------------- #


def get_attendance(employee, date):
	return frappe.db.get_value(
		"Attendance",
		{"employee": employee, "attendance_date": getdate(date), "docstatus": ["<", 2]},
		"name",
		order_by="docstatus desc, creation desc",
	)


def correct_attendance(name, gate_pass, shift):
	"""Correct an Attendance that already exists, in place, as HRMS does for leave."""
	doc = frappe.get_doc("Attendance", name)
	if doc.docstatus == 2 or doc.status in UNTOUCHED_STATUSES:
		return
	if doc.get("leave_type") or doc.get("leave_application"):
		return

	shift = (shift_from_name(doc.shift, doc.attendance_date) if doc.shift else None) or shift
	logs = get_day_logs(doc.employee, doc.attendance_date, shift)
	hours, in_time, out_time = compute_hours(logs, doc.shift or (shift and shift.shift_type.name))
	clocked_in = any(not is_synthetic(log) for log in logs)

	values = {}
	if doc.status != PRESENT:
		values.update({"status": PRESENT, "half_day_status": None, "modify_half_day_status": 0})
	if cint(doc.early_exit):
		values["early_exit"] = 0
	if out_time and (not doc.out_time or get_datetime(doc.out_time) != get_datetime(out_time)):
		values["out_time"] = out_time
	if in_time and not doc.in_time:
		values["in_time"] = in_time
	if flt(hours, 2) != flt(doc.working_hours, 2):
		values["working_hours"] = hours

	# The synthetic checkin belongs to this record now; auto attendance must not
	# process it again on its own.
	for log in logs:
		if log.get(LINK_FIELD) == gate_pass.name:
			frappe.db.set_value(CHECKIN, log.name, "attendance", doc.name, update_modified=False)

	if not values:
		return
	was = doc.status
	doc.db_set(values)
	doc.add_comment("Comment", text=present_note(gate_pass.name, was, clocked_in, out_time))


def compute_hours(logs, shift_type):
	"""Working hours, in time and out time over the day's checkins, the way the
	shift's own auto attendance would compute them."""
	from hrms.hr.doctype.employee_checkin.employee_checkin import calculate_working_hours

	if not logs:
		return 0, None, None
	logs = [frappe._dict(log, time=get_datetime(log.time)) for log in logs]
	if shift_type:
		mode, basis = frappe.db.get_value(
			"Shift Type",
			shift_type,
			["determine_check_in_and_check_out", "working_hours_calculation_based_on"],
		)
		return calculate_working_hours(logs, mode, basis)
	return calculate_working_hours(
		logs, "Strictly based on Log Type in Employee Checkin", "First Check-in and Last Check-out"
	)


def present_note(gate_pass_name, was, clocked_in, out_time=None):
	parts = [
		_("Marked Present by Gate Pass {0} (end of day).").format(
			get_link_to_form("Gate Pass", gate_pass_name)
		)
	]
	if was and was != PRESENT:
		parts.append(_("Was {0}.").format(_(was)))
	if out_time:
		parts.append(_("Clock-out {0}.").format(format_datetime(out_time)))
	if not clocked_in:
		parts.append(_("No clock-in recorded."))
	return " ".join(parts)


def marked_by(attendance, gate_pass_name) -> bool:
	return bool(
		frappe.db.exists(
			"Comment",
			{
				"reference_doctype": "Attendance",
				"reference_name": attendance,
				"comment_type": "Comment",
				"content": ["like", f"%Gate Pass%{gate_pass_name}%"],
			},
		)
	)


def notify_hr_of_cancel(gate_pass, attendance):
	from frappe.utils.user import get_users_with_role

	recipients = [u for u in get_users_with_role("HR Manager") if u not in ("Administrator", "Guest")]
	if not recipients:
		return
	subject = _("Gate Pass {0} cancelled: review attendance for {1} on {2}").format(
		gate_pass.name,
		gate_pass.employee_name or gate_pass.employee,
		frappe.format(attendance.attendance_date, "Date"),
	)
	message = _(
		"<p>Gate Pass {0} for {1} was cancelled. It had marked {2} on {3} as {4} with an end-of-day clock-out.</p>"
		"<p>The clock-out has been removed. The attendance was <b>not</b> changed: please review {5} and "
		"correct it if the day was not worked.</p>"
	).format(
		get_link_to_form("Gate Pass", gate_pass.name),
		frappe.bold(gate_pass.employee_name or gate_pass.employee),
		gate_pass.employee,
		frappe.format(attendance.attendance_date, "Date"),
		attendance.status,
		get_link_to_form("Attendance", attendance.name),
	)
	frappe.sendmail(
		recipients=recipients,
		subject=subject,
		message=message,
		reference_doctype="Attendance",
		reference_name=attendance.name,
	)


# --------------------------------------------------------------------------- #
# migrate
# --------------------------------------------------------------------------- #


def ensure_gate_pass_checkin_field():
	"""The Employee Checkin link that marks a checkin as a Gate Pass clock-out."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	if not frappe.db.exists("DocType", CHECKIN):
		return
	create_custom_fields(
		{
			CHECKIN: [
				{
					"fieldname": LINK_FIELD,
					"label": "Gate Pass",
					"fieldtype": "Link",
					"options": "Gate Pass",
					"insert_after": "device_id",
					"read_only": 1,
					"search_index": 1,
					"description": "Set on the clock-out an approved end-of-day Gate Pass creates.",
				}
			]
		},
		update=True,
	)
