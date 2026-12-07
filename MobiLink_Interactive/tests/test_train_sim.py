"""Unit tests for simulated railway DENM generation and framing."""

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from protocol import decode_message
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario, transmit


class TestTrainSimulator(unittest.TestCase):
    def setUp(self):
        self.scenario = load_scenario(DEFAULT_SCENARIO)

    def test_two_eta_updates_generate_two_denm_events(self):
        messages = build_denm_events(self.scenario)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["payload"]["delay_seconds"], 240)
        self.assertEqual(messages[1]["payload"]["delay_seconds"], 300)

    def test_event_ids_stable_but_message_ids_unique(self):
        first, second = build_denm_events(self.scenario)
        self.assertEqual(first["payload"]["event_id"], second["payload"]["event_id"])
        self.assertNotEqual(first["message_id"], second["message_id"])
        self.assertEqual(first["receiver_id"], "CONTROLLER")

    def test_first_wire_message_decodes_with_shared_protocol(self):
        first = build_denm_events(self.scenario)[0]
        from protocol import encode_message
        self.assertEqual(decode_message(encode_message(first)), first)

    def test_same_eta_is_not_repeated(self):
        scenario = deepcopy(self.scenario)
        scenario["train"]["updates"][1]["eta"] = "2026-11-23T08:14:00+00:00"
        self.assertEqual(len(build_denm_events(scenario)), 1)

    def test_no_denm_when_train_on_time(self):
        scenario = deepcopy(self.scenario)
        scenario["train"]["updates"] = [{"timestamp": "2026-11-23T08:09:00+00:00",
                                           "eta": "2026-11-23T08:10:00+00:00"}]
        self.assertEqual(build_denm_events(scenario), [])

    def test_reject_out_of_order_updates(self):
        scenario = deepcopy(self.scenario)
        scenario["train"]["updates"][1]["timestamp"] = "2026-11-23T08:10:00+00:00"
        with self.assertRaisesRegex(ValueError, "increasing"):
            build_denm_events(scenario)

    def test_reject_past_eta(self):
        scenario = deepcopy(self.scenario)
        scenario["train"]["updates"][0]["eta"] = "2026-11-23T08:09:00+00:00"
        with self.assertRaisesRegex(ValueError, "precede"):
            build_denm_events(scenario)

    def test_require_timezone(self):
        scenario = deepcopy(self.scenario)
        scenario["train"]["updates"][0]["eta"] = "2026-11-23T08:14:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            build_denm_events(scenario)

    def test_valid_json_scenario_file(self):
        self.assertEqual(self.scenario["station_id"], "OEIRAS")
        self.assertEqual(self.scenario["train"]["trip_id"], "CP_SIM_001")

    def test_tcp_sends_two_separate_newline_delimited_messages(self):
        messages = build_denm_events(self.scenario)
        sock = MagicMock()
        sock.__enter__.return_value = sock
        with patch("train_sim.socket.create_connection", return_value=sock) as create:
            transmit(messages, "tcp", "127.0.0.1", 8765, 0.0)
        create.assert_called_once_with(("127.0.0.1", 8765), timeout=5)
        self.assertEqual(sock.sendall.call_count, 2)
        sent = [call.args[0] for call in sock.sendall.call_args_list]
        self.assertTrue(all(line.endswith(b"\n") for line in sent))
        self.assertEqual(decode_message(sent[0])["payload"]["delay_seconds"], 240)
        self.assertEqual(decode_message(sent[1])["payload"]["delay_seconds"], 300)


if __name__ == "__main__":
    unittest.main()
