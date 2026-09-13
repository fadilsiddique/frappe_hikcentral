# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Whitelisted endpoints.

:func:`event_receiver` is ``allow_guest`` and therefore reachable from the internet. It
authenticates on the subscription token, does the minimum possible work, and hands
everything else to a background job — a slow receiver means the platform's retry queue
backs up, and it only caches 500 events for a day.

Every administrative method is gated on System Manager.
"""

import hmac
import json

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint

from frappe_hikcentral.client import HikCentralClient
from frappe_hikcentral.utils.plates import AREA_GENERAL, AREA_MENA

VERSION_ENDPOINT = "/artemis/api/common/v1/version"
AREA_GET = "/artemis/api/resource/v1/vehicle/area/get"

MAX_CALLBACK_BYTES = 1024 * 1024  # 1 MB

# The guide states the subscription token is echoed in the HTTP header of every pushed
# event but never names the header. These are the plausible spellings; the configured
# name is always tried first. Narrow this to the real one once an event is observed.
TOKEN_HEADER_CANDIDATES = ("token", "Token", "X-Ca-Token", "Authorization")

# Requests are authenticated by a shared token, so a caller who fails is either
# misconfigured or hostile. Keep the ceiling low and independent of the configured
# per-minute limit, which governs accepted traffic.
DEFAULT_CALLBACK_RATE_LIMIT = 120


def _callback_rate_limit():
	"""Read the configured ceiling without forcing a full document load per request."""
	try:
		return cint(frappe.db.get_single_value("HikCentral Settings", "callback_rate_limit")) or \
			DEFAULT_CALLBACK_RATE_LIMIT
	except Exception:
		return DEFAULT_CALLBACK_RATE_LIMIT


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=_callback_rate_limit, seconds=60)
def event_receiver():
	"""Receive pushed ANPR events from HikCentral.

	Acknowledges immediately and processes asynchronously. The platform only wants to
	know the push was accepted; anything slower risks its retry backlog.
	"""
	settings = frappe.get_single("HikCentral Settings")

	# Do not reveal whether the integration exists on this site.
	if not settings.enabled:
		raise frappe.AuthenticationError

	expected = settings.get_callback_token()
	if not expected or not _token_matches(settings, expected):
		# Log the fact, never the supplied credential.
		frappe.log_error(
			title="HikCentral: rejected an unauthenticated event callback",
			message=f"Remote address: {frappe.local.request_ip}",
		)
		raise frappe.AuthenticationError

	raw = frappe.request.data or b""
	if len(raw) > MAX_CALLBACK_BYTES:
		# Answer in the platform's own envelope so it does not retry a payload that will
		# never fit.
		return {"code": "1", "msg": "Payload too large"}

	try:
		payload = json.loads(raw)
	except (ValueError, TypeError):
		return {"code": "1", "msg": "Invalid JSON"}

	if (payload or {}).get("method") != "OnEventNotify":
		return {"code": "0", "msg": "Success"}

	frappe.enqueue(
		"frappe_hikcentral.anpr.ingest_events",
		queue="short",
		payload=payload,
		source="Callback",
	)

	return {"code": "0", "msg": "Success"}


def _token_matches(settings, expected):
	"""Constant-time comparison against whichever header carries the token."""
	headers = frappe.request.headers
	configured = (settings.callback_token_header or "").strip()

	names = [configured] if configured else []
	names += [n for n in TOKEN_HEADER_CANDIDATES if n.lower() != configured.lower()]

	for name in names:
		if not name:
			continue
		supplied = headers.get(name)
		if not supplied:
			continue
		# The platform echoes the token verbatim, but a proxy may add a Bearer prefix.
		candidate = supplied.strip()
		if candidate.lower().startswith("bearer "):
			candidate = candidate[7:].strip()
		if hmac.compare_digest(candidate, expected):
			return True
	return False


# ----------------------------------------------------------------------
# Administration
# ----------------------------------------------------------------------


@frappe.whitelist()
def test_connection():
	"""Verify credentials and signing end to end. The first thing to get green."""
	frappe.only_for("System Manager")
	data = HikCentralClient().post(VERSION_ENDPOINT, {})
	return {"ok": True, "version": data}


@frappe.whitelist()
def detect_area_mode():
	"""Read the platform's area mode and store it.

	This decides whether a plate's identity is the bare number or
	``plateAreaName-plateCategory-plateNo``, so it must be right before any plate is
	pushed or matched.
	"""
	frappe.only_for("System Manager")
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		AREA_MODE_LABELS,
	)

	data = HikCentralClient().post(AREA_GET, {}) or {}
	current = data.get("currentArea")
	if current is None:
		frappe.throw(_("The platform did not report an area mode."))

	label = AREA_MODE_LABELS.get(cint(current))
	if not label:
		frappe.throw(_("The platform reported an unknown area mode: {0}").format(current))

	frappe.db.set_single_value("HikCentral Settings", "area_mode", label)
	return {
		"area_mode": label,
		"mena": cint(current) == AREA_MENA,
		"general": cint(current) == AREA_GENERAL,
		"match_rules": {
			"plate_size": data.get("plateSize"),
			"plate_type": data.get("plateType"),
			"plate_color": data.get("plateColor"),
		},
	}


@frappe.whitelist()
def subscribe():
	frappe.only_for("System Manager")
	from frappe_hikcentral.anpr import subscribe as _subscribe

	return _subscribe()


@frappe.whitelist()
def view_subscription():
	frappe.only_for("System Manager")
	from frappe_hikcentral.anpr import view_subscription as _view

	return _view()


@frappe.whitelist()
def unsubscribe():
	frappe.only_for("System Manager")
	from frappe_hikcentral.anpr import unsubscribe as _unsubscribe

	return _unsubscribe()


@frappe.whitelist()
def run_reconcile_now(window_hours=None):
	frappe.only_for("System Manager")
	from frappe_hikcentral.anpr import reconcile

	return reconcile(window_hours=cint(window_hours) or None)
