"""Run one network OBU on a car Raspberry Pi, without energizing GPIO.

Peer messages travel directly over a trusted private LAN. RSU messages and
the simulation clock may travel via SSH forwards to the PC. Arrival and
departure are controlled laboratory estimates, not live physical telemetry.
"""
import argparse
from datetime import datetime, timedelta
import ipaddress
import json
from pathlib import Path
import socketserver
import threading
import time
from urllib.request import urlopen
from obu_app import OBUNode
from protocol import MAX_MESSAGE_BYTES, decode_message

ROOT = Path(__file__).resolve().parent
SCENARIO = ROOT / "config/scenario_oeiras_panel_tcp.json"
REFERENCE = datetime.fromisoformat("2026-12-02T08:48:00+00:00")


def private_ip(value):
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use the numeric IPv4 address") from exc
    if not (ip.is_private or ip.is_loopback) or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        raise argparse.ArgumentTypeError("Use an isolated private LAN IPv4 or loopback")
    return str(ip)


def run(args):
    raw = json.loads(SCENARIO.read_text(encoding="utf-8"))
    cfg = dict(next(b for b in raw["obus"] if b["obu_id"] == args.obu))
    peer = next(b for b in raw["obus"][:2] if b["obu_id"] != args.obu)
    if args.arrival_min is not None:
        arrival = REFERENCE + timedelta(minutes=args.arrival_min)
        departure = arrival + timedelta(minutes=args.dwell_min)
        cfg.update(predicted_stop_arrival=arrival.isoformat(),
                   departure_time=departure.isoformat(),
                   destination_arrival_time=(departure+timedelta(minutes=args.trip_min)).isoformat(),
                   service_status="AT_STOP" if args.arrival_min == 0 else "APPROACHING")
    rsu = next(x for x in raw["rsus"] if x["rsu_id"] == cfg["rsu_id"])

    def clock():
        with urlopen(args.dashboard_url.rstrip("/")+"/api/obu/clock",timeout=2) as res:
            data=json.load(res)
        if data.get("mode") != "EXTERNAL_OBUS":
            raise ValueError("PC dashboard is not in external OBU mode")
        return data["now"]

    node = OBUNode(cfg,raw["controller_id"],rsu["rsu_id"],clock(),
                   operator_decision=args.decision,clock_reader=clock,
                   rsu_host=args.rsu_host,rsu_port=rsu["port"],
                   peer_endpoints={peer["obu_id"]:(args.peer_host,peer["listen_port"])})
    mutex=threading.RLock()

    class Receiver(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                self.connection.settimeout(3)
                message=decode_message(self.rfile.readline(MAX_MESSAGE_BYTES+1))
                with mutex:
                    outcome,response=node.process(message)
                    if outcome != "STALE_PEER_STATUS":
                        print(f"{args.obu}: {message['type']} from {message['sender_id']} -> {outcome}",flush=True)
                    if response:
                        node.sender(node.rsu_host,node.rsu_port,response)
                        print(f"{args.obu}: {response['type']} via {node.rsu_id}; authorized={node.authorized_departure}",flush=True)
            except (OSError,ValueError,RuntimeError) as exc:
                print(f"{args.obu}: message rejected: {exc}",flush=True)

    class Server(socketserver.TCPServer):
        allow_reuse_address=True

    with Server((args.bind,cfg["listen_port"]),Receiver) as server:
        worker=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.1},daemon=True)
        worker.start()
        print(f"{args.obu}: listening on {args.bind}:{cfg['listen_port']}; no GPIO",flush=True)
        announced=False
        try:
            while True:
                try:
                    node.send_peer_status(peer["obu_id"])
                    with mutex:
                        if not announced and peer["obu_id"] in node.peer_registry:
                            node.announce()
                            announced=True
                            print(f"{args.obu}: V2V received; CAM and BUS_STATUS sent via {node.rsu_id}",flush=True)
                except (OSError,ValueError,RuntimeError) as exc:
                    print(f"{args.obu}: waiting for peer/PC: {exc}",flush=True)
                time.sleep(2)
        except KeyboardInterrupt:
            print(f"{args.obu}: stopped (no GPIO)",flush=True)
        finally:
            server.shutdown()
            worker.join(timeout=3)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obu",choices=("OBU_1","OBU_2"),required=True)
    parser.add_argument("--bind",type=private_ip,default="127.0.0.1")
    parser.add_argument("--peer-host",type=private_ip,required=True)
    parser.add_argument("--rsu-host",type=private_ip,default="127.0.0.1")
    parser.add_argument("--dashboard-url",default="http://127.0.0.1:8080")
    parser.add_argument("--arrival-min",type=int,choices=range(61),help="Manual ETA minutes from the 08:48 replay reference")
    parser.add_argument("--dwell-min",type=int,choices=range(16),default=1)
    parser.add_argument("--trip-min",type=int,choices=range(1,121),default=27)
    parser.add_argument("--decision",choices=("approve","reject","silent"),default="approve")
    args=parser.parse_args()
    try:
        run(args)
    except (OSError,ValueError) as exc:
        parser.exit(1,f"OBU startup: {exc}\n")


if __name__=="__main__":
    main()
