# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Ingestion tests.

Idempotence is the property that matters. The same gate read arrives twice by design —
once pushed over the callback and once recovered by reconciliation — and the platform
also re-pushes everything from an outage window after an OpenAPI restart. Two rows for
one read would double-count a customer's arrival.
"""

import unittest
from unittest.mock import MagicMock, patch

import frappe

from frappe_hikcentral import anpr
from frappe_hikcentral.utils.timeutils import to_platform

CAMERA = "cam-entry-01"


def anpr_event(event_id="evt-1", plate="12345", happen_time="2026-08-26T09:15:00+04:00",
               camera=CAMERA, category="13", emirate="AUH"):
	"""An event shaped the way the platform pushes it."""
	return {
		"eventId": event_id,
		"srcIndex": camera,
		"srcType": "camera",
		"srcName": "Compound Entry",
		"eventType": anpr.EVENT_TYPE_LICENSE_PLATE_UPLOAD,
		"status": 0,
		"happenTime": happen_time,
		"data": {
			"plateNo": plate,
			"plateLicense": plate,
			"plateCategory": category,
			"siraCountryName": emirate,
			"siraCountryValue": 256,
			"country": "66-UAE",
			"vehicleDirectionType": 1,
			"vehiclePicUri": "Vsm://pic/abc123",
		},
	}


def fake_settings(mena=False, store_raw=True, camera_enabled=True, zone="Compound Gate",
                  direction="Entry"):
	"""A stand-in for HikCentral Settings that needs no database row."""
	settings = MagicMock()
	settings.is_mena.return_value = mena
	settings.store_raw_payload = 1 if store_raw else 0
	settings.download_pictures = 0
	camera = MagicMock()
	camera.zone = zone
	camera.direction = direction
	camera.camera_label = "Compound Entry"
	camera.enabled = 1 if camera_enabled else 0
	settings.get_camera.return_value = camera if camera_enabled or zone else None
	return settings


class IngestionCase(unittest.TestCase):
	def setUp(self):
		frappe.db.delete("ANPR Event Log")
		self.addCleanup(frappe.db.rollback)

	def ingest(self, event, settings=None, source="Callback"):
		return anpr.ingest_event(event, source=source, settings=settings or fake_settings())


class TestIdempotence(IngestionCase):
	def test_same_event_twice_yields_one_row(self):
		first = self.ingest(anpr_event())
		second = self.ingest(anpr_event())

		self.assertIsNotNone(first)
		self.assertIsNone(second, "the duplicate should be skipped, not inserted")
		self.assertEqual(frappe.db.count("ANPR Event Log"), 1)

	def test_push_and_reconcile_of_one_read_collapse(self):
		"""The same read arriving by both routes must not double-count."""
		self.ingest(anpr_event(), source="Callback")

		record = {
			"crossRecordSyscode": "evt-1",
			"cameraIndexCode": CAMERA,
			"plateNo": "12345",
			"plateCategory": "13",
			"crossTime": "2026-08-26T09:15:00+04:00",
			"combinePlateLicense": "AUH-13-12345",
		}
		reconciled = {
			"eventId": record["crossRecordSyscode"],
			"srcIndex": record["cameraIndexCode"],
			"happenTime": record["crossTime"],
			"data": record,
		}
		self.assertIsNone(self.ingest(reconciled, source="Reconcile"))
		self.assertEqual(frappe.db.count("ANPR Event Log"), 1)

	def test_distinct_passes_are_kept_apart(self):
		"""A car leaving and returning is two reads, not one."""
		self.ingest(anpr_event(event_id="evt-1", happen_time="2026-08-26T09:15:00+04:00"))
		self.ingest(anpr_event(event_id="evt-2", happen_time="2026-08-26T11:40:00+04:00"))
		self.assertEqual(frappe.db.count("ANPR Event Log"), 2)

	def test_same_plate_at_two_cameras_is_two_reads(self):
		self.ingest(anpr_event(event_id="e", camera="cam-entry-01"))
		self.ingest(anpr_event(event_id="e", camera="cam-exit-01"))
		self.assertEqual(frappe.db.count("ANPR Event Log"), 2)

	def test_concurrent_insert_race_is_absorbed(self):
		"""Two workers on one event: the unique key decides, no exception escapes."""
		self.ingest(anpr_event())
		with patch.object(anpr.frappe.db, "exists", return_value=False):
			self.assertIsNone(self.ingest(anpr_event()))
		self.assertEqual(frappe.db.count("ANPR Event Log"), 1)


class TestFieldExtraction(IngestionCase):
	def test_plate_identity_is_extracted(self):
		name = self.ingest(anpr_event())
		doc = frappe.get_doc("ANPR Event Log", name)

		self.assertEqual(doc.plate_no, "12345")
		self.assertEqual(doc.plate_category, "13")
		self.assertEqual(doc.plate_area_name, "AUH")
		self.assertEqual(doc.plate_area_value, 256)
		self.assertEqual(doc.combine_plate_license, "AUH-13-12345")

	def test_general_mode_normalises_to_the_number_alone(self):
		name = self.ingest(anpr_event(), settings=fake_settings(mena=False))
		self.assertEqual(frappe.db.get_value("ANPR Event Log", name, "normalised_plate"), "12345")

	def test_mena_mode_normalises_to_the_combined_licence(self):
		name = self.ingest(anpr_event(), settings=fake_settings(mena=True))
		self.assertEqual(
			frappe.db.get_value("ANPR Event Log", name, "normalised_plate"), "AUH1312345"
		)

	def test_direction_comes_from_the_camera_map_not_the_event(self):
		"""vehicleDirectionType is motion relative to the lens, never entry/exit.

		The event says direction type 1 (approaching the lens); the camera map says this
		is the Exit camera. The map must win.
		"""
		settings = fake_settings(direction="Exit")
		name = self.ingest(anpr_event(), settings=settings)
		self.assertEqual(frappe.db.get_value("ANPR Event Log", name, "direction"), "Exit")

	def test_event_time_is_converted_to_site_local(self):
		name = self.ingest(anpr_event())
		stored = frappe.db.get_value("ANPR Event Log", name, "event_time")
		self.assertIsNotNone(stored)
		# Round-tripping back to the platform format must land on the original instant.
		self.assertEqual(
			anpr.from_platform(to_platform(stored)),
			anpr.from_platform("2026-08-26T09:15:00+04:00"),
		)

	def test_raw_payload_is_optional(self):
		name = self.ingest(anpr_event(), settings=fake_settings(store_raw=False))
		self.assertIsNone(frappe.db.get_value("ANPR Event Log", name, "raw_payload"))


class TestUnmappedCamera(IngestionCase):
	def test_unmapped_camera_is_logged_but_ignored(self):
		"""A camera can be commissioned before anyone maps it. Record the read anyway."""
		settings = fake_settings()
		settings.get_camera.return_value = None

		name = self.ingest(anpr_event(camera="cam-unknown"), settings=settings)
		doc = frappe.get_doc("ANPR Event Log", name)

		self.assertEqual(doc.match_status, "Ignored")
		self.assertFalse(doc.direction, "an unmapped camera has no semantic direction")
		self.assertTrue(doc.notes)

	def test_disabled_camera_is_ignored(self):
		name = self.ingest(anpr_event(), settings=fake_settings(camera_enabled=False))
		self.assertEqual(frappe.db.get_value("ANPR Event Log", name, "match_status"), "Ignored")


class TestDedupeKey(unittest.TestCase):
	def test_key_is_stable(self):
		a = anpr.build_dedupe_key("e1", "cam", "12345", "2026-08-26 09:15:00")
		b = anpr.build_dedupe_key("e1", "cam", "12345", "2026-08-26 09:15:00")
		self.assertEqual(a, b)

	def test_plate_formatting_does_not_change_the_key(self):
		a = anpr.build_dedupe_key("e1", "cam", "12-345", "2026-08-26 09:15:00")
		b = anpr.build_dedupe_key("e1", "cam", "12345", "2026-08-26 09:15:00")
		self.assertEqual(a, b)

	def test_different_time_gives_a_different_key(self):
		a = anpr.build_dedupe_key("e1", "cam", "12345", "2026-08-26 09:15:00")
		b = anpr.build_dedupe_key("e1", "cam", "12345", "2026-08-26 09:16:00")
		self.assertNotEqual(a, b)
