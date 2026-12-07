"""MobiLink interactive lab dashboard backed by actual Phase 9 Python TCP nodes.

Run: python web_dashboard.py --port 8000
Browse: http://127.0.0.1:8000
No external Python dependencies or live transport-operator connections.
"""
from __future__ import annotations
import argparse
import json
import socket
import tempfile
import webbrowser
import threading
import time
from dataclasses import replace
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from controller import ControllerRouter, load_controller_config, load_decision_policy, serve as controller_serve, send_to_rsu
from obu_app import OBUNode, send_tcp, serve as obu_serve
from rsu_app import RSUNode, forward_to_controller, serve as rsu_serve
from sim_clock import SimulationClock
from state_store import StateStore
from demo_phase7_check import iso, port, await_state
from train_sim import build_denm_events

ROOT = Path(__file__).parent
SCENARIO = ROOT / 'config' / 'scenario_oeiras_handover.json'


class Lab:
    def __init__(self, mode: str = 'approved'):
        if mode not in ('approved', 'lost-response', 'rejected', 'silent'):
            raise ValueError('Invalid scenario mode')
        self.mode = mode
        self.lock = threading.RLock()
        self.log_lock = threading.RLock()
        self.events = []
        self.sequence = 0
        self.step = 0
        self.error = ''
        self.lost_once = False
        self.work = tempfile.TemporaryDirectory(prefix='mobilink-interactive-')
        self.clock = SimulationClock(Path(self.work.name) / 'clock.json')
        self.clock.set(iso('08:12:50'))
        scenario = json.loads(SCENARIO.read_text(encoding='utf-8'))
        self.train_messages = build_denm_events(scenario)
        orig = load_controller_config(SCENARIO)
        self.cfg = replace(orig, listen_port=port(), rsus=tuple(replace(r, port=port()) for r in orig.rsus))
        self.obu_ports = {x['obu_id']: port() for x in scenario['obus']}
        db = Path(self.work.name) / 'state.sqlite'
        self.thread_errors = []
        self.router = ControllerRouter(self.cfg, auto_hold=True,
                                       decision_policy=load_decision_policy(SCENARIO),
                                       clock_reader=self.clock.now,
                                       sender=self._controller_to_rsu,
                                       state_store=StateStore(db, self.cfg.controller_id))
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
        for config in self.cfg.rsus:
            endpoints = {item['obu_id']: ('127.0.0.1', self.obu_ports[item['obu_id']])
                         for item in scenario['obus']}
            node = RSUNode(config, self.cfg.controller_id, '127.0.0.1', self.cfg.listen_port,
                           obu_endpoints=endpoints,
                           sender=self._rsu_to_controller(config.rsu_id),
                           obu_sender=self._rsu_to_obu(config.rsu_id))
            self.rsus[config.rsu_id] = node
            launch(config.rsu_id, rsu_serve, node, '127.0.0.1', config.port)
        for item in scenario['obus']:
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
        self.log('SYSTEM', 'LAB', 'READY', 'Python TCP nodes active; all timetable data simulated', 'system')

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
        if t == 'BUS_STATUS': return f"Route {p['route_id']} · trip {p['trip_id']}"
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
        route = urlparse(self.path).path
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
        elif route == '/api/state':
            self.respond(LAB.state())
        elif route == '/api/health':
            self.respond({'ok':True, 'backend':'Phase 9 Python TCP nodes', 'nodes': 7, 'simulation':True, 'ui_version':'visual-v2'})
        else:
            self.respond({'ok':False, 'error':'Not found'}, 404)
    def do_POST(self):
        global LAB
        route = urlparse(self.path).path
        size = int(self.headers.get('Content-Length','0'))
        if size > 4096:
            return self.respond({'ok':False, 'error':'Request too large'}, 413)
        try:
            data = json.loads(self.rfile.read(size) or b'{}')
        except ValueError:
            return self.respond({'ok':False, 'error':'Invalid JSON'}, 400)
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
    global LAB
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=0, help='HTTP port; 0 selects an available port automatically')
    parser.add_argument('--open-browser',action='store_true', help='Open this instance in the default browser')
    args = parser.parse_args()
    LAB = Lab()
    with ThreadingHTTPServer(('127.0.0.1',args.port), Handler) as server:
        port = server.server_address[1]
        url = f'http://127.0.0.1:{port}/?version=visual-v2'
        print(f'\nMobiLink VISUAL v2: {url}\n'
              'Uses real local Python/TCP Phase 9 nodes; simulated times, trains and buses.\n'
              'Press Ctrl+C to close.\n', flush=True)
        if args.open_browser:
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try: server.serve_forever()
        except KeyboardInterrupt: pass

if __name__ == '__main__':
    main()
