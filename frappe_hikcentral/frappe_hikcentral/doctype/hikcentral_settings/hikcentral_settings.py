		# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from frappe_hikcentral.utils.plates import AREA_MENA

AREA_MODE_LABELS = {0: "General", 1: "Middle East and North Africa"}


class HikCentralSettings(Document):
	def validate(self):
		self.base_url = (self.base_url or "").strip().rstrip("/")
		if self.base_url and not self.base_url.startswith(("http://", "https://")):
			frappe.throw(_("Base URL must start with http:// or https://"))

		if cint(self.reconcile_page_size) and not (1 <= cint(self.reconcile_page_size) <= 500):
			frappe.throw(_("Reconcile Page Size must be between 1 and 500."))

		if cint(self.reconcile_window_hours) and cint(self.reconcile_window_hours) > 24 * 31:
			frappe.throw(_("Reconcile Window cannot exceed 31 days (744 hours)."))

		self._validate_cameras()

	def _validate_cameras(self):
		"""A duplicated index code would make direction ambiguous for that camera."""
		seen = set()
		for row in self.cameras or []:
			code = (row.camera_index_code or "").strip()
			row.camera_index_code = code
			if code in seen:
				frappe.throw(
					_("Camera Index Code {0} appears more than once in the camera map.").format(code)
				)
			seen.add(code)

	# ------------------------------------------------------------------
	# Accessors
	# ------------------------------------------------------------------

	def get_app_secret(self):
		return self.get_password("app_secret", raise_exception=False)

	def get_callback_token(self):
		return self.get_password("callback_token", raise_exception=False)

	def get_event_types(self):
		"""Parse the comma-separated event type list into ints, ignoring junk."""
		raw = self.subscribed_event_types or ""
		types = []
		for chunk in raw.replace("\n", ",").split(","):
			chunk = chunk.strip()
			if not chunk:
				continue
			try:
				types.append(int(chunk))
			except ValueError:
				frappe.throw(_("'{0}' is not a valid event type code.").format(chunk))
		return types

	def get_callback_url(self):
		"""The address handed to the platform as ``eventDest``."""
		base = (self.callback_base_url or frappe.utils.get_url()).rstrip("/")
		return f"{base}/api/method/frappe_hikcentral.api.event_receiver"

	def is_mena(self):
		"""Whether plate identity includes the emirate and plate code."""
		return self.area_mode == AREA_MODE_LABELS[AREA_MENA]

	def get_camera(self, camera_index_code):
		"""Return the camera map row for an index code, or ``None`` if unmapped."""
		if not camera_index_code:
			return None
		wanted = str(camera_index_code).strip()
		for row in self.cameras or []:
			if (row.camera_index_code or "").strip() == wanted:
				return row
		return None

	@staticmethod
	def get_instance():
		"""Load settings, refusing to proceed when the integration is switched off."""
		settings = frappe.get_single("HikCentral Settings")
		if not settings.enabled:
			frappe.throw(_("HikCentral is not enabled. Enable it in HikCentral Settings."))
		return settings
