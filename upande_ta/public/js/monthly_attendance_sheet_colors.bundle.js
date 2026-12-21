frappe.provide("frappe.views");

(function () {
	const REPORT = "Monthly Attendance Sheet";

	const PAYROLL_PERIOD_METHOD =
		"upande_ta.upande_ta.doctype.biometric_setting.biometric_setting.get_payroll_period";

	const DAY_RE = /^\d{2}-\d{2}-\d{4}$/;

	const SUMMARY_LABEL_FIELD = "employee";

	const STATUS_CODES = /^(P|A|WFH|H|WO|HD\/P|HD\/A)$/;

	// Weekly Off, in its own purple. It used to share Holiday's grey, which left
	// the two unreadable side by side in a month that has both. Keep in step
	// with WEEK_OFF_COLOR in overrides/monthly_attendance_sheet.py, which paints
	// the legend chip.
	const WEEK_OFF_COLOR = "#7B1FA2";

	// The per-employee total columns the server adds (add_total_columns), each
	// in the colour its own day cells carry: a green Present count over a run of
	// green Ps reads as one thing rather than two.
	const TOTAL_COLORS = {
		ta_present: "green",
		ta_absent: "red",
		ta_on_leave: "#318AD8",
		ta_half_day: "orange",
		ta_holiday: "#878787",
		ta_week_off: WEEK_OFF_COLOR,
	};

	// Total Days carries no colour of its own, but it is ruled off with the rest.
	const TOTAL_FIELDS = new Set(Object.keys(TOTAL_COLORS).concat(["ta_total_days"]));

	function leaveColorFormatter(value, row, column, data, default_formatter) {
		const rawValue = value;

		value = default_formatter ? default_formatter(value, row, column, data) : value;

		let summarized_view, group_by;
		try {
			summarized_view = frappe.query_report.get_filter_value("summarized_view");
			group_by = frappe.query_report.get_filter_value("group_by");
		} catch (e) {
			// filters not ready yet
		}

		if (group_by && column.colIndex === 1) {
			value = "<strong>" + value + "</strong>";
		}

		const fieldname = (column && (column.fieldname || column.id)) || "";
		const totalColor = TOTAL_COLORS[fieldname];

		if (data && data._is_summary) {
			if (rawValue === null || rawValue === undefined || rawValue === "") return value;
			const fn = fieldname;

			if (fn === SUMMARY_LABEL_FIELD) {
				return (
					// Background comes from the themed variable in
					// ensureSummaryStyle(): this label floats over the frozen
					// column, so it has to repaint the band behind itself.
					"<b class='ta-summary-label' style=\"position:absolute; left:0; top:0; bottom:0;" +
					" display:flex; align-items:center; padding-left:15px; white-space:nowrap;" +
					' z-index:5;">' +
					rawValue +
					"</b>"
				);
			}
			// the grand total of this status, in the status' own colour
			const bold = "<b>" + rawValue + "</b>";
			return totalColor
				? "<span style='color:" + totalColor + "'>" + bold + "</span>"
				: bold;
		}

		if (summarized_view) return value;

		if (totalColor) {
			// a zero says nothing, and a column of coloured zeros is noise
			const count = (value || "")
				.toString()
				.replace(/<[^>]*>/g, "")
				.trim();
			if (!count || count === "0") return value;
			return "<span style='color:" + totalColor + "'>" + value + "</span>";
		}

		if (!DAY_RE.test(fieldname)) return value;

		const txt = (value || "")
			.toString()
			.replace(/<[^>]*>/g, "")
			.trim();
		if (!txt) return value;

		let color;
		if (STATUS_CODES.test(txt)) {
			color =
				txt === "P" || txt === "WFH"
					? "green"
					: txt === "A"
						? "red"
						: txt === "HD/P"
							? "#914EE3"
							: txt === "HD/A"
								? "orange"
								: txt === "WO"
									? WEEK_OFF_COLOR
									: "#878787"; // H
		} else {
			color = "#318AD8"; // a leave-type abbreviation -> blue
		}
		return "<span style='color:" + color + "'>" + value + "</span>";
	}

	// Inject the border/styling for the summary block once.
	//
	// Themed, not hard-coded: the band used to be #f7f7f7 with a black rule,
	// which turned the totals into a white slab with unreadable text once the
	// desk was in dark mode. `--subtle-accent` resolves to gray-50 on light and
	// gray-900 on dark — a step away from the row background either way — and
	// `--heading-color` inverts with it, so the block reads the same in both.
	function ensureSummaryStyle() {
		if (document.getElementById("ta-mas-summary-style")) return;
		const css =
			":root { --ta-summary-bg: var(--subtle-accent, #f7f7f7);" +
			" --ta-summary-fg: var(--heading-color, #171717);" +
			" --ta-total-edge: var(--heading-color, #171717);" +
			" --ta-total-rule: var(--border-color, #d1d8dd); }" +
			".dt-row.ta-summary-row .dt-cell { background:var(--ta-summary-bg) !important; color:var(--ta-summary-fg) !important; position:relative; }" +
			".dt-row.ta-summary-top .dt-cell" +
			" { border-top:2px solid var(--ta-summary-fg) !important; }" +
			".dt-row.ta-summary-row .ta-summary-label" +
			" { background:var(--ta-summary-bg); color:var(--ta-summary-fg); }";
		const style = document.createElement("style");
		style.id = "ta-mas-summary-style";
		style.textContent = css;
		document.head.appendChild(style);
	}

	// Rule the total columns off from the month they sum up: bold text, a light
	// line between them and a heavy one down each side of the block.
	//
	// Written as CSS against the column indexes rather than classes added to
	// each cell, because the table renders rows as they scroll into view: a
	// rule already in the stylesheet catches those, a class added to today's
	// cells does not. The indexes move whenever the columns do, so this runs
	// again after every render.
	function styleTotalColumns(report) {
		try {
			const wrapper = report && report.$report && report.$report[0];
			const manager = report && report.datatable && report.datatable.datamanager;
			if (!wrapper || !manager || !manager.columns) return;

			ensureSummaryStyle();
			wrapper.classList.add("ta-mas-report");

			let style = document.getElementById("ta-mas-total-style");
			if (!style) {
				style = document.createElement("style");
				style.id = "ta-mas-total-style";
				document.head.appendChild(style);
			}

			const indexes = manager.columns
				.filter((col) => TOTAL_FIELDS.has(col.id))
				.map((col) => col.colIndex);
			if (!indexes.length) {
				style.textContent = "";
				return;
			}

			const cell = (i) => ".ta-mas-report .dt-cell--col-" + i;
			style.textContent =
				indexes.map(cell).join(",") +
				" { font-weight:600 !important;" +
				" border-right:1px solid var(--ta-total-rule) !important; }" +
				cell(indexes[0]) +
				" { border-left:2px solid var(--ta-total-edge) !important; }" +
				cell(indexes[indexes.length - 1]) +
				" { border-right:2px solid var(--ta-total-edge) !important; }";
		} catch (e) {
			console.warn("[MAS totals]", e);
		}
	}

	function markSummaryRows(report) {
		try {
			const wrapper = report && report.$report && report.$report[0];
			const rows = report && report.data;
			if (!wrapper || !rows) return;

			ensureSummaryStyle();

			wrapper
				.querySelectorAll(".dt-row.ta-summary-row, .dt-row.ta-summary-top")
				.forEach((el) => {
					el.classList.remove("ta-summary-row", "ta-summary-top");
				});

			let firstSummaryMarked = false;
			rows.forEach((row, i) => {
				if (!row || !row._is_summary) return;
				const $row = wrapper.querySelector(".dt-row-" + i);
				if (!$row) return;
				$row.classList.add("ta-summary-row");
				if (!firstSummaryMarked) {
					$row.classList.add("ta-summary-top");
					firstSummaryMarked = true;
				}
			});
		} catch (e) {
			console.warn("[MAS summary]", e);
		}
	}

	function installSummaryObserver(report) {
		try {
			const wrapper = report && report.$report && report.$report[0];
			if (!wrapper || wrapper.__ta_summary_observer) return;

			let scheduled = false;
			const obs = new MutationObserver(() => {
				if (scheduled) return;
				scheduled = true;
				requestAnimationFrame(() => {
					scheduled = false;
					markSummaryRows(report);
					styleTotalColumns(report);
				});
			});
			obs.observe(wrapper, { childList: true, subtree: true });
			wrapper.__ta_summary_observer = obs;
		} catch (e) {
			console.warn("[MAS observer]", e);
		}
	}

	function pinSummaryRows(datatable, dataRows) {
		try {
			const dm = datatable && datatable.datamanager;
			if (!dm || !Array.isArray(dm.rowViewOrder) || !dataRows) return;

			const normal = [];
			const summary = [];
			dm.rowViewOrder.forEach((idx) => {
				if (dataRows[idx] && dataRows[idx]._is_summary) summary.push(idx);
				else normal.push(idx);
			});
			if (!summary.length) return;
			summary.sort((a, b) => a - b); // preserve Present/Absent/.../Total order

			dm.rowViewOrder.splice(0, dm.rowViewOrder.length, ...normal, ...summary);

			// keep the Sr. No. column consistent with the new view order
			if (dm.hasColumnById && dm.hasColumnById("_rowIndex")) {
				const sr = dm.getColumnIndexById("_rowIndex");
				dm.rows.forEach((row, index) => {
					const viewIndex = dm.rowViewOrder.indexOf(index);
					if (row[sr]) row[sr].content = viewIndex + 1 + "";
				});
			}
		} catch (e) {
			console.warn("[MAS pin summary]", e);
		}
	}

	function onSortColumnPin() {
		try {
			const rep = frappe.query_report;
			if (!rep || rep.report_name !== REPORT) return;
			pinSummaryRows(this, rep.data);
			if (this.rowmanager && this.rowmanager.refreshRows) this.rowmanager.refreshRows();
			setTimeout(() => markSummaryRows(rep), 30);
		} catch (e) {
			console.warn("[MAS onSortColumn]", e);
		}
	}

	// Extra filters (Employment Type, Unit/Division) added to HRMS' stock filter
	// list. Which ones the site can offer comes from the boot payload, since
	// Unit/Division is an Employee custom field that only some sites ship --
	// see overrides/monthly_attendance_sheet.py (extend_bootinfo).
	const EXTRA_FILTER_ANCHOR = "branch"; // slot them in right after this one

	const UNIT_QUERY =
		"upande_ta.upande_ta.overrides.monthly_attendance_sheet.unit_division_query";

	function extraFilterDefs() {
		const defs = (frappe.boot && frappe.boot.upande_ta_attendance_filters) || [];
		return defs
			.filter((df) => df && df.fieldname && df.options)
			.map((df) => {
				const out = {
					fieldname: df.fieldname,
					label: __(df.label || df.fieldname),
					fieldtype: "Link",
					options: df.options,
				};
				// A unit belongs to one company, so once a company is chosen the
				// picker must not offer another company's units. The server side
				// resolves descendants too, matching what the report does with
				// "Include Company Descendants".
				if (df.company_scoped) {
					out.get_query = function () {
						const qr = frappe.query_report;
						if (!qr) return {};
						return {
							query: UNIT_QUERY,
							filters: {
								company: qr.get_filter_value("company"),
								include_company_descendants: qr.get_filter_value(
									"include_company_descendants",
								),
							},
						};
					};
				}
				return out;
			});
	}

	// Switching company must not leave last company's unit sitting in the box:
	// the report would then return nothing and look broken. Clear it instead.
	function clearUnitOnCompanyChange(report) {
		try {
			const company = report.get_filter && report.get_filter("company");
			const unit = report.get_filter && report.get_filter("unit_division");
			if (!company || !unit || company.__ta_unit_hooked) return;
			company.__ta_unit_hooked = true;
			const prior = company.df.on_change;
			company.df.on_change = function () {
				if (unit.get_value()) unit.set_value("");
				if (prior) return prior.apply(this, arguments);
			};
		} catch (e) {
			console.warn("[MAS unit scope]", e);
		}
	}

	// Fetches the payroll period for `company` and fills the report's date
	// filters. Dates are set before switching filter_based_on to "Date Range"
	// so that mode's own refresh (validate_date_range) is the one that runs
	// with both dates already present, instead of switching modes first and
	// briefly refreshing with an incomplete range.
	function applyPayrollDefaults(report) {
		const company = report.get_filter_value("company");
		if (!company) return;

		frappe.call({
			method: PAYROLL_PERIOD_METHOD,
			args: { company },
			callback: function (r) {
				const data = (r && r.message) || {};
				if (!data.start_date || !data.end_date) return;

				report.set_filter_value({
					start_date: data.start_date,
					end_date: data.end_date,
				});
				report.set_filter_value("filter_based_on", "Date Range");
			},
		});
	}

	// Hooks the filter's own `on_change` (the property query_report.js actually
	// checks at change time -- see setup_filters()), not `company.df.on_change`:
	// df.onchange is a closure snapshotting f.on_change once at construction, so
	// mutating df.on_change afterwards has no effect on an already-built filter.
	function applyPayrollOnCompanyChange(report) {
		try {
			const company = report.get_filter && report.get_filter("company");
			if (!company || company.__ta_payroll_hooked) return;
			company.__ta_payroll_hooked = true;
			const prior = company.on_change;
			company.on_change = function () {
				applyPayrollDefaults(report);
				if (prior) return prior.apply(this, arguments);
			};
		} catch (e) {
			console.warn("[MAS payroll]", e);
		}
	}

	// A user who sees a single company has it filled in for them (their user
	// permission is the default), so no Company change ever fires and the sheet
	// opened on Month instead of the payroll period. On open, once the Company
	// is there, start from its payroll period unless the sheet is already on a
	// date range.
	function applyPayrollOnOpen(report) {
		if (report.__ta_payroll_opened) return;
		report.__ta_payroll_opened = true;
		let tries = 0;
		const check = () => {
			try {
				if (!report.get_filter_value("company")) {
					if (++tries < 15) setTimeout(check, 200);
					return;
				}
				if (report.get_filter_value("filter_based_on") === "Date Range") return;
				applyPayrollDefaults(report);
			} catch (e) {
				console.warn("[MAS payroll open]", e);
			}
		};
		setTimeout(check, 200);
	}

	// HRMS fills Year from get_attendance_years in its own onload. When the
	// report opens on Date Range — which it does as soon as a Company is picked
	// — switching back to Month can find Year still empty, and the report then
	// runs against no year at all. Give it one: the newest year attendance
	// exists for, else this one.
	function ensureYear(report) {
		try {
			const year = report.get_filter && report.get_filter("year");
			if (!year || report.get_filter_value("year")) return;

			const options = String(year.df.options || "")
				.split("\n")
				.filter(Boolean);
			if (!options.length) {
				year.df.options = String(new Date().getFullYear());
				year.refresh();
			}
			year.set_input(options[0] || String(new Date().getFullYear()));
		} catch (e) {
			console.warn("[MAS year]", e);
		}
	}

	// Frappe remembers the last filters a user ran, so a report reopened after
	// the payroll period closed comes back showing the period that has ended.
	// Roll it forward from the settings — but only when the stored range is
	// entirely behind the live window, so a range deliberately narrowed inside
	// the current period is left alone.
	function refreshStalePayrollPeriod(report) {
		try {
			const company = report.get_filter_value("company");
			const end = report.get_filter_value("end_date");
			if (!company || !end) return;

			frappe.call({
				method: PAYROLL_PERIOD_METHOD,
				args: { company },
				callback: function (r) {
					const data = (r && r.message) || {};
					if (!data.start_date || !data.end_date) return;
					// still inside the live window, or ahead of it: leave it be
					if (end >= data.start_date) return;

					report.set_filter_value({
						start_date: data.start_date,
						end_date: data.end_date,
					});
					report.set_filter_value("filter_based_on", "Date Range");
					frappe.show_alert({
						message: __("The payroll period has rolled over — showing {0} to {1}.", [
							frappe.datetime.str_to_user(data.start_date),
							frappe.datetime.str_to_user(data.end_date),
						]),
						indicator: "blue",
					});
				},
			});
		} catch (e) {
			console.warn("[MAS payroll roll]", e);
		}
	}

	// Year is only visible under Month, so it is filled the moment that mode is
	// chosen rather than left to whatever onload managed.
	function ensureYearOnModeChange(report) {
		try {
			const mode = report.get_filter && report.get_filter("filter_based_on");
			if (!mode || mode.__ta_year_hooked) return;
			mode.__ta_year_hooked = true;
			const prior = mode.on_change;
			mode.on_change = function () {
				const out = prior ? prior.apply(this, arguments) : undefined;
				if (report.get_filter_value("filter_based_on") === "Month") ensureYear(report);
				return out;
			};
		} catch (e) {
			console.warn("[MAS year hook]", e);
		}
	}

	/** HRMS refuses a date range longer than this many days. */
	const MAX_RANGE_DAYS = 90;

	/** Keep the Date Range within HRMS' 90 days instead of stopping on its
	 * error: a Start Date that puts the End Date out of reach moves the End
	 * Date to 90 days on, and an End Date too far out moves the Start Date. */
	function clampDateRange(report) {
		const hook = (fieldname, fix) => {
			const filter = report.get_filter && report.get_filter(fieldname);
			if (!filter || filter.__ta_range_hooked) return;
			filter.__ta_range_hooked = true;
			const prior = filter.on_change;
			filter.on_change = function () {
				const start = report.get_filter_value("start_date");
				const end = report.get_filter_value("end_date");
				if (start && end) {
					const days = frappe.datetime.get_day_diff(end, start);
					if (days > MAX_RANGE_DAYS || days < 0) {
						// setting the other date runs its own change, which refreshes
						fix(start, end);
						return;
					}
				}
				return prior ? prior.apply(this, arguments) : undefined;
			};
		};
		try {
			hook("start_date", (start) =>
				report.set_filter_value("end_date", frappe.datetime.add_days(start, MAX_RANGE_DAYS)),
			);
			hook("end_date", (start, end) =>
				report.set_filter_value("start_date", frappe.datetime.add_days(end, -MAX_RANGE_DAYS)),
			);
		} catch (e) {
			console.warn("[MAS date range]", e);
		}
	}

	function addGreenhouseGroupBy(settings) {
		if (!(frappe.boot && frappe.boot.upande_ta_group_by_greenhouse)) return;
		const groupBy = settings.filters.find((df) => df && df.fieldname === "group_by");
		if (!groupBy) return;
		const options = Array.isArray(groupBy.options)
			? groupBy.options
			: String(groupBy.options || "").split("\n");
		if (!options.includes("Greenhouse")) groupBy.options = [...options, "Greenhouse"];
	}

	function addExtraFilters(settings) {
		try {
			if (!settings || !Array.isArray(settings.filters)) return;

			addGreenhouseGroupBy(settings);

			const existing = new Set(settings.filters.map((df) => df && df.fieldname));
			const missing = extraFilterDefs().filter((df) => !existing.has(df.fieldname));
			if (!missing.length) return;

			let at = settings.filters.findIndex(
				(df) => df && df.fieldname === EXTRA_FILTER_ANCHOR,
			);
			at = at === -1 ? settings.filters.length : at + 1;
			settings.filters.splice(at, 0, ...missing);
		} catch (e) {
			console.warn("[MAS filters]", e);
		}
	}

	const CHANGE_WEEK_OFF_METHOD = "upande_ta.upande_ta.week_off_change.change_week_off";
	const REMOVE_WEEK_OFF_METHOD = "upande_ta.upande_ta.week_off_change.remove_week_off";
	const ADD_WEEK_OFF_METHOD = "upande_ta.upande_ta.week_off_change.add_week_off";
	const HOLIDAY_LIST_ON_METHOD = "upande_ta.upande_ta.week_off_change.holiday_list_on";
	const ASSIGN_HOLIDAY_LIST_METHOD = "upande_ta.upande_ta.week_off_change.assign_holiday_list";
	const SHIFT_SCHEDULE_METHOD = "upande_ta.upande_ta.shift_change.get_shift_schedule";
	const CHANGE_SHIFT_METHOD = "upande_ta.upande_ta.shift_change.change_shift";
	const SHIFT_SCHEDULE_DAYS = 30;

	const WEEKDAYS = [
		"Sunday",
		"Monday",
		"Tuesday",
		"Wednesday",
		"Thursday",
		"Friday",
		"Saturday",
	];

	/** Clicking an employee's day cell changes their week off from that day:
	 * the weekday clicked becomes their only week off until the End Date. On a
	 * week-off cell it can instead remove that weekday as a week off. */
	function bindWeekOffChange(report) {
		const dt = report.datatable;
		if (!dt || !dt.wrapper || dt.__ta_week_off) return;
		dt.__ta_week_off = true;

		$(dt.wrapper).on("click", ".dt-cell__content", function () {
			try {
				if (frappe.query_report.get_filter_value("summarized_view")) return;
			} catch (e) {
				return;
			}
			const weekOff = canChangeWeekOff();
			const shift = canChangeShift();
			if (!weekOff && !shift) return;

			const $cell = $(this).closest(".dt-cell");
			const colIndex = cint($cell.attr("data-col-index"));
			const rowIndex = $cell.attr("data-row-index");
			if (rowIndex === undefined) return;

			const column = dt.getColumn(colIndex) || {};
			const fieldname = (column.docfield && column.docfield.fieldname) || column.id || "";
			const row = dt.datamanager.getData(cint(rowIndex));
			if (!row || row._is_summary || !row.employee) return;

			if (fieldname === "shift") {
				if (shift) showShiftDialog(report, row);
				return;
			}
			if (!weekOff || !DAY_RE.test(fieldname)) return;

			const [day, month, year] = fieldname.split("-");
			const isWeekOff =
				String(row[fieldname] || "")
					.replace(/<[^>]*>/g, "")
					.trim() === "WO";
			const clicked = `${year}-${month}-${day}`;
			frappe
				.call({
					method: HOLIDAY_LIST_ON_METHOD,
					args: { employee: row.employee, date: clicked },
				})
				.then((r) => {
					if (r && r.message) showWeekOffDialog(report, row, clicked, isWeekOff);
					else showAssignHolidayListDialog(report, row, clicked);
				});
		});
	}

	function canChangeWeekOff() {
		return (
			frappe.model.can_create("Holiday List Assignment") &&
			!(frappe.boot && frappe.boot.upande_ta_week_off_change_disabled)
		);
	}

	function canChangeShift() {
		return (
			frappe.model.can_create("Shift Assignment") &&
			frappe.model.can_submit("Shift Assignment") &&
			!(frappe.boot && frappe.boot.upande_ta_shift_change_disabled)
		);
	}

	const BWO = "upande_ta.upande_ta.doctype.bulk_week_off.bulk_week_off";

	function canBulkWeekOff() {
		return (
			frappe.model.can_create("Bulk Week Off") &&
			frappe.model.can_submit("Bulk Week Off") &&
			!(frappe.boot && frappe.boot.upande_ta_week_off_change_disabled)
		);
	}

	/** "Bulk Week Off" under the sheet's Actions: puts the ticked employees of
	 * the sheet on one week off, through a submitted Bulk Week Off. The page
	 * keeps one item per label in a group, so adding it on every render is safe. */
	function addBulkWeekOffButton(report) {
		if (!report.page || !canBulkWeekOff()) return;
		report.page.add_inner_button(
			__("Bulk Week Off"),
			() => showBulkWeekOffDialog(report),
			__("Actions"),
		);
	}

	function sheetEmployees(report) {
		const seen = new Map();
		(report.data || []).forEach((row) => {
			if (row && row.employee && !row._is_summary && !seen.has(row.employee)) {
				seen.set(row.employee, row.employee_name || row.employee);
			}
		});
		return [...seen].map(([value, name]) => ({ value, name, checked: 0 }));
	}

	const SHEET_FILTER_KEYS = ["company", "employee", "department", "branch", "employment_type", "unit_division"];

	function sheetFilters(report) {
		const filters = {};
		SHEET_FILTER_KEYS.forEach((key) => {
			try {
				const value = report.get_filter_value(key);
				if (value) filters[key] = value;
			} catch (e) {
				// a filter this site does not have
			}
		});
		return filters;
	}

	/** ``{options, details}`` for the dialog, all unticked: the sheet's own
	 * rows when it has any and ``company`` is the sheet's, otherwise the
	 * active employees the sheet's filters pick for ``company``. The unit is
	 * left to the dialog's Unit pick, which starts on the sheet's. */
	function loadBulkWeekOffEmployees(report, company) {
		const sheetRows = sheetEmployees(report);
		if (sheetRows.length && (company || "") === (report.get_filter_value("company") || "")) {
			return frappe
				.call({
					method: `${BWO}.employee_details`,
					args: { employees: sheetRows.map((o) => o.value) },
				})
				.then((r) => ({ options: sheetRows, details: (r && r.message) || {} }));
		}
		const filters = sheetFilters(report);
		delete filters.unit_division;
		if (company) filters.company = company;
		else delete filters.company;
		return frappe
			.call({ method: `${BWO}.sheet_employees`, args: { filters } })
			.then((r) => {
				const result = (r && r.message) || {};
				return {
					options: (result.rows || []).map((row) => ({
						value: row.employee,
						name: row.employee_name || row.employee,
						checked: 0,
					})),
					details: result,
				};
			});
	}

	let bulkWeekOffNamesCache;
	/** every Company and Holiday List name, to size those fields to the
	 * longest one */
	function bulkWeekOffNames() {
		if (!bulkWeekOffNamesCache) {
			const names = (doctype) => frappe.db.get_list(doctype, { pluck: "name", limit: 0 });
			bulkWeekOffNamesCache = Promise.all([names("Company"), names("Holiday List")]).then(
				([company, holiday_list]) => ({ company, holiday_list }),
				() => ({ company: [], holiday_list: [] }),
			);
		}
		return bulkWeekOffNamesCache;
	}

	function showBulkWeekOffDialog(report) {
		const company = report.get_filter_value("company") || "";
		frappe.dom.freeze(__("Loading employees..."));
		Promise.all([loadBulkWeekOffEmployees(report, company), bulkWeekOffNames()])
			.then(([{ options, details }, names]) =>
				openBulkWeekOffDialog(report, company, options, details, names),
			)
			.finally(() => frappe.dom.unfreeze());
	}

	/** Size each field's column to the longest text it can hold, so no value
	 * is cut off; columns that do not fit on the row wrap to the next. */
	function sizeBulkWeekOffColumns(dialog, texts) {
		const canvas = document.createElement("canvas").getContext("2d");
		dialog.$wrapper.find(".form-section").each((i, section) => {
			const $body = $(section).find(".section-body").first();
			const $columns = $body.children(".form-column");
			const controlOf = (column) => column.querySelector(".frappe-control[data-fieldname]");
			const named = (column) => controlOf(column) && controlOf(column).dataset.fieldname in texts;
			if (!$columns.toArray().some(named)) return;
			$body.css({ display: "flex", flexWrap: "wrap", columnGap: "16px" });
			$columns.each((j, column) => {
				if (!named(column)) return;
				const control = controlOf(column);
				const fieldname = control.dataset.fieldname;
				const input = control.querySelector("input, select, button") || control;
				const style = getComputedStyle(input);
				canvas.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
				const longest = Math.max(
					60,
					...(texts[fieldname] || [input.value || ""]).map((t) => canvas.measureText(String(t)).width),
				);
				// padding and the Link arrow
				$(column).css({ flex: `1 0 ${Math.ceil(longest) + 48}px`, maxWidth: "none", padding: 0 });
			});
		});
	}

	/** The dialog's employee list: plain checkboxes built in one pass and
	 * looked up from a map, so a few thousand employees open and filter at
	 * once (Frappe's MultiCheck searches the DOM once per option). */
	function employeeChecklist($parent, options) {
		const esc = frappe.utils.escape_html;
		$parent.html(`
			<div class="ta-bwo-list-head" style="display:flex; gap:8px; align-items:center; margin-bottom:8px;">
				<button class="btn btn-xs btn-default" data-action="all">${__("Select All")}</button>
				<button class="btn btn-xs btn-default" data-action="none">${__("Unselect All")}</button>
				<span class="text-muted ta-bwo-count"></span>
			</div>
			<div class="ta-bwo-list" style="display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); column-gap:16px; align-content:start; max-height:50vh; overflow-y:auto; overflow-x:hidden;">${options
				.map(
					(o, i) => `<label style="display:flex; gap:6px; align-items:flex-start; min-width:0; margin:0 0 6px; overflow-wrap:anywhere;">
						<input type="checkbox" data-index="${i}" ${o.checked ? "checked" : ""} style="margin-top:3px;">
						<span>${o.label}</span></label>`,
				)
				.join("")}</div>`);
		const boxes = [...$parent[0].querySelectorAll(".ta-bwo-list input[type=checkbox]")];
		const rows = boxes.map((box) => box.closest("label"));
		const shown = boxes.map(() => true);
		const $count = $parent.find(".ta-bwo-count");
		const count = () => {
			const ticked = boxes.filter((box) => box.checked).length;
			$count.text(__("{0} ticked · {1} shown", [ticked, shown.filter(Boolean).length]));
		};
		$parent.on("change", ".ta-bwo-list input", count);
		$parent.on("click", "[data-action]", (e) => {
			e.preventDefault();
			const tick = $(e.currentTarget).attr("data-action") === "all";
			boxes.forEach((box, i) => {
				if (shown[i]) box.checked = tick;
			});
			count();
		});
		count();
		return {
			/** show only ``keep`` (a Set of employees); ticks are kept, shown or not */
			filter(keep) {
				options.forEach((o, i) => {
					shown[i] = keep.has(o.value);
					rows[i].style.display = shown[i] ? "" : "none";
				});
				count();
			},
			/** tick (or untick) these employees */
			tick(values, on = true) {
				options.forEach((o, i) => {
					if (values.has(o.value)) boxes[i].checked = on;
				});
				count();
			},
			/** every ticked employee, including ones a later pick hid */
			checked: () => options.filter((o, i) => boxes[i].checked).map((o) => o.value),
			loading() {
				$parent.find(".ta-bwo-list").css("opacity", 0.4);
			},
		};
	}

	function addBulkWeekOffStyle() {
		if (document.getElementById("ta-bwo-style")) return;
		$("<style id='ta-bwo-style'>")
			.text(
				`.selectable-item .ta-bwo-check {
					display: inline-flex; align-items: center; justify-content: center;
					width: 14px; height: 14px; margin-right: 8px; vertical-align: -2px;
					border: 1px solid var(--gray-500); border-radius: 4px; background: transparent;
				}
				/* Frappe's own checkbox colours, which follow the light and dark theme;
				   the tick takes the panel colour so it contrasts with either */
				.selectable-item.selected .ta-bwo-check {
					background-color: var(--primary); background-image: var(--checkbox-gradient);
					border-color: var(--primary);
				}
				.selectable-item.selected .ta-bwo-check::after {
					content: ""; width: 4px; height: 8px; margin-top: -2px;
					border: solid var(--fg-color); border-width: 0 2px 2px 0; transform: rotate(45deg);
				}
				.selectable-item:has(.ta-bwo-check) .multiselect-check { display: none; }`,
			)
			.appendTo(document.head);
	}

	function openBulkWeekOffDialog(report, company, options, details, names = {}) {
		addBulkWeekOffStyle();
		const esc = frappe.utils.escape_html;
		let people = {};
		const info = (e) => people[e] || {};
		const choices = (key) =>
			[""].concat([...new Set(options.map((o) => info(o.value)[key]).filter(Boolean))].sort());

		let dialog;
		let list;
		const picks = (fieldname) =>
			new Set(dialog ? [].concat(dialog.get_value(fieldname) || []).filter(Boolean) : []);
		/** whether employee ``e`` matches the picks, leaving out ``skip`` so a
		 * pick's own choices are not narrowed by itself */
		const matches = (e, skip) => {
			const unit = details.unit_label && dialog ? dialog.get_value("unit") : "";
			const designations = picks("designation");
			const employees = picks("employee");
			return (
				(skip === "unit" || !unit || info(e).unit === unit) &&
				(skip === "designation" || !designations.size || designations.has(info(e).designation)) &&
				(skip === "employee" || !employees.size || employees.has(e))
			);
		};
		const applyFilters = () => {
			if (!dialog || !list) return;
			const unit = details.unit_label ? dialog.get_value("unit") : "";
			// the picks only narrow what is shown; ticking is left to the user
			list.filter(new Set(options.map((o) => o.value).filter((e) => matches(e))));
		};

		// (re)build the list and the Unit / Designation choices from
		// ``options`` and ``details``
		const fill = () => {
			people = details.employees || {};
			// name, payroll number and unit; designation is the filter above
			options.forEach((o) => {
				const extra = [info(o.value).payroll || o.value, info(o.value).unit].filter(Boolean).map(esc);
				o.label = `${esc(o.name || o.value)} <span class="text-muted">${extra.join(" · ")}</span>`;
			});
			if (!dialog) return;
			// a pick the new list has no employee for is cleared
			const keepPick = (fieldname) => {
				const field = dialog.get_field(fieldname);
				if (!field) return;
				const was = dialog.get_value(fieldname);
				if (field.df.fieldtype === "Select") {
					field.df.options = choices(fieldname);
					field.refresh();
				}
				const have = fieldname === "employee" ? options.map((o) => o.value) : choices(fieldname);
				if (Array.isArray(was)) {
					const kept = was.filter((v) => have.includes(v));
					if (kept.length !== was.length) field.set_value(kept);
				} else if (was && !have.includes(was)) field.set_value("");
			};
			keepPick("unit");
			keepPick("designation");
			keepPick("employee");
			list = employeeChecklist(dialog.get_field("employees_html").$wrapper, options);
			pickedEmployees = new Set();
			tickPickedEmployees();
			resize();
			applyFilters();
		};
		const resize = () =>
			sizeBulkWeekOffColumns(dialog, {
				company: names.company || [],
				unit: choices("unit"),
				designation: choices("designation"),
				employee: options.map((o) => o.name || o.value),
				holiday_list: names.holiday_list || [],
				from_date: [frappe.datetime.str_to_user("2026-12-31")],
				to_date: [frappe.datetime.str_to_user("2026-12-31")],
			});
		fill();

		const filters = [
			{
				fieldtype: "Link",
				fieldname: "company",
				label: __("Company"),
				options: "Company",
				default: company,
				onchange() {
					const picked = dialog.get_value("company") || "";
					if (picked === company) return;
					company = picked;
					list && list.loading();
					loadBulkWeekOffEmployees(report, company).then((loaded) => {
						options = loaded.options;
						details = loaded.details;
						fill();
					});
				},
			},
		];
		// searchable, offering only what the listed employees have
		const pick = (fieldname, label, doctype) =>
			doctype
				? {
						fieldtype: "Link",
						fieldname,
						label,
						options: doctype,
						get_query: () => ({ filters: { name: ["in", choices(fieldname).filter(Boolean)] } }),
						onchange: () => applyFilters(),
					}
				: { fieldtype: "Select", fieldname, label, options: choices(fieldname), onchange: () => applyFilters() };
		if (details.unit_label) {
			filters.push(
				Object.assign(pick("unit", details.unit_label, details.unit_doctype), {
					default: report.get_filter_value("unit_division") || "",
				}),
			);
		}
		// several at once, searched in the popup's own list
		const MATCHES_SHOWN = 50;
		const search = (items, txt) => {
			const words = (txt || "").toLowerCase().split(/\s+/).filter(Boolean);
			return items
				.filter((item) => {
					const text = `${item.label} ${item.description}`.replace(/<[^>]*>/g, "").toLowerCase();
					return words.every((w) => text.includes(w));
				})
				.slice(0, MATCHES_SHOWN);
		};
		filters.push({
			fieldtype: "MultiSelectList",
			fieldname: "designation",
			label: __("Designation"),
			// the designations of the employees the Unit and Employee picks leave
			get_data: (txt) =>
				search(
					[
						...new Set(
							options
								.filter((o) => matches(o.value, "designation") || picks("designation").has(info(o.value).designation))
								.map((o) => info(o.value).designation)
								.filter(Boolean),
						),
					]
						.sort()
						.map((d) => ({ value: d, label: `<span class="ta-bwo-check"></span>${esc(d)}`, description: "" })),
					txt,
				),
			onchange: () => applyFilters(),
		});
		// employees picked in the Employee filter are ticked in the list, and
		// untick when taken out of it
		let pickedEmployees = new Set();
		const tickPickedEmployees = () => {
			if (!list) return;
			const now = picks("employee");
			list.tick(new Set([...now].filter((e) => !pickedEmployees.has(e))), true);
			list.tick(new Set([...pickedEmployees].filter((e) => !now.has(e))), false);
			pickedEmployees = now;
		};
		filters.push({
			fieldtype: "MultiSelectList",
			fieldname: "employee",
			label: __("Employee"),
			// the employees the Unit and Designation picks leave
			get_data: (txt) =>
				search(
					options.filter((o) => matches(o.value, "employee") || picks("employee").has(o.value)).map((o) => ({
						value: o.value,
						// a checkbox before the name, ticked while selected (styled below)
						label: `<span class="ta-bwo-check"></span>${esc(o.name || o.value)}`,
						description: esc([info(o.value).payroll || o.value, info(o.value).unit].filter(Boolean).join(" · ")),
					})),
					txt,
				),
			onchange: () => {
				tickPickedEmployees();
				applyFilters();
			},
		});

		dialog = new frappe.ui.Dialog({
			title: __("Bulk Week Off"),
			size: "extra-large",
			fields: [
				// one row of filters (Company, Unit, Designation, Employee), then
				// one of Week Off, Start Date, End Date, each field its column's width
				...filters.flatMap((df, i) => (i ? [{ fieldtype: "Column Break" }, df] : [df])),
				{ fieldtype: "Section Break" },
				{
					fieldtype: "Link",
					fieldname: "holiday_list",
					label: __("Week Off"),
					options: "Holiday List",
					reqd: 1,
				},
				{ fieldtype: "Column Break" },
				{ fieldtype: "Date", fieldname: "from_date", label: __("Start Date"), reqd: 1 },
				{ fieldtype: "Column Break" },
				{ fieldtype: "Date", fieldname: "to_date", label: __("End Date") },
				{ fieldtype: "Section Break", label: __("Employees") },
				{ fieldtype: "HTML", fieldname: "employees_html" },
			],
			primary_action_label: __("Submit"),
			primary_action(values) {
				const employees = list.checked();
				if (!employees.length) {
					frappe.msgprint(__("Tick at least one employee."));
					return;
				}
				if (values.to_date && values.to_date < values.from_date) {
					frappe.msgprint(__("End Date cannot be before Start Date."));
					return;
				}
				const args = {
					company,
					holiday_list: values.holiday_list,
					from_date: values.from_date,
					to_date: values.to_date || null,
					employees,
				};
				frappe
					.call({ method: `${BWO}.preview_from_sheet`, args, freeze: true })
					.then((r) =>
						upande_ta.holiday_overlap.confirm(
							(r && r.message) || {},
							__("Submit and put {0} employee(s) on {1}?", [
								employees.length,
								esc(values.holiday_list),
							]),
						),
					)
					.then(() =>
						frappe.call({
							method: `${BWO}.submit_from_sheet`,
							type: "POST",
							args,
							freeze: true,
						}),
					)
					.then((r) => {
						dialog.hide();
						showBulkWeekOffResult((r && r.message) || {});
						report.refresh();
					})
					.catch(() => {});
			},
		});
		list = employeeChecklist(dialog.get_field("employees_html").$wrapper, options);
		dialog.show();
		resize();
		applyFilters();
	}

	function showBulkWeekOffResult(result) {
		const esc = frappe.utils.escape_html;
		const link = (doctype, name) =>
			`<a href="/app/${frappe.router.slug(doctype)}/${encodeURIComponent(name)}" target="_blank">${esc(name)}</a>`;
		const rows = (result.rows || [])
			.map(
				(r) => `<tr><td>${esc(r.employee_name || r.employee)}</td><td>${esc(__(r.change || ""))}</td>
					<td>${r.assignment ? link("Holiday List Assignment", r.assignment) : ""}</td>
					<td>${(r.cancelled || "")
						.split(", ")
						.filter(Boolean)
						.map((n) => link("Holiday List Assignment", n))
						.join(", ")}</td>
					<td>${r.returned ? link("Holiday List Assignment", r.returned) : ""}</td></tr>`,
			)
			.join("");
		frappe.msgprint({
			title: __("Bulk Week Off {0}", [esc(result.name || "")]),
			indicator: "green",
			wide: true,
			message: `${link("Bulk Week Off", result.name)}
				<table class="table table-bordered table-sm" style="margin-top:8px">
				<thead><tr><th>${__("Employee")}</th><th>${__("Change")}</th><th>${__("Assignment")}</th><th>${__("Cancelled")}</th><th>${__("Back On")}</th></tr></thead>
				<tbody>${rows}</tbody></table>`,
		});
	}

	function shiftScheduleHtml(schedule) {
		const ranges = (schedule && schedule.ranges) || [];
		if (!ranges.length) return "";
		const day = (d) => frappe.datetime.str_to_user(d);
		const rows = ranges
			.map((r) => {
				const shift = r.shift_type ? frappe.utils.escape_html(r.shift_type) : "—";
				const link = r.assignment
					? `<a href="/app/shift-assignment/${encodeURIComponent(r.assignment)}" target="_blank">${frappe.utils.escape_html(r.assignment)}</a>`
					: `<span class="text-muted">${__("Default")}</span>`;
				const startDate = r.assignment ? day(r.start_date) : "";
				const endDate = r.assignment ? (r.end_date ? day(r.end_date) : __("Open")) : "";
				return `<tr><td>${shift}</td><td>${startDate}</td><td>${endDate}</td><td>${link}</td></tr>`;
			})
			.join("");
		return `<table class="table table-bordered table-sm" style="margin:0">
			<thead><tr><th>${__("Shift")}</th><th>${__("Start Date")}</th><th>${__("End Date")}</th><th>${__("Assignment")}</th></tr></thead>
			<tbody>${rows}</tbody></table>`;
	}

	function showAssignHolidayListDialog(report, row, date) {
		const dialog = new frappe.ui.Dialog({
			title: __("Assign Holiday List"),
			fields: [
				{
					fieldtype: "Data",
					fieldname: "employee",
					label: __("Employee"),
					read_only: 1,
					default: `${row.employee_name || ""} (${row.employee})`,
				},
				{ fieldtype: "Column Break" },
				{
					fieldtype: "Date",
					fieldname: "from_date",
					label: __("From Date"),
					reqd: 1,
					default: date,
				},
				{ fieldtype: "Section Break" },
				{
					fieldtype: "Link",
					fieldname: "holiday_list",
					label: __("Holiday List"),
					options: "Holiday List",
					reqd: 1,
				},
			],
			primary_action_label: __("Assign Holiday List"),
			primary_action(values) {
				frappe
					.call({
						method: ASSIGN_HOLIDAY_LIST_METHOD,
						type: "POST",
						args: {
							employee: row.employee,
							holiday_list: values.holiday_list,
							from_date: values.from_date,
						},
						freeze: true,
					})
					.then((r) => {
						const result = (r && r.message) || {};
						dialog.hide();
						frappe.msgprint({
							title: __("Holiday List Assigned"),
							indicator: "green",
							message: [
								__("{0}: {1} from {2}.", [
									frappe.utils.escape_html(row.employee_name || row.employee),
									frappe.utils.escape_html(values.holiday_list),
									frappe.datetime.str_to_user(values.from_date),
								]),
								...(result.created || []),
							].join("<br>"),
						});
						report.refresh();
					});
			},
		});
		dialog.show();
	}

	/** The weekdays in order from System Settings' First Day of the Week. */
	function weekOrder() {
		let first = 1; // Monday
		try {
			const index = frappe.datetime.get_first_day_of_the_week_index();
			if (index >= 0) first = index;
		} catch (e) {
			// an older desk without the helper: Monday
		}
		return WEEKDAYS.map((day, i) => WEEKDAYS[(first + i) % 7]);
	}

	function showWeekOffDialog(report, row, date, isWeekOff) {
		const week = weekOrder();
		const weekday = WEEKDAYS[new Date(`${date}T00:00:00`).getDay()];
		const who = frappe.utils.escape_html(row.employee_name || row.employee);

		// no End Date: open-ended, the week off runs on from the date
		const run = (method, values, done, args = {}) => {
			if (values.to_date && values.to_date < date) {
				frappe.msgprint(
					__("End Date cannot be before {0}.", [frappe.datetime.str_to_user(date)]),
				);
				return;
			}
			frappe
				.call({
					method,
					type: "POST",
					args: Object.assign(
						{ employee: row.employee, from_date: date, to_date: values.to_date || null },
						args,
					),
					freeze: true,
				})
				.then((r) => {
					const result = (r && r.message) || {};
					dialog.hide();
					const range = {
						from_date: result.from_date || date,
						to_date: values.to_date ? result.to_date || values.to_date : null,
					};
					const lines = [done(range)];
					if (result.restored_to && range.to_date) {
						lines.push(
							__("Back on {0} from {1}.", [
								frappe.utils.escape_html(result.restored_to),
								frappe.datetime.str_to_user(
									frappe.datetime.add_days(range.to_date, 1),
								),
							]),
						);
					}
					if ((result.created || []).length) lines.push(result.created.join(", "));
					if ((result.absent_removed || []).length) {
						lines.push(
							__("Absent removed on: {0}", [
								result.absent_removed
									.map((d) => frappe.datetime.str_to_user(d))
									.join(", "),
							]),
						);
					}
					if ((result.absent_on_week_off || []).length) {
						lines.push(
							__("Still marked Absent on: {0}", [
								result.absent_on_week_off
									.map((d) => frappe.datetime.str_to_user(d))
									.join(", "),
							]),
						);
					}
					frappe.msgprint({
						title: __("Week Off Updated"),
						indicator: "green",
						message: lines.join("<br>"),
					});
					report.refresh();
				});
		};

		const span = (range) => [
			frappe.datetime.str_to_user(range.from_date),
			range.to_date ? frappe.datetime.str_to_user(range.to_date) : "",
		];

		const dialog = new frappe.ui.Dialog({
			title: __("Week Off"),
			size: "large",
			fields: [
				{
					fieldtype: "Data",
					fieldname: "employee",
					label: __("Employee"),
					read_only: 1,
					default: `${row.employee_name || ""} (${row.employee})`,
				},
				{ fieldtype: "Column Break" },
				{
					fieldtype: "Date",
					fieldname: "from_date",
					label: __("From Date"),
					read_only: 1,
					default: date,
				},
				{ fieldtype: "Date", fieldname: "to_date", label: __("End Date") },
				{ fieldtype: "Section Break" },
				{
					fieldtype: "MultiCheck",
					fieldname: "week_off_days",
					label: __("Week Off Days"),
					// one row, in the site's week order
					columns: 7,
					sort_options: false,
					options: week.map((day) => ({
						label: __(day),
						value: day,
						checked: day === weekday,
					})),
				},
			],
			primary_action_label: __("Change Week Off"),
			primary_action(values) {
				weekOffAction(CHANGE_WEEK_OFF_METHOD, values, [
					"{0}: {1} week off from {2} to {3}.",
					"{0}: {1} week off from {2}.",
				]);
			},
		});

		// ``messages``: [with an End Date, open-ended]
		const weekOffAction = (method, values, messages) => {
			const days = values.week_off_days || [];
			if (!days.length) {
				frappe.msgprint(__("Tick at least one Week Off Day."));
				return;
			}
			const ordered = week.filter((day) => days.includes(day));
			run(
				method,
				values,
				(v) =>
					__(v.to_date ? messages[0] : messages[1], [
						who,
						ordered.map((day) => __(day)).join(" & "),
						...span(v),
					]),
				{ weekdays: JSON.stringify(ordered) },
			);
		};

		dialog.add_custom_action(__("Add Week Off"), () =>
			weekOffAction(
				ADD_WEEK_OFF_METHOD,
				dialog.get_values(true),
				[
					"{0}: {1} added as a week off from {2} to {3}.",
					"{0}: {1} added as a week off from {2}.",
				],
			),
		);
		dialog.add_custom_action(__("Remove Week Off"), () =>
			weekOffAction(
				REMOVE_WEEK_OFF_METHOD,
				dialog.get_values(true),
				[
					"{0}: no {1} week off from {2} to {3}.",
					"{0}: no {1} week off from {2}.",
				],
			),
		);
		// the days on one row, each as wide as its name: MultiCheck's equal
		// grid columns are narrower than "Wednesday" and break it in two
		const days = dialog.get_field("week_off_days");
		if (days && days.$checkbox_area) {
			days.$checkbox_area.css({
				display: "flex",
				flexWrap: "wrap",
				justifyContent: "space-between",
				columnGap: "16px",
				rowGap: "4px",
			});
			days.$checkbox_area.find(".checkbox, label").css({ whiteSpace: "nowrap", margin: 0 });
		}
		dialog.show();
	}

	/** The turns a rotation makes, as the server builds them: calendar weeks
	 * Monday to Sunday, `weeks` each, the first ending on the Sunday of
	 * `from`'s week; back-to-back turns of one shift merge. */
	function rotationBlocks(from, to, shifts, weeks) {
		const blocks = [];
		if (!from || !to || to < from || !shifts.length) return blocks;
		let start = from;
		for (let turn = 0; start <= to && turn < 500; turn++) {
			const weekday = (new Date(`${start}T00:00:00`).getDay() + 6) % 7;
			let end = frappe.datetime.add_days(start, 6 - weekday + 7 * (weeks - 1));
			if (end > to) end = to;
			const shift = shifts[turn % shifts.length];
			const last = blocks[blocks.length - 1];
			if (last && last.shift === shift) last.to = end;
			else blocks.push({ from: start, to: end, shift });
			start = frappe.datetime.add_days(end, 1);
		}
		return blocks;
	}

	/** `after`: what the employee is on from the day after the End Date —
	 * `{ from, to, shift }`, `to` empty when that assignment is open-ended. */
	function rotationPreviewHtml(blocks, after) {
		if (!blocks.length) return "";
		const day = (d) => frappe.datetime.str_to_user(d);
		const line = (b, cls = "") =>
			`<tr class="${cls}"><td>${day(b.from)}</td><td>${b.to ? day(b.to) : __("Open")}</td><td>${frappe.utils.escape_html(b.shift)}</td></tr>`;
		const rows =
			blocks.map((b) => line(b)).join("") +
			(after && after.shift ? line(after, "text-muted") : "");
		return `<table class="table table-bordered table-sm" style="margin:0">
			<thead><tr><th>${__("From")}</th><th>${__("To")}</th><th>${__("Shift")}</th></tr></thead>
			<tbody>${rows}</tbody></table>`;
	}

	function showShiftDialog(report, row) {
		const who = frappe.utils.escape_html(row.employee_name || row.employee);
		const day = (d) => frappe.datetime.str_to_user(d);
		const dates = (d) => (d || []).map(day).join(", ");
		let dialog;
		let current = null;
		let changed = false;
		let saving = false;
		let autoFrom = null;
		const today = frappe.datetime.get_today();

		const rotationShifts = () =>
			((dialog && dialog.get_value("rotation")) || [])
				.map((r) => r.shift_type)
				.filter(Boolean);

		const updatePreview = () => {
			if (!dialog) return;
			dialog.refresh_dependency();
			const rotation = rotationShifts();
			const from_date = dialog.get_value("from_date");
			// a rotation runs from this week; a single shift from where the last entry ends
			if (rotation.length && from_date === autoFrom && autoFrom !== today) {
				autoFrom = today;
				dialog.set_value("from_date", today);
				return;
			}
			const shift_type = dialog.get_value("shift_type");
			const $preview = dialog.get_field("rotation_preview").$wrapper;
			if (dialog.get_value("open_ended")) {
				$preview.html(
					from_date && shift_type
						? rotationPreviewHtml([{ from: from_date, to: "", shift: shift_type }], null)
						: "",
				);
				return;
			}
			const to_date = dialog.get_value("to_date");
			const blocks = rotationBlocks(
				from_date,
				to_date,
				[shift_type, ...rotation].filter(Boolean),
				rotation.length
					? Math.max(cint(dialog.get_value("weeks_per_shift")) || 1, 1)
					: 9999,
			);
			$preview.html(rotationPreviewHtml(blocks, afterCache[to_date]));
			if (!blocks.length || to_date in afterCache) return;

			const next = frappe.datetime.add_days(to_date, 1);
			frappe
				.call({
					method: SHIFT_SCHEDULE_METHOD,
					args: { employee: row.employee, from_date: next, days: 1 },
				})
				.then((r) => {
					const range = ((r && r.message && r.message.ranges) || [])[0] || {};
					afterCache[to_date] = {
						from: next,
						to: range.end_date || "",
						shift: range.shift_type,
					};
					if (dialog.get_value("to_date") === to_date) {
						$preview.html(rotationPreviewHtml(blocks, afterCache[to_date]));
					}
				});
		};
		// End Date -> what follows it; cleared whenever the schedule is saved
		let afterCache = {};

		let previewTimer = null;
		const schedulePreview = () => {
			clearTimeout(previewTimer);
			previewTimer = setTimeout(updatePreview, 250);
		};

		const loadSchedule = () =>
			frappe
				.call({
					method: SHIFT_SCHEDULE_METHOD,
					args: { employee: row.employee, days: SHIFT_SCHEDULE_DAYS },
				})
				.then((r) => {
					const schedule = (r && r.message) || {};
					current = schedule.current || null;
					dialog.get_field("shift_schedule").$wrapper.html(shiftScheduleHtml(schedule));
					if (schedule.next_from) {
						autoFrom = schedule.next_from;
						return dialog.set_value("from_date", schedule.next_from);
					}
				});

		const resetEntry = () => {
			dialog.set_value("shift_type", "");
			dialog.set_value("open_ended", 0);
			const rotation = dialog.get_field("rotation");
			rotation.df.data = [];
			rotation.grid.refresh();
			schedulePreview();
		};

		dialog = new frappe.ui.Dialog({
			title: __("Shift"),
			size: "large",
			fields: [
				{
					fieldtype: "Data",
					fieldname: "employee",
					label: __("Employee"),
					read_only: 1,
					default: `${row.employee_name || ""} (${row.employee})`,
				},
				{ fieldtype: "Section Break" },
				{ fieldtype: "HTML", fieldname: "shift_schedule" },
				{ fieldtype: "Section Break" },
				{
					fieldtype: "Link",
					fieldname: "shift_type",
					label: __("Shift Type"),
					options: "Shift Type",
					// a rotation names its own shifts
					mandatory_depends_on: "eval:!(doc.rotation || []).some((r) => r.shift_type)",
					get_query: () => ({
						filters: current ? { name: ["!=", current.shift_type] } : {},
					}),
					change: schedulePreview,
				},
				{ fieldtype: "Column Break" },
				{
					fieldtype: "Date",
					fieldname: "from_date",
					label: __("From Date"),
					reqd: 1,
					change: () => {
						const from_date = dialog && dialog.get_value("from_date");
						if (from_date) {
							dialog.set_value(
								"to_date",
								frappe.datetime.add_days(from_date, SHIFT_SCHEDULE_DAYS - 1),
							);
						}
						schedulePreview();
					},
				},
				{
					fieldtype: "Check",
					fieldname: "open_ended",
					label: __("Open (no end date)"),
					change: schedulePreview,
				},
				{
					fieldtype: "Date",
					fieldname: "to_date",
					label: __("End Date"),
					depends_on: "eval:!doc.open_ended",
					mandatory_depends_on: "eval:!doc.open_ended",
					change: schedulePreview,
				},
				{ fieldtype: "Section Break", depends_on: "eval:!doc.open_ended" },
				{
					fieldtype: "Table",
					fieldname: "rotation",
					label: __("Rotate With"),
					in_place_edit: true,
					data: [],
					fields: [
						{
							fieldtype: "Link",
							fieldname: "shift_type",
							label: __("Shift Type"),
							options: "Shift Type",
							in_list_view: 1,
							columns: 10,
							reqd: 1,
							// fires once the picked shift is stored on the row
							onchange: () => schedulePreview(),
						},
					],
				},
				{
					fieldtype: "Int",
					fieldname: "weeks_per_shift",
					label: __("Weeks per Shift"),
					default: 1,
					depends_on: "eval:!doc.open_ended && (doc.rotation || []).some((r) => r.shift_type)",
					change: schedulePreview,
				},
				{ fieldtype: "HTML", fieldname: "rotation_preview" },
			],
			primary_action_label: __("Change Shift"),
			primary_action(values) {
				if (saving) return;
				const open_ended = values.open_ended ? 1 : 0;
				const rotation = open_ended
					? []
					: (values.rotation || []).map((r) => r.shift_type).filter(Boolean);
				if (!values.shift_type && !rotation.length) {
					dialog.get_field("shift_type").$input.focus();
					return;
				}
				if (!open_ended && values.to_date < values.from_date) {
					frappe.msgprint(__("End Date cannot be before {0}.", [day(values.from_date)]));
					return;
				}
				saving = true;
				dialog.disable_primary_action();
				frappe
					.call({
						method: CHANGE_SHIFT_METHOD,
						type: "POST",
						args: {
							employee: row.employee,
							from_date: values.from_date,
							to_date: open_ended ? "" : values.to_date,
							shift_type: values.shift_type || "",
							rotation: JSON.stringify(rotation),
							weeks_per_shift: values.weeks_per_shift || 1,
							open_ended,
						},
					})
					.then((r) => {
						const result = (r && r.message) || {};
						changed = true;
						const lines = [
							...(result.blocks || []).map((b) =>
								b.to_date
									? __("{0}: {1} from {2} to {3}.", [
											who,
											frappe.utils.escape_html(b.shift_type),
											day(b.from_date),
											day(b.to_date),
										])
									: __("{0}: {1} from {2}, no end date.", [
											who,
											frappe.utils.escape_html(b.shift_type),
											day(b.from_date),
										]),
							),
							result.restored_to &&
								__("Back on {0} from {1}.", [
									frappe.utils.escape_html(result.restored_to),
									day(frappe.datetime.add_days(values.to_date, 1)),
								]),
							(result.absent_removed || []).length &&
								__("Absent removed on: {0}", [dates(result.absent_removed)]),
							(result.attendance_on_other_shift || []).length &&
								__("Still marked under another shift on: {0}", [
									dates(result.attendance_on_other_shift),
								]),
						];
						frappe.show_alert(
							{ message: lines.filter(Boolean).join("<br>"), indicator: "green" },
							10,
						);
						afterCache = {};
						resetEntry();
						return loadSchedule();
					})
					.always(() => {
						saving = false;
						dialog.enable_primary_action();
					});
			},
			secondary_action_label: __("Close"),
			secondary_action() {
				dialog.hide();
			},
			on_hide() {
				if (!changed) return;
				changed = false;
				// after the modal has finished closing: an error thrown inside
				// Bootstrap's hide event stops the close and leaves it stuck open
				setTimeout(() => {
					try {
						report.refresh();
					} catch (e) {
						console.warn("[MAS shift refresh]", e);
					}
				}, 300);
			},
		});
		// desk caps a grid's last column at 30px for the row's edit button,
		// which a dialog grid does not have, so Shift Type would be that column
		dialog.$wrapper.addClass("ta-shift-dialog");
		if (!document.getElementById("ta-shift-dialog-style")) {
			$("<style id='ta-shift-dialog-style'>")
				.text(
					`.ta-shift-dialog .form-grid .grid-row > .row .col.grid-static-col[data-fieldname="shift_type"] {
						max-width: none; min-width: 0; flex: 1 1 auto;
					}`,
				)
				.appendTo(document.head);
		}
		dialog.show();
		// rows added, picked or deleted in Rotate With
		$(dialog.get_field("rotation").grid.wrapper).on(
			"change input click awesomplete-selectcomplete",
			schedulePreview,
		);
		loadSchedule();
	}

	function patchPrototype() {
		const QR = frappe.views && frappe.views.QueryReport;
		if (!QR || !QR.prototype) return false;
		if (QR.prototype.__ta_mas_patched) return true;

		const origPrepareColumns = QR.prototype.prepare_columns;
		QR.prototype.prepare_columns = function (columns) {
			try {
				if (this.report_name === REPORT && this.report_settings) {
					this.report_settings.formatter = leaveColorFormatter;

					if (!this.report_settings.__ta_gdo) {
						const origGDO = this.report_settings.get_datatable_options;
						this.report_settings.get_datatable_options = function (options) {
							options = origGDO ? origGDO(options) || options : options;
							options.saveSorting = false;
							options.events = Object.assign({}, options.events, {
								onSortColumn: onSortColumnPin,
							});
							return options;
						};
						this.report_settings.__ta_gdo = true;
					}
				}
			} catch (e) {
				// never break the report over a decoration
			}
			return origPrepareColumns.apply(this, arguments);
		};

		const origSetupFilters = QR.prototype.setup_filters;
		QR.prototype.setup_filters = function () {
			if (this.report_name === REPORT) addExtraFilters(this.report_settings);
			const out = origSetupFilters.apply(this, arguments);
			if (this.report_name === REPORT) {
				clearUnitOnCompanyChange(this);
				applyPayrollOnCompanyChange(this);
				applyPayrollOnOpen(this);
				ensureYearOnModeChange(this);
				clampDateRange(this);
				ensureYear(this);
				refreshStalePayrollPeriod(this);
			}
			return out;
		};

		// The first run of the sheet is the safest moment to switch a
		// single-company user onto their payroll period: every onload and
		// remembered filter has been applied by then.
		const origRefresh = QR.prototype.refresh;
		QR.prototype.refresh = function () {
			// before the run: a run stopped by a missing filter never reaches
			// the step that fills Actions, and Actions stays hidden while empty
			if (this.report_name === REPORT) addBulkWeekOffButton(this);
			if (this.report_name === REPORT && !this.__ta_payroll_checked) {
				this.__ta_payroll_checked = true;
				try {
					if (
						this.get_filter_value("company") &&
						this.get_filter_value("filter_based_on") !== "Date Range"
					) {
						applyPayrollDefaults(this);
					}
				} catch (e) {
					console.warn("[MAS payroll first run]", e);
				}
			}
			return origRefresh.apply(this, arguments);
		};

		// the report clears its toolbar on load and fills Actions here, with
		// or without data, so Bulk Week Off goes in alongside
		const origCardButton = QR.prototype.add_card_button_to_toolbar;
		QR.prototype.add_card_button_to_toolbar = function () {
			const out = origCardButton ? origCardButton.apply(this, arguments) : undefined;
			if (this.report_name === REPORT) addBulkWeekOffButton(this);
			return out;
		};

		const origRender = QR.prototype.render_datatable;
		QR.prototype.render_datatable = function () {
			const out = origRender.apply(this, arguments);
			if (this.report_name === REPORT) {
				bindWeekOffChange(this);
				installSummaryObserver(this);
				styleTotalColumns(this);
				setTimeout(() => {
					markSummaryRows(this);
					styleTotalColumns(this);
				}, 50);
			}
			return out;
		};

		QR.prototype.__ta_mas_patched = true;

		try {
			const cur = frappe.query_report;
			if (cur && cur.report_name === REPORT) {
				if (cur.report_settings) cur.report_settings.formatter = leaveColorFormatter;
				if (cur.datatable && cur.data) cur.render_datatable();
			}
		} catch (e) {
			/* ignore */
		}

		return true;
	}

	if (!patchPrototype()) {
		const poll = setInterval(function () {
			if (patchPrototype()) clearInterval(poll);
		}, 300);
		setTimeout(function () {
			clearInterval(poll);
		}, 60000);
	}
})();
