"""Phase 5 local TCP demonstration: train -> controller -> RSU -> selected OBU.

Runs all three simulated operator outcomes: approve, reject, silent. The
controller sends a *manually selected* hold for message-routing validation;
benefit-based automatic hold selection is not implemented in Phase 5.
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from dataclasses import replace

from controller import ControllerRouter, load_controller_config, serve as controller_serve
from obu_app import OBUNode, send_tcp, serve as obu_serve
from rsu_app import RSUNode, serve as rsu_serve
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def await_condition(predicate, description: str, seconds: float = 2.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.015)
    raise RuntimeError(f"Timed out waiting for {description}")


def run_one(decision: str) -> dict:
    scenario = json.loads(DEFAULT_SCENARIO.read_text(encoding="utf-8"))
    obu_cfg = scenario["obus"][0]
    original = load_controller_config(DEFAULT_SCENARIO)
    ctrl_port, rsu_port, obu_port = free_port(), free_port(), free_port()
    rsu_cfg = replace(original.rsus[0], port=rsu_port)
    cfg = replace(original, listen_port=ctrl_port, rsus=(rsu_cfg,))
    router = ControllerRouter(cfg)
    rsu = RSUNode(rsu_cfg, cfg.controller_id, "127.0.0.1", ctrl_port,
                  obu_endpoints={obu_cfg["obu_id"]: ("127.0.0.1", obu_port)})
    obu = OBUNode(obu_cfg, cfg.controller_id, rsu_cfg.rsu_id,
                  simulated_now="2026-11-23T08:14:00+00:00",
                  operator_decision=decision, rsu_port=rsu_port)
    ready_c, ready_r, ready_b = threading.Event(), threading.Event(), threading.Event()
    threads = [
        threading.Thread(target=controller_serve,
                         args=(router, "127.0.0.1", ctrl_port),
                         kwargs={"ready": ready_c}, daemon=True),
        threading.Thread(target=rsu_serve,
                         args=(rsu, "127.0.0.1", rsu_port),
                         kwargs={"ready": ready_r}, daemon=True),
        threading.Thread(target=obu_serve,
                         args=(obu, "127.0.0.1", obu_port),
                         kwargs={"max_requests": 1, "ready": ready_b}, daemon=True),
    ]
    for thread in threads:
        thread.start()
    for signal in (ready_c, ready_r, ready_b):
        if not signal.wait(timeout=3):
            raise RuntimeError("Server did not start")
    obu.announce()
    await_condition(lambda: ("OBU_1", "BUS_SIM_1608_001") in router.bus_registry,
                    "BUS_STATUS at controller")
    train_event = build_denm_events(load_scenario(DEFAULT_SCENARIO))[0]
    send_tcp("127.0.0.1", ctrl_port, train_event)
    await_condition(lambda: "TRAIN_DELAY_001" in router.train_events,
                    "DENM at controller")
    await_condition(lambda: bool(rsu.train_events), "TRANSFER_EVENT at RSU")
    result = router.issue_manual_hold(
        obu_id="OBU_1", trip_id="BUS_SIM_1608_001",
        event_id="TRAIN_DELAY_001", request_id=f"demo-{decision}",
        timestamp="2026-11-23T08:13:00+00:00",
        response_deadline="2026-11-23T08:15:00+00:00",
        hold_until="2026-11-23T08:17:00+00:00",
    )
    if result["status"] != "SENT_NOT_ACKNOWLEDGED":
        raise AssertionError(f"HOLD_REQUEST was not dispatched: {result}")
    if decision != "silent":
        await_condition(lambda: f"demo-{decision}" in router.hold_responses,
                        "HOLD_RESPONSE at controller")
        outcome = router.hold_responses[f"demo-{decision}"]["payload"]["decision"]
        assert outcome == ("APPROVED" if decision == "approve" else "REJECTED")
    else:
        await_condition(lambda: f"demo-{decision}" in obu.processed_requests,
                        "silent decision at OBU")
        assert f"demo-{decision}" not in router.hold_responses
        assert router.expire_pending("2026-11-23T08:15:01+00:00") == [f"demo-{decision}"]
        outcome = "NO_RESPONSE_EXPIRED"
    expected = "2026-11-23T08:17:00+00:00" if decision == "approve" else "2026-11-23T08:15:00+00:00"
    assert obu.authorized_departure == expected
    return {"mode": decision, "request_rsu": result["rsu_id"],
            "operator_result": outcome, "simulated_departure": expected}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--decision", choices=("approve", "reject", "silent", "all"), default="all")
    args = parser.parse_args()
    for decision in (("approve", "reject", "silent") if args.decision == "all" else (args.decision,)):
        result = run_one(decision)
        print("PHASE5 RESULT:", json.dumps(result), flush=True)
    print("PHASE5 TCP DEMO: PASS", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
