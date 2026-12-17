// Copyright (c) 2026, Upande LTD and contributors
// For license information, please see license.txt

frappe.ui.form.on("Canteen Deduction", {
	setup(frm) {
		frm.set_query("salary_component", () => ({ filters: { type: "Deduction" } }));
		frm.set_query("custom_farm", () =>
			frm.doc.company ? { filters: { company: frm.doc.company } } : {},
		);
	},

	onload(frm) {
		if (frm.is_new() && !frm.doc.from_date) frm.set_value("from_date", frappe.datetime.get_today());
	},

	get_meals(frm) {
		frm.call({ method: "get_meals", doc: frm.doc, freeze: true }).then(() => frm.dirty());
	},
});
