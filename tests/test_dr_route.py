import unittest
from datetime import datetime, timedelta, timezone
from dr_route import DeadReckoning
from hardware.vehicle_adapter import DryRunMotor
from obu_app import OBUNode


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.motor = DryRunMotor()
        self.route = DeadReckoning('', 'OBU_1', 20, self.motor, p5=2, dwell=2,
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

    def test_missing_camera(self):
        drive = DeadReckoning('', 'OBU_1', 20, self.motor, p5=2, dwell=2,
                              read=lambda: {'enabled': False})
        self.assertEqual(drive.start(), 'ROUTE_START_FAILED')
        self.assertEqual(self.motor.commands, [('s', 0)])

    def test_camera_drift(self):
        self.route.camera = True
        self.route.position = .9
        self.route.step(.1)
        self.assertEqual(self.route.state, 'ROUTE_DRIFT')

    def test_bad_geometry(self):
        for s in (0, 5.4, float('nan')):
            with self.assertRaises(ValueError):
                DeadReckoning('', 'OBU_1', 20, self.motor, p5=s, dwell=2)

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
