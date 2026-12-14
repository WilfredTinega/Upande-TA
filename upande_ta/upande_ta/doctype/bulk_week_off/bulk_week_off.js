// Copyright (c) 2026, Upande LTD and contributors
// For license information, please see license.txt

// Picking employees works the way HRMS's Shift Assignment Tool does: Quick
// Filters, the standard Advanced Filters bar on any Employee field, and a
// table of the matching staff to tick. Only the ticked ones are added to the
// Employees table, and adding never clears what is already there.

const QUICK_FILTERS = ["farm", "branch", "department", "designation", "grade", "employment_type"];

frappe.ui.form.on("Bulk Week Off", {
    setup: function (frm) {
        frm.set_query("department", function () {
            if (frm.doc.company) {
                return { filters: { company: frm.doc.company } };
            }
        });
        frm.set_query("holiday_list", function () {
            return {};
        });

        hrms.setup_employee_filter_group(frm);

        frm._get_employees_debounced = frappe.utils.debounce(function () {
            frm.events.get_employees(frm);
        }, 400);
    },

    refresh: function (frm) {
        frm.events.load_farms(frm);
        if (frm.doc.docstatus === 0) frm.events.get_employees(frm);
    },

    /** Fill the Farm filter with the farms set on this company's employees;
     * hide it on sites whose employees have no farm. */
    load_farms: function (frm) {
        frappe.call({
            method: "upande_ta.upande_ta.doctype.bulk_week_off.bulk_week_off.get_farms",
            args: { company: frm.doc.company || null },
        }).then(function (r) {
            var farms = r && r.message;
            frm._has_farm = Array.isArray(farms);
            // a Select with no fixed options: the farms come from the employees
            frm.set_df_property("farm", "options", [""].concat(frm._has_farm ? farms : []));
            frm.toggle_display("farm", frm._has_farm);
        });
    },

    /** Before submitting, show what the new assignments would replace, which
     * later ones take over again, and which days would be left with no week
     * off; submitting goes ahead only if the user says so. */
    before_submit: function (frm) {
        // the form reads frappe.validated after this resolves; a rejection
        // would leave its Submit button stuck, so a "no" resolves too
        var stop = function (resolve) {
            frappe.validated = false;
            resolve();
        };
        return new Promise(function (resolve) {
            frm.call({ method: "preview_overlaps", doc: frm.doc }).then(function (r) {
                var result = (r && r.message) || {};
                if (!(result.employees || []).length) {
                    resolve();
                    return;
                }
                upande_ta.holiday_overlap
                    .confirm(result, __("Submit and put {0} employee(s) on the new week off?", [
                        (frm.doc.employees || []).length,
                    ]))
                    .then(resolve, function () {
                        stop(resolve);
                    });
            }, function () {
                stop(resolve);
            });
        });
    },

    company: function (frm) {
        // a farm, a branch and a department all belong to one company
        QUICK_FILTERS.forEach(function (field) {
            frm.set_value(field, "");
        });
        frm.events.load_farms(frm);
        frm._get_employees_debounced();
    },

    clear_filters: function (frm) {
        QUICK_FILTERS.forEach(function (field) {
            frm.set_value(field, "");
        });
        if (frm.filter_list) frm.filter_list.clear_filters();
        frm.advanced_filters = [];
        frm._get_employees_debounced();
    },

    holiday_list: function (frm) {
        if (frm.doc.holiday_list) {
            frappe.db.get_value("Holiday List", frm.doc.holiday_list, ["from_date", "to_date"])
                .then(function (r) {
                    if (r && r.message) {
                        frm.set_value("holiday_list_start", r.message.from_date);
                        frm.set_value("holiday_list_end", r.message.to_date);
                        if (!frm.doc.from_date) {
                            frm.set_value("from_date", r.message.from_date);
                        }
                    }
                });
        } else {
            frm.set_value("holiday_list_start", "");
            frm.set_value("holiday_list_end", "");
            frm.set_value("from_date", "");
        }
        (frm.doc.employees || []).forEach(function (row) {
            frappe.model.set_value(row.doctype, row.name, "assigned_off_day", frm.doc.holiday_list);
        });
    },

    /** The Select Employees table: everyone matching the filters who is not
     * already in the Employees table. Called by every filter, and by the
     * Advanced Filters bar through hrms.setup_employee_filter_group. */
    get_employees: function (frm) {
        if (frm.doc.docstatus !== 0) return;
        if (!frm.doc.company) {
            frm.events.render_employees(frm, [], __("Pick a Company to list its employees."));
            return;
        }

        frm.call({
            method: "get_employees",
            doc: frm.doc,
            args: { advanced_filters: frm.advanced_filters || [] },
        }).then(function (r) {
            var added = {};
            (frm.doc.employees || []).forEach(function (row) {
                added[row.employee] = true;
            });
            var employees = ((r && r.message) || []).filter(function (emp) {
                return !added[emp.employee];
            });
            frm.events.render_employees(
                frm,
                employees,
                __("No more active employees match these filters.")
            );
        });
    },

    render_employees: function (frm, employees, no_data_message) {
        var columns = [
            { name: "employee", content: __("Employee"), width: 130 },
            { name: "employee_name", content: __("Employee Name"), width: 200 },
        ];
        // get_employees sends the farm only on sites whose employees have one
        var has_farm = frappe.meta.has_field("Employee", "custom_farm");
        if (has_farm) columns.push({ name: "custom_farm", content: __("Farm"), width: 140 });
        columns.push(
            { name: "department", content: __("Department"), width: 170 },
            { name: "designation", content: __("Designation"), width: 160 },
            { name: "current_holiday_list", content: __("Current Off Day"), width: 200 }
        );
        columns = columns.map(function (column) {
            return Object.assign({ id: column.name, editable: false, focusable: false, dropdown: false, align: "left" }, column);
        });

        hrms.render_employees_datatable(frm, columns, employees, no_data_message);
        frm.set_df_property(
            "select_employees_section",
            "label",
            employees.length
                ? __("Select Employees ({0})", [employees.length])
                : __("Select Employees")
        );
    },

    add_selected_employees: function (frm) {
        var table = frm.employees_datatable;
        var rows = (table && table.datamanager.data) || [];
        var checked = (table && table.rowmanager.getCheckedRows()) || [];
        var selected = checked
            .map(function (index) {
                return rows[index];
            })
            .filter(Boolean);

        if (!selected.length) {
            frappe.msgprint({
                title: __("No Employees Selected"),
                indicator: "orange",
                message: __("Tick the employees to add in the Select Employees table."),
            });
            return;
        }

        var added = {};
        (frm.doc.employees || []).forEach(function (row) {
            added[row.employee] = true;
        });
        var count = 0;
        selected.forEach(function (emp) {
            if (added[emp.employee]) return;
            var row = frm.add_child("employees");
            row.employee = emp.employee;
            row.employee_name = emp.employee_name;
            row.department = emp.department;
            row.designation = emp.designation;
            row.current_holiday_list = emp.current_holiday_list;
            row.assigned_off_day = frm.doc.holiday_list;
            added[emp.employee] = true;
            count++;
        });
        frm.refresh_field("employees");
        frm.dirty();

        frappe.show_alert({ message: __("{0} employee(s) added.", [count]), indicator: "green" });
        // the added staff leave the Select Employees table
        frm.events.get_employees(frm);
    },
});

// Every Quick Filter reloads the Select Employees table. The reload is
// debounced, so emptying them all at once (Company, Clear Filters) loads once.
QUICK_FILTERS.forEach(function (field) {
    frappe.ui.form.on("Bulk Week Off", field, function (frm) {
        if (frm._get_employees_debounced) frm._get_employees_debounced();
    });
});

// Removing a row puts that employee back in the Select Employees table.
frappe.ui.form.on("Bulk Week Off Detail", {
    employees_remove: function (frm) {
        if (frm._get_employees_debounced) frm._get_employees_debounced();
    },
});
