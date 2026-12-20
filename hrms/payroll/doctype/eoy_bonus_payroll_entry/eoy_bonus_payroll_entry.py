# eoy_bonus_payroll_entry.py

import frappe
from frappe import _
from frappe.utils import getdate, flt, cint, date_diff, add_days, add_months, get_first_day, get_last_day
from frappe.model.document import Document
from datetime import date
from hrms.payroll.doctype.payroll_entry.payroll_entry import PayrollEntry, get_end_date, get_employee_list, get_start_end_dates

class EOYBonusPayrollEntry(Document):
    
    def autoname(self):
        start_year = getdate(self.bonus_period_start).year
        end_year = getdate(self.bonus_period_end).year
        if start_year == end_year:
            self.name = f"HR-EOY-{start_year}-{frappe.generate_hash(length=5)}"
        else:
            self.name = f"HR-EOY-{start_year}-{end_year}-{frappe.generate_hash(length=5)}"
    
    def validate(self):
        self.validate_eoy_salary_structure()
        self.validate_bonus_period()
        self.validate_payroll_dates()
        self.validate_employees()
        self.calculate_bonus_amounts()
        self.calculate_totals()
        
    # Entries submitted before the salary_structure field existed used this one.
    LEGACY_EOY_SALARY_STRUCTURE = "EOY SS 2025 v3"

    def get_eoy_salary_structure(self):
        return self.salary_structure or self.LEGACY_EOY_SALARY_STRUCTURE

    def validate_eoy_salary_structure(self):
        if not self.salary_structure:
            frappe.throw(_("Please select the EOY Salary Structure"))
        docstatus, company = frappe.db.get_value(
            "Salary Structure", self.salary_structure, ["docstatus", "company"]
        ) or (None, None)
        if docstatus != 1:
            frappe.throw(_("EOY Salary Structure {0} must be submitted").format(self.salary_structure))
        if company != self.company:
            frappe.throw(
                _("EOY Salary Structure {0} does not belong to company {1}").format(
                    self.salary_structure, self.company
                )
            )

    def ensure_eoy_structure_assignment(self, employee, salary_structure):
        """The slip needs a submitted SSA for the EOY structure.

        The EOY structure is inactive, so this SSA is never picked up by regular
        payroll. SSAs must not share a from_date with another SSA of the employee
        and cannot be dated before the employee joined. So: staff who joined before
        the slip start date get it on the start date, stepping back if that date is
        taken; staff who joined during the period get it on their joining date,
        stepping forward (their regular SSA usually sits on the joining date).
        """
        if frappe.db.exists(
            "Salary Structure Assignment",
            {
                "employee": employee,
                "salary_structure": salary_structure,
                "from_date": ("<=", self.end_date),
                "docstatus": 1,
            },
        ):
            return

        joining_date = frappe.db.get_value("Employee", employee, "date_of_joining")
        from_date = getdate(self.start_date)
        step = -1
        if joining_date and getdate(joining_date) > from_date:
            from_date, step = getdate(joining_date), 1
        for _offset in range(15):
            if step < 0 and joining_date and from_date < getdate(joining_date):
                break
            if from_date > getdate(self.end_date):
                break
            if not frappe.db.exists(
                "Salary Structure Assignment",
                {"employee": employee, "from_date": from_date, "docstatus": 1},
            ):
                ssa = frappe.new_doc("Salary Structure Assignment")
                ssa.employee = employee
                ssa.salary_structure = salary_structure
                ssa.company = self.company
                ssa.currency = self.currency
                ssa.from_date = from_date
                ssa.base = 0
                ssa.payroll_payable_account = self.payroll_payable_account
                ssa.insert(ignore_permissions=True)
                ssa.submit()
                return
            from_date = add_days(from_date, step)

        frappe.throw(
            _("Could not create a Salary Structure Assignment for {0} on {1} for employee {2}").format(
                salary_structure, self.start_date, employee
            )
        )

    def validate_bonus_period(self):
        """Validate bonus period dates"""
        if getdate(self.bonus_period_start) >= getdate(self.bonus_period_end):
            frappe.throw(_("Bonus Period Start Date must be before End Date"))
        
        # Optional: Validate that it's typically a year period
        period_days = date_diff(self.bonus_period_end, self.bonus_period_start)
        if period_days > 400:  # More than ~13 months
            frappe.msgprint(_("Bonus period is longer than typical annual period"), indicator="yellow")
    
    def validate_payroll_dates(self):
        """Validate salary slip dates"""
        if not self.start_date or not self.end_date:
            frappe.throw(_("Please set both Salary Slip Start Date and End Date"))
            
        if getdate(self.start_date) >= getdate(self.end_date):
            frappe.throw(_("Salary Slip Start Date must be before End Date"))
        
        # Optional: Warning if salary slip dates are before bonus period end
        if getdate(self.end_date) < getdate(self.bonus_period_end):
            frappe.msgprint(
                _("Salary slip dates are before bonus period end. This is unusual but allowed."), 
                indicator="yellow"
            )
    
    def make_filters(self):
        filters = frappe._dict(
            company=self.company,
            branch=self.branch,
            department=self.department,
            designation=self.designation,
            grade=self.grade,
            currency=self.currency,
            start_date=self.start_date,
            end_date=self.end_date,
            payroll_payable_account=self.payroll_payable_account,
            salary_slip_based_on_timesheet=self.salary_slip_based_on_timesheet,
        )

        if not self.salary_slip_based_on_timesheet:
            filters.update(dict(payroll_frequency=self.payroll_frequency))

        return filters
    
    @frappe.whitelist()
    def get_employees_with_unmarked_attendance(self) -> list[dict] | None:
        if not self.validate_attendance:
            return

        unmarked_attendance = []
        employee_details = self.get_employee_and_attendance_details()
        default_holiday_list = frappe.db.get_value(
            "Company", self.company, "default_holiday_list", cache=True
        )

        for emp in self.employees:
            details = next((record for record in employee_details if record.name == emp.employee), None)
            if not details:
                continue

            start_date, end_date = self.get_payroll_dates_for_employee(details)
            holidays = self.get_holidays_count(
                details.holiday_list or default_holiday_list, start_date, end_date
            )
            payroll_days = date_diff(end_date, start_date) + 1
            unmarked_days = payroll_days - (holidays + details.attendance_count)

            if unmarked_days > 0:
                unmarked_attendance.append(
                    {
                        "employee": emp.employee,
                        "employee_name": emp.employee_name,
                        "unmarked_days": unmarked_days,
                    }
                )

        return unmarked_attendance

    def get_employee_and_attendance_details(self) -> list[dict]:
        """Returns a list of employee and attendance details like
        [
                {
                        "name": "HREMP00001",
                        "date_of_joining": "2019-01-01",
                        "relieving_date": "2022-01-01",
                        "holiday_list": "Holiday List Company",
                        "attendance_count": 22
                }
        ]
        """
        employees = [emp.employee for emp in self.employees]

        Employee = frappe.qb.DocType("Employee")
        Attendance = frappe.qb.DocType("Attendance")

        return (
            frappe.qb.from_(Employee)
            .left_join(Attendance)
            .on(
                (Employee.name == Attendance.employee)
                & (Attendance.attendance_date.between(self.start_date, self.end_date))
                & (Attendance.docstatus == 1)
            )
            .select(
                Employee.name,
                Employee.date_of_joining,
                Employee.relieving_date,
                Employee.holiday_list,
                Count(Attendance.name).as_("attendance_count"),
            )
            .where(Employee.name.isin(employees))
            .groupby(Employee.name)
        ).run(as_dict=True)
    
    def validate_employees(self):
        """Validate employee eligibility"""
        if not self.employees:
            return
            
        for emp in self.employees:
            # Check if employee was employed during the bonus period
            employee_doc = frappe.get_doc("Employee", emp.employee)
            
            if employee_doc.date_of_joining > getdate(self.bonus_period_end):
                frappe.throw(_("Employee {0} joined after bonus period").format(emp.employee_name))
    
    @frappe.whitelist()
    def get_employees(self):
        """Fetch employees based on filters"""
        filters = {
            "status": "Active",
            "company": self.company,
            "contractor": ["!=", 1]  # Exclude contractors from EOY bonus
        }
        
        # Add optional filters
        if self.department:
            filters["department"] = self.department
        if self.branch:
            filters["branch"] = self.branch
        if self.designation:
            filters["designation"] = self.designation
        if self.grade:
            filters["grade"] = self.grade
        if self.employment_type:
            filters["employment_type"] = self.employment_type
        if self.include_employees_joined_after:
            filters["date_of_joining"] = [">=", self.include_employees_joined_after]
        
        employees = frappe.get_all("Employee", 
            filters=filters,
            fields=["name", "employee_name", "nid", "date_of_joining", "relieving_date", "department"]
        )
        
        # Clear existing employees
        self.set("employees", [])
        
        # Add filtered employees with initial bonus_base = 0
        for emp in employees:
            self.append("employees", {
                "employee": emp.name,
                "employee_name": emp.employee_name,
                "nid": emp.nid,
                "joining_date": emp.date_of_joining,
                "department": emp.department,
                "bonus_base": 0  # Initialize with 0
            })

        # Calculate bonus amounts and update child table records
        self.calculate_bonus_amounts()

        self.number_of_employees = len(self.employees)
    
    @frappe.whitelist()
    def fill_employee_details(self):
        filters = self.make_filters()
        employees = get_employee_list(filters=filters, as_dict=True, ignore_match_conditions=True)
        
        # Exclude contractors from EOY bonus
        contractor_employees = frappe.get_all("Employee", filters={"contractor": 1}, pluck="name")
        employees = [emp for emp in employees if emp.employee not in contractor_employees]
        
        self.set("employees", [])

        if not employees:
            error_msg = _(
                "No employees found for the mentioned criteria:<br>Company: {0}<br> Currency: {1}<br>Payroll Payable Account: {2}"
            ).format(
                frappe.bold(self.company),
                frappe.bold(self.currency),
                frappe.bold(self.payroll_payable_account),
            )
            if self.branch:
                error_msg += "<br>" + _("Branch: {0}").format(frappe.bold(self.branch))
            if self.department:
                error_msg += "<br>" + _("Department: {0}").format(frappe.bold(self.department))
            if self.designation:
                error_msg += "<br>" + _("Designation: {0}").format(frappe.bold(self.designation))
            if self.start_date:
                error_msg += "<br>" + _("Start date: {0}").format(frappe.bold(self.start_date))
            if self.end_date:
                error_msg += "<br>" + _("End date: {0}").format(frappe.bold(self.end_date))
            frappe.throw(error_msg, title=_("No employees found"))

        # Ensure bonus_base is initialized for all employees
        for emp in employees:
            if not hasattr(emp, 'bonus_base') or emp.bonus_base is None:
                emp.bonus_base = 0

        self.set("employees", employees)
        self.number_of_employees = len(self.employees)

        # Calculate bonus amounts after setting employees
        self.calculate_bonus_amounts()

        return self.get_employees_with_unmarked_attendance()


    def calculate_bonus_amounts(self):
        """Calculate bonus amounts for all employees"""
        if not self.employees:
            return
            
        for emp in self.employees:
            # Calculate service period within bonus period
            # Try to get joining_date from emp, fallback to fetching from Employee doctype
            if hasattr(emp, 'joining_date') and emp.joining_date:
                joining_date = getdate(emp.joining_date)
            else:
                joining_date = frappe.db.get_value("Employee", emp.employee, "date_of_joining")
                joining_date = getdate(joining_date) if joining_date else getdate(self.bonus_period_start)
            # leaving_date = getdate(emp.relieving_date) if emp.relieving_date else None
            
            # Months as a contractor don't count (Premium Care rule): HR sets
            # "EOY Bonus Counted From" on staff who were contractors earlier.
            counted_from = get_eoy_bonus_counted_from(emp.employee)

            # Determine effective service period within bonus period
            service_start = max(joining_date, getdate(self.bonus_period_start))
            if counted_from:
                service_start = max(service_start, counted_from)
            # TODO: consider relieving date
            service_end = getdate(self.bonus_period_end)
            
            # Check if employee worked during bonus period
            if service_start > service_end:
                emp.eligible = 0
                emp.eligibility_reason = "Did not work during bonus period"
                continue
            
            # Calculate service days/months
            service_days = date_diff(service_end, service_start) + 1
            service_months = service_days / 30.44  # Average days per month
            
            # Anyone who worked in the period gets the bonus on what they earned, however recently
            # they joined (Premium Care rule): no minimum length of service.
            eligible = True

            # Calculate bonus base from salary slips data
            try:
                last_slips = frappe.get_all(
                    "Salary Slip",
                    filters={
                        "employee": emp.employee,
                        # any slip that overlaps the period, as in compute_period_emoluments_eoy
                        "start_date": ["<=", self.bonus_period_end],
                        "end_date": [">=", self.bonus_period_start],
                        "docstatus": 1,
                    },
                    fields=["name"],
                    order_by="end_date desc",
                    limit_page_length=1,
                )

                if last_slips:
                    salary_slip = frappe.get_doc("Salary Slip", last_slips[0].name)
                    emoluments_data = salary_slip.compute_period_emoluments_eoy(
                        period_start_date=self.bonus_period_start,
                        period_end_date=self.bonus_period_end
                    )

                    if emoluments_data and emoluments_data.get("salary_slips"):
                        earnings_total = 0
                        unpaid_leave_total = 0
                        eoy_components = [
                            "Basic", "Overtime 1.5x", "Overtime 2.0", "Overtime 3x",
                            "Coordinator Allowance", "On Call Allowance", "Night Shift Allowance",
                            "Food Allowance", "Home Allowance", "Other Taxable Allowance", "Productivity Bonus", "Salary Adjustment",
                            "Leave Encashment"  # earned in the year; the bonus slip itself does not pay it again
                        ]

                        for s in emoluments_data.get("salary_slips", []):
                            slip_name = s.get("name")
                            if not slip_name:
                                continue
                            if counted_from and not slip_counts_for_eoy(s, counted_from):
                                continue  # paid while still a contractor
                            slip_total = 0
                            for component in eoy_components:
                                amt = frappe.db.get_value(
                                    "Salary Detail",
                                    {"parent": slip_name, "parentfield": "earnings", "salary_component": component},
                                    "amount",
                                ) or 0
                                slip_total += flt(amt)

                            # Get Unpaid Leave deduction
                            unpaid_leave_amt = frappe.db.get_value(
                                "Salary Detail",
                                {"parent": slip_name, "parentfield": "deductions", "salary_component": "Unpaid Leave"},
                                "amount",
                            ) or 0
                            unpaid_leave_total += flt(unpaid_leave_amt)
                            earnings_total += slip_total

                        unpaid_leave_deduction = (1/12) * unpaid_leave_total
                        emp.bonus_base = ((1/12) * earnings_total) - unpaid_leave_deduction

                        basic = get_latest_basic(emp.employee, self.bonus_period_start, self.bonus_period_end)
                        if basic > EOY_GRATUITY_BASIC_ABOVE:
                            emp.bonus_base = eoy_gratuity_amount(basic, service_days) - unpaid_leave_deduction
                    else:
                        emp.bonus_base = 0
                else:
                    emp.bonus_base = 0
            except Exception:
                emp.bonus_base = 0

            # Update employee record
            emp.service_months = round(service_months, 1)
            emp.service_days = service_days
            emp.eligible = 1 if eligible else 0
            emp.eligibility_reason = "Eligible"

    def get_basic_salary_for_period(self, employee, start_date, end_date):
        """Calculate basic salary total for the period"""
        salary_slips = frappe.get_all(
            "Salary Slip",
            filters={
                "employee": employee,
                "start_date": [">=", start_date],
                "end_date": ["<=", end_date],
                "docstatus": 1
            },
            fields=["name"]
        )
        
        total_basic = 0
        for slip in salary_slips:
            basic_amount = frappe.db.get_value(
                "Salary Detail",
                {
                    "parent": slip.name,
                    "salary_component": "Basic",
                    "parentfield": "earnings"
                },
                "amount"
            )
            if basic_amount:
                total_basic += basic_amount
        
        return total_basic
    
    def calculate_totals(self):
        """Calculate total amounts"""
        if not self.employees:
            self.total_bonus_amount = 0
            self.payable_amount = 0
            return

        total_bonus = sum(flt(emp.bonus_base) for emp in self.employees if emp.eligible)
        self.total_bonus_amount = total_bonus
        self.payable_amount = total_bonus  # May include other calculations later
    
    @frappe.whitelist()
    def validate_bonus_amounts(self):
        """Validate all bonus calculations"""
        self.calculate_bonus_amounts()
        self.calculate_totals()
        frappe.msgprint(_("Bonus amounts validated and updated"))
    
    @frappe.whitelist()
    def create_salary_slips(self):
        """Create 13th month salary slips for all employees"""
        if self.salary_slips_created:
            frappe.throw(_("Salary slips already created for this bonus entry"))

        ss = frappe.get_doc("Salary Structure", self.get_eoy_salary_structure())

        # bonus_base / eligible are worked out in memory, they are not stored on the rows:
        # recompute them when the entry was re-loaded from the database (a re-run after a failure).
        if any(emp.get("bonus_base") is None for emp in self.employees):
            self.calculate_bonus_amounts()

        created_slips = []
        failed_employees = []
        
        for emp in self.employees:
            if not emp.eligible or flt(emp.bonus_base) <= 0:
                continue
                
            try:
                # Use the bonus_base calculated in calculate_bonus_amounts()
                bonus_base = flt(emp.bonus_base)

                # Create salary slip
                salary_slip = frappe.new_doc("Salary Slip")
                # Get employee ID - try 'employee' attribute first, fallback to 'name' if needed
                employee_id = getattr(emp, 'employee', None) or getattr(emp, 'name', None)
                salary_slip.employee = employee_id
                # Update series with the correct employee ID (series is set in __init__ before employee is assigned)
                salary_slip.series = f"Sal Slip/{employee_id}/.#####"
                # Get employee_name from emp or fetch from Employee doctype
                employee_name = emp.employee_name or frappe.db.get_value("Employee", employee_id, "employee_name")
                salary_slip.employee_name = employee_name
                salary_slip.company = self.company
                salary_slip.posting_date = self.posting_date
                salary_slip.start_date = self.start_date
                salary_slip.end_date = self.end_date
                
                salary_slip.salary_structure = ss.name
                self.ensure_eoy_structure_assignment(employee_id, ss.name)

                salary_slip.is_thirteenth_month = 1

                # Link to this payroll entry
                salary_slip.eoy_bonus_payroll_entry = self.name
                # salary_slip.letter_head = self.letter_head
                
                # Set basic payroll fields
                salary_slip.payroll_frequency = "Monthly"
                salary_slip.total_working_days = 1
                salary_slip.payment_days = 1
                salary_slip.leave_without_pay = 0
                salary_slip.absent_days = 0
                
                # Add EOY bonus as earning (already reduced by unpaid leave deduction)
                salary_slip.append("earnings", {
                    "salary_component": "EOY",
                    "abbr": "eoy",
                    "amount": bonus_base,
                    "default_amount": emp.bonus_base,
                    "additional_amount": 0,
                    "is_tax_applicable": 1,
                    "do_not_include_in_total": 0
                })
                
                # Set currency and exchange rate
                salary_slip.currency = self.currency
                salary_slip.exchange_rate = self.exchange_rate
                
                # Calculate net pay
                salary_slip.calculate_net_pay()
                salary_slip.save()
                
                # Update employee record with salary slip reference
                emp.salary_slip = salary_slip.name
                created_slips.append(salary_slip.name)
                
            except Exception as e:
                emp_id = getattr(emp, 'employee', None) or getattr(emp, 'name', None)
                emp_name = emp.employee_name or frappe.db.get_value("Employee", emp_id, "employee_name") or emp_id
                failed_employees.append(f"{emp_name}: {str(e)}")
                continue
        
        if failed_employees:
            error_msg = _("Failed to create salary slips for:\n") + "\n".join(failed_employees)
            frappe.throw(error_msg)
        
        # Update salary_slips_created flag using db_set to avoid UpdateAfterSubmitError
        self.db_set("salary_slips_created", 1)
        
        # Update employee salary_slip references in child table
        # for emp in self.employees:
        #     if emp.salary_slip:
        #         frappe.db.set_value("Payroll Employee Detail", emp.name)
        
        frappe.msgprint(_("Created {0} 13th month salary slips").format(len(created_slips)))
        return created_slips
    
    # ---- after the slips are created: submit them, book the bonus, pay it ----

    # Bonus runs before this date were booked by hand: never book them a second time.
    BOOKING_FROM = "2026-12-01"

    def _booked_by_hand(self):
        return getdate(self.posting_date) < getdate(self.BOOKING_FROM)

    def _eoy_slips(self, docstatus):
        return frappe.get_all(
            "Salary Slip", filters={"eoy_bonus_payroll_entry": self.name, "docstatus": docstatus}, pluck="name"
        )

    def _eoy_journal(self, kind):
        """The accrual or payment Journal Entry of this bonus run (draft or submitted), if any."""
        return frappe.db.get_value(
            "Journal Entry",
            {"user_remark": ("like", f"EOY {kind} {self.name}:%"), "docstatus": ("<", 2)},
            ["name", "docstatus"],
            as_dict=True,
        )

    def _eoy_account(self, account_name):
        account = frappe.db.get_value(
            "Account", {"company": self.company, "account_name": account_name, "is_group": 0}, "name"
        )
        if not account:
            frappe.throw(_("Account '{0}' was not found in {1}").format(account_name, self.company))
        return account

    @frappe.whitelist()
    def get_eoy_actions(self):
        self.check_permission("read")
        return {
            "draft_slips": len(self._eoy_slips(0)),
            "submitted_slips": len(self._eoy_slips(1)),
            "accrual": self._eoy_journal("accrual"),
            "payments": self._eoy_payments(),
            "cheque_slips": frappe.db.count(
                "Salary Slip",
                {"eoy_bonus_payroll_entry": self.name, "docstatus": 1, "mode_of_payment": self.CHEQUE_MODE},
            ),
            "booked_by_hand": self._booked_by_hand(),
        }

    # ---- paying the bonus: bank transfer (one bulk entry) or cheque (one entry per slip) ----

    CHEQUE_MODE = "Cheque"

    def _eoy_payments(self):
        """All payment Journal Entries of this run that are not cancelled (drafts first)."""
        return frappe.get_all(
            "Journal Entry",
            filters={"user_remark": ("like", f"EOY payment {self.name}:%"), "docstatus": ("<", 2)},
            fields=["name", "docstatus", "cheque_no", "total_debit"],
            order_by="docstatus asc, name asc",
        )

    def _check_payment_editable(self):
        submitted = [p.name for p in self._eoy_payments() if p.docstatus == 1]
        if submitted:
            frappe.throw(
                _("Bank entries are already submitted ({0}). Cancel them first to change how the bonus is paid.").format(
                    ", ".join(submitted)
                )
            )

    @frappe.whitelist()
    def get_cheque_slips(self):
        """Submitted slips with how each one is paid, for the Cheque Payments dialog."""
        self.check_permission("read")
        slips = frappe.db.sql(
            """
            select ss.name, ss.employee, ss.employee_name, ss.net_pay, ss.mode_of_payment,
                ss.payment_reference_no, ifnull(emp.bank_ac_no, '') as bank_ac_no
            from `tabSalary Slip` ss left join `tabEmployee` emp on emp.name = ss.employee
            where ss.eoy_bonus_payroll_entry = %s and ss.docstatus = 1
            order by ss.employee_name
            """,
            self.name,
            as_dict=True,
        )
        for slip in slips:
            slip.is_cheque = cint(slip.mode_of_payment == self.CHEQUE_MODE)
        return {
            "slips": slips,
            "editable": cint(not any(p.docstatus == 1 for p in self._eoy_payments())),
        }

    @frappe.whitelist()
    def set_cheque_details(self, rows):
        """rows: [{salary_slip, is_cheque, cheque_no}]. Cheque slips get Mode of Payment 'Cheque' and
        their cheque number; the others go back to bank transfer."""
        self.check_permission("write")
        frappe.has_permission("Journal Entry", "create", throw=True)
        self._check_payment_editable()
        if not frappe.db.exists("Mode of Payment", self.CHEQUE_MODE):
            frappe.throw(_("Mode of Payment '{0}' does not exist").format(self.CHEQUE_MODE))
        rows = frappe.parse_json(rows) if isinstance(rows, str) else rows
        own = set(self._eoy_slips(1))
        seen = {}
        for row in rows or []:
            row = frappe._dict(row)
            if row.salary_slip not in own:
                frappe.throw(_("Salary Slip {0} is not a submitted slip of this bonus run").format(row.salary_slip))
            cheque_no = (row.cheque_no or "").strip() or None
            if cint(row.is_cheque) and cheque_no:
                if cheque_no in seen:
                    frappe.throw(
                        _("Cheque number {0} is used twice ({1} and {2})").format(cheque_no, seen[cheque_no], row.salary_slip)
                    )
                seen[cheque_no] = row.salary_slip
            frappe.db.set_value(
                "Salary Slip",
                row.salary_slip,
                {
                    "mode_of_payment": self.CHEQUE_MODE if cint(row.is_cheque) else None,
                    "payment_reference_no": cheque_no if cint(row.is_cheque) else None,
                },
                update_modified=False,
            )
        return {"cheques": len([r for r in rows or [] if cint(frappe._dict(r).is_cheque)])}

    def _eoy_totals(self):
        slips = self._eoy_slips(1)
        if not slips:
            frappe.throw(_("Submit the salary slips first"))
        gross = employer_csg = employee_csg = paye = 0.0
        unknown = set()
        for row in frappe.db.sql(
            """
            select parentfield, salary_component, do_not_include_in_total, sum(amount) as amount
            from `tabSalary Detail` where parent in %(slips)s and parenttype = 'Salary Slip'
            group by parentfield, salary_component, do_not_include_in_total
            """,
            {"slips": slips},
            as_dict=True,
        ):
            amount = flt(row.amount)
            if not amount:
                continue
            if row.salary_component == "CSG (ER)":
                employer_csg += amount
            elif row.parentfield == "earnings" and not row.do_not_include_in_total:
                gross += amount
            elif row.parentfield == "deductions" and row.salary_component == "CSG (EE)":
                employee_csg += amount
            elif row.parentfield == "deductions" and row.salary_component == "PAYE":
                paye += amount
            else:
                unknown.add(row.salary_component)
        if unknown:
            frappe.throw(
                _("These components on the bonus slips have no account rule yet: {0}").format(", ".join(sorted(unknown)))
            )
        net = flt(sum(flt(n) for n in frappe.get_all("Salary Slip", filters={"name": ("in", slips)}, pluck="net_pay")), 2)
        totals = frappe._dict(
            slips=len(slips),
            gross=flt(gross, 2),
            employer_csg=flt(employer_csg, 2),
            employee_csg=flt(employee_csg, 2),
            paye=flt(paye, 2),
            net=net,
        )
        if abs(totals.gross - totals.employee_csg - totals.paye - totals.net) > 0.05:
            frappe.throw(_("The slips do not balance: gross less deductions is not the net pay"))
        return totals

    @frappe.whitelist()
    def submit_journal_entry(self):
        """Book the bonus (draft, for Accounts to check and submit):
        Dr EOY Bonus, Dr CSG (employer) / Cr Accrued PAYE, Cr Accrued CSG, Cr Salary Control."""
        self.check_permission("read")
        frappe.has_permission("Journal Entry", "create", throw=True)
        if self._booked_by_hand():
            frappe.throw(_("This earlier bonus run was booked by hand; no journal entry is made from it."))
        if self._eoy_slips(0):
            frappe.throw(_("Some salary slips are still in draft. Submit them all first."))
        existing = self._eoy_journal("accrual")
        if existing:
            frappe.throw(_("The journal entry already exists: {0}").format(existing.name))
        t = self._eoy_totals()

        je = frappe.new_doc("Journal Entry")
        je.voucher_type = "Journal Entry"
        je.company = self.company
        je.posting_date = self.posting_date
        je.user_remark = f"EOY accrual {self.name}: end of year bonus, {t.slips} salary slips"
        lines = [
            (self._eoy_account("EOY Bonus"), t.gross, 0),
            (self._eoy_account("CSG"), t.employer_csg, 0),
            (self._eoy_account("Accrued - PAYE"), 0, t.paye),
            (self._eoy_account("Accrued - CSG"), 0, flt(t.employee_csg + t.employer_csg, 2)),
            (self.payroll_payable_account, 0, t.net),
        ]
        for account, debit, credit in lines:
            if debit or credit:
                je.append(
                    "accounts",
                    {
                        "account": account,
                        "debit_in_account_currency": debit,
                        "credit_in_account_currency": credit,
                        "cost_center": self.cost_center,
                    },
                )
        je.insert()
        frappe.msgprint(_("Draft Journal Entry {0} created. Check it and submit it.").format(je.name))
        return je.name

    @frappe.whitelist()
    def make_bank_entry(self, bank_account=None):
        """Pay the bonus (drafts, for Accounts to check and submit), like the normal payroll:
        one Bank Entry for all bank-transfer slips (Dr Salary Control / Cr bank) and one Bank Entry
        per cheque slip, carrying that slip's cheque number. Draft payment entries made earlier
        from this run are replaced."""
        self.check_permission("read")
        frappe.has_permission("Journal Entry", "create", throw=True)
        accrual = self._eoy_journal("accrual")
        if not accrual or accrual.docstatus != 1:
            frappe.throw(_("Submit the bonus journal entry first"))
        self._check_payment_editable()
        bank = frappe.db.get_value("Account", bank_account, ["company", "account_type", "is_group"], as_dict=True)
        if not bank or bank.company != self.company or bank.account_type not in ("Bank", "Cash") or bank.is_group:
            frappe.throw(_("Choose a bank account of {0}").format(self.company))
        totals = self._eoy_totals()

        slips = frappe.get_all(
            "Salary Slip",
            filters={"eoy_bonus_payroll_entry": self.name, "docstatus": 1},
            fields=["name", "employee_name", "net_pay", "mode_of_payment", "payment_reference_no"],
            order_by="employee_name",
        )
        cheques = [s for s in slips if s.mode_of_payment == self.CHEQUE_MODE and flt(s.net_pay) > 0]
        missing = [f"{s.employee_name} ({s.name})" for s in cheques if not (s.payment_reference_no or "").strip()]
        if missing:
            frappe.throw(
                _("Enter the cheque number for: {0}").format(", ".join(missing[:10]) + (" ..." if len(missing) > 10 else ""))
            )
        numbers = [s.payment_reference_no.strip() for s in cheques]
        duplicates = sorted({n for n in numbers if numbers.count(n) > 1})
        if duplicates:
            frappe.throw(_("These cheque numbers are used more than once: {0}").format(", ".join(duplicates)))
        cheque_total = flt(sum(flt(s.net_pay) for s in cheques), 2)
        transfer_total = flt(totals.net - cheque_total, 2)

        replaced = [p.name for p in self._eoy_payments()]
        for name in replaced:
            frappe.delete_doc("Journal Entry", name, ignore_permissions=True)

        def bank_entry(amount, cheque_no, remark):
            je = frappe.new_doc("Journal Entry")
            je.voucher_type = "Bank Entry"
            je.company = self.company
            je.posting_date = self.posting_date
            je.cheque_no = cheque_no
            je.cheque_date = self.posting_date
            je.user_remark = remark
            je.append(
                "accounts",
                {"account": self.payroll_payable_account, "debit_in_account_currency": amount, "cost_center": self.cost_center},
            )
            je.append("accounts", {"account": bank_account, "credit_in_account_currency": amount, "cost_center": self.cost_center})
            je.insert()
            return je.name

        created = []
        if transfer_total > 0:
            created.append(
                bank_entry(
                    transfer_total,
                    self.name,
                    f"EOY payment {self.name}: end of year bonus paid by bank transfer, {len(slips) - len(cheques)} salary slips",
                )
            )
        for s in cheques:
            created.append(
                bank_entry(
                    flt(s.net_pay, 2),
                    s.payment_reference_no.strip(),
                    f"EOY payment {self.name}: end of year bonus paid by cheque {s.payment_reference_no.strip()} to {s.employee_name} ({s.name})",
                )
            )

        message = _("{0} draft Bank Entries created ({1} by cheque). Check them and submit them.").format(
            len(created), len(cheques)
        )
        if replaced:
            message += "<br>" + _("Replaced earlier drafts: {0}").format(", ".join(replaced))
        frappe.msgprint(message)
        return created

    @frappe.whitelist()
    def submit_salary_slips(self):
        """Submit the draft slips in the background; the result is written on the entry."""
        self.check_permission("submit")
        drafts = self._eoy_slips(0)
        if not drafts:
            frappe.throw(_("There are no draft salary slips to submit"))
        frappe.enqueue(
            "hrms.payroll.doctype.eoy_bonus_payroll_entry.eoy_bonus_payroll_entry.submit_eoy_slips",
            queue="long",
            timeout=3600,
            entry=self.name,
        )
        frappe.msgprint(
            _("Submitting {0} salary slips. Reload in a few minutes; the result appears in the comments below.").format(len(drafts))
        )

    def on_submit(self):
        """Actions on document submission"""
        if not self.employees:
            frappe.throw(_("Cannot submit without employees"))
        
        # Validate all calculations
        frappe.enqueue(self.calculate_bonus_amounts)
        frappe.enqueue(self.calculate_totals)
        frappe.enqueue(self.create_salary_slips)
    
    def on_cancel(self):
        """Cancel related salary slips"""
        if self.salary_slips_created:
            # Cancel and delete related salary slips
            for emp in self.employees:
                if emp.salary_slip:
                    try:
                        slip_doc = frappe.get_doc("Salary Slip", emp.salary_slip)
                        if slip_doc.docstatus == 1:
                            slip_doc.cancel()
                        slip_doc.delete()
                        emp.salary_slip = ""
                    except Exception as e:
                        frappe.log_error(f"Error cancelling salary slip {emp.salary_slip}: {str(e)}")
                        continue
        
        self.salary_slips_created = 0
        self.salary_slips_submitted = 0
        self.status = "Cancelled"
    
    def before_save(self):
        """Actions before saving"""
        self.number_of_employees = len(self.employees) if self.employees else 0

def get_eoy_bonus_counted_from(employee):
	"""Date from which an ex-contractor's service counts for the EOY bonus, or None."""
	if not frappe.get_meta("Employee").has_field("eoy_bonus_counted_from"):
		return None
	value = frappe.db.get_value("Employee", employee, "eoy_bonus_counted_from")
	return getdate(value) if value else None


# Above this monthly basic salary the End of the Year Gratuity Act 2001 applies instead of the
# Workers' Rights Act: December basic x months worked / 12, no overtime or allowances.
EOY_GRATUITY_BASIC_ABOVE = 100000


def eoy_gratuity_amount(basic, service_days):
	"""Pure: basic salary x whole months worked (12 at most) / 12."""
	months = min(12, max(0, round(flt(service_days) / 30.44)))
	return flt(basic) * months / 12


def get_latest_basic(employee, start_date, end_date):
	"""Basic on the employee's latest submitted monthly slip of the period."""
	rows = frappe.db.sql(
		"""SELECT sd.amount FROM `tabSalary Slip` ss
		   JOIN `tabSalary Detail` sd ON sd.parent = ss.name AND sd.parentfield = 'earnings'
		   WHERE ss.employee = %s AND ss.docstatus = 1 AND IFNULL(ss.is_thirteenth_month, 0) = 0
		     AND ss.end_date >= %s AND ss.start_date <= %s
		     AND sd.salary_component = 'Basic' AND sd.amount > 0
		   ORDER BY ss.end_date DESC LIMIT 1""",
		(employee, start_date, end_date),
	)
	return flt(rows[0][0]) if rows else 0


def slip_counts_for_eoy(slip, counted_from):
	"""A salary slip counts unless it ended before the employee stopped being a contractor.

	Payroll periods run e.g. 21st to 20th, so the period in which someone became an
	employee counts; earlier periods (paid as a contractor) don't.
	"""
	end_date = slip.get("end_date") or frappe.db.get_value("Salary Slip", slip.get("name"), "end_date")
	return bool(end_date) and getdate(end_date) >= counted_from


def submit_eoy_slips(entry):
    """Submit each draft EOY slip; keep the ones that work and say which did not."""
    done, failed = 0, []
    for name in frappe.get_all("Salary Slip", filters={"eoy_bonus_payroll_entry": entry, "docstatus": 0}, pluck="name"):
        try:
            frappe.get_doc("Salary Slip", name).submit()
            frappe.db.commit()
            done += 1
        except Exception as e:
            frappe.db.rollback()
            frappe.log_error(title=f"EOY slip submit failed: {name}")
            failed.append(f"{name}: {e}")
    message = _("Submitted {0} salary slips.").format(done)
    if failed:
        message += "<br>" + _("{0} could not be submitted:").format(len(failed)) + "<br>" + "<br>".join(failed[:30])
    frappe.get_doc("EOY Bonus Payroll Entry", entry).add_comment("Info", message)
    frappe.db.commit()
