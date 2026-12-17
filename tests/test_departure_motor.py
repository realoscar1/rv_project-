import unittest
from datetime import datetime,timedelta
from types import SimpleNamespace
from departure_motor import DepartureMotor
from hardware.vehicle_adapter import DryRunMotor

class TestDepartureMotor(unittest.TestCase):
    def setUp(self):
        self.now=datetime.fromisoformat('2026-12-14T09:00:00+00:00')
        self.at=lambda s:(self.now+timedelta(seconds=s)).isoformat()
        self.motor=DryRunMotor()
        self.drive=DepartureMotor(self.motor,20,.25,'dry-run')
        self.node=SimpleNamespace(config=dict(obu_id='OBU_1',trip_id='t',service_status='AT_STOP',departure_time=self.at(0)),authorized_departure=self.at(0),active_request_id=None,rsu_id='RSU_1',max_hold_seconds=180)
        self.bus=dict(obu_id='OBU_1',registered=True,reported_at=self.at(-1),trip_id='t',rsu_id='RSU_1',pending_control=False,hold_state='NONE',departure=self.at(0),authorized_departure=self.at(0),peer_observations=[dict(obu_id='OBU_2',timestamp=self.at(-2))])
        self.event=dict(event_id='e',message_id='m',confirmed=['RSU_1'],cancelled=False,observed_at=self.at(-5),eta=self.at(-180))
        self.net=dict(live=True,external_obus_ready=True,simulation_clock=self.at(0),buses=[self.bus,dict(self.bus,obu_id='OBU_2',peer_observations=[dict(obu_id='OBU_1',timestamp=self.at(-2))])],ocr_evidence=[self.event])
        self.drive.observe({'payload':dict(event_id='e',source_message_id='m')})
    def step(self,seconds=0):
        return self.drive.evaluate(self.node,self.net,self.now+timedelta(seconds=seconds),lambda s:None,lambda:seconds/self.node.config.get("panel_speed",1))
    def test_two_armed_cars(self):
        from unittest.mock import Mock
        self.drive.mode = "hardware"
        self.drive.route = Mock()
        self.net["buses"][1]["motion"] = "HARDWARE_ARMED"
        self.assertEqual(self.step(), "BLOCKED_TRACK_BUSY")
        self.drive.route.start.assert_not_called()

    def dual(self):
        from unittest.mock import Mock
        self.drive.route = Mock()
        self.drive.route.start.return_value = "TO_P5"
        self.node.config.update(track_lane=1, track_session="session")
        self.bus.update(track_lane=1, hold_origin_state=None)
        self.bus["motion"] = "HARDWARE_WAIT_DEPARTURE"
        self.net["buses"][1].update(track_lane=2, motion="HARDWARE_WAIT_DEPARTURE")
        self.net.update(dual_track=True, session="session", lanes={"OBU_1": 1, "OBU_2": 2})
        self.node.peer_registry = {"OBU_2": dict(sender_id="OBU_2", receiver_id="OBU_1",
            timestamp=self.at(-1), payload=dict(track_lane=2, trip_id="t"))}

    def refresh_time(self, seconds):
        self.net["simulation_clock"] = self.at(seconds)
        for bus in self.net["buses"]:
            bus["reported_at"] = self.at(seconds-1)
            bus["peer_observations"][0]["timestamp"] = self.at(seconds-1)
        self.node.peer_registry["OBU_2"]["timestamp"] = self.at(seconds-1)

    def test_two_lanes_regular_departure_before_train(self):
        self.dual()
        self.drive.mode = "hardware"  # mock route; no GPIO
        self.event["eta"] = self.at(120)  # +7 scenario, train arrives after OBU_1
        self.assertEqual(self.step(), "TO_P5")
        self.drive.route.start.assert_called_once()

    def test_two_lanes_regular_after_train(self):
        self.dual()
        self.event["eta"] = self.at(-180)
        self.assertEqual(self.step(), "TO_P5")

    def test_two_lanes_regular_without_rail_event(self):
        self.dual()
        self.net["ocr_evidence"] = []
        self.assertEqual(self.step(), "TO_P5")

    def test_two_lanes_same_lane_blocked(self):
        self.dual()
        self.net["buses"][1]["track_lane"] = 1
        self.assertEqual(self.step(), "BLOCKED_TRACK_CONFIG")
        self.drive.route.start.assert_not_called()

    def test_two_lanes_peer_disagrees(self):
        self.dual()
        self.node.peer_registry["OBU_2"]["payload"]["track_lane"] = 1
        self.assertEqual(self.step(), "BLOCKED_TRACK_CONFIG")

    def test_two_lanes_peer_missing(self):
        self.dual()
        self.node.peer_registry = {}
        self.assertEqual(self.step(), "BLOCKED_TRACK_CONFIG")

    def test_two_lanes_requires_explicit_controller_mode(self):
        self.dual()
        self.net["dual_track"] = False
        self.assertEqual(self.step(), "BLOCKED_TRACK_CONFIG")

    def test_two_lanes_controller_restarted(self):
        self.dual()
        self.net["session"] = "new"
        self.assertEqual(self.step(), "BLOCKED_TRACK_CONFIG")

    def test_two_lanes_no_unconfirmed_hold_departure(self):
        self.dual()
        self.bus["pending_control"] = True
        self.assertEqual(self.step(), "BLOCKED_AUTHORIZATION")

    def setup_held(self):
        self.dual()
        self.drive.hold_event = "e"
        self.node.active_request_id = "h"
        self.node.authorized_departure = self.at(120)
        self.bus.update(authorized_departure=self.at(120), hold_state="ACTIVE",
                        hold_request_id="h", hold_event_id="e", hold_origin_state="ACTIVE")
        # T+4 arrival, T+5 planned departure, T+7 authorized departure.
        self.event.update(eta=self.at(-60), observed_at=self.at(-62))
        self.refresh_time(-60)

    def expire_held(self):
        self.bus.update(hold_state="NONE", hold_origin_state="EXPIRED")
        self.refresh_time(120)

    def test_two_lanes_held_departure_after_row_disappears(self):
        self.setup_held()
        self.assertEqual(self.step(-60), "WAIT_HOLD")
        self.expire_held()
        self.assertEqual(self.step(120), "TO_P5")
        self.assertEqual(self.drive.departure_basis, "HOLD_DEADLINE")
        self.drive.route.start.assert_called_once()
        self.assertEqual(self.event["observed_at"], self.at(-62))

    def test_two_lanes_physical_report_stale_before_eta_at_3x(self):
        # Reproduce 12:16:22 OCR, 12:19 ETA, 12:20 planned, 12:22 HOLD deadline.
        self.setup_held()
        self.node.config["panel_speed"] = 3
        self.event.update(observed_at=self.at(-218), eta=self.at(-60))
        self.assertGreater((-60+218)/3, 45)
        self.assertEqual(self.step(-60), "WAIT_HOLD")
        self.refresh_time(0)
        self.assertEqual(self.step(0), "WAIT_HOLD")
        self.drive.route.start.assert_not_called()
        self.expire_held()
        self.assertEqual(self.step(120), "TO_P5")
        self.assertEqual(self.drive.departure_basis, "HOLD_DEADLINE")
        self.assertEqual(self.event["observed_at"], self.at(-218))

    def test_two_lanes_held_no_ocr_at_agreed_deadline(self):
        self.setup_held()
        self.net["ocr_evidence"] = []
        self.expire_held()
        self.assertEqual(self.step(120), "TO_P5")
        self.assertEqual(self.drive.departure_basis, "HOLD_DEADLINE")

    def test_two_lanes_held_cancelled_train_does_not_extend_hold(self):
        self.setup_held()
        self.event["cancelled"] = True
        self.expire_held()
        self.assertEqual(self.step(120), "TO_P5")

    def test_two_lanes_held_changed_eta_does_not_extend_hold(self):
        self.setup_held()
        self.event["eta"] = self.at(180)
        self.expire_held()
        self.assertEqual(self.step(120), "TO_P5")

    def test_two_lanes_held_pending_cancellation_blocked(self):
        self.setup_held()
        self.expire_held()
        self.bus["pending_control"] = True
        self.assertEqual(self.step(120), "BLOCKED_AUTHORIZATION")
        self.drive.route.start.assert_not_called()

    def test_two_lanes_wrong_hold_event(self):
        self.setup_held()
        self.bus["hold_event_id"] = "different"
        self.expire_held()
        self.assertEqual(self.step(120), "BLOCKED_AUTHORIZATION")

    def test_two_lanes_wrong_hold_request(self):
        self.setup_held()
        self.bus["hold_request_id"] = "different"
        self.expire_held()
        self.assertEqual(self.step(120), "BLOCKED_AUTHORIZATION")

    def test_two_lanes_missing_local_hold_approval(self):
        self.setup_held()
        self.node.active_request_id = None
        self.expire_held()
        self.assertEqual(self.step(120), "BLOCKED_AUTHORIZATION")

    def test_two_lanes_excessive_hold_not_authorized(self):
        self.setup_held()
        self.node.authorized_departure = self.at(181)
        self.bus.update(authorized_departure=self.at(181), hold_state="NONE", hold_origin_state="EXPIRED")
        self.refresh_time(181)
        self.assertEqual(self.step(181), "BLOCKED_AUTHORIZATION")

    def test_two_lanes_confirmed_release(self):
        self.dual()
        self.bus.update(authorized_departure=self.at(0), hold_origin_state="CANCELLED")
        self.net["ocr_evidence"] = []
        self.assertEqual(self.step(), "TO_P5")

    def test_once(self):
        self.step();self.step(2)
        self.assertEqual(self.motor.commands,[('f',20),('s',0)])
    def test_hold_until_expiry(self):
        self.node.active_request_id='hold'
        self.node.authorized_departure=self.at(3)
        self.assertEqual(self.step(),'WAIT_HOLD')
        self.assertFalse(self.motor.commands)
        self.net['simulation_clock']=self.at(3)
        self.bus['authorized_departure']=self.at(3)
        self.assertEqual(self.step(3),'DRY_RUN_COMPLETE')
    def test_cancel_before_departure(self):
        self.node.active_request_id='hold'
        self.node.authorized_departure=self.at(60)
        self.assertEqual(self.step(-10),'WAIT_HOLD')
        self.node.authorized_departure=self.at(0)
        self.node.active_request_id=None
        self.assertEqual(self.step(-1),'WAIT_DEPARTURE')
        self.assertEqual(self.step(),'DRY_RUN_COMPLETE')
    def test_no_replay_after_failure(self):
        self.net['external_obus_ready']=False
        self.step()
        self.net['external_obus_ready']=True
        self.step()
        self.assertEqual(self.motor.commands,[('s',0)])
    def test_stale_camera(self):
        self.event['observed_at']=self.at(-50)
        self.assertEqual(self.step(),'BLOCKED_OCR')
    def test_wrong_trip(self):
        self.bus['trip_id']='different'
        self.assertEqual(self.step(),'BLOCKED_AUTHORIZATION')
    def test_unknown_hold(self):
        self.bus['hold_state']='UNKNOWN'
        self.assertEqual(self.step(),'BLOCKED_AUTHORIZATION')
    def test_pending(self):
        self.bus['pending_control']=True
        self.assertEqual(self.step(),'BLOCKED_AUTHORIZATION')
    def test_missing_transfer(self):
        self.event['message_id']='new'
        self.assertEqual(self.step(),'BLOCKED_OCR')
    def test_cancelled_train(self):
        self.event['cancelled']=True
        self.assertEqual(self.step(),'BLOCKED_OCR')
    def test_stale_peer(self):
        self.bus['peer_observations'][0]['timestamp']=self.at(-20)
        self.assertEqual(self.step(),'BLOCKED_V2V')
    def test_interrupt_stops(self):
        def interrupt(_): raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.drive.evaluate(self.node,self.net,self.now,interrupt)
        self.assertEqual(self.motor.commands[-1],('s',0))
        self.assertTrue(self.drive.final)

    def test_gpio_adapter_with_mock_driver(self):
        from unittest.mock import MagicMock,patch
        import sys
        from hardware.vehicle_adapter import GPIOMotor
        gpio=MagicMock()
        gpio.HIGH=1
        gpio.LOW=0
        pi=MagicMock()
        pi.GPIO=gpio
        with patch.dict(sys.modules,{'RPi':pi,'RPi.GPIO':gpio}):
            hw=GPIOMotor()
            try:
                self.drive.motor=hw
                self.drive.mode='hardware'
                self.assertEqual(self.step(),'PULSE_COMPLETE')
                gpio.output.assert_any_call(37,1)
                gpio.output.assert_any_call(36,1)
                pwm=gpio.PWM.return_value
                pwm.ChangeDutyCycle.assert_any_call(20)
                pwm.ChangeDutyCycle.assert_called_with(0)
            finally: hw.close()
            gpio.cleanup.assert_called_once()
