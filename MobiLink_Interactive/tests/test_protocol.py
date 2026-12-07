"""Tests for the first implementation stage of the MobiLink message protocol."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from protocol import ProtocolError, decode_message, encode_message, make_message, relay_via_rsu

TS = "2026-11-23T08:11:00+00:00"


def train_event():
    return make_message(
        "DENM", "TRAIN_1",
        {
            "event_id": "DELAY_1",
            "train_trip_id": "CP_123",
            "station_id": "OEIRAS",
            "eta": "2026-11-23T08:14:00+00:00",
            "delay_seconds": 240,
        },
        receiver_id="CONTROLLER", timestamp=TS, message_id="MSG_1",
    )


def bus_status():
    return make_message(
        "BUS_STATUS", "OBU_1",
        {
            "route_id": "1608", "trip_id": "BUS_1608_A", "direction_id": "TAGUSPARK",
            "stop_id": "OEIRAS_P4", "stop_sequence": ["OEIRAS_P4", "IST_TAGUSPARK"],
            "next_stop_index": 0, "service_status": "AT_STOP",
            "departure_time": "2026-11-23T08:15:00+00:00",
            "occupancy": 12, "can_hold": True,
        },
        receiver_id="RSU_1", timestamp=TS,
    )


class TestMobiLinkProtocol(unittest.TestCase):
    def test_denm_roundtrip(self):
        m = train_event()
        self.assertEqual(decode_message(encode_message(m)), m)
        self.assertTrue(encode_message(m).endswith(b"\n"))

    def test_transfer_event(self):
        m = make_message("TRANSFER_EVENT", "CONTROLLER", {
            "event_id": "DELAY_1", "train_trip_id": "CP_123",
            "station_id": "OEIRAS", "eta": "2026-11-23T08:14:00+00:00",
            "transfer_seconds": 180, "target_stop_ids": ["OEIRAS_P4", "OEIRAS_P5"],
        }, receiver_id="RSU_1", timestamp=TS)
        self.assertEqual(decode_message(encode_message(m))["type"], "TRANSFER_EVENT")

    def test_cam_is_broadcast_and_does_not_contain_route(self):
        m = make_message("CAM", "OBU_1", {
            "its_station_id": 101, "latitude": 38.687, "longitude": -9.311,
            "speed_mps": 0.0, "heading_deg": 90.0,
        }, timestamp=TS)
        self.assertIsNone(m["receiver_id"])
        self.assertNotIn("route_id", m["payload"])

    def test_cam_rejects_target_receiver(self):
        with self.assertRaises(ProtocolError):
            make_message("CAM", "OBU_1", {
                "its_station_id": 101, "latitude": 38.687, "longitude": -9.311,
                "speed_mps": 0, "heading_deg": 90,
            }, receiver_id="RSU_1", timestamp=TS)

    def test_bus_status_and_rsu_forwarding(self):
        m = bus_status()
        relayed = relay_via_rsu(m, "RSU_1", receiver_id="CONTROLLER")
        self.assertEqual(relayed["sender_id"], "OBU_1")
        self.assertEqual(relayed["message_id"], m["message_id"])
        self.assertEqual(relayed["via_rsu_id"], "RSU_1")
        self.assertEqual(relayed["receiver_id"], "CONTROLLER")
        self.assertNotIn("via_rsu_id", m)

    def test_hold_request(self):
        m = make_message("HOLD_REQUEST", "CONTROLLER", {
            "request_id": "HOLD_1", "event_id": "DELAY_1",
            "target_obu_id": "OBU_1", "trip_id": "BUS_1608_A",
            "stop_id": "OEIRAS_P4", "hold_until": "2026-11-23T08:17:00+00:00",
            "response_deadline": "2026-11-23T08:14:55+00:00",
            "reason": "Risk of missed train-to-bus connection",
        }, receiver_id="OBU_1", timestamp=TS)
        self.assertEqual(decode_message(encode_message(m))["payload"]["request_id"], "HOLD_1")

    def test_hold_response_approved(self):
        m = make_message("HOLD_RESPONSE", "OBU_1", {
            "request_id": "HOLD_1", "trip_id": "BUS_1608_A",
            "decision": "APPROVED", "approved_until": "2026-11-23T08:17:00+00:00",
        }, receiver_id="CONTROLLER", timestamp=TS)
        self.assertEqual(m["payload"]["decision"], "APPROVED")

    def test_hold_response_rejected(self):
        m = make_message("HOLD_RESPONSE", "OBU_1", {
            "request_id": "HOLD_1", "trip_id": "BUS_1608_A", "decision": "REJECTED",
            "reason": "No schedule slack",
        }, receiver_id="CONTROLLER", timestamp=TS)
        self.assertEqual(m["payload"]["decision"], "REJECTED")

    def test_reject_hold_approval_without_end_time(self):
        with self.assertRaises(ProtocolError):
            make_message("HOLD_RESPONSE", "OBU_1", {
                "request_id": "HOLD_1", "trip_id": "BUS_1608_A", "decision": "APPROVED",
            }, receiver_id="CONTROLLER", timestamp=TS)

    def test_reject_mismatched_hold_target(self):
        with self.assertRaises(ProtocolError):
            make_message("HOLD_REQUEST", "CONTROLLER", {
                "request_id": "HOLD_1", "event_id": "DELAY_1",
                "target_obu_id": "OBU_1", "trip_id": "BUS_1608_A", "stop_id": "OEIRAS_P4",
                "hold_until": "2026-11-23T08:17:00+00:00",
                "response_deadline": "2026-11-23T08:14:55+00:00",
                "reason": "Transfer risk",
            }, receiver_id="OBU_2", timestamp=TS)

    def test_reject_invalid_deadline(self):
        with self.assertRaises(ProtocolError):
            make_message("HOLD_REQUEST", "CONTROLLER", {
                "request_id": "HOLD_1", "event_id": "DELAY_1",
                "target_obu_id": "OBU_1", "trip_id": "BUS_1608_A", "stop_id": "OEIRAS_P4",
                "hold_until": "2026-11-23T08:17:00+00:00",
                "response_deadline": "2026-11-23T08:18:00+00:00",
                "reason": "Transfer risk",
            }, receiver_id="OBU_1", timestamp=TS)

    def test_reject_missing_bus_trip(self):
        m = bus_status()
        del m["payload"]["trip_id"]
        with self.assertRaises(ProtocolError):
            encode_message(m)

    def test_reject_non_utc_aware_timestamp(self):
        m = train_event()
        m["timestamp"] = "2026-11-23T08:11:00"
        with self.assertRaises(ProtocolError):
            encode_message(m)

    def test_reject_bad_json(self):
        with self.assertRaises(ProtocolError):
            decode_message(b"{not json}\n")

    def test_reject_bad_cam_coords(self):
        with self.assertRaises(ProtocolError):
            make_message("CAM", "OBU_1", {
                "its_station_id": 1, "latitude": 100.0, "longitude": -9.31,
                "speed_mps": 0, "heading_deg": 90,
            }, timestamp=TS)


if __name__ == "__main__":
    unittest.main()
