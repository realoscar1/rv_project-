"""Phase 9: multi-RSU roaming, ambiguous application-message delivery.

All events are JSON/TCP simulation semantics; no actual ITS-G5 radio or ASN.1.
"""
from __future__ import annotations
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from controller import ControllerRouter, load_controller_config, load_decision_policy
from fault_injection import DropOnce
from obu_app import OBUNode
from protocol import make_message
from rsu_app import RSUNode
from sim_clock import SimulationClock
from state_store import StateStore

SCENARIO = Path(__file__).resolve().parents[1] / 'config' / 'scenario_oeiras_handover.json'

def iso(t: str) -> str:
    return f'2026-11-23T{t}+00:00'


class VirtualNetwork:
    def __init__(self, *, lost_hold_response=False, persist=False):
        self.tmp = tempfile.TemporaryDirectory()
        self.store_path = Path(self.tmp.name) / 'journal.sqlite'
        self.clock = SimulationClock(Path(self.tmp.name) / 'clock.json')
        self.clock.set(iso('08:12:50'))
        self.data = json.loads(SCENARIO.read_text())
        self.cfg = load_controller_config(SCENARIO)
        self.history = []
        self.persist = persist
        self.rsus: dict[str, RSUNode] = {}
        self.obus: dict[str, OBUNode] = {}
        self.drop_hold_response = lost_hold_response
        self.dropped = False

        def controller_to_rsu(rsu, msg):
            self.history.append(('controller', rsu.rsu_id, msg['type']))
            result = self.rsus[rsu.rsu_id].process(msg)
            if result['status'] in ('UNKNOWN_OBU', 'NO_APPROVED_HOLD'):
                raise OSError(result['status'])

        self.router = ControllerRouter(
            self.cfg, sender=controller_to_rsu, auto_hold=True,
            decision_policy=load_decision_policy(SCENARIO),
            clock_reader=self.clock.now,
            state_store=StateStore(self.store_path, 'CONTROLLER') if persist else None,
        )

        def to_controller(host, port, msg):
            if (self.drop_hold_response and msg['type'] == 'HOLD_RESPONSE'
                    and msg['sender_id'] == 'OBU_1' and not self.dropped):
                self.dropped = True
                raise OSError('Injected loss of HOLD_RESPONSE')
            self.history.append((msg.get('via_rsu_id'), 'controller', msg['type']))
            return self.router.process(msg)

        def to_obu(host, port, msg):
            obu = self.obus[msg['receiver_id']]
            self.history.append(('rsu', msg['receiver_id'], msg['type']))
            action, response = obu.process(msg)
            if response is not None:
                self.rsus[obu.rsu_id].process(response)

        for r in self.cfg.rsus:
            self.rsus[r.rsu_id] = RSUNode(
                r, self.cfg.controller_id, '127.0.0.1', self.cfg.listen_port,
                sender=to_controller, obu_sender=to_obu,
                obu_endpoints={o['obu_id']: ('127.0.0.1', o['listen_port'])
                               for o in self.data['obus']},
            )
        for o in self.data['obus']:
            r = next(r for r in self.cfg.rsus if r.rsu_id == o['rsu_id'])
            def announce(host, port, msg, obu_id=o['obu_id']):
                node = next(r for r in self.cfg.rsus if r.port == port)
                result = self.rsus[node.rsu_id].process(msg)
                self.history.append((obu_id, node.rsu_id, msg['type']))
                if result['status'] not in ('OBU_DISCOVERED', 'SENT_NOT_ACKNOWLEDGED'):
                    raise OSError(f'Failed announcement: {result}')
            self.obus[o['obu_id']] = OBUNode(
                o, self.cfg.controller_id, r.rsu_id, self.clock.now(),
                clock_reader=self.clock.now, sender=announce, rsu_port=r.port,
                state_store=StateStore(self.store_path, o['obu_id']) if persist else None,
            )
        self.obus['OBU_1'].announce()
        self.obus['OBU_2'].announce()
        self.router.process(make_message(
            'DENM', sender_id='TRAIN_1', receiver_id='CONTROLLER',
            timestamp=iso('08:11:00'),
            payload={'event_id': 'TRAIN_DELAY_001', 'train_trip_id': 'CP_SIM_001',
                     'station_id': 'OEIRAS', 'eta': iso('08:14:00'), 'delay_seconds': 240}))
        self.rid = (next(iter(self.router.active_holds)) if self.router.active_holds
                    else next(iter(self.router.pending_holds)))

    def move_to_rsu2(self):
        self.clock.set(iso('08:13:30'))
        self.obus['OBU_1'].handover('RSU_2', '127.0.0.1', self.cfg.rsus[1].port)
        return self.router.bus_registry[('OBU_1', 'BUS_SIM_1608_001')]['via_rsu_id']

    def close(self):
        self.tmp.cleanup()


class Phase9HandoverTests(unittest.TestCase):
    def setUp(self):
        self.net = VirtualNetwork()
        self.addCleanup(self.net.close)

    def test_only_one_registered_trip_after_roaming_and_route_requires_query(self):
        n = self.net
        self.assertIn(n.rid, n.router.active_holds)
        self.assertEqual(n.move_to_rsu2(), 'RSU_2')
        self.assertEqual(len(n.router.bus_registry), 2)
        self.assertIn(n.rid, n.router.route_revalidation_required)
        before = n.obus['OBU_1'].authorized_departure
        result = n.router.issue_hold_control(n.rid, 'HOLD_CANCEL', timestamp=n.clock.now())
        self.assertEqual(result['status'], 'ROUTE_RECONFIRMATION_REQUIRED')
        self.assertEqual(n.obus['OBU_1'].authorized_departure, before)

    def test_read_only_reconciliation_and_release_through_new_rsu(self):
        n = self.net
        n.move_to_rsu2()
        result = n.router.issue_hold_status_query(n.rid, timestamp=n.clock.now())
        self.assertEqual(result['status'], 'STATUS_QUERY_SENT')
        self.assertNotIn(n.rid, n.router.route_revalidation_required)
        self.assertEqual(n.router.active_holds[n.rid]['via_rsu_id'], 'RSU_2')
        self.assertIn(n.rid, n.rsus['RSU_2'].approved_holds)
        n.clock.set(iso('08:16:00'))
        result = n.router.issue_hold_control(n.rid, 'RELEASE', timestamp=n.clock.now())
        self.assertEqual(result['status'], 'SENT_NOT_ACKNOWLEDGED')
        self.assertEqual(n.obus['OBU_1'].authorized_departure, iso('08:16:00'))
        self.assertEqual(n.router.active_holds[n.rid]['state'], 'RELEASED')
        self.assertIn(('controller', 'RSU_2', 'RELEASE'), n.history)
        self.assertNotIn(('controller', 'RSU_1', 'RELEASE'), n.history)

    def test_delayed_old_rsu_status_cannot_override_new_route(self):
        n = self.net
        prior = n.router.bus_registry[('OBU_1', 'BUS_SIM_1608_001')]
        n.move_to_rsu2()
        old = dict(prior)
        old['message_id'] = 'late-but-older-status'
        self.assertEqual(n.router.process(old)['status'], 'STALE_UPDATE')
        self.assertEqual(n.router.bus_registry[('OBU_1','BUS_SIM_1608_001')]['via_rsu_id'], 'RSU_2')

    def test_lost_status_query_does_not_confirm_new_route(self):
        n = self.net
        n.move_to_rsu2()
        original = n.rsus['RSU_2'].obu_sender
        drop = DropOnce(original, {'HOLD_STATUS_QUERY'})
        n.rsus['RSU_2'].obu_sender = drop
        outcome = n.router.issue_hold_status_query(n.rid, timestamp=n.clock.now(), query_id='lost-query')
        self.assertEqual(outcome['status'], 'STATUS_QUERY_SENT')
        self.assertEqual(len(drop.dropped), 1)
        self.assertIn(n.rid, n.router.route_revalidation_required)
        self.assertEqual(n.router.issue_hold_control(n.rid, 'RELEASE', timestamp=n.clock.now())['status'],
                         'ROUTE_RECONFIRMATION_REQUIRED')
        n.router.issue_hold_status_query(n.rid, timestamp=n.clock.now(), query_id='second-query')
        self.assertNotIn(n.rid, n.router.route_revalidation_required)


class LostReplyRecovery(unittest.TestCase):
    def test_lost_hold_response_before_handover_recovers_by_query(self):
        n = VirtualNetwork(lost_hold_response=True, persist=True)
        try:
            self.assertTrue(n.dropped)
            self.assertIn(n.rid, n.router.pending_holds)
            self.assertNotIn(n.rid, n.router.active_holds)
            n.move_to_rsu2()
            result = n.router.issue_hold_status_query(n.rid, timestamp=n.clock.now())
            self.assertEqual(result['status'], 'STATUS_QUERY_SENT')
            self.assertIn(n.rid, n.router.active_holds)
            self.assertEqual(n.router.active_holds[n.rid]['via_rsu_id'], 'RSU_2')
            self.assertIn(n.rid, n.rsus['RSU_2'].approved_holds)
            restored = OBUNode(n.obus['OBU_1'].config, n.cfg.controller_id, 'RSU_1',
                               n.clock.now(), clock_reader=n.clock.now,
                               state_store=StateStore(n.store_path, 'OBU_1'))
            self.assertEqual(restored.rsu_id, 'RSU_2')
            self.assertEqual(restored.authorized_departure, iso('08:17:00'))
            self.assertEqual(len(n.router.bus_registry), 2)
        finally:
            n.close()

if __name__ == '__main__':
    unittest.main()
