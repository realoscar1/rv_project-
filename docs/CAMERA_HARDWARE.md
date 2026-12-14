# Camera and physical vehicle integration

## Camera
Install Pillow from requirements-camera.txt plus the operating-system Tesseract executable. The camera Raspberry Pi also needs rpicam-still (or libcamera-still on older images). Capture a photo with:

    python camera_capture.py --output captures/board.jpg

Crop the ARRIVAL ETA cell for a known service, either manually or with --crop LEFT TOP RIGHT BOTTOM. The supplied photo_to_mobilink.py now distinguishes explicit ARRIVALS and DEPARTURES headings; departures must never be treated as arrivals. Use the camera bridge on a cropped arrival cell:

    python camera_bridge.py captures/eta.jpg --url http://127.0.0.1:8080 --train-id CP_BOARD_20261202_CS_CAS_0845 --observed-at 2026-12-02T08:48:00+00:00

This previews the OCR and validates the selected train and date. Add --send and confirm interactively to publish the observation to the shared panel and TCP network. The timestamp above is an explicit controlled replay of the December 2 timetable snapshot, not today's live observation. For a different date import matching timetable data and update the controlled scenario. Never use a departure or an unknown trip as an arrival.

## Vehicle
The team source is stored under hardware/lab_stack/; the integrated adapter reuses its BOARD pin map and 100 Hz traction PWM. The adapter does not execute the unfinished multicast stack or start the motor from the dashboard. It checks the selected OBU's simulated HOLD state, stops on a network failure or active hold, and stops after every bounded pulse. It requires a separate manually supervised command for any new movement. First run the dry-run test:

    python -m hardware.vehicle_adapter --url http://127.0.0.1:8080 --obu OBU_1

Physical use requires Raspberry Pi OS and a compatible GPIO library/driver, verified wiring, a physical power cutoff, wheels lifted, and explicit local operator confirmation. The maximum test pulse is 1 second and provisional maximum duty is 30%. The code is not an emergency-stop certification; OS scheduling or GPIO faults can prevent timely software stopping. Use physical cutoff and supervision. Full speed calibration, steering, position sensing, physical bus-stop detection, and automated departure are pending.

The dashboard binds to loopback. On the Raspberry Pi, transfer the photo to the PC, run the CLI on the PC, or use an authenticated SSH tunnel to the PC dashboard; do not expose the unauthenticated development HTTP API on a public network. The physical motor adapter uses the same local/tunneled URL.

## C-ITS network
The imported laboratory stack uses UDP multicast (original custom CA/DEN JSON framing). MobiLink's tested network uses its own TCP JSON application protocol. The imported source is kept separately for comparison and further integration. No ETSI radio transmission or multicast interoperability has been demonstrated. The RSUs are all software-only.

## Continuous camera (Raspberry Pi)

`painel_cam.py` is the continuous capture and MJPEG application contributed by the team. Install Picamera2 using the Raspberry Pi OS packages, Pillow and Tesseract. Use `python3 painel_cam.py` for local preview, then configure the four corners manually via the web interface. Automatic corner detection is now included in `alinhar_camera.py`. Run it first; save the corners and stop it before running `painel_cam.py`. With an authenticated SSH tunnel, the preview is reachable on port 8000. Only use `--bind <private-lab-IP>` on a trusted isolated lab network.

The module targets a capture every 5 seconds by default, keeps five RAM photos, and requires at least two distinct frames agreeing on service identity, status and ETA, including the latest frame. `/painel.json` provides consensus results; `eventos.jsonl` records observations and confirmed deliveries. `--truth` is optional and expects the team's separate /api/current schema, not the existing MobiLink timetable endpoint.

Sending is opt-in. Before enabling it, visually confirm the printed train label and the corresponding local timetable ID. For a controlled replay of the current Dec 2 snapshot, use (substitute the actual dashboard port):

    python3 painel_cam.py --send --dashboard-url http://127.0.0.1:8080 --train-id CP_BOARD_20261202_CS_CAS_0845 --trip-train SUBU --replay-observed-at 2026-12-02T08:48:00+00:00

Use the label actually printed on the selected panel (SUBU is the type shown on the integrated V6; the local timetable ID is not a verified CP train number). Scheduled HH:MM and the chosen trip must match. Replay is a laboratory input, not a live timestamp. Without replay, the observation date must match the imported snapshot. Only validated revised arrivals are published via the same HTTP route used by the dashboard; no direct TCP bypass. An explicitly confirmed normal status can clear a delay previously sent by this camera session; cancellations are logged, not treated as an ETA. No physical motor starts from the camera. Real Pi stream, real images, and the alignment module still require laboratory validation.

## Camera setup from Raspberry Pi

The latest board parser from the Pi preserves destination normalization, train number corrections and row recovery; arrival and departure headings must be explicit, and the origin must match the selected trip. The PP script is retained as a diagnostic only (photo/crop/snapshot/watch); its direct TCP send is disabled. Install Pillow and NumPy via Raspberry Pi OS packages or requirements-camera.txt as appropriate; install Tesseract and Picamera2 using OS packages. Use `python3 alinhar_camera.py` first, then `python3 painel_cam.py`. Both default to loopback; tunnel port 8000 via SSH. Do not run both at once. The existing original Pi folder is not modified by GitHub commits. Use a separate deployment directory and retain the original corners/configuration backup.

## Fast OCR update

The latest Pi contribution lowers the target capture interval from 10 to 5 seconds and batches platform and train cell OCR. The integrated version uses Tesseract TSV coordinates to associate words with the correct cell, retains LC platform values and falls back to individual calls if a batch is incomplete or fails. Compare `python3 photo_to_mobilink.py image.jpg --board` with `--board --slow`, or use `painel_cam.py --slow-ocr`. Actual OCR speed and accuracy must be benchmarked on the Raspberry Pi; five seconds is a target, not a guaranteed processing latency. Existing arrival/origin/consensus guards remain in effect.

## External OBUs on two Raspberry Pis

Use an isolated trusted lab LAN. Do not expose the unauthenticated JSON TCP protocol to the Internet. On the PC run:

    python web_dashboard.py --port 8080 --external-obus --open-browser

The PC hosts the three software RSUs and Controller; no virtual OBU replaces either external car. Fixed ports are RSUs 8771–8773 (PC loopback), OBU1 8781 and OBU2 8782. Use SSH local forwarding PC-to-Pi for the OBU listener and reverse forwarding Pi-to-PC for its RSU and HTTP clock. On each Pi launch physical_obu.py with --obu OBU_1 or OBU_2, --bind its private IP and --peer-host the other Pi private IP. Both Pis need mutual LAN connectivity. Their direct peer TCP exchange is independent of RSU forwarding. No motors are energized by physical_obu.py. The main dashboard waits for both relayed peer reports before sending a train event. Example train delay +5 gives OBU1 HOLD +2 in the original reference scenario. Use optional --arrival-min 2/4 and --dwell-min 1 on each OBU and PC --protect-without-alternative to reproduce the manually configured relative ETA example (train arrives +5 from 08:48, so delay +8 from scheduled 08:45). The arrival forecasts are manual replay inputs, not measured position. Restart all processes for a new scenario if their status changes. Network message receipt is not evidence of physical movement or radio standards compliance. The motor adapter remains a separate supervised dry-run/pulse diagnostic; automatic stopping at the correct physical stop and restarting are not implemented. 

## Fast autofocus (Camera Module 3)

`python3 painel_cam.py` defaults to continuous autofocus and requests fast lens movement when supported. This avoids a blocking autofocus cycle before every photo; frame metadata (focus mode, AF state and lens position) is available in the camera page and `/status.json`. The 5 s capture target, fast OCR, corner validation and arrival consensus/publication safeguards remain unchanged. `--af each` restores per-photo autofocus; `--af-speed normal` requests normal speed; `--lens 2.0` overrides AF with manual focus. Fixed-focus modules continue without autofocus controls. The alignment page's one-shot autofocus also requests fast speed and locks only on success. Actual focus speed, sharpness and OCR latency require a physical Pi comparison; do not equate the target interval with measured latency.
