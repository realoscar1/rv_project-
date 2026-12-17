"""MobiLink interactive lab dashboard backed by actual Phase 9 Python TCP nodes.

Run: python web_dashboard.py --port 8000
Browse: http://127.0.0.1:8000
No external Python dependencies or live transport-operator connections.
"""
from __future__ import annotations
import argparse
from track_config import DUAL_LANES, lane_matches
import json
import socket
import tempfile
import webbrowser
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from controller import ControllerRouter, load_controller_config, load_decision_policy, serve as controller_serve, send_to_rsu
from obu_app import OBUNode, send_tcp, serve as obu_serve
from rsu_app import RSUNode, forward_to_controller, serve as rsu_serve
from sim_clock import SimulationClock
from state_store import StateStore
from demo_phase7_check import iso, port, await_state
from train_sim import build_denm_events
from evaluation import run_evaluation
from protocol import encode_message
from rail_bridge import RailBridge
from live_rail import LiveRail, WallClock
from camera_bridge import validate_observation
from vehicle_tracking import snapshot as tracking_snapshot
from cooperative import run_cooperative

EVAL_DIR = Path(__file__).parent / 'results'
EVAL_LOCK = threading.Lock()
RAIL = RailBridge()

ROOT = Path(__file__).parent
SCENARIO = ROOT / 'config' / 'scenario_oeiras_handover.json'  # Existing visual TCP demo
PANEL_SCENARIO = ROOT / 'config' / 'scenario_oeiras_panel_tcp.json'  # V6 TCP test: synthetic buses
EVALUATION_PROFILES = {
    'demo': (ROOT / 'config' / 'scenario_oeiras.json', ROOT / 'results'),
    'pilot': (ROOT / 'config' / 'scenario_oeiras_pilot.json', ROOT / 'results' / 'oeiras_pilot'),
}
# Official static GTFS profile exists only after the user imports an actual ZIP.
# A partial CP-only dataset must never be passed off as a complete bus scenario.
if (ROOT / 'config' / 'scenario_oeiras_gtfs.json').exists():
    EVALUATION_PROFILES['official'] = (
        ROOT / 'config' / 'scenario_oeiras_gtfs.json', ROOT / 'results' / 'oeiras_official_gtfs')



class DashboardRouter(ControllerRouter):
    """Publish completion evidence only after the controller finishes processing."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.completed_messages = {}
        self.completed_lock = threading.Lock()

    def process(self, event):
        result = super().process(event)
        if getattr(self,"live_arrivals",False) and getattr(self,"report_event",None) and event["type"] in ("BUS_STATUS","HOLD_RESPONSE","HOLD_CONTROL_RESPONSE"):
            self.report_event(event["type"],event["sender_id"],self.config.controller_id,result["status"])
        with self.completed_lock:
            self.completed_messages[event['message_id']] = result
            if len(self.completed_messages) > 1000:
                self.completed_messages.pop(next(iter(self.completed_messages)))
        return result

    def completed(self, message_id):
        with self.completed_lock:
            return self.completed_messages.get(message_id)


class Lab:
    def __init__(self, mode: str = 'approved', *, scenario_path=SCENARIO,
                 initial_clock=None, external_obus=False, remote_rsus=False, live=False, live_clock=None):
        if mode not in ('approved', 'lost-response', 'rejected', 'silent'):
            raise ValueError('Invalid scenario mode')
        self.mode = mode
        self.external_obus = external_obus
        self.live = live
        self.remote_rsus = remote_rsus
        self.external_bus_configs = {}
        self.lock = threading.RLock()
        self.log_lock = threading.RLock()
        self.events = []
        self.sequence = 0
        self.step = 0
        self.error = ''
        self.lost_once = False
        self.work = tempfile.TemporaryDirectory(prefix='mobilink-interactive-')
        self.clock = SimulationClock(Path(self.work.name) / 'clock.json')
        self.clock.set(initial_clock or iso('08:12:50'))
        if live: self.clock = live_clock or WallClock()
        scenario = json.loads(Path(scenario_path).read_text(encoding='utf-8'))
        self.train_messages = [] if live else build_denm_events(scenario)
        orig = load_controller_config(Path(scenario_path))
        self.cfg = replace(orig, listen_port=orig.listen_port if remote_rsus else port(), rsus=tuple(
            replace(r, port=r.port if external_obus else port()) for r in orig.rsus))
        selected_buses = scenario['obus'][:2] if external_obus else scenario['obus']
        self.external_bus_configs = {x['obu_id']: x for x in selected_buses} if external_obus else {}
        self.obu_ports = {x['obu_id']: x['listen_port'] if external_obus else port() for x in selected_buses}
        db = Path(self.work.name) / 'state.sqlite'
        self.thread_errors = []
        self.router = DashboardRouter(self.cfg, auto_hold=not external_obus,
                                       decision_policy=load_decision_policy(Path(scenario_path)),
                                       clock_reader=self.clock.now,
                                       sender=self._controller_to_rsu,
                                       state_store=StateStore(db, self.cfg.controller_id))
        self.router.live_arrivals = live
        self.router.report_event = self.log
        self.rsus = {}
        self.obus = {}
        ready = []

        def launch(name, fn, *args):
            signal = threading.Event()
            def worker():
                try:
                    fn(*args, ready=signal)
                except Exception as exc:
                    self.thread_errors.append(f'{name}: {exc}')
                    signal.set()
            threading.Thread(target=worker, daemon=True, name='MobiLink-' + name).start()
            ready.append(signal)

        launch('CONTROLLER', controller_serve, self.router, '127.0.0.1', self.cfg.listen_port)
        for config in (() if remote_rsus else self.cfg.rsus):
            endpoints = {item['obu_id']: ('127.0.0.1', self.obu_ports[item['obu_id']])
                         for item in selected_buses}
            node = RSUNode(config, self.cfg.controller_id, '127.0.0.1', self.cfg.listen_port,
                           obu_endpoints=endpoints,
                           sender=self._rsu_to_controller(config.rsu_id),
                           obu_sender=self._rsu_to_obu(config.rsu_id))
            self.rsus[config.rsu_id] = node
            launch(config.rsu_id, rsu_serve, node, '127.0.0.1', config.port)
        for item in ([] if external_obus else selected_buses):
            r = next(r for r in self.cfg.rsus if r.rsu_id == item['rsu_id'])
            decision = ('approve' if item['obu_id'] != 'OBU_1' else
                        {'approved':'approve', 'lost-response':'approve', 'rejected':'reject', 'silent':'silent'}[mode])
            node = OBUNode(item, self.cfg.controller_id, r.rsu_id,
                           simulated_now=self.clock.now(), clock_reader=self.clock.now,
                           state_store=StateStore(db, item['obu_id']),
                           operator_decision=decision, rsu_port=r.port,
                           sender=self._obu_to_rsu(item['obu_id']))
            self.obus[item['obu_id']] = node
            launch(item['obu_id'], obu_serve, node, '127.0.0.1', self.obu_ports[item['obu_id']])
        for signal in ready:
            if not signal.wait(5):
                raise RuntimeError('A TCP node did not start')
        if self.thread_errors:
            raise RuntimeError('; '.join(self.thread_errors))
        self.log('SYSTEM', 'LAB', 'READY', 'External OBU endpoints; waiting for cars' if external_obus else
                 'Python TCP nodes active; bus scenario synthetic', 'system')

    def log(self, kind, sender, receiver, details='', level='normal', dropped=False):
        with self.log_lock:
            self.sequence += 1
            self.events.append({'seq': self.sequence, 'clock': self.clock.now()[11:19],
                                'kind': kind, 'from': sender, 'to': receiver,
                                'details': details, 'level': level, 'dropped': dropped})
            self.events = self.events[-300:]

    def _controller_to_rsu(self, rsu, message):
        self.log(message['type'], 'CONTROLLER', rsu.rsu_id,
                 self._description(message))
        if self.remote_rsus and message['type'] == 'TRANSFER_EVENT':
            expected = f"{rsu.rsu_id} {message['message_id']} TRANSFER_STORED\n".encode()
            with socket.create_connection((rsu.host, rsu.port), timeout=2) as connection:
                connection.sendall(encode_message(message))
                with connection.makefile('rb') as stream:
                    if stream.readline(512) != expected:
                        raise OSError(f"{rsu.rsu_id} did not confirm storage of the transfer event")
            self.log('TRANSFER_STORED', rsu.rsu_id, 'CONTROLLER', message['message_id'])
            return
        return send_to_rsu(rsu, message)

    def _rsu_to_controller(self, rsu_id):
        def send(host, pt, message):
            if (self.mode == 'lost-response' and rsu_id == 'RSU_1'
                    and message['type'] == 'HOLD_RESPONSE'
                    and message['sender_id'] == 'OBU_1' and not self.lost_once):
                self.lost_once = True
                self.log('HOLD_RESPONSE', rsu_id, 'CONTROLLER',
                         'Dropped intentionally before TCP send', 'danger', True)
                return
            self.log(message['type'], rsu_id, 'CONTROLLER', self._description(message))
            return forward_to_controller(host, pt, message)
        return send

    def _rsu_to_obu(self, rsu_id):
        def send(host, pt, message):
            self.log(message['type'], rsu_id, message['receiver_id'], self._description(message))
            return forward_to_controller(host, pt, message)
        return send

    def _obu_to_rsu(self, obu_id):
        def send(host, pt, message):
            r = self.obus[obu_id].rsu_id
            self.log(message['type'], obu_id, r, self._description(message))
            return send_tcp(host, pt, message)
        return send

    @staticmethod
    def _description(message):
        p = message['payload']
        t = message['type']
        if t == 'CAM': return f"Station {p.get('its_station_id')} · {p.get('speed_mps')} m/s"
        if t == 'DENM': return f"New ETA {p['eta'][11:16]} · delay +{p['delay_seconds']//60} min"
        if t == 'BUS_STATUS':
            peers = ', '.join(x['obu_id'] for x in p.get('peer_observations', []))
            return f"Route {p['route_id']} · trip {p['trip_id']}" + (f" · peer received: {peers}" if peers else "")
        if t in ('HOLD_REQUEST', 'HOLD_UPDATE'): return f"Target {p.get('target_obu_id')} · until {p['hold_until'][11:16]}"
        if t == 'HOLD_RESPONSE': return f"Operator decision: {p['decision']}"
        if t == 'TRANSFER_EVENT': return f"Station {p.get('station_id')} · ETA {p['eta'][11:16]}"
        if t == 'HOLD_STATUS_RESPONSE': return f"OBU hold state: {p['state']}"
        if t == 'HOLD_CONTROL_RESPONSE': return f"{p['action']} → {p['decision']}"
        return f"Trip {p.get('trip_id','—')}" if p else ''

    def _request_id(self):
        return next(iter(self.router.active_holds), None) or next(iter(self.router.pending_holds), None)

    def action(self, name: str):
        with self.lock:
            try:
                if name == 'discover':
                    if self.step != 0: return {'ok': False, 'error': 'First step already executed'}
                    for obu in self.obus.values(): obu.announce()
                    await_state(lambda: len(self.router.bus_registry) == 2, 'two relevant bus trips')
                    self.step = 1
                    self.log('DISCOVERY', 'LAB', 'CONTROLLER', 'Two relevant OBU trips registered; OBU3 excluded', 'success')
                elif name == 'delay':
                    if self.step != 1: return {'ok': False, 'error': 'First discover the buses'}
                    message = self.train_messages[0]
                    self.log('DENM', 'TRAIN_1', 'CONTROLLER', self._description(message))
                    send_tcp('127.0.0.1', self.cfg.listen_port, message)
                    await_state(lambda: bool(self.router.active_holds or self.router.pending_holds or self.router.hold_responses),
                                'HOLD request result')
                    if self.mode == 'approved':
                        await_state(lambda: self.obus['OBU_1'].authorized_departure == iso('08:17:00'), 'approved HOLD')
                    self.step = 2
                    self.log('ASSESSMENT', 'CONTROLLER', 'LAB',
                             'Decision based on route, ETA, alternative and passenger impact', 'success')
                elif name == 'handover':
                    if self.step != 2: return {'ok': False, 'error': 'First send the train delay'}
                    self.clock.set(iso('08:13:30'))
                    cfg = next(r for r in self.cfg.rsus if r.rsu_id == 'RSU_2')
                    self.obus['OBU_1'].handover(cfg.rsu_id, cfg.host, cfg.port)
                    await_state(lambda: self.router.bus_registry[('OBU_1','BUS_SIM_1608_001')].get('via_rsu_id') == 'RSU_2',
                                'new OBU route through RSU2')
                    self.step = 3
                    self.log('HANDOVER', 'OBU_1', 'RSU_2', 'Serving RSU changed; current hold requires verification', 'info')
                elif name == 'query':
                    if self.step != 3: return {'ok': False, 'error': 'First perform the handover'}
                    rid = self._request_id()
                    if not rid: return {'ok': False, 'error': 'No hold request to reconcile'}
                    result = self.router.issue_hold_status_query(rid, timestamp=self.clock.now())
                    self.log('HOLD_STATUS_QUERY', 'CONTROLLER', 'RSU_2', result['status'], 'info')
                    if result['status'] != 'STATUS_QUERY_SENT':
                        return {'ok': False, 'error': 'Status query not dispatched: '+result['status']}
                    await_state(lambda: (rid in self.router.active_holds and
                                         self.router.active_holds[rid].get('via_rsu_id') == 'RSU_2' and
                                         rid not in self.router.route_revalidation_required),
                                'HOLD reconfirmation')
                    self.step = 4
                    self.log('RECONFIRMED', 'CONTROLLER', 'LAB', 'OBU evidence received from RSU2', 'success')
                elif name == 'release':
                    if self.step != 4: return {'ok': False, 'error': 'First reconcile the HOLD after handover'}
                    rid = self._request_id()
                    self.clock.set(iso('08:16:00'))
                    result = self.router.issue_hold_control(rid, 'RELEASE', timestamp=self.clock.now())
                    if result['status'] != 'SENT_NOT_ACKNOWLEDGED':
                        return {'ok': False, 'error': 'RELEASE refused: '+result['status']}
                    await_state(lambda: self.router.active_holds[rid]['state'] == 'RELEASED'
                                and self.obus['OBU_1'].authorized_departure == iso('08:16:00'),
                                'confirmed RELEASE')
                    self.step = 5
                    self.log('COMPLETE', 'LAB', 'LAB', 'HOLD released by RSU2 at simulated 08:16', 'success')
                elif name == 'finish':
                    if self.step != 4: return {'ok': False, 'error': 'First reconcile the HOLD after handover'}
                    # Visual demonstration: let the *approved* HOLD expire at its authorized
                    # departure time. We never issue an early RELEASE before passengers
                    # are predicted to reach the stop (08:17).
                    rid = self._request_id()
                    if not rid or self.obus['OBU_1'].authorized_departure != iso('08:17:00'):
                        return {'ok': False, 'error': 'No confirmed departure at 08:17'}
                    self.clock.set(iso('08:17:00'))
                    self.step = 5
                    self.log('SCHEDULED_DEPARTURE', 'OBU_1', 'LAB',
                             'Approved HOLD reached 08:17; simulated bus departure (not measured)', 'success')
                elif name == 'late_eta':
                    if self.step != 2: return {'ok': False, 'error': 'First send the initial delay; use this before handover'}
                    message = self.train_messages[1]
                    self.log('DENM', 'TRAIN_1', 'CONTROLLER', self._description(message))
                    send_tcp('127.0.0.1', self.cfg.listen_port, message)
                    await_state(lambda: len(self.router.train_events) > 0 and
                                self.router.train_events['TRAIN_DELAY_001']['payload']['eta'] == iso('08:15:00'),
                                'updated ETA registered')
                    # Reassessment is performed by the existing ControllerRouter.
                    await_state(lambda: any(h.get('state') == 'CANCELLED' for h in self.router.active_holds.values())
                                and self.obus['OBU_1'].authorized_departure == iso('08:15:00'),
                                'HOLD cancellation confirmed')
                    self.log('REASSESS', 'CONTROLLER', 'LAB', 'Updated ETA processed; inspect lifecycle outcome', 'info')
                    self.step = 6
                else:
                    return {'ok': False, 'error': 'Unknown action'}
                if self.thread_errors:
                    raise RuntimeError('; '.join(self.thread_errors))
                return {'ok': True, 'state': self.state()}
            except Exception as exc:
                self.error = str(exc)
                self.log('ERROR', 'LAB', 'LAB', str(exc), 'danger')
                return {'ok': False, 'error': str(exc), 'state': self.state()}

    def state(self):
        with self.lock:
            events = self.events[-140:]
            buses = []
            for key, obu in self.obus.items():
                registry = self.router.bus_registry.get((key, obu.config['trip_id']))
                hold_status = ('ACTIVE' if obu.active_request_id else 'NONE')
                if obu.authorized_departure != obu.config['departure_time'] and not obu.active_request_id:
                    hold_status = 'RELEASED'
                buses.append({'id': key, 'route': obu.config['route_id'],
                              'direction': obu.config['direction_id'], 'rsu': obu.rsu_id,
                              'registered': registry is not None, 'eligible': registry is not None,
                              'departure': obu.config['departure_time'][11:16],
                              'authorized_departure': obu.authorized_departure[11:16],
                              'occupancy': obu.config['occupancy'], 'hold_state': hold_status,
                              'trip_id': obu.config['trip_id']})
            hold = next(iter(self.router.active_holds.values()), None)
            if hold is None:
                pending = next(iter(self.router.pending_holds.values()), None)
                if pending: hold = {'state': 'PENDING', 'obu_id': pending['payload']['target_obu_id'],
                                    'trip_id': pending['payload']['trip_id'], 'hold_until':pending['payload']['hold_until']}
            decision = (self.router.auto_history[-1] if self.router.auto_history else {})
            selected = decision.get('selected') or {}
            eta = (self.router.train_events['TRAIN_DELAY_001']['payload']['eta'][11:16]
                   if 'TRAIN_DELAY_001' in self.router.train_events else None)
            return {'mode': self.mode, 'step': self.step, 'clock': self.clock.now()[11:19],
                    'events': events, 'message_count': sum(e['kind'] in ('DENM','TRANSFER_EVENT','CAM','BUS_STATUS',
                         'HOLD_REQUEST','HOLD_RESPONSE','HOLD_STATUS_QUERY','HOLD_STATUS_RESPONSE',
                         'RELEASE','HOLD_CONTROL_RESPONSE','HOLD_CANCEL','HOLD_UPDATE') for e in events),
                    'eta': eta, 'buses': buses,
                    'registered_buses': len(self.router.bus_registry),
                    'rsus': [{'id':r.config.rsu_id, 'stops':list(r.config.served_stop_ids),
                              'observed_obus':list(r.cam_registry.keys()),
                              'train_events':len(r.train_events)} for r in self.rsus.values()],
                    'hold': hold,
                    'pending_count': len(self.router.pending_holds),
                    'active_count': sum(v.get('state') == 'ACTIVE' for v in self.router.active_holds.values()),
                    'route_confirmation_required': bool(self.router.route_revalidation_required),
                    'lost_response': self.lost_once,
                    'decision': {'status':decision.get('status'), 'ready_at':decision.get('ready_at', '')[11:16],
                                 'baseline_obu':decision.get('baseline_obu'), 'selected_obu':selected.get('obu_id'),
                                 'hold_seconds':selected.get('hold_seconds'),
                                 'net_passenger_seconds':selected.get('net_passenger_seconds')},
                    'error':self.error}


class PanelTCP:
    """Separate real-local-TCP lab for V6 events and intentionally synthetic buses.

    Every POST /api/rail/delay delivers to this controller via localhost TCP,
    not by calling ControllerRouter.process directly. RSUs and OBUs use the
    existing Phase 9 TCP applications and operator decision engine.
    """
    def __init__(self, rail: RailBridge, *, external_obus=False, allow_unquantified=False, remote_rsus=False, live=False, dual_track=False):
        self.rail = rail
        self.lock = threading.RLock()
        self.live = live
        self.departures = {}
        self.dual_track = dual_track
        self.lab = Lab('approved', scenario_path=ROOT / 'config/infrastructure_oeiras.json' if live else PANEL_SCENARIO,
                       initial_clock='2026-12-02T08:48:00+00:00', external_obus=external_obus, remote_rsus=remote_rsus, live=live,
                       live_clock=rail.clock if live else None)
        self.speed = rail.clock.speed if live else 1
        self.lab.router.config = replace(self.lab.router.config,
            train_ids=frozenset(t['train_id'] for t in rail.dataset()['trains']))
        self.last_dispatch = None
        self.last_message = None
        self.delivery_history = []
        self.ocr_evidence = {}
        self.external_obus = external_obus
        if external_obus:
            self.lab.router.live_ready = self.external_ready
            self.lab.router.decision_policy = replace(self.lab.router.decision_policy,
                    max_status_age_seconds=self.lab.router.decision_policy.max_status_age_seconds * self.speed,
                    allow_unquantified_protection=allow_unquantified)
            self.lab.log('PANEL_BRIDGE','PANEL_V6','LAB','Waiting for two external OBU reports', 'info')
            return
        # OBU1 and OBU2 receive each other's state before V2I registration.
        a,b = (self.lab.obus[k] for k in ("OBU_1","OBU_2"))
        for source,target in ((a,b),(b,a)):
            sid,tid=source.config["obu_id"],target.config["obu_id"]
            source.peer_endpoints[tid]=("127.0.0.1",self.lab.obu_ports[tid])
            target.peer_endpoints[sid]=("127.0.0.1",self.lab.obu_ports[sid])
            message=source.send_peer_status(tid)
            await_state(lambda: target.peer_registry.get(sid,{}).get("message_id")==message["message_id"],
                        "V2V receipt")
            self.lab.log("V2V_STATUS",sid,tid,"Direct TCP status received","success")
        for obu in self.lab.obus.values():
            obu.announce()
        await_state(lambda: len(self.lab.router.bus_registry) >= 2,
                    'V6 TCP buses registered')
        self.lab.log('PANEL_BRIDGE', 'PANEL_V6', 'LAB',
                     'Ready: CP timetable plus synthetic 08:51 and 08:57 buses', 'success')

    def bus_report(self, key, config):
        if not self.live: return self.lab.router.bus_registry.get((key,config["trip_id"]))
        reports=[v for (obu,trip),v in list(self.lab.router.bus_registry.items()) if obu==key]
        return max(reports,key=lambda v:datetime.fromisoformat(v["timestamp"]),default=None)

    def external_ready(self):
        if not self.external_obus:
            return True
        now = datetime.fromisoformat(self.lab.clock.now())
        for key, config in self.lab.external_bus_configs.items():
            message = self.bus_report(key, config)
            if not message or not 0 <= (now-datetime.fromisoformat(message['timestamp'])).total_seconds() <= (6*self.speed if self.live else 300):
                return False
            if self.dual_track and not lane_matches(message['payload'].get('track_lane'), key):
                return False
            peer = 'OBU_2' if key == 'OBU_1' else 'OBU_1'
            if not any(x['obu_id']==peer and 0 <= (now-datetime.fromisoformat(x['timestamp'])).total_seconds() <= (6*self.speed if self.live else 300)
                       for x in message['payload'].get('peer_observations', [])):
                return False
        return True

    def _external_buses(self):
        router = self.lab.router
        buses=[]
        for key, config in self.lab.external_bus_configs.items():
            msg=self.bus_report(key, config)
            p=msg['payload'] if msg else config
            hold=next((v for v in router.active_holds.values() if v['obu_id']==key and v['state']=='ACTIVE' and (not self.live or v['trip_id']==p.get('trip_id'))),None)
            uncertain=any(v['payload']['target_obu_id']==key for v in router.pending_holds.values())
            if self.live and hold and datetime.fromisoformat(hold['hold_until']) <= datetime.fromisoformat(self.lab.clock.now()):
                # Preserve the last confirmed, possibly extended, departure after expiry.
                hold=None
            controls=any(c['payload']['target_obu_id']==key for c in list(router.pending_controls.values()))
            previous=next((h for h in reversed(list(router.active_holds.values()))
                           if h['obu_id']==key and h['trip_id']==p.get('trip_id')),None) if self.live else None
            buses.append({'trip_id':p.get('trip_id'),'reported_at':msg['timestamp'] if msg else None,
                'tracking':p.get('tracking'), 'motion':p.get('motion','OFF'),'pending_control':bool(controls or uncertain),
                'track_lane':p.get('track_lane'),
                'hold_origin_state':previous.get('state') if previous else None,
                'hold_request_id':previous.get('request_id') if previous else None,
                'hold_event_id':previous.get('event_id') if previous else None,
                'obu_id':key,'route_id':p['route_id'],'departure':p.get('departure_time'),
                'authorized_departure':hold['hold_until'] if hold else (previous['hold_until'] if previous else p.get('departure_time')),
                'hold_state':'ACTIVE' if hold else ('UNKNOWN' if uncertain or not msg else 'NONE'),
                'rsu_id':msg.get('via_rsu_id') if msg else config['rsu_id'],
                'registered':bool(msg) and (not self.live or (datetime.fromisoformat(self.lab.clock.now())-datetime.fromisoformat(msg['timestamp'])).total_seconds() <= 6*self.speed),'service_status':p.get('service_status'),'peer_observations':p.get('peer_observations',[]),
                'predicted_stop_arrival':p.get('predicted_stop_arrival')})
        return buses

    def _snapshot(self):
        lab = self.lab
        active = [dict(x) for x in list(lab.router.active_holds.values())]
        return {
            'simulation_clock':lab.clock.now(), 'panel_speed':self.speed,
            'live':self.live,
            'dual_track':self.dual_track,
            'session':self.lab.clock.origin.isoformat() if self.live else None,
            'lanes':DUAL_LANES if self.dual_track else {},
            'ocr_evidence':list(self.ocr_evidence.values())[-50:],
            'mode':'TCP_JSON_EXTERNAL_OBUS' if self.external_obus else 'TCP_JSON_LOCAL_SIMULATION',
            'external_obus_ready':self.external_ready(),
            'bus_timetable_source':'OBU_LIVE_CLOCK_OPERATOR_ESTIMATES' if self.live else 'SYNTHETIC_INTEGRATION_DEMO_NOT_CARRIS_GTFS',
            'train_timetable_source':'OCR_BOARD_CONSENSUS_LIVE' if self.live else 'CP_PUBLISHED_WEEKDAY_SNAPSHOT_NOT_REALTIME',
            'registered_buses':sum(b['registered'] for b in self._external_buses()) if self.live else len(lab.router.bus_registry),
            'buses':self._external_buses() if self.external_obus else [{'obu_id':key,'route_id':node.config['route_id'],
                'departure':node.config['departure_time'],
                'authorized_departure':node.authorized_departure,
                'hold_state':'ACTIVE' if node.active_request_id else 'NONE',
                'rsu_id':node.rsu_id}
                for key,node in lab.obus.items()],
            'rsus':([{'rsu_id':r.rsu_id,'remote':True} for r in lab.cfg.rsus]
                    if lab.remote_rsus else [{'rsu_id':key,'train_events':len(node.train_events),
                     'observed_obus':sorted(node.cam_registry)}
                    for key,node in lab.rsus.items()]),
            'holds':active,
            'last_decision':lab.router.auto_history[-1] if lab.router.auto_history else None,
            'last_dispatch':self.last_dispatch,
            'events':lab.events[-90:],
        }

    def snapshot(self):
        with self.lock:
            return self._snapshot()

    def send(self, train_id: str):
        """Return evidence levels separately: send, controller, RSU, OBU."""
        with self.lock:
            event = self.rail.event(train_id)
            eta = event['payload']['eta']
            if self.external_obus:
                if not self.external_ready() and not self.live:
                    return {'train_id':train_id,'eta':eta,'status':'WAITING_FOR_TWO_EXTERNAL_OBUS',
                            'controller_processed':False,'sent_to_controller':False}
                self.lab.router.auto_hold = True
            if self.live:
                router=self.lab.router
                router.config=replace(router.config,train_ids=router.config.train_ids | {train_id})
            if (not self.live and self.last_dispatch and self.last_dispatch['train_id'] == train_id
                    and self.last_dispatch['eta'] == eta
                    and self.last_dispatch.get('controller_processed')
                    and self.last_message is not None
                    and self.last_message['payload'].get('observation_source') == event['payload'].get('observation_source')):
                return {**self.last_dispatch, 'duplicate_skipped':True}
            # Increment monotonically so RSUs reject neither the new train nor
            # a newer forecast as stale. Time is simulated, not wall-clock.
            ts = self.lab.clock.advance(1)
            event['timestamp'] = ts
            self.lab.log('DENM','PANEL_V6','CONTROLLER', self.lab._description(event))
            try:
                send_tcp('127.0.0.1', self.lab.cfg.listen_port, event)
            except OSError as exc:
                record={'train_id':train_id,'eta':eta,'sent_to_controller':False,
                        'controller_processed':False,'error':str(exc),'status':'TCP_SEND_FAILED'}
                self.last_dispatch=record
                return record
            key=event['payload']['event_id']
            router=self.lab.router
            message_id=event['message_id']
            # A stored event is not evidence that the controller has finished
            # forwarding it or making its automatic decision.
            try:
                await_state(lambda: router.completed(message_id) is not None,
                            'controller completed V6 DENM')
            except (AssertionError, TimeoutError):
                pass
            outcome=router.completed(message_id) or {}
            processed=router.train_events.get(key, {}).get('message_id')==message_id and bool(outcome)
            event_key=(event['payload']['train_trip_id'],key)

            def confirmed_rsus():
                if self.lab.remote_rsus:
                    # In this mode the sender requires a matching TRANSFER_STORED receipt.
                    return list(outcome.get('forwarded_to', ()))
                return [r.config.rsu_id for r in self.lab.rsus.values()
                        if r.train_events.get(event_key, {}).get('payload',{}).get('source_message_id')==message_id]

            forwarded=set(outcome.get('forwarded_to',[]))
            if processed and forwarded:
                try:
                    await_state(lambda: forwarded.issubset(confirmed_rsus()),
                                'all forwarded RSUs stored this V6 TRANSFER_EVENT')
                except (AssertionError, TimeoutError):
                    pass
            decision=outcome.get('automatic_hold',{})
            if decision.get('status')=='AUTO_HOLD_SENT':
                rid=decision.get('dispatch',{}).get('request_id')
                if rid:
                    def response_completed():
                        response=router.hold_responses.get(rid)
                        return bool(response and router.completed(response['message_id']))
                    try:
                        await_state(response_completed,'controller completed OBU hold response',timeout=2.0)
                    except (AssertionError, TimeoutError):
                        pass
            rsus=confirmed_rsus()
            hold=next((h for h in self.lab.router.active_holds.values()
                       if h.get('event_id') == key and h.get('state') == 'ACTIVE'),None)
            result={'train_id':train_id,'eta':eta,'event_id':key,
                    'sent_to_controller':True,
                    'controller_processed':processed,
                    'rsu_confirmed':rsus,
                    'hold_approved_by_simulated_operator':bool(hold),
                    'hold_obu_id':hold['obu_id'] if hold else None,
                    'status':'CONTROLLER_PROCESSED' if processed else 'TCP_SENT_PROCESSING_UNCONFIRMED',
                    'duplicate_skipped':False}
            self.last_dispatch=result
            self.last_message=event
            if self.live:
                self.ocr_evidence.pop(key,None)
                self.ocr_evidence[key]=dict(event_id=key,message_id=message_id,confirmed=rsus if processed else [],
                    cancelled=event['payload'].get('cancelled',False),eta=eta,
                    observed_at=event['payload']['observed_at'])
            self.delivery_history.append(result)
            self.delivery_history=self.delivery_history[-100:]
            return result

    def cancel_when_delay_cleared(self, train_id: str):
        """Send explicit HOLD_CANCEL for a cleared synthetic delay, if active."""
        with self.lock:
            affected=[]
            key='PANEL_SIM_'+train_id
            for rid,hold in list(self.lab.router.active_holds.items()):
                if hold.get('event_id')!=key or hold.get('state')!='ACTIVE':
                    continue
                self.lab.clock.advance(1)
                result=self.lab.router.issue_hold_control(rid,'HOLD_CANCEL',
                    timestamp=self.lab.clock.now(),reason='PANEL_DELAY_CLEARED')
                if result['status']=='SENT_NOT_ACKNOWLEDGED':
                    try:
                        await_state(lambda: self.lab.router.active_holds[rid]['state']=='CANCELLED',
                                    'HOLD_CANCEL response confirmed')
                    except (AssertionError, TimeoutError):
                        pass
                confirmed = self.lab.router.active_holds[rid]['state']=='CANCELLED'
                affected.append({'request_id':rid,
                                 'status':'CANCELLED_CONFIRMED' if confirmed else result['status']})
            self.lab.log('PANEL_CLEAR','PANEL_V6','CONTROLLER',
                         f'Delay cleared for {train_id}; {len(affected)} cancellations')
            self.last_dispatch={'train_id':train_id,'eta':None,
                'status':'DELAY_CLEARED','sent_to_controller':False,
                'controller_processed':False, 'cancel_requests':affected}
            return self.last_dispatch


PANEL_TCP = None
RAIL_APPLY_LOCK = threading.Lock()

LAB = None
LAB_LOCK = threading.Lock()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass
    def respond(self, data, code=200):
        payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)
    def do_GET(self):
        global LAB
        parsed = urlparse(self.path)
        route = parsed.path
        params = parse_qs(parsed.query)
        if route in ('/', '/index.html'):
            blob = (ROOT / 'index.html').read_bytes()
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(blob)))
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
            self.end_headers()
            self.wfile.write(blob)
        elif route == '/lab/':
            blob = (ROOT / ('live_dashboard.html' if PANEL_TCP and PANEL_TCP.live else 'lab_dashboard.html')).read_bytes()
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(blob)))
            self.send_header('Cache-Control','no-store')
            self.end_headers(); self.wfile.write(blob)
            return
        elif route == '/api/lab/status':
            try:
                elapsed = float(params.get('elapsed_s', ['0'])[0])
                offset = float(params.get('bus2_start_s', ['2'])[0])
                network = PANEL_TCP.snapshot() if PANEL_TCP else None
                return self.respond({'ok':True, 'schedule':RAIL.dataset(),
                    'network':network, 'tracking':tracking_snapshot(elapsed, offset, network),
                    'hardware':{'mode':'SUPERVISED_LOCAL_ONLY','remote_motor_control':False,
                                'camera':'VALIDATED_ARRIVAL_CELL_ADAPTER',
                                'multicast':'SOURCE_IMPORTED_NOT_CONNECTED_TO_TCP'}})
            except (ValueError, OSError) as exc:
                return self.respond({'ok':False,'error':str(exc)},400)
        elif route == '/api/tracking':
            try:
                elapsed = float(params.get('elapsed_s', ['0'])[0])
                offset = float(params.get('bus2_start_s', ['2'])[0])
                network = PANEL_TCP.snapshot() if PANEL_TCP else None
                return self.respond(tracking_snapshot(elapsed, offset, network))
            except (ValueError, OSError) as exc:
                return self.respond({'ok': False, 'error': str(exc)}, 400)
        elif route in ('/tracking/', '/calibration/'):
            file = ROOT / ('tracking.html' if route == '/tracking/' else 'calibration/medir_velocidade.html')
            blob = file.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(blob)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers(); self.wfile.write(blob)
            return
        elif route == '/api/shared-schedule':
            # Published CP train times + imported static GTFS, if available.
            try:return self.respond(RAIL.dataset())
            except (OSError,ValueError) as exc:return self.respond({'ok':False,'error':str(exc)},503)
        elif route == '/api/rail/event':
            # Preview event; delivery evidence is only on /api/rail/network.
            try:
                event=RAIL.event(params.get('train_id',[''])[0])
                last=PANEL_TCP.snapshot()['last_dispatch'] if PANEL_TCP else None
                delivered=bool(last and last.get('train_id')==event['sender_id'] and
                               last.get('eta')==event['payload']['eta'] and
                               last.get('controller_processed'))
                if delivered and PANEL_TCP.last_message:
                    event=PANEL_TCP.last_message  # exact transmitted message_id
                return self.respond({'ok':True,'message':event,
                                     'sent_to_controller':delivered,
                                     'message_is_preview':not delivered,
                                     'delivery_evidence':'/api/rail/network'})
            except (ValueError,OSError) as exc:return self.respond({'ok':False,'error':str(exc)},400)
        elif route == '/api/obu/clock':
            if not PANEL_TCP or not PANEL_TCP.external_obus:
                return self.respond({'ok':False,'error':'Start dashboard with --external-obus'},503)
            return self.respond({'ok':True,'now':PANEL_TCP.lab.clock.now(),'mode':'EXTERNAL_OBUS','live':PANEL_TCP.live,'panel_speed':PANEL_TCP.speed,'session':PANEL_TCP.lab.clock.origin.isoformat() if PANEL_TCP.live else None,'departures':PANEL_TCP.departures,'dual_track':PANEL_TCP.dual_track,'lanes':DUAL_LANES if PANEL_TCP.dual_track else {}})
        elif route == '/api/rail/network':
            return self.respond({'ok':True,'network':PANEL_TCP.snapshot() if PANEL_TCP else None})
        elif route.startswith('/painel/'):
            from mimetypes import guess_type
            name = route.removeprefix('/painel/') or 'index.html'
            if name not in {'index.html','app.js','style.css','autocarros.html'}:
                return self.respond({'error':'Not found'},404)
            blob = (ROOT / 'painel' / name).read_bytes()
            if name == 'index.html' and PANEL_TCP and PANEL_TCP.live:
                blob = blob.replace(b'<body>', b'<body data-controller="live">')
            self.send_response(200)
            self.send_header('Content-Type',guess_type(name)[0] or 'application/octet-stream')
            self.send_header('Content-Length',str(len(blob)))
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            self.wfile.write(blob)
            return
        elif route.startswith('/painel-v6/'):
            if PANEL_TCP and PANEL_TCP.live and PANEL_TCP.speed == 3 and route in (
                    '/painel-v6/', '/painel-v6/index.html', '/painel-v6/live.html'):
                self.send_response(302)
                self.send_header('Location', '/painel/')
                self.end_headers()
                return
            # Allowlists: no arbitrary filesystem traversal or remote files.
            from mimetypes import guess_type
            name=route.removeprefix('/painel-v6/') or 'index.html'
            if name not in {'index.html','app.js','style.css','bridge_panel.js','live.html'}:
                return self.respond({'ok':False,'error':'Not found'},404)
            file=ROOT/'painel_v6_integrado'/name
            if not file.is_file():return self.respond({'ok':False,'error':'Not found'},404)
            blob=file.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type',guess_type(name)[0] or 'application/octet-stream')
            self.send_header('Content-Length',str(len(blob)))
            self.send_header('Cache-Control','no-store')
            self.end_headers();self.wfile.write(blob)
            return
        elif route == '/api/scenarios':
            items=[]
            for key,(source,directory) in EVALUATION_PROFILES.items():
                config=json.loads(source.read_text(encoding='utf-8'))
                meta=config.get('scenario_metadata',{})
                items.append({'id':key,'label':meta.get('display_name',key),
                              'status':meta.get('status','SYNTHETIC_LABORATORY_DEMONSTRATION'),
                              'reference_date':meta.get('reference_date','2026-11-23'),
                              'train_arrival':config['train']['scheduled_arrival'],
                              'class_start':meta.get('class_start','2026-11-23T09:30:00+00:00'),
                              'buses':[{'route':b['route_id'],'stop':b['stop_id'],
                                  'departure':b['departure_time'],'arrival':b['destination_arrival_time'],
                                  'status':b['service_status']} for b in config['obus']],
                              'notes':meta.get('notes','Synthetic training scenario')})
            return self.respond({'ok':True,'scenarios':items,'visual_demo':'demo'})
        elif route == '/api/evaluation':
            profile = params.get('scenario',['pilot'])[0]
            if profile not in EVALUATION_PROFILES:
                return self.respond({'ok':False,'error':'Unknown evaluation scenario'},400)
            file = EVALUATION_PROFILES[profile][1] / 'evaluation_summary.json'
            if not file.exists():
                return self.respond({'ok':False, 'error':'No evaluation yet. Run Phase 11 first.'}, 404)
            self.respond({'ok':True, 'summary': json.loads(file.read_text(encoding='utf-8'))})
        elif route.startswith('/results/'):
            from mimetypes import guess_type
            allowed = {'evaluation_runs.csv', 'evaluation_summary.json', 'comparison_rates.png',
                       'comparison_rates.svg', 'waiting_time.png','waiting_time.svg',
                       'delay_sensitivity.png','delay_sensitivity.svg',
                       'hold_outcomes.png','hold_outcomes.svg','latency_loopback.json','PRISM_Phase11_Results.tex'}
            suffix=route.removeprefix('/results/')
            if suffix.startswith('oeiras_official_gtfs/'):
                parent=EVAL_DIR / 'oeiras_official_gtfs'
                fname=suffix.removeprefix('oeiras_official_gtfs/')
            elif suffix.startswith('oeiras_pilot/'):
                parent=EVAL_DIR / 'oeiras_pilot'
                fname=suffix.removeprefix('oeiras_pilot/')
            else:
                parent=EVAL_DIR
                fname=suffix
            if fname not in allowed:
                return self.respond({'ok':False,'error':'Not found'},404)
            file = parent / fname
            if not file.is_file():
                return self.respond({'ok':False,'error':'Not found'},404)
            data = file.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', (guess_type(fname)[0] or 'application/octet-stream'))
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)
        elif route == '/api/state':
            self.respond(LAB.state())
        elif route == '/api/health':
            self.respond({'ok':True, 'backend':'Phase 9 Python TCP nodes', 'nodes': 7, 'simulation':True, 'ui_version':'visual-v2-oeiras-hybrid' })
        else:
            self.respond({'ok':False, 'error':'Not found'}, 404)
    def do_POST(self):
        global LAB
        parsed = urlparse(self.path)
        route = parsed.path
        params = parse_qs(parsed.query)
        size = int(self.headers.get('Content-Length','0'))
        if size < 0 or size > 4096:
            return self.respond({'ok':False, 'error':'Request too large'}, 413)
        try:
            data = json.loads(self.rfile.read(size) or b'{}')
        except ValueError:
            return self.respond({'ok':False, 'error':'Invalid JSON'}, 400)
        if not isinstance(data, dict):
            return self.respond({'ok':False,'error':'Expected a JSON object'},400)
        if route == '/api/cooperative':
            try:
                return self.respond({'ok':True, **run_cooperative(data)})
            except (ValueError, OSError, RuntimeError) as exc:
                return self.respond({'ok':False,'error':str(exc)},400)
        if route == '/api/rail/live-observation':
            if not isinstance(RAIL,LiveRail): return self.respond({'ok':False,'error':'Live mode required'},409)
            with RAIL_APPLY_LOCK:
                try:
                    train=RAIL.observe(data)
                    delivery=PANEL_TCP.send(train['train_id'])
                    return self.respond({'ok':True,'train':train,'delivery':delivery})
                except (ValueError,OSError) as exc:
                    return self.respond({'ok':False,'error':str(exc)},400)
        if route in ('/api/rail/delay','/api/rail/observation'):
            if isinstance(RAIL,LiveRail): return self.respond({'ok':False,'error':'Live mode accepts OCR observations only'},409)
            with RAIL_APPLY_LOCK:
                try:
                    if route == '/api/rail/observation':
                        obs=validate_observation(RAIL.dataset(), data)
                        train=RAIL.set_delay(obs['train_id'],obs['delay_minutes'],
                            observation_source=obs['observation_source'],observed_at=obs['observed_at'])
                    else:
                        train=RAIL.set_delay(data.get('train_id'),data.get('delay_minutes'))
                    if PANEL_TCP is not None:
                        delivery=(PANEL_TCP.send(train['train_id']) if train['delay_minutes']>0
                                  else PANEL_TCP.cancel_when_delay_cleared(train['train_id']))
                    else:
                        delivery={'status':'TCP_NETWORK_UNAVAILABLE','sent_to_controller':False,
                                  'controller_processed':False}
                except (ValueError,OSError) as exc:
                    return self.respond({'ok':False,'error':str(exc)},400)
                return self.respond({'ok':True,'train':train,'simulation_only':True,
                                     'delivery':delivery})
        if route == '/api/evaluate':
            profile=data.get('scenario','pilot')
            if profile not in EVALUATION_PROFILES:
                return self.respond({'ok':False,'error':'Unknown evaluation scenario'},400)
            scenario_file,result_dir=EVALUATION_PROFILES[profile]
            runs = data.get('runs',500)
            seed = data.get('seed',42)
            if type(runs) is not int or not 50<=runs<=2000 or type(seed) is not int or not 0<=seed<=1000000:
                return self.respond({'ok':False, 'error':'Use 50–2000 scenarios and a seed from 0 to 1000000.'},400)
            with EVAL_LOCK:
                try:
                    _,summary = run_evaluation(runs=runs,seed=seed,
                                               output_dir=result_dir, scenario_path=scenario_file)
                    try:
                        from plots import plot_all
                        plot_all(result_dir)
                        figures=True
                    except ImportError:
                        figures=False
                        for suffix in ('png', 'svg'):
                            for stem in ('comparison_rates','waiting_time','delay_sensitivity','hold_outcomes'):
                                (result_dir / (stem+'.'+suffix)).unlink(missing_ok=True)
                    from report_phase11 import main as write_prism_results
                    write_prism_results(result_dir)
                except Exception as exc:
                    return self.respond({'ok':False, 'error':str(exc)},500)
            return self.respond({'ok':True,'summary':summary,'figures':figures,'scenario':profile})
        if route == '/api/reset':
            mode = data.get('mode','approved')
            if mode not in ('approved','lost-response','rejected','silent'):
                return self.respond({'ok':False, 'error':'Invalid mode'},400)
            with LAB_LOCK:
                LAB = Lab(mode)
            return self.respond({'ok':True, 'state': LAB.state()})
        if route == '/api/action':
            action = data.get('action')
            if not isinstance(action,str):
                return self.respond({'ok':False, 'error':'Invalid action'},400)
            result = LAB.action(action)
            return self.respond(result, 200 if result['ok'] else 409)
        return self.respond({'ok':False, 'error':'Not found'},404)


def main():
    global LAB, PANEL_TCP, RAIL
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=0, help='HTTP port; 0 selects an available port automatically')
    parser.add_argument('--open-browser',action='store_true', help='Open this instance in the default browser')
    parser.add_argument('--external-obus',action='store_true',help='Use physical Pi OBUs via trusted LAN/SSH; no virtual substitutes')
    parser.add_argument('--protect-without-alternative',action='store_true',help='Opt in to bounded unquantified protection in external mode')
    parser.add_argument('--remote-rsus', action='store_true',
                        help='Use separate Pi RSUs via SSH on ports 8771-8773; listen on controller port 8765')
    parser.add_argument('--first-departure-in', type=int, help='Timetable seconds to P4; coordinated runs use the next full minute')
    parser.add_argument('--interval', type=int, default=300, help='Seconds between OBU departures')
    parser.add_argument('--panel-speed', type=int, choices=(1,3), default=1, help='Timetable rate. Departure offsets and interval are timetable seconds')
    parser.add_argument('--live',action='store_true',help='Wall clock and dynamically discovered train services from OCR')
    parser.add_argument('--dual-track',action='store_true',help='Explicit two physically separated lanes; both OBUs must declare their assigned lane')
    args = parser.parse_args()
    if args.live and not args.external_obus: parser.error('--live requires --external-obus')
    if args.dual_track and not args.live: parser.error('--dual-track requires --live --external-obus')
    if args.dual_track and args.interval < 1: parser.error('--dual-track interval must be positive')
    if not args.live and args.panel_speed != 1:
        parser.error("--panel-speed 3 requires --live")
    if args.live: RAIL=LiveRail(speed=args.panel_speed)
    if args.remote_rsus and not args.external_obus:
        parser.error('--remote-rsus requires --external-obus')
    LAB = None if args.live else Lab()
    PANEL_TCP = PanelTCP(RAIL,external_obus=args.external_obus,allow_unquantified=args.protect_without_alternative,remote_rsus=args.remote_rsus,live=args.live,dual_track=args.dual_track)
    # The OCR board only displays HH:MM. Align both departures to the same
    # minute grid; no train, delay or ETA enters the controller here.
    if args.live and (args.interval == 300 or args.dual_track) and (args.first_departure_in is None or args.first_departure_in >= 300):
        start = RAIL.clock.origin.replace(second=0, microsecond=0)
        lead = args.first_departure_in if args.first_departure_in is not None else 600
        first = start + timedelta(minutes=lead // 60 + 1)
        PANEL_TCP.departures = {
            'OBU_1': first.isoformat(),
            'OBU_2': (first + timedelta(seconds=args.interval)).isoformat(),
        }
    elif args.first_departure_in is not None:
        if not args.live or args.first_departure_in < 15 or args.interval < 1:
            parser.error('Shared timetable requires --live, lead >=15 and interval >=1')
        now = datetime.fromisoformat(RAIL.clock.now())
        PANEL_TCP.departures = {
            f'OBU_{i+1}': (now + timedelta(seconds=args.first_departure_in+i*args.interval)).isoformat()
            for i in range(2)
        }
    with ThreadingHTTPServer(('127.0.0.1',args.port), Handler) as server:
        port = server.server_address[1]
        url = f'http://127.0.0.1:{port}/lab/'
        print(f'\nMobiLink VISUAL Oeiras Hybrid / Phase 12 TCP bridge: {url}\n' +
              (f'Live OCR, timetable x{args.panel_speed}, panel http://127.0.0.1:{port}/painel/.\n' if args.live else 'Uses real local Python/TCP Phase 9 nodes; simulated times, trains and buses.\n') +
              'Press Ctrl+C to close.\n', flush=True)
        if args.open_browser:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try: server.serve_forever()
        except KeyboardInterrupt: pass

if __name__ == '__main__':
    main()
