"""Phase 3 controller unit and TCP integration tests."""

from __future__ import annotations

import copy
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from controller import (ControllerRouter, RSUConfig, load_controller_config,
                        serve)
from protocol import decode_message, encode_message, make_message
from train_sim import DEFAULT_SCENARIO, build_denm_events, load_scenario


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestController(unittest.TestCase):
    def setUp(self):
        self.config = load_controller_config(DEFAULT_SCENARIO)
        self.events = build_denm_events(load_scenario(DEFAULT_SCENARIO))
        self.received = []
        self.router = ControllerRouter(self.config, sender=lambda rsu, msg: self.received.append((rsu, msg)))

    def test_expected_rsus_cover_candidate_stops(self):
        selected = self.router.relevant_rsus("OEIRAS")
        self.assertEqual([(rsu.rsu_id, stops) for rsu, stops in selected],
                         [("RSU_1", ["OEIRAS_P4"]), ("RSU_2", ["OEIRAS_P5"])])

    def test_each_rsu_receives_its_own_transfer_event(self):
        report = self.router.process(self.events[0])
        self.assertEqual(report["status"], "SENT_NOT_ACKNOWLEDGED")
        self.assertEqual(report["forwarded_to"], ["RSU_1", "RSU_2"])
        self.assertEqual(len(self.received), 2)
        for rsu, message in self.received:
            self.assertEqual(message["type"], "TRANSFER_EVENT")
            self.assertEqual(message["receiver_id"], rsu.rsu_id)
            self.assertEqual(message["payload"]["train_trip_id"], "CP_SIM_001")
            self.assertEqual(message["payload"]["eta"], "2026-11-23T08:14:00+00:00")
            self.assertEqual(message["payload"]["source_message_id"], self.events[0]["message_id"])
            self.assertEqual(decode_message(encode_message(message)), message)

    def test_second_prediction_has_new_eta(self):
        self.router.process(self.events[0])
        self.router.process(self.events[1])
        self.assertEqual(len(self.received), 4)
        self.assertEqual(self.received[2][1]["payload"]["eta"],
                         "2026-11-23T08:15:00+00:00")

    def test_duplicate_denm_is_not_rebroadcast(self):
        self.router.process(self.events[0])
        report = self.router.process(self.events[0])
        self.assertEqual(report["status"], "DUPLICATE")
        self.assertEqual(len(self.received), 2)

    def test_old_timestamp_cannot_overwrite_newer_event(self):
        self.router.process(self.events[1])
        report = self.router.process(self.events[0])
        self.assertEqual(report["status"], "STALE_UPDATE")
        self.assertEqual(len(self.received), 2)

    def test_unknown_train_is_ignored(self):
        bad = copy.deepcopy(self.events[0])
        bad["sender_id"] = "TRAIN_OTHER"
        self.assertEqual(self.router.process(bad)["status"], "UNKNOWN_TRAIN")
        self.assertEqual(self.received, [])

    def test_other_station_is_ignored(self):
        bad = copy.deepcopy(self.events[0])
        bad["payload"]["station_id"] = "CASCAIS"
        self.assertEqual(self.router.process(bad)["status"], "OTHER_STATION")
        self.assertEqual(self.received, [])

    def test_wrong_receiver_is_ignored(self):
        bad = copy.deepcopy(self.events[0])
        bad["receiver_id"] = "ANOTHER_CONTROLLER"
        self.assertEqual(self.router.process(bad)["status"], "WRONG_RECEIVER")
        self.assertEqual(self.received, [])

    def test_no_relevant_rsu(self):
        modified = replace(self.config, target_stop_ids=("UNKNOWN_STOP",))
        router = ControllerRouter(modified, sender=lambda *args: self.fail("unexpected send"))
        self.assertEqual(router.process(self.events[0])["status"], "NO_RELEVANT_RSU")

    def test_rsu_failure_does_not_block_others(self):
        delivered = []
        def maybe_fail(rsu, message):
            if rsu.rsu_id == "RSU_1":
                raise ConnectionRefusedError("simulated RSU outage")
            delivered.append(rsu.rsu_id)
        router = ControllerRouter(self.config, sender=maybe_fail)
        report = router.process(self.events[0])
        self.assertEqual(report["status"], "PARTIALLY_SENT")
        self.assertEqual(report["failed_to"], ["RSU_1"])
        self.assertEqual(delivered, ["RSU_2"])

    def test_invalid_config_duplicate_rsu(self):
        scenario = load_scenario(DEFAULT_SCENARIO)
        with DEFAULT_SCENARIO.open(encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["rsus"][1]["rsu_id"] = raw["rsus"][0]["rsu_id"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "invalid.json"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate RSU"):
                load_controller_config(path)

    def test_tcp_real_rsu_receiver(self):
        """Tests actual socket transport (not only a mocked sender)."""
        port = free_port()
        ready = threading.Event()
        received = []
        def receiver():
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(("127.0.0.1", port))
                listener.listen(1)
                ready.set()
                listener.settimeout(3)
                conn, _ = listener.accept()
                with conn, conn.makefile("rb") as stream:
                    received.append(decode_message(stream.readline()))
        thread = threading.Thread(target=receiver, daemon=True)
        thread.start()
        self.assertTrue(ready.wait(3))
        one_rsu = replace(self.config.rsus[0], port=port)
        cfg = replace(self.config, rsus=(one_rsu,))
        router = ControllerRouter(cfg)
        report = router.process(self.events[0])
        thread.join(timeout=3)
        self.assertEqual(report["forwarded_to"], ["RSU_1"])
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["receiver_id"], "RSU_1")
        self.assertEqual(received[0]["payload"]["target_stop_ids"], ["OEIRAS_P4"])

    def test_tcp_controller_accepts_train_events(self):
        """End-to-end: simulated DENM arrives over TCP, and events get dispatched."""
        port = free_port()
        events = []
        cfg = replace(self.config, listen_port=port)
        router = ControllerRouter(cfg, sender=lambda rsu, event: events.append(event))
        processed = []
        def run_server():
            processed.append(serve(router, "127.0.0.1", port, max_events=2))
        thread = threading.Thread(target=run_server, daemon=True)
        thread.start()
        for attempt in range(60):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3) as sock:
                    sock.sendall(encode_message(self.events[0]) + encode_message(self.events[1]))
                break
            except ConnectionRefusedError:
                time.sleep(0.02)
        else:
            self.fail("Controller did not start")
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive(), "Controller did not stop after two DENMs")
        self.assertEqual(processed, [2])
        self.assertEqual(len(events), 4)


if __name__ == "__main__":
    unittest.main()
