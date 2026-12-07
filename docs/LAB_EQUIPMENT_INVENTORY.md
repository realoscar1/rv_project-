# Laboratory equipment inventory — corrected architecture

| Component | Required quantity | Status / verification |
|---|---:|---|
| Model cars with integrated Raspberry Pi | Up to 2 | Reported available; count and model TBD |
| Car battery and charger | One per physical car | Verify charge, model and condition |
| Road panels (60 × 60 cm) | 9 | Confirmed count and nominal size |
| PC / laptop | 1 | Controller, two logical OBUs, three virtual RSUs |
| Raspberry Pi for camera | 1 | Planned; verify camera interface |
| Raspberry Pi for car application | 1 | Planned; may be integrated in car |
| Raspberry Pi for RSUs | **0** | All RSUs software-only |
| microSD cards | One per Pi + spare | Verify image and backup |
| Measuring tape and reference markers | 1 set | START, RSU1, RSU2, RSU3, END |
| Local network | 1 | Verify PC/Pi IP connectivity |
| Wheel encoders / position sensors | As available | Unknown; do not assume installed |
| Camera / phone for measurement evidence | 1 | Optional recording of passage times |
| Printed labels / bus stop sign | Small set | Optional; keep clear of track |

## Geometry

RSU1, RSU2, RSU3 are virtual coordinates on panels 3, 6 and 9. On a straight 5.40 m route, the provisional centres are 1.50, 3.30 and 5.10 m. Confirm actual marks and the bus stop before calibrating. Record at least three completed passes per bus. Hardware motor control, sensor telemetry, and camera/OCR have not been integrated.
