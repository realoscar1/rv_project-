import unittest
from cooperative import run_cooperative

class CooperativeTests(unittest.TestCase):
    def test_user_example(self):
        d=run_cooperative({})
        self.assertEqual(d["ready_min"],8)
        self.assertEqual([x["hold_required_min"] for x in d["comparison"]],[5,3])
        self.assertEqual(d["decision"]["selected"]["obu_id"],"OBU_2")
        self.assertEqual(d["decision"]["selected"]["hold_seconds"],180)
        self.assertIsNone(d["decision"]["selected"]["net_passenger_seconds"])
        self.assertEqual([h["obu_id"] for h in d["active_holds"]],["OBU_2"])
        self.assertEqual([x["peer_received"] for x in d["comparison"]],[["OBU_2"],["OBU_1"]])
        self.assertEqual([e["kind"] for e in d["events"][:2]],["V2V_STATUS","V2V_STATUS"])
        self.assertTrue(any(e["kind"]=="BUS_STATUS" and e["to"]=="CONTROLLER" for e in d["events"]))

    def test_both_exceed_cap(self):
        self.assertEqual(run_cooperative({"bus1_dwell":0,"bus2_dwell":0})["active_holds"],[])

    def test_conservative_no_baseline(self):
        self.assertEqual(run_cooperative({"protect_without_alternative":False})["active_holds"],[])

    def test_no_wait_needed(self):
        self.assertEqual(run_cooperative({"bus1_eta":8,"bus2_eta":9})["active_holds"],[])

    def test_known_alternative_prefers_beneficial_hold(self):
        d=run_cooperative({"bus1_eta":5,"bus1_dwell":1,"bus2_eta":12})
        self.assertEqual(d["decision"]["selected"]["obu_id"],"OBU_1")
        self.assertEqual(d["decision"]["selected"]["hold_seconds"],120)
        self.assertGreater(d["decision"]["selected"]["net_passenger_seconds"],0)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError): run_cooperative({"max_hold":4})
