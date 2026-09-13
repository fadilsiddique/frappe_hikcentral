# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

"""Signature tests.

The single highest-value test in this app. A wrong signature fails opaquely with a
generic authentication error and no indication of which part of the canonical string is
wrong, so it is pinned against the vendor's own worked example from the
HikCentral Professional OpenAPI V3.1.1 Developer Guide, §3.2 "Signature Transfer and
Authentication" (p. 31-32).
"""

import unittest

from frappe_hikcentral.client import build_string_to_sign, sign

# Verbatim from the Developer Guide §3.2. The request carries Content-Length: 0 and no
# Date header, so neither Content-MD5 nor Date contributes a line — which is exactly the
# rule that is easiest to get wrong.
VENDOR_EXAMPLE_STRING_TO_SIGN = (
	"POST\n"
	"*/*\n"
	"text/plain;charset=UTF-8\n"
	"header-a:A\n"
	"header-b:b\n"
	"x-ca-key:29666671\n"
	"x-ca-timestamp:1479968678000\n"
	"/artemis/api/example?a-body=a&qa=a&qb=B&x-body=x"
)


class TestSignature(unittest.TestCase):
	def test_vendor_worked_example(self):
		"""Reproduce the guide's canonical string byte for byte."""
		built = build_string_to_sign(
			method="POST",
			uri="/artemis/api/example?a-body=a&qa=a&qb=B&x-body=x",
			signed_headers={
				"header-A": "A",
				"header-b": "b",
				"X-Ca-Key": "29666671",
				"x-ca-timestamp": "1479968678000",
			},
			accept="*/*",
			content_type="text/plain;charset=UTF-8",
		)
		self.assertEqual(built, VENDOR_EXAMPLE_STRING_TO_SIGN)

	def test_absent_optional_headers_contribute_no_line(self):
		"""An absent Content-MD5/Date must produce no line, not a blank one."""
		built = build_string_to_sign(
			method="POST",
			uri="/artemis/api/common/v1/version",
			signed_headers={"x-ca-key": "K", "userid": "admin"},
		)
		self.assertEqual(
			built,
			"POST\n*/*\napplication/json\nuserid:admin\nx-ca-key:K\n/artemis/api/common/v1/version",
		)
		self.assertNotIn("\n\n", built)

	def test_content_md5_and_date_are_placed_in_order(self):
		"""When present, the four standard headers keep their documented order."""
		built = build_string_to_sign(
			method="POST",
			uri="/artemis/api/example",
			signed_headers={},
			accept="*/*",
			content_md5="dGhpcyBpcyBhbiBleGFtcGxl",
			content_type="text/plain",
			date="Thu, 24 Nov 2016 03:12:25 GMT",
		)
		self.assertEqual(
			built,
			"POST\n*/*\ndGhpcyBpcyBhbiBleGFtcGxl\ntext/plain\n"
			"Thu, 24 Nov 2016 03:12:25 GMT\n/artemis/api/example",
		)

	def test_headers_are_lowercased_and_sorted(self):
		built = build_string_to_sign(
			method="post",
			uri="/artemis/api/example",
			signed_headers={"X-Ca-Nonce": "n", "USERID": "admin", "x-ca-key": "K"},
		)
		self.assertEqual(
			built,
			"POST\n*/*\napplication/json\nuserid:admin\nx-ca-key:K\nx-ca-nonce:n\n/artemis/api/example",
		)

	def test_header_values_are_stripped(self):
		"""The guide requires no space at the front or back of a signed value."""
		built = build_string_to_sign(
			method="POST",
			uri="/artemis/api/example",
			signed_headers={"x-ca-key": "  K  "},
		)
		self.assertIn("x-ca-key:K\n", built)

	def test_unsignable_header_is_rejected(self):
		"""Signing an excluded header breaks auth on the platform side, silently."""
		import frappe

		with self.assertRaises(frappe.ValidationError):
			build_string_to_sign(
				method="POST",
				uri="/artemis/api/example",
				signed_headers={"Content-Type": "application/json"},
			)

	def test_signature_is_base64_hmac_sha256(self):
		"""Guard the HMAC/base64 mechanics against accidental change.

		The guide publishes a signature (``XeBEg2Ifh+FOfeProHLMYz8luWkJ00Exx7N7tJuats8=``)
		but not the appSecret that produced it, so the vendor's own output cannot be
		reproduced. The canonical string — the part that actually goes wrong in practice —
		is pinned in ``test_vendor_worked_example`` above; this pins the digest step.
		"""
		expected = sign(VENDOR_EXAMPLE_STRING_TO_SIGN, "test-secret")
		self.assertEqual(expected, "btA9WQ9uyHs1hAtib5nqUDYUWaN9nZ14c4HUtMu0mbg=")

	def test_signature_is_utf8_stable(self):
		"""Non-ASCII in a signed value must not change the encoding path."""
		value = sign("POST\n*/*\napplication/json\nuserid:مرحبا\n/artemis/api/x", "s3cr3t")
		self.assertEqual(len(value), 44)  # base64 of 32 bytes
