"""Phase 11 reproducibility, paired comparison and simulation accounting."""
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from evaluation import run_evaluation
from metrics import summarize

class TestPhase11Evaluation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows,cls.summary=run_evaluation(runs=200,seed=42)

    def test_deterministic_seed(self):
        again,summary=run_evaluation(runs=200,seed=42)
        self.assertEqual(self.rows,again)
        self.assertEqual(self.summary,summary)

    def test_different_seed_changes_results(self):
        other,_=run_evaluation(runs=200,seed=43)
        self.assertNotEqual(self.rows,other)

    def test_hold_only_after_request_and_approval(self):
        for row in self.rows:
            if row['hold_applied']:
                self.assertTrue(row['hold_requested'])
                self.assertEqual(row['operator_decision'],'APPROVED')
                self.assertGreater(row['applied_hold_seconds'],0)
            if row['hold_confirmed']:
                self.assertTrue(row['hold_applied'])
                self.assertFalse(row['response_dropped'])

    def test_no_intervention_same_physical_result(self):
        for r in self.rows:
            if not r['hold_applied']:
                self.assertEqual(r['baseline_bus'],r['mobilink_bus'])
                self.assertEqual(r['baseline_arrival'],r['mobilink_arrival'])
                self.assertEqual(r['baseline_wait_seconds'],r['mobilink_wait_seconds'])

    def test_hold_does_not_reduce_first_bus_catch_rate(self):
        self.assertGreaterEqual(self.summary['mobilink']['first_bus_connections'],
                                self.summary['baseline']['first_bus_connections'])

    def test_aggregates_are_consistent(self):
        s=self.summary
        self.assertEqual(s['hold_requests'],sum(x['hold_requested'] for x in self.rows))
        self.assertEqual(s['approved_holds'],sum(x['hold_applied'] for x in self.rows))
        self.assertEqual(s['baseline']['no_known_connection'],sum(x['baseline_bus']=='NONE' for x in self.rows))
        self.assertEqual(s['mobilink']['no_known_connection'],sum(x['mobilink_bus']=='NONE' for x in self.rows))

    def test_unknown_service_times_censored(self):
        for r in self.rows:
            if r['baseline_bus']=='NONE':
                self.assertIsNone(r['baseline_arrival'])
                self.assertIsNone(r['baseline_wait_seconds'])
                self.assertIsNone(r['baseline_on_time'])

    def test_invalid_batch_size(self):
        for n in (0,10001):
            with self.assertRaises(ValueError):run_evaluation(runs=n)

    def test_realized_net_is_group_benefit_less_costs(self):
        for r in self.rows:
            self.assertEqual(r['observed_net_passenger_seconds'],
                r['observed_group_arrival_saving_seconds']-r['extra_onboard_delay_passenger_seconds']
                 -r['downstream_penalty_passenger_seconds'])

if __name__=='__main__': unittest.main()
