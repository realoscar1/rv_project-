"""Phase 5 OBU/RSU/controller routing unit tests (simulated clock)."""
from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import ControllerRouter, load_controller_config
from obu_app import OBUNode
from protocol import make_message
from rsu_app import RSUNode
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario

NOW = '2026-11-23T08:14:00+00:00'
REQUESTED = '2026-11-23T08:17:00+00:00'


def request(*, timestamp='2026-11-23T08:13:00+00:00',
            hold_until=REQUESTED, obu_id='OBU_1', trip_id='BUS_SIM_1608_001',
            stop='OEIRAS_P4', request_id='hold-test'):
    return make_message('HOLD_REQUEST', sender_id='CONTROLLER', receiver_id=obu_id,
        timestamp=timestamp, payload={
            'request_id': request_id, 'event_id':'TRAIN_DELAY_001',
            'target_obu_id':obu_id, 'trip_id':trip_id, 'stop_id':stop,
            'hold_until':hold_until, 'response_deadline':'2026-11-23T08:15:00+00:00',
            'reason':'UNIT_TEST'})


class TestOBU(unittest.TestCase):
    def setUp(self):
        cfg=json.loads(DEFAULT_SCENARIO.read_text(encoding='utf-8'))['obus'][0]
        self.bus=OBUNode(cfg,'CONTROLLER','RSU_1',NOW)

    def test_approved_request_updates_departure_and_returns_valid_response(self):
        state,response=self.bus.process(request())
        self.assertEqual(state,'APPROVED')
        self.assertEqual(self.bus.authorized_departure,REQUESTED)
        self.assertEqual(response['type'],'HOLD_RESPONSE')
        self.assertEqual(response['payload']['request_id'],'hold-test')
        self.assertEqual(response['payload']['approved_until'],REQUESTED)

    def test_rejected_request_keeps_departure(self):
        self.bus.operator_decision='reject'
        state,response=self.bus.process(request())
        self.assertEqual(state,'REJECTED')
        self.assertEqual(response['payload']['decision'],'REJECTED')
        self.assertNotIn('approved_until',response['payload'])
        self.assertEqual(self.bus.authorized_departure,'2026-11-23T08:15:00+00:00')

    def test_silent_operator_sends_no_response(self):
        self.bus.operator_decision='silent'
        state,response=self.bus.process(request())
        self.assertEqual((state,response),('NO_OPERATOR_RESPONSE',None))
        self.assertEqual(self.bus.authorized_departure,'2026-11-23T08:15:00+00:00')

    def test_wrong_obu_is_rejected(self):
        state,response=self.bus.process(request(obu_id='OBU_2'))
        self.assertEqual((state,response),('WRONG_ENDPOINT',None))

    def test_wrong_trip_is_rejected(self):
        state,response=self.bus.process(request(trip_id='OTHER_TRIP'))
        self.assertEqual((state,response),('WRONG_TRIP_OR_STOP',None))

    def test_wrong_stop_is_rejected(self):
        state,response=self.bus.process(request(stop='OEIRAS_P5'))
        self.assertEqual((state,response),('WRONG_TRIP_OR_STOP',None))

    def test_request_after_deadline_does_not_hold(self):
        self.bus.simulated_now='2026-11-23T08:15:01+00:00'
        self.assertEqual(self.bus.process(request())[0],'OUTSIDE_HOLD_LIMITS')
        self.assertEqual(self.bus.authorized_departure,'2026-11-23T08:15:00+00:00')

    def test_hold_above_maximum_is_rejected(self):
        state,_=self.bus.process(request(hold_until='2026-11-23T08:20:00+00:00'))
        self.assertEqual(state,'OUTSIDE_HOLD_LIMITS')

    def test_no_hold_for_departed_bus(self):
        self.bus.config=copy.deepcopy(self.bus.config)
        self.bus.config['service_status']='DEPARTED'
        self.assertEqual(self.bus.process(request())[0],'NOT_AVAILABLE')

    def test_no_hold_for_disabled_bus(self):
        self.bus.config=copy.deepcopy(self.bus.config)
        self.bus.config['can_hold']=False
        self.assertEqual(self.bus.process(request())[0],'NOT_AVAILABLE')

    def test_duplicate_request_cannot_extend_hold(self):
        req=request()
        self.bus.process(req)
        state,response=self.bus.process(req)
        self.assertEqual((state,response),('DUPLICATE',None))
        self.assertEqual(self.bus.authorized_departure,REQUESTED)

    def test_future_request_rejected(self):
        self.assertEqual(self.bus.process(request(timestamp='2026-11-23T08:14:30+00:00'))[0],'FUTURE_REQUEST')

    def test_announcement_generates_cam_and_bus_status(self):
        got=[]
        self.bus.sender=lambda h,p,m: got.append(m)
        self.bus.announce()
        self.assertEqual([m['type'] for m in got],['CAM','BUS_STATUS'])
        self.assertEqual(got[0]['receiver_id'],None)
        self.assertEqual(got[1]['receiver_id'],'RSU_1')


class TestHoldRouting(unittest.TestCase):
    def setUp(self):
        self.cfg=load_controller_config(DEFAULT_SCENARIO)
        self.obus=json.loads(DEFAULT_SCENARIO.read_text(encoding='utf-8'))['obus']
        self.router=ControllerRouter(self.cfg)
        self.bus=OBUNode(self.obus[0],self.cfg.controller_id,'RSU_1',NOW)
        self.nodes=[]
        self.outgoing=[]
        self.rsu=RSUNode(self.cfg.rsus[0],self.cfg.controller_id,'127.0.0.1', 8765,
            sender=lambda h,p,m: self.router.process(m),
            obu_sender=self._to_obu,obu_endpoints={'OBU_1':('127.0.0.1',8781)})
        self.router.sender=lambda rsu,m: self.rsu.process(m) if rsu.rsu_id=='RSU_1' else None
        self.bus.sender=lambda h,p,m: self.rsu.process(m)
        self.bus.announce()
        self.router.process(build_denm_events(load_scenario(DEFAULT_SCENARIO))[0])

    def _to_obu(self,h,p,msg):
        self.outgoing.append(msg)
        state,response=self.bus.process(msg)
        if response:
            self.rsu.process(response)

    def issue(self, **options):
        params=dict(obu_id='OBU_1',trip_id='BUS_SIM_1608_001',event_id='TRAIN_DELAY_001',
            request_id='q1',timestamp='2026-11-23T08:13:00+00:00',
            response_deadline='2026-11-23T08:15:00+00:00', hold_until=REQUESTED)
        params.update(options)
        return self.router.issue_manual_hold(**params)

    def test_full_message_flow_approved(self):
        response=self.issue()
        self.assertEqual(response['status'],'SENT_NOT_ACKNOWLEDGED')
        self.assertEqual(response['rsu_id'],'RSU_1')
        self.assertEqual(len(self.outgoing),1)
        self.assertEqual(self.router.hold_responses['q1']['payload']['decision'],'APPROVED')
        self.assertEqual(self.bus.authorized_departure, REQUESTED)

    def test_full_message_flow_rejected(self):
        self.bus.operator_decision='reject'
        self.issue()
        self.assertEqual(self.router.hold_responses['q1']['payload']['decision'],'REJECTED')
        self.assertEqual(self.bus.authorized_departure,'2026-11-23T08:15:00+00:00')

    def test_full_message_flow_silent(self):
        self.bus.operator_decision='silent'
        self.issue()
        self.assertIn('q1',self.router.pending_holds)
        self.assertNotIn('q1',self.router.hold_responses)

    def test_missing_approval_expires_at_controller(self):
        self.bus.operator_decision='silent'
        self.issue()
        self.assertEqual(self.router.expire_pending('2026-11-23T08:15:01+00:00'), ['q1'])
        self.assertIn('q1', self.router.hold_expired)
        self.assertNotIn('q1', self.router.pending_holds)
        self.assertEqual(self.bus.authorized_departure, '2026-11-23T08:15:00+00:00')

    def test_rsu_rejects_unknown_obu(self):
        result=self.rsu.process(request(obu_id='OBU_9',trip_id='BUS_9'))
        self.assertEqual(result['status'],'UNKNOWN_OBU')

    def test_controller_rejects_wrong_trip(self):
        self.assertEqual(self.issue(trip_id='NOT_THAT_TRIP')['status'],'UNKNOWN_BUS_TRIP')

    def test_controller_rejects_unknown_event(self):
        self.assertEqual(self.issue(event_id='NO_TRAIN_EVENT')['status'],'UNKNOWN_TRAIN_EVENT')

    def test_controller_rejects_excessive_hold(self):
        self.assertEqual(self.issue(hold_until='2026-11-23T08:25:00+00:00')['status'],'INVALID_HOLD_WINDOW')

    def test_controller_rejects_wrong_direction(self):
        self.router.bus_registry[('OBU_1',self.obus[0]['trip_id'])]=copy.deepcopy(
            self.router.bus_registry[('OBU_1',self.obus[0]['trip_id'])])
        self.router.bus_registry[('OBU_1',self.obus[0]['trip_id'])]['payload']['stop_sequence']=['OEIRAS_P4','OTHER_TERMINAL']
        self.assertEqual(self.issue()['status'],'NOT_ELIGIBLE')

    def test_controller_ignores_unsolicited_hold_response(self):
        resp=make_message('HOLD_RESPONSE',sender_id='OBU_1',receiver_id='CONTROLLER',
             timestamp=NOW,payload={'request_id':'not-created','trip_id':'BUS_SIM_1608_001',
                                    'decision':'REJECTED'})
        resp['via_rsu_id']='RSU_1'
        self.assertEqual(self.router.process(resp)['status'],'UNKNOWN_REQUEST')

    def test_controller_rejects_replayed_request_id(self):
        self.bus.operator_decision='silent'
        self.issue()
        self.assertEqual(self.issue()['status'],'DUPLICATE_REQUEST')


if __name__=='__main__':
    unittest.main()
