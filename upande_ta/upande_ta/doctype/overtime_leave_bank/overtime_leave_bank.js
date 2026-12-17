// Copyright (c) 2026, Upande LTD and contributors
// For license information, please see license.txt

// Every movement is written by Bulk Overtime or a Compensatory Leave Request,
// so the form only shows the balance and history.
frappe.ui.form.on("Overtime Leave Bank", {
	refresh(frm) {
		frm.disable_save();
		frm.set_df_property("entries", "cannot_add_rows", 1);
		frm.set_df_property("entries", "cannot_delete_rows", 1);
		if (frm.is_new()) return;

		frm.dashboard.set_headline(
			__("{0}h carried forward; {1}h more raises the next Compensatory Leave Request.", [
				format_number(frm.doc.balance_hours, null, 2),
				format_number(frm.doc.hours_to_next_day, null, 2),
			])
		);
		frm.add_custom_button(__("Compensatory Leave Requests"), () =>
			frappe.set_route("List", "Compensatory Leave Request", {
				custom_overtime_leave_bank: frm.doc.name,
			})
		);
		if (!frm.doc.hours_to_next_day) {
			// a rejected request hands its hours back; this raises them again
			frm.add_custom_button(__("Request Leave"), () =>
				frm.call("request_leave").then((r) => {
					if (r.message) frappe.set_route("Form", "Compensatory Leave Request", r.message);
				})
			);
		}
	},
});
