"""CP published snapshot, deterministic delay and date-aware GTFS parser."""
import json
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path
from hybrid_data import build_dataset, build_gtfs_scenario, cp_trains, gtfs_buses, active_services
from rail_bridge import RailBridge
from protocol import validate_message

GTFS={
  'stops.txt':'''stop_id,stop_name,stop_lat,stop_lon\nS1,Oeiras (Estação Norte),38.69,-9.32\nS2,Av Prof Dr Cavaco Silva (IST),38.71,-9.32\nS3,Cascais (Estação),38.69,-9.41\n''',
  'routes.txt':'''route_id,route_short_name\nR1,1529\nR2,1523\n''',
  'trips.txt':'''route_id,service_id,trip_id,trip_headsign,direction_id\nR1,SCHOOL,T1,Taguspark,0\nR2,SCHOOL,T2,Taguspark,0\nR1,OFF,T3,Taguspark,0\nR1,SCHOOL,T4,Oeiras,1\n''',
  'calendar.txt':'''service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nSCHOOL,1,1,1,1,1,0,0,20261201,20261231\nOFF,0,0,0,0,0,0,0,20261201,20261231\n''',
  'calendar_dates.txt':'''service_id,date,exception_type\nSCHOOL,20261203,2\nOFF,20261202,1\n''',
  'stop_times.txt':'''trip_id,arrival_time,departure_time,stop_id,stop_sequence\nT1,08:49:00,08:49:00,S1,1\nT1,09:15:00,09:15:00,S2,15\nT2,09:05:00,09:05:00,S1,1\nT2,09:27:00,09:27:00,S2,19\nT3,09:10:00,09:10:00,S1,1\nT3,09:30:00,09:30:00,S2,19\nT4,08:31:00,08:31:00,S2,1\nT4,08:51:00,08:51:00,S1,20\n'''
}

class HybridTests(unittest.TestCase):
    def test_published_cp_snapshot(self):
        t=cp_trains(date(2026,12,2))
        self.assertEqual(len(t),20)
        self.assertTrue(any(x['scheduled_arrival'].endswith('08:45:00+00:00') for x in t))
        self.assertFalse(any(x['train_number_verified'] for x in t))
        with self.assertRaises(ValueError):cp_trains(date(2026,12,5))

    def test_data_provenance(self):
        d=build_dataset(date(2026,12,2))
        self.assertEqual(d['data_quality']['bus'],'NOT_LOADED_NO_BUS_SCHEDULES')
        self.assertEqual(d['buses'],[])
        self.assertIsNone(build_gtfs_scenario(d))

    def test_bridge_delay_and_valid_event(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'data.json'
            path.write_text(json.dumps(build_dataset(date(2026,12,2))),encoding='utf-8')
            r=RailBridge(path)
            tid=r.dataset()['trains'][0]['train_id']
            with self.assertRaises(ValueError):r.event(tid)
            x=r.set_delay(tid,5)
            self.assertEqual(x['delay_minutes'],5)
            self.assertEqual(r.dataset()['data_quality']['cp'],'PUBLISHED_CP_TIMETABLE_NOV_8_2026_WEEKDAY_SAMPLE_NOT_REALTIME')
            event=r.event(tid)
            validate_message(event)
            self.assertEqual(event['payload']['delay_seconds'],300)
            self.assertEqual(event['payload']['observation_source'],'PANEL_V6_SIMULATION_NOT_OCR')
            self.assertEqual(json.loads(path.read_text())['trains'][0]['delay_minutes'],0)
            with self.assertRaises(ValueError):r.set_delay(tid,True)
            with self.assertRaises(ValueError):r.set_delay('UNKNOWN',3)

    def test_gtfs_uses_actual_stop_sequence_and_calendar(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'test.zip'
            with zipfile.ZipFile(p,'w') as z:
                for n,s in GTFS.items():z.writestr(n,s)
            rows=gtfs_buses(p,date(2026,12,2))
            self.assertEqual([r['trip_id'] for r in rows],['T1','T2','T3'])
            self.assertEqual(rows[0]['route_id'],'1529')
            self.assertEqual(rows[0]['origin_stop_id'],'S1')
            self.assertTrue(rows[0]['arrival_time'].endswith('09:15:00+00:00'))
            self.assertEqual(rows[0]['source'],'CARRIS_METROPOLITANA_GTFS_STATIC')
            self.assertEqual(len(gtfs_buses(p,date(2026,12,3))),0) # SCHOOL exception removed
            scenario=build_gtfs_scenario(build_dataset(date(2026,12,2),rows))
            self.assertEqual(scenario['obus'][0]['trip_id'],'T1')
            self.assertEqual(scenario['obus'][1]['trip_id'],'T2')
            self.assertEqual(scenario['obus'][0]['stop_id'],'S1')
            self.assertEqual(scenario['obus'][0]['stop_sequence'],['S1','S2'])
            self.assertEqual(scenario['controller']['target_stop_ids'],['S1'])

if __name__=='__main__':unittest.main()
