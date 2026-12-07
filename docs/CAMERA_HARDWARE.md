# Camera and physical vehicle integration

## Camera
Install Pillow from requirements-camera.txt plus the operating-system Tesseract executable. The camera Raspberry Pi also needs rpicam-still (or libcamera-still on older images). Capture a photo with:

    python camera_capture.py --output captures/board.jpg

Crop the ARRIVAL ETA cell for a known service, either manually or with --crop LEFT TOP RIGHT BOTTOM. The supplied photo_to_mobilink.py can read complete DEPARTURES boards for inspection, but those observations must never be treated as arrivals. Use the camera bridge on a cropped arrival cell:

    python camera_bridge.py captures/eta.jpg --url http://127.0.0.1:8080 --train-id CP_BOARD_20261202_CS_CAS_0845 --observed-at 2026-12-02T08:48:00+00:00

This previews the OCR and validates the selected train and date. Add --send and confirm interactively to publish the observation to the shared panel and TCP network. The timestamp above is an explicit controlled replay of the December 2 timetable snapshot, not today's live observation. For a different date import matching timetable data and update the controlled scenario. Never use a departure or an unknown trip as an arrival.

## Vehicle
The team source is stored under hardware/lab_stack/; the integrated adapter reuses its BOARD pin map and 100 Hz traction PWM. The adapter does not execute the unfinished multicast stack or start the motor from the dashboard. It checks the selected OBU's simulated HOLD state, stops on a network failure or active hold, and stops after every bounded pulse. It requires a separate manually supervised command for any new movement. First run the dry-run test:

    python -m hardware.vehicle_adapter --url http://127.0.0.1:8080 --obu OBU_1

Physical use requires Raspberry Pi OS and a compatible GPIO library/driver, verified wiring, a physical power cutoff, wheels lifted, and explicit local operator confirmation. The maximum test pulse is 1 second and provisional maximum duty is 30%. The code is not an emergency-stop certification; OS scheduling or GPIO faults can prevent timely software stopping. Use physical cutoff and supervision. Full speed calibration, steering, position sensing, physical bus-stop detection, and automated departure are pending.

The dashboard binds to loopback. On the Raspberry Pi, transfer the photo to the PC, run the CLI on the PC, or use an authenticated SSH tunnel to the PC dashboard; do not expose the unauthenticated development HTTP API on a public network. The physical motor adapter uses the same local/tunneled URL.

## C-ITS network
The imported laboratory stack uses UDP multicast (original custom CA/DEN JSON framing). MobiLink's tested network uses its own TCP JSON application protocol. The imported source is kept separately for comparison and further integration. No ETSI radio transmission or multicast interoperability has been demonstrated. The RSUs are all software-only.
