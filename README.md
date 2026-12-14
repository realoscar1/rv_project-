# MobiLink — Vehicular Networks / RV

[Ensaio com o novo painel de Oeiras a 3×](PAINEL_3X.md) — usar o comando de arranque deste guia para o modo acelerado.

Cooperative multimodal transport coordination: Oeiras railway station to IST Taguspark. Group 2 laboratory prototype.

## Physical integration branch

See [PISTA.md](PISTA.md) for the two-stop test and [GUIA_REDE.md](GUIA_REDE.md) for the Raspberry Pi setup. Start with `python check_dr_lab.py` (loopback only, no GPIO). Live mode is opt-in. The legacy simulator and its limitations below still apply when started without `--live`.

## Run (Windows / macOS)

Clone the main branch. Python 3.10+ is required for the backend.

- **Windows:** double-click `INICIAR_SIMULADOR.bat`.
- **macOS:** double-click `INICIAR_SIMULADOR.command` in Finder. If the executable permission was lost (e.g. after extracting a ZIP), open Terminal in the project folder and run:

```bash
chmod +x INICIAR_SIMULADOR.command
./INICIAR_SIMULADOR.command
```

For external OBUs in the lab, on macOS run `./INICIAR_SIMULADOR.command --port 8080 --external-obus` from Terminal. For manual startup use `python3 web_dashboard.py --port 0 --open-browser` on macOS or `py -3 web_dashboard.py --port 0 --open-browser` on Windows.

The dashboard prints its local HTTP URL and opens the Lab Operations Center at /lab/. It combines rail controls, the two-bus road, ETA predictions, network activity, HOLD decisions and reviewed camera observations. No external dependencies are required for the main application; matplotlib is optional for generating plots.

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
| lab_dashboard.html | Unified lab operations center |
| photo_to_mobilink.py, camera_capture.py, camera_bridge.py | Original OCR, Pi image capture and reviewed-arrival integration |
| hardware/lab_stack/, hardware/vehicle_adapter.py | Original team C-ITS source and supervised motor adapter |
| tests/, check_*.py, demo_*.py | Unit and integration checks |
| results/, docs/ | Earlier experiments and documentation |

## Verify

```bash
python -m unittest discover -s tests -q
python -m unittest discover -s calibration/tests -q
python check_phase12_tcp.py
python check_tracking_web.py
python check_lab_integration.py
```

## Data and scope

RSUs are **software-only**, at blocks 3, 6 and 9 (provisional centre positions: 1.50, 3.30 and 5.10 m). The model uses longitudinal path coordinates, not GPS. Calibration uses observer-recorded timestamps; until CSV measurements exist the example speeds are not measured. The original camera OCR and team hardware sources are imported; the validated camera bridge publishes reviewed arrival observations through the shared panel. A supervised traction adapter can perform bounded dry-run tests against actual local TCP HOLD state. Actual Pi capture, GPIO motion, steering and physical sensor validation remain pending. The imported UDP multicast stack is isolated and is not yet interoperable with TCP. HOLD in the TCP scenario is approved by a simulated operator, not a physical command. No ETSI ASN.1 or ITS-G5 radio is claimed. The CP timetable is a published reference snapshot, the bus departures 08:51 and 08:57 are synthetic, and GTFS import remains to be validated. The timetable simulation and laboratory motion use separate clocks; the tracking UI displays the OBU's TCP HOLD state without automatically stopping the model. Historical documents in docs/history/ describe earlier releases and may contain older hardware assumptions. Historical duplicate applications remain accessible on main and in Git history.

## Camera and vehicle setup

See [Camera and hardware guide](docs/CAMERA_HARDWARE.md). The default PC execution requires no hardware or OCR dependencies. The physical adapter never starts motors from the dashboard; its opt-in GPIO mode is for bounded, manually supervised tests only.

## Cooperative V2V experiment

Open the dashboard's V2V cooperative decision section. The main panel now exchanges OBU1/OBU2 peer status before registration through their RSUs. The independent cooperative experiment accepts synthetic train ETA, bus stop ETAs, normal dwell, occupancy, trip duration, transfer and bounded HOLD (up to 3 min), using real short-lived loopback TCP endpoints and the existing OBU/RSU/Controller state machines. A no-hold alternative is preferred unless a feasible hold improves passenger-seconds. If none is known, the explicit optional protection policy compares feasible candidates by destination arrival then imposed passenger-seconds, without claiming a quantified benefit. Default example: train +5, buses +2/+4, dwell +1, transfer +3, OBU2 needs 3 min hold; without normal dwell neither is feasible. This experiment does not alter main rail state or control hardware. Physical radio/UDP interoperability and measured bus stop ETAs remain pending.
