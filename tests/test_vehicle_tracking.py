import csv
import tempfile
import unittest
from pathlib import Path
from vehicle_tracking import load_profiles, estimate, snapshot

class TrackingTests(unittest.TestCase):
    def test_map_and_eta(self):
        geometry, profiles, _ = load_profiles('/nonexistent/measurements.csv')
        self.assertEqual([r['panel_index'] for r in geometry['rsus']], [3,6,9])
        s = estimate(geometry, [0.3]*4, 5)
        self.assertAlmostEqual(s['position_m'],1.5)
        self.assertAlmostEqual(s['rsus'][1]['eta_seconds'],6)
        self.assertAlmostEqual(s['end_eta_seconds'],13)
        self.assertTrue(estimate(geometry,[0.3]*4,19)['finished'])
        self.assertEqual(profiles['BUS_01']['samples'],0)

    def test_two_buses_and_tcp_state(self):
        d = snapshot(1,2,{'buses':[{'obu_id':'OBU_1','hold_state':'ACTIVE'}]}, path='/nonexistent/measurements.csv')
        self.assertAlmostEqual(d['buses'][0]['position_m'],.3)
        self.assertEqual(d['buses'][0]['tcp_state']['hold_state'],'ACTIVE')
        self.assertEqual(d['buses'][1]['position_m'],0)
        self.assertEqual(d['buses'][1]['speed_mps'],0)
        self.assertAlmostEqual(d['buses'][1]['rsus'][0]['eta_seconds'],4.75)

    def test_measured_csv_and_geometry_mismatch(self):
        row=dict(car_id='BUS_01',panel_rsu1=3,panel_rsu2=6,panel_rsu3=9,s_rsu1_m=1.5,s_rsu2_m=3.3,s_rsu3_m=5.1,route_length_m=5.4,t_start_s=0,t_rsu1_s=5,t_rsu2_s=11,t_rsu3_s=17,t_end_s=18)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'data.csv'
            with p.open('w',newline='') as f:
                w=csv.DictWriter(f,fieldnames=row.keys());w.writeheader();w.writerow(row);w.writerow({**row,'panel_rsu2':5})
            _,profiles,rejected=load_profiles(p)
            self.assertEqual(rejected,1)
            self.assertEqual(profiles['BUS_01']['source'],'MEASURED_CALIBRATION')
            self.assertEqual(profiles['BUS_01']['samples'],1)
            self.assertEqual(profiles['BUS_02']['source'],'ILLUSTRATIVE_NOT_MEASURED')

    def test_invalid_input(self):
        for value in (-1, float('nan'), float('inf'),3601):
            with self.assertRaises(ValueError):snapshot(value)

if __name__=='__main__':unittest.main()
