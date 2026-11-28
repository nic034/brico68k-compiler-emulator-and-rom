import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from Brico68k_Emulator import Core, TEST_CARD_IMAGE

class CardManagerTests(unittest.TestCase):
    def test_capacities(self):
        core = Core(None)
        for size in (2048, 4096, 8192, 16384):
            with self.subTest(size=size):
                core.load_card_image(bytes(size))
    def test_invalid_capacity(self):
        core = Core(None)
        for size in (0, 2047, 2049, 32768):
            with self.subTest(size=size), self.assertRaises(ValueError):
                core.load_card_image(bytes(size))
    def test_fixture_header(self):
        self.assertEqual(TEST_CARD_IMAGE[0x20:0x2e:2], b"NEO-GEO")
        self.assertEqual(int.from_bytes(TEST_CARD_IMAGE[10:12], "big"), 4096)
        self.assertEqual(sum(TEST_CARD_IMAGE[192:256]) & 255, TEST_CARD_IMAGE[13])
        self.assertEqual(sum(TEST_CARD_IMAGE[256:320]) & 255, TEST_CARD_IMAGE[14])

if __name__ == "__main__":
    unittest.main()
