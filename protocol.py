"""MobiLink message format - Phase 1 (Python 3.10+, no dependencies).

This module defines the application-level JSON messages exchanged by the
train simulator, controller, RSUs and bus OBUs.

IMPORTANT: "DENM" and "CAM" below are JSON *simulation models* of event
notifications and vehicle awareness. They are NOT ETSI-compliant ASN.1 DENM
or CAM packets. Proper ITS message encoding/transport belongs to a later
integration phase and must not be claimed as implemented here.

Transport: one UTF-8 JSON object per line (JSON Lines), e.g. over TCP.
A receiver must read until '\\n', then call decode_message(line).
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 16 * 1024
MESSAGE_TYPES = (
    "DENM",            # Simulated railway-delay event (not standardized railway DENM)
    "TRANSFER_EVENT",  # Controller -> selected RSUs
    "CAM",             # Simulated ETSI awareness information, usually OBU -> RSU
    "V2V_STATUS",      # Direct peer-to-peer OBU status (application-level TCP)
    "BUS_STATUS",      # OBU -> RSU -> controller (application message)
    "HOLD_REQUEST",    # Controller -> RSU -> selected OBU (application message)
    "HOLD_RESPONSE",   # OBU -> RSU -> controller (application message)
    "HOLD_UPDATE",     # Controller -> RSU -> OBU; requires fresh operator approval
    "HOLD_CANCEL",     # Controller -> RSU -> OBU; revoke existing authorization
    "RELEASE",         # Controller -> RSU -> OBU; finish authorized waiting period
    "HOLD_CONTROL_RESPONSE",  # OBU -> RSU -> Controller; applied/rejected confirmation
    "HOLD_STATUS_QUERY",    # Controller -> RSU -> OBU; resolve ambiguous delivery
    "HOLD_STATUS_RESPONSE", # OBU -> RSU -> Controller; report observed local state
)

# Field names and required Python types for each payload.
REQUIRED_PAYLOAD_FIELDS: dict[str, dict[str, type]] = {
    "DENM": {
        "event_id": str,
        "train_trip_id": str,
        "station_id": str,
        "eta": str,
        "delay_seconds": int,
    },
    "TRANSFER_EVENT": {
        "event_id": str,
        "train_trip_id": str,
        "station_id": str,
        "eta": str,
        "transfer_seconds": int,
        "target_stop_ids": list,
    },
    "CAM": {
        "its_station_id": int,
        "latitude": float,
        "longitude": float,
        "speed_mps": float,
        "heading_deg": float,
    },
    "BUS_STATUS": {
        "route_id": str,
        "trip_id": str,
        "direction_id": str,
        "stop_id": str,
        "stop_sequence": list,
        "next_stop_index": int,
        "service_status": str,
        "departure_time": str,
        "occupancy": int,
        "can_hold": bool,
    },
    "HOLD_REQUEST": {
        "request_id": str,
        "event_id": str,
        "target_obu_id": str,
        "trip_id": str,
        "stop_id": str,
        "hold_until": str,
        "response_deadline": str,
        "reason": str,
    },
    "HOLD_RESPONSE": {
        "request_id": str,
        "trip_id": str,
        "decision": str,
    },
    "HOLD_UPDATE": {
        "request_id": str, "control_id": str, "trip_id": str,
        "target_obu_id": str, "stop_id": str,
        "hold_until": str, "response_deadline": str,
    },
    "HOLD_CANCEL": {
        "request_id": str, "control_id": str, "trip_id": str,
        "target_obu_id": str, "stop_id": str, "reason": str,
    },
    "RELEASE": {
        "request_id": str, "control_id": str, "trip_id": str,
        "target_obu_id": str, "stop_id": str, "reason": str,
    },
    "HOLD_CONTROL_RESPONSE": {
        "request_id": str, "control_id": str, "trip_id": str,
        "action": str, "decision": str,
    },
    "HOLD_STATUS_QUERY": {
        "query_id": str, "request_id": str, "target_obu_id": str,
        "trip_id": str, "stop_id": str,
    },
    "HOLD_STATUS_RESPONSE": {
        "query_id": str, "request_id": str, "trip_id": str, "state": str,
    },
}

# Peer status has the same typed transport fields; no HOLD authority.
REQUIRED_PAYLOAD_FIELDS["V2V_STATUS"] = dict(REQUIRED_PAYLOAD_FIELDS["BUS_STATUS"])


class ProtocolError(ValueError):
    """Raised when a MobiLink message is malformed or invalid."""


def _check_aware_datetime(value: str, field: str) -> datetime:
    """Require a complete timestamp with a UTC offset, not an ambiguous HH:MM."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ProtocolError(f"'{field}' must be an ISO 8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ProtocolError(f"'{field}' must include a timezone offset")
    return parsed


def _matches_type(value: Any, expected: type) -> bool:
    if expected is int:
        return type(value) is int  # Reject True / False as integer values.
    if expected is float:
        return type(value) in (int, float)  # JSON numbers are fine for floats.
    if expected is bool:
        return type(value) is bool
    return isinstance(value, expected)


def validate_message(message: dict[str, Any]) -> dict[str, Any]:
    """Validate one message; return it unchanged or raise ProtocolError."""
    if not isinstance(message, dict):
        raise ProtocolError("Message must be a JSON object")
    if type(message.get("version")) is not int or message["version"] != PROTOCOL_VERSION:
        raise ProtocolError(f"Unsupported protocol version (expected {PROTOCOL_VERSION})")

    message_type = message.get("type")
    if message_type not in MESSAGE_TYPES:
        raise ProtocolError(f"Unknown message type: {message_type!r}")

    for field in ("message_id", "sender_id", "timestamp"):
        if not isinstance(message.get(field), str) or not message[field].strip():
            raise ProtocolError(f"'{field}' must be a nonempty string")
    _check_aware_datetime(message["timestamp"], "timestamp")

    receiver_id = message.get("receiver_id")
    if receiver_id is not None and (not isinstance(receiver_id, str) or not receiver_id.strip()):
        raise ProtocolError("'receiver_id' must be a nonempty string or null")
    if message_type == "CAM" and receiver_id is not None:
        raise ProtocolError("CAM is broadcast: 'receiver_id' must be null")
    if message_type != "CAM" and receiver_id is None:
        raise ProtocolError(f"'{message_type}' requires a receiver_id")

    if "via_rsu_id" in message and (
        not isinstance(message["via_rsu_id"], str) or not message["via_rsu_id"].strip()
    ):
        raise ProtocolError("'via_rsu_id' must be a nonempty string")

    payload = message.get("payload")
    if not isinstance(payload, dict):
        raise ProtocolError("'payload' must be an object")

    for field, field_type in REQUIRED_PAYLOAD_FIELDS[message_type].items():
        if field not in payload or not _matches_type(payload[field], field_type):
            raise ProtocolError(f"'{message_type}.payload.{field}' must be {field_type.__name__}")
        if field_type is str and not payload[field].strip():
            raise ProtocolError(f"'{field}' cannot be empty")

    for field in ("eta", "departure_time", "hold_until", "response_deadline", "destination_arrival_time"):
        if field in payload:
            _check_aware_datetime(payload[field], field)

    if message_type in ("DENM", "TRANSFER_EVENT"):
        if "delay_seconds" in payload and payload["delay_seconds"] < 0:
            raise ProtocolError("'delay_seconds' cannot be negative")
        if "transfer_seconds" in payload and payload["transfer_seconds"] < 0:
            raise ProtocolError("'transfer_seconds' cannot be negative")

    if message_type == "TRANSFER_EVENT":
        if not payload["target_stop_ids"] or not all(
            isinstance(stop, str) and stop.strip() for stop in payload["target_stop_ids"]
        ):
            raise ProtocolError("'target_stop_ids' must contain nonempty stop IDs")

    if message_type == "CAM":
        if payload["its_station_id"] < 0:
            raise ProtocolError("'its_station_id' must be >= 0")
        if not -90 <= payload["latitude"] <= 90 or not -180 <= payload["longitude"] <= 180:
            raise ProtocolError("CAM latitude/longitude out of range")
        if not 0 <= payload["heading_deg"] < 360 or payload["speed_mps"] < 0:
            raise ProtocolError("CAM heading/speed out of range")

    if message_type in ("BUS_STATUS", "V2V_STATUS"):
        if "track_lane" in payload and (type(payload["track_lane"]) is not int or payload["track_lane"] not in (1, 2)):
            raise ProtocolError("Invalid track_lane")
        stops = payload["stop_sequence"]
        if not stops or not all(isinstance(stop, str) and stop.strip() for stop in stops):
            raise ProtocolError("'stop_sequence' must contain nonempty stop IDs")
        if payload["stop_id"] not in stops:
            raise ProtocolError("The monitored 'stop_id' must be in 'stop_sequence'")
        if not 0 <= payload["next_stop_index"] <= len(stops):
            raise ProtocolError("Invalid 'next_stop_index'")
        if payload["service_status"] not in ("APPROACHING", "AT_STOP", "DEPARTED", "OUT_OF_SERVICE"):
            raise ProtocolError("Invalid 'service_status'")
        if payload["occupancy"] < 0:
            raise ProtocolError("'occupancy' cannot be negative")
        if "downstream_impact_passenger_seconds" in payload:
            penalty = payload["downstream_impact_passenger_seconds"]
            if type(penalty) is not int or penalty < 0:
                raise ProtocolError("downstream_impact_passenger_seconds must be a nonnegative integer")
        if "predicted_stop_arrival" in payload:
            if _check_aware_datetime(payload["predicted_stop_arrival"], "predicted_stop_arrival") > _check_aware_datetime(payload["departure_time"], "departure_time"):
                raise ProtocolError("Predicted stop arrival cannot follow planned departure")
        if "peer_observations" in payload:
            peers = payload["peer_observations"]
            if message_type != "BUS_STATUS" or not isinstance(peers, list) or len(peers) > 16:
                raise ProtocolError("Invalid peer observations")
            for peer in peers:
                if not isinstance(peer, dict) or not all(isinstance(peer.get(k), str) and peer[k] for k in ("obu_id", "message_id", "timestamp")):
                    raise ProtocolError("Invalid peer observation")
                if peer["obu_id"] == message["sender_id"]:
                    raise ProtocolError("Self observation not allowed")
                _check_aware_datetime(peer["timestamp"], "peer timestamp")
        if "destination_arrival_time" in payload:
            if _check_aware_datetime(payload["destination_arrival_time"], "destination_arrival_time") <= _check_aware_datetime(payload["departure_time"], "departure_time"):
                raise ProtocolError("Destination arrival must follow bus departure")

    if message_type == "HOLD_REQUEST":
        if message["receiver_id"] != payload["target_obu_id"]:
            raise ProtocolError("HOLD_REQUEST receiver_id must match target_obu_id")
        if _check_aware_datetime(payload["response_deadline"], "response_deadline") >= (
            _check_aware_datetime(payload["hold_until"], "hold_until")
        ):
            raise ProtocolError("'response_deadline' must be before 'hold_until'")

    if message_type in ("HOLD_UPDATE", "HOLD_CANCEL", "RELEASE"):
        if message["receiver_id"] != payload["target_obu_id"]:
            raise ProtocolError("Hold control receiver must match target_obu_id")
        if message_type == "HOLD_UPDATE" and (
                _check_aware_datetime(payload["response_deadline"], "response_deadline") >=
                _check_aware_datetime(payload["hold_until"], "hold_until")):
            raise ProtocolError("Update response_deadline must precede hold_until")

    if message_type == "HOLD_STATUS_QUERY":
        if message["receiver_id"] != payload["target_obu_id"]:
            raise ProtocolError("Status query must target the specified OBU")

    if message_type == "HOLD_STATUS_RESPONSE":
        if payload["state"] not in ("ACTIVE", "REJECTED", "NO_RESPONSE", "UNKNOWN",
                                    "EXPIRED", "CANCELLED", "RELEASED"):
            raise ProtocolError("Unknown status-report state")
        if payload["state"] == "ACTIVE":
            if not isinstance(payload.get("approved_at"), str) or not isinstance(payload.get("effective_departure"), str):
                raise ProtocolError("ACTIVE status requires approved_at and effective_departure")
        for name in ("approved_at", "effective_departure"):
            if name in payload:
                if not isinstance(payload[name], str):
                    raise ProtocolError(f"'{name}' must be a string")
                _check_aware_datetime(payload[name], name)

    if message_type == "HOLD_CONTROL_RESPONSE":
        if payload["action"] not in ("HOLD_UPDATE", "HOLD_CANCEL", "RELEASE"):
            raise ProtocolError("Invalid control response action")
        if payload["decision"] not in ("APPLIED", "REJECTED", "NOT_ACTIVE", "EXPIRED"):
            raise ProtocolError("Invalid hold control decision")
        if payload["decision"] == "APPLIED":
            if not isinstance(payload.get("effective_departure"), str):
                raise ProtocolError("Applied response requires effective_departure")
            _check_aware_datetime(payload["effective_departure"], "effective_departure")

    if message_type == "HOLD_RESPONSE":
        if payload["decision"] not in ("APPROVED", "REJECTED"):
            raise ProtocolError("HOLD_RESPONSE decision must be APPROVED or REJECTED")
        if payload["decision"] == "APPROVED":
            if not isinstance(payload.get("approved_until"), str):
                raise ProtocolError("An APPROVED response requires 'approved_until'")
            _check_aware_datetime(payload["approved_until"], "approved_until")

    return message


def make_message(
    message_type: str,
    sender_id: str,
    payload: dict[str, Any],
    receiver_id: str | None = None,
    *,
    timestamp: str | None = None,
    message_id: str | None = None,
) -> dict[str, Any]:
    """Build a validated message using a shared envelope."""
    message = {
        "version": PROTOCOL_VERSION,
        "type": message_type,
        "message_id": message_id or uuid4().hex,
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sender_id": sender_id,
        "receiver_id": receiver_id,
        "payload": deepcopy(payload),
    }
    return validate_message(message)


def encode_message(message: dict[str, Any]) -> bytes:
    """Serialize as one UTF-8 JSON line for TCP or a log file."""
    validate_message(message)
    line = (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(line) > MAX_MESSAGE_BYTES:
        raise ProtocolError("Message is too large")
    return line


def decode_message(line: bytes | str) -> dict[str, Any]:
    """Decode exactly one JSON line and validate its contents."""
    try:
        if isinstance(line, bytes):
            if len(line) > MAX_MESSAGE_BYTES:
                raise ProtocolError("Message is too large")
            line = line.decode("utf-8")
        if not isinstance(line, str):
            raise ProtocolError("Expected bytes or string")
        if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise ProtocolError("Message is too large")
        message = json.loads(line.strip())
    except (ValueError, UnicodeDecodeError) as exc:
        raise ProtocolError("Invalid JSON or UTF-8 message") from exc
    return validate_message(message)


def relay_via_rsu(
    message: dict[str, Any],
    rsu_id: str,
    receiver_id: str | None = None,
) -> dict[str, Any]:
    """For the simulator: preserve origin/ID and record which RSU forwarded it.

    This is routing metadata in the test harness, not ETSI forwarding or
    cryptographic proof that the RSU received the message.
    """
    validate_message(message)
    relayed = deepcopy(message)
    relayed["via_rsu_id"] = rsu_id
    if receiver_id is not None:
        relayed["receiver_id"] = receiver_id
    return validate_message(relayed)


if __name__ == "__main__":
    # One sample of the first arrow in the agreed message-flow diagram.
    train_event = make_message(
        "DENM",
        sender_id="TRAIN_1",
        receiver_id="CONTROLLER",
        timestamp="2026-11-23T08:11:00+00:00",
        payload={
            "event_id": "TRAIN_DELAY_001",
            "train_trip_id": "CP_SIM_001",
            "station_id": "OEIRAS",
            "eta": "2026-11-23T08:14:00+00:00",
            "delay_seconds": 240,
        },
    )
    print("Simulated DENM message (JSON, not ASN.1):")
    print(encode_message(train_event).decode("utf-8"), end="")
    print("Decoded type:", decode_message(encode_message(train_event))["type"])
