# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""HTTP client for the HikCentral Professional OpenAPI v3.1.1.

Handles AK/SK digest authentication, transport, and response-envelope unwrapping so
that callers never deal with signatures or the ``{"code", "msg", "data"}`` wrapper.

Signature contract (Developer Guide §3.2)
-----------------------------------------
The string to sign is built from the HTTP method, four optional standard headers, the
signed custom-header block, and the URI::

    HTTP METHOD  "\\n"
    Accept       "\\n"
    Content-MD5  "\\n"
    Content-Type "\\n"
    Date         "\\n"
    Headers
    Uri

An **absent** Accept / Content-MD5 / Content-Type / Date contributes no line at all —
not a blank line. We always send ``Accept`` and ``Content-Type`` and never send
``Content-MD5`` or ``Date``, so our canonical string is always::

    POST\\n*/*\\napplication/json\\n{signed header block}{uri}

``Headers`` is the block of headers named in ``X-Ca-Signature-Headers``: names
lower-cased, sorted alphabetically, each rendered ``name:value\\n``. The platform never
signs ``X-Ca-Signature``, ``X-Ca-Signature-Headers``, ``Accept``, ``Content-MD5``,
``Content-Type``, ``Date``, ``Content-Length``, ``Server``, ``Connection``, ``Host``,
``Transfer-Encoding``, ``X-Application-Context`` or ``Content-Encoding``. Custom headers
— notably ``userId``, which most resource/ and event/ endpoints require — *do*
participate.

``Uri`` is the resource absolute path plus query parameters. Every endpoint we call is a
POST with a JSON body and no query string, so the URI is the bare path. (The vendor's
worked example merges *form* body parameters into the signed URI; that only applies to
``application/x-www-form-urlencoded`` bodies, which we never send.)

Signature = ``base64(HMAC-SHA256(stringToSign, appSecret))``, UTF-8 throughout.
"""

import base64
import hashlib
import hmac
import json
import time
import uuid

import frappe
import requests
from frappe import _
from frappe.integrations.utils import create_request_log

# Headers the platform excludes from signature calculation. Kept here so the signer can
# refuse to sign one by mistake — signing an excluded header produces a signature the
# platform will not reproduce, and the only symptom is a generic auth failure.
UNSIGNABLE_HEADERS = frozenset({
	"x-ca-signature",
	"x-ca-signature-headers",
	"accept",
	"content-md5",
	"content-type",
	"date",
	"content-length",
	"server",
	"connection",
	"host",
	"transfer-encoding",
	"x-application-context",
	"content-encoding",
})

ACCEPT = "*/*"
CONTENT_TYPE = "application/json"

# Paged endpoints accept pageSize 1-500 and pageNo 1-2147483647 (guide §5).
MAX_PAGE_SIZE = 500
MIN_PAGE_SIZE = 1
MAX_PAGE_NO = 2147483647

# Safety valve for the paging generator: a runaway `total` or a server that never
# advances the page must not spin forever inside a scheduler tick.
MAX_PAGES = 1000


class HikCentralError(frappe.ValidationError):
	"""Base for every HikCentral failure."""


class HikCentralAPIError(HikCentralError):
	"""The platform answered, but with a non-zero status code."""

	def __init__(self, code, msg, endpoint=None):
		self.code = code
		self.msg = msg
		self.endpoint = endpoint
		super().__init__(f"HikCentral API error {code}: {msg} ({endpoint})")


class HikCentralTransportError(HikCentralError):
	"""The platform could not be reached at all."""


def build_string_to_sign(method, uri, signed_headers, accept=ACCEPT, content_type=CONTENT_TYPE,
                         content_md5=None, date=None):
	"""Build the canonical string to sign.

	``signed_headers`` is a mapping of custom header names to values. Names are
	lower-cased and sorted; each contributes one ``name:value\\n`` line. Values are
	stripped — the guide requires no leading or trailing space.

	Absent ``accept``/``content_md5``/``content_type``/``date`` contribute no line at
	all, which is the single most common way to get this wrong.
	"""
	parts = [f"{method.upper()}\n"]

	for optional in (accept, content_md5, content_type, date):
		if optional:
			parts.append(f"{optional}\n")

	# Sort on the lower-cased names, not the originals. ASCII puts every uppercase
	# letter before every lowercase one, so sorting the raw keys would place
	# "X-Ca-Key" ahead of "header-a" and produce a signature the platform cannot
	# reproduce — with no symptom beyond a generic auth failure.
	lowered = {}
	for name, value in signed_headers.items():
		key = name.lower()
		if key in UNSIGNABLE_HEADERS:
			# Signing an excluded header silently breaks auth on the platform side.
			frappe.throw(_("Header {0} must not be included in the HikCentral signature.").format(name))
		lowered[key] = "" if value is None else str(value).strip()

	for key in sorted(lowered):
		parts.append(f"{key}:{lowered[key]}\n")

	parts.append(uri)
	return "".join(parts)


def sign(string_to_sign, app_secret):
	"""base64(HMAC-SHA256(string_to_sign, app_secret)), UTF-8 throughout."""
	digest = hmac.new(
		app_secret.encode("utf-8"),
		string_to_sign.encode("utf-8"),
		hashlib.sha256,
	).digest()
	return base64.b64encode(digest).decode("utf-8")


class HikCentralClient:
	"""Thin, signed transport over the HikCentral OpenAPI.

	All endpoints are POST. Callers get ``data`` back and never see the envelope; a
	non-zero ``code`` raises :class:`HikCentralAPIError`.
	"""

	def __init__(self, settings=None):
		from frappe_hikcentral.frappe_hikcentral.doctype.hikcentral_settings.hikcentral_settings import (
			HikCentralSettings,
		)

		self.settings = settings or HikCentralSettings.get_instance()
		self.base_url = (self.settings.base_url or "").rstrip("/")
		self.app_key = self.settings.app_key
		self.app_secret = self.settings.get_app_secret()
		self.api_user_id = self.settings.api_user_id
		self.verify_ssl = bool(self.settings.verify_ssl)
		self.timeout = int(self.settings.request_timeout or 30)
		self.max_retries = int(self.settings.max_retries or 0)
		self.debug = bool(self.settings.debug_logging)
		self.log_requests = bool(self.settings.log_requests)

		if not self.base_url or not self.app_key or not self.app_secret:
			frappe.throw(_("HikCentral Settings is missing the base URL, app key, or app secret."))

	# ------------------------------------------------------------------
	# Signing
	# ------------------------------------------------------------------

	def build_headers(self, method, uri, extra_headers=None):
		"""Return the full header dict for a request, signature included."""
		signed = {
			"x-ca-key": self.app_key,
			"x-ca-timestamp": str(int(time.time() * 1000)),
			"x-ca-nonce": str(uuid.uuid4()),
		}
		# Most resource/ and event/ endpoints require userId. It is a custom header, so
		# unlike Accept or Content-Type it participates in the signature.
		if self.api_user_id:
			signed["userid"] = self.api_user_id
		if extra_headers:
			signed.update({k.lower(): v for k, v in extra_headers.items()})

		string_to_sign = build_string_to_sign(method, uri, signed)
		signature = sign(string_to_sign, self.app_secret)

		if self.debug:
			# Development only — this reveals the exact bytes covered by the secret.
			frappe.log_error(
				title="HikCentral signature base string",
				message=f"URI: {uri}\n---\n{string_to_sign!r}",
			)

		headers = {
			"Accept": ACCEPT,
			"Content-Type": CONTENT_TYPE,
			"X-Ca-Key": self.app_key,
			"X-Ca-Signature": signature,
			"X-Ca-Signature-Headers": ",".join(sorted(signed)),
		}
		headers["X-Ca-Timestamp"] = signed["x-ca-timestamp"]
		headers["X-Ca-Nonce"] = signed["x-ca-nonce"]
		if self.api_user_id:
			# Sent with the platform's documented casing; signed lower-cased.
			headers["userId"] = self.api_user_id
		if extra_headers:
			headers.update(extra_headers)
		return headers

	# ------------------------------------------------------------------
	# Transport
	# ------------------------------------------------------------------

	def post(self, uri, payload=None, raw=False):
		"""POST to ``uri`` (an /artemis/... absolute path) and return ``data``.

		``raw=True`` returns the :class:`requests.Response` instead — used by the image
		endpoint, which answers with binary JPEG rather than the JSON envelope.
		"""
		url = f"{self.base_url}{uri}"
		body = json.dumps(payload or {})
		integration_request = self._log_request(uri, payload)

		response = self._send_with_retries(uri, url, body, integration_request)

		if raw:
			self._close_log(integration_request, {"content_type": response.headers.get("Content-Type")}, "Completed")
			return response

		try:
			envelope = response.json()
		except ValueError:
			self._close_log(integration_request, {"error": "non-JSON response"}, "Failed")
			frappe.log_error(
				title="HikCentral: non-JSON response",
				message=f"URI: {uri}\nStatus: {response.status_code}\nBody: {response.text[:2000]}",
			)
			raise HikCentralTransportError(
				_("HikCentral returned an unreadable response for {0}.").format(uri)
			)

		# The platform is inconsistent about whether `code` is a string or a number
		# (subscription answers with a bare 0), so compare as a string.
		code = str(envelope.get("code", ""))
		msg = envelope.get("msg", "")

		if code != "0":
			self._close_log(integration_request, envelope, "Failed")
			raise HikCentralAPIError(code, msg, uri)

		self._close_log(integration_request, envelope, "Completed")
		return envelope.get("data")

	def _send_with_retries(self, uri, url, body, integration_request):
		"""Send, retrying transport failures only.

		A non-zero ``code`` is a considered answer from the platform, never a transient
		fault — retrying it would repeat a rejected write.
		"""
		last_error = None
		for attempt in range(self.max_retries + 1):
			headers = self.build_headers("POST", uri)
			try:
				return requests.post(
					url,
					headers=headers,
					data=body.encode("utf-8"),
					timeout=self.timeout,
					verify=self.verify_ssl,
				)
			except requests.exceptions.RequestException as exc:
				last_error = exc
				if attempt < self.max_retries:
					time.sleep(min(2**attempt, 8))

		self._close_log(integration_request, {"error": str(last_error)}, "Failed")
		frappe.log_error(
			title="HikCentral: request failed",
			message=f"URI: {uri}\nAttempts: {self.max_retries + 1}\nError: {last_error}",
		)
		raise HikCentralTransportError(
			_("Could not reach HikCentral at {0}: {1}").format(uri, last_error)
		)

	# ------------------------------------------------------------------
	# Paging
	# ------------------------------------------------------------------

	def iter_pages(self, uri, payload=None, page_size=200):
		"""Yield every row of a paged endpoint, one page at a time.

		Never materialises the full result set — the platform's vehicle list and cross
		records can both be large, and this runs inside scheduler ticks.
		"""
		page_size = max(MIN_PAGE_SIZE, min(int(page_size or 200), MAX_PAGE_SIZE))
		page_no = 1
		seen = 0

		while page_no <= MAX_PAGES:
			body = dict(payload or {})
			body["pageNo"] = page_no
			body["pageSize"] = page_size

			data = self.post(uri, body) or {}
			rows = data.get("list") or []
			yield from rows

			seen += len(rows)
			total = data.get("total")
			if not rows:
				return
			if total is not None and seen >= int(total):
				return
			page_no += 1

	# ------------------------------------------------------------------
	# Integration Request logging
	# ------------------------------------------------------------------

	def _log_request(self, uri, payload):
		if not self.log_requests:
			return None
		try:
			return create_request_log(
				data=payload or {},
				service_name="HikCentral",
				url=uri,
			)
		except Exception:
			# Audit logging must never be the reason a gate sync fails.
			return None

	def _close_log(self, integration_request, response_data, status):
		if not integration_request:
			return
		try:
			integration_request.update_status(response_data, status)
		except Exception:
			pass


def get_client():
	"""Convenience factory — raises a clear error when the integration is disabled."""
	return HikCentralClient()
