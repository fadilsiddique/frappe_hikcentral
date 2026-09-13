# Copyright (c) 2026, Upscape Technologies and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class ANPREventLog(Document):
	"""One camera read.

	Deliberately knows nothing about what a read *means*. Consuming apps register an
	``after_insert`` hook and interpret it; ``reference_doctype``/``reference_name`` are
	where they record what they linked it to. A site using this app for a parking barrier
	simply never registers a hook.

	This is 1:many per booking by design — one visit produces several reads, and more
	once bay cameras are commissioned. Never constrain it to one row per booking.
	"""

	pass
