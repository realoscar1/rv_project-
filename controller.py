"""MobiLink controller — Phase 7: automatic holds and authorized hold lifecycle.

This phase implements the first part of the agreed message flow:
    train_sim.py --simulated DENM--> controller.py
    controller.py --TRANSFER_EVENT--> selected RSU receivers

A selected RSU must cover a candidate bus boarding stop. The controller now records relayed BUS_STATUS data after the RSU's CAM
awareness step. Phase 6 optionally selects a trip, compares a no-hold alternative,
and sends a bounded HOLD_REQUEST (approval remains with the bus operator).
It does NOT implement ETSI ASN.1 messages. The messages
are project JSON simulation messages (see protocol.py).

Usage:
    python controller.py --dry-run --max-events 2
    python controller.py --max-events 2   # requires RSU demo receivers
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from datetime import timedelta
from uuid import uuid4

from sim_clock import SimulationClock
from state_store import StateStore

from mobilink import DecisionPolicy, assess_connection, parse_time

from protocol import (MAX_MESSAGE_BYTES, ProtocolError, decode_message,
                      encode_message, make_message, validate_message)

DEFAULT_SCENARIO = Path(__file__).resolve().parent / "config" / "scenario_oeiras.json"


@dataclass(frozen=True)
class RSUConfig:
    rsu_id: str
    station_id: str
    host: str
    port: int
    served_stop_ids: tuple[str, ...]


@dataclass(frozen=True)
class ControllerConfig:
    controller_id: str
    station_id: str
    listen_host: str
    listen_port: int
    transfer_seconds: int
    target_stop_ids: tuple[str, ...]
    train_ids: frozenset[str]
    rsus: tuple[RSUConfig, ...]


def _nonempty(value: Any, description: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{description} must be a nonempty string")
    return value


def _stop_ids(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{name} must be a nonempty list")
    return tuple(_nonempty(item, name) for item in value)


def _port(value: Any, name: str) -> int:
    if type(value) is not int or not (1 <= value <= 65535):
        raise ValueError(f"{name} must be a TCP port between 1 and 65535")
    return value


def load_controller_config(path: Path) -> ControllerConfig:
    """Load station/RSU mapping and candidate boarding stops from a scenario."""
    try:
        with path.open("r", encoding="utf-8") as file:
            scenario = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot load scenario {path}: {exc}") from exc
    if not isinstance(scenario, dict):
        raise ValueError("Scenario must be a JSON object")

    controller = scenario.get("controller")
    train = scenario.get("train")
    live = scenario.get("mode") == "live"
    if not isinstance(controller, dict) or (not live and not isinstance(train, dict)):
        raise ValueError("Scenario requires 'controller' and 'train' objects")

    station_id = _nonempty(scenario.get("station_id"), "station_id")
    controller_id = _nonempty(scenario.get("controller_id"), "controller_id")
    train_id = None if live else _nonempty(train.get("train_id"), "train.train_id")
    target_stops = _stop_ids(controller.get("target_stop_ids"), "controller.target_stop_ids")
    transfer_seconds = controller.get("transfer_seconds")
    if type(transfer_seconds) is not int or transfer_seconds < 0:
        raise ValueError("controller.transfer_seconds must be a nonnegative integer")

    rsus = scenario.get("rsus")
    if not isinstance(rsus, list) or not rsus:
        raise ValueError("Scenario requires a nonempty 'rsus' list")
    parsed_rsus: list[RSUConfig] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(rsus):
        if not isinstance(entry, dict):
            raise ValueError(f"rsus[{index}] must be an object")
        rsu_id = _nonempty(entry.get("rsu_id"), f"rsus[{index}].rsu_id")
        if rsu_id in seen_ids:
            raise ValueError(f"Duplicate RSU ID {rsu_id}")
        seen_ids.add(rsu_id)
        parsed_rsus.append(RSUConfig(
            rsu_id=rsu_id,
            station_id=_nonempty(entry.get("station_id"), f"rsus[{index}].station_id"),
            host=_nonempty(entry.get("host"), f"rsus[{index}].host"),
            port=_port(entry.get("port"), f"rsus[{index}].port"),
            served_stop_ids=_stop_ids(entry.get("served_stop_ids"), f"rsus[{index}].served_stop_ids"),
        ))

    return ControllerConfig(
        controller_id=controller_id,
        station_id=station_id,
        listen_host=_nonempty(controller.get("listen_host"), "controller.listen_host"),
        listen_port=_port(controller.get("listen_port"), "controller.listen_port"),
        transfer_seconds=transfer_seconds,
        target_stop_ids=target_stops,
        train_ids=frozenset() if live else frozenset((train_id,)),
        rsus=tuple(parsed_rsus),
    )


def load_decision_policy(path: Path) -> DecisionPolicy:
    """Load Phase 6 scenario assumptions (not operator-approved parameters)."""
    scenario = json.loads(path.read_text(encoding="utf-8"))
    controller = scenario["controller"]
    return DecisionPolicy(
        transfer_seconds=controller["transfer_seconds"],
        buffer_seconds=controller.get("buffer_seconds", 0),
        max_hold_seconds=min(180, controller.get("max_hold_seconds", 180)),
        transferring_passengers=controller.get("transferring_passengers", 10),
        min_net_benefit_seconds=controller.get("min_net_benefit_seconds", 1),
        max_status_age_seconds=controller.get("max_status_age_seconds", 300),
        minimum_response_seconds=controller.get("minimum_response_seconds", 10),
    )


def send_to_rsu(rsu: RSUConfig, event: dict[str, Any], timeout: float = 1.5) -> None:
    """Send one validated TRANSFER_EVENT over a local TCP connection."""
    with socket.create_connection((rsu.host, rsu.port), timeout=timeout) as connection:
        connection.sendall(encode_message(event))
    # Successful sendall does NOT prove the RSU processed or accepted the event.


class ControllerRouter:
    """Deduplicate DENM updates and route each accepted update to covered RSUs."""

    def __init__(self, config: ControllerConfig, *,
                 sender: Callable[[RSUConfig, dict[str, Any]], None] = send_to_rsu,
                 auto_hold: bool = False,
                 decision_policy: DecisionPolicy | None = None,
                 simulated_now: str | None = None,
                 clock_reader: Callable[[], str] | None = None,
                 state_store: StateStore | None = None):
        self.config = config
        self.sender = sender
        self.latest_updates: dict[tuple[str, str, str], datetime] = {}
        self.seen_ids: set[str] = set()
        self.bus_registry: dict[tuple[str, str], dict[str, Any]] = {}
        self.bus_timestamps: dict[tuple[str, str], datetime] = {}
        self.train_events: dict[str, dict[str, Any]] = {}
        self.pending_holds: dict[str, dict[str, Any]] = {}
        self.hold_responses: dict[str, dict[str, Any]] = {}
        self.hold_expired: set[str] = set()
        self.active_holds: dict[str, dict[str, Any]] = {}
        self.pending_controls: dict[str, dict[str, Any]] = {}
        self.control_responses: dict[str, dict[str, Any]] = {}
        self.control_history: list[dict[str, Any]] = []
        self.auto_hold = auto_hold
        self.live_arrivals = False
        self.live_ready = lambda: True
        self.decision_policy = decision_policy
        self.simulated_now = simulated_now
        self.clock_reader = clock_reader
        self.state_store = state_store
        # A confirmed hold remains valid on the OBU during roaming, but the
        # controller must query that OBU through its new RSU before any update.
        self.route_revalidation_required: set[str] = set()
        self.pending_queries: dict[str, dict[str, Any]] = {}
        self.status_reports: dict[str, dict[str, Any]] = {}
        self.auto_requested_trips: set[tuple[str, str]] = set()
        self.auto_history: list[dict[str, Any]] = []
        if self.auto_hold:
            if not (self.simulated_now or self.clock_reader) or self.decision_policy is None:
                raise ValueError("Automatic hold requires a decision policy and a simulated timestamp")
            parse_time(self._now())
        if self.state_store is not None:
            previous = self.state_store.load()
            if previous is not None:
                self._restore(previous)

    def _now(self) -> str:
        return self.clock_reader() if self.clock_reader else self.simulated_now

    def _snapshot(self) -> dict[str, Any]:
        return {
            'version': 1, 'controller_id': self.config.controller_id,
            'station_id': self.config.station_id,
            'latest_updates': [[*key, value.isoformat()] for key, value in self.latest_updates.items()],
            'seen_ids': sorted(self.seen_ids),
            'bus_registry': [msg for msg in self.bus_registry.values()],
            'train_events': self.train_events,
            'pending_holds': self.pending_holds, 'hold_responses': self.hold_responses,
            'hold_expired': sorted(self.hold_expired),
            'active_holds': self.active_holds,
            'pending_controls': self.pending_controls,
            'control_responses': self.control_responses,
            'control_history': self.control_history,
            'auto_requested_trips': [list(k) for k in sorted(self.auto_requested_trips)],
            'auto_history': self.auto_history,
            'route_revalidation_required': sorted(self.route_revalidation_required),
            'pending_queries': self.pending_queries,
            'status_reports': self.status_reports,
        }

    def _restore(self, data: dict[str, Any]) -> None:
        if (data.get('version') != 1 or data.get('controller_id') != self.config.controller_id or
                data.get('station_id') != self.config.station_id):
            raise ValueError('Saved controller state does not match the configured station')
        self.latest_updates = {(r[0], r[1], r[2]): parse_time(r[3])
                               for r in data['latest_updates']}
        self.seen_ids = set(data['seen_ids'])
        self.bus_registry = {(m['sender_id'], m['payload']['trip_id']): m
                             for m in data['bus_registry']}
        self.bus_timestamps = {key: parse_time(msg['timestamp'])
                               for key, msg in self.bus_registry.items()}
        self.train_events = data['train_events']
        self.pending_holds = data['pending_holds']
        self.hold_responses = data['hold_responses']
        self.hold_expired = set(data['hold_expired'])
        self.active_holds = data['active_holds']
        self.pending_controls = data['pending_controls']
        self.control_responses = data['control_responses']
        self.control_history = data['control_history']
        self.auto_requested_trips = {tuple(k) for k in data['auto_requested_trips']}
        self.auto_history = data['auto_history']
        self.route_revalidation_required = set(data.get('route_revalidation_required', []))
        self.pending_queries = data.get('pending_queries', {})
        self.status_reports = data.get('status_reports', {})

    def _checkpoint(self, kind: str, detail: dict[str, Any]) -> None:
        if self.state_store is not None:
            self.state_store.record(kind, detail, state=self._snapshot())

    def try_automatic_hold(self) -> dict[str, Any]:
        """Evaluate known train and bus states; request at most one beneficial hold.

        Called again whenever an ETA or BUS_STATUS changes. No request is sent
        until a no-hold alternative exists; the lack of a known alternative
        is never interpreted as infinite passenger waiting time.
        """
        if not self.auto_hold:
            return {"status": "AUTO_DISABLED"}
        if not self.train_events:
            return {"status": "NO_TRAIN_EVENT"}
        if self.live_arrivals:
            if not self.live_ready(): return {"status":"WAITING_FOR_TWO_EXTERNAL_OBUS"}
            now = parse_time(self._now())
            self.expire_pending(self._now())
            for hold in self.active_holds.values():
                if hold["state"] == "ACTIVE" and parse_time(hold["hold_until"]) <= now:
                    hold["state"] = "EXPIRED"
            fresh = [m for m in self.train_events.values() if not m["payload"].get("cancelled",False) and 0 <= (now-parse_time(m["timestamp"])).total_seconds() <= self.decision_policy.max_status_age_seconds and parse_time(m["payload"]["eta"]) + timedelta(seconds=self.decision_policy.transfer_seconds) > now]
            result = {"status":"NO_FRESH_TRAIN_EVENT"}
            for event in sorted(fresh,key=lambda m:parse_time(m["payload"]["eta"])):
                result = self._automatic_hold_for(event)
                if result["status"] == "AUTO_HOLD_SENT": break
            return result
        # Select latest event update instead of relying on dict insertion order.
        latest = max(self.train_events.values(), key=lambda msg: parse_time(msg["timestamp"]))
        return self._automatic_hold_for(latest)

    def _automatic_hold_for(self, latest):
        now = parse_time(self._now())
        if parse_time(latest["timestamp"]) > now or (
            now - parse_time(latest["timestamp"])
        ).total_seconds() > self.decision_policy.max_status_age_seconds:
            result = {"status": "STALE_TRAIN_INFORMATION"}
            self.auto_history.append(result)
            return result
        decision = assess_connection(
            latest, list(self.bus_registry.values()), self.decision_policy,
            now=self._now(), target_stop_ids=self.config.target_stop_ids,
        )
        result = dict(decision)
        if decision["status"] == "HOLD_CANDIDATE":
            chosen = decision["selected"]
            key = (chosen["obu_id"], chosen["trip_id"])
            outstanding = any((h['payload']['target_obu_id'], h['payload']['trip_id']) == key
                              for h in self.pending_holds.values())
            confirmed = any((h['obu_id'], h['trip_id']) == key and h['state'] == 'ACTIVE'
                            for h in self.active_holds.values())
            if key in self.auto_requested_trips or outstanding or confirmed:
                result["status"] = "ALREADY_REQUESTED"
            else:
                deadline = (parse_time(chosen["departure_time"]) - timedelta(seconds=1)).isoformat()
                send_result = self.issue_manual_hold(
                    obu_id=chosen["obu_id"], trip_id=chosen["trip_id"],
                    event_id=latest["payload"]["event_id"],
                    hold_until=chosen["hold_until"], response_deadline=deadline,
                    timestamp=self._now(),
                    request_id=f"auto-{uuid4().hex[:12]}",
                )
                result["dispatch"] = send_result
                result["status"] = "AUTO_HOLD_SENT" if send_result["status"] == "SENT_NOT_ACKNOWLEDGED" else "AUTO_HOLD_NOT_SENT"
                if result["status"] == "AUTO_HOLD_SENT":
                    self.auto_requested_trips.add(key)
        self.auto_history.append(result)
        return result

    def expire_pending(self, simulated_now: str) -> list[str]:
        """Mark unanswered HOLD requests expired after their simulated deadline."""
        now = datetime.fromisoformat(simulated_now.replace("Z", "+00:00"))
        expired = [rid for rid, request in self.pending_holds.items()
                   if now > datetime.fromisoformat(request["payload"]["response_deadline"])]
        for rid in expired:
            self.pending_holds.pop(rid, None)
            self.hold_expired.add(rid)
        if expired:
            self._checkpoint("HOLD_EXPIRED", {"request_ids": expired})
        return expired

    def issue_manual_hold(self, *, obu_id: str, trip_id: str, event_id: str,
                          hold_until: str, response_deadline: str,
                          timestamp: str, request_id: str) -> dict[str, Any]:
        """Route a targeted bounded HOLD_REQUEST to the trip's serving RSU.

        The automatic selection logic calls this after evaluating estimated net
        benefit. The OBU and operator remain responsible for authorization.
        """
        if event_id not in self.train_events:
            return {"status": "UNKNOWN_TRAIN_EVENT"}
        status = self.bus_registry.get((obu_id, trip_id))
        if status is None:
            return {"status": "UNKNOWN_BUS_TRIP"}
        bus = status["payload"]
        if (bus["stop_id"] not in self.config.target_stop_ids or
            "IST_TAGUSPARK" not in bus["stop_sequence"] or
            bus["stop_sequence"].index(bus["stop_id"]) >= bus["stop_sequence"].index("IST_TAGUSPARK") or
            bus["next_stop_index"] > bus["stop_sequence"].index(bus["stop_id"]) or
            bus["service_status"] in ("DEPARTED", "OUT_OF_SERVICE") or
            not bus["can_hold"]):
            return {"status": "NOT_ELIGIBLE"}
        when = datetime.fromisoformat(timestamp)
        departure = datetime.fromisoformat(bus["departure_time"])
        deadline = datetime.fromisoformat(response_deadline)
        until = datetime.fromisoformat(hold_until)
        if (when >= departure or deadline > departure or deadline < when or
            until <= departure or (until - departure).total_seconds() > 180):
            return {"status": "INVALID_HOLD_WINDOW"}
        via = status.get("via_rsu_id")
        rsu = next((r for r in self.config.rsus if r.rsu_id == via
                    and bus["stop_id"] in r.served_stop_ids), None)
        if rsu is None:
            return {"status": "NO_DELIVERY_RSU"}
        if request_id in self.pending_holds or request_id in self.hold_responses:
            return {"status": "DUPLICATE_REQUEST"}
        request = make_message(
            "HOLD_REQUEST", sender_id=self.config.controller_id,
            receiver_id=obu_id, timestamp=timestamp,
            payload={"request_id": request_id, "event_id": event_id,
                     "target_obu_id": obu_id, "trip_id": trip_id,
                     "stop_id": bus["stop_id"], "hold_until": hold_until,
                     "response_deadline": response_deadline,
                     "reason": "OCR_TRAIN_CONNECTION_AT_RISK" if self.live_arrivals else "SIMULATED_TRAIN_CONNECTION_AT_RISK"})
        self.pending_holds[request_id] = request
        self._checkpoint("HOLD_PENDING_BEFORE_SEND", {"request": request})
        try:
            self.sender(rsu, request)
        except OSError as exc:
            self.pending_holds.pop(request_id, None)
            self._checkpoint("HOLD_SEND_FAILED", {"request_id": request_id, "error": str(exc)})
            return {"status": "SEND_FAILED", "error": str(exc)}
        return {"status": "SENT_NOT_ACKNOWLEDGED", "rsu_id": rsu.rsu_id,
                "request_id": request_id}

    def process_hold_response(self, message: dict[str, Any]) -> dict[str, Any]:
        """Record operator response only for a matching pending hold request."""
        if message["receiver_id"] != self.config.controller_id:
            return {"status": "WRONG_RECEIVER", "forwarded_to": [], "failed_to": []}
        payload = message["payload"]
        original = self.pending_holds.get(payload["request_id"])
        if original is None:
            return {"status": "UNKNOWN_REQUEST", "forwarded_to": [], "failed_to": []}
        request = original["payload"]
        status = self.bus_registry.get((request["target_obu_id"], request["trip_id"]))
        if (status is None or message.get("via_rsu_id") != status.get("via_rsu_id") or
            message["sender_id"] != request["target_obu_id"] or
            payload["trip_id"] != request["trip_id"]):
            return {"status": "RESPONSE_MISMATCH", "forwarded_to": [], "failed_to": []}
        when = datetime.fromisoformat(message["timestamp"])
        if when > datetime.fromisoformat(request["response_deadline"]):
            return {"status": "RESPONSE_TOO_LATE", "forwarded_to": [], "failed_to": []}
        if payload["decision"] == "APPROVED" and datetime.fromisoformat(payload["approved_until"]) > datetime.fromisoformat(request["hold_until"]):
            return {"status": "INVALID_APPROVAL", "forwarded_to": [], "failed_to": []}
        self.pending_holds.pop(payload["request_id"])
        self.hold_responses[payload["request_id"]] = message
        if payload["decision"] == "APPROVED":
            self.active_holds[payload["request_id"]] = {
                "request_id": payload["request_id"],
                "obu_id": request["target_obu_id"], "trip_id": request["trip_id"],
                "stop_id": request["stop_id"], "event_id": request["event_id"],
                "hold_until": payload["approved_until"],
                "via_rsu_id": status.get("via_rsu_id"), "state": "ACTIVE",
            }
        self.seen_ids.add(message["message_id"])
        return {"status": "HOLD_APPROVED" if payload["decision"] == "APPROVED" else "HOLD_REJECTED",
                "request_id": payload["request_id"], "forwarded_to": [], "failed_to": []}


    def issue_hold_control(self, request_id: str, action: str, *, timestamp: str,
                           hold_until: str | None = None, reason: str = "UPDATED_TRAIN_ETA",
                           control_id: str | None = None) -> dict[str, Any]:
        """Send one targeted lifecycle command; sent != applied.

        CANCEL/RELEASE revoke the currently approved wait once acknowledged.
        UPDATE proposes another departure time, requiring the bus operator to
        approve it before the *previous* authorized departure.
        """
        if action not in ("HOLD_UPDATE", "HOLD_CANCEL", "RELEASE"):
            return {"status": "UNKNOWN_ACTION"}
        active = self.active_holds.get(request_id)
        if active is None or active["state"] != "ACTIVE":
            return {"status": "NO_ACTIVE_HOLD"}
        if request_id in self.route_revalidation_required:
            return {"status": "ROUTE_RECONFIRMATION_REQUIRED"}
        if any(c["payload"]["request_id"] == request_id for c in self.pending_controls.values()):
            return {"status": "CONTROL_IN_FLIGHT"}
        now = parse_time(timestamp)
        evidence = self.hold_responses[request_id]
        if not (evidence['type'] == 'HOLD_RESPONSE' and evidence['payload']['decision'] == 'APPROVED' or
                evidence['type'] == 'HOLD_STATUS_RESPONSE' and evidence['payload']['state'] == 'ACTIVE'):
            return {"status": "NO_ACTIVE_HOLD"}
        old_until = parse_time(active["hold_until"])
        if now >= old_until:
            return {"status": "HOLD_ALREADY_FINISHED"}
        bus_msg = self.bus_registry.get((active["obu_id"], active["trip_id"]))
        if not bus_msg:
            return {"status": "UNKNOWN_BUS_TRIP"}
        bus = bus_msg["payload"]
        rsu = next((r for r in self.config.rsus if r.rsu_id == active["via_rsu_id"] and
                    active["stop_id"] in r.served_stop_ids), None)
        if rsu is None:
            return {"status": "NO_DELIVERY_RSU"}
        data = {"request_id": request_id, "control_id": control_id or f"ctrl-{uuid4().hex[:12]}",
                "trip_id": active["trip_id"], "stop_id": active["stop_id"],
                "target_obu_id": active["obu_id"]}
        if data["control_id"] in self.pending_controls or data["control_id"] in self.control_responses:
            return {"status": "DUPLICATE_CONTROL_ID"}
        if action == "HOLD_UPDATE":
            if hold_until is None:
                return {"status": "MISSING_UPDATED_TIME"}
            target = parse_time(hold_until)
            schedule = parse_time(bus["departure_time"])
            policy_cap = self.decision_policy.max_hold_seconds if self.decision_policy else 180
            if target <= now or target <= schedule or (target - schedule).total_seconds() > policy_cap:
                return {"status": "INVALID_HOLD_WINDOW"}
            # Approval must arrive while the existing authorization is still valid.
            deadline = min(old_until - timedelta(seconds=1), target - timedelta(seconds=1))
            if deadline <= now:
                return {"status": "NO_TIME_FOR_AUTHORIZATION"}
            data.update({"hold_until": target.isoformat(), "response_deadline": deadline.isoformat()})
        else:
            data["reason"] = reason
        command = make_message(action, sender_id=self.config.controller_id,
                               receiver_id=active["obu_id"], payload=data,
                               timestamp=timestamp)
        self.pending_controls[data["control_id"]] = command
        self._checkpoint("CONTROL_PENDING_BEFORE_SEND", {"command": command})
        try:
            self.sender(rsu, command)
        except OSError as exc:
            self.pending_controls.pop(data["control_id"], None)
            self._checkpoint("CONTROL_SEND_FAILED", {"control_id": data["control_id"], "error": str(exc)})
            return {"status": "SEND_FAILED", "error": str(exc)}
        return {"status": "SENT_NOT_ACKNOWLEDGED", "action": action,
                "request_id": request_id, "control_id": data["control_id"]}

    def process_hold_control_response(self, message: dict[str, Any]) -> dict[str, Any]:
        if message["receiver_id"] != self.config.controller_id:
            return {"status": "WRONG_RECEIVER", "forwarded_to": [], "failed_to": []}
        p = message["payload"]
        original = self.pending_controls.get(p["control_id"])
        if original is None:
            return {"status": "UNKNOWN_CONTROL", "forwarded_to": [], "failed_to": []}
        req = original["payload"]
        active = self.active_holds.get(req["request_id"])
        if (active is None or message["sender_id"] != req["target_obu_id"] or
            message.get("via_rsu_id") != active["via_rsu_id"] or
            p["request_id"] != req["request_id"] or p["trip_id"] != req["trip_id"] or
            p["action"] != original["type"]):
            return {"status": "CONTROL_RESPONSE_MISMATCH", "forwarded_to": [], "failed_to": []}
        when = parse_time(message["timestamp"])
        if (when < parse_time(original["timestamp"]) or
            when >= parse_time(active["hold_until"])):
            return {"status": "CONTROL_RESPONSE_OUT_OF_TIME", "forwarded_to": [], "failed_to": []}
        if original["type"] == "HOLD_UPDATE" and when > parse_time(req["response_deadline"]):
            return {"status": "UPDATE_APPROVAL_TOO_LATE", "forwarded_to": [], "failed_to": []}
        if p["decision"] == "APPLIED":
            actual = parse_time(p["effective_departure"])
            if original["type"] == "HOLD_UPDATE" and actual != parse_time(req["hold_until"]):
                return {"status": "UNEXPECTED_UPDATED_DEPARTURE", "forwarded_to": [], "failed_to": []}
            if original["type"] in ("HOLD_CANCEL", "RELEASE") and actual < when:
                return {"status": "RETROACTIVE_RELEASE", "forwarded_to": [], "failed_to": []}
            if original["type"] in ("HOLD_CANCEL", "RELEASE"):
                active["state"] = "CANCELLED" if original["type"] == "HOLD_CANCEL" else "RELEASED"
                if self.live_arrivals:
                    self.auto_requested_trips.discard((active["obu_id"],active["trip_id"]))
            active["hold_until"] = actual.isoformat()
        self.pending_controls.pop(p["control_id"])
        self.control_responses[p["control_id"]] = message
        self.seen_ids.add(message["message_id"])
        result = {"status": f"{p['action']}_{p['decision']}", "control_id": p["control_id"],
                  "request_id": p["request_id"], "forwarded_to": [], "failed_to": []}
        self.control_history.append(result)
        return result

    def reassess_authorized_holds(self, latest_train: dict[str, Any]) -> list[dict[str, Any]]:
        """Re-check already approved holds whenever the train ETA changes.

        Do not replace an accepted hold with a longer one without new operator
        approval. A train whose new arrival misses the accepted window triggers
        cancellation. A smaller change can be proposed as an UPDATE when the
        expected net benefit remains positive.
        """
        if not self.auto_hold or not self.decision_policy:
            return []
        now = parse_time(self._now())
        ready = parse_time(latest_train["payload"]["eta"]) + timedelta(
            seconds=self.decision_policy.transfer_seconds + self.decision_policy.buffer_seconds)
        outcomes = []
        for rid, active in list(self.active_holds.items()):
            if active["state"] != "ACTIVE" or active["event_id"] != latest_train["payload"]["event_id"]:
                continue
            if self.live_arrivals and latest_train["payload"].get("cancelled"):
                outcomes.append({"request_id":rid, **self.issue_hold_control(rid,"HOLD_CANCEL",timestamp=self._now(),reason="TRAIN_CANCELLED")})
                continue
            old = parse_time(active["hold_until"])
            if now >= old:
                active["state"] = "EXPIRED"
                outcomes.append({"request_id": rid, "status": "HOLD_ALREADY_FINISHED"})
                continue
            if self.live_arrivals:
                report=self.bus_registry.get((active["obu_id"],active["trip_id"]))
                if ready == old or (report and now >= parse_time(report["payload"]["departure_time"]) and ready >= now and ready <= old):
                    outcomes.append({"request_id":rid,"status":"UNCHANGED"})
                    continue
            decision = assess_connection(latest_train, list(self.bus_registry.values()),
                                         self.decision_policy, now=self._now(),
                                         target_stop_ids=self.config.target_stop_ids)
            new_target = decision.get("selected", {})
            still_worthwhile = (decision["status"] == "HOLD_CANDIDATE" and
                                 new_target.get("obu_id") == active["obu_id"] and
                                 new_target.get("trip_id") == active["trip_id"])
            if not still_worthwhile:
                result = self.issue_hold_control(rid, "HOLD_CANCEL", timestamp=self._now(),
                                                 reason="NO_LONGER_BENEFICIAL")
            elif abs((ready - old).total_seconds()) >= 1:
                result = self.issue_hold_control(rid, "HOLD_UPDATE", timestamp=self._now(),
                                                 hold_until=ready.isoformat())
            else:
                result = {"status": "UNCHANGED"}
            outcomes.append({"request_id": rid, **result})
        return outcomes

    def issue_hold_status_query(self, request_id: str, *, timestamp: str,
                                query_id: str | None = None) -> dict[str, Any]:
        """Read-only state check after a lost or uncertain response."""
        original = self.pending_holds.get(request_id)
        active = self.active_holds.get(request_id)
        if original is None and active is None:
            return {'status': 'UNKNOWN_HOLD'}
        if original is not None:
            p = original['payload']
            obu_id, trip_id, stop_id = p['target_obu_id'], p['trip_id'], p['stop_id']
        else:
            obu_id, trip_id, stop_id = active['obu_id'], active['trip_id'], active['stop_id']
        registered = self.bus_registry.get((obu_id, trip_id))
        if registered is None:
            return {'status': 'NO_BUS_REGISTRY'}
        via = registered.get('via_rsu_id')
        rsu = next((r for r in self.config.rsus if r.rsu_id == via
                    and stop_id in r.served_stop_ids), None)
        if rsu is None:
            return {'status': 'NO_DELIVERY_RSU'}
        qid = query_id or f'query-{uuid4().hex[:12]}'
        if qid in self.pending_queries or qid in self.status_reports:
            return {'status': 'DUPLICATE_QUERY_ID'}
        query = make_message('HOLD_STATUS_QUERY', sender_id=self.config.controller_id,
                             receiver_id=obu_id, timestamp=timestamp,
                             payload={'query_id': qid, 'request_id': request_id,
                                      'target_obu_id': obu_id, 'trip_id': trip_id,
                                      'stop_id': stop_id})
        self.pending_queries[qid] = query
        self._checkpoint('STATUS_QUERY_PENDING_BEFORE_SEND', {'query': query})
        try:
            self.sender(rsu, query)
        except OSError as exc:
            # Keep it outstanding; the TCP exception may be an ambiguous delivery.
            self._checkpoint('STATUS_QUERY_SEND_UNCERTAIN', {'query_id': qid, 'error': str(exc)})
            return {'status': 'QUERY_DELIVERY_UNCERTAIN', 'query_id': qid}
        return {'status': 'STATUS_QUERY_SENT', 'query_id': qid, 'rsu_id': rsu.rsu_id}

    def reconcile_pending(self, *, timestamp: str | None = None) -> list[dict[str, Any]]:
        """Issue read-only queries for unresolved HOLDs after restart.

        This method intentionally never resends HOLD_REQUEST: retransmission
        could cause a second decision if delivery of the original was ambiguous.
        """
        when = timestamp or self._now()
        results = []
        for request_id in list(self.pending_holds):
            # A prior STATUS_QUERY may itself have been lost. Reissue a fresh
            # read-only query ID; do not replay the original HOLD_REQUEST.
            for qid, old in list(self.pending_queries.items()):
                if old['payload']['request_id'] == request_id:
                    self.pending_queries.pop(qid)
            results.append(self.issue_hold_status_query(request_id, timestamp=when))
        return results

    def process_hold_status_response(self, message: dict[str, Any]) -> dict[str, Any]:
        if message['receiver_id'] != self.config.controller_id:
            return {'status': 'WRONG_RECEIVER', 'forwarded_to': [], 'failed_to': []}
        p = message['payload']
        query = self.pending_queries.get(p['query_id'])
        if query is None:
            return {'status': 'UNKNOWN_STATUS_QUERY', 'forwarded_to': [], 'failed_to': []}
        qp = query['payload']
        registered = self.bus_registry.get((qp['target_obu_id'], qp['trip_id']))
        if (registered is None or message['sender_id'] != qp['target_obu_id'] or
            p['request_id'] != qp['request_id'] or p['trip_id'] != qp['trip_id'] or
            message.get('via_rsu_id') != registered.get('via_rsu_id') or
            parse_time(message['timestamp']) < parse_time(query['timestamp'])):
            return {'status': 'STATUS_RESPONSE_MISMATCH', 'forwarded_to': [], 'failed_to': []}
        rid = p['request_id']
        state = p['state']
        original = self.pending_holds.get(rid)
        active = self.active_holds.get(rid)
        result = 'STATUS_RECORDED'
        if original is not None:
            req = original['payload']
            if state == 'ACTIVE':
                # An OBU state report is not sufficient unless it proves the
                # *original* decision occurred within the authorization window.
                approved_at = parse_time(p['approved_at'])
                effective = parse_time(p['effective_departure'])
                if (approved_at < parse_time(original['timestamp']) or
                    approved_at > parse_time(req['response_deadline']) or
                    effective > parse_time(req['hold_until']) or
                    effective <= parse_time(message['timestamp'])):
                    return {'status': 'UNSAFE_STATUS_REPORT', 'forwarded_to': [], 'failed_to': []}
                self.active_holds[rid] = {
                    'request_id': rid, 'obu_id': qp['target_obu_id'],
                    'trip_id': qp['trip_id'], 'stop_id': qp['stop_id'],
                    'event_id': req['event_id'], 'hold_until': p['effective_departure'],
                    'via_rsu_id': registered['via_rsu_id'], 'state': 'ACTIVE',
                }
                self.hold_responses[rid] = message  # Evidence from OBU status, not forged HOLD_RESPONSE.
                self.pending_holds.pop(rid)
                result = 'RECONCILED_ACTIVE'
            elif state in ('REJECTED', 'EXPIRED', 'CANCELLED', 'RELEASED'):
                self.pending_holds.pop(rid)
                self.hold_expired.add(rid)
                result = 'RECONCILED_' + state
            else:
                result = 'STATUS_UNCERTAIN'
        elif active is not None:
            if state in ('CANCELLED', 'RELEASED', 'EXPIRED'):
                active['state'] = state
                self.route_revalidation_required.discard(rid)
                if 'effective_departure' in p:
                    active['hold_until'] = p['effective_departure']
                result = 'RECONCILED_' + state
            elif state == 'ACTIVE' and 'effective_departure' in p and p['effective_departure'] == active['hold_until']:
                # Only a fresh read-only OBU report can re-establish the route.
                active['via_rsu_id'] = registered['via_rsu_id']
                self.route_revalidation_required.discard(rid)
                result = 'ACTIVE_CONFIRMED'
            else:
                result = 'STATUS_UNCERTAIN'
        self.pending_queries.pop(p['query_id'])
        self.status_reports[p['query_id']] = message
        self.seen_ids.add(message['message_id'])
        return {'status': result, 'request_id': rid, 'forwarded_to': [], 'failed_to': []}

    def process_bus_status(self, message: dict[str, Any]) -> dict[str, Any]:
        """Register candidate bus data and re-evaluate connections when enabled.

        The RSU path is checked against configured candidate stops. The
        via_rsu_id metadata is NOT a cryptographic proof of origin.
        """
        if message["receiver_id"] != self.config.controller_id:
            return {"status": "WRONG_RECEIVER", "forwarded_to": [], "failed_to": []}
        via = message.get("via_rsu_id")
        rsu = next((r for r in self.config.rsus if r.rsu_id == via), None)
        if rsu is None or rsu.station_id != self.config.station_id:
            return {"status": "UNKNOWN_RSU", "forwarded_to": [], "failed_to": []}
        stop_id = message["payload"]["stop_id"]
        if stop_id not in rsu.served_stop_ids or stop_id not in self.config.target_stop_ids:
            return {"status": "STOP_NOT_RELEVANT", "forwarded_to": [], "failed_to": []}
        if message["message_id"] in self.seen_ids:
            return {"status": "DUPLICATE", "forwarded_to": [], "failed_to": []}
        trip = message["payload"]["trip_id"]
        key = (message["sender_id"], trip)
        time = datetime.fromisoformat(message["timestamp"].replace("Z", "+00:00"))
        if key in self.bus_timestamps and time <= self.bus_timestamps[key]:
            return {"status": "STALE_UPDATE", "forwarded_to": [], "failed_to": []}
        if self.live_arrivals:
            if any(k[0]==key[0] and self.bus_timestamps[k]>=time for k in self.bus_registry if k!=key):
                return {"status":"STALE_UPDATE","forwarded_to":[],"failed_to":[]}
            for k in list(self.bus_registry):
                if k[0]==key[0] and k!=key:
                    self.bus_registry.pop(k)
                    self.bus_timestamps.pop(k,None)
        previous_route = self.bus_registry.get(key, {}).get('via_rsu_id')
        self.bus_registry[key] = message
        self.bus_timestamps[key] = time
        if previous_route is not None and previous_route != via:
            for rid, hold in self.active_holds.items():
                if (hold['state'] == 'ACTIVE' and hold['obu_id'] == key[0]
                        and hold['trip_id'] == key[1]):
                    self.route_revalidation_required.add(rid)
            # Pending HOLDs are deliberately not replayed after roaming.
            # Resolve their outcome with a read-only status query instead.
        self.seen_ids.add(message["message_id"])
        result = {"status": "BUS_STATUS_RECORDED", "forwarded_to": [], "failed_to": [],
                  "obu_id": message["sender_id"], "trip_id": trip, "via_rsu_id": via}
        if self.auto_hold:
            result["automatic_hold"] = self.try_automatic_hold()
        return result

    def relevant_rsus(self, station_id: str) -> list[tuple[RSUConfig, list[str]]]:
        target = set(self.config.target_stop_ids)
        selected = []
        for rsu in self.config.rsus:
            common_stops = [stop for stop in rsu.served_stop_ids if stop in target]
            if rsu.station_id == station_id and common_stops:
                selected.append((rsu, common_stops))
        return selected

    def process(self, event: dict[str, Any]) -> dict[str, Any]:
        """Handle an inbound message and durably record its resulting state."""
        outcome = self._process_inner(event)
        self._checkpoint('INBOUND_PROCESSED', {'message': event,
                                               'result_status': outcome['status']})
        return outcome

    def _process_inner(self, event: dict[str, Any]) -> dict[str, Any]:
        """Return a structured result; do not confuse forwarded with confirmed."""
        validate_message(event)
        if event["type"] == "BUS_STATUS":
            return self.process_bus_status(event)
        if event["type"] == "HOLD_RESPONSE":
            return self.process_hold_response(event)
        if event["type"] == "HOLD_CONTROL_RESPONSE":
            return self.process_hold_control_response(event)
        if event["type"] == "HOLD_STATUS_RESPONSE":
            return self.process_hold_status_response(event)
        if event["type"] != "DENM":
            return {"status": "IGNORED_TYPE", "forwarded_to": [], "failed_to": []}
        if event["receiver_id"] != self.config.controller_id:
            return {"status": "WRONG_RECEIVER", "forwarded_to": [], "failed_to": []}
        if event["sender_id"] not in self.config.train_ids:
            return {"status": "UNKNOWN_TRAIN", "forwarded_to": [], "failed_to": []}
        payload = event["payload"]
        if payload["station_id"] != self.config.station_id:
            return {"status": "OTHER_STATION", "forwarded_to": [], "failed_to": []}
        if payload["delay_seconds"] <= 0 and not self.live_arrivals:
            return {"status": "NO_DELAY", "forwarded_to": [], "failed_to": []}
        if event["message_id"] in self.seen_ids:
            return {"status": "DUPLICATE", "forwarded_to": [], "failed_to": []}

        key = (event["sender_id"], payload["train_trip_id"], payload["event_id"])
        event_time = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
        if key in self.latest_updates and event_time <= self.latest_updates[key]:
            return {"status": "STALE_UPDATE", "forwarded_to": [], "failed_to": []}

        self.latest_updates[key] = event_time
        self.seen_ids.add(event["message_id"])
        self.train_events[payload["event_id"]] = event
        selected = self.relevant_rsus(payload["station_id"])
        if not selected:
            return {"status": "NO_RELEVANT_RSU", "forwarded_to": [], "failed_to": []}

        forwarded, failed = [], []
        for rsu, stops in selected:
            transfer_event = make_message(
                "TRANSFER_EVENT", sender_id=self.config.controller_id,
                receiver_id=rsu.rsu_id, timestamp=event["timestamp"],
                payload={
                    "event_id": payload["event_id"],
                    "train_trip_id": payload["train_trip_id"],
                    "station_id": payload["station_id"],
                    "eta": payload["eta"],
                    "delay_seconds": payload["delay_seconds"],
                    "transfer_seconds": self.config.transfer_seconds,
                    "target_stop_ids": stops,
                    "source_message_id": event["message_id"],
                    **({"live_observation": True, "cancelled": payload.get("cancelled",False)} if self.live_arrivals else {}),
                },
            )
            try:
                self.sender(rsu, transfer_event)
            except OSError as exc:
                failed.append(rsu.rsu_id)
                print(f"Delivery failed for {rsu.rsu_id}: {exc}", file=sys.stderr)
            else:
                forwarded.append(rsu.rsu_id)

        if failed and forwarded:
            status = "PARTIALLY_SENT"
        elif failed:
            status = "SEND_FAILED"
        else:
            status = "SENT_NOT_ACKNOWLEDGED"
        result = {"status": status, "forwarded_to": forwarded, "failed_to": failed}
        if self.auto_hold:
            result["hold_reassessment"] = self.reassess_authorized_holds(event)
            result["automatic_hold"] = self.try_automatic_hold()
        return result


def serve(router: ControllerRouter, host: str, port: int,
          max_events: int = 0, ready=None, reconcile_on_start: bool = False) -> int:
    """Receive full JSON lines over TCP, process accepted DENMs and print decisions.

    max_events = 0 means run until Ctrl+C. Nonzero values are for repeatable demos.
    """
    if max_events < 0:
        raise ValueError("max_events must be >= 0")
    processed = 0
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.listen(5)
        print(f"[CONTROLLER] Listening at {host}:{port}", flush=True)
        if ready is not None:
            ready.set()
        if reconcile_on_start:
            for status in router.reconcile_pending():
                print(f"[CONTROLLER] Startup reconciliation: {status['status']}", flush=True)
        while not max_events or processed < max_events:
            client, address = listener.accept()
            with client:
                client.settimeout(5.0)
                with client.makefile("rb") as stream:
                    while not max_events or processed < max_events:
                        try:
                            line = stream.readline(MAX_MESSAGE_BYTES + 1)
                        except OSError as exc:
                            print(f"[CONTROLLER] Connection issue {address}: {exc}", file=sys.stderr)
                            break
                        if not line:
                            break
                        try:
                            event = decode_message(line)
                            result = router.process(event)
                        except ProtocolError as exc:
                            print(f"[CONTROLLER] Rejected invalid message: {exc}", file=sys.stderr)
                            continue
                        print(f"[CONTROLLER] {event['type']} {event['message_id']}"
                              f" -> {result['status']} | RSUs: {result['forwarded_to']}"
                              f" | failures: {result['failed_to']}", flush=True)
                        if "automatic_hold" in result:
                            auto = result["automatic_hold"]
                            print(f"[CONTROLLER] AUTO: {auto['status']}"
                                  f" selected={auto.get('selected', {}).get('obu_id', '-')}"
                                  f" net_passenger_seconds={auto.get('selected', {}).get('net_passenger_seconds', '-')}",
                                  flush=True)
                        if event["type"] in ("HOLD_RESPONSE", "HOLD_CONTROL_RESPONSE"):
                            print(f"[CONTROLLER] Hold result: {result['status']}", flush=True)
                        if event["type"] == "BUS_STATUS" and result["status"] == "BUS_STATUS_RECORDED":
                            print(f"[CONTROLLER] Registered OBU={result['obu_id']} "
                                  f"trip={result['trip_id']} via={result['via_rsu_id']}", flush=True)
                        if event["type"] == "DENM" and result["status"] in (
                            "SENT_NOT_ACKNOWLEDGED", "PARTIALLY_SENT", "SEND_FAILED", "NO_RELEVANT_RSU"
                        ):
                            processed += 1
    return processed


def main() -> int:
    parser = argparse.ArgumentParser(description="MobiLink Phase 7 controller / RSU dispatch")
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--host", default=None, help="Override the configured TCP listen host")
    parser.add_argument("--port", type=int, default=None, help="Override the configured TCP listen port")
    parser.add_argument("--max-events", type=int, default=0, help="Stop after N accepted DENMs; 0=forever")
    parser.add_argument("--dry-run", action="store_true", help="Log dispatches without contacting RSU ports")
    parser.add_argument("--auto-hold", action="store_true", help="Enable Phase 6 automatic candidate selection")
    parser.add_argument("--clock-file", type=Path, help="Read shared simulation time from a JSON file")
    parser.add_argument("--state-db", type=Path, help="Persist controller events and snapshots in SQLite")
    parser.add_argument("--reconcile-on-start", action="store_true",
                        help="After restart, ask OBUs for the state of unresolved HOLD requests")
    parser.add_argument("--simulated-now", default="2026-11-23T08:12:50+00:00",
                        help="Simulated decision timestamp in ISO 8601 (not host clock)")
    args = parser.parse_args()

    if args.max_events < 0:
        parser.error("--max-events must be >= 0")
    try:
        config = load_controller_config(args.scenario)
        host = args.host if args.host is not None else config.listen_host
        port = args.port if args.port is not None else config.listen_port
        _port(port, "listen port")
        clock = SimulationClock(args.clock_file) if args.clock_file else None
        store = StateStore(args.state_db, config.controller_id) if args.state_db else None
        if args.dry_run:
            def dry_sender(rsu: RSUConfig, event: dict[str, Any]) -> None:
                print(f"[DRY RUN] Would send TRANSFER_EVENT to {rsu.rsu_id} "
                      f"for stops {event['payload']['target_stop_ids']}", flush=True)
            router = ControllerRouter(config, sender=dry_sender,
                                      auto_hold=args.auto_hold,
                                      decision_policy=load_decision_policy(args.scenario) if args.auto_hold else None,
                                      simulated_now=args.simulated_now if args.auto_hold else None,
                                      clock_reader=clock.now if clock else None, state_store=store)
        else:
            router = ControllerRouter(config, auto_hold=args.auto_hold,
                                      decision_policy=load_decision_policy(args.scenario) if args.auto_hold else None,
                                      simulated_now=args.simulated_now if args.auto_hold else None,
                                      clock_reader=clock.now if clock else None, state_store=store)
        serve(router, host, port, args.max_events, reconcile_on_start=args.reconcile_on_start)
    except (ValueError, OSError) as exc:
        print(f"Controller error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n[CONTROLLER] Stopped by user", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
