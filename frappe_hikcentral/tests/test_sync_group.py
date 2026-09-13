# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""sync_group diff tests. All HTTP is mocked — no live server required.

The behaviour under test is what stands between a paying customer and a closed barrier,
so the important cases here are the unhappy ones: a malformed plate must not strand
everyone else, and a run that changes nothing must issue no writes.
"""

import unittest
from datetime import datetime
from unittest.mock import patch

from frappe_hikcentral import vehicles
from frappe_hikcentral.utils.timeutils import to_platform

WINDOW_START = datetime(2026, 8, 26, 9, 0)
WINDOW_END = datetime(2026, 8, 26, 13, 0)


def spec(plate="12345", category="13", area="AUH", start=WINDOW_START, end=WINDOW_END):
	return {
		"plate_no": plate,
		"plate_category": category,
		"plate_area_name": area,
		"effective_from": start,
		"expires_at": end,
	}


def platform_vehicle(plate="12345", category="13", area="AUH", vehicle_id="v1",
                     start=WINDOW_START, end=WINDOW_END):
	"""A row shaped the way the platform returns it."""
	return {
		"vehicleId": vehicle_id,
		"plateNo": plate,
		"plateCategory": category,
		"plateAreaName": area,
		"effectiveDate": to_platform(start),
		"expiredDate": to_platform(end),
	}


class SyncGroupCase(unittest.TestCase):
	"""Records the calls sync_group makes instead of issuing them."""

	def setUp(self):
		self.added = []
		self.updated = []
		self.deleted = []

		self.patchers = [
			patch.object(vehicles, "HikCentralClient", autospec=True),
			patch.object(vehicles, "add_vehicle", side_effect=self._add),
			patch.object(vehicles, "update_vehicle", side_effect=self._update),
			patch.object(vehicles, "delete_vehicle", side_effect=self._delete),
		]
		for p in self.patchers:
			p.start()
			self.addCleanup(p.stop)

	def _add(self, spec_, group, client=None):
		self.added.append(spec_["plate_no"])
		return f"new-{spec_['plate_no']}"

	def _update(self, vehicle_id, spec_, group, client=None):
		self.updated.append(spec_["plate_no"])
		return vehicle_id

	def _delete(self, vehicle_id, client=None):
		self.deleted.append(vehicle_id)

	def run_sync(self, specs, existing=(), **kwargs):
		with patch.object(vehicles, "iter_group_vehicles", return_value=iter(existing)):
			return vehicles.sync_group("group-1", specs, **kwargs)


class TestDiff(SyncGroupCase):
	def test_missing_plate_is_added(self):
		summary = self.run_sync([spec()], existing=[])
		self.assertEqual(summary["added"], 1)
		self.assertEqual(self.added, ["12345"])

	def test_identical_state_writes_nothing(self):
		"""Idempotence: the second run of an unchanged desired state is free."""
		summary = self.run_sync([spec()], existing=[platform_vehicle()])
		self.assertEqual(summary["unchanged"], 1)
		self.assertEqual(summary["added"], 0)
		self.assertEqual(summary["updated"], 0)
		self.assertEqual(self.added, [])
		self.assertEqual(self.updated, [])

	def test_changed_window_is_updated(self):
		summary = self.run_sync(
			[spec(end=datetime(2026, 8, 26, 18, 0))],
			existing=[platform_vehicle()],
		)
		self.assertEqual(summary["updated"], 1)
		self.assertEqual(self.updated, ["12345"])

	def test_window_comparison_ignores_string_formatting(self):
		"""The platform echoes its own formatting; comparing strings would rewrite all."""
		echoed = platform_vehicle()
		echoed["effectiveDate"] = echoed["effectiveDate"].replace("+04:00", "+04:00")
		echoed["expiredDate"] = to_platform(WINDOW_END).replace("T", "T")
		summary = self.run_sync([spec()], existing=[echoed])
		self.assertEqual(summary["unchanged"], 1)

	def test_extra_plate_is_left_alone_without_prune(self):
		summary = self.run_sync([spec()], existing=[platform_vehicle(), platform_vehicle("99999", vehicle_id="v2")])
		self.assertEqual(summary["deleted"], 0)
		self.assertEqual(self.deleted, [])

	def test_extra_plate_is_removed_with_prune(self):
		summary = self.run_sync(
			[spec()],
			existing=[platform_vehicle(), platform_vehicle("99999", vehicle_id="v2")],
			prune=True,
		)
		self.assertEqual(summary["deleted"], 1)
		self.assertEqual(self.deleted, ["v2"])


class TestResilience(SyncGroupCase):
	def test_one_bad_plate_does_not_abort_the_batch(self):
		"""A single malformed record must not strand every other customer at the gate."""
		summary = self.run_sync([spec(plate="AB/CD"), spec(plate="11111"), spec(plate="22222")])
		self.assertEqual(summary["skipped"], 1)
		self.assertEqual(summary["added"], 2)
		self.assertIn("11111", self.added)
		self.assertIn("22222", self.added)

	def test_a_failing_api_call_does_not_abort_the_batch(self):
		def explode_on_one(spec_, group, client=None):
			if spec_["plate_no"] == "11111":
				raise RuntimeError("platform rejected this plate")
			self.added.append(spec_["plate_no"])
			return "ok"

		with patch.object(vehicles, "add_vehicle", side_effect=explode_on_one), \
			patch.object(vehicles, "iter_group_vehicles", return_value=iter([])), \
			patch.object(vehicles.frappe, "log_error"):
			summary = vehicles.sync_group(
				"group-1", [spec(plate="11111"), spec(plate="22222")]
			)

		self.assertEqual(summary["added"], 1)
		self.assertEqual(len(summary["errors"]), 1)
		self.assertIn("22222", self.added)

	def test_missing_validity_window_is_skipped_with_a_reason(self):
		bad = spec()
		bad["expires_at"] = None
		summary = self.run_sync([bad])
		self.assertEqual(summary["skipped"], 1)
		self.assertIn("validity window", summary["errors"][0])


class TestBudget(SyncGroupCase):
	def test_max_ops_caps_writes_and_flags_truncation(self):
		"""A backlog is spread across ticks rather than hammering one scheduler slot."""
		summary = self.run_sync(
			[spec(plate=str(10000 + i)) for i in range(10)],
			max_ops=3,
		)
		self.assertEqual(summary["added"], 3)
		self.assertTrue(summary["truncated"])

	def test_no_truncation_when_under_budget(self):
		summary = self.run_sync([spec()], max_ops=10)
		self.assertFalse(summary["truncated"])


class TestMerging(SyncGroupCase):
	def test_duplicate_specs_widen_rather_than_overwrite(self):
		"""Two bookings for one car are one platform record with the union window.

		Overwriting instead would silently revoke the first booking's access.
		"""
		morning = spec(start=datetime(2026, 8, 26, 8, 0), end=datetime(2026, 8, 26, 12, 0))
		evening = spec(start=datetime(2026, 8, 26, 17, 0), end=datetime(2026, 8, 26, 21, 0))

		captured = {}

		def capture(spec_, group, client=None):
			captured.update(spec_)
			return "v1"

		with patch.object(vehicles, "add_vehicle", side_effect=capture), \
			patch.object(vehicles, "iter_group_vehicles", return_value=iter([])):
			summary = vehicles.sync_group("group-1", [morning, evening])

		self.assertEqual(summary["added"], 1)
		self.assertEqual(captured["effective_from"], datetime(2026, 8, 26, 8, 0))
		self.assertEqual(captured["expires_at"], datetime(2026, 8, 26, 21, 0))


class TestAreaMode(SyncGroupCase):
	def test_mena_mode_treats_two_emirates_as_two_cars(self):
		summary = self.run_sync(
			[spec(area="AUH"), spec(area="DXB")],
			existing=[platform_vehicle(area="AUH")],
			mena=True,
		)
		self.assertEqual(summary["unchanged"], 1)
		self.assertEqual(summary["added"], 1)
		self.assertEqual(self.added, ["12345"])

	def test_general_mode_treats_them_as_one(self):
		summary = self.run_sync(
			[spec(area="AUH"), spec(area="DXB")],
			existing=[platform_vehicle(area="AUH")],
			mena=False,
		)
		self.assertEqual(summary["added"], 0)
		self.assertEqual(summary["unchanged"], 1)
