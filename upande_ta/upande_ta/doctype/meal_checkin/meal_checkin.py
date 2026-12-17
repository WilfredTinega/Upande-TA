# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""One meal punch. A punch by an employee not ticked Registered for Meals is
still saved and served, marked Not Registered, so the Canteen Analysis shows
who is eating without being registered."""

import frappe
from frappe import _
from frappe.model.document import Document

#: The Employee check that lets someone take meals.
REGISTERED_FIELD = "custom_registered_for_meals"


def ensure_meal_registration_field():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	meta = frappe.get_meta("Employee")
	after = next(
		(f for f in ("first_aid_certified_until", "is_first_aider") if meta.has_field(f)),
		"attendance_device_id",
	)
	create_custom_fields(
		{
			"Employee": [
				{
					"fieldname": REGISTERED_FIELD,
					"label": "Registered for Meals",
					"fieldtype": "Check",
					"default": "0",
					"insert_after": after,
				}
			]
		},
		update=True,
	)


def is_registered(employee) -> bool:
	if not frappe.db.has_column("Employee", REGISTERED_FIELD):
		return True
	return bool(frappe.db.get_value("Employee", employee, REGISTERED_FIELD))


class MealCheckin(Document):
	def validate(self):
		if self.is_new() and self.employee:
			self.not_registered = 0 if is_registered(self.employee) else 1
