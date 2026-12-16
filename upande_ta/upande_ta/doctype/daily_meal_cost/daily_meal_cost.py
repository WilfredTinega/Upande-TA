# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt
"""The standard meals and what they cost, per company and unit, and the days
of the week they are served. Each row is one meal: its menu, the cost per meal
the contractor charges, the company's subsidy and what the employee pays. The
Canteen Analysis prices a meal eaten on a date from the entry served on that
weekday (the employee's unit first, then their company's, else the one for
every company); when the menu changes, edit the entry or its days."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def served_days(entry) -> list:
	"""The weekday numbers (Monday 0) `entry` is served on."""
	return [i for i, day in enumerate(WEEKDAYS) if entry.get(day)]


def duplicate_meal_types(rows):
	"""Meal types that appear on more than one row."""
	seen, dupes = set(), []
	for row in rows:
		meal = row.get("meal_type")
		if meal in seen and meal not in dupes:
			dupes.append(meal)
		seen.add(meal)
	return dupes


def served_on(entry) -> str:
	"""e.g. "Mon, Wed, Fri"."""
	return ", ".join(_(day.title()[:3]) for day in WEEKDAYS if entry.get(day))


def title_for(entry, rows):
	"""e.g. "Mon, Wed · Lunch: Rice & Beans" (the lunch row, else the first)."""
	row = next((r for r in rows if r.get("meal_type") == "Lunch"), None) or (rows[0] if rows else None)
	parts = [served_on(entry)] if served_on(entry) else []
	if row:
		parts.append((row.get("meal_type") or "") + (": " + row.get("menu") if row.get("menu") else ""))
	return " · ".join(parts)


class DailyMealCost(Document):
	def validate(self):
		if self.custom_farm and not self.company:
			self.company = frappe.get_cached_value("Farm", self.custom_farm, "company")
		dupes = duplicate_meal_types(self.meals)
		if dupes:
			frappe.throw(_("Only one row per meal: {0} is entered more than once.").format(", ".join(dupes)))
		for row in self.meals:
			if flt(row.subsidy) > flt(row.cost_per_meal):
				frappe.throw(_("Row {0}: the subsidy cannot be more than the cost per meal.").format(row.idx))
			if not flt(row.employee_cost):
				row.employee_cost = flt(row.cost_per_meal) - flt(row.subsidy)
		self.validate_one_menu_a_day()
		self.served_on = served_on(self)
		self.title = title_for(self, self.meals)

	def validate_one_menu_a_day(self):
		"""One entry per meal, company, unit and weekday, so a meal has one price."""
		if self.disabled:
			return
		mine = set(served_days(self))
		meals = {row.meal_type for row in self.meals}
		if not (mine and meals):
			return
		for other in frappe.get_all(
			"Daily Meal Cost",
			filters={
				"company": self.company or ("is", "not set"),
				"custom_farm": self.custom_farm or ("is", "not set"),
				"disabled": 0,
				"name": ("!=", self.name),
			},
			fields=["name", *WEEKDAYS],
		):
			days = mine & set(served_days(other))
			if not days:
				continue
			clash = meals & set(
				frappe.get_all("Daily Meal Cost Item", filters={"parent": other.name}, pluck="meal_type")
			)
			if clash:
				frappe.throw(
					_("{0} already sets the {1} for {2}.").format(
						frappe.get_desk_link("Daily Meal Cost", other.name),
						", ".join(sorted(clash)).lower(),
						", ".join(_(WEEKDAYS[i].title()) for i in sorted(days)),
					),
					frappe.DuplicateEntryError,
				)
