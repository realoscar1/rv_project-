"""Phase 7 local TCP demo: DENM update -> HOLD_UPDATE/CANCEL and operator response.

No ETSI/G5 packet encoding or live transit data is used.
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from dataclasses import replace

from controller import ControllerRouter, load_controller_config, load_decision_policy, serve as controller_serve
from obu_app import OBUNode, send_tcp, serve as obu_serve
from rsu_app import RSUNode, serve as rsu_serve
from train_sim import DEFAULT_SCENARIO
from protocol import make_message

DAY = '2026-11-23'
def iso(clock: str) -> str:
    return f'{DAY}T{clock}+00:00'

def port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]

def await_state(predicate, what: str, timeout: float = 4.0):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(.015)
    raise AssertionError(f'Timed out waiting for {what}')

def denm(eta: str, timestamp: str) -> dict:
    from datetime import datetime
    delay = int((datetime.fromisoformat(iso(eta)) - datetime.fromisoformat(iso('08:10:00'))).total_seconds())
    return make_message('DENM', sender_id='TRAIN_1', receiver_id='CONTROLLER',
                        timestamp=iso(timestamp),
                        payload={'event_id': 'TRAIN_DELAY_001', 'train_trip_id': 'CP_SIM_001',
                                 'station_id': 'OEIRAS', 'eta': iso(eta), 'delay_seconds': delay})

def run(mode: str) -> dict:
    scenario = json.loads(DEFAULT_SCENARIO.read_text(encoding='utf-8'))
    original = load_controller_config(DEFAULT_SCENARIO)
    rsu_cfgs = tuple(replace(r, port=port()) for r in original.rsus)
    cfg = replace(original, listen_port=port(), rsus=rsu_cfgs)
    router = ControllerRouter(cfg, auto_hold=True,
                              decision_policy=load_decision_policy(DEFAULT_SCENARIO),
                              simulated_now=iso('08:12:50'))
    bus_ports = {item['obu_id']: port() for item in scenario['obus']}
    nodes = {}
    rsus = {}
    ready = []

    def launch(fn, *args):
        signal = threading.Event()
        t = threading.Thread(target=fn, args=args, kwargs={'ready':signal}, daemon=True)
        t.start()
        ready.append(signal)

    launch(controller_serve, router, '127.0.0.1', cfg.listen_port)
    for r in rsu_cfgs:
        endpoints = {item['obu_id']:('127.0.0.1',bus_ports[item['obu_id']])
                     for item in scenario['obus'] if item['rsu_id'] == r.rsu_id}
        node = RSUNode(r,cfg.controller_id,'127.0.0.1',cfg.listen_port,obu_endpoints=endpoints)
        rsus[r.rsu_id] = node
        launch(rsu_serve,node,'127.0.0.1',r.port)
    for item in scenario['obus']:
        r = next(x for x in rsu_cfgs if x.rsu_id == item['rsu_id'])
        node = OBUNode(item, cfg.controller_id, r.rsu_id,
                       simulated_now=iso('08:13:00'),
                       operator_decision='approve' if item['obu_id']=='OBU_1' else 'reject',
                       rsu_port=r.port)
        nodes[item['obu_id']] = node
        launch(obu_serve,node,'127.0.0.1',bus_ports[item['obu_id']])
    for signal in ready:
        if not signal.wait(3):
            raise RuntimeError('TCP server did not start')
    for node in nodes.values():
        node.announce()
    await_state(lambda: len(router.bus_registry) == 2, 'two candidate buses')
    send_tcp('127.0.0.1',cfg.listen_port,denm('08:14:00','08:11:00'))
    await_state(lambda: len(router.active_holds)==1, 'first authorized hold')
    rid = next(iter(router.active_holds))
    assert nodes['OBU_1'].authorized_departure == iso('08:17:00')

    router.simulated_now = iso('08:13:30')
    for node in nodes.values():
        node.simulated_now = iso('08:13:30')
    if mode == 'cancel':
        send_tcp('127.0.0.1',cfg.listen_port,denm('08:15:00','08:13:20'))
        await_state(lambda: router.active_holds[rid]['state']=='CANCELLED','cancel confirmation')
        assert nodes['OBU_1'].authorized_departure == iso('08:15:00')
        result = 'CANCELLED'
    elif mode in ('update','reject-update'):
        if mode == 'reject-update':
            nodes['OBU_1'].operator_decision = 'reject'
        send_tcp('127.0.0.1',cfg.listen_port,denm('08:13:30','08:13:20'))
        await_state(lambda: len(router.control_responses)==1,'updated hold response')
        expected = iso('08:17:00') if mode=='reject-update' else iso('08:16:30')
        assert nodes['OBU_1'].authorized_departure == expected
        result = 'UPDATE_REJECTED' if mode=='reject-update' else 'UPDATED'
    else:
        router.simulated_now = iso('08:16:00')
        nodes['OBU_1'].simulated_now = iso('08:16:00')
        out = router.issue_hold_control(rid,'RELEASE',timestamp=iso('08:16:00'),reason='TRANSFER_COMPLETE')
        assert out['status'] == 'SENT_NOT_ACKNOWLEDGED'
        await_state(lambda: router.active_holds[rid]['state']=='RELEASED','release confirmation')
        assert nodes['OBU_1'].authorized_departure == iso('08:16:00')
        result = 'RELEASED'
    assert not rsus['RSU_3'].approved_holds
    assert nodes['OBU_2'].authorized_departure == iso('08:20:00')
    return {'mode':mode, 'result':result,
            'OBU_1_departure':nodes['OBU_1'].authorized_departure,
            'controller_state':router.active_holds[rid]['state'],
            'operator_confirmations':len(router.control_responses),
            'OBU_2_unchanged': True, 'RSU_3_not_used': True}

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--scenario',choices=('cancel','update','reject-update','release','all'),default='all')
    mode = parser.parse_args().scenario
    modes = ('cancel','update','reject-update','release') if mode=='all' else (mode,)
    for item in modes:
        print('PHASE7 RESULT',json.dumps(run(item)),flush=True)
    print('PHASE7 TCP DEMO: PASS',flush=True)
    return 0

if __name__=='__main__':
    raise SystemExit(main())
