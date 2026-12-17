# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

import unittest

import frappe

from upande_ta.upande_ta.doctype.canteen_deduction.canteen_deduction import share_of
from upande_ta.upande_ta.doctype.meal_checkin.meal_checkin import (
	REGISTERED_FIELD,
	ensure_meal_registration_field,
)

IGNORE_TEST_RECORD_DEPENDENCIES = ["Company", "Employee", "Farm", "Salary Component", "User"]

COMPONENT = "_Test Canteen Lunch"


class TestShareOfAMeal(unittest.TestCase):
	def test_the_cost_to_the_employee_when_entered(self):
		self.assertEqual(share_of({"cost": 100, "subsidy": 70, "employee_cost": 30}), (100, 70, 30))

	def test_else_the_cost_less_the_subsidy(self):
		self.assertEqual(share_of({"cost": 100, "subsidy": 60, "employee_cost": 0}), (100, 60, 40))
		self.assertEqual(share_of({"cost": 100, "subsidy": 0, "employee_cost": 0}), (100, 0, 100))


class TestCanteenDeduction(unittest.TestCase):
	def setUp(self):
		ensure_meal_registration_field()
		row = frappe.db.sql(
			"""
			SELECT e.name, e.company FROM `tabEmployee` e
			JOIN `tabSalary Structure Assignment` a ON a.employee = e.name AND a.docstatus = 1
			WHERE e.status = 'Active' AND (e.relieving_date IS NULL OR e.relieving_date > '2031-12-31')
			LIMIT 1
			""",
			as_dict=True,
		)
		if not row:
			self.skipTest("no active Employee with a Salary Structure")
		self.employee, self.company = row[0].name, row[0].company
		frappe.db.set_value("Employee", self.employee, REGISTERED_FIELD, 1)
		if frappe.db.has_column("Employee", "custom_farm"):
			frappe.db.set_value("Employee", self.employee, "custom_farm", None)
		if not frappe.db.exists("Salary Component", COMPONENT):
			frappe.get_doc(
				{"doctype": "Salary Component", "salary_component": COMPONENT, "type": "Deduction"}
			).insert(ignore_permissions=True)
		# 2031-02-10 is a Monday, 2031-02-11 a Tuesday
		for name, cost, day in (("_Test Pilau", 100, "monday"), ("_Test Githeri", 80, "tuesday")):
			frappe.get_doc(
				{
					"doctype": "Daily Meal Cost",
					"company": self.company,
					day: 1,
					"meals": [{"meal_type": "Lunch", "menu": name, "cost_per_meal": cost, "subsidy": 70}],
				}
			).insert(ignore_permissions=True)
		for time in ("2031-02-10 12:30:00", "2031-02-10 12:31:00", "2031-02-11 12:30:00"):
			frappe.get_doc(
				{"doctype": "Meal Checkin", "employee": self.employee, "log_type": "Lunch", "time": time}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def make(self):
		doc = frappe.get_doc(
			{
				"doctype": "Canteen Deduction",
				"company": self.company,
				"salary_component": COMPONENT,
				"from_date": "2031-02-10",
			}
		)
		doc.get_meals()
		return doc

	def test_the_period_is_the_payroll_window(self):
		from upande_ta.upande_ta.doctype.biometric_setting.biometric_setting import payroll_window_for

		doc = self.make()
		start, end = payroll_window_for(self.company, frappe.utils.getdate("2031-02-10"))
		self.assertEqual((doc.from_date, doc.to_date, doc.payroll_date), (start, end, end))

	def test_the_employee_pays_the_share_and_the_company_the_subsidy(self):
		doc = self.make()
		row = next(r for r in doc.employees if r.employee == self.employee)
		self.assertEqual((row.meals, row.meal_cost, row.subsidy, row.employee_share), (2, 180, 140, 40))

		doc.insert(ignore_permissions=True)
		doc.submit()
		salary = frappe.get_doc(
			"Additional Salary", doc.get("employees", {"employee": self.employee})[0].additional_salary
		)
		self.assertEqual(
			(salary.amount, salary.salary_component, salary.ref_docname, salary.docstatus),
			(40, COMPONENT, doc.name, 1),
		)

		doc.cancel()
		self.assertEqual(frappe.db.get_value("Additional Salary", salary.name, "docstatus"), 2)

	def test_a_period_is_deducted_once(self):
		self.make().insert(ignore_permissions=True)
		with self.assertRaises(frappe.DuplicateEntryError):
			self.make().insert(ignore_permissions=True)
