# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Plate normalisation — the one place plate identity is decided.

Both the outbound sync and the inbound matcher route through here. If they normalised
differently, a plate the sync pushed would fail to match the read it produced, and the
symptom would be "the barrier opened but the booking was never updated".

Area mode
---------
``/artemis/api/resource/v1/vehicle/area/get`` reports ``currentArea``: 0 (General) or
1 (Middle East and North Africa). In MENA mode the platform's identity for a plate is
``combinePlateLicense`` = ``plateAreaName-plateCategory-plateNo`` (e.g. ``AUH-13-12345``),
**not** the bare number. In General mode ``combinePlateLicense`` equals ``plateNo``.

Leading zeros
-------------
``dr_wash`` stores ``Customer Vehicle.plate_number`` as an ``Int``, so leading zeros were
already lost before this app ever saw the data. We never zero-pad to compensate — that
fabricates plates that do not exist and could open a barrier for a stranger's car.
"""

import re

# The plate area enum, verbatim from the Developer Guide (vehicle/single/add, Table 5-97).
PLATE_AREA_BY_NAME = {
	"BHR": 60,
	"LEB": 62,
	"UAE": 66,
	"OMN": 68,
	"QAT": 72,
	"KSA": 77,
	"KUW": 84,
	"SYR": 85,
	"IRQ": 90,
	"YMN": 93,
	"JOR": 94,
	"EGY": 104,
	"AUH": 256,
	"FUJ": 257,
	"DXB": 258,
	"RAK": 259,
	"AJM": 260,
	"SHJ": 261,
	"UAQ": 262,
	"FED": 263,
}

PLATE_AREA_BY_VALUE = {v: k for k, v in PLATE_AREA_BY_NAME.items()}

AREA_GENERAL = 0
AREA_MENA = 1

# Characters the platform rejects in plateNo / plateCategory (guide, Table 5-97).
FORBIDDEN_PLATE_CHARS = re.compile(r"""['/\\:*?"<>|]""")

# OCR pairs that genuinely confuse ANPR cameras. Applied only when fuzzy matching is
# switched on, and only as a fallback after an exact match has already failed.
OCR_CONFUSIONS = {
	"O": "0",
	"Q": "0",
	"D": "0",
	"I": "1",
	"L": "1",
	"B": "8",
	"S": "5",
	"Z": "2",
	"G": "6",
}


def normalise_plate(plate):
	"""Reduce a plate fragment to a comparable form: uppercase alphanumerics only.

	Separators, spaces and punctuation carry no identity — ``12345``, ``12-345`` and
	``12 345`` are the same plate to every camera that will ever read it.
	"""
	if plate is None:
		return ""
	return re.sub(r"[^A-Z0-9]", "", str(plate).upper())


# No UAE plate number is longer than five digits.
MAX_PLATE_DIGITS = 5


def strip_plate_code(plate_no, plate_category=None):
	"""Remove a plate code that the camera read into the plate number.

	Cameras read the whole plate text, so the code is often folded into ``plateNo``:
	``E33822`` with ``plateCategory`` ``E``, ``82215M`` with ``M`` on an Omani plate,
	``2093981`` with ``20`` on an Abu Dhabi plate. Bookings store the number alone, so the
	code has to come off before the two can be compared.

	A letter code is stripped from the front or back when the rest is all digits.

	A numeric code is stripped from the front only when the read is longer than any real
	plate number (five digits) and what is left is a valid number: ``2093981`` with code
	``20`` is 20 + 93981, but ``21234`` with code ``2`` may genuinely be 21234, and guessing
	would fabricate a plate, so it is left alone.
	"""
	plate = normalise_plate(plate_no)
	code = normalise_plate(plate_category)
	if not plate or not code:
		return plate

	if code.isdigit():
		if len(plate) > MAX_PLATE_DIGITS and plate.isdigit() and plate.startswith(code):
			rest = plate[len(code):]
			if 1 <= len(rest) <= MAX_PLATE_DIGITS:
				return rest
		return plate

	if not any(ch.isalpha() for ch in code):
		return plate

	if plate.startswith(code):
		rest = plate[len(code):]
		if rest.isdigit():
			return rest
	if plate.endswith(code):
		rest = plate[: -len(code)]
		if rest.isdigit():
			return rest
	return plate


def fuzzy_plate(plate):
	"""Collapse OCR-confusable characters so two readings of one plate agree.

	Deliberately lossy and one-directional: letters fold onto digits, never the reverse,
	so the result is a bucket key rather than a plate. Only ever used to widen a search
	that already found nothing.
	"""
	normalised = normalise_plate(plate)
	return "".join(OCR_CONFUSIONS.get(ch, ch) for ch in normalised)


def area_value(area_name):
	"""Emirate/country code (``AUH``) → the platform's ``plateArea`` number."""
	if area_name is None:
		return None
	return PLATE_AREA_BY_NAME.get(str(area_name).strip().upper())


def area_name(value):
	"""``plateArea`` number → the code (``AUH``). Accepts the ``66-UAE`` form too."""
	if value is None or value == "":
		return None
	text = str(value).strip().upper()
	if "-" in text:
		# The `country` field on ANPR events arrives as "66-UAE".
		head, _, tail = text.partition("-")
		if tail in PLATE_AREA_BY_NAME:
			return tail
		text = head
	try:
		return PLATE_AREA_BY_VALUE.get(int(text))
	except (TypeError, ValueError):
		return text if text in PLATE_AREA_BY_NAME else None


# plateArea values from 256 up are UAE emirates (AUH, FUJ, DXB, RAK, AJM, SHJ, UAQ, FED);
# below that they are whole countries (66 = UAE).
FIRST_EMIRATE_VALUE = 256


def is_emirate(code):
	"""Whether an area code (``AJM``) or value (``260``) names a UAE emirate."""
	value = area_value(code) if not str(code or "").strip().isdigit() else int(str(code).strip())
	return value is not None and value >= FIRST_EMIRATE_VALUE


def area_from_combined(combined):
	"""The area code at the front of a MENA ``combinePlateLicense`` (``AJM-B-B70459``).

	General-mode records carry the bare plate (``64087``) or a placeholder
	(``Not supported.-Unknown-Unknown``); neither yields an area.
	"""
	text = str(combined or "").strip().upper()
	if "-" not in text:
		return None
	head = text.split("-", 1)[0]
	return head if head in PLATE_AREA_BY_NAME else None


def combine_plate_license(plate_no, plate_category=None, plate_area_name=None):
	"""Build the platform's ``combinePlateLicense``.

	MENA format is ``plateAreaName-plateCategory-plateNo``. Components that are missing
	are dropped rather than rendered empty — ``AUH--12345`` is not a plate the platform
	would ever produce, and emitting it would guarantee a mismatch.
	"""
	parts = [p for p in (plate_area_name, plate_category, plate_no) if p not in (None, "")]
	return "-".join(str(p).strip().upper() for p in parts)


def identity_key(plate_no, plate_category=None, plate_area_name=None, mena=False):
	"""The comparison key for a plate under the platform's current area mode.

	In General mode the plate number alone is the identity. In MENA mode the emirate and
	the plate code are part of it — ``AUH-13-12345`` and ``DXB-13-12345`` are two cars.

	Either way, a plate code the camera folded into the number is removed first
	(``strip_plate_code``), so a read of ``E33822`` / ``E`` keys the same as a booking for
	``33822`` / ``E``.
	"""
	number = strip_plate_code(plate_no, plate_category)
	if mena:
		return normalise_plate(
			combine_plate_license(number, plate_category, plate_area_name)
		)
	return number


def is_valid_plate_component(value):
	"""Reject values the platform will refuse, before spending a round trip on them."""
	if value in (None, ""):
		return False
	text = str(value)
	return bool(text) and len(text) <= 32 and not FORBIDDEN_PLATE_CHARS.search(text)
