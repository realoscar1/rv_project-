"""Run one network OBU on a car Raspberry Pi, with optional supervised one-shot traction.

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
import signal
import time
from urllib.request import urlopen
from obu_app import OBUNode
from protocol import MAX_MESSAGE_BYTES, decode_message
from track_config import DUAL_LANES, lane_matches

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


def run(args, drive=None):
    raw = json.loads((ROOT / "config/infrastructure_oeiras.json" if args.live else SCENARIO).read_text(encoding="utf-8"))
    cfg = dict(next(b for b in raw["obus"] if b["obu_id"] == args.obu))
    peer = next(b for b in raw["obus"][:2] if b["obu_id"] != args.obu)
    if args.lane is not None:
        cfg["track_lane"] = args.lane
    if args.arrival_min is not None and not args.live:
        arrival = REFERENCE + timedelta(minutes=args.arrival_min)
        departure = arrival + timedelta(minutes=args.dwell_min)
        cfg.update(predicted_stop_arrival=arrival.isoformat(),
                   departure_time=departure.isoformat(),
                   destination_arrival_time=(departure+timedelta(minutes=args.trip_min)).isoformat(),
                   service_status="AT_STOP" if args.arrival_min == 0 else "APPROACHING")
    rsu = next(x for x in raw["rsus"] if x["rsu_id"] == cfg["rsu_id"])

    departures = {}

    def clock():
        with urlopen(args.dashboard_url.rstrip("/")+"/api/obu/clock",timeout=2) as res:
            data=json.load(res)
        if data.get("mode") != "EXTERNAL_OBUS":
            raise ValueError("PC dashboard is not in external OBU mode")
        if args.live != bool(data.get("live",False)):
            raise ValueError("Dashboard and OBU live/replay modes must match")
        rate = data.get("panel_speed", 1)
        if rate not in (1, 3) or rate != cfg.setdefault("panel_speed", rate):
            raise ValueError("Timetable rate changed. Restart the OBU.")
        if (data.get("dual_track", False) is not (args.lane is not None)
                or (args.lane is not None and data.get("lanes") != DUAL_LANES)):
            raise ValueError("Controller and OBU track topology differ. Restart with matching modes.")
        if args.lane is not None and (not data.get("session") or data["session"] != cfg.setdefault("track_session", data["session"])):
            raise ValueError("Dual-track controller session changed. Restart the OBU.")
        if args.shared_schedule and departures and data.get("departures") != departures:
            raise ValueError("Controller schedule changed. Restart the OBU.")
        departures.update(data.get("departures", {}))
        return data["now"]

    if args.live:
        now=datetime.fromisoformat(clock())
        arrival=now+timedelta(minutes=args.arrival_min)
        departure=arrival+timedelta(minutes=args.dwell_min)
        if args.depart_in_seconds is not None:
            departure=now+timedelta(seconds=args.depart_in_seconds)
        if args.shared_schedule:
            if args.obu not in departures:
                raise ValueError("Start dashboard with --first-departure-in")
            departure = datetime.fromisoformat(departures[args.obu])
            if departure <= now + timedelta(seconds=5):
                raise ValueError("Missed shared departure window")
        cfg.update(autonomous=True, speed_mps=0 if args.arrival_min == 0 else cfg["speed_mps"])
        if args.p5_m is not None:
            cfg.update(stop_id="OEIRAS_P4", stop_sequence=["OEIRAS_P4","OEIRAS_P5","IST_TAGUSPARK"],
                       tracking=drive.route.report())
        cfg.update(trip_id=f"{args.obu}_{now.strftime('%Y%m%dT%H%M%S%f')}", predicted_stop_arrival=arrival.isoformat(), departure_time=departure.isoformat(), destination_arrival_time=(departure+timedelta(minutes=args.trip_min)).isoformat(), service_status="AT_STOP" if args.arrival_min==0 else "APPROACHING", occupancy=args.occupancy)

    node = OBUNode(cfg,raw["controller_id"],rsu["rsu_id"],clock(),
                   operator_decision=args.decision,clock_reader=clock,
                   rsu_host=args.rsu_host,rsu_port=rsu["port"],
                   peer_endpoints={peer["obu_id"]:(args.peer_host,peer["listen_port"])})
    mutex=threading.RLock()
    if drive:
        cfg["motion"]=drive.state if drive.state=="DRY_RUN_COMPLETE" else drive.mode.upper()+"_"+drive.state
        print(f"{args.obu}: {drive.mode} armed, due {departure.isoformat()}",flush=True)
    def evaluate_motion(now):
        if not drive or drive.final: return
        evidence=None
        if now>=datetime.fromisoformat(node.authorized_departure):
            start=time.monotonic()
            with urlopen(args.dashboard_url.rstrip("/")+"/api/rail/network",timeout=1.5) as res:
                evidence=json.load(res)["network"]
            if time.monotonic()-start>1.5: raise TimeoutError("Late snapshot")
        previous=drive.state
        drive.evaluate(node,evidence,now)
        cfg["motion"]=drive.state if drive.state=="DRY_RUN_COMPLETE" else drive.mode.upper()+"_"+drive.state
        if drive.state!=previous:
            basis = f"; departure_basis={drive.departure_basis}" if drive.departure_basis else ""
            if drive.departure_basis == "HOLD_DEADLINE":
                basis += "; railway boarding not verified by OCR"
            print(f"{args.obu}: MOTOR {cfg['motion']}{basis}",flush=True)
        if drive.state in ("DRY_RUN_COMPLETE","PULSE_COMPLETE","ROUTE_RUNNING") or (drive.route and drive.route.started):
            cfg["can_hold"]=False
            cfg["service_status"]="DEPARTED"


    class Receiver(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                self.connection.settimeout(3)
                message=decode_message(self.rfile.readline(MAX_MESSAGE_BYTES+1))
                with mutex:
                    outcome,response=node.process(message)
                    if drive and message["type"]=="TRANSFER_EVENT" and outcome not in ("WRONG_ENDPOINT","UNSUPPORTED_TYPE"):
                        drive.observe(message)
                    if drive and message["type"] == "HOLD_REQUEST" and response and response["payload"].get("decision") == "APPROVED":
                        drive.hold_event = message["payload"]["event_id"]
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
        print(f"{args.obu}: listening on {args.bind}:{cfg['listen_port']}; motor={args.motor}",flush=True)
        announced=False
        try:
            while True:
                try:
                    if args.live:
                        now=datetime.fromisoformat(clock())
                        with mutex:
                            if args.status_file and args.status_file.exists() and node.active_request_id is None and now<datetime.fromisoformat(node.authorized_departure):
                                try:
                                    update=json.loads(args.status_file.read_text())
                                    a=datetime.fromisoformat(update["predicted_stop_arrival"])
                                    d=datetime.fromisoformat(update["departure_time"])
                                    if a.tzinfo is None or d.tzinfo is None or d<a or d<=now: raise ValueError("Invalid live ETA")
                                    arrival=a
                                    node.config.update(predicted_stop_arrival=a.isoformat(),departure_time=d.isoformat(),destination_arrival_time=(d+timedelta(minutes=args.trip_min)).isoformat())
                                    node.authorized_departure=d.isoformat()
                                except (OSError,ValueError,TypeError,KeyError) as exc: print(f"{args.obu}: ETA update ignored: {exc}",flush=True)
                            if not drive or not drive.final:
                                node.config["service_status"]=("DEPARTED" if not drive and now>=datetime.fromisoformat(node.authorized_departure) else "AT_STOP" if now>=arrival else "APPROACHING")
                            if drive and not drive.final:
                                evaluate_motion(now)
                    if drive and drive.route and drive.route.started:
                        cfg["motion"]=drive.mode.upper()+"_"+drive.route.state
                    if args.p5_m is not None and drive.route.started:
                        route = drive.route
                        info = route.report()
                        with mutex:
                            cfg.update(tracking=info, speed_mps=info['speed_mps'], can_hold=False)
                            if info['phase'] in ('TO_P5', 'AT_P5', 'TO_END', 'ROUTE_CUTOFF'):
                                cfg.update(stop_id='OEIRAS_P5', next_stop_index=1)
                                cfg['service_status'] = {'AT_P5':'AT_STOP', 'TO_P5':'APPROACHING'}.get(info['phase'], 'DEPARTED')
                                idx = 2 if info['position_m'] >= 4.2 else 1
                                target = raw['rsus'][idx]
                                node.rsu_id, node.rsu_port = target['rsu_id'], target['port']
                            else:
                                cfg['service_status'] = 'OUT_OF_SERVICE'
                        if not route.stopped.is_set():
                            with urlopen(args.dashboard_url.rstrip("/")+"/api/rail/network", timeout=.5) as res:
                                net = json.load(res)["network"]
                            peer_msg = node.peer_registry.get(peer["obu_id"])
                            from departure_motor import track_block_reason
                            track_reason = track_block_reason(node, net, args.motor == "hardware", True)
                            if track_reason or not net["external_obus_ready"] or not peer_msg or not 0 <= (
                                datetime.fromisoformat(net["simulation_clock"]) -
                                datetime.fromisoformat(peer_msg["timestamp"])
                            ).total_seconds() <= 3 * cfg["panel_speed"]:
                                route.stop(track_reason or "LINK")
                    try:
                        node.send_peer_status(peer["obu_id"])
                    except OSError:
                        if args.live and announced:
                            if drive and drive.route and drive.route.started:
                                drive.route.stop("LINK")
                            with mutex:
                                node.announce(realtime=True)
                        raise
                    with mutex:
                        if (args.live or not announced) and peer["obu_id"] in node.peer_registry:
                            node.announce(realtime=args.live)
                            if args.p5_m is not None and drive.route.started:
                                drive.route.heartbeat()
                            if args.live: print(f"{args.obu}: state={node.config['service_status']} ETA={node.config['predicted_stop_arrival']} authorized={node.authorized_departure}",flush=True)
                            announced=True
                            print(f"{args.obu}: V2V received; CAM and BUS_STATUS sent via {node.rsu_id}",flush=True)
                except (OSError,ValueError,RuntimeError,KeyError,TypeError) as exc:
                    if drive and drive.route and drive.route.started: drive.route.stop("LINK")
                    if drive and not drive.final and (announced or isinstance(exc,(ValueError,KeyError,TypeError))):
                        drive.inhibit("LINK")
                        cfg["motion"]=drive.state if drive.state=="DRY_RUN_COMPLETE" else drive.mode.upper()+"_"+drive.state
                        print(f"{args.obu}: MOTOR {cfg['motion']}",flush=True)
                    print(f"{args.obu}: waiting for peer/PC: {exc}",flush=True)
                time.sleep(.45 if args.p5_m is not None else 2)
        except KeyboardInterrupt:
            print(f"{args.obu}: stopped",flush=True)
        finally:
            if drive and drive.route: drive.route.stop()
            server.shutdown()
            worker.join(timeout=3)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obu",choices=("OBU_1","OBU_2"),required=True)
    parser.add_argument("--bind",type=private_ip,default="127.0.0.1")
    parser.add_argument("--peer-host",type=private_ip,required=True)
    parser.add_argument("--rsu-host",type=private_ip,default="127.0.0.1")
    parser.add_argument("--dashboard-url",default="http://127.0.0.1:8080")
    parser.add_argument("--live",action="store_true",help="Actual PC wall clock; periodic estimates")
    parser.add_argument("--status-file",type=Path,help="Optional local JSON with ISO predicted_stop_arrival and departure_time; before an active HOLD")
    parser.add_argument("--occupancy",type=int,choices=range(101),default=10)
    parser.add_argument("--arrival-min",type=int,choices=range(61),help="Manual ETA minutes from the 08:48 replay reference")
    parser.add_argument("--dwell-min",type=int,choices=range(16),default=1)
    parser.add_argument("--trip-min",type=int,choices=range(1,121),default=27)
    parser.add_argument("--decision",choices=("approve","reject","silent"),default="approve")
    parser.add_argument("--motor",choices=("off","dry-run","hardware"),default="off")
    parser.add_argument("--duty",type=int,default=20)
    parser.add_argument("--seconds",type=float,default=0.25,help="Single traction pulse in seconds, up to 1")
    parser.add_argument("--depart-in-seconds",type=int,help="Seconds from launch, for an OBU already at stop")
    parser.add_argument("--route",action="store_true",help="Two-stop dead reckoning run")
    parser.add_argument("--shared-schedule", action="store_true")
    parser.add_argument("--lane", type=int, choices=(1, 2),
                        help="Physically separate lane in explicit --dual-track controller mode")
    parser.add_argument("--p5-m", type=float, help="Second stop in metres from P4 at START")
    parser.add_argument("--p5-dwell", type=float, default=5)
    parser.add_argument("--dr-speed", type=float, help="Simulated speed in m/s, dry-run only")
    parser.add_argument("--dr-profile", type=Path, help="Local PWM calibration JSON")
    args=parser.parse_args()
    if args.lane is not None and (not args.route or not args.shared_schedule or not lane_matches(args.lane, args.obu)):
        parser.error("--lane requires --route, --shared-schedule and matching OBU (OBU_1=1, OBU_2=2)")
    if args.route and (args.p5_m is None or (args.dr_speed is None) == (args.dr_profile is None)):
        parser.error("--route requires --p5-m and exactly one of --dr-profile or --dr-speed")
    if args.dr_profile and not args.route:
        parser.error("--dr-profile requires --route")
    if args.shared_schedule and (not args.live or args.arrival_min != 0 or args.depart_in_seconds is not None or args.status_file):
        parser.error("--shared-schedule requires --live --arrival-min 0 without overrides")
    if args.p5_m is not None and not args.route:
        parser.error("--p5-m requires --route")
    if args.dr_speed is not None and (args.motor != 'dry-run' or args.p5_m is None):
        parser.error("--dr-speed requires --motor dry-run and --p5-m")
    if args.route and (args.motor=="off" or args.arrival_min!=0): parser.error("--route requires an armed mode and --arrival-min 0")
    if args.live and args.arrival_min is None: parser.error("--live requires --arrival-min")
    if args.depart_in_seconds is not None and (not args.live or args.arrival_min!=0 or not 15<=args.depart_in_seconds<=900):
        parser.error("--depart-in-seconds requires --live --arrival-min 0 and 15..900 seconds")
    if args.motor!="off" and (not args.live or args.status_file or (args.depart_in_seconds is None and args.dwell_min<1)):
        parser.error("Motor mode requires --live, a timed stop and no external ETA file")
    motor=None
    drive=None
    def interrupt(*_): raise KeyboardInterrupt
    try:
        if args.motor!="off":
            from departure_motor import DepartureMotor
            from hardware.vehicle_adapter import GPIOMotor,DryRunMotor
            drive=DepartureMotor(DryRunMotor(),args.duty,args.seconds,args.motor)
            if args.route:
                from dr_route import DeadReckoning
                drive.route = DeadReckoning(args.obu, args.duty, drive.motor, p5=args.p5_m,
                    dwell=args.p5_dwell, simulated_speed=args.dr_speed, profile=args.dr_profile)
            if args.motor=="hardware":
                action="one timed DR route without position feedback" if args.route else f"one {args.seconds}s pulse"
                lane_text = f"; verify exclusive lane {args.lane}, physically separate from the other lane for the entire course" if args.lane is not None else ""
                if input(f"{args.obu}: verify wiring, clear track, power cutoff and supervision{lane_text}. Arm {action} at {args.duty}%? Type {args.obu} to arm: ").strip()!=args.obu:
                    return
                for sig in (signal.SIGTERM,signal.SIGHUP):
                    signal.signal(sig,interrupt)
                motor=GPIOMotor()
                drive.motor=motor
                if drive.route:
                    drive.route.motor = motor
        run(args,drive)
    except KeyboardInterrupt:
        pass
    except (OSError,ValueError) as exc:
        parser.exit(1,f"OBU startup: {exc}\n")
    finally:
        if drive and drive.route: drive.route.stop()
        if motor: motor.close()


if __name__=="__main__":
    main()
