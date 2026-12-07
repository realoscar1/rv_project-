import csv
import json
import tempfile
import unittest
from pathlib import Path
from sys import path

path.insert(0, str(Path(__file__).resolve().parents[1]))
from calcular_eta import load_config, speed_samples, predict_times


class CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.map_path = Path(__file__).resolve().parents[1] / 'road_map_9_panels.json'
        self.config = load_config(self.map_path)

    def test_geometry(self):
        self.assertAlmostEqual(self.config['route_length_m'], 5.4)
        self.assertEqual([x['panel_index'] for x in self.config['rsus']], [3, 6, 9])
        self.assertEqual([x['s_m'] for x in self.config['rsus']], [1.5, 3.3, 5.1])

    def test_speed_from_synthetic_known_times(self):
        rows = [dict(car_id='BUS_01', t_start_s='0', t_rsu1_s='5',
                     t_rsu2_s='11', t_rsu3_s='17', t_end_s='18')]
        v = speed_samples(rows, 'BUS_01', self.config)
        self.assertEqual(len(v), 1)
        self.assertAlmostEqual(v[0]['rsu1_rsu2'], 0.3)
        self.assertAlmostEqual(v[0]['rsu2_rsu3'], 0.3)

    def test_etas(self):
        etas = predict_times(self.config, 0.3, 0)
        self.assertEqual([t[0] for t in etas], ['RSU1', 'RSU2', 'RSU3', 'END'])
        self.assertAlmostEqual(etas[0][2], 5.0)
        self.assertAlmostEqual(etas[-1][2], 18.0)
        self.assertEqual(predict_times(self.config, 0.3, 3)[0][0], 'RSU2')
        self.assertAlmostEqual(etas[1][2], 11.0)
        self.assertAlmostEqual(etas[2][2], 17.0)

    def test_ignores_invalid_and_other_car(self):
        rows = [dict(car_id='BUS_02', t_start_s='0', t_rsu1_s='5',t_rsu2_s='8',t_rsu3_s='10',t_end_s='13'),
                dict(car_id='BUS_01',t_start_s='0',t_rsu1_s='5',t_rsu2_s='4',t_rsu3_s='10',t_end_s='13')]
        self.assertEqual(speed_samples(rows,'BUS_01',self.config), [])

    def test_invalid_speed(self):
        with self.assertRaises(ValueError):
            predict_times(self.config, 0.0, 0)


if __name__ == '__main__':
    unittest.main()
