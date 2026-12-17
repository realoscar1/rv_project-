"""MobiLink Phase 7: virtual bus OBU and simulated operator decision.

TCP/JSON application-level simulation, NOT real ETSI ITS-G5 or ASN.1 CAM.
The OBU first announces itself with simulated CAM + BUS_STATUS via an RSU.
It then listens for a routed HOLD_REQUEST and sends HOLD_RESPONSE through
that RSU. Decisions use an explicit *simulated clock*, not the host clock.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from sim_clock import SimulationClock
from state_store import StateStore

from controller import DEFAULT_SCENARIO, load_controller_config
from protocol import MAX_MESSAGE_BYTES, ProtocolError, decode_message, encode_message, make_message, validate_message


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def send_tcp(host: str, port: int, msg: dict[str, Any]) -> None:
    with socket.create_connection((host, port), timeout=2.0) as sock:
        sock.sendall(encode_message(msg))


@dataclass
class OBUNode:
    config: dict[str, Any]
    controller_id: str
    rsu_id: str
    simulated_now: str
    operator_decision: str = "approve"  # approve | reject | silent
    max_hold_seconds: int = 180
    clock_reader: Callable[[], str] | None = None
    state_store: StateStore | None = None
    sender: Callable[[str, int, dict[str, Any]], None] = send_tcp
    rsu_host: str = "127.0.0.1"
    rsu_port: int = 8771
    authorized_departure: str = field(init=False)
    processed_requests: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    processed_controls: dict[str, tuple[str, dict[str, Any] | None]] = field(default_factory=dict)
    active_request_id: str | None = None
    peer_endpoints: dict[str, tuple[str, int]] = field(default_factory=dict)
    peer_registry: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.operator_decision not in ("approve", "reject", "silent"):
            raise ValueError("operator_decision must be approve, reject or silent")
        if type(self.max_hold_seconds) is not int or self.max_hold_seconds < 0:
            raise ValueError("max_hold_seconds must be a nonnegative integer")
        self.authorized_departure = self.config["departure_time"]
        moment(self._now())
        if self.state_store is not None:
            previous = self.state_store.load()
            if previous is not None:
                if previous.get('obu_id') != self.config['obu_id'] or previous.get('trip_id') != self.config['trip_id']:
                    raise ValueError('Persisted OBU state does not match this vehicle/trip')
                self.authorized_departure = previous['authorized_departure']
                self.active_request_id = previous.get('active_request_id')
                self.processed_requests = previous['processed_requests']
                self.processed_controls = {key: tuple(value) for key, value in previous['processed_controls'].items()}
                # Phase 9: preserve the latest RSU route across restarts.
                self.rsu_id = previous.get('rsu_id', self.rsu_id)
                self.rsu_host = previous.get('rsu_host', self.rsu_host)
                self.rsu_port = previous.get('rsu_port', self.rsu_port)

    def _now(self) -> str:
        return self.clock_reader() if self.clock_reader is not None else self.simulated_now

    def _checkpoint(self, kind: str, message: dict[str, Any]) -> None:
        if self.state_store is not None:
            snapshot = {'version': 1, 'obu_id': self.config['obu_id'],
                        'trip_id': self.config['trip_id'],
                        'authorized_departure': self.authorized_departure,
                        'active_request_id': self.active_request_id,
                        'rsu_id': self.rsu_id, 'rsu_host': self.rsu_host,
                        'rsu_port': self.rsu_port,
                        'processed_requests': self.processed_requests,
                        'processed_controls': {k: list(v) for k, v in self.processed_controls.items()}}
            self.state_store.record(kind, {'message': message}, state=snapshot)

    def status_payload(self):
        return {name: self.config[name] for name in
                ("route_id", "trip_id", "direction_id", "stop_id", "stop_sequence",
                 "next_stop_index", "service_status", "departure_time", "occupancy", "can_hold",
                 "destination_arrival_time", "downstream_impact_passenger_seconds",
                 "predicted_stop_arrival","motion","tracking","track_lane") if name in self.config}

    def send_peer_status(self, peer_id):
        """Send an actual TCP message to another OBU, not via a roadside unit."""
        host, port = self.peer_endpoints[peer_id]
        message = make_message("V2V_STATUS", self.config["obu_id"], self.status_payload(),
                               peer_id, timestamp=self._now())
        send_tcp(host, port, message)
        return message

    def process_peer_status(self, message):
        peer = message["sender_id"]
        if message["receiver_id"] != self.config["obu_id"] or peer not in self.peer_endpoints or peer == self.config["obu_id"]:
            return "WRONG_ENDPOINT", None
        timestamp = moment(message["timestamp"])
        age = (moment(self._now()) - timestamp).total_seconds()
        prior = self.peer_registry.get(peer)
        if not 0 <= age <= 300 or (prior and timestamp <= moment(prior["timestamp"])):
            return "STALE_PEER_STATUS", None
        self.peer_registry[peer] = message
        return "PEER_STATUS_RECEIVED", None

    def announce(self, realtime=False) -> None:
        """Announce on the selected RSU (TCP send is not receiver ACK)."""
        # Use the shared simulated day, not fixed message dates from demo_obu_sender.py.
        earlier = moment(self._now()) - timedelta(seconds=0 if realtime else 100)
        later = moment(self._now()) - timedelta(seconds=0 if realtime else 95)
        cam = make_message(
            "CAM", sender_id=self.config["obu_id"],
            timestamp=earlier.isoformat(),
            payload={name: self.config[name] for name in
                     ("its_station_id", "latitude", "longitude", "speed_mps", "heading_deg","tracking") if name in self.config},
        )
        status = make_message(
            "BUS_STATUS", sender_id=self.config["obu_id"], receiver_id=self.rsu_id,
            timestamp=later.isoformat(),
            payload=self.status_payload() | {"peer_observations": [
                {"obu_id": peer, "message_id": msg["message_id"], "timestamp": msg["timestamp"]}
                for peer, msg in sorted(self.peer_registry.items())
                if 0 <= (moment(self._now()) - moment(msg["timestamp"])).total_seconds() <= 300
            ]},
        )
        for message in (cam, status):
            self.sender(self.rsu_host, self.rsu_port, message)
            print(f"[{self.config['obu_id']}] announced {message['type']} to {self.rsu_id}", flush=True)

    def handover(self, new_rsu_id: str, new_host: str, new_port: int) -> None:
        """Phase 9 simulation: re-announce the same trip through a new RSU.

        Does NOT change the active HOLD, re-authorize departure, or imply
        confirmation at the controller. Query OBU state after registry update.
        """
        if not new_rsu_id or not 1 <= new_port <= 65535:
            raise ValueError('Invalid RSU destination')
        old = (self.rsu_id, self.rsu_host, self.rsu_port)
        self.rsu_id, self.rsu_host, self.rsu_port = new_rsu_id, new_host, new_port
        try:
            self.announce()
        except OSError:
            self.rsu_id, self.rsu_host, self.rsu_port = old
            raise
        self._checkpoint('RSU_HANDOVER_ANNOUNCEMENT_SENT', {
            'from_rsu_id': old[0], 'to_rsu_id': new_rsu_id,
        })

    def local_feasible(self, now, until):
        """Check the local vehicle and its most recent direct V2V observation."""
        if not self.config.get("autonomous"):
            return True
        eta = moment(self.config["predicted_stop_arrival"])
        if eta > until or "BLOCKED" in self.config.get("motion", ""):
            return False
        if self.config["service_status"] == "AT_STOP" and self.config["speed_mps"] != 0:
            return False
        return any(0 <= (now-moment(peer["timestamp"])).total_seconds() <= 6*self.config.get("panel_speed", 1)
                   for peer in self.peer_registry.values())

    def process(self, request: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """Evaluate one HOLD_REQUEST with the simulated clock and return a response.

        The caller forwards any returned HOLD_RESPONSE through its RSU.
        Duplicates return the earlier response and cannot extend the wait.
        """
        validate_message(request)
        if request["type"] == "TRANSFER_EVENT" and request["payload"].get("live_observation"):
            p=request["payload"]
            if request["receiver_id"]!=self.config["obu_id"] or request["sender_id"]!=self.controller_id or request.get("via_rsu_id")!=self.rsu_id or self.config["stop_id"] not in p["target_stop_ids"]:
                return "WRONG_ENDPOINT",None
            if p.get("cancelled"): return "TRAIN_CANCELLED_RECEIVED",None
            readiness=moment(p["eta"])+timedelta(seconds=p["transfer_seconds"])
            departure=moment(self.config["departure_time"])
            wait=(readiness-departure).total_seconds()
            if wait<=0: return "CONNECTION_WITHOUT_HOLD",None
            if wait>self.max_hold_seconds or departure<=moment(self._now()) or not self.config["can_hold"]: return "LOCAL_HOLD_NOT_FEASIBLE",None
            return f"LOCAL_HOLD_FEASIBLE_{int(wait)}s",None
        if request["type"] == "V2V_STATUS":
            return self.process_peer_status(request)
        if request['type'] == 'HOLD_STATUS_QUERY':
            return self.process_status_query(request)
        if request["type"] in ("HOLD_UPDATE", "HOLD_CANCEL", "RELEASE"):
            return self.process_control(request)
        if request["type"] != "HOLD_REQUEST":
            return "UNSUPPORTED_TYPE", None
        data = request["payload"]
        request_id = data["request_id"]
        if request_id in self.processed_requests:
            return "DUPLICATE", None
        if request["sender_id"] != self.controller_id or request["receiver_id"] != self.config["obu_id"]:
            return "WRONG_ENDPOINT", None
        if data["trip_id"] != self.config["trip_id"] or data["stop_id"] != self.config["stop_id"]:
            return "WRONG_TRIP_OR_STOP", None
        if self.config["service_status"] not in ("AT_STOP", "APPROACHING") or not self.config["can_hold"]:
            return "NOT_AVAILABLE", None
        now = moment(self._now())
        scheduled = moment(self.config["departure_time"])
        until = moment(data["hold_until"])
        deadline = moment(data["response_deadline"])
        if (now >= scheduled or now > deadline or deadline > scheduled or
                until <= scheduled or (until - scheduled).total_seconds() > self.max_hold_seconds):
            return "OUTSIDE_HOLD_LIMITS", None
        if moment(request["timestamp"]) > now:
            return "FUTURE_REQUEST", None
        if self.operator_decision == "silent":
            self.processed_requests[request_id] = None
            self._checkpoint("HOLD_NO_RESPONSE", request)
            return "NO_OPERATOR_RESPONSE", None
        accepted = self.operator_decision == "approve" and self.local_feasible(now, until)
        payload = {"request_id": request_id, "trip_id": data["trip_id"],
                   "decision": "APPROVED" if accepted else "REJECTED"}
        if accepted:
            payload["approved_until"] = data["hold_until"]
            self.authorized_departure = data["hold_until"]
            self.active_request_id = request_id
        response = make_message(
            "HOLD_RESPONSE", sender_id=self.config["obu_id"],
            receiver_id=self.controller_id, payload=payload,
            timestamp=self._now(),
        )
        self.processed_requests[request_id] = response
        self._checkpoint("HOLD_DECISION", request)
        return ("APPROVED" if accepted else "REJECTED"), response


    def process_control(self, command: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """Apply a scoped control command; respond only with observed application state.

        A later UPDATE requires fresh authorization and never silently extends a hold.
        CANCEL/RELEASE apply no earlier than the current simulated instant.
        """
        validate_message(command)
        action = command["type"]
        p = command["payload"]
        control_id = p["control_id"]
        if control_id in self.processed_controls:
            return "DUPLICATE", None
        if command["sender_id"] != self.controller_id or command["receiver_id"] != self.config["obu_id"]:
            return "WRONG_ENDPOINT", None
        if p["trip_id"] != self.config["trip_id"] or p["stop_id"] != self.config["stop_id"]:
            return "WRONG_TRIP_OR_STOP", None
        now = moment(self._now())
        if moment(command["timestamp"]) > now:
            return "FUTURE_REQUEST", None
        if self.active_request_id != p["request_id"]:
            decision = "NOT_ACTIVE"
        elif now >= moment(self.authorized_departure):
            decision = "EXPIRED"
            self.active_request_id = None
        elif action == "HOLD_UPDATE":
            new_until = moment(p["hold_until"])
            deadline = moment(p["response_deadline"])
            scheduled = moment(self.config["departure_time"])
            if (now > deadline or deadline >= moment(self.authorized_departure) or
                new_until <= now or new_until <= scheduled or
                (new_until - scheduled).total_seconds() > self.max_hold_seconds):
                decision = "REJECTED"
            elif self.operator_decision == "silent":
                self.processed_controls[control_id] = ("NO_OPERATOR_RESPONSE", None)
                self._checkpoint("CONTROL_NO_RESPONSE", command)
                return "NO_OPERATOR_RESPONSE", None
            elif self.operator_decision == "reject" or not self.local_feasible(now, new_until):
                decision = "REJECTED"
            else:
                self.authorized_departure = p["hold_until"]
                decision = "APPLIED"
        else:
            # Do not claim departure at an instant already in the past.
            effective = max(now, moment(self.config["departure_time"]))
            self.authorized_departure = effective.isoformat()
            self.active_request_id = None
            decision = "APPLIED"
        response_payload = {"request_id": p["request_id"], "control_id": control_id,
                            "trip_id": p["trip_id"], "action": action, "decision": decision}
        if decision == "APPLIED":
            response_payload["effective_departure"] = self.authorized_departure
        response = make_message("HOLD_CONTROL_RESPONSE", sender_id=self.config["obu_id"],
                                receiver_id=self.controller_id, timestamp=self._now(),
                                payload=response_payload)
        self.processed_controls[control_id] = (decision, response)
        self._checkpoint("CONTROL_DECISION", command)
        return decision, response

    def process_status_query(self, query: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """Read-only reconciliation: reports actual simulated OBU state, not an ACK.

        A query cannot create, extend or cancel a hold. It is valid after a lost
        HOLD_RESPONSE and after restarting the OBU with its SQLite snapshot.
        """
        p = query['payload']
        if query['sender_id'] != self.controller_id or query['receiver_id'] != self.config['obu_id']:
            return 'WRONG_ENDPOINT', None
        if p['target_obu_id'] != self.config['obu_id'] or p['trip_id'] != self.config['trip_id'] or p['stop_id'] != self.config['stop_id']:
            return 'WRONG_TRIP_OR_STOP', None
        if moment(query['timestamp']) > moment(self._now()):
            return 'FUTURE_REQUEST', None
        previous = self.processed_requests.get(p['request_id'], 'MISSING')
        data = {'query_id': p['query_id'], 'request_id': p['request_id'],
                'trip_id': p['trip_id']}
        if previous == 'MISSING':
            state = 'UNKNOWN'
        elif previous is None:
            state = 'NO_RESPONSE'
        elif previous['payload']['decision'] == 'REJECTED':
            state = 'REJECTED'
        else:
            # Detect a subsequent acknowledged lifecycle command.
            lifecycle = [item[1] for item in self.processed_controls.values()
                         if item[1] is not None and
                         item[1]['payload']['request_id'] == p['request_id'] and
                         item[1]['payload']['decision'] == 'APPLIED' and
                         item[1]['payload']['action'] in ('HOLD_CANCEL', 'RELEASE')]
            if lifecycle:
                last = max(lifecycle, key=lambda msg: moment(msg['timestamp']))
                state = 'CANCELLED' if last['payload']['action'] == 'HOLD_CANCEL' else 'RELEASED'
            elif self.active_request_id == p['request_id'] and moment(self._now()) < moment(self.authorized_departure):
                state = 'ACTIVE'
                data['approved_at'] = previous['timestamp']
            else:
                state = 'EXPIRED'
            data['effective_departure'] = self.authorized_departure
        data['state'] = state
        report = make_message('HOLD_STATUS_RESPONSE', sender_id=self.config['obu_id'],
                              receiver_id=self.controller_id, timestamp=self._now(), payload=data)
        return state, report


def serve(node: OBUNode, host: str, port: int, max_requests: int = 0, ready=None) -> int:
    """Listen for targeted hold requests and subsequent lifecycle commands."""
    if max_requests < 0:
        raise ValueError("max_requests must be nonnegative")
    handled = 0
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(8)
        server.settimeout(0.5)
        print(f"[{node.config['obu_id']}] listening on {host}:{port}", flush=True)
        if ready:
            ready.set()
        while max_requests == 0 or handled < max_requests:
            try:
                client, _ = server.accept()
            except socket.timeout:
                continue
            with client:
                client.settimeout(5)
                with client.makefile("rb") as stream:
                    line = stream.readline(MAX_MESSAGE_BYTES + 1)
                if not line:
                    continue
                try:
                    message = decode_message(line)
                    outcome, response = node.process(message)
                except ProtocolError as exc:
                    print(f"[OBU] invalid message: {exc}", file=sys.stderr)
                    continue
                print(f"[{node.config['obu_id']}] HOLD {outcome}, departure={node.authorized_departure}", flush=True)
                if response:
                    try:
                        node.sender(node.rsu_host, node.rsu_port, response)
                    except OSError as exc:
                        print(f"[OBU] response delivery failed: {exc}", file=sys.stderr)
                if message["type"] in ("HOLD_REQUEST", "HOLD_UPDATE", "HOLD_CANCEL", "RELEASE", "HOLD_STATUS_QUERY") and outcome not in ("DUPLICATE", "WRONG_ENDPOINT"):
                    handled += 1
    return handled


def main() -> int:
    parser = argparse.ArgumentParser(description="MobiLink Phase 7 bus OBU simulator")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--obu", required=True)
    parser.add_argument("--decision", choices=("approve", "reject", "silent"), default="approve")
    parser.add_argument("--simulated-now", default="2026-11-23T08:14:00+00:00")
    parser.add_argument("--clock-file", type=Path, help="Read shared simulation time from this JSON file")
    parser.add_argument("--state-db", type=Path, help="Persist OBU decisions and snapshots in SQLite")
    parser.add_argument("--max-requests", type=int, default=0)
    args = parser.parse_args()
    try:
        scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
        obu = next((entry for entry in scenario["obus"] if entry["obu_id"] == args.obu), None)
        if obu is None:
            parser.error("OBU not found in scenario")
        cfg = load_controller_config(args.scenario)
        rsu = next((r for r in cfg.rsus if r.rsu_id == obu["rsu_id"]), None)
        if rsu is None:
            parser.error("OBU references unknown RSU")
        clock = SimulationClock(args.clock_file) if args.clock_file else None
        store = StateStore(args.state_db, obu['obu_id']) if args.state_db else None
        node = OBUNode(obu, cfg.controller_id, rsu.rsu_id,
                       args.simulated_now, args.decision,
                       clock_reader=clock.now if clock else None,
                       state_store=store,
                       rsu_host=rsu.host, rsu_port=rsu.port)
        # Listen first. The RSU must already be running before the OBU starts.
        # Discovery can also be triggered separately by demo_obu_sender.py.
        node.announce()
        serve(node, obu.get("listen_host", "127.0.0.1"), obu["listen_port"], args.max_requests)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"OBU error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n[OBU] stopped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
