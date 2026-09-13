# frappe_hikcentral

A Frappe app wrapping the **HikCentral Professional OpenAPI v3.1.1**: vehicle allowlists
and ANPR (licence plate) events.

It is deliberately generic. It knows about cameras, vehicle groups, plates and events, and
nothing about what any of them mean. A site using it for a parking barrier, a staff car
park, or a car wash gets the same app — the business logic lives in whichever app consumes
it.

## What it does

**Outbound** — keeps a vehicle group on the platform in sync with a list of plates you
supply, so barrier hardware reading that group admits the right cars.

**Inbound** — receives ANPR events, records each read as an `ANPR Event Log` row, and
stops there. Consuming apps register an `after_insert` hook on that DocType and take it
from there.

## Install

```bash
bench get-app frappe_hikcentral
bench --site your-site install-app frappe_hikcentral
```

## Configure

Open **HikCentral Settings** (Single, System Manager only).

1. **Connection** — base URL (`https://host:port`), app key, app secret, and the API user
   ID that goes in the `userId` header. Leave *Verify SSL* off if the appliance has a
   self-signed certificate.
2. Click **Test Connection**. Get this green before anything else — the request signature
   is the highest-risk piece and everything depends on it.
3. Click **Detect Area Mode**. This decides whether a plate's identity is the bare number
   or `plateAreaName-plateCategory-plateNo`. Getting it wrong means plates never match.
4. **Cameras** — one row per camera. `Camera Index Code` is the platform's `srcIndex`.
   `Zone` is *what* the camera watches, `Direction` is *which way* traffic flows.
5. **Events** — set a callback token, then click **Subscribe**.

### Zone and Direction are two fields on purpose

They are orthogonal. A bay camera is `(Bay, Entry)`; collapsing them into a single
`Entry|Exit` enum makes that combination inexpressible and forces a schema migration when
bay cameras arrive.

### `vehicleDirectionType` is not entry/exit

The platform reports motion relative to the lens: `0` other, `1` downward (far to near),
`2` upward (near to far). It says nothing about whether a car is entering or leaving.
Semantic direction comes only from the camera map. This app never infers it.

## The sync contract

Consuming apps call one function:

```python
from frappe_hikcentral.vehicles import ensure_group, sync_group

group = ensure_group("My Vehicle Group")
summary = sync_group(group, specs, prune=False, max_ops=200, mena=False)
# {"added", "updated", "deleted", "unchanged", "skipped", "errors", "truncated"}
```

A spec is a plain dict:

```python
{
    "plate_no": "12345",         # required
    "plate_category": "13",      # the UAE plate code
    "plate_area_name": "AUH",    # emirate; resolved to the platform's plateArea enum
    "effective_from": datetime,  # site-local naive
    "expires_at": datetime,
    "owner_name": "Alan Liu",    # optional
    "phone_no": "+9715...",      # optional
}
```

`sync_group` is idempotent, never aborts the batch on one bad plate, and returns a summary
rather than raising. Supply the plates that should be allowed **right now**; it works out
the difference. Do not try to add and remove plates yourself as bookings change — that
design drifts invisibly the moment a job fails or the platform blinks.

## Consuming events

```python
# hooks.py of the consuming app
doc_events = {
    "ANPR Event Log": {"after_insert": "my_app.anpr.on_event"},
}
```

The row carries `normalised_plate`, `zone`, `direction`, `camera_index_code`,
`event_time` (site-local), and `reference_doctype`/`reference_name` for you to fill in.

## Why reconciliation is not optional

The platform documents three failure modes:

| Failure | Behaviour |
|---|---|
| OpenAPI restart | events from the outage are re-pushed |
| Third-party or network failure | at most **500** events cached, for at most **1 day** |
| HikCentral platform exception | events are **not pushed at all** |

The third loses reads permanently. `frappe_hikcentral.anpr.reconcile` polls the passing
records and ingests anything missing. It runs hourly and is safe to run at any time —
ingestion is idempotent, so a read that arrived by both routes produces one row.

## Security

- `app_secret` and `callback_token` are Password fields and are never logged.
- **Debug Logging** writes signature base strings to the error log. Development only.
- The callback endpoint is `allow_guest` and therefore internet-facing. It authenticates
  on the subscription token with a constant-time comparison, caps payloads at 1 MB, is
  rate-limited, acknowledges immediately, and processes asynchronously.
- Every administrative method requires System Manager.
- Plate numbers and owner names are personal data. `ANPR Event Log` retention defaults to
  90 days and is tunable in **Log Settings**; Integration Request logging can be switched
  off in settings.

## Tests

```bash
bench --site your-site run-tests --app frappe_hikcentral
```

73 tests, all HTTP mocked — no live server required. The signature test is pinned against
the vendor's own worked example from Developer Guide §3.2.

## License

MIT
