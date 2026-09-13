# frappe_hikcentral — Implementation Brief

You are building a Frappe app that integrates **HikCentral Professional OpenAPI v3.1.1**
with Frappe/ERPNext, plus a thin companion layer inside an existing app called `dr_wash`.

Read this whole file before writing code. It contains verified facts extracted from the `HikCentral Professional OpenAPI V3.1.1_Developer Guide_V3.1.1_20260723.pdf`
HikCentral Professional OpenAPI V3.1.1 Developer Guide and from the actual 
codebase. **Do not invent endpoint paths, field names, or enum values.** Anything not
stated here must be verified against the vendor PDF or the live server before you rely
on it. If you cannot verify something, add a `# TODO(verify):` comment and surface it in
your summary rather than guessing.

---

## 1. What is being built, and why two apps

**`frappe_hikcentral`** — a generic, reusable wrapper around the HikCentral OpenAPI.
Knows about cameras, vehicle lists, plates, and events. Knows *nothing* about car washes,
bookings, or any specific business process. Must be installable on a site that has never
heard of `dr_wash`.

**`dr_wash` (existing app, additive changes only)** — the business logic. Decides which
plates deserve gate access, and decides what an ANPR read means for a booking.

This mirrors a pattern already proven in `dr_wash`: payments are decoupled into
`frappe_mamopay` / `frappe_stripe_integration`, with `dr_wash/payments/gateway.py` holding
a `GATEWAY_REGISTRY` dict and an adapter contract in the module docstring. **Read that
file first and follow its conventions** — registry in code, selection in DB, clear
docstring contract, `frappe.throw` with a helpful message when an adapter app is missing.

### The integration seam

Outbound (Frappe → HikCentral): `dr_wash` calls `frappe_hikcentral.vehicles.*` the same
way it calls `frappe_mamopay.api.create_payment_link`.

Inbound (HikCentral → Frappe): `frappe_hikcentral` inserts an **ANPR Event Log** row and
stops. `dr_wash` registers an `after_insert` hook on that DocType and takes it from there.
Zero coupling in the generic direction — a different site using this app for a parking
barrier simply does not register the hook.

---

## 2. Deployment context

Car wash compound in Abu Dhabi, UAE. Two ANPR cameras: one at compound **entry**, one at
compound **exit**. Barrier hardware and its open/close logic are managed by a third-party
hardware team — **not in scope**. Our job is to keep the vehicle allowlist accurate (the
barrier logic reads it) and to record entry/exit timestamps.

Wash bay assignment is **manual**, done by an employee. Cameras are at the compound gate,
not at the bays. This distinction matters — see §7.

---

## 3. Verified HikCentral facts

### 3.1 Authentication (guide §3.2)

AK/SK digest auth. Signature string layout:

```
HTTP METHOD  "\n"
Accept       "\n"
Content-MD5  "\n"
Content-Type "\n"
Date         "\n"
Headers
Uri
```

Rules:
- An **absent** Accept / Content-MD5 / Content-Type / Date contributes **no line at all** —
  not a blank line. Send `Accept: */*` and `Content-Type: application/json`; omit
  Content-MD5 and Date. The canonical string is therefore:
  `POST\n*/*\napplication/json\n{header block}{uri}`
- `Headers` = the headers named in `X-Ca-Signature-Headers`, lower-cased, sorted
  alphabetically, each rendered `name:value\n`.
- Required: `X-Ca-Key`, `X-Ca-Signature`, `X-Ca-Signature-Headers`.
  Optional: `X-Ca-Timestamp` (epoch ms), `X-Ca-Nonce` (UUID) for anti-replay.
- Signature = `base64(HMAC-SHA256(stringToSign, appSecret))`, UTF-8 throughout.
- Never signed by the platform: `X-Ca-Signature`, `X-Ca-Signature-Headers`, `Accept`,
  `Content-MD5`, `Content-Type`, `Date`, `Content-Length`, `Server`, `Connection`, `Host`,
  `Transfer-Encoding`, `X-Application-Context`, `Content-Encoding`.
- `Expect: 100-continue` is **not supported** by the platform.
- Most `resource/` and `event/` endpoints additionally require a `userId` request header.
  It is a custom header, so it **participates in the signature**.

All calls are `POST`. Base URL form: `https://{serverAddress}:{serverPort}/artemis/...`

Response envelope: `{"code": "0", "msg": "Success", "data": {...}}`. `code == "0"` means
success; anything else is a failure. Wrap this so callers never check `code` themselves.

### 3.2 Endpoints in scope

```
/artemis/api/common/v1/version                              # connectivity test
/artemis/api/resource/v1/vehicle/area/get                   # area mode (V3.1.1+)
/artemis/api/resource/v1/vehicleGroup/vehicleGroupList      # pageNo, pageSize
/artemis/api/resource/v1/vehicleGroup/single/add
/artemis/api/resource/v1/vehicleGroup/single/update
/artemis/api/resource/v1/vehicleGroup/single/delete
/artemis/api/resource/v1/vehicle/single/add
/artemis/api/resource/v1/vehicle/single/update
/artemis/api/resource/v1/vehicle/single/delete
/artemis/api/resource/v1/vehicle/advance/vehicleList        # search by condition
/artemis/api/resource/v1/vehicle/vehicleList
/artemis/api/resource/v1/vehicle/indexCode/vehicleInfo
/artemis/api/eventService/v1/eventSubscriptionByEventTypes
/artemis/api/eventService/v1/eventSubscriptionView
/artemis/api/eventService/v1/eventUnSubscriptionByEventTypes
/artemis/api/pms/v1/crossRecords/page                       # ANPR history search
/artemis/api/pms/v1/image                                   # resolve Vsm:// picture URIs
/artemis/api/vehicle/v1/parkinglot/list                     # only if a Parking Lot exists
/artemis/api/vehicle/v1/parkinglot/passageway/record        # only if a Parking Lot exists
```

### 3.3 Vehicle add/update payload

`vehicle/single/add` request body:

| Field | Req | Notes |
|---|---|---|
| `plateNo` | ✅ | 1–32 chars, no `' / \ : * ? " < > \|` |
| `vehicleGroupIndexCode` | ✅ | target group |
| `effectiveDate` | ✅ | ISO 8601 **with offset**: `2026-08-26T15:00:00+04:00` |
| `expiredDate` | ✅ | same format |
| `plateCategory` | ○ | 1–32 chars — the UAE plate *code* (`13`, `A`) |
| `plateArea` | ○ | enum, see below |
| `personId`, `personGivenName`, `personFamilyName`, `phoneNo` | ○ | owner metadata |
| `vehicleColor` | ○ | 0-other 1-white 2-silver 3-grey 4-black 5-red 6-darkblue 7-blue 8-yellow 9-green 10-brown 11-pink 12-purple 13-darkblue 14-cyan |

Returns `data.vehicleId`. `vehicle/single/update` requires `vehicleId` **and**
`vehicleGroupIndexCode` and `plateNo`. `vehicle/single/delete` takes `{"vehicleId": ...}`.

**`plateArea` enum:**
`0` not supported, `60` BHR, `62` LEB, `66` UAE, `68` OMN, `72` QAT, `77` KSA, `84` KUW,
`85` SYR, `90` IRQ, `93` YMN, `94` JOR, `104` EGY, `256` AUH, `257` FUJ, `258` DXB,
`259` RAK, `260` AJM, `261` SHJ, `262` UAQ, `263` FED.

**Area mode matters.** `/artemis/api/resource/v1/vehicle/area/get` reports whether the
platform is in *General* or *Middle East and North Africa* mode. In MENA mode, plate
identity is `combinePlateLicense` = `plateAreaName-plateCategory-plateNo` (e.g.
`AUH-13-12345`), **not** the bare number. All plate comparison must go through one shared
normaliser that respects this.

### 3.4 Events

Subscribe: `eventSubscriptionByEventTypes`
```json
{"eventTypes": [131622], "eventDest": "https://host/api/method/...", "token": "...", "passBack": 0}
```
- `eventDest` — RESTful callback, HTTP or HTTPS, max 1024 chars.
- `token` — echoed back in the **HTTP header** of every pushed event. Use it to authenticate inbound calls.
- Repeated subscriptions from the same user are de-duplicated by the platform.

**Event type codes — read carefully:**

| Event | Code | Resource | Subscribable? |
|---|---|---|---|
| License Plate Information Uploading | `131622` | camera | ✅ yes |
| Vehicle Matched Event | `130` | camera | ⚠️ see below |
| Vehicle Mismatched Event | `131` | camera | ⚠️ see below |
| Vehicle Matched Event | `40203` | parkingLot | only if Parking Lot configured |
| Vehicle Mismatched Event | `40204` | parkingLot | only if Parking Lot configured |
| No License Plate | `100751` | camera | ✅ |
| Vehicle Type Matched Event | `60203` | camera | ✅ |

⚠️ **The subscription API documents that event type codes must be between 100000 and
2147483647.** Codes `130` and `131` fall below that floor, so they are probably not
subscribable even though they are exactly what we would want. **Task: probe the live
server** — attempt to subscribe to `[131622, 130, 131]`; if it errors, fall back to
`[131622]` alone and match plates in Frappe. Make the subscribed type list a
**configurable field**, not a constant, so this can be tuned without a code change.

Callback body:
```json
{"method": "OnEventNotify",
 "params": {"sendTime": "...", "ability": "event_veh",
   "events": [{"eventId": "...", "srcIndex": "...", "srcType": "camera", "srcName": "...",
               "eventType": 131622, "status": 0, "happenTime": "2026-08-15T15:53:47.000+04:00",
               "data": { /* ANPR fields */ }}]},
 "isHistory": 0}
```

ANPR `data` fields (appendix A.1.2): `plateNo` (req), `plateLicense` (req),
`vehicleGroupIndexCode`, `vehiclePicUri`, `vehicleBrand`, `vehicleType`, `vehicleColor`,
`country`, `vehicleDirectionType`, `ownerName`, `contact`, `vehicleSpeed`, `plateCategory`,
`plateSize`, `plateType`, `plateColor`, `siraCountryValue`, `siraCountryName`.

For UAE, `country` returns `66-UAE` and the emirate arrives in
`siraCountryValue` / `siraCountryName`.

🚨 **`vehicleDirectionType` is NOT entry/exit.** It is motion relative to the lens:
`0` other, `1` downward (far→near), `2` upward (near→far). Semantic entry/exit **must**
come from operator configuration mapping `srcIndex` (camera id) → Entry|Exit. Never infer
direction from this field.

**Delivery guarantees / failure modes** (stated in the guide):
- OpenAPI restart → events from the outage are re-pushed.
- Third-party or network failure → at most **500** events cached, for at most **1 day**.
- HikCentral platform exception → events are **not** pushed at all.
- Failed pushes retry every 24h until successful.

Therefore a reconciliation poll is mandatory, not optional.

### 3.5 Constraints to encode as validation

- `pageSize` on every paged endpoint: **1–500**.
- `pageNo`: 1 to 2147483647.
- `crossRecords/page`: start→end span must be **≤ 31 days**; requires `cameraIndexCode`;
  `sortField` supports only `"PassTime"`; `orderType` 0 asc / 1 desc.
- `passageway/record`: `sortField` supports only `"EnterTime"`;
  `directionType` -1 all / 1 entry / 2 exit.
- Picture URLs come back as `Vsm://...` — resolve via `/artemis/api/pms/v1/image` before
  storing. Do not treat them as HTTP URLs.
- Subscription supports up to 256 event types.

---

## 4. Verified `dr_wash` facts

**Do not modify existing DocType JSONs.** All additions ship as Custom Fields via fixtures
plus a patch. `dr_wash` is a live production app.

### `Car Wash Booking` (submittable, autoname `CWB-.YY.-.#####`)

Existing fields, all already `allow_on_submit: 1`:
```
crossed_barricade   Check
bay_entry_time      Datetime      <- set MANUALLY by employee, not by camera
bay_exit_time       Datetime      <- set MANUALLY by employee, not by camera
assigned_bay        Link → Wash Bay
wash_status         Select: Pending Payment | Order Placed | Entered Bay | Washing | Completed
wash_duration       Datetime      <- wrong fieldtype for a duration; unused; leave alone
```
Other relevant fields:
```
customer            Link → Customer
customer_vehicle    Link → Customer Vehicle
booking_time        Datetime
date                Date
payment_status      Select: Pending | Paid | Refunded | Failed   (NOT allow_on_submit)
plate_number        Data          fetch_from customer_vehicle.plate_number
number_plate_code   Data          fetch_from customer_vehicle.plate_code
province_code       Data          fetch_from customer_vehicle.province_code (read_only)
country             Data          fetch_from customer_vehicle.country
province            Data          fetch_from customer_vehicle.province
```

### `Customer Vehicle` (autoname `CV-.#######`)
```
customer     Link → Customer   (reqd)
country      Select: United Arab Emirates | Bahrain | Kuwait | Oman  (reqd)
province     Link → Province
plate_code   Data              (reqd)   e.g. "13", "A"
plate_number Int               (reqd)   ⚠️ INTEGER
province_code Data             fetch_from province.province_code
```

🚨 **`plate_number` is an `Int`.** Leading zeros are already unrecoverable in stored data.
Do **not** invent zero-padding — that fabricates plates that do not exist. Normalise to a
clean uppercase alphanumeric string and log every unmatched read so the fuzzy rules can be
tuned against real data. Expect OCR confusion (`0/O`, `1/I`, `8/B`, `5/S`).

### `Province`
```
province_name  Data   (autoname field:province_name)
province_code  Data
```
🚨 **Task: verify at runtime** that `province_code` actually holds `AUH` / `DXB` / `SHJ`
style codes matching the `plateArea` enum. If it holds full names or numbers, build an
explicit mapping DocType rather than hardcoding assumptions.

### `Wash Bay`
```
bay_name, bay_number, bay_type (Automatic|Manual), bay_status, current_booking
```
Not touched by this integration — bay assignment is manual.

### Existing reports that consume these fields (currently returning empty)
- `yalla_bay_utilisation` — `TIMESTAMPDIFF(bay_entry_time, bay_exit_time)`
- `yalla_wash_cycle_time` — `booking_time → bay_entry_time` as "queue minutes"
- `yalla_booking_funnel` — `SUM(crossed_barricade)` as a funnel stage

### 🚨 Notification blast radius

`dr_wash/hooks.py` contains:
```python
doc_events = {"*": {"on_update": "...dispatcher.handle_doc_event",
                    "on_submit": "...", "on_cancel": "...", "on_change": "..."}}
```
A wildcard dispatcher fires on **every** doctype including ones we create. Consequences:
1. Every `ANPR Event Log` insert will invoke the notification dispatcher. Verify it
   no-ops cleanly on unknown doctypes; if not, exclude ours explicitly.
2. Writing booking fields via `doc.save()` will fire customer notifications on every gate
   read. Default to **`frappe.db.set_value`** (silent), and expose a config flag
   `notify_on_gate_events` that switches to a document save when the operator actually
   wants "your car has arrived" pushes.

### Other conventions to follow
- Log DocTypes get registered in `default_log_clearing_doctypes` in `hooks.py`.
- Patches live under `dr_wash/patches/v1_N/` and are listed in `patches.txt` under
  `[post_model_sync]`. Existing versions go up to `v1_2` — **use `v1_3`**.
- Error handling idiom: `frappe.log_error(frappe.get_traceback(), _("Some Context"))`
  then `frappe.throw(_("User-facing message"))`.
- Whitelisted API modules live in `dr_wash/api/`, shared logic in `dr_wash/utils/`.
- Tabs are used in DocType layouts; workspace sidebar JSONs exist under
  `dr_wash/workspace_sidebar/`.
- Publisher: `Upscape Technologies`. License: MIT. Copyright header on every file.

---

## 5. Confirmed product decisions

1. **Only PAID bookings get gate access.** `payment_status == "Paid"` is the gate
   condition. Expose it as a config flag (`require_payment`, default **on**) so it can be
   relaxed if payment-at-gate is ever introduced, but ship it on.
2. **Access window is fully configurable.** Minutes before and after `booking_time`
   during which the plate is allowlisted. Sensible defaults (60 before / 240 after) but no
   hardcoded literals anywhere in logic.
3. **Pruning is enabled**, but ships **defaulted off** with a clear warning in the field
   description. Operator turns it on after reviewing what accumulates in the group.
   Pruning deletes any plate in the managed group that `dr_wash` did not put there — safe
   only if that group is exclusively ours. If the hardware team needs their own entries,
   they get a separate group.

---

## 6. Configurability requirements

**Nothing operational may be hardcoded.** Every value below is a DocType field with a
sane default and a description explaining the trade-off. Any constant that an operator
might plausibly want to change belongs in settings, not in code.

### `HikCentral Settings` (Single, in `frappe_hikcentral`)

| Section | Field | Type | Default | Notes |
|---|---|---|---|---|
| Connection | `enabled` | Check | 0 | master switch |
| | `base_url` | Data | | `https://host:port` |
| | `app_key` | Data | | AK |
| | `app_secret` | Password | | SK |
| | `api_user_id` | Data | | `userId` header |
| | `verify_ssl` | Check | 0 | Hik boxes usually ship self-signed |
| | `request_timeout` | Int | 30 | seconds |
| | `max_retries` | Int | 2 | on transport errors only, never on `code != 0` |
| Events | `subscription_active` | Check | 0 | read-only status |
| | `subscribed_event_types` | Small Text | `131622` | comma-separated; see §3.4 |
| | `callback_base_url` | Data | | overrides `frappe.utils.get_url()` when behind a proxy |
| | `callback_token` | Password | | echoed in inbound header |
| | `subscribed_on` | Datetime | | read-only |
| Cameras | `cameras` | Table → `HikCentral Camera Map` | | see below |
| Reconcile | `reconcile_enabled` | Check | 1 | |
| | `reconcile_window_hours` | Int | 6 | must keep span ≤ 31 days |
| | `reconcile_page_size` | Int | 200 | 1–500 |
| Retention | `log_retention_days` | Int | 90 | |
| | `store_raw_payload` | Check | 1 | off for high-volume sites |
| | `download_pictures` | Check | 0 | resolves `Vsm://` via `pms/v1/image` |
| Diagnostics | `debug_logging` | Check | 0 | logs signature base strings — never in prod |

Add Desk buttons: **Test Connection**, **Subscribe**, **View Subscription**,
**Unsubscribe**, **Run Reconcile Now**, **Detect Area Mode**.

### `HikCentral Camera Map` (child table)

| Field | Type | Notes |
|---|---|---|
| `camera_index_code` | Data (reqd) | platform `srcIndex` |
| `camera_label` | Data | human name |
| `zone` | Select: `Compound Gate` \| `Bay` \| `Other` | **what the camera watches** |
| `zone_reference` | Data | opaque to this app; consumers resolve it (e.g. a Wash Bay name) |
| `direction` | Select: `Entry` \| `Exit` \| `Ignore` | **which way** — see §3.4 warning |
| `site` | Data | optional, for multi-site scaling |
| `enabled` | Check | default 1 |

🚨 **`zone` and `direction` are orthogonal and must stay separate fields.** Only compound
gate cameras exist today, but bay-level cameras are planned (§7.1). Collapsing these into
a single `Entry|Exit` enum makes `(Bay, Entry)` inexpressible and forces a migration later.
Two fields cost nothing now.

`zone_reference` stays a plain `Data` field in `frappe_hikcentral` — a `Link → Wash Bay`
would drag car-wash concepts into the generic app. Consumers resolve the string. This is
the same discipline as `reference_doctype`/`reference_name` on the event log.

### `ANPR Event Log` (in `frappe_hikcentral`)

Fields: `dedupe_key` (Data, **unique**), `event_id`, `source` (Select: Callback | Reconcile
| Manual), `plate_no`, `plate_category`, `plate_area_name`, `plate_area_value`,
`combine_plate_license`, `normalised_plate`, `direction`, `camera_index_code`,
`camera_label`, `event_time` (Datetime), `vehicle_group_index_code`, `vehicle_pic_uri`,
`picture` (Attach Image), `raw_payload` (Long Text), `match_status`
(Select: Pending | Matched | Unmatched | Ignored | Error), `reference_doctype` (Link → DocType),
`reference_name` (Dynamic Link), `notes` (Small Text).

Indexes on `plate_no`, `event_time`, `match_status`. `reference_doctype`/`reference_name`
keep the generic app ignorant of what consumers link to — the same shape the payment
gateway contract uses.

### `Dr Wash ANPR Settings` (Single, in `dr_wash`)

| Field | Type | Default | Notes |
|---|---|---|---|
| `enabled` | Check | 0 | |
| `vehicle_group_name` | Data | `Dr Wash Bookings` | |
| `vehicle_group_index_code` | Data | | read-only, resolved on first sync |
| `require_payment` | Check | **1** | only `payment_status == "Paid"` |
| `allowed_payment_statuses` | Small Text | `Paid` | scaling hook — future statuses |
| `allow_before_minutes` | Int | 60 | |
| `allow_after_minutes` | Int | 240 | |
| `sync_horizon_hours` | Int | 48 | how far ahead to allowlist |
| `prune_unknown_plates` | Check | **0** | ⚠️ description must warn |
| `sync_interval_cron` | Data | `*/15 * * * *` | |
| `match_window_before_minutes` | Int | 120 | event→booking matching |
| `match_window_after_minutes` | Int | 240 | |
| `enable_fuzzy_match` | Check | 0 | OCR confusion fallback |
| `notify_on_gate_events` | Check | 0 | ⚠️ see §4 blast radius |
| `entry_sets_crossed_barricade` | Check | 1 | |
| `debounce_minutes` | Int | 5 | per `(plate, camera)` — see §9 |
| `auto_advance_wash_status` | Check | 0 | leave off — bay states are manual |
| `bay_time_source_precedence` | Select | `Manual wins` | for future bay cameras, §7.1(3) |
| `last_sync_on` / `last_sync_summary` | Datetime / Code | | read-only |

---

## 7. Field mapping — get this right

```
COMPOUND GATE (cameras)              WASH BAY (manual, employee)
─────────────────────────            ──────────────────────────
crossed_barricade  ← entry cam       bay_entry_time   ← employee
gate_entry_time    ← entry cam  NEW  bay_exit_time    ← employee
gate_exit_time     ← exit cam   NEW  assigned_bay     ← employee
```

`gate_entry_time` and `gate_exit_time` are **new Custom Fields** on `Car Wash Booking`,
both `allow_on_submit: 1`, shipped as fixtures. Also add `hik_last_sync_status` (Data,
read-only) for operator visibility.

Do **not** write `bay_entry_time` / `bay_exit_time` from camera events — the cameras are
at the compound gate, and bay timing is a different measurement made by staff.

This yields three distinct metrics the current schema cannot express:
- `booking_time → gate_entry` = customer punctuality
- `gate_entry → bay_entry` = **true queue time**
- `bay_exit → gate_exit` = post-wash dwell

Once data lands, `yalla_wash_cycle_time` should be updated to use `gate_entry_time` for
queue time instead of `booking_time`.

### 7.1 Planned: bay-level cameras

Cameras at bay entry/exit are **planned but not being installed now**. Build nothing for
them — but build nothing that forbids them either. Concretely:

| Zone | Direction | Writes | Status |
|---|---|---|---|
| Compound Gate | Entry | `crossed_barricade`, `gate_entry_time` | **build now** |
| Compound Gate | Exit | `gate_exit_time` | **build now** |
| Bay | Entry | `bay_entry_time`, possibly `assigned_bay` | future |
| Bay | Exit | `bay_exit_time` | future |

Requirements this places on today's code:

1. **Dispatch on `(zone, direction)`, never on `direction` alone.** Use an explicit handler
   registry — the same shape as `dr_wash/payments/gateway.py`'s `GATEWAY_REGISTRY`:

   ```python
   EVENT_HANDLERS = {
       ("Compound Gate", "Entry"): "dr_wash.anpr.handlers.on_compound_entry",
       ("Compound Gate", "Exit"):  "dr_wash.anpr.handlers.on_compound_exit",
       # ("Bay", "Entry"): "dr_wash.anpr.handlers.on_bay_entry",   # future
       # ("Bay", "Exit"):  "dr_wash.anpr.handlers.on_bay_exit",    # future
   }
   ```
   Adding bay support then costs two functions and two dict lines — no restructuring of
   the matcher, no migration. An unmapped `(zone, direction)` pair must log and no-op
   rather than raise.

2. **Debounce keyed on `(normalised_plate, camera_index_code)`**, not on
   `(plate, direction)`. With bay cameras a single visit legitimately produces gate-entry,
   bay-entry, bay-exit and gate-exit reads within minutes. A direction-keyed debounce would
   silently swallow the bay reads as duplicates of the gate reads.

3. **Manual writes must not be clobbered.** `bay_entry_time` / `bay_exit_time` are
   employee-entered today and camera-written tomorrow, so the two sources will coexist
   during rollout and permanently as a fallback when a bay camera misreads. Add a config
   field `bay_time_source_precedence` (Select: `Manual wins` | `Camera wins` |
   `First write wins`, default **`Manual wins`**) and route every bay-field write through
   one helper that honours it. Record which source wrote each value.

4. **Do not auto-assign `assigned_bay` from a camera.** A bay camera reveals which bay a
   car entered, which is tempting — but assignment stays an employee decision. Keep
   `auto_advance_wash_status` and any future `auto_assign_bay` flags defaulted **off**;
   a camera disagreeing with staff should surface as a discrepancy for review, not
   silently overwrite their work.

5. **The event log is already 1:many per booking** — one visit, several reads. Do not add
   a unique constraint tying a booking to a single event.

Leave the future handlers commented out with a pointer to this section. Do not stub them
with `pass` — an empty handler that silently succeeds is worse than an unmapped pair that
logs.

---

## 8. Architecture: declarative sync, not imperative hooks

The naive design is "on submit add the vehicle, on cancel delete it". It drifts the
moment a job fails, a booking is amended, the platform is briefly unreachable, or someone
edits in Desk — and drift is **invisible**, because nothing re-checks. The failure mode is
a paying customer stuck at a closed barrier.

Instead: a reconciler answers *which plates should be allowed right now?* and makes the
platform match. Booking submit merely enqueues an early run (deduplicated job id) so a
customer booking for "in 20 minutes" is not waiting on the scheduler tick.

```
get_desired_membership()  ->  [specs]  ->  sync_group(group, specs, prune)
         │                                          │
   dr_wash business logic              frappe_hikcentral generic diff+apply
```

`sync_group` must be idempotent, must not abort the batch on one bad plate (log, count,
continue), and must return a summary dict.

### Scaling requirements
- Paginate every list call; never assume one page.
- Batch and rate-limit — do not fire hundreds of serial HTTP calls in a scheduler tick.
  Cap per-run work via config and continue on the next tick.
- Use `frappe.enqueue` with `job_id` + `deduplicate=True` to collapse bursts.
- `ANPR Event Log` will grow fast at a compound gate (every vehicle, not just customers).
  Index properly, register retention, and make `store_raw_payload` switchable.
- Design for multiple sites/compounds later: the camera map has a `site` field; do not
  hardcode a single-gate assumption anywhere.
- Never hold the platform's full vehicle list in memory if it can be large — stream/page.

---

## 9. Matching rules (`dr_wash`)

Given an `ANPR Event Log` row, find the Car Wash Booking:

1. Normalise the plate through **one shared function** used by both push and match paths.
   Respect MENA area mode (§3.3).
2. Candidates: `docstatus == 1`, `booking_time` within
   `[event_time - match_window_before, event_time + match_window_after]`,
   `wash_status != "Completed"`, and `payment_status in allowed_payment_statuses`.
3. Match on `(province_code, number_plate_code, plate_number)`. If exactly one → matched.
4. If several → nearest `booking_time` wins; record the ambiguity in `notes`.
5. If none and `enable_fuzzy_match` → retry with OCR-confusion normalisation.
6. If still none → `match_status = "Unmatched"`, no booking link. **This is normal and
   expected** — a compound gate sees walk-ins, staff, suppliers, deliveries. Unmatched
   reads are a valuable walk-in dataset, not an error. Never log them as failures.

Then dispatch on `(zone, direction)` through `EVENT_HANDLERS` (§7.1) — never branch on
`direction` alone. Today only two pairs are mapped:
- `(Compound Gate, Entry)` → `crossed_barricade = 1` (if `entry_sets_crossed_barricade`),
  `gate_entry_time`
- `(Compound Gate, Exit)` → `gate_exit_time`

An unmapped pair logs at info and no-ops. That is the correct behaviour when a bay camera
is commissioned before its handler ships.

**Debounce:** ignore a repeat read of the same `(normalised_plate, camera_index_code)`
within N minutes (configurable, default 5). Cars pull forward and reverse at barriers and
retrigger constantly. Key on the **camera**, not the direction — see §7.1(2).

**Edge case:** exit fires with no prior gate entry, or gate entry with no bay entry
(drove in, left without washing). Record it; do not treat it as an error. Consider
surfacing abandonment as its own stage in `yalla_booking_funnel` later.

---

## 10. Build order

1. `frappe_hikcentral` scaffold, `hooks.py`, `client.py` (signing + transport). Get
   **Test Connection** green before anything else — the signature is the highest-risk
   piece and everything depends on it.
2. `HikCentral Settings` + `HikCentral Camera Map` DocTypes.
3. `vehicles.py` — group ensure, list, add/update/delete, `sync_group`.
4. `ANPR Event Log` DocType + `anpr.py` (subscribe / receive / ingest).
5. `api.py` — the `allow_guest` callback receiver. Verify the token header, insert, ack
   **immediately**, process async. Return `{"code": "0", "msg": "Success"}`.
6. Reconciliation poll via `crossRecords/page`.
7. `dr_wash`: `Dr Wash ANPR Settings`, custom field fixtures, `v1_3` patch.
8. `dr_wash/anpr/sync.py` (desired membership) and `dr_wash/anpr/matcher.py`
   (`after_insert` handler).
9. `hooks.py` wiring in both apps: scheduler events, doc events, log clearing.
10. Tests (§11), README, and an operator runbook.

---

## 11. Testing

Ship unit tests for the pure logic — it is all testable without a live server:
- **Signature generation** against the worked example in guide §3.2. This is the single
  highest-value test; a wrong signature fails opaquely with a generic auth error.
- **Timezone round-trip**: `+04:00` platform strings → naive site-local datetimes and back.
  Getting this wrong yields timestamps silently off by hours.
- Plate normalisation, including MENA concatenation and the `Int` leading-zero case.
- `sync_group` diffing: add / update / prune / no-op, and one-bad-plate-does-not-abort.
- Idempotent ingestion: same event twice → one row.
- Matcher: exact, ambiguous, unmatched, debounce, fuzzy.
- `(zone, direction)` dispatch, **including an unmapped pair** — assert it logs and no-ops
  rather than raising. This is the test that proves bay cameras can be commissioned safely
  ahead of their handlers.

Mock all HTTP. Do not require a live HikCentral server to run the suite.

---

## 12. Security

- `app_secret` and `callback_token` are `Password` fields. Never log them. The
  `debug_logging` flag prints signature base strings — its description must say
  "development only".
- The callback endpoint is `allow_guest=True` and therefore **internet-facing**.
  Authenticate every request via the token header; reject silently otherwise. Rate-limit.
  Never trust payload contents to select a document without validation.
- Never `frappe.throw` inside the receiver in a way that leaks internals to the caller.
- Plate numbers and owner names are personal data — respect `log_retention_days`.
- All whitelisted admin methods: `frappe.only_for("System Manager")`.

---

## 13. Deliverables

- Both apps installable via `bench get-app` / `bench install-app`, clean `bench migrate`.
- `README.md` per app: install, configure, subscribe, verify.
- An operator runbook: how to add a camera, how to interpret `match_status`, what to do
  when the barrier does not open for a customer, how to safely enable pruning.
- A `TODO(verify)` list of every assumption needing confirmation against the live server —
  at minimum: area mode, `Province.province_code` values, whether event types `130`/`131`
  are subscribable, and the real camera index codes.