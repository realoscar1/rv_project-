# MobiLink — Vehicular Networks / RV

Cooperative multimodal transport coordination: Oeiras railway station to IST Taguspark. Group 2 laboratory prototype.

## Run (Windows)

Clone the integration branch. Python 3.10+ is required for the backend. Run INICIAR_SIMULADOR.bat, or:

```bash
python web_dashboard.py --port 0 --open-browser
```

The dashboard prints its local HTTP URL. No external dependencies are required for the main application; matplotlib is optional for generating plots.

- **Panel V6 integrated**: select CP 08:45 and apply +5 minutes. Inspect the TCP network and HOLD state. Clearing the delay cancels the demo hold.
- **Calibration**: open /calibration/, record three or more complete runs per bus and export CSV. Copy it to data/lab_measurements.csv (kept local by default).
- **Tracking**: open /tracking/; move two independently estimated buses along nine 60 cm panels. Use the same dashboard for the panel and live TCP HOLD status. Without measurements the speeds are explicitly illustrative.

## Repository map

| Path | Purpose |
|---|---|
| controller.py, mobilink.py | Controller and decision engine |
| rsu_app.py, obu_app.py, protocol.py | Virtual RSUs, OBUs and application JSON/TCP |
| rail_bridge.py, hybrid_data.py, data/, config/ | Shared railway data, scenario configuration and GTFS importer |
| painel_v6_original/ | Original team panel, preserved |
| painel_v6_integrado/ | Integrated panel |
| web_dashboard.py, index.html | Local HTTP dashboard and TCP network |
| calibration/, vehicle_tracking.py, tracking.html | Speed calibration, position and ETA |
| tests/, check_*.py, demo_*.py | Unit and integration checks |
| results/, docs/ | Earlier experiments and documentation |

## Verify

```bash
python -m unittest discover -s tests -q
python -m unittest discover -s calibration/tests -q
python check_phase12_tcp.py
python check_tracking_web.py
```

## Data and scope

RSUs are **software-only**, at blocks 3, 6 and 9 (provisional centre positions: 1.50, 3.30 and 5.10 m). The model uses longitudinal path coordinates, not GPS. Calibration uses observer-recorded timestamps; until CSV measurements exist the example speeds are not measured. The physical motor, camera/OCR and sensor interfaces are not yet integrated. HOLD in the TCP scenario is approved by a simulated operator, not a physical command. No ETSI ASN.1 or ITS-G5 radio is claimed. The CP timetable is a published reference snapshot, the bus departures 08:51 and 08:57 are synthetic, and GTFS import remains to be validated. The timetable simulation and laboratory motion use separate clocks; the tracking UI displays the OBU's TCP HOLD state without automatically stopping the model. Historical documents in docs/history/ describe earlier releases and may contain older hardware assumptions. Historical duplicate applications remain accessible on main and in Git history.
