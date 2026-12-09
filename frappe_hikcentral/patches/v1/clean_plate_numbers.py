# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Strip the plate code from logged plate numbers and rebuild the combined licence.

Cameras send plateNo "BB41635" with plateCategory "BB"; rows logged before the fix kept
the glued number and the platform's "DXB-BB-BB41635". The match key never changes here:
it was always built from the stripped number.
"""

import frappe

from frappe_hikcentral.utils.plates import (
	combine_plate_license,
	normalise_plate,
	strip_plate_code,
)


def execute():
	rows = frappe.get_all(
		"ANPR Event Log",
		filters={"plate_category": ["is", "set"]},
		fields=["name", "plate_no", "plate_category", "plate_area_name", "combine_plate_license"],
	)
	for row in rows:
		stripped = strip_plate_code(row.plate_no, row.plate_category)
		number = stripped if stripped and stripped != normalise_plate(row.plate_no) else row.plate_no
		combined = combine_plate_license(number, row.plate_category, row.plate_area_name)
		if number == row.plate_no and combined == row.combine_plate_license:
			continue
		frappe.db.set_value(
			"ANPR Event Log",
			row.name,
			{"plate_no": number, "combine_plate_license": combined},
			update_modified=False,
		)
