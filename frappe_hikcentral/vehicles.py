# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Vehicle group and vehicle management on the HikCentral platform.

The public contract for consuming apps is :func:`sync_group`: hand it the plates that
*should* be allowed right now, and it makes the platform match. Nothing here knows why a
plate deserves access — that decision belongs to the consuming app.

Why declarative sync rather than "add on submit, delete on cancel"
------------------------------------------------------------------
Imperative hooks drift the moment a job fails, a booking is amended, the platform is
briefly unreachable, or someone edits a record in Desk. The drift is invisible, because
nothing re-checks — and the failure mode is a paying customer stopped at a closed
barrier. A reconciler that answers "which plates should be allowed right now?" and makes
the platform agree cannot drift for longer than one tick.

Vehicle spec
------------
A spec is a plain dict::

    {
        "plate_no": "12345",            # required
        "plate_category": "13",         # the UAE plate code
        "plate_area_name": "AUH",       # emirate code; resolved to the plateArea enum
        "effective_from": datetime,     # site-local naive
        "expires_at": datetime,         # site-local naive
        "owner_name": "Alan Liu",       # optional, split into given/family names
        "phone_no": "+9715...",         # optional
    }
"""

import frappe
from frappe import _

from frappe_hikcentral.client import HikCentralClient
from frappe_hikcentral.utils.plates import (
	area_value,
	identity_key,
	is_valid_plate_component,
)
from frappe_hikcentral.utils.timeutils import from_platform, to_platform

VEHICLE_GROUP_LIST = "/artemis/api/resource/v1/vehicleGroup/vehicleGroupList"
VEHICLE_GROUP_ADD = "/artemis/api/resource/v1/vehicleGroup/single/add"
VEHICLE_LIST = "/artemis/api/resource/v1/vehicle/advance/vehicleList"
VEHICLE_ADD = "/artemis/api/resource/v1/vehicle/single/add"
VEHICLE_UPDATE = "/artemis/api/resource/v1/vehicle/single/update"
VEHICLE_DELETE = "/artemis/api/resource/v1/vehicle/single/delete"


# ----------------------------------------------------------------------
# Vehicle groups
# ----------------------------------------------------------------------


def list_groups(client=None, page_size=200):
	"""Yield every vehicle group on the platform."""
	client = client or HikCentralClient()
	yield from client.iter_pages(VEHICLE_GROUP_LIST, {}, page_size=page_size)


def find_group(name, client=None):
	"""Return a group's index code by name, or ``None``."""
	wanted = (name or "").strip().casefold()
	if not wanted:
		return None
	for group in list_groups(client=client):
		if (group.get("vehicleGroupName") or "").strip().casefold() == wanted:
			return group.get("vehicleGroupIndexCode")
	return None


def ensure_group(name, description=None, client=None):
	"""Return the index code for ``name``, creating the group if it does not exist."""
	client = client or HikCentralClient()

	existing = find_group(name, client=client)
	if existing:
		return existing

	data = client.post(
		VEHICLE_GROUP_ADD,
		{"vehicleGroupName": name, "description": description or ""},
	) or {}
	index_code = data.get("vehicleGroupIndexCode")
	if not index_code:
		frappe.throw(_("HikCentral did not return an index code for vehicle group {0}.").format(name))
	return index_code


# ----------------------------------------------------------------------
# Vehicles
# ----------------------------------------------------------------------


def iter_group_vehicles(group_index_code, client=None, page_size=200):
	"""Yield every vehicle in a group.

	The platform filters by group server-side (``vehicleGroupIndexCode`` is a required
	body field), so this never pulls the whole vehicle table.
	"""
	client = client or HikCentralClient()
	yield from client.iter_pages(
		VEHICLE_LIST,
		{"vehicleGroupIndexCode": group_index_code},
		page_size=page_size,
	)


def _split_name(owner_name):
	"""The platform takes given and family names separately, not one full name."""
	if not owner_name:
		return None, None
	parts = str(owner_name).strip().split()
	if len(parts) == 1:
		return parts[0], None
	return " ".join(parts[:-1]), parts[-1]


def _vehicle_payload(spec, group_index_code):
	"""Turn a spec into the platform's request body."""
	given, family = _split_name(spec.get("owner_name"))
	payload = {
		"plateNo": str(spec["plate_no"]).strip(),
		"vehicleGroupIndexCode": str(group_index_code),
		"effectiveDate": to_platform(spec["effective_from"]),
		"expiredDate": to_platform(spec["expires_at"]),
	}

	if spec.get("plate_category"):
		payload["plateCategory"] = str(spec["plate_category"]).strip()

	area = area_value(spec.get("plate_area_name"))
	if area is not None:
		payload["plateArea"] = area

	if given:
		payload["personGivenName"] = given
	if family:
		payload["personFamilyName"] = family
	if spec.get("phone_no"):
		payload["phoneNo"] = str(spec["phone_no"]).strip()

	return payload


def validate_spec(spec):
	"""Return an error string if the platform would reject this spec, else ``None``.

	Checked locally so a bad plate costs nothing instead of a round trip, and so the
	reason lands in the sync summary rather than in a generic API error.
	"""
	plate = spec.get("plate_no")
	if not is_valid_plate_component(plate):
		return f"invalid plate number: {plate!r}"
	if spec.get("plate_category") and not is_valid_plate_component(spec["plate_category"]):
		return f"invalid plate category: {spec['plate_category']!r}"
	if not spec.get("effective_from") or not spec.get("expires_at"):
		return "missing validity window"
	return None


def add_vehicle(spec, group_index_code, client=None):
	client = client or HikCentralClient()
	data = client.post(VEHICLE_ADD, _vehicle_payload(spec, group_index_code)) or {}
	return data.get("vehicleId")


def update_vehicle(vehicle_id, spec, group_index_code, client=None):
	"""Update requires vehicleId, vehicleGroupIndexCode and plateNo together."""
	client = client or HikCentralClient()
	payload = _vehicle_payload(spec, group_index_code)
	payload["vehicleId"] = str(vehicle_id)
	client.post(VEHICLE_UPDATE, payload)
	return vehicle_id


def delete_vehicle(vehicle_id, client=None):
	client = client or HikCentralClient()
	client.post(VEHICLE_DELETE, {"vehicleId": str(vehicle_id)})


# ----------------------------------------------------------------------
# The diff
# ----------------------------------------------------------------------


def _window_differs(existing, spec):
	"""Whether the platform's stored validity window disagrees with the desired one.

	Compared as datetimes, not strings: the platform echoes its own offset and its own
	formatting, so a string comparison would rewrite every vehicle on every run.
	"""
	for platform_field, spec_field in (
		("effectiveDate", "effective_from"),
		("expiredDate", "expires_at"),
	):
		current = from_platform(existing.get(platform_field))
		desired = from_platform(to_platform(spec[spec_field]))
		if current != desired:
			return True
	return False


def sync_group(group_index_code, specs, prune=False, max_ops=None, client=None, mena=False):
	"""Make the platform's group membership match ``specs``.

	Idempotent: running it twice with the same input performs no writes the second time.
	One bad plate is logged, counted and skipped — it never aborts the batch, because a
	single malformed record must not strand every other customer at the gate.

	``prune`` deletes plates in the group that ``specs`` does not contain. Only safe when
	the group is exclusively managed by this caller.

	``max_ops`` caps platform writes per run so a large backlog is spread across ticks
	rather than hammering the platform inside one scheduler slot; ``truncated`` in the
	summary says whether work was left over.

	Returns ``{"added", "updated", "deleted", "unchanged", "skipped", "errors",
	"truncated"}``.
	"""
	client = client or HikCentralClient()
	summary = {
		"added": 0,
		"updated": 0,
		"deleted": 0,
		"unchanged": 0,
		"skipped": 0,
		"errors": [],
		"truncated": False,
	}

	# Desired state, keyed on plate identity under the platform's area mode.
	desired = {}
	for spec in specs:
		problem = validate_spec(spec)
		if problem:
			summary["skipped"] += 1
			summary["errors"].append(problem)
			continue
		key = identity_key(
			spec.get("plate_no"),
			spec.get("plate_category"),
			spec.get("plate_area_name"),
			mena=mena,
		)
		if not key:
			summary["skipped"] += 1
			summary["errors"].append(f"could not derive an identity for {spec.get('plate_no')!r}")
			continue
		# Two specs for one plate should already have been merged upstream; if not, the
		# wider window wins so nobody loses access they were granted.
		if key in desired:
			previous = desired[key]
			spec = dict(spec)
			spec["effective_from"] = min(previous["effective_from"], spec["effective_from"])
			spec["expires_at"] = max(previous["expires_at"], spec["expires_at"])
		desired[key] = spec

	# Actual state.
	actual = {}
	for vehicle in iter_group_vehicles(group_index_code, client=client):
		key = identity_key(
			vehicle.get("plateNo"),
			vehicle.get("plateCategory"),
			vehicle.get("plateAreaName"),
			mena=mena,
		)
		if key:
			actual[key] = vehicle

	ops = 0

	def budget_exhausted():
		nonlocal ops
		if max_ops and ops >= max_ops:
			summary["truncated"] = True
			return True
		return False

	# Add and update.
	for key, spec in desired.items():
		if budget_exhausted():
			break
		existing = actual.get(key)
		try:
			if existing is None:
				add_vehicle(spec, group_index_code, client=client)
				summary["added"] += 1
				ops += 1
			elif _window_differs(existing, spec):
				update_vehicle(existing.get("vehicleId"), spec, group_index_code, client=client)
				summary["updated"] += 1
				ops += 1
			else:
				summary["unchanged"] += 1
		except Exception as exc:
			summary["errors"].append(f"{spec.get('plate_no')}: {exc}")
			frappe.log_error(
				title="HikCentral: vehicle sync failed for one plate",
				message=f"Plate: {spec.get('plate_no')}\nGroup: {group_index_code}\nError: {exc}",
			)

	# Prune.
	if prune:
		for key, vehicle in actual.items():
			if key in desired:
				continue
			if budget_exhausted():
				break
			try:
				delete_vehicle(vehicle.get("vehicleId"), client=client)
				summary["deleted"] += 1
				ops += 1
			except Exception as exc:
				summary["errors"].append(f"delete {vehicle.get('plateNo')}: {exc}")
				frappe.log_error(
					title="HikCentral: vehicle prune failed for one plate",
					message=f"Plate: {vehicle.get('plateNo')}\nError: {exc}",
				)

	return summary
