# Copyright (c) 2026, Upande LTD and contributors

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, getdate


def create_linked_holiday_list_assignment(
    employee, current_holiday_list, new_holiday_list, from_date
):
    """For the nightly job: add the Holiday List Assignment a submitted Bulk
    Week Off row is missing, cancelling nothing. When one already starts that
    day it is linked as it is.

    Returns the assignment name, or None on failure (logged, not raised — a
    missing assignment must not fail the transfer).
    """
    from hrms.hr.doctype.holiday_list_assignment.holiday_list_assignment import (
        DuplicateAssignment,
    )

    if not (employee and new_holiday_list):
        return None

    from_date = getdate(from_date)
    try:
        _backfill_prior_assignment(employee, current_holiday_list, new_holiday_list, from_date)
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


def _cancel_assignment(name):
    hla = frappe.get_doc("Holiday List Assignment", name)
    # Bulk Week Off rows (submitted) link to it; they must not block the cancel
    hla.flags.ignore_links = True
    hla.cancel()


def _assignments_from(employee, from_date):
    """The employee's Draft and submitted Holiday List Assignments starting on
    or after ``from_date``, earliest first."""
    return frappe.get_all(
        "Holiday List Assignment",
        filters={
            "applicable_for": "Employee",
            "assigned_to": employee,
            "from_date": [">=", from_date],
            "docstatus": ["<", 2],
        },
        fields=["name", "holiday_list", "from_date", "docstatus"],
        order_by="from_date asc, creation asc",
    )


def current_week_off(employee, as_on):
    """The Holiday List HRMS uses for ``employee`` on ``as_on``, falling back to
    the Employee's Holiday List when no assignment covers that day."""
    from hrms.utils.holiday_list import get_assigned_holiday_list

    return get_assigned_holiday_list(employee, as_on=as_on) or frappe.db.get_value(
        "Employee", employee, "holiday_list"
    )


def put_on_week_off(employee, current_holiday_list, new_holiday_list, from_date, to_date=None):
    """Make ``new_holiday_list`` the employee's week off from ``from_date`` on,
    until ``to_date`` when given.

    * an assignment already starting on ``from_date`` is changed to the new
      list: a Draft is edited and submitted, a submitted one with another list
      is cancelled and a new one made (HRMS does not allow editing it);
    * the employee's assignments starting after ``from_date`` — up to
      ``to_date`` when given, all of them when not — are cancelled;
    * with ``to_date``, the employee goes back on ``to_date + 1`` to the list
      that was in force that day before this change, unless an assignment
      already starts that day;
    * a prior assignment is backfilled for ``current_holiday_list`` when none
      covers the day before, so earlier days keep the old week off.

    Returns ``frappe._dict(assignment, action, cancelled, returned)``: the
    assignment in force from ``from_date``, "Created" / "Changed" / "Kept",
    the names cancelled, and the assignment made for ``to_date + 1``. Raises
    on failure; callers roll back to their savepoint.
    """
    from_date = getdate(from_date)
    to_date = getdate(to_date) if to_date else None
    after = add_days(to_date, 1) if to_date else None
    # read before anything is cancelled, so an earlier change's own return counts
    return_to = _list_on(employee, after) if after else None

    _backfill_prior_assignment(employee, current_holiday_list, new_holiday_list, from_date)

    result = frappe._dict(assignment=None, action=None, cancelled=[], returned=None)
    existing = _assignments_from(employee, from_date)
    same_day = [a for a in existing if getdate(a.from_date) == from_date]
    later = [
        a
        for a in existing
        if getdate(a.from_date) > from_date
        and a.docstatus == 1
        and (not to_date or getdate(a.from_date) <= to_date)
    ]

    submitted = next((a for a in same_day if a.docstatus == 1), None)
    draft = next((a for a in same_day if a.docstatus == 0), None)

    if submitted and submitted.holiday_list == new_holiday_list:
        result.assignment, result.action = submitted.name, "Kept"
    else:
        if submitted:
            _cancel_assignment(submitted.name)
            result.cancelled.append(submitted.name)
        if draft:
            hla = frappe.get_doc("Holiday List Assignment", draft.name)
            hla.holiday_list = new_holiday_list
            hla.save(ignore_permissions=True)
            hla.submit()
            result.assignment, result.action = hla.name, "Changed"
        elif not submitted and _covering_list(employee, from_date) == new_holiday_list:
            # already on it from an earlier start: nothing to add
            result.assignment = _covering_assignment(employee, from_date)
            result.action = "Kept"
        else:
            result.assignment = _submit_assignment(employee, new_holiday_list, from_date)
            result.action = "Changed" if submitted else "Created"

    for a in later:
        _cancel_assignment(a.name)
        result.cancelled.append(a.name)

    if (
        return_to
        and return_to != new_holiday_list
        and not frappe.db.exists(
            "Holiday List Assignment",
            {"assigned_to": employee, "from_date": after, "docstatus": 1},
        )
    ):
        result.returned = _submit_assignment(employee, return_to, after)
    return result


def _submit_assignment(employee, holiday_list, from_date):
    hla = frappe.get_doc({
        "doctype": "Holiday List Assignment",
        "applicable_for": "Employee",
        "assigned_to": employee,
        "holiday_list": holiday_list,
        "from_date": from_date,
    })
    hla.insert(ignore_permissions=True)
    hla.submit()
    return hla.name


def _list_on(employee, date):
    """The list in force for ``employee`` on ``date``, when that list's own
    period reaches the date — otherwise there is nothing to go back to."""
    holiday_list = current_week_off(employee, date)
    if not holiday_list:
        return None
    period = frappe.db.get_value("Holiday List", holiday_list, ["from_date", "to_date"])
    if period and period[0] and period[1] and getdate(period[0]) <= date <= getdate(period[1]):
        return holiday_list
    return None


def _covering_assignment(employee, as_on):
    return frappe.db.get_value(
        "Holiday List Assignment",
        {"assigned_to": employee, "from_date": ["<=", as_on], "docstatus": 1},
        "name",
        order_by="from_date desc",
    )


def _covering_list(employee, as_on):
    from hrms.utils.holiday_list import get_assigned_holiday_list

    return get_assigned_holiday_list(employee, as_on=as_on)


def _backfill_prior_assignment(employee, current_holiday_list, new_holiday_list, from_date):
    """Without an assignment covering the day before ``from_date`` HRMS falls
    back to the company list for earlier days, and the old week off would not
    show there. Only then: an assignment that does cover it is the record of
    the earlier week off, whatever the Employee field says."""
    from hrms.hr.doctype.holiday_list_assignment.holiday_list_assignment import (
        DuplicateAssignment,
    )
    from hrms.utils.holiday_list import get_assigned_holiday_list

    if not current_holiday_list or current_holiday_list == new_holiday_list:
        return
    if get_assigned_holiday_list(employee, as_on=add_days(from_date, -1)):
        return
    cur_start = frappe.db.get_value("Holiday List", current_holiday_list, "from_date")
    if not cur_start or getdate(cur_start) >= from_date:
        return
    try:
        prior = frappe.get_doc({
            "doctype": "Holiday List Assignment",
            "applicable_for": "Employee",
            "assigned_to": employee,
            "holiday_list": current_holiday_list,
            "from_date": getdate(cur_start),
        })
        prior.insert(ignore_permissions=True)
        prior.submit()
    except DuplicateAssignment:
        frappe.clear_last_message()


FARM_FIELD = "custom_farm"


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
        self.warn_same_week_off()

    def warn_same_week_off(self):
        """HR asked for the week off the employee already has from that date:
        submitting changes nothing for them unless a later assignment is
        cancelled."""
        if not self.from_date:
            return
        same = [
            row.employee_name or row.employee
            for row in self.employees
            if row.assigned_off_day
            and current_week_off(row.employee, self.from_date) == row.assigned_off_day
            # a later assignment on another list is cancelled, so it is a change
            and not frappe.db.exists(
                "Holiday List Assignment",
                {
                    "assigned_to": row.employee,
                    "from_date": [
                        "between",
                        [add_days(getdate(self.from_date), 1), self.to_date or "9999-12-31"],
                    ],
                    "holiday_list": ["!=", row.assigned_off_day],
                    "docstatus": 1,
                },
            )
        ]
        if same:
            frappe.msgprint(
                _("Already on this week off from {0}: {1}").format(
                    frappe.bold(str(self.from_date)), ", ".join(same)
                ),
                title=_("Same Week Off"),
                indicator="orange",
            )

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
        if self.to_date and self.from_date and getdate(self.to_date) < getdate(self.from_date):
            frappe.throw(_("End Date cannot be before Start Date."))
        if not self.from_date or not self.holiday_list:
            return
        holiday_list_start, holiday_list_end = frappe.db.get_value(
            "Holiday List", self.holiday_list, ["from_date", "to_date"]
        )
        for date in filter(None, (self.from_date, self.to_date)):
            if not (holiday_list_start <= getdate(date) <= holiday_list_end):
                frappe.throw(
                    _("{0} is outside the Holiday List period ({1} to {2}).").format(
                        frappe.bold(str(date)),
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
        """Put every row on its week off through Holiday List Assignments. No
        Employee Transfer is made and the Employee's Holiday List is left as
        it is: HRMS reads the assignments."""
        from upande_ta.upande_ta.week_off_change import _clear_absent_on_week_off

        failed = []
        skipped = []
        done = {"Created": [], "Changed": [], "Cancelled": [], "Return": []}
        absent_removed = {}
        absent_kept = {}
        # Absent marked before a day became a week off is cleared, as the
        # sheet's Week Off popup does: to the End Date, or the list's own end
        clear_to = self.to_date or frappe.db.get_value("Holiday List", self.holiday_list, "to_date")

        for row in self.employees:
            current = frappe.db.get_value("Employee", row.employee, "holiday_list") or ""
            savepoint = "bulk_week_off_row"
            frappe.db.savepoint(savepoint)
            try:
                week_off = put_on_week_off(
                    row.employee, current, row.assigned_off_day, self.from_date, self.to_date
                )
                row.db_set({
                    "holiday_list_assignment": week_off.assignment,
                    "week_off_change": week_off.action,
                    "cancelled_assignments": ", ".join(week_off.cancelled) or None,
                    "return_assignment": week_off.returned,
                }, update_modified=False)
                cleared = _clear_absent_on_week_off(
                    row.employee, row.assigned_off_day, self.from_date, self.to_date or clear_to
                )
                who = row.employee_name or row.employee
                if cleared["absent_removed"]:
                    absent_removed[who] = cleared["absent_removed"]
                if cleared["absent_on_week_off"]:
                    absent_kept[who] = cleared["absent_on_week_off"]
                if week_off.action == "Kept" and not week_off.cancelled and not week_off.returned:
                    if not cleared["absent_removed"]:
                        skipped.append(who)
                    continue
                if week_off.action in done:
                    done[week_off.action].append(week_off.assignment)
                done["Cancelled"].extend(week_off.cancelled)
                if week_off.returned:
                    done["Return"].append(week_off.returned)
            except Exception:
                frappe.db.rollback(save_point=savepoint)
                failed.append(row.employee_name or row.employee)
                frappe.log_error(
                    title="Bulk Week Off: week off change failed",
                    message=frappe.get_traceback(),
                )

        labels = {
            "Created": _("Created"),
            "Changed": _("Changed"),
            "Cancelled": _("Cancelled"),
            "Return": _("Back on the earlier week off after {0}").format(self.to_date),
        }
        lines = [f"{labels[k]}: {', '.join(v)}" for k, v in done.items() if v]
        if lines:
            frappe.msgprint("<br>".join(lines), title=_("Holiday List Assignments"), indicator="green")
        def dates_by_employee(found):
            return "<br>".join(
                "{0}: {1}".format(who, ", ".join(frappe.format(d, "Date") for d in dates))
                for who, dates in found.items()
            )

        if absent_removed:
            frappe.msgprint(
                dates_by_employee(absent_removed),
                title=_("Absent removed on the new week off"),
                indicator="green",
            )
        if absent_kept:
            frappe.msgprint(
                dates_by_employee(absent_kept),
                title=_("Still marked Absent on the new week off"),
                indicator="orange",
            )
        if skipped:
            frappe.msgprint(
                _("No change for {0} employee(s) already on this week off: {1}").format(
                    len(skipped), ", ".join(skipped)
                ),
                indicator="orange",
            )
        if failed:
            frappe.msgprint(
                _("Week off not changed for: {0}").format(", ".join(failed)),
                indicator="red",
            )

    def cancel_employee_transfers(self):
        cancelled = 0
        skipped = []
        not_restored = []
        for row in self.employees:
            if row.week_off_change != "Kept":
                self._revert_holiday_list_assignment(row, skipped)
            if row.return_assignment:
                self._cancel_return_assignment(row, skipped)
            if row.cancelled_assignments:
                not_restored.append(row.cancelled_assignments)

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
        if not_restored:
            frappe.msgprint(
                _("Holiday List Assignments this record cancelled stay cancelled: {0}").format(
                    ", ".join(not_restored)
                ),
                indicator="orange",
            )

    def _cancel_return_assignment(self, row, skipped):
        if frappe.db.get_value("Holiday List Assignment", row.return_assignment, "docstatus") != 1:
            return
        try:
            _cancel_assignment(row.return_assignment)
        except Exception:
            skipped.append(row.return_assignment)
            frappe.log_error(
                title="Bulk Week Off: Holiday List Assignment cancel failed",
                message=frappe.get_traceback(),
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
        shared = frappe.db.sql(
            """
            select d.name from `tabBulk Week Off Detail` d
            join `tabBulk Week Off` p on p.name = d.parent
            where d.holiday_list_assignment = %s and p.docstatus = 1
              and p.name != %s and coalesce(d.week_off_change, '') != 'Kept'
            limit 1
            """,
            (hla_name, self.name),
        )
        if shared and not row.week_off_change:
            # made by another record, which this one only linked to
            row.db_set("holiday_list_assignment", None, update_modified=False)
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
        return preview(
            [
                {
                    "employee": row.employee,
                    "employee_name": row.employee_name,
                    "holiday_list": row.assigned_off_day,
                    "from_date": self.from_date,
                    "to_date": self.to_date or None,
                    "cancel_in_window": bool(self.to_date),
                    "restore_to": _list_on(row.employee, add_days(getdate(self.to_date), 1))
                    if self.to_date
                    else None,
                    "replace_from": not self.to_date,
                }
                for row in self.employees
                if row.assigned_off_day
            ]
        )

    @frappe.whitelist()
    def get_employees(self):
        filters = [
            ["Employee", "status", "=", "Active"],
            ["Employee", "company", "=", self.company],
        ]

        if self.employee:
            filters.append(["Employee", "name", "=", self.employee])
        if self.farm and employee_has_farm():
            filters.append(["Employee", FARM_FIELD, "=", self.farm])
        if self.department:
            filters.append(["Employee", "department", "=", self.department])
        if self.designation:
            filters.append(["Employee", "designation", "=", self.designation])

        employees = frappe.get_all(
            "Employee",
            filters=filters,
            fields=[
                "name as employee",
                "employee_name",
                "department",
                "designation",
                "holiday_list as current_holiday_list",
            ],
            order_by="employee_name asc",
        )
        as_on = self.from_date or getdate()
        for e in employees:
            e.current_holiday_list = current_week_off(e.employee, as_on)

        return employees


def submit_due_employee_transfers():
    """Scheduled daily. Links the Holiday List Assignment that a submitted
    Bulk Week Off row is missing (a transient failure when it ran), adding
    one when needed. Committed per row.

    Bulk Week Off no longer makes Employee Transfers, and the Draft ones
    earlier records left behind are not submitted: they would move the
    Employee's Holiday List, which Bulk Week Off leaves alone. Rows whose
    assignment a later change cancelled are left as they are.
    """
    rows = frappe.db.sql(
        """
        SELECT d.name AS detail, d.employee, d.current_holiday_list,
               d.assigned_off_day, d.parent, p.from_date
        FROM `tabBulk Week Off Detail` d
        JOIN `tabBulk Week Off` p ON p.name = d.parent
        WHERE p.docstatus = 1
          AND (d.holiday_list_assignment IS NULL OR d.holiday_list_assignment = '')
          AND COALESCE(d.week_off_change, '') = ''
          AND d.employee_transfer IS NOT NULL AND d.employee_transfer != ''
          AND EXISTS (SELECT 1 FROM `tabEmployee Transfer` et
                      WHERE et.name = d.employee_transfer AND et.docstatus = 1)
        """,
        as_dict=True,
    )

    linked = 0
    failed = 0
    for r in rows:
        try:
            hla_name = create_linked_holiday_list_assignment(
                r.employee, r.current_holiday_list, r.assigned_off_day, r.from_date
            )
            if hla_name:
                frappe.db.set_value(
                    "Bulk Week Off Detail", r.detail, "holiday_list_assignment", hla_name,
                    update_modified=False,
                )
                linked += 1
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            failed += 1
            frappe.log_error(
                title="Bulk Week Off: scheduled Holiday List Assignment link failed",
                message="Row: %s\nParent: %s\n%s" % (r.detail, r.parent, frappe.get_traceback()),
            )

    if linked or failed:
        frappe.logger().info(
            "submit_due_employee_transfers: linked=%d failed=%d" % (linked, failed)
        )
    return {"linked": linked, "failed": failed}


def _sheet_bulk_week_off(company, holiday_list, from_date, employees, to_date=None):
    """An unsaved Bulk Week Off for the employees ticked on the Monthly
    Attendance Sheet."""
    from upande_ta.upande_ta.overrides.monthly_attendance_sheet import week_off_change_disabled

    if week_off_change_disabled():
        frappe.throw(_("Changing week offs from the Monthly Attendance Sheet is switched off."))
    employees = frappe.parse_json(employees) if isinstance(employees, str) else employees
    employees = list(dict.fromkeys(e for e in (employees or []) if e))
    if not employees:
        frappe.throw(_("Tick at least one employee."))
    details = {
        e.name: e
        for e in frappe.get_all(
            "Employee",
            filters={"name": ["in", employees]},
            fields=["name", "employee_name", "department", "designation", "company"],
        )
    }
    if not details:
        frappe.throw(_("None of the ticked employees were found."))
    return frappe.get_doc({
        "doctype": "Bulk Week Off",
        "company": company or next(iter(details.values())).company,
        "holiday_list": holiday_list,
        "from_date": from_date,
        "to_date": to_date or None,
        "employees": [
            {
                "employee": e,
                "employee_name": details[e].employee_name,
                "department": details[e].department,
                "designation": details[e].designation,
                "current_holiday_list": current_week_off(e, from_date),
                "assigned_off_day": holiday_list,
            }
            for e in employees
            if e in details
        ],
    })


@frappe.whitelist()
def preview_from_sheet(company, holiday_list, from_date, employees, to_date=None):
    """What a Bulk Week Off from the sheet would replace and cancel. Writes nothing."""
    frappe.has_permission("Bulk Week Off", "submit", throw=True)
    return _sheet_bulk_week_off(company, holiday_list, from_date, employees, to_date).preview_overlaps()


@frappe.whitelist(methods=["POST"])
def submit_from_sheet(company, holiday_list, from_date, employees, to_date=None):
    """Submit a Bulk Week Off for the employees ticked on the sheet; returns
    the record and what each row did."""
    frappe.has_permission("Bulk Week Off", "create", throw=True)
    frappe.has_permission("Bulk Week Off", "submit", throw=True)
    doc = _sheet_bulk_week_off(company, holiday_list, from_date, employees, to_date)
    doc.insert()
    doc.submit()
    doc.reload()
    return {
        "name": doc.name,
        "rows": [
            {
                "employee": row.employee,
                "employee_name": row.employee_name,
                "change": row.week_off_change,
                "assignment": row.holiday_list_assignment,
                "cancelled": row.cancelled_assignments,
                "returned": row.return_assignment,
            }
            for row in doc.employees
        ],
    }


@frappe.whitelist()
def employee_details(employees):
    """Designation and unit of each employee on the sheet, for the dialog's
    Unit and Designation filters. ``unit_label`` is None on sites whose
    employees have no unit."""
    employees = frappe.parse_json(employees) if isinstance(employees, str) else employees
    has_unit = employee_has_farm()
    fields = ["name", "designation", "employee_number", "attendance_device_id"] + (
        [FARM_FIELD] if has_unit else []
    )
    rows = frappe.get_all("Employee", filters={"name": ["in", employees or []]}, fields=fields)
    unit_df = frappe.get_meta("Employee").get_field(FARM_FIELD) if has_unit else None
    return {
        "unit_label": _(unit_df.label or FARM_FIELD) if unit_df else None,
        # a Link target when the unit field is one, so the pick can search
        "unit_doctype": unit_df.options if unit_df and unit_df.fieldtype == "Link" else None,
        "employees": {
            r.name: {
                "designation": r.designation,
                "unit": r.get(FARM_FIELD) if has_unit else None,
                "payroll": r.employee_number or r.attendance_device_id or r.name,
            }
            for r in rows
        },
    }


#: Monthly Attendance Sheet filter -> Employee field, for the dialog's list
#: when the sheet itself has no rows
SHEET_EMPLOYEE_FILTERS = {
    "company": "company",
    "employee": "name",
    "department": "department",
    "branch": "branch",
    "employment_type": "employment_type",
    "unit_division": FARM_FIELD,
}


@frappe.whitelist()
def sheet_employees(filters=None):
    """Active employees matching the sheet's filters, with their designation
    and unit, for the Bulk Week Off dialog on an empty sheet."""
    filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})
    meta = frappe.get_meta("Employee")
    conditions = {"status": "Active"}
    for key, field in SHEET_EMPLOYEE_FILTERS.items():
        if filters.get(key) and (field == "name" or meta.has_field(field)):
            conditions[field] = filters[key]
    rows = frappe.get_list(
        "Employee",
        filters=conditions,
        fields=["name as employee", "employee_name"],
        order_by="employee_name asc",
        limit_page_length=0,
    )
    return {"rows": rows, **employee_details([r.employee for r in rows])}
