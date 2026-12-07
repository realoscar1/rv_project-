"""Phase 4 RSU unit tests and TCP integration checks."""
from __future__ import annotations

import copy
import socket
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from controller import ControllerRouter, load_controller_config, serve as serve_controller
from demo_obu_sender import build_obu_messages
from protocol import encode_message, make_message, relay_via_rsu
from rsu_app import RSUNode, serve as serve_rsu
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario


def free_port():
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1',0))
        return s.getsockname()[1]


class TestRSU(unittest.TestCase):
    def setUp(self):
        import json
        self.controller_cfg=load_controller_config(DEFAULT_SCENARIO)
        self.obus=json.loads(Path(DEFAULT_SCENARIO).read_text())['obus']
        self.delivered=[]
        self.node=RSUNode(self.controller_cfg.rsus[0],
            self.controller_cfg.controller_id, self.controller_cfg.listen_host,
            self.controller_cfg.listen_port,
            sender=lambda host,port,msg: self.delivered.append(msg))
        self.cam,self.status=build_obu_messages(self.obus[0],rsu_id='RSU_1')

    def test_cam_discovers_obu_but_does_not_request_hold(self):
        result=self.node.process(self.cam)
        self.assertEqual(result['status'],'OBU_DISCOVERED')
        self.assertIn('OBU_1',self.node.cam_registry)
        self.assertEqual(self.delivered,[])

    def test_bus_status_requires_cam(self):
        self.assertEqual(self.node.process(self.status)['status'],'CAM_REQUIRED')
        self.assertEqual(self.delivered,[])

    def test_bus_status_relay_preserves_origin_and_marks_rsu(self):
        self.node.process(self.cam)
        self.assertEqual(self.node.process(self.status)['status'],'SENT_NOT_ACKNOWLEDGED')
        self.assertEqual(len(self.delivered),1)
        relayed=self.delivered[0]
        self.assertEqual(relayed['sender_id'],'OBU_1')
        self.assertEqual(relayed['receiver_id'],'CONTROLLER')
        self.assertEqual(relayed['message_id'],self.status['message_id'])
        self.assertEqual(relayed['via_rsu_id'],'RSU_1')
        self.assertEqual(relayed['payload']['trip_id'],'BUS_SIM_1608_001')

    def test_duplicate_cam_and_status_ignored(self):
        self.node.process(self.cam)
        self.assertEqual(self.node.process(self.cam)['status'],'DUPLICATE')
        self.node.process(self.status)
        self.assertEqual(self.node.process(self.status)['status'],'DUPLICATE')
        self.assertEqual(len(self.delivered),1)

    def test_older_timestamp_rejected(self):
        self.node.process(self.cam)
        newer=copy.deepcopy(self.cam)
        newer['message_id']='newer'
        newer['timestamp']='2026-11-23T08:13:00+00:00'
        self.node.process(newer)
        older=copy.deepcopy(self.cam)
        older['message_id']='older'
        self.assertEqual(self.node.process(older)['status'],'STALE')

    def test_other_bus_stop_not_captured(self):
        self.node.process(self.cam)
        bad=copy.deepcopy(self.status)
        bad['payload']['stop_sequence']=['OEIRAS_REMOTE_STOP','OTHER_TERMINAL']
        bad['payload']['stop_id']='OEIRAS_REMOTE_STOP'
        self.assertEqual(self.node.process(bad)['status'],'STOP_NOT_COVERED')

    def test_wrong_receiver_and_controller_sender(self):
        fake=copy.deepcopy(self.status)
        fake['receiver_id']='RSU_2'
        self.assertEqual(self.node.process(fake)['status'],'WRONG_RECEIVER')
        event=ControllerRouter(self.controller_cfg,sender=lambda *_:None)
        from train_sim import build_denm_events
        train=build_denm_events(load_scenario(DEFAULT_SCENARIO))[0]
        from protocol import make_message
        fake_event=make_message('TRANSFER_EVENT','FAKE',receiver_id='RSU_1',
                timestamp=train['timestamp'],payload={
                    'event_id':'a','train_trip_id':'a','station_id':'OEIRAS',
                    'eta':train['payload']['eta'],'transfer_seconds':180,
                    'target_stop_ids':['OEIRAS_P4']})
        self.assertEqual(self.node.process(fake_event)['status'],'UNEXPECTED_CONTROLLER')

    def test_transfer_event_reception(self):
        events=[]
        router=ControllerRouter(self.controller_cfg,sender=lambda rsu,msg:events.append(msg))
        router.process(build_denm_events(load_scenario(DEFAULT_SCENARIO))[0])
        event=next(m for m in events if m['receiver_id']=='RSU_1')
        result=self.node.process(event)
        self.assertEqual(result['status'],'TRANSFER_STORED')
        self.assertEqual(result['stops'],['OEIRAS_P4'])
        self.assertEqual(self.node.process(event)['status'],'DUPLICATE')

    def test_forward_failure_can_retry_same_bus_status(self):
        self.node.process(self.cam)
        def failing(*args):
            raise ConnectionRefusedError('offline')
        self.node.sender=failing
        self.assertEqual(self.node.process(self.status)['status'],'FORWARD_FAILED')
        self.node.sender=lambda host,port,msg:self.delivered.append(msg)
        self.assertEqual(self.node.process(self.status)['status'],'SENT_NOT_ACKNOWLEDGED')
        self.assertEqual(len(self.delivered),1)

    def test_controller_keeps_only_relevant_bus_status(self):
        router=ControllerRouter(self.controller_cfg,sender=lambda *_:None)
        self.node.process(self.cam)
        self.node.process(self.status)
        self.assertEqual(router.process(self.delivered[0])['status'],'BUS_STATUS_RECORDED')
        self.assertIn(('OBU_1','BUS_SIM_1608_001'),router.bus_registry)
        self.assertEqual(router.process(self.delivered[0])['status'],'DUPLICATE')
        remote_cam,remote_status=build_obu_messages(self.obus[2],rsu_id='RSU_3')
        remote_node=RSUNode(self.controller_cfg.rsus[2],self.controller_cfg.controller_id,
                            '127.0.0.1',1,sender=lambda host,port,msg: self.delivered.append(msg))
        remote_node.process(remote_cam)
        remote_node.process(remote_status)
        self.assertEqual(router.process(self.delivered[1])['status'],'STOP_NOT_RELEVANT')
        self.assertEqual(len(router.bus_registry),1)

    def test_two_rsus_same_bus_does_not_double_count(self):
        second_rsu=replace(self.controller_cfg.rsus[1],served_stop_ids=('OEIRAS_P4',))
        router=ControllerRouter(replace(self.controller_cfg,rsus=(self.controller_cfg.rsus[0],second_rsu)),
                                sender=lambda *_:None)
        self.node.process(self.cam)
        self.node.process(self.status)
        r1=self.delivered[0]
        r2=relay_via_rsu(self.status,'RSU_2',receiver_id='CONTROLLER')
        self.assertEqual(router.process(r1)['status'],'BUS_STATUS_RECORDED')
        self.assertEqual(router.process(r2)['status'],'DUPLICATE')
        self.assertEqual(len(router.bus_registry),1)

    def test_tcp_rsu_and_controller_bus_status(self):
        """Two real listening sockets: CAM + BUS_STATUS -> RSU -> controller."""
        cport,rport=free_port(),free_port()
        cfg=replace(self.controller_cfg,listen_port=cport)
        router=ControllerRouter(cfg,sender=lambda *_:None)
        controller_seen=[]
        controller_ready=threading.Event()
        rsu_ready=threading.Event()

        # The original serve_controller counts DENMs, not BUS_STATUS, so
        # execute a one-message TCP listener to exercise the same router.process.
        def receive_one():
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                s.bind(('127.0.0.1',cport)); s.listen(1); s.settimeout(5)
                controller_ready.set()
                conn,_=s.accept()
                with conn,conn.makefile('rb') as stream:
                    from protocol import decode_message
                    controller_seen.append(router.process(decode_message(stream.readline())))

        rscfg=replace(cfg.rsus[0],port=rport)
        node=RSUNode(rscfg,cfg.controller_id,'127.0.0.1',cport)
        cthread=threading.Thread(target=receive_one,daemon=True)
        rthread=threading.Thread(target=lambda:serve_rsu(node,'127.0.0.1',rport,2,rsu_ready),daemon=True)
        cthread.start(); rthread.start()
        self.assertTrue(controller_ready.wait(3))
        self.assertTrue(rsu_ready.wait(3))
        with socket.create_connection(('127.0.0.1',rport),timeout=2) as conn:
            conn.sendall(encode_message(self.cam))
            conn.sendall(encode_message(self.status))
        cthread.join(3);rthread.join(3)
        self.assertFalse(cthread.is_alive())
        self.assertFalse(rthread.is_alive())
        self.assertEqual(controller_seen[0]['status'],'BUS_STATUS_RECORDED')
        self.assertEqual(list(router.bus_registry),[('OBU_1','BUS_SIM_1608_001')])

if __name__=='__main__':
    unittest.main()
