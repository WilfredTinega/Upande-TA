# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from upande_ta.upande_ta.meal_checkin_receipt import receipt_header_html


class MealCheckin(Document):
	def before_insert(self):
		# A meal is recorded the moment it is served: the kitchen terminal saves
		# once (printing a receipt where that is switched on) and nobody comes
		# back to submit it. So a new checkin goes straight in as submitted. A
		# wrong one is cancelled, or ticked Not Chargeable, which stays editable
		# after submit.
		if self.docstatus == 0:
			self.docstatus = 1

	def validate(self):
		self.validate_not_chargeable()

	def before_update_after_submit(self):
		# Not Chargeable is mostly set after submit, and that save skips validate.
		self.validate_not_chargeable()

	def validate_not_chargeable(self):
		if not self.not_chargeable:
			self.not_chargeable_reason = None
		elif not (self.not_chargeable_reason or "").strip():
			frappe.throw(_("Give the Not Chargeable Reason."), title=_("Reason Needed"))


@frappe.whitelist()
def get_receipt_settings(checkin: str) -> dict:
	"""What the Meal Checkin form needs to print a receipt, read from the
	Canteen tab of Biometric Setting. The kitchen terminal's user need not be
	able to read Biometric Setting itself, so only these values are returned."""
	doc = frappe.get_doc("Meal Checkin", checkin)
	doc.check_permission("read")

	settings = frappe.db.get_value(
		"Biometric Setting",
		None,
		["print_meal_receipt", "meal_receipt_print_method", "meal_receipt_qr_prefix"],
		as_dict=True,
	) or frappe._dict()

	return {
		"print": bool(cint(settings.print_meal_receipt)),
		"dialog_fallback": settings.meal_receipt_print_method == "QZ Tray, else Browser Print Dialog",
		"header_html": receipt_header_html(doc),
		"qr_prefix": (settings.meal_receipt_qr_prefix or "").strip(),
		"employee_name": frappe.db.get_value("Employee", doc.employee, "employee_name"),
	}
