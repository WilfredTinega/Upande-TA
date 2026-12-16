# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""Meal Checkin now takes only employees ticked Registered for Meals. Everyone
who took a meal in the last 60 days is ticked, so the canteen keeps serving
them the day this arrives."""

import frappe
from frappe.utils import add_days, nowdate

from upande_ta.upande_ta.doctype.meal_checkin.meal_checkin import (
	REGISTERED_FIELD,
	ensure_meal_registration_field,
)


def execute():
	if not frappe.db.table_exists("Meal Checkin"):
		return
	ensure_meal_registration_field()
	frappe.db.sql(
		f"""
		UPDATE `tabEmployee` SET `{REGISTERED_FIELD}` = 1
		WHERE name IN (
			SELECT employee FROM (
				SELECT DISTINCT employee FROM `tabMeal Checkin`
				WHERE IFNULL(employee, '') != '' AND time >= %(since)s
			) AS recent
		)
		""",
		{"since": add_days(nowdate(), -60)},
	)
