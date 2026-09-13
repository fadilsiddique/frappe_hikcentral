# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Conversion between HikCentral's offset-bearing ISO 8601 strings and Frappe datetimes.

HikCentral speaks ``2026-08-15T15:53:47.000+04:00``. Frappe stores naive datetimes in
the site timezone. Getting this wrong yields timestamps that are silently off by hours —
they look plausible in a report and are simply wrong, which is worse than an error.

Note the site timezone is **not** assumed to be the platform's. Everything routes through
``frappe.utils.get_system_timezone()``; no offset is ever hardcoded.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import get_datetime, get_system_timezone


def _site_tz():
	return ZoneInfo(get_system_timezone())


def to_platform(value):
	"""Naive site-local datetime (or parseable string) → ``2026-08-26T15:00:00+04:00``.

	The platform documents the format as ``yyyy-MM-ddTHH:mm:ss+current time zone`` and
	rejects a bare naive string, so the offset is always emitted.
	"""
	if value is None:
		return None

	dt = get_datetime(value)
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=_site_tz())

	# isoformat() renders +04:00 for whole-hour zones and +05:30 for half-hour ones,
	# both of which the platform accepts. Drop microseconds — the platform's own
	# examples are second-precision.
	return dt.replace(microsecond=0).isoformat()


def from_platform(value):
	"""``2026-08-15T15:53:47.000+04:00`` → naive datetime in the site timezone.

	Tolerates a missing offset (treated as already site-local) and the trailing ``Z``
	form, neither of which the guide promises but both of which appear in the wild.
	"""
	if not value:
		return None
	if isinstance(value, datetime):
		dt = value
	else:
		text = str(value).strip().replace(" ", "T")
		if text.endswith("Z"):
			text = text[:-1] + "+00:00"
		try:
			dt = datetime.fromisoformat(text)
		except ValueError:
			# Last resort: let Frappe's parser try, and treat the result as site-local.
			return get_datetime(value)

	if dt.tzinfo is None:
		return dt.replace(microsecond=0)

	return dt.astimezone(_site_tz()).replace(tzinfo=None, microsecond=0)


def platform_window(start, end, max_days=31):
	"""Clamp a search window to the platform's documented maximum span.

	``crossRecords/page`` rejects a start→end span longer than 31 days. Clamping here
	rather than at each call site means a mis-set ``reconcile_window_hours`` degrades to
	a shorter window instead of erroring every tick.
	"""
	start_dt = get_datetime(start)
	end_dt = get_datetime(end)
	if end_dt < start_dt:
		start_dt, end_dt = end_dt, start_dt
	if end_dt - start_dt > timedelta(days=max_days):
		start_dt = end_dt - timedelta(days=max_days)
	return to_platform(start_dt), to_platform(end_dt)


def now_platform():
	"""Current site time as a platform-formatted string."""
	return to_platform(frappe.utils.now_datetime())


def utc_offset_string(dt=None):
	"""The site's current UTC offset, for display in settings and diagnostics."""
	dt = dt or datetime.now(_site_tz())
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=_site_tz())
	offset = dt.utcoffset() or timedelta(0)
	total = int(offset.total_seconds())
	sign_char = "+" if total >= 0 else "-"
	total = abs(total)
	return f"UTC{sign_char}{total // 3600:02d}:{(total % 3600) // 60:02d}"


__all__ = [
	"from_platform",
	"now_platform",
	"platform_window",
	"timezone",
	"to_platform",
	"utc_offset_string",
]
