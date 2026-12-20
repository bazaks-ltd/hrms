// Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

var in_progress = false;

frappe.provide("erpnext.accounts.dimensions");

frappe.ui.form.on("EOY Bonus Payroll Entry", {
	onload: function (frm) {
		frm.ignore_doctypes_on_cancel_all = ["Salary Slip", "Journal Entry"];

		if (!frm.doc.posting_date) {
			frm.doc.posting_date = frappe.datetime.nowdate();
		}
		frm.toggle_reqd(["payroll_frequency"], !frm.doc.salary_slip_based_on_timesheet);

		erpnext.accounts.dimensions.setup_dimension_filters(frm, frm.doctype);
		frm.events.department_filters(frm);
		frm.events.payroll_payable_account_filters(frm);

		frappe.realtime.off("completed_salary_slip_creation");
		frappe.realtime.on("completed_salary_slip_creation", function () {
			frm.reload_doc();
		});

		frappe.realtime.off("completed_salary_slip_submission");
		frappe.realtime.on("completed_salary_slip_submission", function () {
			frm.reload_doc();
		});
	},

	department_filters: function (frm) {
		frm.set_query("department", function () {
			return {
				filters: {
					company: frm.doc.company,
				},
			};
		});
	},

	payroll_payable_account_filters: function (frm) {
		frm.set_query("payroll_payable_account", function () {
			return {
				filters: {
					company: frm.doc.company,
					root_type: "Liability",
					is_group: 0,
				},
			};
		});
	},

	refresh: function (frm) {
		if (frm.doc.status === "Queued") frm.page.btn_secondary.hide();

		if (frm.doc.docstatus === 0 && !frm.is_new()) {
			frm.page.clear_primary_action();
			frm.add_custom_button(__("Get Employees"), function () {
				frm.events.get_employee_details(frm);
			}).toggleClass("btn-primary", !(frm.doc.employees || []).length);
		}

		if (
			(frm.doc.employees || []).length &&
			!frappe.model.has_workflow(frm.doctype) &&
			!cint(frm.doc.salary_slips_created) &&
			frm.doc.docstatus != 2
		) {
			if (frm.doc.docstatus == 0 && !frm.is_new()) {
				frm.page.clear_primary_action();
				frm.page.set_primary_action(__("Create Salary Slips"), () => {
					frm.save("Submit").then(() => {
						console.log("saved");
						frm.page.clear_primary_action();
						frm.refresh();
					});
				});
			} else if (frm.doc.docstatus == 1 && frm.doc.status == "Failed") {
				frm.add_custom_button(__("Create Salary Slips"), function () {
					frm.call("create_salary_slips");
				}).addClass("btn-primary");
			}
		}

		if (frm.doc.docstatus == 1) {
			if (frm.custom_buttons) frm.clear_custom_buttons();
			frm.events.add_context_buttons(frm);
		}

		if (frm.doc.status == "Failed" && frm.doc.error_message) {
			const issue = `<a id="jump_to_error" style="text-decoration: underline;">issue</a>`;
			let process = cint(frm.doc.salary_slips_created) ? "submission" : "creation";

			frm.dashboard.set_headline(
				__("Salary Slip {0} failed. You can resolve the {1} and retry {0}.", [
					process,
					issue,
				])
			);

			$("#jump_to_error").on("click", (e) => {
				e.preventDefault();
				frm.scroll_to_field("error_message");
			});
		}
	},

	get_employee_details: function (frm) {
		return frappe
			.call({
				doc: frm.doc,
				method: "fill_employee_details",
				freeze: true,
				freeze_message: __("Fetching Employees"),
			})
			.then((r) => {
				if (r.docs?.[0]?.employees) {
					frm.dirty();
					frm.save();
				}

				frm.refresh();

				if (r.docs?.[0]?.validate_attendance) {
					render_employee_attendance(frm, r.message);
				}
				frm.scroll_to_field("employees");
			});
	},

	create_salary_slips: function (frm) {
		frm.call({
			doc: frm.doc,
			method: "run_doc_method",
			args: {
				method: "create_salary_slips",
				dt: "EOY Bonus Payroll Entry",
				dn: frm.doc.name,
			},
		});
	},

	add_context_buttons: function (frm) {
		if (!cint(frm.doc.salary_slips_created)) {
			if (frm.doc.status === "Failed") {
				frm.add_custom_button(__("Create Salary Slips"), function () {
					frm.trigger("create_salary_slips");
				}).addClass("btn-primary");
			}
			return;
		}
		frm.call("get_eoy_actions").then(({ message: s }) => {
			if (!s) return;
			const open_je = (je) => frappe.set_route("Form", "Journal Entry", je.name);
			if (s.draft_slips) {
				frm.add_custom_button(__("Submit Salary Slips"), () => submit_salary_slip(frm)).addClass("btn-primary");
				return;
			}
			if (!s.submitted_slips || s.booked_by_hand) return;
			if (!s.accrual) {
				frm.add_custom_button(__("Create Journal Entry"), () => {
					frm.call({ doc: frm.doc, method: "submit_journal_entry", freeze: true, freeze_message: __("Creating Journal Entry...") })
						.then(({ message }) => message && open_je({ name: message }));
				}).addClass("btn-primary");
				return;
			}
			frm.add_custom_button(__("View Journal Entry"), () => open_je(s.accrual));
			const payments = s.payments || [];
			if (payments.length === 1) {
				frm.add_custom_button(__("View Bank Entry"), () => open_je(payments[0]));
			} else if (payments.length) {
				frm.add_custom_button(__("View Bank Entries ({0})", [payments.length]), () =>
					frappe.set_route("List", "Journal Entry", { user_remark: ["like", `EOY payment ${frm.doc.name}:%`] })
				);
			}
			const any_submitted = payments.some((p) => p.docstatus === 1);
			if (s.accrual.docstatus === 1 && !any_submitted) {
				frm.add_custom_button(
					s.cheque_slips ? __("Cheque Payments ({0})", [s.cheque_slips]) : __("Cheque Payments"),
					() => cheque_payments_dialog(frm)
				);
				frm.add_custom_button(payments.length ? __("Remake Bank Entries") : __("Make Bank Entry"), () =>
					make_bank_entry(frm, payments)
				).addClass("btn-primary");
			}
		});
	},


	setup: function (frm) {
		frm.add_fetch("company", "cost_center", "cost_center");

		frm.set_query("payment_account", function () {
			var account_types = ["Bank", "Cash"];
			return {
				filters: {
					account_type: ["in", account_types],
					is_group: 0,
					company: frm.doc.company,
				},
			};
		});

		frm.set_query("employee", "employees", () => {
			let error_fields = [];
			let mandatory_fields = ["company", "payroll_frequency", "start_date", "end_date"];

			let message = __("Mandatory fields required in {0}", [__(frm.doc.doctype)]);

			mandatory_fields.forEach((field) => {
				if (!frm.doc[field]) {
					error_fields.push(frappe.unscrub(field));
				}
			});

			if (error_fields && error_fields.length) {
				message = message + "<br><br><ul><li>" + error_fields.join("</li><li>") + "</ul>";
				frappe.throw({
					message: message,
					indicator: "red",
					title: __("Missing Fields"),
				});
			}

			return {
				query: "hrms.payroll.doctype.payroll_entry.payroll_entry.employee_query",
				filters: frm.events.get_employee_filters(frm),
			};
		});
	},

	get_employee_filters: function (frm) {
		let filters = {};

		let fields = [
			"company",
			"start_date",
			"end_date",
			"payroll_frequency",
			"payroll_payable_account",
			"currency",
			"department",
			"branch",
			"designation",
			"salary_slip_based_on_timesheet",
			"grade",
		];

		fields.forEach((field) => {
			if (frm.doc[field] || frm.doc[field] === 0) {
				filters[field] = frm.doc[field];
			}
		});

		if (frm.doc.employees) {
			let employees = frm.doc.employees.filter((d) => d.employee).map((d) => d.employee);
			if (employees && employees.length) {
				filters["employees"] = employees;
			}
		}
		return filters;
	},

	payroll_frequency: function (frm) {
		frm.trigger("set_start_end_dates").then(() => {
			frm.events.clear_employee_table(frm);
		});
	},

	company: function (frm) {
		frm.events.clear_employee_table(frm);
		erpnext.accounts.dimensions.update_dimension(frm, frm.doctype);
		frm.trigger("set_payable_account_and_currency");
	},

	set_payable_account_and_currency: function (frm) {
		frappe.db.get_value("Company", { name: frm.doc.company }, "default_currency", (r) => {
			frm.set_value("currency", r.default_currency);
		});
		frappe.db.get_value(
			"Company",
			{ name: frm.doc.company },
			"default_payroll_payable_account",
			(r) => {
				frm.set_value("payroll_payable_account", r.default_payroll_payable_account);
			}
		);
	},

	currency: function (frm) {
		var company_currency;
		if (!frm.doc.company) {
			company_currency = erpnext.get_currency(frappe.defaults.get_default("Company"));
		} else {
			company_currency = erpnext.get_currency(frm.doc.company);
		}
		if (frm.doc.currency) {
			if (company_currency != frm.doc.currency) {
				frappe.call({
					method: "erpnext.setup.utils.get_exchange_rate",
					args: {
						from_currency: frm.doc.currency,
						to_currency: company_currency,
					},
					callback: function (r) {
						frm.set_value("exchange_rate", flt(r.message));
						frm.set_df_property("exchange_rate", "hidden", 0);
						frm.set_df_property(
							"exchange_rate",
							"description",
							"1 " + frm.doc.currency + " = [?] " + company_currency
						);
					},
				});
			} else {
				frm.set_value("exchange_rate", 1.0);
				frm.set_df_property("exchange_rate", "hidden", 1);
				frm.set_df_property("exchange_rate", "description", "");
			}
		}
	},

	department: function (frm) {
		frm.events.clear_employee_table(frm);
	},
	grade: function (frm) {
		frm.events.clear_employee_table(frm);
	},
	designation: function (frm) {
		frm.events.clear_employee_table(frm);
	},

	branch: function (frm) {
		frm.events.clear_employee_table(frm);
	},

	start_date: function (frm) {
		if (!in_progress && frm.doc.start_date) {
			frm.trigger("set_end_date");
		} else {
			// reset flag
			in_progress = false;
		}
		frm.events.clear_employee_table(frm);
	},

	project: function (frm) {
		frm.events.clear_employee_table(frm);
	},

	salary_slip_based_on_timesheet: function (frm) {
		frm.toggle_reqd(["payroll_frequency"], !frm.doc.salary_slip_based_on_timesheet);
		hrms.set_payroll_frequency_to_null(frm);
	},

	set_start_end_dates: function (frm) {
		if (!frm.doc.salary_slip_based_on_timesheet) {
			frappe.call({
				method: "hrms.payroll.doctype.eoy_bonus_payroll_entry.eoy_bonus_payroll_entry.get_start_end_dates",
				args: {
					payroll_frequency: frm.doc.payroll_frequency,
					start_date: frm.doc.posting_date,
				},
				callback: function (r) {
					if (r.message) {
						in_progress = true;
						frm.set_value("start_date", r.message.start_date);
						frm.set_value("end_date", r.message.end_date);
					}
				},
			});
		}
	},

	set_end_date: function (frm) {
		frappe.call({
			method: "hrms.payroll.doctype.eoy_bonus_payroll_entry.eoy_bonus_payroll_entry.get_end_date",
			args: {
				frequency: frm.doc.payroll_frequency,
				start_date: frm.doc.start_date,
			},
			callback: function (r) {
				if (r.message) {
					frm.set_value("end_date", r.message.end_date);
				}
			},
		});
	},

	validate_attendance: function (frm) {
		if (frm.doc.validate_attendance && frm.doc.employees?.length > 0) {
			frappe.call({
				method: "get_employees_with_unmarked_attendance",
				args: {},
				callback: function (r) {
					render_employee_attendance(frm, r.message);
				},
				doc: frm.doc,
				freeze: true,
				freeze_message: __("Validating Employee Attendance..."),
			});
		} else {
			frm.fields_dict.attendance_detail_html.html("");
		}
	},

	clear_employee_table: function (frm) {
		frm.clear_table("employees");
		frm.refresh();
	},
});

// Submit salary slips

const submit_salary_slip = function (frm) {
	frappe.confirm(
		__(
			"Submit all draft salary slips of this bonus run?"
		),
		function () {
			frappe.call({
				method: "submit_salary_slips",
				args: {},
				doc: frm.doc,
				freeze: true,
				freeze_message: __("Submitting Salary Slips..."),
			});
		},
		function () {
			if (frappe.dom.freeze_count) {
				frappe.dom.unfreeze();
			}
			frm.refresh();
		}
	);
};

let make_bank_entry = function (frm, payments) {
	const drafts = (payments || []).filter((p) => p.docstatus === 0);
	frappe.prompt(
		[
			{
				fieldname: "bank_account",
				fieldtype: "Link",
				options: "Account",
				label: __("Pay from bank account"),
				reqd: 1,
				default: frm.doc.payment_account,
				get_query: () => ({ filters: { company: frm.doc.company, account_type: "Bank", is_group: 0 } }),
			},
			{
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"Slips marked as cheque in Cheque Payments get one Bank Entry each, with their cheque number. All other slips are paid together in one bank transfer entry."
				)}${
					drafts.length
						? "<br><b>" + __("The draft bank entries already made ({0}) will be replaced.", [drafts.map((d) => d.name).join(", ")]) + "</b>"
						: ""
				}</p>`,
			},
		],
		(v) => {
			frm.call({ doc: frm.doc, method: "make_bank_entry", args: { bank_account: v.bank_account }, freeze: true, freeze_message: __("Creating Bank Entries...") })
				.then(({ message }) => {
					if (!message || !message.length) return;
					if (message.length === 1) frappe.set_route("Form", "Journal Entry", message[0]);
					else frm.reload_doc();
				});
		},
		drafts.length ? __("Remake Bank Entries") : __("Make Bank Entry"),
		__("Create")
	);
};

let cheque_payments_dialog = function (frm) {
	frm.call("get_cheque_slips").then(({ message }) => {
		if (!message) return;
		const slips = message.slips || [];
		const editable = cint(message.editable);
		// Staff with no bank account on file are ticked by default the first time (nothing marked yet).
		const nothing_marked = !slips.some((s) => cint(s.is_cheque));
		slips.forEach((s) => {
			s._cheque = cint(s.is_cheque) || (nothing_marked && !s.bank_ac_no) ? 1 : 0;
			s._no = s.payment_reference_no || "";
		});
		slips.sort((a, b) => b._cheque - a._cheque || (a.employee_name || "").localeCompare(b.employee_name || ""));

		const d = new frappe.ui.Dialog({
			title: __("Cheque Payments"),
			size: "extra-large",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "intro",
					options: `<p class="text-muted">${__(
						"Tick the staff paid by cheque and type each cheque number. Make Bank Entry then creates one Bank Entry per cheque; everyone else is paid by bank transfer."
					)}${nothing_marked ? " " + __("Staff with no bank account on file are ticked for you.") : ""}</p>`,
				},
				{ fieldtype: "Data", fieldname: "search", label: __("Search staff"), placeholder: __("Name or employee ID") },
				{ fieldtype: "HTML", fieldname: "table" },
			],
			primary_action_label: editable ? __("Save") : null,
			primary_action: editable
				? () => {
						const rows = slips.map((s) => ({ salary_slip: s.name, is_cheque: s._cheque, cheque_no: s._no }));
						const missing = slips.filter((s) => s._cheque && !String(s._no).trim());
						const save = () =>
							frm
								.call({ doc: frm.doc, method: "set_cheque_details", args: { rows }, freeze: true })
								.then(() => {
									d.hide();
									frappe.show_alert({ message: __("Cheque details saved"), indicator: "green" });
									frm.refresh();
								});
						if (missing.length) {
							frappe.confirm(
								__("{0} cheque slips have no cheque number yet. Save anyway? You can add them later.", [missing.length]),
								save
							);
						} else {
							save();
						}
				  }
				: null,
		});

		const esc = frappe.utils.escape_html;
		const $table = $(`<div style="max-height: 60vh; overflow-y: auto;">
			<table class="table table-sm table-bordered" style="margin: 0;">
				<thead style="position: sticky; top: 0; background: var(--card-bg);">
					<tr>
						<th style="width: 70px;">${__("Cheque")}</th>
						<th>${__("Staff")}</th>
						<th>${__("Bank account")}</th>
						<th class="text-right">${__("Net pay")}</th>
						<th style="width: 200px;">${__("Cheque No")}</th>
					</tr>
				</thead>
				<tbody></tbody>
			</table>
			<p class="text-muted small cheque-summary" style="margin-top: 8px;"></p>
		</div>`);
		const $body = $table.find("tbody");
		const summary = () => {
			const ch = slips.filter((s) => s._cheque);
			const total = ch.reduce((t, s) => t + flt(s.net_pay), 0);
			$table.find(".cheque-summary").text(
				__("{0} by cheque ({1}), {2} by bank transfer", [ch.length, format_currency(total), slips.length - ch.length])
			);
		};
		slips.forEach((s, i) => {
			const $tr = $(`<tr data-i="${i}">
				<td class="text-center"><input type="checkbox" class="cheque-tick" ${s._cheque ? "checked" : ""} ${editable ? "" : "disabled"}></td>
				<td>${esc(s.employee_name || "")}<br><span class="text-muted small">${esc(s.employee)} · ${esc(s.name)}</span></td>
				<td>${s.bank_ac_no ? esc(s.bank_ac_no) : `<span class="text-danger">${__("None")}</span>`}</td>
				<td class="text-right">${format_currency(s.net_pay)}</td>
				<td><input type="text" class="form-control input-xs cheque-no" value="${esc(s._no)}" ${s._cheque && editable ? "" : "disabled"}></td>
			</tr>`);
			s._search = `${s.employee_name || ""} ${s.employee} ${s.name}`.toLowerCase();
			$body.append($tr);
		});
		$body.on("change", ".cheque-tick", function () {
			const s = slips[$(this).closest("tr").data("i")];
			s._cheque = this.checked ? 1 : 0;
			$(this).closest("tr").find(".cheque-no").prop("disabled", !s._cheque);
			summary();
		});
		$body.on("input", ".cheque-no", function () {
			slips[$(this).closest("tr").data("i")]._no = this.value;
		});
		d.fields_dict.table.$wrapper.append($table);
		d.fields_dict.search.$input.on("input", function () {
			const q = (this.value || "").toLowerCase().trim();
			$body.find("tr").each(function () {
				$(this).toggle(!q || slips[$(this).data("i")]._search.includes(q));
			});
		});
		summary();
		d.show();
	});
};

let render_employee_attendance = function (frm, data) {
	frm.fields_dict.attendance_detail_html.html(
		frappe.render_template("employees_with_unmarked_attendance", {
			data: data,
		})
	);
};
