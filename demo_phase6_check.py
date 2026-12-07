"""Phase 6 end-to-end TCP demo: automatic selection and operator outcomes.

All positions, timetables, demand and arrival-at-campus data are simulated.
The OBU's application response is not an ETSI CAM/DENM protocol response.
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from dataclasses import replace

from controller import (ControllerRouter, load_controller_config,
                        load_decision_policy, serve as controller_serve)
from obu_app import OBUNode, send_tcp, serve as obu_serve
from rsu_app import RSUNode, serve as rsu_serve
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario


NOW = "2026-11-23T08:12:50+00:00"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_until(predicate, label: str, seconds: float = 4) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.012)
    raise AssertionError(f"Timeout waiting for {label}")


def execute(operator_decision: str, *, late_train: bool = False) -> dict:
    scenario = json.loads(DEFAULT_SCENARIO.read_text(encoding="utf-8"))
    original = load_controller_config(DEFAULT_SCENARIO)
    ctrl_port = free_port()
    rsus = tuple(replace(r, port=free_port()) for r in original.rsus)
    cfg = replace(original, listen_port=ctrl_port, rsus=rsus)
    router = ControllerRouter(cfg, auto_hold=True,
                              decision_policy=load_decision_policy(DEFAULT_SCENARIO),
                              simulated_now=NOW)
    bus_ports = {entry["obu_id"]:free_port() for entry in scenario["obus"]}
    bus_nodes = {}
    rsu_nodes = {}
    threads = []
    ready_signals = []

    def background(func, *args, **kwargs):
        ready=threading.Event()
        thread = threading.Thread(target=func, args=args, kwargs={**kwargs,"ready":ready}, daemon=True)
        thread.start(); threads.append(thread); ready_signals.append(ready)

    background(controller_serve, router, "127.0.0.1", ctrl_port)
    for rsu in rsus:
        endpoints={entry["obu_id"]:("127.0.0.1",bus_ports[entry["obu_id"]])
                   for entry in scenario["obus"] if entry["rsu_id"]==rsu.rsu_id}
        node=RSUNode(rsu,cfg.controller_id,"127.0.0.1",ctrl_port,obu_endpoints=endpoints)
        rsu_nodes[rsu.rsu_id]=node
        background(rsu_serve,node,"127.0.0.1",rsu.port)
    for entry in scenario["obus"]:
        rsu=next(r for r in rsus if r.rsu_id==entry["rsu_id"])
        bus=OBUNode(entry,cfg.controller_id,rsu.rsu_id,
                    simulated_now="2026-11-23T08:13:00+00:00",
                    operator_decision=(operator_decision if entry["obu_id"]=="OBU_1" else "reject"),
                    rsu_port=rsu.port)
        bus_nodes[entry["obu_id"]]=bus
        background(obu_serve,bus,"127.0.0.1",bus_ports[entry["obu_id"]])
    for ready in ready_signals:
        if not ready.wait(timeout=3):
            raise RuntimeError("A TCP node failed to start")

    # 3 local OBUs discovered by RSUs. OBU3 will not be used by this transfer.
    for bus in bus_nodes.values():
        bus.announce()
    wait_until(lambda: len(router.bus_registry)==2, "OBU1/OBU2 status via RSUs")
    wait_until(lambda: "OBU_3" in rsu_nodes["RSU_3"].cam_registry, "irrelevant OBU3 CAM")

    train = build_denm_events(load_scenario(DEFAULT_SCENARIO))[1 if late_train else 0]
    send_tcp("127.0.0.1",ctrl_port,train)
    wait_until(lambda: bool(router.train_events),"train event at controller")
    wait_until(lambda: bool(router.auto_history),"automatic evaluation")
    wait_until(lambda: all(r.train_events for name,r in rsu_nodes.items() if name != "RSU_3"),
               "TRANSFER_EVENT at relevant RSUs")
    assert not rsu_nodes["RSU_3"].train_events

    if late_train:
        assert not router.pending_holds and not router.hold_responses
        assert router.auto_history[-1]["status"]=="NO_BENEFICIAL_HOLD"
        outcome="NO_BENEFICIAL_HOLD"
    elif operator_decision == "silent":
        wait_until(lambda: bool(bus_nodes["OBU_1"].processed_requests),"silent operator")
        assert not router.hold_responses
        expired=router.expire_pending("2026-11-23T08:15:00+00:00")
        # request deadline is 08:14:59, therefore expires at 08:15:00
        assert len(expired)==1
        outcome="NO_RESPONSE_EXPIRED"
    else:
        wait_until(lambda: bool(router.hold_responses),"operator response")
        outcome=next(iter(router.hold_responses.values()))["payload"]["decision"]
        assert outcome==("APPROVED" if operator_decision=="approve" else "REJECTED")

    departure=bus_nodes["OBU_1"].authorized_departure
    expected="2026-11-23T08:17:00+00:00" if outcome=="APPROVED" else "2026-11-23T08:15:00+00:00"
    assert departure==expected
    assert bus_nodes["OBU_2"].authorized_departure=="2026-11-23T08:20:00+00:00"
    assert len([h for h in router.auto_history if h.get("status")=="AUTO_HOLD_SENT"])==(0 if late_train else 1)
    return {"train_eta":train["payload"]["eta"],"selected_obu":"OBU_1" if not late_train else None,
            "baseline_obu":"OBU_2", "operator":operator_decision,
            "result":outcome,"obu1_departure":departure, "obu2_unchanged":True,
            "rsu3_not_contacted":True}


def main() -> int:
    parser=argparse.ArgumentParser()
    parser.add_argument("--scenario",choices=("approve","reject","silent","late","all"),default="all")
    args=parser.parse_args()
    modes=("approve","reject","silent","late") if args.scenario=="all" else (args.scenario,)
    for mode in modes:
        result=execute("reject" if mode=="late" else mode,late_train=mode=="late")
        print("PHASE6 RESULT:",json.dumps(result),flush=True)
    print("PHASE6 TCP DEMO: PASS",flush=True)
    return 0

if __name__=="__main__": raise SystemExit(main())
