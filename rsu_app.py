"""MobiLink Phase 7 — RSU application (local JSON/TCP simulation).

Receives controller TRANSFER_EVENT messages and simulated OBU CAM/BUS_STATUS.
A CAM announces the OBU's own presence; it does NOT carry a train ETA or
constitute a response to a controller command. After registering an OBU's CAM,
the RSU relays its BUS_STATUS to the controller, retaining OBU identity and
message ID and appending via_rsu_id. The controller performs later trip filtering.

This is not an ETSI ASN.1 CAM implementation and provides no cryptographic
identity or radio-range validation. Phase 5 adds targeted application-level
HOLD_REQUEST and HOLD_RESPONSE routing without automatic hold decisions.
"""
from __future__ import annotations

import argparse
import socket
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from controller import DEFAULT_SCENARIO, RSUConfig, load_controller_config
from protocol import (MAX_MESSAGE_BYTES, ProtocolError, decode_message,
                      encode_message, relay_via_rsu, validate_message)


def _time(message: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(message["timestamp"].replace("Z", "+00:00"))


def forward_to_controller(host: str, port: int, message: dict[str, Any], timeout: float = 1.5) -> None:
    """Send one validated JSON line. This does not confirm controller processing."""
    with socket.create_connection((host, port), timeout=timeout) as conn:
        conn.sendall(encode_message(message))


@dataclass
class RSUNode:
    config: RSUConfig
    controller_id: str
    controller_host: str
    controller_port: int
    sender: Callable[[str, int, dict[str, Any]], None] = forward_to_controller
    dry_run: bool = False
    obu_endpoints: dict[str, tuple[str, int]] = field(default_factory=dict)
    obu_sender: Callable[[str, int, dict[str, Any]], None] = forward_to_controller
    pending_holds: dict[str, dict[str, Any]] = field(default_factory=dict)
    approved_holds: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_controls: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_status_queries: dict[str, dict[str, Any]] = field(default_factory=dict)
    cam_registry: dict[str, dict[str, Any]] = field(default_factory=dict)
    bus_registry: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    train_events: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    seen_message_ids: set[str] = field(default_factory=set)
    latest_timestamp: dict[tuple[str, str], datetime] = field(default_factory=dict)

    def process(self, message: dict[str, Any]) -> dict[str, Any]:
        """Process one message, return a result without inventing delivery ACKs."""
        validate_message(message)
        kind = message["type"]
        if kind not in ("TRANSFER_EVENT", "CAM", "BUS_STATUS", "HOLD_REQUEST", "HOLD_RESPONSE",
                        "HOLD_UPDATE", "HOLD_CANCEL", "RELEASE", "HOLD_CONTROL_RESPONSE",
                        "HOLD_STATUS_QUERY", "HOLD_STATUS_RESPONSE"):
            return {"status": "UNSUPPORTED_TYPE", "type": kind}
        if kind in ("TRANSFER_EVENT", "BUS_STATUS") and message["receiver_id"] != self.config.rsu_id:
            return {"status": "WRONG_RECEIVER", "type": kind}
        if kind in ("HOLD_RESPONSE", "HOLD_CONTROL_RESPONSE", "HOLD_STATUS_RESPONSE") and message["receiver_id"] != self.controller_id:
            return {"status": "WRONG_RECEIVER", "type": kind}
        if kind in ("TRANSFER_EVENT", "HOLD_REQUEST", "HOLD_UPDATE", "HOLD_CANCEL", "RELEASE", "HOLD_STATUS_QUERY") and message["sender_id"] != self.controller_id:
            return {"status": "UNEXPECTED_CONTROLLER", "type": kind}
        if message["message_id"] in self.seen_message_ids:
            return {"status": "DUPLICATE", "type": kind}

        key = (kind, message["sender_id"])
        timestamp = _time(message)
        if kind in ("CAM", "BUS_STATUS", "TRANSFER_EVENT") and key in self.latest_timestamp and timestamp <= self.latest_timestamp[key]:
            return {"status": "STALE", "type": kind}

        payload = message["payload"]
        if kind == "TRANSFER_EVENT":
            coverage = set(payload["target_stop_ids"]) & set(self.config.served_stop_ids)
            if payload["station_id"] != self.config.station_id or not coverage:
                return {"status": "NOT_IN_COVERAGE", "type": kind}
            event_key = (payload["train_trip_id"], payload["event_id"])
            self.train_events[event_key] = message
            if payload.get("live_observation"):
                # Deliver the forecast to buses known at this RSU and in coverage.
                latest={}
                for (obu,trip),status in self.bus_registry.items():
                    if obu not in latest or _time(status)>_time(latest[obu]): latest[obu]=status
                for obu,status in latest.items():
                    if status["payload"]["stop_id"] not in coverage or obu not in self.obu_endpoints: continue
                    forwarded=dict(message,receiver_id=obu,via_rsu_id=self.config.rsu_id)
                    try:
                        self.obu_sender(*self.obu_endpoints[obu],forwarded)
                    except OSError as exc:
                        print(f"[{self.config.rsu_id}] forecast relay to {obu} failed: {exc}",flush=True)
            result = {"status": "TRANSFER_STORED", "type": kind,
                      "stops": sorted(coverage), "eta": payload["eta"]}
        elif kind == "CAM":
            # In the local demo the broadcast is delivered to each intended RSU TCP port.
            # Neither GNSS reception distance nor station identity is authenticated.
            self.cam_registry[message["sender_id"]] = message
            result = {"status": "OBU_DISCOVERED", "type": kind,
                      "obu_id": message["sender_id"],
                      "station_id": payload["its_station_id"]}
        elif kind == 'HOLD_STATUS_QUERY':
            target = payload['target_obu_id']
            status = self.bus_registry.get((target, payload['trip_id']))
            endpoint = self.obu_endpoints.get(target)
            if (target not in self.cam_registry or status is None or endpoint is None or
                    status['payload']['stop_id'] != payload['stop_id'] or
                    payload['stop_id'] not in self.config.served_stop_ids):
                return {'status': 'UNKNOWN_OBU', 'type': kind}
            if payload['query_id'] in self.pending_status_queries:
                return {'status': 'DUPLICATE_QUERY', 'type': kind}
            self.pending_status_queries[payload['query_id']] = message
            try:
                self.obu_sender(endpoint[0], endpoint[1], message)
            except OSError as exc:
                # Preserve query: remote acceptance may be ambiguous.
                return {'status': 'OBU_QUERY_SEND_UNCERTAIN', 'type': kind, 'error': str(exc)}
            result = {'status': 'SENT_NOT_ACKNOWLEDGED', 'type': kind,
                      'query_id': payload['query_id']}
        elif kind == 'HOLD_STATUS_RESPONSE':
            original = self.pending_status_queries.get(payload['query_id'])
            if original is None:
                return {'status': 'UNKNOWN_QUERY', 'type': kind}
            op = original['payload']
            if (message['sender_id'] != op['target_obu_id'] or
                    payload['request_id'] != op['request_id'] or payload['trip_id'] != op['trip_id']):
                return {'status': 'STATUS_RESPONSE_MISMATCH', 'type': kind}
            relayed = relay_via_rsu(message, self.config.rsu_id, receiver_id=self.controller_id)
            try:
                self.sender(self.controller_host, self.controller_port, relayed)
            except OSError as exc:
                return {'status': 'FORWARD_FAILED', 'type': kind, 'error': str(exc)}
            self.pending_status_queries.pop(payload['query_id'])
            # Repair the RSU's own routing state after a HOLD_RESPONSE was lost
            # on the RSU -> Controller hop. Only observed OBU status is cached;
            # this is not a cryptographically verified operator authorization.
            original_hold = self.pending_holds.get(payload['request_id'])
            if payload['state'] == 'ACTIVE':
                if original_hold is not None:
                    self.approved_holds[payload['request_id']] = original_hold
                    self.pending_holds.pop(payload['request_id'])
                else:
                    # Phase 9: the vehicle may have moved from another RSU.
                    # Cache only the scoped OBU-reported routing context; do
                    # not invent a prior HOLD_REQUEST or operator authorization.
                    self.approved_holds[payload['request_id']] = {
                        'payload': {
                            'request_id': payload['request_id'],
                            'target_obu_id': op['target_obu_id'],
                            'trip_id': op['trip_id'],
                            'stop_id': op['stop_id'],
                        },
                        'route_source': 'HOLD_STATUS_RESPONSE',
                    }
            elif payload['state'] in ('REJECTED', 'EXPIRED', 'CANCELLED', 'RELEASED'):
                self.pending_holds.pop(payload['request_id'], None)
                if payload['state'] in ('CANCELLED', 'RELEASED', 'EXPIRED'):
                    self.approved_holds.pop(payload['request_id'], None)
            result = {'status': 'SENT_NOT_ACKNOWLEDGED', 'type': kind,
                      'query_id': payload['query_id']}
        elif kind == "HOLD_REQUEST":
            # A request is targeted at exactly one OBU and does not use CAM.
            target = payload["target_obu_id"]
            trip_key = (target, payload["trip_id"])
            status = self.bus_registry.get(trip_key)
            endpoint = self.obu_endpoints.get(target)
            if target not in self.cam_registry or status is None or endpoint is None:
                return {"status": "UNKNOWN_OBU", "type": kind}
            if payload["stop_id"] not in self.config.served_stop_ids or status["payload"]["stop_id"] != payload["stop_id"]:
                return {"status": "WRONG_STOP", "type": kind}
            if status["payload"]["service_status"] in ("DEPARTED", "OUT_OF_SERVICE"):
                return {"status": "BUS_UNAVAILABLE", "type": kind}
            # Keep pending first: the OBU may respond immediately over another TCP connection.
            if payload["request_id"] in self.pending_holds:
                return {"status": "DUPLICATE_REQUEST_ID", "type": kind}
            self.pending_holds[payload["request_id"]] = message
            try:
                self.obu_sender(endpoint[0], endpoint[1], message)
            except OSError as exc:
                self.pending_holds.pop(payload["request_id"], None)
                return {"status": "OBU_SEND_FAILED", "type": kind, "error": str(exc)}
            result = {"status": "SENT_NOT_ACKNOWLEDGED", "type": kind,
                      "obu_id": target, "request_id": payload["request_id"]}
        elif kind in ("HOLD_UPDATE", "HOLD_CANCEL", "RELEASE"):
            original = self.approved_holds.get(payload["request_id"])
            endpoint = self.obu_endpoints.get(payload["target_obu_id"])
            if original is None or endpoint is None:
                return {"status": "NO_APPROVED_HOLD", "type": kind}
            original_p = original["payload"]
            if (payload["target_obu_id"] != original_p["target_obu_id"] or
                payload["trip_id"] != original_p["trip_id"] or
                payload["stop_id"] != original_p["stop_id"]):
                return {"status": "WRONG_HOLD_TARGET", "type": kind}
            if payload["control_id"] in self.pending_controls:
                return {"status": "DUPLICATE_CONTROL", "type": kind}
            self.pending_controls[payload["control_id"]] = message
            try:
                self.obu_sender(endpoint[0], endpoint[1], message)
            except OSError as exc:
                self.pending_controls.pop(payload["control_id"], None)
                return {"status": "OBU_SEND_FAILED", "type": kind, "error": str(exc)}
            result = {"status": "SENT_NOT_ACKNOWLEDGED", "type": kind,
                      "control_id": payload["control_id"]}
        elif kind == "HOLD_CONTROL_RESPONSE":
            original = self.pending_controls.get(payload["control_id"])
            if original is None:
                return {"status": "UNKNOWN_CONTROL", "type": kind}
            op = original["payload"]
            if (message["sender_id"] != op["target_obu_id"] or
                payload["trip_id"] != op["trip_id"] or
                payload["request_id"] != op["request_id"] or
                payload["action"] != original["type"]):
                return {"status": "CONTROL_RESPONSE_MISMATCH", "type": kind}
            relayed = relay_via_rsu(message, self.config.rsu_id, receiver_id=self.controller_id)
            try:
                self.sender(self.controller_host, self.controller_port, relayed)
            except OSError as exc:
                return {"status": "FORWARD_FAILED", "type": kind, "error": str(exc)}
            self.pending_controls.pop(payload["control_id"], None)
            if payload["decision"] == "APPLIED" and payload["action"] in ("HOLD_CANCEL", "RELEASE"):
                self.approved_holds.pop(payload["request_id"], None)
            result = {"status": "SENT_NOT_ACKNOWLEDGED", "type": kind,
                      "control_id": payload["control_id"]}
        elif kind == "HOLD_RESPONSE":
            request_id = payload["request_id"]
            pending = self.pending_holds.get(request_id)
            if pending is None:
                return {"status": "NO_PENDING_REQUEST", "type": kind}
            req = pending["payload"]
            if (message["sender_id"] != req["target_obu_id"] or
                    payload["trip_id"] != req["trip_id"]):
                return {"status": "WRONG_OBU_OR_TRIP", "type": kind}
            if _time(message) > datetime.fromisoformat(req["response_deadline"]):
                return {"status": "RESPONSE_TOO_LATE", "type": kind}
            if payload["decision"] == "APPROVED" and (
                datetime.fromisoformat(payload["approved_until"]) > datetime.fromisoformat(req["hold_until"])):
                return {"status": "EXCESSIVE_APPROVAL", "type": kind}
            relayed = relay_via_rsu(message, self.config.rsu_id, receiver_id=self.controller_id)
            try:
                self.sender(self.controller_host, self.controller_port, relayed)
            except OSError as exc:
                return {"status": "FORWARD_FAILED", "type": kind,
                        "error": str(exc)}
            self.pending_holds.pop(request_id, None)
            if payload["decision"] == "APPROVED":
                self.approved_holds[request_id] = pending
            result = {"status": "SENT_NOT_ACKNOWLEDGED", "type": kind,
                      "obu_id": message["sender_id"], "request_id": request_id}
        else:  # BUS_STATUS
            obu_id = message["sender_id"]
            if obu_id not in self.cam_registry:
                return {"status": "CAM_REQUIRED", "type": kind, "obu_id": obu_id}
            if payload["stop_id"] not in self.config.served_stop_ids:
                return {"status": "STOP_NOT_COVERED", "type": kind, "obu_id": obu_id}
            relayed = relay_via_rsu(message, self.config.rsu_id,
                                     receiver_id=self.controller_id)
            try:
                self.sender(self.controller_host, self.controller_port, relayed)
            except OSError as exc:
                return {"status": "FORWARD_FAILED", "type": kind,
                        "obu_id": obu_id, "error": str(exc)}
            self.bus_registry[(obu_id, payload["trip_id"])] = message
            result = {"status": "SIMULATED_NOT_SENT" if self.dry_run else "SENT_NOT_ACKNOWLEDGED", "type": kind,
                      "obu_id": obu_id, "trip_id": payload["trip_id"],
                      "via_rsu_id": self.config.rsu_id}

        self.seen_message_ids.add(message["message_id"])
        self.latest_timestamp[key] = timestamp
        return result


def serve(node: RSUNode, host: str, port: int, max_messages: int = 0, ready=None, *, confirm_transfers=False) -> int:
    """Start a simple sequential local TCP server; max_messages counts accepted messages."""
    if max_messages < 0:
        raise ValueError("max_messages must be >= 0")
    accepted = 0
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(8)
        server.settimeout(0.5)
        print(f"[{node.config.rsu_id}] Listening on {host}:{port}", flush=True)
        if ready is not None:
            ready.set()
        while max_messages == 0 or accepted < max_messages:
            try:
                client, _ = server.accept()
            except socket.timeout:
                continue
            with client:
                client.settimeout(5)
                with client.makefile("rb") as stream:
                    while max_messages == 0 or accepted < max_messages:
                        try:
                            line = stream.readline(MAX_MESSAGE_BYTES + 1)
                        except OSError as exc:
                            print(f"[{node.config.rsu_id}] Receive error: {exc}", file=sys.stderr)
                            break
                        if not line:
                            break
                        try:
                            message = decode_message(line)
                            outcome = node.process(message)
                        except ProtocolError as exc:
                            print(f"[{node.config.rsu_id}] Invalid message: {exc}", file=sys.stderr)
                            continue
                        print(f"[{node.config.rsu_id}] {message['type']} from "
                              f"{message['sender_id']} -> {outcome['status']}", flush=True)
                        if confirm_transfers and message["type"] == "TRANSFER_EVENT":
                            receipt = f"{node.config.rsu_id} {message['message_id']} {outcome['status']}\n"
                            try:
                                client.sendall(receipt.encode("utf-8"))
                            except OSError as exc:
                                print(f"[{node.config.rsu_id}] Receipt delivery failed: {exc}", file=sys.stderr)
                        if outcome["status"] in ("OBU_DISCOVERED", "TRANSFER_STORED",
                                                 "SENT_NOT_ACKNOWLEDGED", "SIMULATED_NOT_SENT"):
                            accepted += 1
    return accepted


def main() -> int:
    parser = argparse.ArgumentParser(description="MobiLink Phase 5 RSU simulator")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--rsu", required=True, help="RSU_1, RSU_2, or RSU_3")
    parser.add_argument("--max-messages", type=int, default=0,
                        help="Stop after N accepted messages (0: Ctrl+C)")
    parser.add_argument("--no-forward", action="store_true", help="Print BUS_STATUS without TCP forwarding")
    parser.add_argument("--confirm-transfers", action="store_true",
                        help="Return a processing receipt for each controller TRANSFER_EVENT")
    args = parser.parse_args()
    if args.max_messages < 0:
        parser.error("--max-messages must be >= 0")
    try:
        config = load_controller_config(args.scenario)
        matching = [rsu for rsu in config.rsus if rsu.rsu_id == args.rsu]
        if not matching:
            parser.error(f"Unknown RSU ID: {args.rsu}")
        rsu = matching[0]
        if args.no_forward:
            def demo_sender(host: str, port: int, msg: dict[str, Any]) -> None:
                print(f"[{rsu.rsu_id}] DRY RELAY BUS_STATUS "
                      f"{msg['sender_id']} trip={msg['payload']['trip_id']}", flush=True)
            sender = demo_sender
        else:
            sender = forward_to_controller
        import json
        scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
        endpoints = {
            item["obu_id"]: (item.get("listen_host", "127.0.0.1"), item["listen_port"])
            for item in scenario.get("obus", []) if "listen_port" in item
        }
        node = RSUNode(rsu, config.controller_id, config.listen_host,
                       config.listen_port, sender=sender, dry_run=args.no_forward,
                       obu_endpoints=endpoints)
        serve(node, rsu.host, rsu.port, args.max_messages, confirm_transfers=args.confirm_transfers)
    except (OSError, ValueError) as exc:
        print(f"RSU error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(f"\n[{args.rsu}] Stopped by user", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
