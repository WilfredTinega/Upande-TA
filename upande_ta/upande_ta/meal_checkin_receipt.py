# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt
"""Attach a "Meal Receipt" PDF to a Meal Checkin record on creation.

Hooked via ``doc_events`` -> Meal Checkin -> after_insert. Physical printing
happens client-side on the kitchen terminal (see meal_checkin.js / the QZ Tray
Printer Settings page); this only keeps a PDF copy on the record.
"""

import frappe

MEALS = ("Breakfast", "Lunch", "Supper", "Dinner")


def attach_receipt(doc, method=None):
	if doc.log_type not in MEALS:
		return
	try:
		out = frappe.attach_print(
			"Meal Checkin",
			doc.name,
			file_name="Meal-Receipt-" + doc.name,
			print_format="Meal Receipt",
		)

		# Keep exactly one receipt: drop any previous ones for this record.
		for fname in frappe.get_all(
			"File",
			filters={
				"attached_to_doctype": "Meal Checkin",
				"attached_to_name": doc.name,
				"file_name": ["like", "Meal-Receipt-%"],
			},
			pluck="name",
		):
			frappe.delete_doc("File", fname, ignore_permissions=True)

		frappe.get_doc(
			{
				"doctype": "File",
				"file_name": out["fname"],
				"attached_to_doctype": "Meal Checkin",
				"attached_to_name": doc.name,
				"is_private": 1,
				"content": out["fcontent"],
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Meal Checkin receipt failed: " + (doc.name or ""))


def receipt_header_html(doc=None) -> str:
	"""The top of a meal receipt: the Default Letter Head of the employee's
	company, or the company name where it has none.

	Used by the Meal Receipt print format (as a Jinja method), by the receipt the
	Meal Checkin form prints, and by the test print on /printer-settings. ``doc``
	is the Meal Checkin, or nothing for the test print, which then speaks for the
	default company.
	"""
	employee = doc.get("employee") if doc else None
	company = (employee and frappe.db.get_value("Employee", employee, "company")) or frappe.db.get_default(
		"company"
	)

	letter_head = company and frappe.db.get_value("Company", company, "default_letter_head")
	content = letter_head and frappe.db.get_value("Letter Head", letter_head, "content")
	if content:
		return '<div class="lh">{0}</div>'.format(
			frappe.render_template(content, {"doc": _letter_head_doc(doc, company)})
		)

	return '<div class="hdr">{0}</div>'.format(frappe.utils.escape_html((company or "").upper()))


def _letter_head_doc(doc, company) -> dict:
	"""What a Letter Head template reads as ``doc``. They are written for sales
	documents, so they look for the company and its address on the document; a
	Meal Checkin has neither, so both come from the employee's company."""
	from frappe.contacts.doctype.address.address import get_company_address

	values = frappe._dict(doc.as_dict() if hasattr(doc, "as_dict") else (doc or {}))
	values.company = company
	if company:
		values.company_address = get_company_address(company).company_address
	return values
