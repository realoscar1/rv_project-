"""Phase 6: trip-aware selection and passenger impact estimation tests."""
from __future__ import annotations

import copy
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mobilink import DecisionPolicy, assess_connection
from controller import ControllerRouter, load_controller_config, load_decision_policy
from protocol import make_message, relay_via_rsu
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario

NOW = "2026-11-23T08:12:50+00:00"


def fixtures():
    config = json.loads(DEFAULT_SCENARIO.read_text(encoding="utf-8"))
    messages = []
    for obu in config["obus"]:
        payload = {key: obu[key] for key in (
            "route_id", "trip_id", "direction_id", "stop_id", "stop_sequence",
            "next_stop_index", "service_status", "departure_time", "occupancy",
            "can_hold", "destination_arrival_time", "downstream_impact_passenger_seconds")}
        msg = make_message("BUS_STATUS", sender_id=obu["obu_id"], receiver_id="CONTROLLER",
                           timestamp="2026-11-23T08:11:25+00:00", payload=payload)
        messages.append(relay_via_rsu(msg, obu["rsu_id"]))
    train = build_denm_events(load_scenario(DEFAULT_SCENARIO))
    return train, messages


class TestAutomaticSelection(unittest.TestCase):
    def setUp(self):
        self.events, self.buses = fixtures()
        self.policy = load_decision_policy(DEFAULT_SCENARIO)
        self.targets = ("OEIRAS_P4", "OEIRAS_P5")

    def decide(self, event=None, buses=None, policy=None):
        return assess_connection(event if event is not None else self.events[0],
                                 buses if buses is not None else self.buses,
                                 policy if policy is not None else self.policy,
                                 now=NOW, target_stop_ids=self.targets)

    def test_selects_obu1_not_nearby_irrelevant_obu3(self):
        outcome = self.decide()
        self.assertEqual(outcome["status"], "HOLD_CANDIDATE")
        self.assertEqual(outcome["selected"]["obu_id"], "OBU_1")
        self.assertEqual(outcome["selected"]["via_rsu_id"], "RSU_1")
        self.assertEqual(outcome["selected"]["hold_seconds"], 120)
        self.assertEqual(outcome["selected"]["net_passenger_seconds"], 600)
        self.assertEqual(outcome["baseline_obu"], "OBU_2")
        self.assertNotIn("OBU_3", outcome["eligible_obus"])

    def test_slightly_longer_train_delay_makes_hold_unattractive(self):
        out = self.decide(event=self.events[1])
        self.assertEqual(out["status"], "NO_BENEFICIAL_HOLD")

    def test_no_known_alternative_does_not_assume_infinite_wait(self):
        out = self.decide(buses=[self.buses[0]])
        self.assertEqual(out["status"], "NO_KNOWN_NO_HOLD_ALTERNATIVE")

    def test_bus_already_past_boarding_stop_is_excluded(self):
        buses = copy.deepcopy(self.buses)
        buses[0]["payload"]["next_stop_index"] = 1
        self.assertEqual(self.decide(buses=buses)["status"], "NO_BENEFICIAL_HOLD")

    def test_wrong_direction_is_excluded(self):
        buses = copy.deepcopy(self.buses)
        buses[0]["payload"]["direction_id"] = "AWAY_FROM_CAMPUS"
        self.assertEqual(self.decide(buses=buses)["status"], "NO_BENEFICIAL_HOLD")

    def test_outdated_status_excluded(self):
        buses = copy.deepcopy(self.buses)
        buses[0]["timestamp"] = "2026-11-23T08:00:00+00:00"
        self.assertEqual(self.decide(buses=buses)["status"], "NO_BENEFICIAL_HOLD")

    def test_future_status_excluded(self):
        buses = copy.deepcopy(self.buses)
        buses[0]["timestamp"] = "2026-11-23T08:13:00+00:00"
        self.assertEqual(self.decide(buses=buses)["status"], "NO_BENEFICIAL_HOLD")

    def test_high_downstream_penalty_blocks_hold(self):
        buses = copy.deepcopy(self.buses)
        buses[0]["payload"]["downstream_impact_passenger_seconds"] = 1000
        self.assertEqual(self.decide(buses=buses)["status"], "NO_BENEFICIAL_HOLD")

    def test_lower_transfer_demand_blocks_hold(self):
        self.assertEqual(self.decide(policy=replace(self.policy, transferring_passengers=3))["status"],
                         "NO_BENEFICIAL_HOLD")

    def test_hold_limit_blocks_request(self):
        self.assertEqual(self.decide(policy=replace(self.policy, max_hold_seconds=90))["status"],
                         "NO_BENEFICIAL_HOLD")

    def test_missing_arrival_time_excluded_not_fabricated(self):
        buses = copy.deepcopy(self.buses)
        del buses[0]["payload"]["destination_arrival_time"]
        self.assertEqual(self.decide(buses=buses)["status"], "NO_BENEFICIAL_HOLD")

    def test_duplicate_obu_seen_through_multiple_rsus_counted_once(self):
        buses = copy.deepcopy(self.buses)
        second_relay = copy.deepcopy(buses[0]); second_relay["via_rsu_id"] = "RSU_2"
        out = self.decide(buses=buses+[second_relay])
        self.assertEqual(out["eligible_obus"], ["OBU_1", "OBU_2"])
        self.assertEqual(out["candidates_considered"], 1)

    def test_cannot_intervene_after_departure(self):
        buses = copy.deepcopy(self.buses)
        buses[0]["payload"]["departure_time"] = "2026-11-23T08:12:00+00:00"
        self.assertEqual(self.decide(buses=buses)["status"], "NO_BENEFICIAL_HOLD")

    def test_requires_baseline_with_valid_campus_arrival_time(self):
        buses = copy.deepcopy(self.buses)
        del buses[1]["payload"]["destination_arrival_time"]
        self.assertEqual(self.decide(buses=buses)["status"], "NO_KNOWN_NO_HOLD_ALTERNATIVE")

    def test_incompatible_operator_decision_is_not_generated_by_engine(self):
        out = self.decide()
        self.assertNotIn("APPROVED", repr(out))

    def test_controller_automatically_routes_one_request(self):
        cfg = load_controller_config(DEFAULT_SCENARIO)
        sent = []
        router = ControllerRouter(cfg, sender=lambda rsu, event: sent.append((rsu.rsu_id, event)),
                                  auto_hold=True, decision_policy=self.policy, simulated_now=NOW)
        for bus in self.buses[:2]:
            self.assertEqual(router.process(bus)["status"], "BUS_STATUS_RECORDED")
        result = router.process(self.events[0])
        self.assertEqual(result["automatic_hold"]["status"], "AUTO_HOLD_SENT")
        holds = [(r,m) for r,m in sent if m["type"] == "HOLD_REQUEST"]
        self.assertEqual(len(holds), 1)
        self.assertEqual(holds[0][0], "RSU_1")
        self.assertEqual(holds[0][1]["receiver_id"], "OBU_1")
        self.assertEqual(holds[0][1]["payload"]["hold_until"], "2026-11-23T08:17:00+00:00")
        # Re-evaluations may happen, but must not send another hold for this trip.
        self.assertEqual(router.try_automatic_hold()["status"], "ALREADY_REQUESTED")
        self.assertEqual(sum(m["type"] == "HOLD_REQUEST" for _,m in sent),1)
        self.assertFalse(router.hold_responses, "Controller does not pre-approve its own request")

    def test_no_baseline_then_status_arrival_triggers_automatic_evaluation(self):
        cfg = load_controller_config(DEFAULT_SCENARIO)
        sent=[]
        router=ControllerRouter(cfg,sender=lambda rsu, msg:sent.append(msg),
                                auto_hold=True,decision_policy=self.policy,simulated_now=NOW)
        router.process(self.buses[0])
        event_result=router.process(self.events[0])
        self.assertEqual(event_result["automatic_hold"]["status"], "NO_KNOWN_NO_HOLD_ALTERNATIVE")
        bus_result=router.process(self.buses[1])
        self.assertEqual(bus_result["automatic_hold"]["status"], "AUTO_HOLD_SENT")
        self.assertEqual(sum(m["type"]=="HOLD_REQUEST" for m in sent),1)

    def test_updated_eta_no_positive_benefit_does_not_send_hold(self):
        cfg=load_controller_config(DEFAULT_SCENARIO); sent=[]
        router=ControllerRouter(cfg,sender=lambda rsu,msg:sent.append(msg),
                                auto_hold=True,decision_policy=self.policy,simulated_now=NOW)
        for bus in self.buses[:2]:router.process(bus)
        out=router.process(self.events[1])
        self.assertEqual(out["automatic_hold"]["status"], "NO_BENEFICIAL_HOLD")
        self.assertEqual(sum(m["type"]=="HOLD_REQUEST" for m in sent),0)


if __name__ == "__main__": unittest.main()
