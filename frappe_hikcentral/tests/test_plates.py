# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Plate normalisation tests.

Both the outbound sync and the inbound matcher compare plates through these functions.
If they ever disagree, a plate the sync pushed will not match the read it produced, and
the visible symptom is "the barrier opened but the booking was never updated".
"""

import unittest

from frappe_hikcentral.utils.plates import (
	area_name,
	area_value,
	combine_plate_license,
	fuzzy_plate,
	identity_key,
	is_valid_plate_component,
	normalise_plate,
	strip_plate_code,
)


class TestNormalisation(unittest.TestCase):
	def test_separators_and_case_are_not_identity(self):
		for variant in ("12345", "12-345", "12 345", "  12345  ", "12/345"):
			self.assertEqual(normalise_plate(variant), "12345")

	def test_letters_are_uppercased(self):
		self.assertEqual(normalise_plate("a12345"), "A12345")

	def test_empty_and_none(self):
		self.assertEqual(normalise_plate(None), "")
		self.assertEqual(normalise_plate(""), "")

	def test_integer_plate_numbers_are_accepted(self):
		"""dr_wash stores plate_number as an Int, so ints reach here directly."""
		self.assertEqual(normalise_plate(12345), "12345")

	def test_leading_zeros_are_never_invented(self):
		"""The Int column already lost them; padding would fabricate a real plate.

		Plate 01234 was stored as 1234 long before this app existed. Zero-padding to
		recover it would mean pushing 01234 — a plate that may belong to someone else —
		into the allowlist.
		"""
		self.assertEqual(normalise_plate(1234), "1234")
		self.assertNotEqual(normalise_plate(1234), "01234")


class TestAreaEnum(unittest.TestCase):
	def test_emirate_codes_round_trip(self):
		for code, value in (("AUH", 256), ("DXB", 258), ("SHJ", 261), ("UAE", 66)):
			self.assertEqual(area_value(code), value)
			self.assertEqual(area_name(value), code)

	def test_country_field_form_is_parsed(self):
		"""ANPR events report country as '66-UAE'."""
		self.assertEqual(area_name("66-UAE"), "UAE")

	def test_case_and_whitespace_tolerant(self):
		self.assertEqual(area_value(" auh "), 256)

	def test_unknown_area_is_none(self):
		self.assertIsNone(area_value("ZZZ"))
		self.assertIsNone(area_name(9999))
		self.assertIsNone(area_value(None))


class TestCombinePlateLicense(unittest.TestCase):
	def test_mena_format(self):
		self.assertEqual(combine_plate_license("12345", "13", "AUH"), "AUH-13-12345")

	def test_missing_components_are_dropped_not_blanked(self):
		"""'AUH--12345' is not a plate the platform would ever produce."""
		self.assertEqual(combine_plate_license("12345", None, "AUH"), "AUH-12345")
		self.assertEqual(combine_plate_license("12345"), "12345")


class TestIdentityKey(unittest.TestCase):
	def test_general_mode_uses_the_number_alone(self):
		self.assertEqual(identity_key("12345", "13", "AUH", mena=False), "12345")

	def test_mena_mode_includes_emirate_and_code(self):
		self.assertEqual(identity_key("12345", "13", "AUH", mena=True), "AUH1312345")

	def test_mena_mode_separates_emirates(self):
		"""AUH-13-12345 and DXB-13-12345 are two different cars."""
		auh = identity_key("12345", "13", "AUH", mena=True)
		dxb = identity_key("12345", "13", "DXB", mena=True)
		self.assertNotEqual(auh, dxb)

	def test_general_mode_conflates_emirates(self):
		"""Documents the real risk of General mode with regional plates."""
		auh = identity_key("12345", "13", "AUH", mena=False)
		dxb = identity_key("12345", "13", "DXB", mena=False)
		self.assertEqual(auh, dxb)


class TestStripPlateCode(unittest.TestCase):
	"""Real reads from the DrWash gate, 9 Dec 2026."""

	def test_letter_code_before_the_number_is_removed(self):
		self.assertEqual(strip_plate_code("E33822", "E"), "33822")
		self.assertEqual(strip_plate_code("B70459", "B"), "70459")

	def test_letter_code_after_the_number_is_removed(self):
		self.assertEqual(strip_plate_code("82215M", "M"), "82215")

	def test_two_letter_codes(self):
		self.assertEqual(strip_plate_code("DD123", "DD"), "123")

	def test_clean_reads_are_untouched(self):
		self.assertEqual(strip_plate_code("33822", "E"), "33822")
		self.assertEqual(strip_plate_code("68472", "I"), "68472")

	def test_numeric_code_glued_onto_an_over_long_read(self):
		# AUH 20 93981 at 19:53 on 9 Dec 2026 came through as "2093981" / "20".
		self.assertEqual(strip_plate_code("2093981", "20"), "93981")
		# "355408" / "3": no UAE number has six digits, so it is 3 + 55408.
		self.assertEqual(strip_plate_code("355408", "3"), "55408")
		self.assertEqual(
			identity_key("2093981", "20", "AUH", mena=True), identity_key("93981", "20", "AUH", mena=True)
		)

	def test_numeric_code_on_a_valid_length_read_is_left_alone(self):
		# "21234" with code "2" may genuinely be 21234; never guess.
		self.assertEqual(strip_plate_code("21234", "2"), "21234")
		self.assertEqual(strip_plate_code("97895", "2"), "97895")

	def test_numeric_code_that_does_not_lead_is_left_alone(self):
		self.assertEqual(strip_plate_code("355408", "4"), "355408")

	def test_numeric_strip_must_leave_a_valid_number(self):
		# Seven digits minus a one-digit code is still six: not a plate, leave it.
		self.assertEqual(strip_plate_code("1234567", "1"), "1234567")

	def test_remainder_must_be_digits(self):
		self.assertEqual(strip_plate_code("EABC", "E"), "EABC")

	def test_missing_parts(self):
		self.assertEqual(strip_plate_code("E33822", None), "E33822")
		self.assertEqual(strip_plate_code(None, "E"), "")
		self.assertEqual(strip_plate_code("Unknown", ""), "UNKNOWN")

	def test_read_and_booking_key_the_same(self):
		# The missed booking CWB-26-00178: read E33822/E, booked 33822/E.
		self.assertEqual(identity_key("E33822", "E"), identity_key("33822", "E"))
		self.assertEqual(
			identity_key("E33822", "E", "AJM", mena=True),
			identity_key("33822", "E", "AJM", mena=True),
		)
		# Same Omani car, read both ways at entry and exit.
		self.assertEqual(identity_key("82215M", "M"), identity_key("82215", "M"))


class TestFuzzy(unittest.TestCase):
	def test_ocr_confusions_collapse(self):
		self.assertEqual(fuzzy_plate("O123"), fuzzy_plate("0123"))
		self.assertEqual(fuzzy_plate("I23"), fuzzy_plate("123"))
		self.assertEqual(fuzzy_plate("B12"), fuzzy_plate("812"))
		self.assertEqual(fuzzy_plate("S12"), fuzzy_plate("512"))

	def test_folding_is_one_directional(self):
		"""Letters fold onto digits, never the reverse — the result is a bucket key."""
		self.assertEqual(fuzzy_plate("O"), "0")
		self.assertEqual(fuzzy_plate("0"), "0")

	def test_distinct_plates_stay_distinct(self):
		self.assertNotEqual(fuzzy_plate("12345"), fuzzy_plate("54321"))


class TestValidation(unittest.TestCase):
	def test_platform_forbidden_characters_are_rejected(self):
		for bad in ("AB/12", "AB\\12", "AB:12", "AB*12", "AB?12", 'AB"12', "AB<12", "AB>12", "AB|12", "AB'12"):
			self.assertFalse(is_valid_plate_component(bad), bad)

	def test_length_limit(self):
		self.assertTrue(is_valid_plate_component("A" * 32))
		self.assertFalse(is_valid_plate_component("A" * 33))

	def test_blank_is_invalid(self):
		self.assertFalse(is_valid_plate_component(None))
		self.assertFalse(is_valid_plate_component(""))
