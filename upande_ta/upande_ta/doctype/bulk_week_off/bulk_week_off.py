# Copyright (c) 2026, Upande LTD and contributors

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, getdate


def create_linked_holiday_list_assignment(
    employee, current_holiday_list, new_holiday_list, from_date
):
    """Create and submit a Holiday List Assignment putting ``employee`` on
    ``new_holiday_list`` effective ``from_date``.

    A Holiday List Assignment is HRMS' date-effective record of which Holiday
    List an employee uses on a given date. The Monthly Attendance Sheet resolves
    weekly offs per date from these assignments, so creating one from the
    transfer date is what makes the new weekly off show up going forward while
    the previous one stays visible for earlier dates (the "change log").

    We also backfill a prior assignment for ``current_holiday_list`` when the
    employee has none covering the day before ``from_date`` — otherwise the
    resolver would fall back to the company/default list for pre-transfer dates
    and the old weekly off would not render.

    Returns the new (forward) Holiday List Assignment name, or None on failure
    (which is logged, not raised — a missing HLA must not fail the transfer).
    """
    from hrms.hr.doctype.holiday_list_assignment.holiday_list_assignment import (
        DuplicateAssignment,
    )
    from hrms.utils.holiday_list import get_assigned_holiday_list

    if not (employee and new_holiday_list):
        return None

    from_date = getdate(from_date)

    if current_holiday_list and current_holiday_list != new_holiday_list:
        try:
            existing = get_assigned_holiday_list(
                employee, as_on=add_days(from_date, -1)
            )
            if existing != current_holiday_list:
                cur_start = getdate(
                    frappe.db.get_value(
                        "Holiday List", current_holiday_list, "from_date"
                    )
                )
                if cur_start and cur_start < from_date:
                    prior = frappe.get_doc({
                        "doctype": "Holiday List Assignment",
                        "applicable_for": "Employee",
                        "assigned_to": employee,
                        "holiday_list": current_holiday_list,
                        "from_date": cur_start,
                    })
                    prior.insert(ignore_permissions=True)
                    prior.submit()
        except DuplicateAssignment:
            frappe.clear_last_message()
        except Exception:
            frappe.log_error(
                title="Bulk Week Off: prior Holiday List Assignment backfill failed",
                message=frappe.get_traceback(),
            )

    try:
        hla = frappe.get_doc({
            "doctype": "Holiday List Assignment",
            "applicable_for": "Employee",
            "assigned_to": employee,
            "holiday_list": new_holiday_list,
            "from_date": from_date,
        })
        hla.insert(ignore_permissions=True)
        hla.submit()
        return hla.name
    except DuplicateAssignment:
        frappe.clear_last_message()
        return frappe.db.exists(
            "Holiday List Assignment",
            {
                "assigned_to": employee,
                "from_date": from_date,
                "docstatus": 1,
            },
        )
    except Exception:
        frappe.log_error(
            title="Bulk Week Off: Holiday List Assignment creation failed",
            message=frappe.get_traceback(),
        )
        return None


FARM_FIELD = "custom_farm"

#: Employee fields the Quick Filters section filters on, each by its own name.
QUICK_FILTERS = ("branch", "department", "designation", "grade", "employment_type")


def employee_has_farm():
    """Sites that track an employee's farm carry it as Employee.custom_farm;
    on others the Farm filter is hidden and ignored."""
    return frappe.get_meta("Employee").has_field(FARM_FIELD)


@frappe.whitelist()
def get_farms(company=None):
    """The farms set on active employees (of ``company`` when given), for the
    Farm filter. None when employees have no farm field."""
    if not employee_has_farm():
        return None
    filters = {"status": "Active", FARM_FIELD: ["is", "set"]}
    if company:
        filters["company"] = company
    return sorted(set(frappe.get_all("Employee", filters=filters, pluck=FARM_FIELD)))


class BulkWeekOff(Document):

    def validate(self):
        if not self.employees:
            frappe.throw(_("Please add employees before saving."))
        self.check_duplicate_employees()
        self.validate_from_date()
        self.validate_assigned_off_days()

    def check_duplicate_employees(self):
        employees = []
        for row in self.employees:
            if row.employee in employees:
                frappe.throw(
                    _("Employee {0} is added more than once.").format(
                        frappe.bold(row.employee)
                    )
                )
            employees.append(row.employee)

    def validate_from_date(self):
        if not self.from_date or not self.holiday_list:
            return
        holiday_list_start, holiday_list_end = frappe.db.get_value(
            "Holiday List", self.holiday_list, ["from_date", "to_date"]
        )
        from_date = getdate(self.from_date)
        if (from_date < holiday_list_start) or (from_date > holiday_list_end):
            frappe.throw(
                _("Assignment start date {0} is outside the Holiday List period ({1} to {2}).").format(
                    frappe.bold(str(self.from_date)),
                    frappe.bold(str(holiday_list_start)),
                    frappe.bold(str(holiday_list_end)),
                )
            )

    def validate_assigned_off_days(self):
        from_date = getdate(self.from_date) if self.from_date else None
        for row in self.employees:
            if not row.assigned_off_day:
                frappe.throw(
                    _("Row {0}: Assigned Off Day is required for employee {1}.").format(
                        row.idx, frappe.bold(row.employee)
                    )
                )
            if row.assigned_off_day == row.current_holiday_list:
                continue
            if from_date:
                start, end = frappe.db.get_value(
                    "Holiday List", row.assigned_off_day, ["from_date", "to_date"]
                )
                if start and end and (from_date < getdate(start) or from_date > getdate(end)):
                    frappe.throw(
                        _("Row {0}: Transfer date {1} is outside the Assigned Off Day period ({2} to {3}) for employee {4}.").format(
                            row.idx,
                            frappe.bold(str(self.from_date)),
                            frappe.bold(str(start)),
                            frappe.bold(str(end)),
                            frappe.bold(row.employee),
                        )
                    )

    def on_submit(self):
        self.create_employee_transfers()

    def on_cancel(self):
        self.cancel_employee_transfers()

    def create_employee_transfers(self):
        created = 0
        submitted = 0
        deferred = []
        failed = []
        skipped = []
        today = getdate()
        transfer_date = getdate(self.from_date)

        for row in self.employees:
            current = frappe.db.get_value("Employee", row.employee, "holiday_list") or ""

            if row.assigned_off_day == current:
                skipped.append(row.employee)
                continue
            try:
                transfer = frappe.get_doc({
                    "doctype": "Employee Transfer",
                    "employee": row.employee,
                    "transfer_date": self.from_date,
                    "transfer_details": [
                        {
                            "property": _("Holiday List"),
                            "fieldname": "holiday_list",
                            "current": current,
                            "new": row.assigned_off_day,
                        }
                    ],
                })
                transfer.insert(ignore_permissions=True)
                created += 1
                row.db_set("employee_transfer", transfer.name, update_modified=False)

                hla_name = create_linked_holiday_list_assignment(
                    row.employee,
                    current,
                    row.assigned_off_day,
                    self.from_date,
                )
                if hla_name:
                    row.db_set(
                        "holiday_list_assignment",
                        hla_name,
                        update_modified=False,
                    )

                if transfer_date <= today:
                    transfer.submit()
                    submitted += 1
                else:
                    deferred.append(row.employee)
            except Exception:
                failed.append(row.employee)
                frappe.log_error(
                    title="Bulk Week Off: Employee Transfer creation failed",
                    message=frappe.get_traceback(),
                )

        if created:
            frappe.msgprint(
                _("Created {0} Employee Transfer(s); submitted {1}.").format(
                    created, submitted
                ),
                alert=True,
                indicator="green",
            )
        if deferred:
            frappe.msgprint(
                _("Holiday List Assignment created now; Employee Transfer left as Draft and will auto-submit on its start date for: {0}").format(
                    ", ".join(deferred)
                ),
                indicator="orange",
            )
        if skipped:
            frappe.msgprint(
                _("Skipped {0} employee(s) already on the target off day: {1}").format(
                    len(skipped), ", ".join(skipped)
                ),
                indicator="blue",
            )
        if failed:
            frappe.msgprint(
                _("Failed to create Employee Transfer for: {0}").format(
                    ", ".join(failed)
                ),
                indicator="red",
            )

    def cancel_employee_transfers(self):
        cancelled = 0
        skipped = []
        for row in self.employees:
            self._revert_holiday_list_assignment(row, skipped)

            transfer_name = getattr(row, "employee_transfer", None)
            if transfer_name and frappe.db.exists("Employee Transfer", transfer_name):
                transfer_names = [transfer_name]
            else:
                transfer_names = frappe.get_all(
                    "Employee Transfer",
                    filters={
                        "employee": row.employee,
                        "transfer_date": self.from_date,
                        "docstatus": ["<", 2],
                    },
                    pluck="name",
                )

            for name in transfer_names:
                try:
                    transfer = frappe.get_doc("Employee Transfer", name)
                    revert_to = self._transfer_prior_holiday_list(transfer)
                    was_applied = transfer.docstatus == 1

                    if transfer.docstatus == 1:
                        transfer.flags.ignore_links = True
                        transfer.cancel()
                        cancelled += 1
                    elif transfer.docstatus == 0:
                        transfer.delete(ignore_permissions=True, force=True)
                        cancelled += 1
                    row.db_set("employee_transfer", None, update_modified=False)

                    if was_applied and revert_to is not None:
                        frappe.db.set_value(
                            "Employee", row.employee, "holiday_list",
                            revert_to or None, update_modified=False,
                        )
                except Exception:
                    skipped.append(name)
                    frappe.log_error(
                        title="Bulk Week Off: Employee Transfer cancel failed",
                        message=frappe.get_traceback(),
                    )

        if cancelled:
            frappe.msgprint(
                _("Cancelled/removed {0} Employee Transfer(s).").format(cancelled),
                alert=True,
                indicator="orange",
            )
        if skipped:
            frappe.msgprint(
                _("Could not cancel: {0}").format(", ".join(skipped)),
                indicator="red",
            )

    def _transfer_prior_holiday_list(self, transfer):
        """The holiday_list value recorded as `current` on the transfer's
        holiday_list property change — the value to revert the Employee to when
        this transfer is cancelled. Returns "" when it was blank, or None if the
        transfer has no holiday_list change (nothing to revert)."""
        for d in (transfer.transfer_details or []):
            if d.fieldname == "holiday_list":
                return d.current or ""
        return None

    def _revert_holiday_list_assignment(self, row, skipped):
        """Cancel (if submitted) or delete (if Draft) the Holiday List Assignment
        this row created. Only the forward assignment is touched; any backfilled
        prior assignment reflects the employee's genuine earlier weekly off (and
        may have pre-existed), so it is deliberately left in place.

        The Bulk Week Off is still docstatus=1 while its on_cancel runs, so its
        child row still links to this assignment; ignore_links / force bypasses the
        back-link check that would otherwise block the cancel/delete."""
        hla_name = getattr(row, "holiday_list_assignment", None)
        if not hla_name or not frappe.db.exists("Holiday List Assignment", hla_name):
            return
        try:
            hla = frappe.get_doc("Holiday List Assignment", hla_name)
            if hla.docstatus == 1:
                hla.flags.ignore_links = True
                hla.cancel()
            elif hla.docstatus == 0:
                hla.delete(ignore_permissions=True, force=True)
            row.db_set("holiday_list_assignment", None, update_modified=False)
        except Exception:
            skipped.append(hla_name)
            frappe.log_error(
                title="Bulk Week Off: Holiday List Assignment cancel failed",
                message=frappe.get_traceback(),
            )

    @frappe.whitelist()
    def preview_overlaps(self):
        """What submitting this would replace or leave blank, for the
        confirmation before it submits. Writes nothing."""
        from upande_ta.upande_ta.holiday_overlap import preview

        if not (self.from_date and self.employees):
            return {"employees": [], "total": 0}
        current = dict(
            frappe.get_all(
                "Employee",
                filters={"name": ["in", [row.employee for row in self.employees]]},
                fields=["name", "holiday_list"],
                as_list=True,
            )
        )
        return preview(
            [
                {
                    "employee": row.employee,
                    "employee_name": row.employee_name,
                    "holiday_list": row.assigned_off_day,
                    "from_date": self.from_date,
                    "to_date": None,
                    "cancel_in_window": False,
                }
                for row in self.employees
                # submit skips these, so they change nothing
                if row.assigned_off_day and row.assigned_off_day != (current.get(row.employee) or "")
            ]
        )

    @frappe.whitelist()
    def get_employees(self, advanced_filters=None):
        """Active employees of the company matching the Quick Filters and the
        Advanced Filters, for the Select Employees table. Writes nothing.

        Built the way HRMS's Shift Assignment Tool builds its list: the
        Advanced Filters arrive as [fieldname, condition, value] rows from the
        standard filter bar, ``frappe.qb.get_query`` checks them against what
        the user may read, and ``build_qb_match_conditions`` applies their User
        Permissions so nobody lists staff outside their company or farm."""
        from erpnext.accounts.utils import build_qb_match_conditions
        from frappe.query_builder import Criterion

        if not self.company:
            return []

        if isinstance(advanced_filters, str):
            advanced_filters = frappe.parse_json(advanced_filters)

        has_farm = employee_has_farm()
        filters = [["company", "=", self.company]]
        for field in QUICK_FILTERS:
            if self.get(field):
                filters.append([field, "=", self.get(field)])
        if self.farm and has_farm:
            filters.append([FARM_FIELD, "=", self.farm])
        filters += [list(row)[:3] for row in (advanced_filters or [])]

        fields = [
            "name as employee",
            "employee_name",
            "department",
            "designation",
            "holiday_list as current_holiday_list",
        ]
        if has_farm:
            fields.append(FARM_FIELD)

        Employee = frappe.qb.DocType("Employee")
        return (
            frappe.qb.get_query(Employee, fields=fields, filters=filters, order_by="employee_name asc")
            .where(Employee.status == "Active")
            .where(Criterion.all(build_qb_match_conditions("Employee")))
            .run(as_dict=True)
        )

def submit_due_employee_transfers():
    """Scheduled daily. Two jobs, both idempotent and committed per-row:

    1. Submit Bulk Week Off-originated Employee Transfer drafts whose
       transfer_date has arrived (HRMS blocks submit when transfer_date > today,
       so future-dated rows are inserted as Draft and picked up here).
    2. Create + link the Holiday List Assignment for any transfer that is already
       submitted but was left without one — e.g. a transient failure on an
       earlier run. Without this, such a row would be stranded forever because
       the old query only looked at draft (docstatus = 0) transfers.

    Each row is committed independently and rolled back on its own error, so a
    single failing row can no longer poison the shared transaction and abort
    every subsequent row (which is what made the job "keep failing").
    """
    today = getdate()
    rows = frappe.db.sql(
        """
        SELECT d.name AS detail, d.employee, d.current_holiday_list,
               d.assigned_off_day, d.employee_transfer, d.holiday_list_assignment,
               d.parent, et.transfer_date, et.docstatus AS et_docstatus
        FROM `tabBulk Week Off Detail` d
        JOIN `tabBulk Week Off` p ON p.name = d.parent
        JOIN `tabEmployee Transfer` et ON et.name = d.employee_transfer
        WHERE p.docstatus = 1
          AND d.employee_transfer IS NOT NULL
          AND d.employee_transfer != ''
          AND (
                (et.docstatus = 0 AND et.transfer_date <= %s)
                OR
                (et.docstatus = 1
                 AND (d.holiday_list_assignment IS NULL OR d.holiday_list_assignment = ''))
              )
        """,
        (today,),
        as_dict=True,
    )

    submitted = 0
    linked = 0
    failed = 0
    for r in rows:
        try:
            if r.et_docstatus == 0:
                transfer = frappe.get_doc("Employee Transfer", r.employee_transfer)
                transfer.submit()
                submitted += 1

            if not r.holiday_list_assignment:
                hla_name = create_linked_holiday_list_assignment(
                    r.employee,
                    r.current_holiday_list,
                    r.assigned_off_day,
                    r.transfer_date,
                )
                if hla_name:
                    frappe.db.set_value(
                        "Bulk Week Off Detail",
                        r.detail,
                        "holiday_list_assignment",
                        hla_name,
                        update_modified=False,
                    )
                    linked += 1

            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            failed += 1
            frappe.log_error(
                title="Bulk Week Off: scheduled Employee Transfer submit failed",
                message="Transfer: %s\nParent: %s\n%s"
                % (r.employee_transfer, r.parent, frappe.get_traceback()),
            )

    if submitted or linked or failed:
        frappe.logger().info(
            "submit_due_employee_transfers: submitted=%d linked=%d failed=%d"
            % (submitted, linked, failed)
        )
    return {"submitted": submitted, "linked": linked, "failed": failed}
