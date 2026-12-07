import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from camera_bridge import validate_observation, OCR_SOURCE
from rail_bridge import RailBridge
from hardware.vehicle_adapter import DryRunMotor, run_pulse, hold_state, pins

ROOT = Path(__file__).resolve().parents[1]
TRAIN = 'CP_BOARD_20261202_CS_CAS_0845'
DATA = {'kind':'arrival_eta_cell','confirmed':True,'station_id':'OEIRAS',
        'train_id':TRAIN,'eta_hhmm':'08:50','observed_at':'2026-12-02T08:48:00+00:00'}


def net(state='NONE'):
    return {'buses':[{'obu_id':'OBU_1','hold_state':state}]}


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.rail = RailBridge(ROOT/'data/shared_oeiras.json')

    def test_arrival_delay(self):
        obs = validate_observation(self.rail.dataset(), DATA)
        self.assertEqual(obs['delay_minutes'],5)
        self.assertEqual(obs['observation_source'], OCR_SOURCE)
        self.rail.set_delay(TRAIN, 5, observation_source=OCR_SOURCE, observed_at=obs['observed_at'])
        self.assertEqual(self.rail.event(TRAIN)['payload']['observation_source'], OCR_SOURCE)

    def test_reject_ambiguous_input(self):
        for changed in ({'kind':'departures_board'}, {'confirmed':False},
                        {'train_id':'other'}, {'station_id':'OTHER'},
                        {'eta_hhmm':'09:35'}, {'eta_hhmm':'08:47'},
                        {'observed_at':'2026-12-07T08:48:00+00:00'},
                        {'observed_at':'2026-12-02T08:48:00'}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validate_observation(self.rail.dataset(), {**DATA,**changed})

    def test_manual_delay_source_restored(self):
        self.rail.set_delay(TRAIN,5,observation_source=OCR_SOURCE)
        self.rail.set_delay(TRAIN,3)
        self.assertEqual(self.rail.event(TRAIN)['payload']['observation_source'],'PANEL_V6_SIMULATION_NOT_OCR')


class HardwareTests(unittest.TestCase):
    def test_supplied_pin_map(self):
        self.assertEqual((pins.standby,pins.pwm_tm,pins.in1_tm,pins.in2_tm),(36,33,35,37))

    def test_hold_prevents_movement(self):
        motor = DryRunMotor()
        self.assertEqual(run_pulse(motor,lambda:net('ACTIVE'),'OBU_1'),'HOLD_ACTIVE_NO_MOTION')
        self.assertEqual(motor.commands,[('s',0)])

    def test_hold_during_pulse_stops(self):
        motor = DryRunMotor()
        states = iter([net(), net('ACTIVE')])
        self.assertEqual(run_pulse(motor,lambda:next(states),'OBU_1'),'STOPPED_ON_HOLD')
        self.assertEqual(motor.commands,[('f',20),('s',0)])

    def test_connection_loss_stops(self):
        motor = DryRunMotor()
        with patch('hardware.vehicle_adapter.hold_state', side_effect=['NONE', ValueError('offline')]):
            self.assertEqual(run_pulse(motor,lambda:net(),'OBU_1'),'STOPPED_NETWORK_UNAVAILABLE')
        self.assertEqual(motor.commands[-1],('s',0))

    def test_safe_limits(self):
        for duty,duration in ((31,.2),(20,1.1),(20,float('nan'))):
            with self.assertRaises(ValueError):
                run_pulse(DryRunMotor(),lambda:net(),'OBU_1',duty,duration)

    def test_successful_bounded_pulse(self):
        motor=DryRunMotor()
        now=[0.0]
        self.assertEqual(run_pulse(motor,lambda:net(),'OBU_1',20,.1,
                                  clock=lambda:now[0],sleep=lambda x:now.__setitem__(0,now[0]+x)),'PULSE_COMPLETE')
        self.assertEqual(motor.commands,[('f',20),('s',0)])


if __name__ == '__main__':
    unittest.main()
