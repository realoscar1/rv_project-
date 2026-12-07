"""Phase-4 demonstrator: generate simulated CAM and BUS_STATUS for a configured OBU.

This intentionally is NOT the future interactive obu_app.py (with HOLD handling).
It sends one CAM followed by one BUS_STATUS over TCP to its configured RSU.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
from pathlib import Path

from controller import DEFAULT_SCENARIO, load_controller_config
from protocol import encode_message, make_message


def build_obu_messages(obu: dict, *, rsu_id: str) -> list[dict]:
    timestamp_cam = "2026-11-23T08:12:20+00:00"
    timestamp_bus = "2026-11-23T08:12:25+00:00"
    cam = make_message("CAM", sender_id=obu["obu_id"], timestamp=timestamp_cam,
                       payload={key: obu[key] for key in
                                ("its_station_id", "latitude", "longitude", "speed_mps", "heading_deg")})
    status = make_message("BUS_STATUS", sender_id=obu["obu_id"], receiver_id=rsu_id,
                          timestamp=timestamp_bus,
                          payload={key: obu[key] for key in
                                   ("route_id", "trip_id", "direction_id", "stop_id",
                                    "stop_sequence", "next_stop_index", "service_status",
                                    "departure_time", "occupancy", "can_hold")})
    return [cam, status]


def main() -> int:
    parser = argparse.ArgumentParser(description="Send Phase-4 simulated CAM + BUS_STATUS")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--obu", required=True, help="OBU_1, OBU_2 or OBU_3")
    args = parser.parse_args()
    try:
        with args.scenario.open(encoding="utf-8") as file:
            scenario = json.load(file)
        obu = next((item for item in scenario.get("obus", [])
                    if item["obu_id"] == args.obu), None)
        if obu is None:
            parser.error("Unknown OBU ID")
        rsu = next((item for item in load_controller_config(args.scenario).rsus
                    if item.rsu_id == obu["rsu_id"]), None)
        if rsu is None:
            parser.error("OBU references an unknown RSU")
        messages = build_obu_messages(obu, rsu_id=rsu.rsu_id)
        with socket.create_connection((rsu.host, rsu.port), timeout=4) as connection:
            for msg in messages:
                connection.sendall(encode_message(msg))
                print(f"[{obu['obu_id']}] Sent {msg['type']} -> {rsu.rsu_id}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"OBU demo error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
