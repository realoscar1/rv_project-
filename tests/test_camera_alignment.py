import unittest
from PIL import Image, ImageDraw
from alinhar_camera import detect_panel, geometry, StreamingOutput
from painel_cam import validate_corners, straighten, consensus, AutoCorners
from photo_to_mobilink import clean_platform, canonical_destination, clean_train
from photo_to_mobilink_PP import last_time, parse_crop

class CameraAlignmentTests(unittest.TestCase):
    def test_synthetic_blue_panel(self):
        image = Image.new("RGB", (1920,1080), (12,12,12))
        ImageDraw.Draw(image).rectangle((300,200,1600,900), fill=(15,35,110))
        corners, _ = detect_panel(image)
        self.assertIsNotNone(corners)
        self.assertGreater(geometry(corners)["coverage"], .35)
        self.assertEqual(straighten(image, corners).width, 1920)
        self.assertIsNotNone(AutoCorners().update(image))

    def test_no_panel_and_invalid_corners(self):
        self.assertEqual(detect_panel(Image.new("RGB", (1920,1080))), (None, False))
        for points in ([[0,0]]*4, [[0,0],[100,100],[100,0],[0,100]], [[-1,0],[100,0],[100,100],[0,100]]):
            with self.assertRaises(ValueError):
                validate_corners(points)

    def test_stream_write_contract(self):
        self.assertEqual(StreamingOutput().write(b"jpeg"), 4)

    def test_improved_parser_helpers(self):
        self.assertEqual(clean_platform("LC"), "LC")
        self.assertEqual(canonical_destination("CAIS DO SODRE"), "CAIS DO SODRÉ")
        self.assertEqual(clean_train("SUBU16588"), "SUBU 16588")
        self.assertEqual(last_time("NOVA HORA: 10:20"), (10,20))
        self.assertEqual(parse_crop("0,0,20,20"), (0,0,20,20))

    def test_consensus_rejects_mixed_origins(self):
        a = dict(scheduled="08:45",train="SUBU",destination="CAIS DO SODRE",status="revised_time",revised="08:50")
        b = dict(a,destination="CASCAIS")
        self.assertEqual(consensus([[a],[b]]),[])
