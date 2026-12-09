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
		self.assertEqual(fields["combine_plate_license"], "AJM-B-70459")
		self.assertEqual(fields["plate_no"], "70459")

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


class FakeClient:
	def __init__(self, rows=None, error=None):
		self.rows = rows or []
		self.error = error
		self.calls = []

	def iter_pages(self, uri, payload=None, page_size=200):
		self.calls.append(payload)
		if self.error:
			raise self.error
		return iter(self.rows)


class TestFindPassingRecord(unittest.TestCase):
	EVENT_TIME = "2026-12-09 19:04:18"

	def find(self, client, event_id="9C0C4DAE55204256B9BCAB6354419BA3", plate="B21065", quiet=False):
		return anpr._find_passing_record(client, "6", self.EVENT_TIME, event_id, plate, quiet=quiet)

	def test_matches_on_the_event_id(self):
		other = dict(PASSING_RECORD_MENA, crossRecordSyscode="X", plateNo="B21065")
		wanted = {"crossRecordSyscode": "9C0C4DAE55204256B9BCAB6354419BA3", "plateNo": "B21065",
		          "country": 260, "combinePlateLicense": "AJM-B-B21065"}
		self.assertIs(self.find(FakeClient([other, wanted])), wanted)

	def test_falls_back_to_the_same_plate(self):
		row = {"crossRecordSyscode": "other", "plateNo": "b21065", "country": 260}
		self.assertIs(self.find(FakeClient([row])), row)

	def test_nothing_found(self):
		self.assertIsNone(self.find(FakeClient([dict(PASSING_RECORD_MENA)])))

	def test_queries_the_right_camera_in_a_short_window(self):
		client = FakeClient([])
		self.find(client)
		payload = client.calls[0]
		self.assertEqual(payload["cameraIndexCode"], "6")
		self.assertIn("19:02:18", payload["startTime"])
		self.assertIn("19:06:18", payload["endTime"])

	def test_quiet_swallows_errors_loud_raises(self):
		self.assertIsNone(self.find(FakeClient(error=RuntimeError("down")), quiet=True))
		with self.assertRaises(RuntimeError):
			self.find(FakeClient(error=RuntimeError("down")))


class TestCleanPlateNumber(unittest.TestCase):
	"""DXB BB 41635 at 19:22 on 9 Dec 2026: plateNo "BB41635", plateCategory "BB"."""

	def test_code_is_stripped_and_combined_is_clean(self):
		data = {"plateNo": "BB41635", "plateCategory": "BB", "country": 258,
		        "combinePlateLicense": "DXB-BB-BB41635"}
		fields = anpr._extract_plate_fields(data, settings(mena=True))
		self.assertEqual(fields["plate_no"], "41635")
		self.assertEqual(fields["combine_plate_license"], "DXB-BB-41635")
		self.assertEqual(fields["normalised_plate"], "DXBBB41635")

	def test_push_shape_is_cleaned_too(self):
		data = {"plateNo": "BB41635", "plateCategory": "BB", "country": 66, "combinePlateLicense": ""}
		fields = anpr._extract_plate_fields(data, settings())
		self.assertEqual(fields["plate_no"], "41635")
		self.assertEqual(fields["combine_plate_license"], "UAE-BB-41635")

	def test_plate_without_glued_code_is_left_alone(self):
		data = {"plateNo": "97895", "plateCategory": "2", "country": 66}
		self.assertEqual(anpr._extract_plate_fields(data, settings())["plate_no"], "97895")

	def test_unknown_is_left_alone(self):
		data = {"plateNo": "Unknown", "plateCategory": "", "country": 0}
		self.assertEqual(anpr._extract_plate_fields(data, settings())["plate_no"], "Unknown")

	def test_foreign_glued_code(self):
		data = {"plateNo": "82215M", "plateCategory": "M", "country": 68}
		fields = anpr._extract_plate_fields(data, settings())
		self.assertEqual(fields["plate_no"], "82215")
		self.assertEqual(fields["combine_plate_license"], "OMN-M-82215")

	def test_fallback_lookup_matches_a_glued_record(self):
		row = {"crossRecordSyscode": "other", "plateNo": "BB41635", "plateCategory": "BB", "country": 258}
		found = anpr._find_passing_record(FakeClient([row]), "6", "2026-12-09 19:22:01", "x", "41635", "BB")
		self.assertIs(found, row)


class TestNumericCodeRead(unittest.TestCase):
	def test_abu_dhabi_code_20(self):
		data = {"plateNo": "2093981", "plateCategory": "20", "country": 256}
		fields = anpr._extract_plate_fields(data, settings(mena=True))
		self.assertEqual(fields["plate_no"], "93981")
		self.assertEqual(fields["combine_plate_license"], "AUH-20-93981")
		self.assertEqual(fields["normalised_plate"], "AUH2093981")
