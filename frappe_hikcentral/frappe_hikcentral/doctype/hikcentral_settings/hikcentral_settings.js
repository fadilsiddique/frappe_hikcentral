// Copyright (c) 2026, Upscape Technologies and contributors
// For license information, please see license.txt

frappe.ui.form.on("HikCentral Settings", {
	refresh(frm) {
		if (!frm.doc.enabled) {
			frm.dashboard.set_headline(
				__("HikCentral is disabled. No calls are made and event callbacks are rejected.")
			);
			return;
		}

		// Connection first — the signature is the highest-risk piece and everything
		// else depends on it.
		frm.add_custom_button(__("Test Connection"), () => run(frm, "test_connection", {
			success: (r) => __("Connected. Platform version: {0}", [JSON.stringify(r.message.version)]),
		}), __("Diagnose"));

		frm.add_custom_button(__("Detect Area Mode"), () => run(frm, "detect_area_mode", {
			success: (r) =>
				__("Area mode: {0}. Plate identity is {1}.", [
					r.message.area_mode,
					r.message.mena
						? __("plateAreaName-plateCategory-plateNo")
						: __("the plate number alone"),
				]),
			reload: true,
		}), __("Diagnose"));

		frm.add_custom_button(__("Subscribe"), () => {
			frappe.confirm(
				__("Subscribe to event types {0} and point the platform at {1}?", [
					frm.doc.subscribed_event_types,
					callback_url(frm),
				]),
				() => run(frm, "subscribe", {
					success: () => __("Subscribed."),
					reload: true,
				})
			);
		}, __("Events"));

		frm.add_custom_button(__("View Subscription"), () => run(frm, "view_subscription", {
			dialog: __("Current Subscription"),
		}), __("Events"));

		frm.add_custom_button(__("Unsubscribe"), () => {
			frappe.confirm(
				__("Stop receiving pushed events? Gate reads will only arrive through reconciliation."),
				() => run(frm, "unsubscribe", { success: () => __("Unsubscribed."), reload: true })
			);
		}, __("Events"));

		frm.add_custom_button(__("Run Reconcile Now"), () => run(frm, "run_reconcile_now", {
			dialog: __("Reconciliation Summary"),
		}), __("Events"));

		if (frm.doc.debug_logging) {
			frm.dashboard.set_headline(
				__("Debug logging is on — signature base strings are being written to the error log. Development only.")
			);
		}
	},
});

function callback_url(frm) {
	const base = (frm.doc.callback_base_url || frappe.urllib.get_base_url()).replace(/\/$/, "");
	return `${base}/api/method/frappe_hikcentral.api.event_receiver`;
}

function run(frm, method, opts = {}) {
	frappe.call({
		method: `frappe_hikcentral.api.${method}`,
		freeze: true,
		freeze_message: __("Talking to HikCentral…"),
		callback: (r) => {
			if (r.exc) return;
			if (opts.dialog) {
				frappe.msgprint({
					title: opts.dialog,
					message: `<pre>${frappe.utils.escape_html(
						JSON.stringify(r.message, null, 2)
					)}</pre>`,
					indicator: "blue",
				});
			} else if (opts.success) {
				frappe.show_alert({ message: opts.success(r), indicator: "green" }, 7);
			}
			if (opts.reload) frm.reload_doc();
		},
	});
}
