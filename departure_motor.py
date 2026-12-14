"""One supervised launch per OBU trip. No network I/O while powering traction."""
from datetime import datetime
import math
import time
from hardware.vehicle_adapter import MAX_DUTY, MAX_PULSE_S

def stamp(s):
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        raise ValueError('Missing timezone')
    return d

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
        elif self.mode == 'hardware' and self.route is not None and any(
                b.get('motion') != 'OFF' for b in buses if b['obu_id'] != cfg['obu_id']):
            self.inhibit('TRACK_BUSY')
        elif (bus.get('trip_id')!=cfg['trip_id'] or bus.get('rsu_id')!=node.rsu_id or
              bus.get('pending_control',True) or bus.get('hold_state')!='NONE' or
              stamp(bus['departure'])!=stamp(cfg['departure_time']) or
              stamp(bus['authorized_departure'])!=local or cfg['service_status']!='AT_STOP'):
            self.inhibit('AUTHORIZATION')
        elif not any((not node.active_request_id or not self.hold_event or self.hold_event == e['event_id'])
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
