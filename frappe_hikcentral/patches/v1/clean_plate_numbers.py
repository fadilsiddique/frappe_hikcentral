# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Strip the plate code from logged plate numbers and rebuild the combined licence.

Cameras send plateNo "BB41635" with plateCategory "BB"; rows logged before the fix kept
the glued number and the platform's "DXB-BB-BB41635". The match key never changes here:
it was always built from the stripped number, except for numeric codes (AUH 20 read as
"2093981"), which are stripped since the second run of this patch, so the key is rebuilt
too.
"""

import frappe

from frappe_hikcentral.utils.plates import (
	combine_plate_license,
	identity_key,
	normalise_plate,
	strip_plate_code,
)


def execute():
	mena = frappe.db.get_single_value("HikCentral Settings", "area_mode") == "Middle East and North Africa"
	rows = frappe.get_all(
		"ANPR Event Log",
		filters={"plate_category": ["is", "set"]},
		fields=[
			"name", "plate_no", "plate_category", "plate_area_name", "combine_plate_license",
			"normalised_plate",
		],
	)
	for row in rows:
		stripped = strip_plate_code(row.plate_no, row.plate_category)
		number = stripped if stripped and stripped != normalise_plate(row.plate_no) else row.plate_no
		combined = combine_plate_license(number, row.plate_category, row.plate_area_name)
		updates = {"plate_no": number, "combine_plate_license": combined}
		if number != row.plate_no:
			# Only rows whose number actually changed get a new key; older rows keep the
			# key they were matched under.
			updates["normalised_plate"] = identity_key(
				number, row.plate_category, row.plate_area_name, mena=mena
			)
		if all(row.get(k) == v for k, v in updates.items()):
			continue
		frappe.db.set_value("ANPR Event Log", row.name, updates, update_modified=False)
