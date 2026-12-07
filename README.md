# MobiLink — Vehicular Networks / RV

Group 2 laboratory prototype. Oeiras railway station to IST Taguspark.

This integration branch consolidates the latest submitted MobiLink code into one executable source tree. Historical duplicate applications remain available in the original `main` branch and Git history.

Run `INICIAR_SIMULADOR.bat` (Windows) or `python web_dashboard.py --port 0 --open-browser` (Python 3.10+). The original railway panel is retained in `painel_v6_original/`; the integrated panel in `painel_v6_integrado/`. See `docs/history/` for earlier release documentation.

The laboratory uses software RSUs at blocks 3, 6, 9; no dedicated RSU Raspberry Pi. Coordinates and speed calibration are being integrated. TCP/JSON is an application simulation, not ETSI radio transmission. Train schedule reference is a snapshot; bus and delay scenarios are synthetic.
