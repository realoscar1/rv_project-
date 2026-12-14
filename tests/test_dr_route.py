import json
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest
from datetime import datetime, timedelta, timezone
from dr_route import DeadReckoning
from hardware.vehicle_adapter import DryRunMotor
from obu_app import OBUNode


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.motor = DryRunMotor()
        self.route = DeadReckoning('OBU_1', 20, self.motor, p5=2, dwell=2,
                                   simulated_speed=1, clock=lambda: 0.)
        self.route.last = 0
        self.route.velocity = 1
        self.route.margin = 0
        self.route.network_deadline = 10
        self.route.state = 'TO_P5'

    def test_dwell_and_end(self):
        for i in range(1, 16):
            self.route.step(i/4)
        self.assertEqual(self.route.report()['position_m'], 2)
        self.assertEqual(self.route.report()['speed_mps'], 0)
        self.assertEqual(self.motor.commands, [('s', 0)])
        for i in range(16, 36):
            self.route.step(i/4)
        self.assertEqual(self.route.report()['position_m'], 5.4)
        self.assertEqual(self.motor.commands, [('s', 0), ('f', 20), ('s', 0)])
        self.assertEqual(self.route.start(), 'ROUTE_CUTOFF')

    def test_expired_link_during_dwell(self):
        self.route.network_deadline = 3
        for i in range(1, 20):
            self.route.step(i/4)
        self.assertEqual(self.route.state, 'ROUTE_TIMEOUT')
        self.assertNotIn(('f', 20), self.motor.commands)

    def profile(self, speeds=(.3, .3, .3)):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'profile.json'
        path.write_text(json.dumps(dict(obu='OBU_1', duty=20,
            runs=[dict(distance=v*4, seconds=4, coast=.06) for v in speeds])))
        return path

    def test_calibrated_dwell_without_sensor_or_network_reads(self):
        route = DeadReckoning('OBU_1', 20, self.motor, p5=2, dwell=2,
                              profile=self.profile(), clock=lambda: 0.)
        with patch('dr_route.threading.Thread'):
            route.start()
        route.network_deadline = 40
        for i in range(1, 61):
            route.step(i/10)
        before = route.report()
        self.assertEqual(before['phase'], 'AT_P5')
        self.assertEqual(before['source'], 'DR_CALIBRATED')
        self.assertLess(before['position_m'], 2)
        route.step(6.1)
        self.assertEqual(before, route.report())
        for i in range(62, 241):
            route.step(i/10)
        self.assertEqual(route.state, 'ROUTE_CUTOFF')
        self.assertLess(route.s, 5.4)
        self.assertEqual(self.motor.commands, [('f',20), ('s',0), ('f',20), ('s',0)])

    def test_wrong_profile(self):
        for car,duty in [('OBU_2',20),('OBU_1',25)]:
            with self.assertRaises(ValueError):
                DeadReckoning(car, duty, self.motor, p5=2, dwell=2, profile=self.profile())

    def test_invalid_calibration(self):
        for speeds in [(.2,.3,.4), (.3,), (.3,0,.3), (.3,float("nan"),.3)]:
            with self.assertRaises(ValueError):
                DeadReckoning('OBU_1', 20, self.motor, p5=2, dwell=2, profile=self.profile(speeds))

    def test_missing_profile(self):
        with self.assertRaises(ValueError):
            DeadReckoning('OBU_1', 20, self.motor, p5=2, dwell=2)

    def test_no_restart_after_clock_gap(self):
        self.route.step(.31)
        self.assertEqual(self.route.start(), 'ROUTE_TIMEOUT')
        self.assertEqual(self.motor.commands, [('s',0)])

    def test_heartbeat_timeout(self):
        self.route.started = True
        self.route.clock = lambda: 11
        self.route.heartbeat()
        self.assertEqual(self.route.state, 'ROUTE_LINK')

    def test_bad_geometry(self):
        for s in (0, 5.4, float('nan')):
            with self.assertRaises(ValueError):
                DeadReckoning('OBU_1', 20, self.motor, p5=s, dwell=2, simulated_speed=1)

    def test_local_veto(self):
        now = datetime.now(timezone.utc)
        until = now + timedelta(seconds=90)
        cfg = dict(autonomous=True, departure_time=until.isoformat(), service_status='AT_STOP',
                   predicted_stop_arrival=now.isoformat(), speed_mps=0)
        node = OBUNode(cfg, 'C', 'R', now.isoformat())
        self.assertFalse(node.local_feasible(now, until))
        node.peer_registry['OBU_2'] = {'timestamp': now.isoformat()}
        self.assertTrue(node.local_feasible(now, until))
        self.assertFalse(node.local_feasible(now+timedelta(seconds=7), until))
        cfg['speed_mps'] = .3
        self.assertFalse(node.local_feasible(now, until))
