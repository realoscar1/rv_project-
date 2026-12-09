import unittest
from unittest.mock import patch
from types import SimpleNamespace
from PIL import Image
from photo_to_mobilink import read_column

class BatchOCRTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("L", (100,100),255)
        self.boxes = [(0,0,50,20),(0,30,50,50)]
        self.header = "level\tleft\ttop\theight\ttext\n"

    def test_cells_match_spatially_not_output_order(self):
        output = self.header + "5\t5\t90\t10\tLC\n5\t5\t15\t10\t2\n"
        with patch("photo_to_mobilink.subprocess.run",return_value=SimpleNamespace(returncode=0,stdout=output.encode())):
            self.assertEqual(read_column(self.image,self.boxes,lambda *b: self.fail("unexpected fallback")),["2","LC"])

    def test_missing_cell_falls_back(self):
        output = self.header + "5\t5\t15\t10\t2\n"
        with patch("photo_to_mobilink.subprocess.run",return_value=SimpleNamespace(returncode=0,stdout=output.encode())):
            self.assertEqual(read_column(self.image,self.boxes,lambda *b: str(b[1])),["0","30"])

    def test_slow_mode_skips_batch(self):
        with patch("photo_to_mobilink.subprocess.run") as run:
            self.assertEqual(read_column(self.image,self.boxes,lambda *b: "LC",fast=False),["LC","LC"])
            run.assert_not_called()

    def test_failed_batch_falls_back(self):
        with patch("photo_to_mobilink.subprocess.run",return_value=SimpleNamespace(returncode=1,stdout=b"")):
            self.assertEqual(read_column(self.image,self.boxes,lambda *b: "1"),["1","1"])
