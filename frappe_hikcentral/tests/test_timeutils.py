# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Timezone round-trip tests.

HikCentral speaks offset-bearing ISO 8601; Frappe stores naive site-local datetimes.
Getting this wrong produces timestamps that are silently off by hours — they look
plausible in a report and are simply wrong, which is worse than an error. The site
timezone is deliberately never assumed to equal the platform's.
"""

import unittest
from datetime import datetime
from unittest.mock import patch

from frappe_hikcentral.utils.timeutils import (
	from_platform,
	platform_window,
	to_platform,
)


def _with_tz(name):
	"""Pin the site timezone so these assertions do not depend on site configuration."""
	return patch("frappe_hikcentral.utils.timeutils.get_system_timezone", return_value=name)


class TestFromPlatform(unittest.TestCase):
	def test_offset_is_converted_into_site_local(self):
		"""A +04:00 reading seen from an IST site is 90 minutes later on the clock."""
		with _with_tz("Asia/Kolkata"):
			result = from_platform("2026-08-15T15:53:47.000+04:00")
		self.assertEqual(result, datetime(2026, 8, 15, 17, 23, 47))
		self.assertIsNone(result.tzinfo)

	def test_matching_timezone_is_a_no_op_on_the_clock(self):
		with _with_tz("Asia/Dubai"):
			result = from_platform("2026-08-15T15:53:47.000+04:00")
		self.assertEqual(result, datetime(2026, 8, 15, 15, 53, 47))

	def test_zulu_form_is_tolerated(self):
		with _with_tz("Asia/Dubai"):
			result = from_platform("2026-08-15T11:53:47Z")
		self.assertEqual(result, datetime(2026, 8, 15, 15, 53, 47))

	def test_naive_input_is_treated_as_site_local(self):
		with _with_tz("Asia/Dubai"):
			result = from_platform("2026-08-15T15:53:47")
		self.assertEqual(result, datetime(2026, 8, 15, 15, 53, 47))

	def test_blank_is_none(self):
		self.assertIsNone(from_platform(None))
		self.assertIsNone(from_platform(""))


class TestToPlatform(unittest.TestCase):
	def test_offset_is_always_emitted(self):
		"""The platform rejects a bare naive string."""
		with _with_tz("Asia/Dubai"):
			result = to_platform(datetime(2026, 8, 26, 15, 0, 0))
		self.assertEqual(result, "2026-08-26T15:00:00+04:00")

	def test_half_hour_zone_renders_correctly(self):
		with _with_tz("Asia/Kolkata"):
			result = to_platform(datetime(2026, 8, 26, 15, 0, 0))
		self.assertEqual(result, "2026-08-26T15:00:00+05:30")

	def test_microseconds_are_dropped(self):
		with _with_tz("Asia/Dubai"):
			result = to_platform(datetime(2026, 8, 26, 15, 0, 0, 123456))
		self.assertEqual(result, "2026-08-26T15:00:00+04:00")

	def test_blank_is_none(self):
		self.assertIsNone(to_platform(None))


class TestRoundTrip(unittest.TestCase):
	def test_round_trip_is_lossless_to_the_second(self):
		"""The property that actually matters: no drift in either direction."""
		original = datetime(2026, 8, 26, 15, 0, 0)
		for tz in ("Asia/Dubai", "Asia/Kolkata", "UTC", "America/New_York"):
			with _with_tz(tz):
				self.assertEqual(from_platform(to_platform(original)), original, tz)

	def test_round_trip_across_a_dst_boundary(self):
		"""A zone that observes DST must still round-trip on the day it changes."""
		with _with_tz("America/New_York"):
			for moment in (datetime(2026, 3, 8, 1, 30), datetime(2026, 11, 1, 3, 30)):
				self.assertEqual(from_platform(to_platform(moment)), moment)


class TestPlatformWindow(unittest.TestCase):
	def test_span_is_clamped_to_the_documented_maximum(self):
		"""crossRecords/page rejects a span over 31 days."""
		with _with_tz("Asia/Dubai"):
			start, end = platform_window(datetime(2026, 1, 1), datetime(2026, 6, 1))
			self.assertEqual(from_platform(end) - from_platform(start), _days(31))

	def test_short_window_is_left_alone(self):
		with _with_tz("Asia/Dubai"):
			start, end = platform_window(datetime(2026, 8, 26, 0, 0), datetime(2026, 8, 26, 6, 0))
			self.assertEqual(from_platform(start), datetime(2026, 8, 26, 0, 0))
			self.assertEqual(from_platform(end), datetime(2026, 8, 26, 6, 0))

	def test_reversed_arguments_are_corrected(self):
		with _with_tz("Asia/Dubai"):
			start, end = platform_window(datetime(2026, 8, 26, 6, 0), datetime(2026, 8, 26, 0, 0))
			self.assertLess(from_platform(start), from_platform(end))


def _days(n):
	from datetime import timedelta

	return timedelta(days=n)
