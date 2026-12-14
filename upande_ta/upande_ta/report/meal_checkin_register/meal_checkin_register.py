# Copyright (c) 2026, Upande LTD and contributors
# For license information, please see license.txt

"""Meal Checkin Register: the meals served in a period, one row per checkin or
one per employee, with what each is charged.

Only submitted checkins count; a cancelled one was never a meal. A meal ticked
Not Chargeable is listed but charged nothing. The price is the Daily Meal Cost
for that exact day and meal — the company's own record, else the one with no
company — the same rule Canteen Analysis prices by. A meal with no price that
day is shown as unpriced rather than as free.
"""

import frappe
from frappe import _
from frappe.utils import flt, getdate

from upande_ta.upande_ta.api.canteen_analysis import daily_costs, rate_for

MEALS = ("Breakfast", "Lunch", "Supper")
FARM_FIELD = "custom_farm"

DETAIL = "Checkins"
SUMMARY = "Employee Summary"


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not (filters.company and filters.from_date and filters.to_date):
		return [], []
	if getdate(filters.from_date) > getdate(filters.to_date):
		frappe.throw(_("From Date cannot be after To Date."))

	has_farm = frappe.get_meta("Employee").has_field(FARM_FIELD)
	checkins = get_checkins(filters, has_farm)
	price(checkins, filters)

	if filters.view == SUMMARY:
		return summary_columns(has_farm), summarise(checkins, has_farm)
	return detail_columns(has_farm), detail_rows(checkins)


def get_checkins(filters, has_farm):
	conditions = [
		"m.docstatus = 1",
		"e.company = %(company)s",
		"m.time >= %(from_date)s",
		"m.time < DATE_ADD(%(to_date)s, INTERVAL 1 DAY)",
	]
	if filters.employee:
		conditions.append("m.employee = %(employee)s")
	if filters.department:
		conditions.append("e.department = %(department)s")
	if filters.meal:
		conditions.append("m.log_type = %(meal)s")
	if filters.charge_status == "Chargeable":
		conditions.append("m.not_chargeable = 0")
	elif filters.charge_status == "Not Chargeable":
		conditions.append("m.not_chargeable = 1")
	if filters.farm and has_farm:
		conditions.append(f"e.{FARM_FIELD} = %(farm)s")

	farm = f", e.{FARM_FIELD} AS farm" if has_farm else ""
	return frappe.db.sql(
		f"""
		SELECT m.name, m.time, DATE(m.time) AS date, m.log_type AS meal,
			m.employee, e.employee_name, m.payroll_number, e.department{farm},
			m.not_chargeable, m.not_chargeable_reason
		FROM `tabMeal Checkin` m
		JOIN `tabEmployee` e ON e.name = m.employee
		WHERE {" AND ".join(conditions)}
		ORDER BY m.time, e.employee_name
		""",
		filters,
		as_dict=True,
	)


def price(checkins, filters):
	"""Stamp each checkin with its rate (None when unpriced) and the amount
	charged for it."""
	costs = daily_costs(filters.from_date, filters.to_date)
	for row in checkins:
		cost = rate_for(costs, row.date, filters.company, row.meal)
		row.rate = cost["cost"] if cost else None
		row.amount = 0.0 if (row.not_chargeable or row.rate is None) else flt(row.rate)


# ── Checkins ────────────────────────────────────────────────────────────────


def detail_columns(has_farm):
	columns = [
		{"label": _("Checkin"), "fieldname": "name", "fieldtype": "Link", "options": "Meal Checkin", "width": 130},
		{"label": _("Date"), "fieldname": "date", "fieldtype": "Date", "width": 100},
		{"label": _("Time"), "fieldname": "time", "fieldtype": "Datetime", "width": 160},
		{"label": _("Meal"), "fieldname": "meal", "fieldtype": "Data", "width": 90},
		{"label": _("Employee"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 130},
		{"label": _("Employee Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 180},
		{"label": _("Payroll Number"), "fieldname": "payroll_number", "fieldtype": "Data", "width": 120},
		{"label": _("Department"), "fieldname": "department", "fieldtype": "Link", "options": "Department", "width": 150},
	]
	if has_farm:
		columns.append({"label": _("Farm"), "fieldname": "farm", "fieldtype": "Data", "width": 120})
	columns += [
		{"label": _("Not Chargeable"), "fieldname": "not_chargeable", "fieldtype": "Check", "width": 110},
		{"label": _("Not Chargeable Reason"), "fieldname": "not_chargeable_reason", "fieldtype": "Data", "width": 200},
		{"label": _("Rate"), "fieldname": "rate", "fieldtype": "Currency", "width": 100},
		{"label": _("Amount"), "fieldname": "amount", "fieldtype": "Currency", "width": 110},
	]
	return columns


def detail_rows(checkins):
	if not checkins:
		return []
	# Not Chargeable is a tick here, so the total would read as a tick, not a
	# count; Employee Summary carries the count.
	total = {"name": _("Total"), "bold": 1, "amount": sum(row.amount for row in checkins)}
	return [*checkins, total]


# ── Employee Summary ────────────────────────────────────────────────────────


def summary_columns(has_farm):
	columns = [
		{"label": _("Employee"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 130},
		{"label": _("Employee Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 180},
		{"label": _("Payroll Number"), "fieldname": "payroll_number", "fieldtype": "Data", "width": 120},
		{"label": _("Department"), "fieldname": "department", "fieldtype": "Link", "options": "Department", "width": 150},
	]
	if has_farm:
		columns.append({"label": _("Farm"), "fieldname": "farm", "fieldtype": "Data", "width": 120})
	columns += [
		{"label": _(meal), "fieldname": meal.lower(), "fieldtype": "Int", "width": 90} for meal in MEALS
	]
	columns += [
		{"label": _("Total Meals"), "fieldname": "total_meals", "fieldtype": "Int", "width": 100},
		{"label": _("Not Chargeable"), "fieldname": "not_chargeable", "fieldtype": "Int", "width": 110},
		{"label": _("Unpriced"), "fieldname": "unpriced", "fieldtype": "Int", "width": 90},
		{"label": _("Chargeable"), "fieldname": "chargeable", "fieldtype": "Int", "width": 100},
		{"label": _("Amount"), "fieldname": "amount", "fieldtype": "Currency", "width": 120},
	]
	return columns


def summarise(checkins, has_farm):
	counts = ("total_meals", "not_chargeable", "unpriced", "chargeable", *(m.lower() for m in MEALS))
	by_employee = {}
	for row in checkins:
		emp = by_employee.get(row.employee)
		if not emp:
			emp = by_employee[row.employee] = frappe._dict(
				employee=row.employee,
				employee_name=row.employee_name,
				payroll_number=row.payroll_number,
				department=row.department,
				farm=row.get("farm") if has_farm else None,
				amount=0.0,
				**{key: 0 for key in counts},
			)
		emp.total_meals += 1
		if row.meal in MEALS:
			emp[row.meal.lower()] += 1
		if row.not_chargeable:
			emp.not_chargeable += 1
		elif row.rate is None:
			emp.unpriced += 1
		else:
			emp.chargeable += 1
			emp.amount += row.amount

	rows = sorted(by_employee.values(), key=lambda r: (r.employee_name or "", r.employee))
	if not rows:
		return []
	total = {"employee": _("Total"), "bold": 1, "amount": sum(r.amount for r in rows)}
	for key in counts:
		total[key] = sum(r[key] for r in rows)
	return [*rows, total]
