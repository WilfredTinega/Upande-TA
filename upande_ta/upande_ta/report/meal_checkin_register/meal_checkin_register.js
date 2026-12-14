// Copyright (c) 2026, Upande LTD and contributors
// For license information, please see license.txt

frappe.query_reports["Meal Checkin Register"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.month_start(),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "view",
			label: __("View"),
			fieldtype: "Select",
			options: "Checkins\nEmployee Summary",
			default: "Checkins",
		},
		{
			fieldname: "meal",
			label: __("Meal"),
			fieldtype: "Select",
			options: "\nBreakfast\nLunch\nSupper",
		},
		{
			fieldname: "charge_status",
			label: __("Charge Status"),
			fieldtype: "Select",
			options: "\nChargeable\nNot Chargeable",
		},
		{
			fieldname: "farm",
			label: __("Farm"),
			fieldtype: "Select",
			options: "",
			hidden: 1,
		},
		{
			fieldname: "department",
			label: __("Department"),
			fieldtype: "Link",
			options: "Department",
			get_query: () => ({
				filters: { company: frappe.query_report.get_filter_value("company") },
			}),
		},
		{
			fieldname: "employee",
			label: __("Employee"),
			fieldtype: "Link",
			options: "Employee",
			get_query: () => ({
				filters: { company: frappe.query_report.get_filter_value("company") },
			}),
		},
	],

	/** The Farm filter lists the farms on this company's employees, and only on
	 * sites whose employees have a farm. */
	onload(report) {
		frappe
			.call({
				method: "upande_ta.upande_ta.doctype.bulk_week_off.bulk_week_off.get_farms",
				args: { company: report.get_filter_value("company") || null },
			})
			.then((r) => {
				const farms = r && r.message;
				if (!Array.isArray(farms)) return;
				const filter = report.get_filter("farm");
				filter.df.options = [""].concat(farms);
				filter.df.hidden = 0;
				filter.refresh();
			});
	},

	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (data && data.bold) value = `<b>${value}</b>`;
		return value;
	},
};
