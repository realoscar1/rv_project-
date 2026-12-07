"""Oeiras planning pilot — explicit provenance, independent results, safety behaviour."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import load_controller_config, load_decision_policy
from train_sim import build_denm_events, load_scenario
from evaluation import run_evaluation
from mobilink import assess_connection
from protocol import make_message, relay_via_rsu

ROOT=Path(__file__).resolve().parents[1]
PILOT=ROOT/'config'/'scenario_oeiras_pilot.json'
DEMO=ROOT/'config'/'scenario_oeiras.json'

class OeirasPilotTests(unittest.TestCase):
    def setUp(self):
        self.pilot=json.loads(PILOT.read_text(encoding='utf8'))

    def test_loaders_accept_historical_profile(self):
        self.assertEqual(load_controller_config(PILOT).station_id, 'OEIRAS')
        self.assertEqual(load_decision_policy(PILOT).transfer_seconds, 240)
        self.assertEqual(len(build_denm_events(load_scenario(PILOT))),1)

    def test_planner_snapshot_and_label(self):
        self.assertIn('HISTORICAL',self.pilot['scenario_metadata']['status'])
        self.assertEqual(self.pilot['scenario_metadata']['reference_date'],'2026-10-22')
        self.assertTrue(any('not current' in x.lower() for x in [self.pilot['scenario_metadata']['bus_reference']]))

    def test_routes_and_stops(self):
        self.assertEqual([(x['route_id'],x['stop_id'],x['departure_time'][11:16]) for x in self.pilot['obus']],
                         [('1523','OEIRAS_P8','08:50'),('1529','OEIRAS_P5','08:50'),('1612','OEIRAS_P10','08:32')])
        self.assertEqual(self.pilot['obus'][2]['service_status'],'DEPARTED')

    def test_no_invented_later_departure(self):
        self.assertEqual(len(self.pilot['obus']),3)
        self.assertFalse(any(x['departure_time'][11:16]>'08:50' for x in self.pilot['obus']))

    def test_late_eta_returns_no_known_alternative(self):
        from datetime import timedelta
        train=build_denm_events(load_scenario(PILOT))[0]
        statuses=[]
        for b in self.pilot['obus']:
            payload={k:b[k] for k in ('route_id','trip_id','direction_id','stop_id','stop_sequence',
                                     'next_stop_index','service_status','departure_time','occupancy','can_hold')}
            payload['destination_arrival_time']=b['destination_arrival_time']
            msg=make_message('BUS_STATUS',sender_id=b['obu_id'],receiver_id='CONTROLLER',
                timestamp='2026-10-22T08:43:00+01:00',payload=payload)
            statuses.append(relay_via_rsu(msg,b['rsu_id']))
        d=assess_connection(train,statuses,load_decision_policy(PILOT),
                            now='2026-10-22T08:43:00+01:00',
                            target_stop_ids=tuple(self.pilot['controller']['target_stop_ids']))
        self.assertEqual(d['status'],'NO_KNOWN_NO_HOLD_ALTERNATIVE')
        self.assertEqual(d['ready_at'][11:16],'07:51')  # normalized to UTC by parse_time

    def test_pilot_reproducibility_and_censoring(self):
        a,sa=run_evaluation(runs=65,seed=15,scenario_path=PILOT)
        b,sb=run_evaluation(runs=65,seed=15,scenario_path=PILOT)
        self.assertEqual(a,b)
        self.assertEqual(sa,sb)
        self.assertIn('HISTORICAL',sa['source_status'])
        self.assertGreater(sa['unpaired_missing_arrival_scenarios'],0)
        self.assertEqual(sa['approved_holds'],0)

    def test_demo_stays_separate(self):
        demo=json.loads(DEMO.read_text())
        self.assertEqual(demo['obus'][0]['route_id'],'1608')
        self.assertEqual(self.pilot['obus'][0]['route_id'],'1523')
        self.assertNotEqual(demo['scenario_id'],self.pilot['scenario_id'])

    def test_separate_csv_export(self):
        with tempfile.TemporaryDirectory() as temp:
            target=Path(temp)
            run_evaluation(runs=12,seed=12,scenario_path=PILOT,output_dir=target)
            self.assertEqual(len((target/'evaluation_runs.csv').read_text().splitlines()),13)
            self.assertEqual(json.loads((target/'evaluation_summary.json').read_text())['scenario_id'],
                             self.pilot['scenario_id'])

if __name__=='__main__':unittest.main()
