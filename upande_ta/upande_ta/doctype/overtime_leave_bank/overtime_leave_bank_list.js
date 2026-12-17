frappe.listview_settings["Overtime Leave Bank"] = {
	add_fields: ["balance_hours"],
	get_indicator(doc) {
		return doc.balance_hours > 0
			? [__("{0}h carried", [doc.balance_hours]), "blue", "balance_hours,>,0"]
			: [__("Empty"), "gray", "balance_hours,=,0"];
	},
};
