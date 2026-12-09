"""MobiLink Phase 6 — deterministic connection-protection decision engine.

Academic simulation only. Every input about passengers and downstream impacts
is an *assumption* or estimate, not live operational data.

The engine selects trip-specific candidates, compares the best no-hold
alternative with a proposed hold, and estimates passenger-seconds saved.
It never authorizes the hold: that is the responsibility of the bus operator.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

DESTINATION_STOP = "IST_TAGUSPARK"


def parse_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamps must include an offset")
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class DecisionPolicy:
    transfer_seconds: int
    buffer_seconds: int = 0
    max_hold_seconds: int = 180
    transferring_passengers: int = 10  # Scenario estimate, NOT a measurement.
    min_net_benefit_seconds: int = 1
    max_status_age_seconds: int = 300
    minimum_response_seconds: int = 10
    destination_stop: str = DESTINATION_STOP
    allow_unquantified_protection: bool = False

    def __post_init__(self) -> None:
        for key in ("transfer_seconds", "buffer_seconds", "max_hold_seconds",
                    "min_net_benefit_seconds", "max_status_age_seconds",
                    "minimum_response_seconds"):
            if getattr(self, key) < 0:
                raise ValueError(f"{key} must not be negative")
        if self.transferring_passengers < 1:
            raise ValueError("transferring_passengers must be >= 1")


def _seconds(delta: timedelta) -> int:
    return int(delta.total_seconds())


def _eligible(message: dict[str, Any], policy: DecisionPolicy, *, now: datetime,
              target_stop_ids: tuple[str, ...]) -> bool:
    """Trip/stop/sequence filtering; location-only RSU proximity is insufficient."""
    p = message["payload"]
    stops = p["stop_sequence"]
    stop = p["stop_id"]
    if (stop not in target_stop_ids or policy.destination_stop not in stops or
        stops.count(stop) != 1 or stops.count(policy.destination_stop) != 1 or
        stops.index(stop) >= stops.index(policy.destination_stop) or
        p["next_stop_index"] > stops.index(stop) or
        p["service_status"] not in ("APPROACHING", "AT_STOP") or
        "destination_arrival_time" not in p):
        return False
    if p.get("direction_id") not in (policy.destination_stop, "TO_" + policy.destination_stop):
        # This illustrative pilot uses destination direction ID as an extra guard.
        return False
    try:
        seen_at = parse_time(message["timestamp"])
        departure = parse_time(p["departure_time"])
        arrival = parse_time(p["destination_arrival_time"])
    except (ValueError, TypeError):
        return False
    if (seen_at > now or _seconds(now - seen_at) > policy.max_status_age_seconds or
        departure <= now or arrival <= departure):
        return False
    return True


def assess_connection(train: dict[str, Any], buses: list[dict[str, Any]],
                      policy: DecisionPolicy, *, now: str,
                      target_stop_ids: tuple[str, ...]) -> dict[str, Any]:
    """Select a bus for an authorized HOLD_REQUEST or return why none is justified.

    Each bus item is a *relayed* BUS_STATUS with via_rsu_id. The no-hold baseline
    must be explicitly known; the algorithm does not invent an unknown service.

    Simplifying assumptions: a hold of h seconds causes h seconds of journey
    delay for the onboard passengers, and an optional separate downstream
    penalty is provided by the scenario. These are not a transit network model.
    """
    decision_time = parse_time(now)
    train_time = parse_time(train["payload"]["eta"])
    readiness = train_time + timedelta(seconds=policy.transfer_seconds + policy.buffer_seconds)
    ready_str = readiness.isoformat()

    candidates = [m for m in buses if _eligible(m, policy, now=decision_time,
                                                 target_stop_ids=target_stop_ids)]
    # Each unique OBU/trip is counted once even if multiple RSUs have received it.
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for msg in candidates:
        key = (msg["sender_id"], msg["payload"]["trip_id"])
        previous = unique.get(key)
        if previous is None or parse_time(msg["timestamp"]) > parse_time(previous["timestamp"]):
            unique[key] = msg
    candidates = list(unique.values())

    base = [m for m in candidates if parse_time(m["payload"]["departure_time"]) >= readiness]
    if not base and policy.allow_unquantified_protection:
        # Explicit laboratory policy: if no no-hold service is known, compare
        # only feasible holds by actual delay imposed, not invented savings.
        feasible = []
        for msg in candidates:
            p = msg["payload"]
            departure = parse_time(p["departure_time"])
            hold = _seconds(readiness - departure)
            if not (p["can_hold"] and 0 < hold <= policy.max_hold_seconds
                    and (departure-decision_time).total_seconds() >= policy.minimum_response_seconds):
                continue
            arrival = parse_time(p["destination_arrival_time"]) + timedelta(seconds=hold)
            cost = p["occupancy"] * hold + p.get("downstream_impact_passenger_seconds", 0)
            feasible.append({"obu_id":msg["sender_id"], "trip_id":p["trip_id"],
                             "stop_id":p["stop_id"], "via_rsu_id":msg.get("via_rsu_id"),
                             "departure_time":p["departure_time"], "hold_until":ready_str,
                             "hold_seconds":hold, "hold_arrival_destination":arrival.isoformat(),
                             "net_passenger_seconds":None, "passenger_saving_seconds":None,
                             "imposed_passenger_seconds":cost})
        feasible.sort(key=lambda c:(c["hold_arrival_destination"],c["imposed_passenger_seconds"],c["hold_seconds"],c["obu_id"]))
        if feasible:
            return {"status":"HOLD_CANDIDATE","ready_at":ready_str,
                    "baseline_obu":None,"selected":feasible[0],
                    "eligible_obus":sorted(m["sender_id"] for m in candidates),
                    "candidates_considered":len(feasible),
                    "assumptions":"Explicit protection policy without a known no-hold alternative; benefit unquantified.",
                    "selection_policy":"EARLIEST_DESTINATION_THEN_MINIMUM_PASSENGER_COST"}
    if not base:
        return {"status": "NO_KNOWN_NO_HOLD_ALTERNATIVE", "ready_at": ready_str,
                "eligible_obus": sorted(m["sender_id"] for m in candidates),
                "reason": "Cannot quantify a benefit without a valid, known alternative."}
    baseline = min(base, key=lambda m: parse_time(m["payload"]["destination_arrival_time"]))
    baseline_arrival = parse_time(baseline["payload"]["destination_arrival_time"])
    baseline_id = baseline["sender_id"]

    valid: list[dict[str, Any]] = []
    for msg in candidates:
        p = msg["payload"]
        departure = parse_time(p["departure_time"])
        h = _seconds(readiness - departure)
        if not (0 < h <= policy.max_hold_seconds and p["can_hold"]):
            continue
        if (departure - decision_time).total_seconds() < policy.minimum_response_seconds:
            continue
        held_arrival = parse_time(p["destination_arrival_time"]) + timedelta(seconds=h)
        # Benefit is calculated against the best no-hold alternative, not
        # simply the next departure by clock time.
        passenger_saving = max(0, _seconds(baseline_arrival - held_arrival))
        if passenger_saving == 0:
            continue
        downstream = p.get("downstream_impact_passenger_seconds", 0)
        net = (policy.transferring_passengers * passenger_saving
               - p["occupancy"] * h - downstream)
        if net < policy.min_net_benefit_seconds:
            continue
        valid.append({
            "obu_id": msg["sender_id"], "trip_id": p["trip_id"],
            "stop_id": p["stop_id"], "via_rsu_id": msg.get("via_rsu_id"),
            "departure_time": p["departure_time"],
            "hold_until": readiness.isoformat(), "hold_seconds": h,
            "hold_arrival_destination": held_arrival.isoformat(),
            "net_passenger_seconds": net,
            "passenger_saving_seconds": passenger_saving,
            "downstream_impact_passenger_seconds": downstream,
        })

    if not valid:
        return {"status": "NO_BENEFICIAL_HOLD", "ready_at": ready_str,
                "baseline_obu": baseline_id,
                "baseline_arrival_destination": baseline_arrival.isoformat(),
                "eligible_obus": sorted(m["sender_id"] for m in candidates),
                "reason": "No safe/feasible hold has a positive estimated net benefit."}
    valid.sort(key=lambda x: (-x["net_passenger_seconds"], x["hold_seconds"], x["obu_id"]))
    return {"status": "HOLD_CANDIDATE", "ready_at": ready_str,
            "baseline_obu": baseline_id,
            "baseline_arrival_destination": baseline_arrival.isoformat(),
            "eligible_obus": sorted(m["sender_id"] for m in candidates),
            "selected": valid[0], "candidates_considered": len(valid),
            "assumptions": "Passenger count and downstream effects are scenario estimates."}
