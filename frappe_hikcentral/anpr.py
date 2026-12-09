# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""ANPR event subscription, ingestion and reconciliation.

Ingestion stops at the ``ANPR Event Log`` row. What a read *means* is decided by
consuming apps via an ``after_insert`` hook — this module never looks at bookings,
barriers or business rules.

Reconciliation is not optional. The platform documents three failure modes: on an OpenAPI
restart it re-pushes the events from the outage; on a third-party or network failure it
caches at most 500 events for at most one day; and during a HikCentral platform exception
it does not push at all. The third case loses events permanently unless they are polled
back, so a periodic sweep of the passing records is the only way to be sure a gate read
was not silently dropped.
"""

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, now_datetime

from frappe_hikcentral.client import HikCentralClient
from frappe_hikcentral.utils.plates import (
	area_from_combined,
	area_name,
	area_value,
	combine_plate_license,
	is_emirate,
	identity_key,
	normalise_plate,
	strip_plate_code,
)
from frappe_hikcentral.utils.timeutils import from_platform, platform_window

EVENT_SUBSCRIBE = "/artemis/api/eventService/v1/eventSubscriptionByEventTypes"
EVENT_SUBSCRIPTION_VIEW = "/artemis/api/eventService/v1/eventSubscriptionView"
EVENT_UNSUBSCRIBE = "/artemis/api/eventService/v1/eventUnSubscriptionByEventTypes"
CROSS_RECORDS = "/artemis/api/pms/v1/crossRecords/page"
IMAGE = "/artemis/api/pms/v1/image"

# License Plate Information Uploading — the one ANPR event type the platform will accept
# a subscription for. See HikCentral Settings.subscribed_event_types for why 130/131
# cannot be used.
EVENT_TYPE_LICENSE_PLATE_UPLOAD = 131622


# ----------------------------------------------------------------------
# Subscription
# ----------------------------------------------------------------------


def subscribe(settings=None):
	"""Subscribe to the configured event types, pointing the platform at our receiver."""
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	settings = settings or HikCentralSettings.get_instance()
	event_types = settings.get_event_types()
	if not event_types:
		frappe.throw(_("No event types are configured in HikCentral Settings."))

	token = settings.get_callback_token()
	if not token:
		frappe.throw(
			_("Set a Callback Token before subscribing — it is the only thing authenticating "
			  "the public event endpoint.")
		)

	# Codes outside the platform's documented range are rejected for the whole request,
	# so say which one is at fault rather than letting the platform answer with a generic
	# parameter error.
	for code in event_types:
		if not (100000 <= code <= 2147483647):
			frappe.throw(
				_("Event type {0} is outside the range the platform accepts (100000-2147483647).").format(code)
			)

	client = HikCentralClient(settings)
	client.post(
		EVENT_SUBSCRIBE,
		{
			"eventTypes": event_types,
			"eventDest": settings.get_callback_url(),
			"token": token,
			"passBack": 0,
		},
	)

	settings.db_set("subscription_active", 1)
	settings.db_set("subscribed_on", now_datetime())
	return {"event_types": event_types, "event_dest": settings.get_callback_url()}


def view_subscription(settings=None):
	"""Ask the platform what this user is currently subscribed to."""
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	settings = settings or HikCentralSettings.get_instance()
	return HikCentralClient(settings).post(EVENT_SUBSCRIPTION_VIEW, {})


def unsubscribe(settings=None):
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	settings = settings or HikCentralSettings.get_instance()
	client = HikCentralClient(settings)
	client.post(EVENT_UNSUBSCRIBE, {"eventTypes": settings.get_event_types()})
	settings.db_set("subscription_active", 0)
	return True


# ----------------------------------------------------------------------
# Ingestion
# ----------------------------------------------------------------------


def build_dedupe_key(event_id=None, camera_index_code=None, plate=None, event_time=None):
	"""A stable identity for one camera read.

	``eventId`` alone is not enough: the guide states that a repeated occurrence of the
	same event carries the same ID, and the same read also arrives a second time through
	reconciliation. Folding in the timestamp keeps genuinely distinct passes distinct
	while still collapsing the push/poll duplicate, which shares both values.
	"""
	basis = "|".join(
		str(part or "")
		for part in (event_id, camera_index_code, normalise_plate(plate), event_time)
	)
	return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _camera_context(settings, camera_index_code):
	"""Resolve a camera index code to (zone, direction, label).

	An unmapped camera is not an error — a camera may be commissioned before anyone adds
	it to the map. The read is still worth recording; it simply cannot be dispatched.
	"""
	row = settings.get_camera(camera_index_code)
	if not row:
		return None, None, None, False
	return row.zone, row.direction, row.camera_label, bool(row.enabled)


def _extract_plate_fields(data, settings):
	"""Pull plate identity out of an ANPR event or a passing record.

	The two shapes differ: pushed events carry the emirate in ``siraCountryValue`` /
	``siraCountryName`` and no combined licence, while passing records carry
	``combinePlateLicense`` directly.
	"""
	plate_no = data.get("plateNo") or data.get("plateLicense") or ""
	plate_category = data.get("plateCategory")

	area_label = data.get("siraCountryName") or data.get("plateAreaName")
	area_number = data.get("siraCountryValue")
	if area_number in (None, "") and data.get("plateArea") not in (None, ""):
		area_number = data.get("plateArea")

	# `country` is the country (66 = UAE) on pushed events, but on passing records taken
	# in MENA mode it is the emirate (260 = AJM). The combined licence carries the same
	# emirate as its prefix. Prefer whichever source names an emirate.
	candidates = [
		area_name(area_number),
		area_name(area_label),
		area_from_combined(data.get("combinePlateLicense")),
		area_name(data.get("country")),
	]
	candidates = [c for c in candidates if c]
	resolved_area = next((c for c in candidates if is_emirate(c)), None) or (
		candidates[0] if candidates else None
	)

	# Cameras read the whole plate text, so the code often arrives glued to the number
	# (plateNo "BB41635", plateCategory "BB") and the platform's own combined licence
	# repeats it ("DXB-BB-BB41635"). Store the bare number and build the combined
	# licence ourselves: DXB-BB-41635. The untouched read stays in raw_payload.
	stripped = strip_plate_code(plate_no, plate_category)
	number = stripped if stripped and stripped != normalise_plate(plate_no) else plate_no
	combined = combine_plate_license(number, plate_category, resolved_area)

	return {
		"plate_no": number,
		"plate_category": plate_category,
		"plate_area_name": resolved_area,
		"plate_area_value": area_value(resolved_area),
		"combine_plate_license": combined,
		"normalised_plate": identity_key(
			plate_no, plate_category, resolved_area, mena=settings.is_mena()
		),
	}


def ingest_event(event, source="Callback", settings=None):
	"""Insert one ``ANPR Event Log`` row. Idempotent.

	Returns the row name, or ``None`` when the event was a duplicate. Duplicates are the
	normal case during reconciliation, not a problem to report.
	"""
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	settings = settings or HikCentralSettings.get_instance()
	data = event.get("data") or {}
	if isinstance(data, str):
		try:
			data = json.loads(data)
		except (ValueError, TypeError):
			data = {}

	camera_index_code = event.get("srcIndex") or data.get("cameraIndexCode")
	event_time = from_platform(event.get("happenTime") or data.get("crossTime"))
	plate_fields = _extract_plate_fields(data, settings)
	event_id = event.get("eventId") or data.get("crossRecordSyscode")
	# The dedupe key is built from the plate exactly as the camera sent it, so rows
	# logged before plate numbers were cleaned still collapse with their reconcile copy.
	raw_plate = data.get("plateNo") or data.get("plateLicense") or ""

	# Pushed events never carry the emirate, even in MENA mode. Fetch it from the
	# platform's passing record before the row exists, so the row is born with it and
	# consumers matching on after_insert see the full plate identity. One quick try;
	# if the record is not there yet the row is inserted as-is and resolved afterwards.
	if source == "Callback" and needs_emirate({
		"plate_no": plate_fields["plate_no"],
		"plate_area_name": plate_fields["plate_area_name"],
		"camera_index_code": camera_index_code,
		"event_time": event_time,
	}):
		record = _find_passing_record(
			HikCentralClient(settings), camera_index_code, event_time, event_id,
			plate_fields["plate_no"], plate_fields["plate_category"], quiet=True,
		)
		if record:
			found = _extract_plate_fields(record, settings)
			if is_emirate(found.get("plate_area_name")):
				plate_fields.update({
					k: found[k]
					for k in ("plate_area_name", "plate_area_value", "combine_plate_license", "normalised_plate")
				})

	dedupe_key = build_dedupe_key(
		event_id=event_id,
		camera_index_code=camera_index_code,
		plate=raw_plate,
		event_time=event_time,
	)

	existing = frappe.db.get_value("ANPR Event Log", {"dedupe_key": dedupe_key}, "name")
	if existing:
		# The push for this read usually arrived first and without its emirate; the
		# passing record swept up here may carry it.
		upgrade_plate_area(existing, plate_fields, settings)
		return None

	zone, direction, camera_label, enabled = _camera_context(settings, camera_index_code)

	doc = frappe.get_doc({
		"doctype": "ANPR Event Log",
		"dedupe_key": dedupe_key,
		"event_id": event_id,
		"source": source,
		"event_time": event_time,
		"camera_index_code": camera_index_code,
		"camera_label": camera_label or event.get("srcName"),
		"zone": zone,
		"direction": direction,
		"vehicle_group_index_code": data.get("vehicleGroupIndexCode"),
		"vehicle_pic_uri": data.get("vehiclePicUri"),
		"match_status": "Pending" if enabled else "Ignored",
		"notes": None if enabled else _("Camera is not mapped or is disabled in HikCentral Settings."),
		"raw_payload": json.dumps(event, default=str) if settings.store_raw_payload else None,
		**plate_fields,
	})

	# A failed insert aborts the surrounding transaction on MariaDB, so isolate it —
	# one duplicate in a reconciliation sweep must not discard the rows before it.
	frappe.db.savepoint("ingest_event")
	try:
		doc.insert(ignore_permissions=True)
	except (frappe.UniqueValidationError, frappe.DuplicateEntryError):
		# Two workers raced on the same event — the callback and a reconciliation sweep
		# arriving together is the common case. The unique key did its job; the loser
		# rolls back its own savepoint and reports "already have it", not an error.
		frappe.db.rollback(save_point="ingest_event")
		return None

	if needs_emirate(doc):
		# Pushed events never carry the emirate, even in MENA mode; the platform's
		# stored passing record for the same read does.
		frappe.enqueue(
			"frappe_hikcentral.anpr.resolve_plate_area",
			queue="long",
			job_id=f"hik-area-{doc.name}",
			deduplicate=True,
			enqueue_after_commit=True,
			log_name=doc.name,
		)

	if settings.download_pictures and doc.vehicle_pic_uri:
		frappe.enqueue(
			"frappe_hikcentral.anpr.attach_picture",
			queue="long",
			job_id=f"hik-pic-{doc.name}",
			deduplicate=True,
			log_name=doc.name,
		)

	return doc.name


def ingest_events(payload, source="Callback"):
	"""Ingest every event in a callback payload. Runs in the background."""
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	if isinstance(payload, str):
		payload = json.loads(payload)

	settings = HikCentralSettings.get_instance()
	events = ((payload or {}).get("params") or {}).get("events") or []

	inserted = 0
	for event in events:
		try:
			if ingest_event(event, source=source, settings=settings):
				inserted += 1
		except Exception:
			frappe.log_error(
				title="HikCentral: failed to ingest one ANPR event",
				message=frappe.get_traceback(),
			)
	return inserted


# ----------------------------------------------------------------------
# Emirate
# ----------------------------------------------------------------------

UNREADABLE_PLATES = frozenset({"UNKNOWN", "NOPLATE"})
AREA_LOOKUP_ATTEMPTS = 3
AREA_LOOKUP_WAIT_SECONDS = 10
AREA_LOOKUP_WINDOW_MINUTES = 2


def needs_emirate(doc):
	"""A readable UAE plate whose log row still names only the country."""
	plate = normalise_plate(doc.get("plate_no"))
	if not plate or plate in UNREADABLE_PLATES:
		return False
	if not doc.get("camera_index_code") or not doc.get("event_time"):
		return False
	area = doc.get("plate_area_name")
	return area in (None, "", "UAE")


def upgrade_plate_area(log_name, plate_fields, settings):
	"""Write a more specific area onto an existing log row. Returns True if it changed.

	Only ever upgrades: a country is replaced by an emirate, never the reverse, so a
	later General-mode sweep cannot erase an emirate already captured.
	"""
	new_area = plate_fields.get("plate_area_name")
	if not new_area or not is_emirate(new_area):
		return False

	row = frappe.db.get_value(
		"ANPR Event Log", log_name, ["plate_no", "plate_category", "plate_area_name"], as_dict=True
	)
	if not row or row.plate_area_name == new_area or is_emirate(row.plate_area_name):
		return False

	combined = combine_plate_license(
		strip_plate_code(row.plate_no, row.plate_category) or row.plate_no,
		row.plate_category,
		new_area,
	)
	frappe.db.set_value(
		"ANPR Event Log",
		log_name,
		{
			"plate_area_name": new_area,
			"plate_area_value": area_value(new_area),
			"combine_plate_license": combined,
			"normalised_plate": identity_key(
				row.plate_no, row.plate_category, new_area, mena=settings.is_mena()
			),
		},
		update_modified=False,
	)
	_notify_plate_area_resolved(log_name)
	return True


def _notify_plate_area_resolved(log_name):
	"""Tell consuming apps a row's emirate arrived after insert, so they can re-match.

	Apps register with ``anpr_plate_area_resolved = ["my_app.module.handler"]`` in their
	hooks; each handler receives the log name. A failing handler never blocks another.
	"""
	for method in frappe.get_hooks("anpr_plate_area_resolved") or []:
		try:
			frappe.get_attr(method)(log_name)
		except Exception:
			frappe.log_error(
				title="HikCentral: anpr_plate_area_resolved handler failed",
				message=f"Handler: {method}\nANPR Event Log: {log_name}\n{frappe.get_traceback()}",
			)


def resolve_plate_area(log_name):
	"""Look up one read's passing record and copy its emirate onto the log row.

	The record is matched on ``crossRecordSyscode``, which equals the pushed event's
	``eventId``. The platform may not have written the record when the push lands, so
	the lookup waits and retries a few times before giving up quietly; the hourly
	reconciliation gets another chance at it.
	"""
	import time

	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	doc = frappe.db.get_value(
		"ANPR Event Log",
		log_name,
		["name", "event_id", "event_time", "camera_index_code", "plate_no", "plate_category", "plate_area_name"],
		as_dict=True,
	)
	if not doc or not needs_emirate(doc):
		return

	settings = HikCentralSettings.get_instance()
	client = HikCentralClient(settings)

	for attempt in range(AREA_LOOKUP_ATTEMPTS):
		if attempt:
			time.sleep(AREA_LOOKUP_WAIT_SECONDS)
		try:
			record = _find_passing_record(
				client, doc.camera_index_code, doc.event_time, doc.event_id, doc.plate_no,
				doc.plate_category,
			)
		except Exception:
			frappe.log_error(
				title="HikCentral: emirate lookup failed",
				message=f"ANPR Event Log: {log_name}\n{frappe.get_traceback()}",
			)
			return

		if record:
			upgrade_plate_area(log_name, _extract_plate_fields(record, settings), settings)
			return


def _find_passing_record(
	client, camera_index_code, event_time, event_id, plate_no, plate_category=None, quiet=False
):
	"""The platform's passing record for one read, or ``None``.

	Matched on ``crossRecordSyscode`` (equal to the pushed ``eventId``), falling back to
	the same plate at the same camera within a couple of minutes. ``quiet`` swallows
	errors, for the inline lookup that must never stop a read being logged.
	"""
	try:
		start_str, end_str = platform_window(
			add_to_date(event_time, minutes=-AREA_LOOKUP_WINDOW_MINUTES),
			add_to_date(event_time, minutes=AREA_LOOKUP_WINDOW_MINUTES),
		)
		wanted_plate = normalise_plate(strip_plate_code(plate_no, plate_category))
		fallback = None
		for row in client.iter_pages(
			CROSS_RECORDS,
			{
				"cameraIndexCode": camera_index_code,
				"startTime": start_str,
				"endTime": end_str,
				"sortField": "PassTime",
				"orderType": 0,
			},
			page_size=50,
		):
			if event_id and row.get("crossRecordSyscode") == event_id:
				return row
			if fallback is None and wanted_plate and normalise_plate(
				strip_plate_code(row.get("plateNo"), row.get("plateCategory"))
			) == wanted_plate:
				fallback = row
		return fallback
	except Exception:
		if not quiet:
			raise
		frappe.log_error(
			title="HikCentral: inline emirate lookup failed",
			message=frappe.get_traceback(),
		)
		return None


# ----------------------------------------------------------------------
# Pictures
# ----------------------------------------------------------------------


def attach_picture(log_name):
	"""Resolve a ``Vsm://`` picture URI to real bytes and attach them to the log row.

	The URI is a platform-internal reference, not an HTTP URL — fetching it directly
	would fail. It has to be exchanged through the platform's image endpoint.
	"""
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	doc = frappe.get_doc("ANPR Event Log", log_name)
	if not doc.vehicle_pic_uri or doc.picture:
		return

	settings = HikCentralSettings.get_instance()
	try:
		response = HikCentralClient(settings).post(
			IMAGE, {"picUri": doc.vehicle_pic_uri}, raw=True
		)
		if not response.ok or not response.content:
			return

		file_doc = frappe.get_doc({
			"doctype": "File",
			"file_name": f"anpr-{doc.name}.jpg",
			"attached_to_doctype": "ANPR Event Log",
			"attached_to_name": doc.name,
			"content": response.content,
			"is_private": 1,
		}).insert(ignore_permissions=True)

		doc.db_set("picture", file_doc.file_url)
	except Exception:
		frappe.log_error(
			title="HikCentral: could not resolve ANPR picture",
			message=frappe.get_traceback(),
		)


# ----------------------------------------------------------------------
# Reconciliation
# ----------------------------------------------------------------------


def reconcile(window_hours=None, settings=None):
	"""Sweep the platform's passing records and ingest anything we missed.

	Each enabled camera is queried separately because ``cameraIndexCode`` is a required
	search condition. Returns a per-camera summary.
	"""
	from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
		HikCentralSettings,
	)

	settings = settings or HikCentralSettings.get_instance()
	if not settings.reconcile_enabled:
		return {"skipped": "Reconciliation is disabled in HikCentral Settings."}

	hours = cint(window_hours or settings.reconcile_window_hours or 6)
	end = now_datetime()
	start = add_to_date(end, hours=-hours)
	start_str, end_str = platform_window(start, end)

	client = HikCentralClient(settings)
	page_size = cint(settings.reconcile_page_size) or 200
	summary = {"cameras": {}, "inserted": 0, "seen": 0}

	for camera in settings.cameras or []:
		if not camera.enabled or not camera.camera_index_code:
			continue

		inserted = seen = 0
		try:
			rows = client.iter_pages(
				CROSS_RECORDS,
				{
					"cameraIndexCode": camera.camera_index_code,
					"startTime": start_str,
					"endTime": end_str,
					"sortField": "PassTime",
					"orderType": 0,
				},
				page_size=page_size,
			)
			for record in rows:
				seen += 1
				# Passing records carry their own field names; wrap them in the event
				# shape so a single ingestion path handles both sources.
				event = {
					"eventId": record.get("crossRecordSyscode"),
					"srcIndex": record.get("cameraIndexCode") or camera.camera_index_code,
					"srcType": "camera",
					"srcName": camera.camera_label,
					"happenTime": record.get("crossTime"),
					"data": record,
				}
				if ingest_event(event, source="Reconcile", settings=settings):
					inserted += 1
		except Exception as exc:
			frappe.log_error(
				title="HikCentral: reconciliation failed for one camera",
				message=f"Camera: {camera.camera_index_code}\n{frappe.get_traceback()}",
			)
			summary["cameras"][camera.camera_index_code] = {"error": str(exc)}
			continue

		summary["cameras"][camera.camera_index_code] = {"seen": seen, "inserted": inserted}
		summary["inserted"] += inserted
		summary["seen"] += seen

	settings.db_set("last_reconcile_on", now_datetime())
	return summary


def scheduled_reconcile():
	"""Scheduler entry point. Silent when the integration is off."""
	if not frappe.db.get_single_value("HikCentral Settings", "enabled"):
		return
	if not frappe.db.get_single_value("HikCentral Settings", "reconcile_enabled"):
		return
	try:
		reconcile()
	except Exception:
		frappe.log_error(
			title="HikCentral: scheduled reconciliation failed",
			message=frappe.get_traceback(),
		)
