# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Emirate resolution.

Built from real reads at the DrWash gate on 9 Dec 2026. In MENA mode HikCentral stored
``B70459`` as ``AJM-B-B70459`` (country 260) on its passing record, while the pushed event
for the same read said only ``country: 66`` with an empty combined licence.
"""

import unittest
from unittest.mock import MagicMock

from frappe_hikcentral import anpr
from frappe_hikcentral.utils.plates import area_from_combined, is_emirate


def settings(mena=False):
	s = MagicMock()
	s.is_mena.return_value = mena
	return s


PUSHED = {
	"plateNo": "B70459",
	"country": 66,
	"plateCategory": "B",
	"combinePlateLicense": "",
}

PASSING_RECORD_MENA = {
	"crossRecordSyscode": "DF66EE9F4FD5483CA8DAD7BB7689E83F",
	"plateNo": "B70459",
	"country": 260,
	"plateCategory": "B",
	"combinePlateLicense": "AJM-B-B70459",
}

PASSING_RECORD_GENERAL = {
	"plateNo": "64087",
	"country": 66,
	"plateCategory": "",
	"combinePlateLicense": "64087",
}


class TestIsEmirate(unittest.TestCase):
	def test_emirate_codes_and_values(self):
		for value in ("AJM", "dxb", "AUH", 260, "258", "FED"):
			self.assertTrue(is_emirate(value), value)

	def test_countries_and_blanks_are_not_emirates(self):
		for value in ("UAE", 66, "OMN", 68, None, "", "XYZ"):
			self.assertFalse(is_emirate(value), value)


class TestAreaFromCombined(unittest.TestCase):
	def test_mena_combined_licence(self):
		self.assertEqual(area_from_combined("AJM-B-B70459"), "AJM")
		self.assertEqual(area_from_combined("UAE-E-E33822"), "UAE")

	def test_general_and_placeholder_values(self):
		self.assertIsNone(area_from_combined("64087"))
		self.assertIsNone(area_from_combined("Not supported.-Unknown-Unknown"))
		self.assertIsNone(area_from_combined(""))
		self.assertIsNone(area_from_combined(None))


class TestExtraction(unittest.TestCase):
	def test_push_without_emirate_resolves_to_the_country(self):
		fields = anpr._extract_plate_fields(PUSHED, settings())
		self.assertEqual(fields["plate_area_name"], "UAE")

	def test_mena_passing_record_resolves_to_the_emirate(self):
		fields = anpr._extract_plate_fields(PASSING_RECORD_MENA, settings())
		self.assertEqual(fields["plate_area_name"], "AJM")
		self.assertEqual(fields["plate_area_value"], 260)
		self.assertEqual(fields["combine_plate_license"], "AJM-B-B70459")

	def test_emirate_wins_over_country_whatever_the_order(self):
		data = dict(PASSING_RECORD_MENA, country=66)
		fields = anpr._extract_plate_fields(data, settings())
		self.assertEqual(fields["plate_area_name"], "AJM")

	def test_general_passing_record_stays_on_the_country(self):
		fields = anpr._extract_plate_fields(PASSING_RECORD_GENERAL, settings())
		self.assertEqual(fields["plate_area_name"], "UAE")


class TestNeedsEmirate(unittest.TestCase):
	def row(self, **kw):
		base = {
			"plate_no": "B70459",
			"camera_index_code": "6",
			"event_time": "2026-12-09 17:58:18",
			"plate_area_name": "UAE",
		}
		base.update(kw)
		return base

	def test_uae_read_needs_its_emirate(self):
		self.assertTrue(anpr.needs_emirate(self.row()))
		self.assertTrue(anpr.needs_emirate(self.row(plate_area_name=None)))

	def test_skipped_cases(self):
		self.assertFalse(anpr.needs_emirate(self.row(plate_area_name="AJM")))
		self.assertFalse(anpr.needs_emirate(self.row(plate_area_name="OMN")))
		self.assertFalse(anpr.needs_emirate(self.row(plate_no="Unknown")))
		self.assertFalse(anpr.needs_emirate(self.row(camera_index_code=None)))
