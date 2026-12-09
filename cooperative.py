"""Independent, repeatable V2V -> V2I -> Controller TCP experiment.
No real vehicles, no hardware actuation, no changes to the main rail scenario.
"""
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import socketserver
import threading
from controller import ControllerRouter, load_controller_config
from obu_app import OBUNode
from rsu_app import RSUNode
from mobilink import DecisionPolicy
from protocol import encode_message, decode_message, make_message, MAX_MESSAGE_BYTES

SCENARIO = Path(__file__).parent / "config/scenario_oeiras_panel_tcp.json"


def run_cooperative(data):
    def number(key, default, lo, hi):
        value = data.get(key, default)
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError(f"{key}: expected integer {lo}..{hi}")
        return value

    train_eta = number("train_eta", 5, 1, 60)
    transfer = number("transfer", 3, 0, 15)
    cap = number("max_hold", 3, 0, 3)
    arrivals = [number("bus1_eta", 2, 0, 60), number("bus2_eta", 4, 0, 60)]
    dwell = [number("bus1_dwell", 1, 0, 15), number("bus2_dwell", 1, 0, 15)]
    occupancy = [number("bus1_occupancy", 10, 0, 100), number("bus2_occupancy", 12, 0, 100)]
    trips = [number("bus1_trip", 27, 1, 120), number("bus2_trip", 27, 1, 120)]
    passengers = number("transferring", 12, 1, 100)
    allow = data.get("protect_without_alternative", True)
    if type(allow) is not bool:
        raise ValueError("protect_without_alternative must be boolean")
    now = datetime(2026,12,2,8,48,tzinfo=timezone.utc)
    def at(minutes): return (now+timedelta(minutes=minutes)).isoformat()
    raw = json.loads(SCENARIO.read_text(encoding="utf-8"))
    cfg = load_controller_config(SCENARIO)
    buses = raw["obus"][:2]
    for i,b in enumerate(buses):
        b.update(predicted_stop_arrival=at(arrivals[i]), departure_time=at(arrivals[i]+dwell[i]),
                 destination_arrival_time=at(arrivals[i]+dwell[i]+trips[i]),
                 service_status="AT_STOP" if arrivals[i]==0 else "APPROACHING", occupancy=occupancy[i])
    events = []
    mutex = threading.Lock()
    endpoints = {}

    class Receiver(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                self.connection.settimeout(3)
                message = decode_message(self.rfile.readline(MAX_MESSAGE_BYTES+1))
                outcome = self.server.callback(message)
                with mutex:
                    events.append({"kind":message["type"],"from":message["sender_id"],"to":self.server.node_id,
                                   "status":outcome,"message_id":message["message_id"]})
                self.wfile.write(json.dumps({"status":outcome}).encode()+b"\n")
            except Exception as exc:
                self.wfile.write(json.dumps({"error":str(exc)}).encode()+b"\n")

    # Each endpoint uses a separate listening TCP socket. An ACK is returned
    # only after the receiving node has processed the message.
    import socket
    def deliver(host, port, msg):
        with socket.create_connection((host, port), timeout=3) as sock:
            sock.settimeout(3)
            sock.sendall(encode_message(msg))
            with sock.makefile("rb") as stream:
                result=json.loads(stream.readline())
        if "error" in result: raise RuntimeError(result["error"])
        return result["status"]

    with ExitStack() as stack:
        def endpoint(name):
            server=socketserver.ThreadingTCPServer(("127.0.0.1",0),Receiver)
            server.daemon_threads=True
            server.node_id=name
            thread=threading.Thread(target=server.serve_forever, kwargs={"poll_interval":.02},daemon=True)
            stack.callback(server.server_close)
            stack.callback(thread.join,2)
            stack.callback(server.shutdown)
            thread.start()
            endpoints[name]=server.server_address
            return server
        controller=endpoint("CONTROLLER")
        roadside={x.rsu_id:endpoint(x.rsu_id) for x in cfg.rsus}
        vehicles={b["obu_id"]:endpoint(b["obu_id"]) for b in buses}
        cfg=replace(cfg,listen_port=endpoints["CONTROLLER"][1],
                    rsus=tuple(replace(x,port=endpoints[x.rsu_id][1]) for x in cfg.rsus))
        # Defer the decision until BOTH complete RSU reports arrive.
        router=ControllerRouter(cfg,auto_hold=False, simulated_now=now.isoformat(),
              decision_policy=DecisionPolicy(transfer_seconds=transfer*60, max_hold_seconds=cap*60,
                                             transferring_passengers=passengers,
                                             allow_unquantified_protection=allow),
              sender=lambda rsu,msg: deliver(*endpoints[rsu.rsu_id],msg))
        controller.callback=lambda m: router.process(m)["status"]
        nodes={}
        for rsu in cfg.rsus:
            node=RSUNode(rsu,cfg.controller_id,*endpoints["CONTROLLER"],
                         obu_endpoints={k:endpoints[k] for k in vehicles},
                         sender=deliver,obu_sender=deliver)
            roadside[rsu.rsu_id].callback=lambda m,n=node:n.process(m)["status"]
        for b in buses:
            key=b["obu_id"]
            node=OBUNode(b,cfg.controller_id,b["rsu_id"],now.isoformat(),
                         max_hold_seconds=cap*60,rsu_port=endpoints[b["rsu_id"]][1],sender=deliver,
                         peer_endpoints={k:endpoints[k] for k in vehicles if k!=key})
            nodes[key]=node
            # Return the result first and relay HOLD_RESPONSE after the
            # Controller/RSU request stack has returned, avoiding deadlock.
            def receive(m,n=node):
                outcome,response=n.process(m)
                if response: responses.append((n,response))
                return outcome
            vehicles[key].callback=receive
        responses=[]
        for key,node in nodes.items():
            peer=next(k for k in nodes if k!=key)
            message=make_message("V2V_STATUS",key,node.status_payload(),peer,timestamp=now.isoformat())
            if deliver(*endpoints[peer],message)!="PEER_STATUS_RECEIVED":
                raise RuntimeError("Peer exchange rejected")
        for node in nodes.values(): node.announce()
        if len(router.bus_registry)!=2 or not all(m["payload"].get("peer_observations") for m in router.bus_registry.values()):
            raise RuntimeError("Missing cooperative V2I status")
        router.auto_hold=True
        event=make_message("DENM",raw["train"]["train_id"],
             {"event_id":"COOPERATIVE_TEST","train_trip_id":raw["train"]["trip_id"],
              "station_id":"OEIRAS","eta":at(train_eta),"delay_seconds":train_eta*60},
             cfg.controller_id,timestamp=now.isoformat())
        deliver(*endpoints["CONTROLLER"],event)
        for node,response in responses:
            deliver(*endpoints[node.rsu_id],response)
        decision=router.auto_history[-1]
        active=[h for h in router.active_holds.values() if h["state"]=="ACTIVE"]
        ready=train_eta+transfer
        comparisons=[]
        for i,b in enumerate(buses):
            depart=arrivals[i]+dwell[i]
            wait=max(0,ready-depart)
            comparisons.append({"obu_id":b["obu_id"],"arrival_min":arrivals[i],
                  "departure_min":depart,"hold_required_min":wait,"can_hold":wait<=cap and depart>0,
                  "authorized_departure":nodes[b["obu_id"]].authorized_departure,
                  "occupancy":occupancy[i],"peer_received":sorted(nodes[b["obu_id"]].peer_registry)})
        return {"mode":"CONTROLLED_TCP_EXPERIMENT","ready_min":ready,
                "comparison":comparisons,"decision":decision,"active_holds":active,
                "events":events,"simulation_only":True}
