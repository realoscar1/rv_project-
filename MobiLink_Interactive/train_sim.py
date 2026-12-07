"""MobiLink virtual train - Phase 2.

Read scheduled and predicted train arrivals from a JSON scenario and generate
JSON-line DENM *simulation messages* using the existing protocol.py.

DENM in this project is a laboratory representation of a railway delay event.
It is NOT a standards-compliant ETSI DENM encoded in ASN.1.

Usage:
    python train_sim.py
    python train_sim.py --transport tcp --host 127.0.0.1 --port 8765
    python train_sim.py --interval 1.0
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from protocol import encode_message, make_message


DEFAULT_SCENARIO = Path(__file__).resolve().parent / "config" / "scenario_oeiras.json"


def parse_time(value: str, field: str) -> datetime:
    """Read a timezone-aware ISO 8601 datetime."""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a timestamp string")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp in {field}: {value!r}") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError(f"{field} must contain a timezone offset")
    return result


def load_scenario(path: Path) -> dict[str, Any]:
    """Load the shared scenario JSON without changing it."""
    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to load scenario {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("train"), dict):
        raise ValueError("Scenario must be an object with a 'train' object")
    return data


def build_denm_events(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """Create one DENM simulation message for each NEW positive train delay.

    The ETA is the predicted arrival, not proof the train has reached the
    station. Arrival confirmation belongs to another sensing/data source.
    """
    train = scenario["train"]
    for field in ("train_id", "trip_id", "scheduled_arrival", "updates"):
        if field not in train:
            raise ValueError(f"Scenario train is missing: {field}")
    if not isinstance(train["updates"], list):
        raise ValueError("Scenario train.updates must be a list")

    train_id = train["train_id"]
    trip_id = train["trip_id"]
    station_id = scenario.get("station_id")
    controller_id = scenario.get("controller_id", "CONTROLLER")
    event_id = train.get("event_id", f"TRAIN_DELAY_{trip_id}")

    if not all(isinstance(v, str) and v.strip() for v in
               (train_id, trip_id, station_id, controller_id, event_id)):
        raise ValueError("Train, trip, station, controller and event IDs must be nonempty strings")

    scheduled = parse_time(train["scheduled_arrival"], "train.scheduled_arrival")
    events = []
    last_update_time = None
    last_reported_eta = None

    for index, update in enumerate(train["updates"]):
        if not isinstance(update, dict):
            raise ValueError(f"train.updates[{index}] must be an object")
        update_time = parse_time(update.get("timestamp"), f"train.updates[{index}].timestamp")
        eta = parse_time(update.get("eta"), f"train.updates[{index}].eta")
        if last_update_time is not None and update_time <= last_update_time:
            raise ValueError("Train updates must have strictly increasing timestamps")
        if eta < update_time:
            raise ValueError("An ETA cannot precede the timestamp of its update")
        last_update_time = update_time

        delay_seconds = int((eta - scheduled).total_seconds())
        if delay_seconds <= 0 or eta == last_reported_eta:
            continue

        event = make_message(
            "DENM",
            sender_id=train_id,
            receiver_id=controller_id,
            timestamp=update_time.isoformat(timespec="seconds"),
            payload={
                "event_id": event_id,
                "train_trip_id": trip_id,
                "station_id": station_id,
                "eta": eta.isoformat(timespec="seconds"),
                "delay_seconds": delay_seconds,
            },
        )
        events.append(event)
        last_reported_eta = eta

    return events


def transmit(events: list[dict[str, Any]], transport: str,
             host: str, port: int, interval: float) -> None:
    """Send one validated JSON object per line via stdout or TCP."""
    if transport == "stdout":
        for index, event in enumerate(events):
            if index and interval:
                time.sleep(interval)
            sys.stdout.buffer.write(encode_message(event))
            sys.stdout.buffer.flush()
        return

    # Open just one connection and send all events on it.
    with socket.create_connection((host, port), timeout=5) as connection:
        for index, event in enumerate(events):
            if index and interval:
                time.sleep(interval)
            connection.sendall(encode_message(event))
            payload = event["payload"]
            print(f"Sent DENM: {payload['train_trip_id']} | "
                  f"ETA {payload['eta']} | +{payload['delay_seconds']}s",
                  file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="MobiLink simulated railway delay sender")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--transport", choices=("stdout", "tcp"), default="stdout")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=float, default=0.0,
                        help="Seconds to pause between simulated update messages")
    args = parser.parse_args()

    if not 1 <= args.port <= 65535 or args.interval < 0:
        parser.error("--port must be 1..65535 and --interval must be >= 0")
    try:
        scenario = load_scenario(args.scenario)
        events = build_denm_events(scenario)
        if not events:
            print("No positive train delay to report in this scenario.", file=sys.stderr)
            return 0
        transmit(events, args.transport, args.host, args.port, args.interval)
    except (ValueError, OSError) as exc:
        print(f"Train simulator error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
