from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	"""Employee field HR fills for staff who were contractors earlier in the year.

	Premium Care rule (Mei Lyn, 2026-11-30): months someone was employed as a
	contractor do not count towards the EOY (13th-month) bonus.
	"""
	create_custom_fields(
		{
			"Employee": [
				{
					"fieldname": "eoy_bonus_counted_from",
					"label": "EOY Bonus Counted From",
					"fieldtype": "Date",
					"insert_after": "contractor",
					"description": (
						"For staff who were contractors before becoming employees: the date they became an "
						"employee. Salary slips that end before this date, and the time before it, are left "
						"out of the EOY bonus. Leave empty otherwise."
					),
				}
			]
		},
		update=True,
	)
