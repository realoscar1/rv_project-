import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from photo_to_mobilink import board_view
from camera_bridge import validate_observation, BOARD_SOURCE
from painel_cam import consensus, detect_changes, ocr_rows, DenmSender

ROOT = Path(__file__).resolve().parents[1]
DATASET = json.loads((ROOT / "data/shared_oeiras.json").read_text())
TRAIN = "CP_BOARD_20261202_CS_CAS_0845"
ROW = {"scheduled":"08:45","destination":"CAIS DO SODRE","platform":"LC",
       "train":"SUBU","status":"revised_time","revised":"08:50"}
OBS = {"kind":"arrival_board_consensus","confirmed":True,"station_id":"OEIRAS",
       "train_id":TRAIN,"eta_hhmm":"08:50","observed_at":"2026-12-02T08:48:00+00:00",
       "view":"arrivals","scheduled_hhmm":"08:45","state_votes":2,"train_label":"SUBU","origin":"CAIS DO SODRE"}


class ContinuousCameraTests(unittest.TestCase):
    def test_explicit_view(self):
        self.assertEqual(board_view("CHEGADAS / ARRIVALS"),"arrivals")
        self.assertEqual(board_view("PARTIDAS / DEPARTURES"),"departures")
        self.assertIsNone(board_view("ARRIVALS DEPARTURES"))
        self.assertIsNone(board_view("ORIGEM"))

    def test_arrival_row_schema(self):
        raw = dict(ROW, revised_arrival="08:50")
        self.assertEqual(ocr_rows({"view":"arrivals","arrivals":[raw]})[0]["revised"],"08:50")
        self.assertEqual(ocr_rows({"departures":[raw]}),[])

    def test_agreement_and_latest_frame(self):
        other = dict(ROW, revised="08:52")
        self.assertEqual(consensus([[ROW],[other]]),[])
        result = consensus([[ROW],[other],[ROW]])
        self.assertEqual(result[0]["state_votes"],2)
        self.assertEqual(consensus([[ROW],[ROW],[]]),[])
        self.assertEqual(consensus([[ROW],[ROW],[other]]),[])

    def test_duplicate_rows_are_not_distinct_votes(self):
        self.assertEqual(consensus([[ROW,ROW],[ROW]]),[])
        self.assertEqual(consensus([[ROW],[dict(ROW,train="IC 123")]]),[])

    def test_event_deduplication(self):
        known = {}
        rows = consensus([[ROW],[ROW]])
        self.assertEqual(len(detect_changes(rows,known)),1)
        self.assertEqual(detect_changes(rows,known),[])

    def test_board_payload_guards(self):
        self.assertEqual(validate_observation(DATASET,OBS)["observation_source"],BOARD_SOURCE)
        for bad in ({"view":"departures"},{"state_votes":1},{"scheduled_hhmm":"08:44"},{"origin":"CASCAIS"},
                    {"observed_at":"2026-12-09T08:48:00+00:00"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_observation(DATASET,dict(OBS,**bad))

    def test_http_sender_deduplicates_and_retries(self):
        args=SimpleNamespace(dashboard_url="http://127.0.0.1:8080",train_id=TRAIN,
                             trip_train="SUBU",min_votes=2,replay_observed_at=OBS["observed_at"])
        sender=DenmSender(args)
        row=consensus([[ROW],[ROW]])[0]
        sender.get_json=lambda url,payload=None: DATASET if payload is None else {"delivery":{"controller_processed":False}}
        self.assertIsNone(sender.maybe_send(row,"departures"))
        with self.assertRaises(RuntimeError):
            sender.maybe_send(row,"arrivals")
        self.assertIsNone(sender.sent)
        requests=[]
        def http(url,payload=None):
            if payload is None: return DATASET
            requests.append(payload)
            return {"delivery":{"controller_processed":True}}
        sender.get_json=http
        self.assertTrue(sender.maybe_send(row,"arrivals")["controller_processed"])
        self.assertEqual(requests[0]["kind"],"arrival_board_consensus")
        self.assertIsNone(sender.maybe_send(row,"arrivals"))
        self.assertEqual(len(requests),1)
