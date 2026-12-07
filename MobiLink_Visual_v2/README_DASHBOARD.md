**MobiLink VISUAL V2:** On Windows use `INICIAR_SIMULADOR.bat`. It starts on an automatically selected port and opens the correct browser tab. This avoids the old dashboard on port 8000.

# MobiLink — Interactive Web Dashboard

A lightweight, responsive HTML dashboard connected to the **actual MobiLink Phase 9 Python modules** over local TCP sockets. No additional Python packages are required.

## Running on Windows (VS Code)

1. Unzip `MobiLink_Interactive_Dashboard.zip`.
2. Open the folder in VS Code.
3. Open a terminal in that folder and run:

   ```powershell
   py -3 web_dashboard.py
   ```

4. Open **http://127.0.0.1:<porta_gerada>** in Chrome, Firefox or Edge.
5. Select a scenario (`HOLD approved`, `Lost HOLD_RESPONSE`, `HOLD rejected`, `No operator response`) and choose **Run full scenario** or step through the buttons manually.
6. Stop with Ctrl+C in the terminal.

Alternatively, double-click `run_dashboard.bat` (requires Python 3.10+).

On macOS/Linux: `python3 web_dashboard.py`.

If port 8000 is already in use: `py -3 web_dashboard.py --port 8100` and open `http://127.0.0.1:8100`.

## What is really integrated

The web server creates **one ControllerRouter, three RSUNode instances, and three OBUNode instances** from the existing Phase 9 source files. They listen on randomly allocated **loopback TCP ports** and exchange validated JSON protocol messages using `protocol.py`. The UI calls the local web server's `/api/action`, and the log reports messages captured during actual sends. Train messages are built by `train_sim.build_denm_events` and transmitted over local TCP.

The UI tests:

- **Discover OBUs:** OBU → RSU (CAM mock + BUS_STATUS) → Controller. The third bus is not relevant for the target stop.
- **Train delay:** Train → Controller (DENM mock), Controller → relevant RSUs (TRANSFER_EVENT), then auto-selected HOLD_REQUEST and operator response.
- **Handover:** OBU_1 moves from RSU_1 to RSU_2, without losing its original authorization.
- **Reconfirmation:** HOLD_STATUS_QUERY / HOLD_STATUS_RESPONSE through the new RSU.
- **Release:** Controller → RSU_2 → OBU_1 (RELEASE), with execution response.
- **Worsen train ETA:** After an approved hold, a second DENM forces a new assessment and may cancel the hold.

The `Lost HOLD_RESPONSE` scenario deliberately drops one complete **application message before its TCP send**. This is a simulated fault, not a measured wireless error.

## Standalone HTML preview

`index.html` can also be opened directly **without Python**. In that case the UI clearly displays **VISUAL PREVIEW** and its controls run a simplified JavaScript teaching animation. **That preview does not execute or validate the Python implementation.** Run `web_dashboard.py` to test the actual Phase 9 modules.

## Verification

```powershell
py -3 verify_dashboard.py
py -3 -m unittest discover -s tests -q
```

## Limitations

- No live CP / Carris Metropolitana integration; all train, bus, passenger, ETA, and timetable values are controlled simulation inputs.
- DENM and CAM are **JSON mock messages**, not standardized ETSI ASN.1 encodings or ITS-G5 radio frames.
- The dashboard's Python API binds to `127.0.0.1` only. Do not expose it to a public network.
- A reset creates a fresh group of local demo nodes. The old server threads are daemon threads, so for long sessions with many resets, restart `web_dashboard.py` periodically.
- This is a laboratory decision-support demonstration; it is **not** an authorized real-world bus dispatching tool.

