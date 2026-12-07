# MobiLink — Oeiras: package integration notes

## What is now available

The updated project contains **two intentionally separate datasets**. The **visual animated TCP demonstration** still uses the original synthetic 1608/1529 scenario (`config/scenario_oeiras_handover.json`); it proves communication, selection, HOLD and RSU handover. It **must not** be presented as real Oeiras operating data.

The **Oeiras–IST Taguspark pilot** uses `config/scenario_oeiras_pilot.json`, based on the planning screenshot provided by the team for **Thursday, 22 October 2026**:

| Service | Oeiras boarding point | Planned departure | Planned arrival at IST | Status within 08:43 assessment |
|---|---|---|---|---|
| Carris Metropolitana 1612 | P10, south entrance | 08:32 | 09:05 | Already departed |
| Carris Metropolitana 1523 | P8, north entrance | 08:50 | 09:23 | Candidate service |
| Carris Metropolitana 1529 | P5, north entrance | 08:50 | 09:25 | Candidate service |

**These are historical journey-planner values, not currently verified operator schedules.** The train arrival 08:44, updated ETA 08:47, 4-minute transfer, occupancy, passenger numbers and RSU coverage are all **simulation assumptions**. The stop names `OEIRAS_P5`, etc. are local labels, **not** validated GTFS IDs.

At ETA 08:47 and four minutes to transfer, passengers are ready at 08:51. Both known 08:50 services have already departed. Without a *verified later departure*, `assess_connection` returns `NO_KNOWN_NO_HOLD_ALTERNATIVE` and requests **no HOLD**. This conservative behavior is intentional, not a malfunction. Do not claim the pilot is already operational or that it has recovered connections.

## Quick start — Windows

1. Extract this ZIP to a **new folder**; open `MobiLink`.
2. Run `INICIAR_SIMULADOR.bat`; select a free-port local server and open the browser automatically.
3. The **animated sequence** is marked as a **synthetic laboratory demo**, not the historical pilot.
4. Scroll to **Fase 11 — Avaliação**. The dropdown defaults to `Oeiras → IST (histórico, 22/10/2026)`.
5. Choose 100/500/1000 synthetic scenarios, then press **Avaliar**. The generated results remain separate for each dataset.

CLI equivalents from `MobiLink/`:

```powershell
py -3 evaluation.py --scenario pilot --runs 500 --seed 42
py -3 plots.py --results results/oeiras_pilot
py -3 report_phase11.py --results results/oeiras_pilot
py -3 evaluation.py --scenario demo --runs 500 --seed 42
py -3 -m unittest discover -s tests -v
py -3 check_phase11_web.py
```

The pilot results are written to `results/oeiras_pilot/`, including CSV, JSON, PNG/SVG and a Prism LaTeX fragment. The original demo results remain under `results/`. If `matplotlib` is not installed, run `py -3 -m pip install matplotlib` to regenerate the plots. The core simulation uses only the Python standard library.

## What was changed across the full project

- **Config:** new historical planning fixture `scenario_oeiras_pilot.json`, with explicit provenance, class time and limits; original `scenario_oeiras.json` and `scenario_oeiras_handover.json` retained for regression tests.
- **Evaluation engine:** dates, decision times, station, stopping points and class start are now read from the selected scenario instead of relying only on a hard-coded 23 November 2026 case.
- **Dashboard:** a scenario picker and a case-study note; API routes `/api/scenarios`, `/api/evaluation?scenario=pilot|demo`, `/api/evaluate` with `scenario`, and isolated CSV/graph downloads.
- **Graphs and Prism:** separate output directories and a scenario-specific report extract.
- **Tests:** tests for scenario loading, screenshot provenance, OBU routes and safe behavior when the next service is unknown; full TCP regressions are preserved.
- **No camera code modified:** the camera/board pipeline remains under independent team development.

## Information still required for a genuine Oeiras pilot

1. Official **CP Cascais line timetable** for the chosen test date, including disruptions.
2. Official **Carris Metropolitana GTFS** for that date: actual trip IDs, directions, stop IDs, active service calendars, arrival and departure times **including the next valid alternative after 08:50**.
3. Measured walking times from railway platform to **P5, P8 and P10** (not one assumed value for all).
4. Measured RSU and OBU positions/coverage and bus travel time on the physical lab road.
5. Evidence for actual demand and occupancy, or an explicit synthetic demand model.

Official sources for verification: [Carris Metropolitana GTFS](https://api.carrismetropolitana.pt/gtfs), [Carris Metropolitana API](https://github.com/carrismetropolitana/api), [CP](https://www.cp.pt/). These URLs are *sources to consult*, not evidence that this package has successfully imported live data. At preparation time, the runtime could not download the official GTFS data; no live API integration is claimed.

## Operational separation

`DENM` and `CAM` remain simulated **JSON/TCP application representations**, not genuine ETSI/ITS-G5 ASN.1 radio transmissions. HOLD requests are **application messages**, not SREM/SSEM. A HOLD always requires timely operator approval and a defensible benefit compared with an actual known alternative.
