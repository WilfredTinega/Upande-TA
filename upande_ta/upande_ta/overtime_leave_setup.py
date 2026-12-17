# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""Site records the Overtime Leave Bank needs and that cannot ship as files.

Run on every migrate, and safe to: each step only creates what is missing and
never edits a record someone has since tuned in the Desk.

* the Biometric Setting defaults for the bank (a Single stores none until saved);
* the fields on Compensatory Leave Request that tie a request to the bank;
* the **Compensatory Leave Request Approval** workflow, when that doctype has
  none yet: HR Officer sends, Group HR Manager approves (HR User and HR Manager
  on a site without those roles). It applies to every request, not only the
  ones the bank raises;
* read access to the banks, and request rights, for those two roles.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.permissions import add_permission, update_permission_property

BANK = "Overtime Leave Bank"
CLR = "Compensatory Leave Request"
WORKFLOW = "Compensatory Leave Request Approval"
SETTINGS = "Biometric Setting"


def ensure_overtime_leave_bank_setup():
	ensure_setting_defaults()
	ensure_request_fields()
	roles = _roles()
	ensure_permissions(roles)
	ensure_request_workflow(roles)


def ensure_setting_defaults():
	"""Write the bank's Biometric Setting defaults where nothing is stored yet.
	A value already there, 0 included, is left alone."""
	from upande_ta.upande_ta.doctype.overtime_leave_bank.overtime_leave_bank import raw_setting

	meta = frappe.get_meta(SETTINGS)
	for fieldname in ("leave_bank_leave_type", "leave_bank_hours_per_day", "leave_bank_hours_per_half_day"):
		field = meta.get_field(fieldname)
		if field and field.default and raw_setting(fieldname) is None:
			frappe.db.set_single_value(SETTINGS, fieldname, field.default, update_modified=False)


def ensure_request_fields():
	create_custom_fields(
		{
			CLR: [
				{
					"fieldname": "custom_overtime_leave_section",
					"fieldtype": "Section Break",
					"label": "Overtime Leave Bank",
					"insert_after": "reason",
					"depends_on": "eval:doc.custom_overtime_leave_bank",
				},
				{
					"fieldname": "custom_overtime_leave_bank",
					"fieldtype": "Link",
					"options": BANK,
					"label": "Overtime Leave Bank",
					"read_only": 1,
					"insert_after": "custom_overtime_leave_section",
				},
				{
					"fieldname": "custom_banked_hours",
					"fieldtype": "Float",
					"label": "Overtime Hours",
					"read_only": 1,
					"insert_after": "custom_overtime_leave_bank",
					"description": "Banked overtime hours this request turns into leave.",
				},
				{
					"fieldname": "custom_leave_days",
					"fieldtype": "Float",
					"label": "Leave Days",
					"read_only": 1,
					"bold": 1,
					"in_list_view": 1,
					"insert_after": "custom_banked_hours",
				},
				{
					"fieldname": "custom_overtime_leave_cb",
					"fieldtype": "Column Break",
					"insert_after": "custom_leave_days",
				},
				{
					"fieldname": "custom_source_doctype",
					"fieldtype": "Link",
					"options": "DocType",
					"label": "Raised By",
					"read_only": 1,
					"insert_after": "custom_overtime_leave_cb",
				},
				{
					"fieldname": "custom_source_name",
					"fieldtype": "Dynamic Link",
					"options": "custom_source_doctype",
					"label": "Raised By Document",
					"read_only": 1,
					"insert_after": "custom_source_doctype",
				},
				{
					"fieldname": "custom_hours_returned",
					"fieldtype": "Check",
					"label": "Hours Returned to Bank",
					"read_only": 1,
					"allow_on_submit": 1,
					"no_copy": 1,
					"insert_after": "custom_source_name",
				},
			],
		},
		ignore_validate=True,
	)


def _roles():
	def first(*names):
		return next((name for name in names if frappe.db.exists("Role", name)), None)

	return frappe._dict(
		maker=first("HR Officer", "HR User"),
		approver=first("Group HR Manager", "HR Manager"),
	)


def _grant(doctype, role, **rights):
	if not role:
		return
	if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": role, "permlevel": 0}):
		# copies the standard rows into Custom DocPerm first, so they keep working
		add_permission(doctype, role, 0)
	for right, value in rights.items():
		update_permission_property(doctype, role, 0, right, value, validate=False)


def ensure_permissions(roles):
	for role in {roles.maker, roles.approver} - {None}:
		_grant(BANK, role, read=1, report=1, export=1, print=1)
	_grant(CLR, roles.maker, read=1, write=1, create=1, report=1, print=1)
	_grant(CLR, roles.approver, read=1, write=1, create=1, submit=1, cancel=1, report=1, print=1)


def ensure_request_workflow(roles):
	if frappe.db.exists("Workflow", {"document_type": CLR}):
		return
	if not (roles.maker and roles.approver):
		return

	awaiting = "Awaiting Group HR Approval"
	states = [
		("Draft", 0, roles.maker),
		(awaiting, 0, roles.approver),
		("Approved", 1, roles.approver),
		("Rejected", 0, roles.approver),
		("Cancelled", 2, roles.approver),
	]
	transitions = [
		("Draft", "Send for Approval", awaiting, roles.maker),
		(awaiting, "Approve", "Approved", roles.approver),
		(awaiting, "Reject", "Rejected", roles.approver),
		("Approved", "Cancel", "Cancelled", roles.approver),
	]
	for state in {s[0] for s in states}:
		if not frappe.db.exists("Workflow State", state):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state}).insert(ignore_permissions=True)
	for action in {t[1] for t in transitions}:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(
				ignore_permissions=True
			)

	frappe.get_doc(
		{
			"doctype": "Workflow",
			"workflow_name": WORKFLOW,
			"document_type": CLR,
			"workflow_state_field": "workflow_state",
			"is_active": 1,
			"send_email_alert": 0,
			"states": [{"state": s, "doc_status": str(d), "allow_edit": r} for s, d, r in states],
			"transitions": [
				{"state": s, "action": a, "next_state": n, "allowed": r, "allow_self_approval": 1}
				for s, a, n, r in transitions
			],
		}
	).insert(ignore_permissions=True)
