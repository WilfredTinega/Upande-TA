# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt
"""Meal Checkin became submittable; every record saved before that is a draft.

They were all final the moment they were saved, so they are marked submitted
to match, and anything counting submitted checkins keeps their history.
Meal Checkin has no submit logic, so setting docstatus directly is the whole
of a submit.
"""

import frappe


def execute():
	if not frappe.db.table_exists("Meal Checkin"):
		return
	frappe.db.sql("UPDATE `tabMeal Checkin` SET docstatus = 1 WHERE docstatus = 0")
