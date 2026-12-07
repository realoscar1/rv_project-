# Integration contract and experiment sequence

The project has one executable source tree. Historical duplicate applications were not migrated: Git preserves the original main history. The original panel V6 is retained separately from its integrated copy.

## Data flow

1. data/shared_oeiras.json → integrated panel V6 → POST /api/rail/delay.
2. rail_bridge.py → validated simulated DENM → TCP Controller → relevant virtual RSUs → OBU → simulated operator response. Inspect /api/rail/network for actual delivery evidence.
3. calibration/medir_velocidade.html → CSV → data/lab_measurements.csv → vehicle_tracking.py → /api/tracking → tracking UI. This uses segment medians and estimates two independent buses. The UI shows each corresponding OBU's TCP HOLD state; estimated motion does **not** drive the timetable decision yet.
4. The next physical integration must define the bus stop, mapping between track time and timetable time, and actual position or motor interface. Do not equate closest virtual RSU with measured radio coverage. Hardware control and virtual handover need a separate validation after the CSV is collected.

## Camera interface (pending team code)

The current manual panel endpoint accepts { "train_id": "CP_BOARD_20261202_CS_CAS_0845", "delay_minutes": 5 }. An OCR adapter can call this endpoint for a validated observation during the controlled lab experiment. Confirm trip ID, station, date, expected arrival and confidence; reject ambiguous readings and repeated events. This is a proposed interface, not implemented OCR or a production API. Keep original panel/OCR source independent.

## Reproducible checks

Run python -m unittest discover -s tests -q, python -m unittest discover -s calibration/tests -q, python check_phase12_tcp.py, and python check_tracking_web.py. The TCP test applies +5 minutes to CP 08:45 and verifies OBU_1 HOLD until 08:53, then cancellation to 08:51. The tracking check verifies two independent buses and RSU geometry with synthetic calibration; physical measurement data is not present.
