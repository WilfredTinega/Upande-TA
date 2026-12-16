# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""One meal punch. Only an employee ticked Registered for Meals can take a
meal: a punch by anyone else is refused, so the canteen device turns them
away."""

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
		if self.is_new() and self.employee and not is_registered(self.employee):
			frappe.throw(
				_("{0} is not registered for meals.").format(
					frappe.bold(
						frappe.db.get_value("Employee", self.employee, "employee_name") or self.employee
					)
				),
				title=_("Not Registered for Meals"),
			)
