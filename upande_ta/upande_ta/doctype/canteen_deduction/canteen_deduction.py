# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""What one company's (or one unit's) employees ate in one payroll period, and
who pays for it.

Each meal is priced from the Daily Meal Cost served that weekday for the employee's unit
(``canteen_analysis.rate_for``): the contractor is owed the full cost per meal,
the subsidy is the company's, and the rest is the employee's share. On submit
every employee's share becomes an Additional Salary under the chosen deduction
component, so it comes off their payslip; the subsidy is never deducted. The
period is the payroll window from Biometric Setting -> Payroll Dates."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, flt, get_link_to_form, getdate

from upande_ta.upande_ta.api.canteen_analysis import daily_costs, rate_for


def meals_eaten(company, farm, start, end) -> list:
	"""One row per employee, date and meal type eaten in start..end by
	``company``'s employees (only ``farm``'s when given): a second punch for
	the same meal is the same meal."""
	params = {"company": company, "start": start, "end_excl": add_days(end, 1)}
	farm_sql = ""
	unit = "IFNULL(e.custom_farm, '')" if frappe.db.has_column("Employee", "custom_farm") else "''"
	if farm and unit != "''":
		farm_sql = " AND e.custom_farm = %(farm)s"
		params["farm"] = farm
	return frappe.db.sql(
		f"""
		SELECT DISTINCT m.employee, e.employee_name, {unit} AS farm,
			DATE(m.time) AS date, m.log_type AS meal
		FROM `tabMeal Checkin` m JOIN `tabEmployee` e ON e.name = m.employee
		WHERE m.docstatus < 2 AND m.time >= %(start)s AND m.time < %(end_excl)s
			AND e.company = %(company)s {farm_sql}
		ORDER BY e.employee_name, m.employee
		""",
		params,
		as_dict=True,
	)


def share_of(rate) -> tuple:
	"""(meal cost, subsidy, employee share) of one priced meal. The employee's
	share is the Cost to Employee entered, else the cost less the subsidy."""
	cost = flt(rate.get("cost"))
	subsidy = flt(rate.get("subsidy"))
	share = flt(rate.get("employee_cost")) if rate.get("employee_cost") else max(cost - subsidy, 0.0)
	return cost, subsidy, share


class CanteenDeduction(Document):
	def validate(self):
		self.set_period()
		self.validate_no_overlap()
		self.set_totals()

	def set_period(self):
		from upande_ta.upande_ta.doctype.biometric_setting.biometric_setting import payroll_window_for

		if not (self.company and self.from_date):
			return
		self.from_date, self.to_date = payroll_window_for(self.company, getdate(self.from_date))
		self.payroll_date = self.to_date

	def validate_no_overlap(self):
		"""One deduction per company and unit per payroll period, so a meal is
		never deducted twice."""
		other = frappe.db.get_value(
			"Canteen Deduction",
			{
				"company": self.company,
				"custom_farm": self.custom_farm or ("is", "not set"),
				"docstatus": ("<", 2),
				"from_date": ("<=", self.to_date),
				"to_date": (">=", self.from_date),
				"name": ("!=", self.name),
			},
		)
		if not other and self.custom_farm:
			# a deduction for the whole company already covers this unit
			other = frappe.db.get_value(
				"Canteen Deduction",
				{
					"company": self.company,
					"custom_farm": ("is", "not set"),
					"docstatus": ("<", 2),
					"from_date": ("<=", self.to_date),
					"to_date": (">=", self.from_date),
					"name": ("!=", self.name),
				},
			)
		if other:
			frappe.throw(
				_("{0} already deducts the meals of {1} to {2}.").format(
					get_link_to_form("Canteen Deduction", other),
					frappe.format(self.from_date, "Date"),
					frappe.format(self.to_date, "Date"),
				),
				frappe.DuplicateEntryError,
			)

	@frappe.whitelist()
	def get_meals(self):
		self.set_period()
		if not (self.company and self.from_date and self.to_date):
			frappe.throw(_("Pick the Company and a date in the payroll period."))
		costs = daily_costs(self.from_date, self.to_date)
		rows = {}
		for meal in meals_eaten(self.company, self.custom_farm, self.from_date, self.to_date):
			row = rows.setdefault(
				meal.employee,
				frappe._dict(
					employee=meal.employee,
					employee_name=meal.employee_name,
					meals=0,
					meal_cost=0.0,
					subsidy=0.0,
					employee_share=0.0,
					unpriced_meals=0,
				),
			)
			row.meals += 1
			rate = rate_for(costs, meal.date, self.company, meal.meal, meal.farm)
			if not rate:
				row.unpriced_meals += 1
				continue
			cost, subsidy, share = share_of(rate)
			row.meal_cost += cost
			row.subsidy += subsidy
			row.employee_share += share
		self.set("employees", [])
		for row in rows.values():
			self.append("employees", row)
		self.set_totals()

	def set_totals(self):
		rows = self.employees or []
		self.total_meals = sum(row.meals or 0 for row in rows)
		self.unpriced_meals = sum(row.unpriced_meals or 0 for row in rows)
		self.contractor_amount = sum(flt(row.meal_cost) for row in rows)
		self.total_subsidy = sum(flt(row.subsidy) for row in rows)
		self.total_employee_share = sum(flt(row.employee_share) for row in rows)

	def before_submit(self):
		if not self.employees:
			frappe.throw(_("Get the meals first."))
		if self.unpriced_meals:
			frappe.throw(
				_(
					"{0} meals have no Daily Meal Cost served on their day. Tick the days in When Served, then Get Meals again."
				).format(self.unpriced_meals)
			)
		if frappe.db.get_value("Salary Component", self.salary_component, "type") != "Deduction":
			frappe.throw(_("{0} is not a Deduction component.").format(frappe.bold(self.salary_component)))
		charged = [row.employee for row in self.employees if flt(row.employee_share) > 0]
		with_structure = (
			set(
				frappe.get_all(
					"Salary Structure Assignment",
					filters={
						"employee": ["in", charged],
						"docstatus": 1,
						"from_date": ["<=", self.payroll_date],
					},
					pluck="employee",
				)
			)
			if charged
			else set()
		)
		missing = [
			row.employee_name or row.employee
			for row in self.employees
			if row.employee in set(charged) - with_structure
		]
		if missing:
			frappe.throw(
				_(
					"No Salary Structure is assigned to {0}, so nothing can be deducted from their pay."
				).format(", ".join(frappe.bold(name) for name in missing[:20]))
			)

	def on_submit(self):
		currency = frappe.get_cached_value("Company", self.company, "default_currency")
		for row in self.employees:
			if flt(row.employee_share) <= 0:
				continue
			salary = frappe.get_doc(
				{
					"doctype": "Additional Salary",
					"employee": row.employee,
					"company": self.company,
					"currency": currency,
					"salary_component": self.salary_component,
					"amount": flt(row.employee_share),
					"payroll_date": self.payroll_date,
					"overwrite_salary_structure_amount": 0,
					"ref_doctype": self.doctype,
					"ref_docname": self.name,
				}
			)
			salary.insert(ignore_permissions=True)
			salary.submit()
			row.db_set("additional_salary", salary.name)

	def on_cancel(self):
		"""Cancel the Additional Salaries this made. One already in a submitted
		Salary Slip refuses, and so does this cancel."""
		for name in frappe.get_all(
			"Additional Salary",
			filters={"ref_doctype": self.doctype, "ref_docname": self.name, "docstatus": 1},
			pluck="name",
		):
			frappe.get_doc("Additional Salary", name).cancel()
