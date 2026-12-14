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
        self.node=SimpleNamespace(config=dict(obu_id='OBU_1',trip_id='t',service_status='AT_STOP',departure_time=self.at(0)),authorized_departure=self.at(0),active_request_id=None,rsu_id='RSU_1')
        self.bus=dict(obu_id='OBU_1',registered=True,reported_at=self.at(-1),trip_id='t',rsu_id='RSU_1',pending_control=False,hold_state='NONE',departure=self.at(0),authorized_departure=self.at(0),peer_observations=[dict(obu_id='OBU_2',timestamp=self.at(-2))])
        self.event=dict(event_id='e',message_id='m',confirmed=['RSU_1'],cancelled=False,observed_at=self.at(-5),eta=self.at(-180))
        self.net=dict(live=True,external_obus_ready=True,simulation_clock=self.at(0),buses=[self.bus,dict(self.bus,obu_id='OBU_2',peer_observations=[dict(obu_id='OBU_1',timestamp=self.at(-2))])],ocr_evidence=[self.event])
        self.drive.observe({'payload':dict(event_id='e',source_message_id='m')})
    def step(self,seconds=0):
        return self.drive.evaluate(self.node,self.net,self.now+timedelta(seconds=seconds),lambda s:None,lambda:seconds)
    def test_two_armed_cars(self):
        from unittest.mock import Mock
        self.drive.mode = "hardware"
        self.drive.route = Mock()
        self.net["buses"][1]["motion"] = "HARDWARE_ARMED"
        self.assertEqual(self.step(), "BLOCKED_TRACK_BUSY")
        self.drive.route.start.assert_not_called()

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
