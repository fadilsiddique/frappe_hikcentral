# TODO(verify) — assumptions to confirm against the live server

Built without access to a HikCentral appliance. Everything below is either taken from the
vendor PDF (and so should hold) or is a judgement call that needs a real server to settle.
Work through this list at commissioning.

## Must confirm before go-live

### 1. Area mode
**Assumed:** unknown; the code handles both.
**Check:** HikCentral Settings → **Detect Area Mode**.
**Why it matters:** decides whether a plate's identity is the bare number or
`plateAreaName-plateCategory-plateNo`. Wrong mode means plates never match, or — worse, in
General mode — that `AUH-13-12345` and `DXB-13-12345` are treated as the same car and one
customer's booking opens the barrier for another's.
**Handled:** stored on settings, read by both sync and matcher. No code change needed
either way.

### 2. The callback token header name
**Assumed:** `token`, with `Token`, `X-Ca-Token` and `Authorization` also accepted.
**Check:** subscribe, trigger one real event, and read the request headers (enable Debug
Logging briefly, or capture at the proxy).
**Why it matters:** this token is the only thing authenticating an internet-facing
endpoint. If the platform uses a name not in the candidate list, every pushed event is
rejected as unauthenticated — reconciliation would quietly cover for it, so watch for a
`Callback` source count of zero alongside healthy `Reconcile` counts.
**Fix:** set the real name in **Callback Token Header**, then narrow
`TOKEN_HEADER_CANDIDATES` in `api.py`.

### 3. Camera index codes and their directions
**Assumed:** none — the camera map ships empty.
**Check:** get each camera's `srcIndex` from the platform and add a row per camera.
**Why it matters:** an unmapped camera's reads are recorded but never applied. A camera
mapped with the wrong direction records arrivals as departures.
**Do not** infer direction from `vehicleDirectionType`; it is motion relative to the lens.

### 4. Which endpoints require the `userId` header
**Assumed:** all of them; it is sent on every request and included in the signature.
**Check:** the PDF marks it required for every endpoint in scope except `vehicle/area/get`
(optional). Sending it where it is optional is harmless.
**Risk:** low.

## Confirmed from the vendor PDF — no action needed

- **Signature construction** — pinned byte-for-byte against the worked example in
  Developer Guide §3.2 (p. 31-32) by `tests/test_signature.py`. The vendor publishes a
  signature but not the appSecret that produced it, so their exact output cannot be
  reproduced; the canonical string, which is the part that goes wrong in practice, is
  reproduced exactly.
- **Event types `130` / `131` are not subscribable.** The subscription API documents codes
  must fall between 100000 and 2147483647 (Table 5-267); `130` and `131` are below that
  floor. Plate matching therefore happens in Frappe, using event `131622` (License Plate
  Information Uploading). `subscribed_event_types` is a settings field, so this can be
  re-probed without a code change if a firmware update ever allows them.
- **`vehicle/advance/vehicleList` filters by group server-side.** `vehicleGroupIndexCode`
  is a required body field (Table 5-95), so listing never pulls the whole vehicle table.
- **`crossRecords/page` limits** — span ≤ 31 days, `cameraIndexCode` required,
  `sortField` only accepts `"PassTime"`, `pageSize` 1-500. All enforced in code.
- **ANPR event emirate fields** — for UAE, `country` returns `66-UAE` and the emirate
  arrives in `siraCountryValue` / `siraCountryName` (Appendix A.1.2). Passing records
  instead carry `combinePlateLicense` directly. Both shapes are handled.
- **`Province.province_code` values** — verified against the live `drwash` database:
  `AUH`, `DXB`, `SHJ`, `AJM`, `FUJ`, `RAK`, `UAQ`. These match the platform's `plateArea`
  enum names exactly, so no mapping DocType is needed.

## Field-name inconsistency in the vendor documentation

The request-body tables for `vehicle/single/add` and `vehicle/single/update` spell the
group field **`vehicleGroupIndexcode`** (lower-case `c`), while the request examples,
response examples and every other endpoint use **`vehicleGroupIndexCode`** (capital `C`).
This app sends the capital-`C` form, matching the examples and the rest of the API.

**If vehicle add or update fails with a missing-parameter error, try the lower-case
variant** — that is the one thing here most likely to bite.

## Worth watching in the first weeks

- **Unmatched rate.** Expect it to be high — a compound gate sees everything. What matters
  is whether *known customers* are landing in `Unmatched`. If they are, look at the plate
  text on those rows before enabling fuzzy matching.
- **Whether fuzzy matching is needed at all.** `Customer Vehicle.plate_number` is an `Int`,
  so digit/letter confusions largely cannot survive data entry. Fuzzy matching ships
  available but off; decide from real data.
- **Log growth.** Every passing vehicle is a row. If it grows faster than expected, turn
  off **Store Raw Payload** and shorten retention in Log Settings.
- **`truncated: true` in the sync summary.** Means the backlog exceeded *Max Platform
  Writes Per Run*. Fine occasionally; persistent means the cap is too low.
