"""Aggregate paired, *simulated* MobiLink vs fixed-schedule outcomes.

No live timetable, observed passenger demand or railway operations data is used.
Missing downstream services are explicitly censored rather than assigned invented times.
"""
from __future__ import annotations
from collections import Counter
from statistics import mean
from typing import Any


def summarize(rows: list[dict[str, Any]], *, seed: int) -> dict[str, Any]:
    if not rows:
        raise ValueError("At least one scenario must be provided")
    n = len(rows)
    def count(key: str, truth=True):
        return sum(row[key] == truth for row in rows)
    def avg(key: str):
        values = [float(row[key]) for row in rows if row[key] is not None]
        return round(mean(values), 3) if values else None

    def arm(prefix: str) -> dict[str, Any]:
        prefix += "_"
        waits = [r[prefix + "wait_seconds"] for r in rows if r[prefix + "wait_seconds"] is not None]
        return {
            "first_bus_connections": count(prefix + "bus", "OBU_1"),
            "alternative_bus_connections": count(prefix + "bus", "OBU_2"),
            "no_known_connection": count(prefix + "bus", "NONE"),
            "connection_success_rate_pct": round(100 * sum(r[prefix + "bus"] != "NONE" for r in rows) / n, 2),
            "first_bus_connection_rate_pct": round(100 * count(prefix + "bus", "OBU_1") / n, 2),
            "on_time_for_0930_pct": round(100 * sum(r[prefix + "on_time"] is True for r in rows) / n, 2),
            "unknown_on_time": sum(r[prefix + "on_time"] is None for r in rows),
            "mean_wait_minutes": round(mean(waits) / 60, 2) if waits else None,
            "observed_wait_scenarios": len(waits),
            "censored_wait_scenarios": n-len(waits),
        }
    known_both = [r for r in rows if r["baseline_arrival"] is not None and r["mobilink_arrival"] is not None]
    total_saving = sum(r["observed_group_arrival_saving_seconds"] for r in known_both)
    total_cost = sum(r["extra_onboard_delay_passenger_seconds"] + r["downstream_penalty_passenger_seconds"] for r in rows)
    return {
        "title": "MobiLink Phase 11 — simulation-only evaluation",
        "scenarios": n,
        "seed": seed,
        "baseline": arm("baseline"),
        "mobilink": arm("mobilink"),
        "hold_requests": count("hold_requested"),
        "approved_holds": count("hold_applied"),
        "rejected_requests": count("operator_decision", "REJECTED"),
        "unanswered_requests": count("operator_decision", "SILENT"),
        "lost_approval_responses": count("response_dropped"),
        "confirmed_holds": count("hold_confirmed"),
        "additional_bus_delay_total_minutes": round(sum(r["applied_hold_seconds"] for r in rows) / 60, 2),
        "additional_bus_delay_per_scenario_seconds": avg("applied_hold_seconds"),
        "transfer_arrival_savings_passenger_minutes": round(total_saving / 60, 2),
        "additional_onboard_delay_passenger_minutes": round(sum(r["extra_onboard_delay_passenger_seconds"] for r in rows)/60,2),
        "downstream_penalty_passenger_minutes_assumed": round(sum(r["downstream_penalty_passenger_seconds"] for r in rows)/60,2),
        "net_passenger_minutes_observed_pairs": round((total_saving-total_cost)/60,2),
        "paired_known_arrival_scenarios": len(known_both),
        "unpaired_missing_arrival_scenarios": n-len(known_both),
        "decision_counts": dict(sorted(Counter(row["decision_status"] for row in rows).items())),
        "assumptions": [
            "All train, bus, demand, walking, disruption and downstream data are synthetic.",
            "One train-to-campus transfer group, two candidate buses, and one irrelevant bus per trial.",
            "No later bus after OBU_2 is assumed; unknown journeys/waiting times are censored.",
            "Actual arrival may differ from predicted ETA; operator approval can be rejected or lost.",
            "Downstream penalty is an input estimate, not a modeled timetable propagation.",
            "Connection success means boarding either known bus; first-bus success is shown separately.",
            "Net passenger-minutes exclude unquantifiable time on journeys with missing arrivals, while counting intervention costs.",
            "Local TCP latency measurements, where supplied, are not ITS-G5 or end-to-end C-ITS latency.",
        ],
    }
