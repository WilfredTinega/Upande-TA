// Copyright (c) 2026, Upande and contributors
// For license information, please see license.txt

frappe.ui.form.on("Daily Meal Cost", {
	setup(frm) {
		frm.set_query("custom_farm", () => (frm.doc.company ? { filters: { company: frm.doc.company } } : {}));
	},

	onload(frm) {
		if (frm.is_new() && !(frm.doc.meals || []).length) {
			frappe.db
				.get_list("Meal Type", { filters: { disabled: 0 }, order_by: "creation asc", pluck: "name" })
				.then((meals) => {
					(meals.length ? meals : ["Lunch"]).forEach((meal_type) => frm.add_child("meals", { meal_type }));
					frm.refresh_field("meals");
				});
		}
	},
});

frappe.ui.form.on("Daily Meal Cost Item", {
	cost_per_meal: set_employee_cost,
	subsidy: set_employee_cost,
});

function set_employee_cost(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	frappe.model.set_value(cdt, cdn, "employee_cost", Math.max(flt(row.cost_per_meal) - flt(row.subsidy), 0));
}
