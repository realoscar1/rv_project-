"""Phase 7: deterministic multi-node lifecycle tests (all times simulated)."""
from __future__ import annotations

import unittest
from pathlib import Path
from controller import ControllerRouter, load_controller_config, load_decision_policy
from obu_app import OBUNode
from rsu_app import RSUNode
from protocol import make_message, ProtocolError
import json

SCENARIO = Path(__file__).resolve().parents[1] / 'config' / 'scenario_oeiras.json'
DAY = '2026-11-23'

def instant(clock: str) -> str:
    return f'{DAY}T{clock}+00:00'

class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.scenario = json.loads(SCENARIO.read_text())
        self.cfg = load_controller_config(SCENARIO)
        self.router = ControllerRouter(
            self.cfg, auto_hold=True, decision_policy=load_decision_policy(SCENARIO),
            simulated_now=instant('08:12:50'), sender=self.to_rsu)
        self.rsus = {}
        self.obus = {}
        for cfg in self.cfg.rsus:
            r = RSUNode(cfg, self.cfg.controller_id, '127.0.0.1', 8765,
                        sender=lambda host, port, msg: self.router.process(msg),
                        obu_sender=self.to_obu)
            self.rsus[cfg.rsu_id] = r
        for conf in self.scenario['obus']:
            r = self.rsus[conf['rsu_id']]
            o = OBUNode(conf, self.cfg.controller_id, conf['rsu_id'], instant('08:13:00'),
                        sender=lambda host, port, msg, rsu=r: rsu.process(msg))
            self.obus[conf['obu_id']] = o
            r.obu_endpoints[conf['obu_id']] = (conf['obu_id'], 0)
        for o in self.obus.values():
            o.announce()
        self.assertEqual(len(self.router.bus_registry), 2)

    def to_rsu(self, rsu_cfg, msg):
        return self.rsus[rsu_cfg.rsu_id].process(msg)

    def to_obu(self, host, port, msg):
        obu = self.obus[host]
        status, response = obu.process(msg)
        if response:
            self.rsus[obu.rsu_id].process(response)
        return status

    def clock(self, t):
        self.router.simulated_now = instant(t)
        for obu in self.obus.values():
            obu.simulated_now = instant(t)

    def denm(self, eta, at):
        msg = make_message('DENM', sender_id='TRAIN_1', receiver_id='CONTROLLER',
                           timestamp=instant(at),
                           payload={'event_id':'TRAIN_DELAY_001', 'train_trip_id':'CP_SIM_001',
                                    'station_id':'OEIRAS', 'eta':instant(eta),
                                    'delay_seconds':max(1, int((__import__('datetime').datetime.fromisoformat(instant(eta)) - __import__('datetime').datetime.fromisoformat(instant('08:10:00'))).total_seconds()))})
        return self.router.process(msg)

    def approved(self):
        self.denm('08:14:00','08:11:00')
        self.assertEqual(len(self.router.active_holds), 1)
        rid = next(iter(self.router.active_holds))
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:17:00'))
        return rid

    def test_worse_ETA_cancels_without_retroactive_departure(self):
        rid = self.approved()
        self.clock('08:13:30')
        result = self.denm('08:15:00','08:13:20')
        self.assertEqual(result['hold_reassessment'][0]['status'], 'SENT_NOT_ACKNOWLEDGED')
        self.assertEqual(self.router.active_holds[rid]['state'], 'CANCELLED')
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:15:00'))
        self.assertEqual(self.obus['OBU_1'].active_request_id, None)
        self.assertEqual(len(self.router.control_responses), 1)

    def test_shorter_update_requires_and_receives_new_approval(self):
        rid = self.approved()
        self.clock('08:13:30')
        result = self.denm('08:13:30','08:13:20')
        self.assertEqual(result['hold_reassessment'][0]['action'], 'HOLD_UPDATE')
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:16:30'))
        self.assertEqual(self.router.active_holds[rid]['hold_until'], instant('08:16:30'))
        self.assertIn('HOLD_UPDATE_APPLIED', [e['status'] for e in self.router.control_history])

    def test_rejected_update_keeps_previous_authorized_hold(self):
        rid = self.approved()
        self.clock('08:13:30')
        self.obus['OBU_1'].operator_decision = 'reject'
        self.denm('08:13:30','08:13:20')
        self.assertEqual(self.router.active_holds[rid]['state'], 'ACTIVE')
        self.assertEqual(self.router.active_holds[rid]['hold_until'], instant('08:17:00'))
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:17:00'))
        self.assertIn('HOLD_UPDATE_REJECTED', [x['status'] for x in self.router.control_history])

    def test_silent_update_keeps_existing_hold_unconfirmed(self):
        rid = self.approved()
        self.clock('08:13:30')
        self.obus['OBU_1'].operator_decision = 'silent'
        self.denm('08:13:30','08:13:20')
        self.assertEqual(self.router.active_holds[rid]['hold_until'], instant('08:17:00'))
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:17:00'))
        self.assertEqual(len(self.router.pending_controls), 1)
        self.assertEqual(len(self.router.control_responses), 0)

    def test_release_after_normal_departure_is_not_backdated(self):
        rid = self.approved()
        self.clock('08:16:00')
        result = self.router.issue_hold_control(rid,'RELEASE',timestamp=self.router.simulated_now,
                                                reason='TRANSFER_COMPLETED')
        self.assertEqual(result['status'], 'SENT_NOT_ACKNOWLEDGED')
        self.assertEqual(self.router.active_holds[rid]['state'], 'RELEASED')
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:16:00'))

    def test_no_release_after_hold_ended(self):
        rid = self.approved()
        self.clock('08:18:00')
        result = self.router.issue_hold_control(rid,'RELEASE',timestamp=self.router.simulated_now)
        self.assertEqual(result['status'], 'HOLD_ALREADY_FINISHED')

    def test_invalid_control_does_not_impact_other_obu(self):
        rid = self.approved()
        self.clock('08:13:30')
        command = make_message('HOLD_CANCEL', sender_id='CONTROLLER', receiver_id='OBU_2',
                               timestamp=instant('08:13:30'),
                               payload={'request_id': rid, 'control_id':'wrongbus',
                                        'trip_id':'BUS_SIM_1529_001','stop_id':'OEIRAS_P5',
                                        'target_obu_id':'OBU_2','reason':'TEST'})
        code, reply = self.obus['OBU_2'].process(command)
        self.assertEqual(code,'NOT_ACTIVE')
        self.assertIsNotNone(reply)
        self.assertEqual(self.obus['OBU_2'].authorized_departure, instant('08:20:00'))

    def test_duplicate_control_does_not_apply_twice(self):
        rid = self.approved()
        self.clock('08:13:30')
        cmd = make_message('HOLD_CANCEL', sender_id='CONTROLLER', receiver_id='OBU_1',
                           timestamp=instant('08:13:30'),
                           payload={'request_id':rid,'control_id':'dup1',
                                    'trip_id':'BUS_SIM_1608_001', 'stop_id':'OEIRAS_P4',
                                    'target_obu_id':'OBU_1','reason':'TEST'})
        self.assertEqual(self.obus['OBU_1'].process(cmd)[0], 'APPLIED')
        self.assertEqual(self.obus['OBU_1'].process(cmd)[0], 'DUPLICATE')


    def test_cancel_after_scheduled_departure_never_backdates_it(self):
        rid = self.approved()
        self.clock('08:16:00')
        self.router.issue_hold_control(rid, 'HOLD_CANCEL', timestamp=self.router.simulated_now)
        self.assertEqual(self.router.active_holds[rid]['state'], 'CANCELLED')
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:16:00'))

    def test_lost_confirmation_does_not_claim_executed(self):
        rid = self.approved()
        self.clock('08:13:30')
        self.rsus['RSU_1'].sender = lambda host, port, msg: None
        response = self.router.issue_hold_control(rid, 'HOLD_CANCEL', timestamp=self.router.simulated_now)
        self.assertEqual(response['status'], 'SENT_NOT_ACKNOWLEDGED')
        self.assertEqual(self.router.active_holds[rid]['state'], 'ACTIVE')
        self.assertEqual(len(self.router.pending_controls), 1)
        self.assertEqual(len(self.router.control_responses), 0)

    def test_controlled_update_cannot_exceed_maximum_hold(self):
        rid = self.approved()
        self.clock('08:13:30')
        result = self.router.issue_hold_control(
            rid,'HOLD_UPDATE',timestamp=self.router.simulated_now,
            hold_until=instant('08:18:30'))
        self.assertEqual(result['status'], 'INVALID_HOLD_WINDOW')
        self.assertEqual(self.obus['OBU_1'].authorized_departure, instant('08:17:00'))

    def test_wrong_control_response_not_accepted(self):
        rid = self.approved()
        self.clock('08:13:30')
        # Produce a control that stays in flight (no OBU execution/answer).
        self.rsus['RSU_1'].obu_sender = lambda host,port,msg: None
        sent = self.router.issue_hold_control(rid,'HOLD_CANCEL',timestamp=self.router.simulated_now)
        fake = make_message('HOLD_CONTROL_RESPONSE',sender_id='OBU_2',
                            receiver_id='CONTROLLER',timestamp=instant('08:13:30'),
                            payload={'request_id':rid,'control_id':sent['control_id'],
                                     'trip_id':'BUS_SIM_1608_001','action':'HOLD_CANCEL',
                                     'decision':'APPLIED','effective_departure':instant('08:15:00')})
        fake['via_rsu_id']='RSU_1'
        outcome = self.router.process(fake)
        self.assertEqual(outcome['status'], 'CONTROL_RESPONSE_MISMATCH')
        self.assertEqual(self.router.active_holds[rid]['state'], 'ACTIVE')

    def test_protocol_missing_control_fields_rejected(self):
        with self.assertRaises(ProtocolError):
            make_message('HOLD_UPDATE','CONTROLLER',receiver_id='OBU_1',
                         payload={'request_id':'r1','control_id':'c1','trip_id':'t1','target_obu_id':'OBU_1',
                                  'stop_id':'OEIRAS_P4','hold_until':instant('08:17:00')})

if __name__ == '__main__':
    unittest.main()
