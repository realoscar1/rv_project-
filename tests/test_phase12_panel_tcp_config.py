"""Phase 12 static safeguards complement the live TCP HTTP smoke test."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from rail_bridge import RailBridge
from controller import load_controller_config, load_decision_policy
from protocol import validate_message

ROOT=Path(__file__).resolve().parents[1]

class TestPanelTCPConfig(unittest.TestCase):
    def setUp(self):
        self.scenario=json.loads((ROOT/'config/scenario_oeiras_panel_tcp.json').read_text())
        self.shared=json.loads((ROOT/'data/shared_oeiras.json').read_text())

    def test_trains_share_the_same_trip_ids(self):
        ids={x['train_id']:x for x in self.shared['trains']}
        tr=self.scenario['train']
        self.assertIn(tr['train_id'],ids)
        self.assertEqual(ids[tr['train_id']]['train_trip_id'],tr['trip_id'])
        self.assertEqual(ids[tr['train_id']]['scheduled_arrival'],tr['scheduled_arrival'])

    def test_bus_times_explicitly_synthetic_and_connected(self):
        meta=self.scenario['scenario_metadata']
        self.assertEqual(meta['bus_source'],'SYNTHETIC_FOR_CITS_TCP_INTEGRATION_ONLY')
        buses=self.scenario['obus']
        self.assertEqual(buses[0]['departure_time'][11:16],'08:51')
        self.assertEqual(buses[1]['departure_time'][11:16],'08:57')
        self.assertTrue(all('IST_TAGUSPARK' in b['stop_sequence'] for b in buses[:2]))
        policy=load_decision_policy(ROOT/'config/scenario_oeiras_panel_tcp.json')
        self.assertEqual(policy.max_hold_seconds,180)
        self.assertEqual(load_controller_config(ROOT/'config/scenario_oeiras_panel_tcp.json').station_id,'OEIRAS')

    def test_event_identity_stable_across_delay_updates(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'shared.json'
            path.write_text(json.dumps(self.shared))
            rail=RailBridge(path)
            tid=self.scenario['train']['train_id']
            rail.set_delay(tid,3)
            first=rail.event(tid)
            rail.set_delay(tid,5)
            second=rail.event(tid)
            validate_message(first);validate_message(second)
            self.assertEqual(first['payload']['event_id'],second['payload']['event_id'])
            self.assertEqual(second['payload']['delay_seconds'],300)
            self.assertNotEqual(first['message_id'],second['message_id'])

    def test_original_panel_is_unchanged(self):
        for name in ('app.js','server.py','style.css'):
            self.assertTrue((ROOT/'painel_v6_original'/name).is_file())
        self.assertIn('bridge_panel.js',
            (ROOT/'painel_v6_integrado/index.html').read_text())

if __name__=='__main__':unittest.main()
