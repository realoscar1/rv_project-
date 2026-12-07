# Oeiras pilot update — start here

**See `README_OEIRAS_ATUALIZACAO.md`.** The historical Oeiras planning scenario is separate from the original laboratory demonstration. The animated TCP demo is fictitious; the new evaluation scenario is based on a 22 Oct 2026 planning screenshot and is NOT live.

---

# MobiLink — Phase 9: RSU Handover & Controlled Message Loss

**Status:** Phase 9 laboratory simulation tested using local Python processes and TCP/JSON. Use **Python 3.10+**, standard library only. All times, stops and services are fictitious and **are not real CP or Carris Metropolitana data**. DENM/CAM are JSON mock representations, **not ETSI ASN.1 or ITS-G5 packets**.

## Run Phase 9

From the `MobiLink` folder:

```bash
python demo_phase9_check.py                   # both TCP scenarios
python demo_phase9_check.py --scenario approved
python demo_phase9_check.py --scenario lost-response
python -m unittest discover -s tests -v      # all phases
```

Windows: replace `python` with `py -3` if needed.

The script uses randomly allocated loopback TCP ports, starts one controller, three RSUs and three OBUs, and prints a `PASS` line after each scenario. It does **not** require contacting transport APIs or waiting for 08:15 in real time.

## What Phase 9 changes

- `obu_app.py`: `OBUNode.handover(new_rsu_id, new_host, new_port)` changes the simulated serving RSU. The same OBU announces CAM and BUS_STATUS through the new RSU; any active HOLD stays with the OBU, not with the former RSU. Updated route is persisted when using SQLite.
- `rsu_app.py`: RSUs may know the configured local TCP endpoints for every demo OBU, but will not forward targeted messages until local CAM and BUS_STATUS have registered the vehicle. On receiving a read-only `HOLD_STATUS_RESPONSE` showing an active hold, the newly selected RSU caches **routing context** for subsequent lifecycle commands. This is not a replacement for the original operator authorization.
- `controller.py`: newer BUS_STATUS arriving through a different RSU replaces the previous route for the same `(obu_id, trip_id)`. Older statuses are discarded; the registry does not duplicate vehicles. Before changing an already active hold over the new route, the controller requires a `HOLD_STATUS_QUERY` / `HOLD_STATUS_RESPONSE` confirmation. Unknown deliveries never count as approval.
- `fault_injection.py`: deterministic `DropOnce` wrapper simulates **one lost application message before a TCP send**. It is not a realistic wireless-channel packet-error model.
- `config/scenario_oeiras_handover.json`: separate controlled scenario where both RSU1 and RSU2 can serve boarding stop P4, allowing simulated roaming. The original scenario is unchanged.
- `tests/test_phase9_handover.py`: unit/integration checks for route changes, stale updates, lost queries, original approval lost before roaming, and persistence of the OBU route.
- `demo_phase9_check.py`: two **real loopback TCP** end-to-end tests with controller + RSUs + OBUs in separate threads.

## Sequence

```text
OBU1 → RSU1 → Controller     CAM (JSON mock) + BUS_STATUS
Train → Controller          DENM (JSON mock) with revised ETA
Controller → RSU1 → OBU1    HOLD_REQUEST (MobiLink application JSON)
OBU1 → RSU1 → Controller    HOLD_RESPONSE approved (possibly lost)
OBU1 → RSU2 → Controller    NEW CAM + BUS_STATUS (newer timestamp)
Controller                    Marks current route RSU2, avoids duplicate OBU
Controller → RSU2 → OBU1    HOLD_STATUS_QUERY (read-only)
OBU1 → RSU2 → Controller    HOLD_STATUS_RESPONSE with original approval evidence
Controller                    Reconciles/validates active hold via RSU2
Controller → RSU2 → OBU1    RELEASE (only after route reconfirmation)
OBU1 → RSU2 → Controller    HOLD_CONTROL_RESPONSE (applied)
```

### Main scenarios

| Scenario | Expected result |
|---|---|
| Active hold when OBU1 moves RSU1→RSU2 | Same bus trip remains registered once; HOLD stays active on OBU, but new route must be confirmed before any lifecycle modification |
| Lost initial HOLD_RESPONSE + roaming | Controller remains pending, then reconciles original approval using a status query through RSU2; does not issue a second HOLD_REQUEST |
| Stale BUS_STATUS arrives from previous RSU | Rejected as `STALE_UPDATE`, current route stays RSU2 |
| First HOLD_STATUS_QUERY is lost | Controller does not treat the new RSU as confirmed; a fresh read-only query can retry |
| Confirmed release via RSU2 at simulated 08:16 | OBU1 reports departure authorization 08:16 and controller records RELEASED |

## Tested

- **121/121 automated tests** (all previous phases plus Phase 9).
- Legacy Phase **6**, **7**, and **8** TCP demonstrations still pass.
- Phase 9 TCP demonstration passes `approved` and `lost-response` scenarios.
- Logs are saved under `verification/`.

## Limitations & safety scope

1. RSU roaming is **explicitly triggered** in the simulator; there is no radio proximity/range model or automated cell selection.
2. The first packet-loss scenario drops a *complete application message* before it is sent. It does **not** reproduce real intermittent ITS-G5 radio propagation, TCP retries or measured wireless error rates.
3. The **controller and OBU** can persist state; RSUs still keep in-memory registries. After an RSU process restart the OBU must announce again; RSU state restoration is not implemented.
4. Node identities, timestamps and routing metadata are not authenticated, and SQLite writes are not an atomic transaction with network sends. This is not safe for live vehicle dispatch.
5. A route update sent by TCP is not itself an end-to-end processed acknowledgement. Only a read-only, matched OBU state report reconfirms an active hold after handover. If that report is lost, a hold is **not marked revalidated**.
6. Cancellation/update replies lost after a command executes are still ambiguous; lifecycle reconciliation after loss, RSU crash recovery and adversarial network tests remain future work.
7. A bus hold remains subject to an operator's authority. Passenger counts, downstream costs and timetables are simulated assumptions. **No real vehicle departures are modified.**

## Next: full-system test

Before moving to real C-ITS hardware, run a consolidated test campaign with Phase 6–9 regressions, multiple randomized loss sequences, controller and RSU restarts, clock boundary conditions, back-to-back DENM updates, and reportable passenger-delay metrics. Record failures rather than claiming a deployment-ready solution.

---

# MobiLink — Phase 8: Resilience, Shared Clock, and HOLD Reconciliation

**Status:** Local Python/JSON/TCP prototype. Python 3.10+; standard library only. All Oeiras/Taguspark schedules, stops, GPS coordinates, delays, vehicle load, and passenger demand here are **fictional simulation data**. DENM and CAM are JSON *lab representations*, **not ETSI-compliant** ASN.1 ITS messages. No real bus departure is controlled.

## What changed

| Component | Phase 8 addition |
|---|---|
| `sim_clock.py` | One replayable simulated timestamp, shared through an atomic JSON file. Single writer, many readers. Rejects backward movement unless explicitly reset. |
| `state_store.py` | Transactional SQLite event log and per-node snapshots; controller and OBU can restore important state after restart. |
| `protocol.py` | `HOLD_STATUS_QUERY` and `HOLD_STATUS_RESPONSE` for read-only reconciliation of ambiguous delivery. |
| `obu_app.py` | Stores approved/rejected HOLDs before sending replies, restores after restart, and reports current OBU state without issuing any new HOLD. |
| `controller.py` | Persists pending requests **before sending**, restores the registry/decisions, rechecks unresolved requests without resending original HOLDs, validates evidence and does not assume authorization from a TCP send. |
| `rsu_app.py` | Relays status queries and reports. After OBU-reported approval, repairs RSU routing state so a later authorized RELEASE can still be forwarded. |
| `demo_phase8_check.py` | End-to-end TCP example: lost initial approval response → controller and OBU restart → status query → reconciliation → RELEASE. |
| `tests/test_phase8_resilience.py` | Tests for clock, journal, lost replies/queries, restart, spoofed routing metadata, late approvals and prevention of duplicate requests. |

## One-command demonstration

From the `MobiLink/` directory:

```bash
python demo_phase8_check.py
```

Expected final lines (with generated IDs and ports varying):

```text
HOLD_STATUS_RESPONSE ... -> RECONCILED_ACTIVE
HOLD_CONTROL_RESPONSE ... -> RELEASE_APPLIED
PHASE8 RESULT ... "release_after_reconciliation": true, "final_state": "RELEASED" ...
PHASE8 TCP DEMO: PASS
```

The demonstration intentionally **drops** the `HOLD_RESPONSE` on the RSU→controller path. Before a status query, the OBU has approved until 08:17 but the controller remains `pending`; **no confirmed hold is announced**. Both controller and OBU reload their SQLite snapshots. At simulated 08:13:30 the controller asks for status; the OBU's original approval timestamp must precede the response deadline and the hold must still be active. It becomes `RECONCILED_ACTIVE`. At simulated 08:16, the controller sends `RELEASE`, waits for the OBU reply and transitions to `RELEASED`. All times are **fictional on 2026-11-23**.

The `demo_phase8_check.py` uses a temporary directory, so its database and clock are discarded after the demonstration. Use `--state-db` when running services manually to keep records.

## Run all tests

```bash
python -m unittest discover -s tests -v
```

**116/116 unit tests passed** for the Phase 8 package. The Phase 6, Phase 7 and Phase 8 local TCP demonstrations also passed.

## Shared clock — standalone example

```bash
python sim_clock.py --file runtime/clock.json --init 2026-11-23T08:12:50+00:00
python sim_clock.py --file runtime/clock.json --show
python sim_clock.py --file runtime/clock.json --advance 40
python sim_clock.py --file runtime/clock.json --set 2026-11-23T08:16:00+00:00
```

`--init` explicitly begins a **new replay** and can rewind the clock. Do not reuse an old SQLite database from a different scenario; remove/reset it before starting a completely new experiment. The clock does not automatically advance with host wall time.

## Manual service integration

Use the same file path for the clock on each process, and the same database path for controller and OBUs (each uses a distinct node ID):

```powershell
# Terminal 1: controller. Use the SAME flags after a restart.
py -3 controller.py --auto-hold --clock-file runtime/clock.json --state-db runtime/mobilink.sqlite --reconcile-on-start

# Terminals 2–4: RSUs
py -3 rsu_app.py --rsu RSU_1
py -3 rsu_app.py --rsu RSU_2
py -3 rsu_app.py --rsu RSU_3

# Terminals 5–7: OBUs (start once their RSUs are available)
py -3 obu_app.py --obu OBU_1 --decision approve --clock-file runtime/clock.json --state-db runtime/mobilink.sqlite
py -3 obu_app.py --obu OBU_2 --decision reject  --clock-file runtime/clock.json --state-db runtime/mobilink.sqlite
py -3 obu_app.py --obu OBU_3 --decision reject  --clock-file runtime/clock.json --state-db runtime/mobilink.sqlite

# Terminal 8: train update (only when the other nodes are running)
py -3 train_sim.py --transport tcp --interval 1
```

**Practical note:** For an initial manual run, start the controller **without** `--reconcile-on-start` if the RSUs are not yet running. On controller restart (with existing unresolved holds), start the RSUs and OBUs **first**, then start the controller with `--reconcile-on-start`. This is a local test setup, not production scheduling. The demo script orchestrates the correct startup order automatically.

### Protocol overview

```text
Train → Controller               DENM (rail-delay lab mock)
Controller → candidate RSUs      TRANSFER_EVENT (application)
OBU → RSU                        CAM (awareness lab mock)
OBU → RSU → Controller           BUS_STATUS (application)
Controller → chosen RSU → OBU    HOLD_REQUEST (application)
OBU → RSU → Controller           HOLD_RESPONSE (application)
       [response lost]           controller still marks HOLD as PENDING
Controller → RSU → OBU           HOLD_STATUS_QUERY (application; read only)
OBU → RSU → Controller           HOLD_STATUS_RESPONSE (observed state + original approval time)
Controller → RSU → OBU           HOLD_CANCEL / HOLD_UPDATE / RELEASE (application)
OBU → RSU → Controller           HOLD_CONTROL_RESPONSE (execution report)
```

**Safety invariant:** A sent JSON message, socket acknowledgement or inferred packet delivery is **not** operator approval. A hold is confirmed only after a validated operator response, or a validated *read-only state report* establishing that the OBU applied the original authorization before its deadline. A state query cannot extend or create a hold.

## Known Phase 8 limitations

1. This remains local JSON/TCP simulation. No ETSI ITS-G5, ASN.1 DENM/CAM, safety-validated infrastructure or CP/Carris Metropolitana live API is integrated.
2. `via_rsu_id`, node IDs and timestamps are **not cryptographically authenticated**. This is **not** a secure dispatch implementation.
3. The shared clock is a **single-machine, single-writer file**. It is not a synchronized multi-host or real-time clock service.
4. Controller and OBU state survives restart; **RSU transient registries do not yet survive RSU process restart**. Recovering after RSU restart requires rediscovery and another status update. RSU handover is not implemented.
5. A status query can reconcile a lost **initial HOLD_RESPONSE**. Lost lifecycle replies (`HOLD_CONTROL_RESPONSE`) and complete end-to-end delivery guarantees need additional work. The system must not claim a lifecycle command was applied without evidence.
6. SQLite snapshots/event records do not form an atomic transaction with independent network sends. Unknown outcomes require reconciliation. The event journal's `written_at` uses host UTC, whereas message timestamps follow the simulated clock.
7. Passenger demand and downstream delay impact remain hypothetical. There is no evidence from this simulation that real Oeiras transit operations would benefit, and a real HOLD requires operator approval.

## Next recommended step

Test packet loss and RSU handover and restore state on RSU restart; then evaluate deployment on the actual course hardware and ETSI encoding separately.

---

## Previous Phase 7 — Dynamic HOLD Lifecycle and Reassessment

**Platform:** Python 3.10+, standard library only. All timetables, GPS coordinates, stop identifiers, passenger counts and travel times in this repository are **fictional simulation inputs**, not verified CP/Carris Metropolitana operating data. This is not an ETSI CAM/DENM or real ITS-G5 implementation.

## What Phase 7 adds on top of Phase 6

- **`mobilink.py` (new):** uses the railway ETA, walking time, each bus's `trip_id`, ordered `stop_sequence`, direction, position in trip, status, departure, and expected arrival at IST Taguspark. Computes the best known *no-hold* option and estimates the passenger benefit/cost of each hold candidate.
- **`controller.py` (extended):** `--auto-hold` enables automatic assessment when an accepted train-delay `DENM` or a new `BUS_STATUS` arrives. Only one suitable OBU receives an application-level `HOLD_REQUEST` through its registered RSU. Operator approval is still required.
- **`protocol.py` and `obu_app.py` (extended):** optionally relay `destination_arrival_time` and `downstream_impact_passenger_seconds` inside `BUS_STATUS`. These fields are **simulation assumptions** needed for the Phase 6 comparison, not fields in an ETSI CAM.
- **`config/scenario_oeiras.json` (extended):** specifies the destination arrivals and **estimated** transferring-passenger count (10), and explicitly sets downstream impacts to 0 in this simplified test.
- **`tests/test_mobilink.py` and `demo_phase6_check.py` (new):** test route filtering, automatic selection and all three simulated operator outcomes.

### New message types

| Message | Sender → receiver | Meaning |
|---|---|---|
| `HOLD_UPDATE` | Controller → RSU → OBU | Propose a revised authorized departure; **requires a fresh operator approval**. |
| `HOLD_CANCEL` | Controller → RSU → OBU | Withdraw an approved wait if an updated ETA makes the original connection unjustifiable. |
| `RELEASE` | Controller → RSU → OBU | End a still-active approved hold (e.g., transfer completed). |
| `HOLD_CONTROL_RESPONSE` | OBU → RSU → Controller | Report `APPLIED`, `REJECTED`, `NOT_ACTIVE` or `EXPIRED` for the matching `control_id`. |

All these are **MobiLink application JSON messages**, not ETSI CAM, DENM or SREM.
`HOLD_CANCEL` and `RELEASE` set the simulated departure to **no earlier than the simulated current time**; they cannot backdate a departure. If an `HOLD_UPDATE` is refused or unanswered, the *previously authorized departure remains unchanged*. The controller only marks a command applied when a matching response is received via the expected RSU.

### Dynamic lifecycle test

From the `MobiLink` folder:

```bash
python demo_phase7_check.py
python -m unittest discover -s tests -v
```

On Windows:

```powershell
py -3 demo_phase7_check.py
py -3 -m unittest discover -s tests -v
```

`demo_phase7_check.py` starts the controller, three RSUs and three OBUs using loopback TCP. It verifies four scenarios after the first approved hold:

| Change | Expected OBU1 simulated departure | Controller state |
|---|---|---|
| ETA worsens from 08:14 to 08:15 | 08:15 | `CANCELLED` (after response) |
| ETA improves from 08:14 to 08:13:30 | 08:16:30 | `ACTIVE` with revised hold |
| Updated hold refused | 08:17 | `ACTIVE`, previous authorization preserved |
| Controller releases after transfer at 08:16 | 08:16 | `RELEASED` (after response) |

Run one case with `--scenario cancel`, `--scenario update`, `--scenario reject-update` or `--scenario release`.
All times are **fictional simulated events on 2026-11-23**, not live railway or bus data.

**Important:** the `demo_phase7_check.py` script explicitly advances the simulated clock in the participating Python objects. The main CLI services still accept a fixed `--simulated-now` value and do **not** provide a continuously synchronized simulation clock. This prototype does not execute real vehicle departures and is not an operational dispatch system.

## Message flow

```text
Train → Controller                 DENM [lab mock; ETA update]
Controller → RSU1, RSU2           TRANSFER_EVENT [application]
OBUs → nearby RSUs               CAM [lab mock; presence]
OBUs → RSUs → Controller         BUS_STATUS [application; trip and destination ETA]
Controller                         Trip filter + comparison + benefit/cost estimate
Controller → chosen RSU → OBU    HOLD_REQUEST [application, only if worthwhile]
OBU → RSU → Controller           HOLD_RESPONSE [application; approve/reject]
```

**An OBU is not eligible just because an RSU can hear it.** Its trip must board at the monitored stop before continuing toward `IST_TAGUSPARK`, still be active, and have fresh status. An unchanged alternative must be known; otherwise, the controller **does not automatically request a hold**.

## Legacy Phase 6 TCP demo (still supported)

Open a terminal in the `MobiLink/` folder:

```bash
python demo_phase6_check.py
```

On Windows:

```powershell
py -3 demo_phase6_check.py
```

This command starts the **controller, three RSUs and three OBUs** on local TCP sockets. It tests four scenarios:

| Train ETA | Estimated readiness | Policy outcome | Simulated operator | OBU1 departure |
|---|---|---|---|---|
| 08:14 | 08:17 | HOLD_REQUEST to OBU1 via RSU1 | Approves | 08:17 |
| 08:14 | 08:17 | HOLD_REQUEST to OBU1 via RSU1 | Rejects | 08:15 |
| 08:14 | 08:17 | HOLD_REQUEST to OBU1 via RSU1 | No response | 08:15 |
| 08:15 | 08:18 | No beneficial hold | No request | 08:15 |

To run a specific case: `python demo_phase6_check.py --scenario reject` (also `approve`, `silent`, `late`).

All times are on the simulated date **2026-11-23**. The tests run immediately rather than waiting until that clock time.

### Worked passenger-benefit example (assumptions)

- **OBU1:** boards at Oeiras P4, leaves at **08:15**, arrives at campus **09:05** if no hold, carries **20** people.
- **OBU2:** boards at P5, leaves at **08:20**, arrives at campus **09:12** (the best known alternative).
- Train ETA **08:14** + 3 minutes of walking = bus readiness **08:17**. Therefore the proposed OBU1 hold is **120 seconds** and its campus arrival shifts to **09:07**.
- Ten estimated transferring passengers save **5 minutes each** relative to OBU2: **50 passenger-minutes**. Twenty already onboard are delayed by **2 minutes each**: **40 passenger-minutes**.
- Estimated net benefit: **10 passenger-minutes**, **before any downstream or secondary connection impact**. The test assumes **zero additional downstream penalty**. This is *not* evidence the real-world hold is advantageous.
- If the train ETA changes to **08:15**, the required hold becomes **3 minutes** and the estimated net benefit turns negative: **no request**.

## Run unit tests

```bash
python -m unittest discover -s tests -v
```

**105 unit tests** (previous phases plus Phase 7), with **four Phase 7 TCP lifecycle scenarios** and four legacy Phase 6 TCP scenarios validated in this package.

## File responsibilities

| File | Role |
|---|---|
| `protocol.py` | JSON message schema, validation and serialization |
| `train_sim.py` | Railway delay/ETA updates (DENM-style lab event) |
| `controller.py` | RSU routing, bus registry, automated selection and HOLD_REQUEST |
| `rsu_app.py` | CAM discovery; relaying BUS_STATUS and targeted holds |
| `obu_app.py` | Bus state, operator response and approved simulated departure |
| `mobilink.py` | Pure, deterministic selection and cost/benefit calculations |
| `config/scenario_oeiras.json` | Three RSUs, three OBUs, timetable and passenger assumptions |
| `demo_phase6_check.py` | Legacy automatic selection and initial HOLD demonstration |
| `demo_phase7_check.py` | New full TCP dynamic HOLD update/cancel/release demonstration |
| `tests/test_hold_lifecycle.py` | State transitions, confirmations, duplicates and error-path tests |
| `tests/test_mobilink.py` | Tests for automatic decision logic |

## Limitations to document in the academic report

1. The `DENM` and `CAM` JSON messages are **lab representations only**, not standardized ETSI ASN.1 messages. The HOLD messages are **MobiLink application messages**, not SREM/SSEM.
2. This is a **local TCP test harness**, not an operational transit system. IDs, the RSU route and operator approval are not authenticated. No physical bus or rail departure is changed.
3. Passenger demand and downstream effects are **scenario assumptions**. A real deployment would require aggregated demand data, operator-defined hold limits and timetables/ETAs with known provenance.
4. A request needs an **explicitly known alternative**; a missing alternative does not imply an infinite saving or guaranteed benefit.
5. **Updating a hold is simulated and confirmed by application-level acknowledgements.** It does not include durable state across process restarts, recovery/reconciliation after ambiguous delivery, clock synchronization across hosts, RSU handover, or real route-wide delay propagation. A missing confirmation is explicitly reported as **unconfirmed**, not assumed successful.
6. The controller does not issue holds on stale train/vehicle data, and a transport-level send does not prove that the recipient processed the request. This version's response handling still lacks end-to-end cryptographic authentication and persistent state.

**Recommended next phase:** add a shared/replayable simulation clock, persistent event log and lost-message reconciliation; then test RSU handover and packet loss before hardware/ETSI integration.
