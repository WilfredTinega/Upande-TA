# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""The meals the canteen serves. Lunch is made on migrate; add a meal here (or
enable one) to start serving and costing it."""

import frappe
from frappe.model.document import Document
from frappe.utils.caching import request_cache


@request_cache
def meal_types() -> list:
	"""Enabled meals, in the order they were added."""
	if not frappe.db.table_exists("Meal Type"):
		return ["Lunch"]
	return frappe.get_all("Meal Type", filters={"disabled": 0}, pluck="name", order_by="creation asc") or [
		"Lunch"
	]


def ensure_meal_types():
	"""Lunch, plus every meal already on a Meal Checkin or Daily Meal Cost
	(disabled), so those records keep a valid link."""
	if not frappe.db.table_exists("Meal Type"):
		return
	used = {"Lunch"}
	for table, column in (("Meal Checkin", "log_type"), ("Daily Meal Cost Item", "meal_type")):
		if frappe.db.table_exists(table):
			used.update(
				frappe.db.sql_list(
					f"SELECT DISTINCT `{column}` FROM `tab{table}` WHERE IFNULL(`{column}`, '') != ''"
				)
			)
	for meal in sorted(used, key=lambda m: m != "Lunch"):
		if not frappe.db.exists("Meal Type", meal):
			frappe.get_doc(
				{"doctype": "Meal Type", "meal_type": meal, "disabled": int(meal != "Lunch")}
			).insert(ignore_permissions=True)


class MealType(Document):
	pass
