"""Phase 8: clock, durable journal, query/response and ambiguous delivery tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from controller import ControllerRouter, load_controller_config, load_decision_policy
from obu_app import OBUNode
from protocol import ProtocolError, make_message, validate_message
from sim_clock import SimulationClock
from state_store import StateStore
from train_sim import DEFAULT_SCENARIO
from demo_phase7_check import iso, denm
import json


class ClockAndStoreTests(unittest.TestCase):
    def test_atomic_clock_shared_readers_and_monotonic(self):
        with tempfile.TemporaryDirectory() as folder:
            filename = Path(folder) / 'clock.json'
            writer, reader = SimulationClock(filename), SimulationClock(filename)
            self.assertEqual(writer.set(iso('08:12:50')), iso('08:12:50'))
            self.assertEqual(reader.now(), iso('08:12:50'))
            self.assertEqual(writer.advance(40), iso('08:13:30'))
            self.assertEqual(reader.now(), iso('08:13:30'))
            with self.assertRaises(ValueError):
                writer.set(iso('08:11:00'))
            with self.assertRaises(ValueError):
                writer.advance(-4)
            self.assertEqual(writer.set(iso('08:11:00'), allow_rewind=True), iso('08:11:00'))

    def test_journal_snapshots_survive_reopen_and_scope_nodes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'journal.sqlite'
            a = StateStore(path, 'CONTROLLER')
            b = StateStore(path, 'OBU_1')
            a.record('INBOUND', {'msg_id': '001'}, state={'x': 7})
            b.record('APPROVED', {'request_id': 'h1'}, state={'departure': iso('08:17:00')})
            self.assertEqual(StateStore(path, 'CONTROLLER').load(), {'x': 7})
            self.assertEqual(StateStore(path, 'OBU_1').load()['departure'], iso('08:17:00'))
            self.assertEqual(len(a.history()), 1)
            self.assertEqual(len(b.history()), 1)

    def test_schema_requires_original_approval_evidence_for_active(self):
        payload = {'query_id': 'q1', 'request_id': 'hold1', 'trip_id': 'trip1',
                   'state': 'ACTIVE'}
        with self.assertRaises(ProtocolError):
            make_message('HOLD_STATUS_RESPONSE', sender_id='OBU_1',
                         receiver_id='CONTROLLER', timestamp=iso('08:13:30'),
                         payload=payload)


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'journal.sqlite'
        self.scenario = json.loads(DEFAULT_SCENARIO.read_text(encoding='utf-8'))
        self.cfg = load_controller_config(DEFAULT_SCENARIO)
        self.sent = []
        self.clock = SimulationClock(Path(self.temp.name) / 'clock.json')
        self.clock.set(iso('08:12:50'))
        self.store = StateStore(self.path, self.cfg.controller_id)
        self.router = ControllerRouter(
            self.cfg, sender=lambda rsu, msg: self.sent.append((rsu.rsu_id,msg)),
            auto_hold=True, decision_policy=load_decision_policy(DEFAULT_SCENARIO),
            simulated_now=iso('08:12:50'), clock_reader=self.clock.now,
            state_store=self.store,
        )
        self.bus_cfg = self.scenario['obus'][0]
        self.obu_store = StateStore(self.path, 'OBU_1')
        self.obu = OBUNode(self.bus_cfg, self.cfg.controller_id, 'RSU_1',
                           iso('08:12:50'), clock_reader=self.clock.now,
                           state_store=self.obu_store)
        # Register status through the configured RSU route.
        for item in self.scenario['obus'][:2]:
            payload = {key: item[key] for key in (
                'route_id','trip_id','direction_id','stop_id','stop_sequence','next_stop_index',
                'service_status','departure_time','occupancy','can_hold',
                'destination_arrival_time','downstream_impact_passenger_seconds')}
            message = make_message('BUS_STATUS', sender_id=item['obu_id'],
                                   receiver_id='CONTROLLER',
                                   timestamp=iso('08:11:15'), payload=payload)
            message['via_rsu_id'] = item['rsu_id']
            outcome = self.router.process(message)
            self.assertEqual(outcome['status'], 'BUS_STATUS_RECORDED')
        self.router.process(denm('08:14:00','08:11:00'))
        self.request = next(m for r,m in self.sent if m['type']=='HOLD_REQUEST')
        self.request_id = self.request['payload']['request_id']

    def query(self, *, query_id='q1', state_response=None):
        result = self.router.issue_hold_status_query(self.request_id,
                                                     timestamp=self.clock.now(),
                                                     query_id=query_id)
        self.assertEqual(result['status'], 'STATUS_QUERY_SENT')
        q = next(m for _,m in reversed(self.sent) if m['type']=='HOLD_STATUS_QUERY')
        if state_response is None:
            _, response = self.obu.process(q)
            self.assertIsNotNone(response)
        else:
            response = state_response
        response['via_rsu_id'] = 'RSU_1'
        return self.router.process(response)

    def test_lost_approval_then_reconcile_after_both_restarts(self):
        outcome, ignored = self.obu.process(self.request)
        self.assertEqual(outcome, 'APPROVED')
        self.assertNotIn(self.request_id, self.router.active_holds)
        self.assertEqual(self.obu.authorized_departure, iso('08:17:00'))
        self.clock.set(iso('08:13:30'))
        # Re-open durable snapshots; do not cheat by restoring in-memory objects.
        obu_restarted = OBUNode(self.bus_cfg, 'CONTROLLER','RSU_1',
                                iso('08:13:30'), clock_reader=self.clock.now,
                                state_store=StateStore(self.path,'OBU_1'))
        self.assertEqual(obu_restarted.active_request_id, self.request_id)
        router_restarted = ControllerRouter(
            self.cfg, sender=lambda rsu,msg: self.sent.append((rsu.rsu_id,msg)),
            auto_hold=True, decision_policy=load_decision_policy(DEFAULT_SCENARIO),
            simulated_now=iso('08:13:30'), clock_reader=self.clock.now,
            state_store=StateStore(self.path,'CONTROLLER'))
        self.router = router_restarted
        self.obu = obu_restarted
        result = self.query()
        self.assertEqual(result['status'], 'RECONCILED_ACTIVE')
        self.assertEqual(self.router.active_holds[self.request_id]['state'], 'ACTIVE')
        self.assertEqual(self.router.hold_responses[self.request_id]['type'], 'HOLD_STATUS_RESPONSE')
        restored_again = ControllerRouter(
            self.cfg, auto_hold=True, decision_policy=load_decision_policy(DEFAULT_SCENARIO),
            simulated_now=iso('08:13:30'), state_store=StateStore(self.path,'CONTROLLER'))
        self.assertIn(self.request_id, restored_again.active_holds)
        self.assertNotIn(self.request_id, restored_again.pending_holds)

    def test_startup_reconciliation_reissues_lost_query_not_hold(self):
        self.router.issue_hold_status_query(self.request_id,
                                            timestamp=self.clock.now(), query_id='lost-q')
        self.clock.set(iso('08:13:30'))
        restarted = ControllerRouter(
            self.cfg, sender=lambda rsu, msg: self.sent.append((rsu.rsu_id,msg)),
            auto_hold=True, decision_policy=load_decision_policy(DEFAULT_SCENARIO),
            simulated_now=iso('08:13:30'), clock_reader=self.clock.now,
            state_store=StateStore(self.path, 'CONTROLLER'))
        outcomes = restarted.reconcile_pending()
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0]['status'], 'STATUS_QUERY_SENT')
        self.assertNotEqual(outcomes[0]['query_id'], 'lost-q')
        self.assertEqual({q['type'] for q in restarted.pending_queries.values()}, {'HOLD_STATUS_QUERY'})
        self.assertEqual(len(restarted.pending_holds), 1)
        # A lost query must never cause an automatic new hold request.
        self.assertEqual(len([m for _,m in self.sent if m['type']=='HOLD_REQUEST']), 1)

    def test_pending_hold_blocks_duplicate_automatic_request_after_restart(self):
        restarted = ControllerRouter(
            self.cfg, sender=lambda rsu, msg: self.sent.append((rsu.rsu_id,msg)),
            auto_hold=True, decision_policy=load_decision_policy(DEFAULT_SCENARIO),
            simulated_now=self.clock.now(), clock_reader=self.clock.now,
            state_store=StateStore(self.path, 'CONTROLLER'))
        restarted.auto_requested_trips.clear()  # crash before post-send checkpoint
        result = restarted.try_automatic_hold()
        self.assertEqual(result['status'], 'ALREADY_REQUESTED')
        self.assertEqual(len([m for _,m in self.sent if m['type']=='HOLD_REQUEST']), 1)

    def test_unknown_and_no_response_do_not_confirm_hold(self):
        self.clock.set(iso('08:13:30'))
        result = self.query()
        self.assertEqual(result['status'], 'STATUS_UNCERTAIN')
        self.assertNotIn(self.request_id, self.router.active_holds)
        self.assertIn(self.request_id, self.router.pending_holds)

    def test_rejected_query_reconciles_as_rejected(self):
        self.obu.operator_decision = 'reject'
        self.assertEqual(self.obu.process(self.request)[0], 'REJECTED')
        self.clock.set(iso('08:13:30'))
        result = self.query()
        self.assertEqual(result['status'], 'RECONCILED_REJECTED')
        self.assertNotIn(self.request_id, self.router.active_holds)
        self.assertNotIn(self.request_id, self.router.pending_holds)

    def test_spoofed_rsu_cannot_reconcile(self):
        self.obu.process(self.request)
        self.clock.set(iso('08:13:30'))
        self.router.issue_hold_status_query(self.request_id,
                                            timestamp=self.clock.now(),query_id='q-mismatch')
        q = next(m for _,m in reversed(self.sent) if m['type']=='HOLD_STATUS_QUERY')
        _, response = self.obu.process(q)
        response['via_rsu_id'] = 'RSU_3'
        result = self.router.process(response)
        self.assertEqual(result['status'], 'STATUS_RESPONSE_MISMATCH')
        self.assertNotIn(self.request_id, self.router.active_holds)

    def test_late_approval_evidence_cannot_be_adopted(self):
        self.obu.process(self.request)
        self.clock.set(iso('08:13:30'))
        self.router.issue_hold_status_query(self.request_id,
                                            timestamp=self.clock.now(),query_id='q-late')
        q = next(m for _,m in reversed(self.sent) if m['type']=='HOLD_STATUS_QUERY')
        _, response = self.obu.process(q)
        response['payload']['approved_at'] = iso('08:16:00')
        response['via_rsu_id'] = 'RSU_1'
        result = self.router.process(response)
        self.assertEqual(result['status'], 'UNSAFE_STATUS_REPORT')
        self.assertNotIn(self.request_id, self.router.active_holds)

    def test_status_query_never_changes_obu_departure(self):
        self.obu.process(self.request)
        before = self.obu.authorized_departure
        self.clock.set(iso('08:13:30'))
        out = self.query()
        self.assertEqual(out['status'], 'RECONCILED_ACTIVE')
        self.assertEqual(self.obu.authorized_departure, before)


if __name__ == '__main__':
    unittest.main()
