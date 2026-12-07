"""Phase 9 integration: TCP roaming between overlapping RSUs and message loss.

Modes:
  approved      - approved HOLD is reconfirmed after OBU_1 moves RSU1 -> RSU2
  lost-response - initial HOLD_RESPONSE is dropped, then recovered via RSU2
No true ETSI CAM/DENM radio messages are transmitted.
"""
from __future__ import annotations
import argparse
import json
import tempfile
import threading
from dataclasses import replace
from pathlib import Path

from controller import ControllerRouter, load_controller_config, load_decision_policy, serve as controller_serve
from fault_injection import DropOnce
from obu_app import OBUNode, send_tcp, serve as obu_serve
from rsu_app import RSUNode, forward_to_controller, serve as rsu_serve
from sim_clock import SimulationClock
from state_store import StateStore
from demo_phase7_check import await_state, denm, iso, port

SCENARIO = Path(__file__).parent / 'config' / 'scenario_oeiras_handover.json'


def run(mode='approved'):
    if mode not in ('approved', 'lost-response'):
        raise ValueError('Unknown demo mode')
    with tempfile.TemporaryDirectory(prefix='mobilink-phase9-') as folder:
        root = Path(folder)
        clock = SimulationClock(root / 'clock.json')
        clock.set(iso('08:12:50'))
        scenario = json.loads(SCENARIO.read_text(encoding='utf-8'))
        base = load_controller_config(SCENARIO)
        cfg = replace(base, listen_port=port(),
                      rsus=tuple(replace(r, port=port()) for r in base.rsus))
        db = root / 'journal.sqlite'
        controller = ControllerRouter(cfg, auto_hold=True,
                                      decision_policy=load_decision_policy(SCENARIO),
                                      clock_reader=clock.now,
                                      state_store=StateStore(db, cfg.controller_id))
        port_by_obu = {item['obu_id']: port() for item in scenario['obus']}
        rsu_nodes, obu_nodes = {}, {}
        thread_errors = []
        ready_signals = []
        packet_loss = DropOnce(forward_to_controller, {'HOLD_RESPONSE'}, {'OBU_1'})

        def launch(name, fn, *args):
            ready = threading.Event()
            def worker():
                try:
                    fn(*args, ready=ready)
                except Exception as exc:
                    thread_errors.append((name, str(exc)))
                    ready.set()
            thread = threading.Thread(target=worker, name=name, daemon=True)
            thread.start()
            ready_signals.append(ready)

        launch('controller', controller_serve, controller, '127.0.0.1', cfg.listen_port)
        for r in cfg.rsus:
            endpoints = {item['obu_id']: ('127.0.0.1', port_by_obu[item['obu_id']])
                         for item in scenario['obus']}
            rsu = RSUNode(r, cfg.controller_id, '127.0.0.1', cfg.listen_port,
                          obu_endpoints=endpoints,
                          sender=packet_loss if (mode == 'lost-response' and r.rsu_id == 'RSU_1')
                          else forward_to_controller)
            rsu_nodes[r.rsu_id] = rsu
            launch(r.rsu_id, rsu_serve, rsu, '127.0.0.1', r.port)
        for item in scenario['obus']:
            r = next(x for x in cfg.rsus if x.rsu_id == item['rsu_id'])
            obu = OBUNode(item, cfg.controller_id, r.rsu_id,
                          simulated_now=clock.now(), clock_reader=clock.now,
                          state_store=StateStore(db, item['obu_id']),
                          operator_decision='approve' if item['obu_id'] == 'OBU_1' else 'reject',
                          rsu_port=r.port)
            obu_nodes[item['obu_id']] = obu
            launch(item['obu_id'], obu_serve, obu, '127.0.0.1', port_by_obu[item['obu_id']])
        for ready in ready_signals:
            if not ready.wait(timeout=5):
                raise AssertionError('TCP component did not start')
        if thread_errors:
            raise AssertionError(f'TCP thread errors: {thread_errors}')
        for obu in obu_nodes.values():
            obu.announce()
        await_state(lambda: len(controller.bus_registry) == 2, 'two candidate trips')
        send_tcp('127.0.0.1', cfg.listen_port, denm('08:14:00', '08:11:00'))
        await_state(lambda: len(controller.active_holds) == 1
                    if mode == 'approved' else len(controller.pending_holds) == 1,
                    'initial HOLD state')
        req_id = (next(iter(controller.active_holds)) if mode == 'approved'
                  else next(iter(controller.pending_holds)))
        await_state(lambda: obu_nodes['OBU_1'].authorized_departure == iso('08:17:00'),
                    'OBU_1 approved departure')
        print(f'[PHASE9] mode={mode} initial_hold={req_id}, lost_reply={len(packet_loss.dropped)}', flush=True)
        clock.set(iso('08:13:30'))
        new_rsu = next(x for x in cfg.rsus if x.rsu_id == 'RSU_2')
        obu_nodes['OBU_1'].handover(new_rsu.rsu_id, new_rsu.host, new_rsu.port)
        await_state(lambda: controller.bus_registry[('OBU_1','BUS_SIM_1608_001')].get('via_rsu_id') == 'RSU_2',
                    'controller observed RSU2 as the current route')
        assert len(controller.bus_registry) == 2
        if mode == 'approved':
            assert req_id in controller.route_revalidation_required
            result = controller.issue_hold_control(req_id, 'RELEASE', timestamp=clock.now())
            assert result['status'] == 'ROUTE_RECONFIRMATION_REQUIRED', result
        query = controller.issue_hold_status_query(req_id, timestamp=clock.now())
        assert query['status'] == 'STATUS_QUERY_SENT', query
        await_state(lambda: (req_id in controller.active_holds and
                            controller.active_holds[req_id]['via_rsu_id'] == 'RSU_2' and
                            req_id not in controller.route_revalidation_required),
                    'OBU status reconfirmed through RSU2')
        await_state(lambda: req_id in rsu_nodes['RSU_2'].approved_holds,
                    'RSU2 adopted routing context from status response')
        clock.set(iso('08:16:00'))
        result = controller.issue_hold_control(req_id, 'RELEASE', timestamp=clock.now())
        assert result['status'] == 'SENT_NOT_ACKNOWLEDGED', result
        await_state(lambda: controller.active_holds[req_id]['state'] == 'RELEASED'
                    and obu_nodes['OBU_1'].authorized_departure == iso('08:16:00'),
                    'release confirmed on new RSU')
        assert len(controller.bus_registry) == 2
        assert not thread_errors, thread_errors
        print(f'[PHASE9] PASS {mode}: RSU1 -> RSU2, query, release at 08:16, '
              f'registered_trips={len(controller.bus_registry)}', flush=True)
        return {'mode': mode, 'result': 'PASS', 'hold_id': req_id,
                'dropped_messages': len(packet_loss.dropped),
                'route': controller.active_holds[req_id]['via_rsu_id'],
                'authorized_departure': obu_nodes['OBU_1'].authorized_departure}


def main():
    parser = argparse.ArgumentParser(description='MobiLink Phase 9 TCP handover demo')
    parser.add_argument('--scenario', choices=('approved','lost-response','all'), default='all')
    args = parser.parse_args()
    selected = ['approved','lost-response'] if args.scenario == 'all' else [args.scenario]
    for mode in selected:
        print(run(mode))

if __name__ == '__main__':
    main()
