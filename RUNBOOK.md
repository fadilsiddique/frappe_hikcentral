# Operator Runbook — Gate Access

Everything an operator needs once the integration is live. For install and configuration,
see `README.md` in this app and in `dr_wash`.

---

## How access actually works

Dr Wash does **not** open the barrier. It maintains a list of plates in a HikCentral
vehicle group, each with a validity window. The barrier hardware — owned by the hardware
team — reads that group and decides. So:

- A plate on the list, inside its window → the barrier opens.
- A plate not on the list, or outside its window → the barrier does not.

The validity window is enforced by the platform, not by us. That means a customer whose
plate was synced stays admitted for exactly the window we set, even if Frappe is down.

---

## Adding a camera

1. Get the camera's **index code** from the platform (its `srcIndex`). It is not the
   camera's display name.
2. **HikCentral Settings → Cameras → Add Row.**
3. Fill in:
   - **Camera Index Code** — the platform value.
   - **Camera Label** — anything human, used in logs and reports.
   - **Zone** — *what* it watches: `Compound Gate`, `Bay`, or `Other`.
   - **Direction** — *which way* traffic flows past it: `Entry`, `Exit`, or `Ignore`.
   - **Enabled** — on.
4. Save. No re-subscription is needed; the camera map is read per event.

> **Direction comes from how the camera is physically installed.** Do not take it from the
> event data. The platform's `vehicleDirectionType` describes motion relative to the lens,
> not entry or exit, and using it will get entry and exit backwards on one of your cameras.

A camera that is mapped `(Bay, Entry)` today will have its reads recorded and marked
`Ignored` until a bay handler ships. That is intentional and safe.

---

## Reading `match_status`

| Status | Means | Do |
|---|---|---|
| `Matched` | Linked to a booking, and the booking was updated. | Nothing. |
| `Unmatched` | No booking fits this plate and time. | **Normally nothing.** See below. |
| `Ignored` | Debounced repeat read, or an unmapped/disabled camera. | Nothing, unless you expected the camera to be mapped. |
| `Pending` | Not processed yet, or Dr Wash ANPR is disabled. | If it persists, check that Dr Wash ANPR Settings is enabled and the queue is running. |
| `Error` | Processing threw. | Check the Error Log. The read itself is preserved. |

### `Unmatched` is not a fault

A compound gate photographs **every** vehicle — staff, suppliers, deliveries, visitors,
people turning around. Most reads will not match a booking. That is the expected steady
state and it is a useful walk-in dataset, not a backlog to clear.

Investigate only when a **specific customer** who should have matched did not.

---

## "The barrier did not open for a customer"

Work down this list. Most cases stop at step 2 or 3.

**1. Is the booking paid and submitted?**
Only submitted bookings with payment status `Paid` are allowlisted (unless *Require
Payment* has been turned off). A draft or unpaid booking is deliberately not on the list.

**2. Check the booking's Gate Access Status field.**
It says exactly why. The common one is:

> *Missing emirate — plate not allowlisted*

The customer's vehicle has no **Province** set, so there is no emirate, so the plate has no
area code. Fix the Customer Vehicle record, then run **Sync Allowlist Now**. This is
refused rather than guessed on purpose: a plate pushed without its emirate can collide
with the same number from another emirate and open the barrier for a stranger's car.

**3. Is it inside the access window?**
Car wash: *Allow Before* minutes before the booking time to *Allow After* minutes after.
Detailing: from the booking date at *Day Starts* to the completion date (or booking date
plus *Grace Days*) at *Day Ends*. A customer three hours early is outside a 60-minute
window by design.

**4. Has a sync run since the booking was made?**
The scheduled sync runs every 15 minutes; booking submission and payment both enqueue an
immediate run. If the queue is stopped, neither happens. Check **Scheduled Job Type** and
the background workers, then click **Sync Allowlist Now**.

**5. Is the plate actually in the group on the platform?**
Look the plate up on HikCentral directly. If it is there with a valid window, the problem
is on the hardware side — hand it to the hardware team with the plate, the group name, and
the window you can see.

**6. Did the camera read the plate correctly?**
Search `ANPR Event Log` for the time the customer arrived. If the read is there with a
mangled plate, the OCR misread it. Consider enabling **Enable Fuzzy Match**, which retries
with common OCR confusions (`0/O`, `1/I`, `8/B`, `5/S`).

---

## Enabling pruning safely

Pruning deletes **every plate in the managed group that Dr Wash did not put there**. It
ships off.

Before turning it on:

1. Run for at least a few days with pruning off.
2. Open the vehicle group on HikCentral and read what is actually in it.
3. Ask: does anyone else write to this group? The hardware team, a staff allowlist, a
   contractor list?
   - **Yes** → do not enable pruning. Ask them to use a separate group.
   - **No** → enabling it is safe, and keeps the group from growing without bound.

Once on, the next sync deletes anything unrecognised. There is no undo.

---

## Routine checks

**Daily** — glance at `ANPR Event Log` filtered to `match_status = Error`. Should be empty.

**Weekly** — check **Dr Wash ANPR Settings → Last Sync Summary**. `errors` should be empty
and `truncated` should be `false`. A persistently `true` `truncated` means the backlog
exceeds *Max Platform Writes Per Run*; raise it, or accept the longer catch-up.

**After any platform outage** — click **Run Reconcile Now** in HikCentral Settings. During
a platform exception the platform pushes nothing at all, and reconciliation is the only way
those reads are recovered.

---

## Things that look wrong but are not

- **Two `ANPR Event Log` rows for one visit.** Entry and exit are two reads. With bay
  cameras it will be four. The log is one row per read, by design.
- **A gate exit with no gate entry.** The entry camera missed it, or the car was already
  inside. Recorded, not an error.
- **A gate entry with no bay entry.** The customer drove in and left without washing.
  Worth knowing about, not a fault.
- **`bay_entry_time` still blank after a gate read.** Correct. The cameras are at the
  compound gate; bay times are entered by staff and are a different measurement.
