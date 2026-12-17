"""One supervised launch per OBU trip. No network I/O while powering traction."""
from datetime import datetime
import math
import time
from hardware.vehicle_adapter import MAX_DUTY, MAX_PULSE_S
from track_config import DUAL_LANES, lane_matches

def stamp(s):
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        raise ValueError('Missing timezone')
    return d

def track_block_reason(node, network, hardware, route):
    """Fail closed for a mismatched topology, including direct peer identity.

    The default single-track interlock is unchanged. Lane numbers are manually
    verified by the operator, not physical obstacle sensors.
    """
    cfg = node.config
    lane = cfg.get("track_lane")
    dual = network.get("dual_track") is True
    buses = network.get("buses", [])
    if lane is not None or dual:
        if (not route or not dual or not lane_matches(lane, cfg["obu_id"])
                or network.get("lanes") != DUAL_LANES
                or not cfg.get("track_session") or network.get("session") != cfg["track_session"]
                or len(buses) != 2
                or {b.get("obu_id") for b in buses} != set(DUAL_LANES)
                or any(not b.get("registered") or not lane_matches(b.get("track_lane"), b["obu_id"])
                       for b in buses)):
            return "TRACK_CONFIG"
        own = next(b for b in buses if b["obu_id"] == cfg["obu_id"])
        if own.get("trip_id") != cfg["trip_id"]:
            return "TRACK_CONFIG"
        other = next(b for b in buses if b["obu_id"] != cfg["obu_id"])
        peer = getattr(node, "peer_registry", {}).get(other["obu_id"])
        if (not peer or peer.get("sender_id") != other["obu_id"]
                or peer.get("receiver_id") != cfg["obu_id"]
                or not lane_matches(peer.get("payload", {}).get("track_lane"), other["obu_id"])
                or peer["payload"].get("trip_id") != other.get("trip_id")
                or not 0 <= (stamp(network["simulation_clock"])-stamp(peer["timestamp"])).total_seconds()
                       <= 3 * cfg.get("panel_speed", 1)):
            return "TRACK_CONFIG"
    elif hardware and route and any(b.get("motion") != "OFF"
                                     for b in buses if b["obu_id"] != cfg["obu_id"]):
        return "TRACK_BUSY"
    return None


class DepartureMotor:
    def __init__(self, motor, duty, seconds, mode):
        if type(duty) is not int or not 1 <= duty <= MAX_DUTY:
            raise ValueError('Duty must be 1..30')
        if not math.isfinite(seconds) or not 0 < seconds <= MAX_PULSE_S:
            raise ValueError('Duration must be between 0 (exclusive) and 1 second')
        self.motor, self.duty, self.seconds = motor, duty, seconds
        self.mode = mode
        self.state = 'ARMED'
        self.final = False
        self.received = {}
        self.hold_event = None
        self.departure_basis = None
        self.last_clock = None
        self.route = None

    def observe(self, message):
        p = message['payload']
        self.received[p['event_id']] = (p['source_message_id'],p.get('cancelled',False))

    def inhibit(self, reason):
        if self.final: return
        self.final = True
        self.state = 'BLOCKED_' + reason
        self.motor.stop()

    def _dual_departure_reason(self, node, bus, local):
        """End a bounded HOLD at the mutually authorized departure.

        OCR is a forecast used to decide whether to hold, not a sensor for
        passenger boarding or road clearance. Once the agreed HOLD expires,
        a regular service must resume even if that forecast is stale.
        """
        if "hold_origin_state" not in bus:
            return "AUTHORIZATION"
        state = bus["hold_origin_state"]
        planned = stamp(node.config["departure_time"])
        if state in ("ACTIVE", "EXPIRED"):
            # A local, accepted HOLD and the Controller record must identify
            # the same request and train event. No pending controls, clock,
            # session, track and V2V checks are enforced by evaluate().
            if (not self.hold_event or bus.get("hold_event_id") != self.hold_event
                    or not node.active_request_id
                    or bus.get("hold_request_id") != node.active_request_id
                    or not 0 < (local-planned).total_seconds() <= node.max_hold_seconds):
                return "AUTHORIZATION"
            self.departure_basis = "HOLD_DEADLINE"
        elif state in ("CANCELLED", "RELEASED"):
            if node.active_request_id or local < planned:
                return "AUTHORIZATION"
            self.departure_basis = "CONFIRMED_RELEASE"
        elif state is None:
            if node.active_request_id or local != planned:
                return "AUTHORIZATION"
            self.departure_basis = "REGULAR_TIMETABLE"
        else:
            return "AUTHORIZATION"
        return None

    def evaluate(self, node, network, now, sleep=time.sleep, monotonic=time.monotonic):
        if self.final: return self.state
        cfg = node.config
        rate = cfg.get("panel_speed", 1)
        local = stamp(node.authorized_departure)
        if self.last_clock is not None:
            elapsed = monotonic()-self.last_clock[1]
            if abs((now-self.last_clock[0]).total_seconds()/rate-elapsed)>3:
                self.inhibit('CLOCK')
                return self.state
        self.last_clock = (now,monotonic())
        if now < local:
            self.state = 'WAIT_HOLD' if node.active_request_id else 'WAIT_DEPARTURE'
            return self.state
        if (now-local).total_seconds()/rate>6:
            self.inhibit('MISSED_DEPARTURE')
            return self.state
        if not network or network.get('live') is not True or not network.get('external_obus_ready'):
            self.inhibit('NETWORK')
            return self.state
        pc = stamp(network['simulation_clock'])
        if abs((pc-now).total_seconds()/rate)>2 or pc<local:
            self.inhibit('CLOCK')
            return self.state
        buses = network.get('buses',[])
        bus = next((b for b in buses if b['obu_id']==cfg['obu_id']),None)
        if len(buses)!=2 or not bus or any(not b.get('registered') or
                not 0 <= (pc-stamp(b['reported_at'])).total_seconds()/rate <= 8 or
                not any(p['obu_id']!=b['obu_id'] and 0 <= (pc-stamp(p['timestamp'])).total_seconds()/rate<=8
                        for p in b.get('peer_observations',[])) for b in buses):
            self.inhibit('V2V')
        elif (track_reason := track_block_reason(node, network, self.mode == "hardware", self.route is not None)):
            self.inhibit(track_reason)
        elif (bus.get('trip_id')!=cfg['trip_id'] or bus.get('rsu_id')!=node.rsu_id or
              bus.get('pending_control',True) or bus.get('hold_state')!='NONE' or
              stamp(bus['departure'])!=stamp(cfg['departure_time']) or
              stamp(bus['authorized_departure'])!=local or cfg['service_status']!='AT_STOP'):
            self.inhibit('AUTHORIZATION')
        elif cfg.get("track_lane") is not None and (reason := self._dual_departure_reason(node, bus, local)):
            self.inhibit(reason)
        elif cfg.get("track_lane") is None and not any((not node.active_request_id or not self.hold_event or self.hold_event == e['event_id'])
                     and self.received.get(e['event_id'])==(e['message_id'],False)
                     and node.rsu_id in e['confirmed'] and not e['cancelled']
                     and -5 <= (pc-stamp(e['observed_at'])).total_seconds()/rate<=45
                     and stamp(e['eta'])<=pc
                     for e in network.get('ocr_evidence',[])):
            self.inhibit('OCR')
        else:
            # Latch first. Network errors or repeated reports cannot replay a pulse.
            self.final = True
            if self.route is not None:
                self.state = self.route.start()
                return self.state
            self.state = 'INTERRUPTED'
            try:
                self.motor.forward(self.duty)
                sleep(self.seconds)
            finally:
                self.motor.stop()
            self.state = 'PULSE_COMPLETE' if self.mode=='hardware' else 'DRY_RUN_COMPLETE'
        return self.state
