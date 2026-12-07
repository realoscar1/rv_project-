"""Phase 8 TCP demo: lost HOLD_RESPONSE + controller/OBU restart + reconciliation.

All components use the same atomic simulation clock file, and controller/OBU
snapshots are stored in SQLite. The 1st HOLD_RESPONSE is dropped deliberately.
Only a subsequent status query can confirm the original authorized wait.
"""
from __future__ import annotations

import json
import socket
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from controller import ControllerRouter, load_controller_config, load_decision_policy, serve as controller_serve
from obu_app import OBUNode, send_tcp, serve as obu_serve
from rsu_app import RSUNode, serve as rsu_serve
from state_store import StateStore
from sim_clock import SimulationClock
from train_sim import DEFAULT_SCENARIO
from demo_phase7_check import await_state, denm, iso, port


def run() -> dict:
    with tempfile.TemporaryDirectory(prefix='mobilink-phase8-') as directory:
        base = Path(directory)
        clock = SimulationClock(base / 'clock.json')
        clock.set(iso('08:12:50'))
        db = base / 'journal.sqlite'
        cfg_orig = load_controller_config(DEFAULT_SCENARIO)
        scenario = json.loads(DEFAULT_SCENARIO.read_text(encoding='utf-8'))
        cfg = replace(cfg_orig, listen_port=port(),
                      rsus=tuple(replace(r, port=port()) for r in cfg_orig.rsus))
        router = ControllerRouter(cfg, auto_hold=True,
                                  decision_policy=load_decision_policy(DEFAULT_SCENARIO),
                                  simulated_now=clock.now(), clock_reader=clock.now,
                                  state_store=StateStore(db, 'CONTROLLER'))
        bus_ports = {item['obu_id']: port() for item in scenario['obus']}
        nodes = {}
        obu_threads = {}
        rsus = {}
        drops = {'initial_response': 0}
        all_threads: list[threading.Thread] = []

        def launch(fn, *args, **kwargs):
            ready = threading.Event()
            thread = threading.Thread(target=fn, args=args,
                                      kwargs={**kwargs, 'ready': ready}, daemon=True)
            thread.start()
            all_threads.append(thread)
            if not ready.wait(4):
                raise AssertionError('TCP server failed to start')
            return thread

        controller_thread = launch(controller_serve, router, '127.0.0.1', cfg.listen_port, 1)
        for rsu in cfg.rsus:
            endpoints = {item['obu_id']: ('127.0.0.1', bus_ports[item['obu_id']])
                         for item in scenario['obus'] if item['rsu_id'] == rsu.rsu_id}
            def forward(host, target_port, message):
                if (message['type'] == 'HOLD_RESPONSE' and
                        message['sender_id'] == 'OBU_1' and drops['initial_response'] == 0):
                    drops['initial_response'] = 1
                    raise OSError('deliberate dropped HOLD_RESPONSE for Phase 8 test')
                return send_tcp(host, target_port, message)
            rsu_node = RSUNode(rsu, cfg.controller_id, '127.0.0.1', cfg.listen_port,
                               sender=forward, obu_endpoints=endpoints)
            rsus[rsu.rsu_id] = rsu_node
            launch(rsu_serve, rsu_node, '127.0.0.1', rsu.port)

        for item in scenario['obus']:
            r = next(x for x in cfg.rsus if x.rsu_id == item['rsu_id'])
            obu_store = StateStore(db, item['obu_id'])
            node = OBUNode(item, cfg.controller_id, r.rsu_id,
                           simulated_now=clock.now(), clock_reader=clock.now,
                           state_store=obu_store,
                           operator_decision='approve' if item['obu_id']=='OBU_1' else 'reject',
                           rsu_port=r.port)
            nodes[item['obu_id']] = node
            # The target OBU exits after handling its initial HOLD_REQUEST.
            obu_threads[item['obu_id']] = launch(
                obu_serve, node, '127.0.0.1', bus_ports[item['obu_id']],
                1 if item['obu_id'] == 'OBU_1' else 0)

        for node in nodes.values():
            node.announce()
        await_state(lambda: len(router.bus_registry) == 2, 'two candidate OBU status records')
        send_tcp('127.0.0.1', cfg.listen_port, denm('08:14:00', '08:11:00'))
        await_state(lambda: drops['initial_response'] == 1, 'intentional lost HOLD_RESPONSE')
        await_state(lambda: len(router.pending_holds) == 1, 'controller pending hold')
        assert not router.active_holds, 'Controller must not assume approval'
        request_id = next(iter(router.pending_holds))
        assert nodes['OBU_1'].authorized_departure == iso('08:17:00')
        controller_thread.join(timeout=4)
        if controller_thread.is_alive():
            raise AssertionError('Original controller did not exit before restart')
        # The target OBU also stops after its initial request: restart with the same DB.
        obu_threads['OBU_1'].join(timeout=3)
        if obu_threads['OBU_1'].is_alive():
            raise AssertionError('Original OBU still running at restart')
        original_obu = nodes['OBU_1']
        target_cfg = original_obu.config
        recovered_obu = OBUNode(target_cfg, cfg.controller_id, 'RSU_1',
                                simulated_now=clock.now(), clock_reader=clock.now,
                                state_store=StateStore(db, 'OBU_1'), rsu_port=rsus['RSU_1'].config.port)
        assert recovered_obu.active_request_id == request_id
        assert recovered_obu.authorized_departure == iso('08:17:00')
        # The original OBU server has already processed its one request.
        launch(obu_serve, recovered_obu, '127.0.0.1', bus_ports['OBU_1'])
        clock.set(iso('08:13:30'))
        recovered_controller = ControllerRouter(
            cfg, auto_hold=True, decision_policy=load_decision_policy(DEFAULT_SCENARIO),
            simulated_now=clock.now(), clock_reader=clock.now,
            state_store=StateStore(db, 'CONTROLLER'))
        assert request_id in recovered_controller.pending_holds
        assert not recovered_controller.active_holds
        launch(controller_serve, recovered_controller, '127.0.0.1', cfg.listen_port)
        query = recovered_controller.issue_hold_status_query(request_id,
                                                              timestamp=clock.now(),
                                                              query_id='query-recovery-001')
        assert query['status'] == 'STATUS_QUERY_SENT', query
        await_state(lambda: request_id in recovered_controller.active_holds,
                    'reconciled approved wait', timeout=5)
        assert recovered_controller.active_holds[request_id]['state'] == 'ACTIVE'
        assert recovered_controller.active_holds[request_id]['hold_until'] == iso('08:17:00')
        assert recovered_controller.hold_responses[request_id]['type'] == 'HOLD_STATUS_RESPONSE'
        await_state(lambda: request_id in rsus['RSU_1'].approved_holds,
                    'RSU recovered approved routing state')
        # Confirm that a reconciled approval can still be released safely.
        clock.set(iso('08:16:00'))
        release = recovered_controller.issue_hold_control(
            request_id, 'RELEASE', timestamp=clock.now(), reason='TRANSFER_COMPLETE')
        assert release['status'] == 'SENT_NOT_ACKNOWLEDGED', release
        await_state(lambda: recovered_controller.active_holds[request_id]['state'] == 'RELEASED',
                    'release after reconciliation')
        assert recovered_obu.authorized_departure == iso('08:16:00')
        # Verify another restart retains both status evidence and lifecycle state.
        again = ControllerRouter(cfg, auto_hold=True,
                                 decision_policy=load_decision_policy(DEFAULT_SCENARIO),
                                 simulated_now=clock.now(), clock_reader=clock.now,
                                 state_store=StateStore(db, 'CONTROLLER'))
        assert again.active_holds[request_id]['state'] == 'RELEASED'
        assert len(StateStore(db, 'CONTROLLER').history()) > 1
        return {'lost_initial_response': drops['initial_response'] == 1,
                'controller_never_assumed_approval': True,
                'recovered_controller': True, 'recovered_obu': True,
                'query_id': query['query_id'],
                'reconciled_status': 'RECONCILED_ACTIVE',
                'release_after_reconciliation': True,
                'final_state': again.active_holds[request_id]['state'],
                'authorized_departure': again.active_holds[request_id]['hold_until'],
                'journal_events': len(StateStore(db, 'CONTROLLER').history())}


if __name__ == '__main__':
    print('PHASE8 RESULT', json.dumps(run(), ensure_ascii=False), flush=True)
    print('PHASE8 TCP DEMO: PASS', flush=True)
