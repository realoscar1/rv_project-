## New Oeiras pilot profile

Run `python evaluation.py --scenario pilot --runs 500 --seed 42`, then `python plots.py --results results/oeiras_pilot` and `python report_phase11.py --results results/oeiras_pilot`. This is a historical timetable planning screenshot (22 October 2026) with a simulated train delay; see `README_OEIRAS_ATUALIZACAO.md`. The **visual animation** intentionally remains the original fictitious laboratory demonstration.

---

# MobiLink — Phase 11: Performance Evaluation

The project includes the full Phase 9 TCP simulation, the animated HTML dashboard and an additional **scenario-based synthetic performance evaluation**. All times, transport services, passenger counts, delays and operator decisions are artificial and intended for academic experimentation only.

## Quick start (Windows, Python 3.10+)

1. Extract the ZIP to a **new folder** and open `MobiLink`.
2. Run `INICIAR_SIMULADOR.bat` (it selects a free port and opens the correct dashboard).
3. Scroll to **4. O MobiLink melhora a viagem em muitos cenários?**.
4. Select 100, 500 or 1000 scenarios, and press **Avaliar**.
5. Compare the bars and download the CSV, JSON, SVG plots and LaTeX snippet.

The animated demo above the performance section is backed by the Phase 9 TCP components; the Phase 11 batch evaluation below reuses the same Python decision engine **in-process**, not via sockets. This is intentional so that identical parameter sweeps are fast and deterministic. The independent communication benchmark only measures local TCP loopback RTT.

## Command-line evaluation

From the extracted `MobiLink` directory:

```powershell
py -3 evaluation.py --runs 500 --seed 42
py -3 -m pip install matplotlib
py -3 plots.py
py -3 report_phase11.py
py -3 latency_test.py --samples 100
py -3 -m unittest discover -s tests -v
```

Graph generation uses `matplotlib`; evaluation, CSV/JSON generation, web server, protocol and tests use only the Python standard library. Four plots are included in the release, so you can view them without regenerating them.

## New files

- `evaluation.py` — paired randomized controlled scenario trials; calls **the existing `mobilink.assess_connection()`** and uses validated `DENM`/`BUS_STATUS` messages from `protocol.py`.
- `metrics.py` — rates, waiting times, hold counts, passenger-time accounting and censored journeys.
- `plots.py` — PNG and vector SVG graphs for the Prism report.
- `latency_test.py` — socket round-trip timing on localhost, **not** ITS-G5/C-ITS latency.
- `report_phase11.py` — generates `results/PRISM_Phase11_Results.tex` from the current JSON summary.
- `tests/test_phase11_evaluation.py` — reproducibility, approval safety and paired-outcome tests.
- `check_phase11_web.py` — server/API smoke test (uses a fixed temporary port 18881).
- `results/` — detailed CSV, summary JSON, graphs, local RTT sample and LaTeX snippet.
- `web_dashboard.py` and `index.html` — new evaluation API and an interactive results section.

## Quantitative interpretation

- **First-bus connection**: catch the earlier service `OBU_1`.
- **Any known connection**: catch `OBU_1` or the alternative `OBU_2`.
- **On time**: estimated destination arrival is before or at 09:30.
- **Stop waiting**: seconds from simulated actual readiness at the stop to bus departure; excluded when no onward service is modeled.
- **Added bus delay**: extra seconds when an operator approves a hold; the 20–50 simulated onboard passengers may be delayed.
- **Passenger-time net benefit**: actual simulated earlier destination arrival for transfer passengers minus onboard and assumed downstream costs, with missing journeys explicitly flagged.

For the default 500 trials (seed 42), there are 21 cases where no modeled bus can be boarded. We **do not invent a later service**. These journeys have missing waiting times and destination arrival; this makes the average waiting-time figures conditional on catching a known bus.

## Scope limitations

1. CP and Carris Metropolitana operating data are **not connected**. The IDs/locations are pilot placeholders, not certified timetables.
2. Bus retention requires simulated operator approval; driver compliance in real operations is untested.
3. ETA error, occupancy, transfer demand, downstream penalties and traffic variation are generated from controlled distributions, not fitted to observations.
4. Only two candidate Taguspark buses and one irrelevant OBU are modeled; the broader route network and service disruptions are omitted.
5. `CAM` and `DENM` in this version are **JSON models**, not ETSI ASN.1 packets; no hardware ITS-G5 measurements have been made.
6. The batch evaluation is a **decision-engine experiment**, while earlier demos exercise local TCP message exchange. Their test results must not be confused.

For Prism, import the graphs from `results/` and include the generated `PRISM_Phase11_Results.tex` content in the evaluation chapter. Keep the figures in the same relative path or adjust the `\includegraphics` paths.
