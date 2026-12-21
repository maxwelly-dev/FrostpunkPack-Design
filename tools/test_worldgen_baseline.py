"""Focused checks for the standard-library world reader used by the baseline."""

import struct
import unittest

from tools.worldgen_baseline import NBT, packed_value, percentile


class WorldgenBaselineTests(unittest.TestCase):
    def test_nested_compound_reads_name_before_value(self):
        payload = b"\x0a\x00\x00\x0a\x00\x01a\x03\x00\x01b" + struct.pack(">i", 42) + b"\x00\x00"
        self.assertEqual(NBT(payload).root(), {"a": {"b": 42}})

    def test_packed_height_values_across_word_boundary(self):
        values = [1, 2, 3, 4, 5, 6, 511, 512]
        words = [sum(v << (i * 10) for i, v in enumerate(values[:6])),
                 sum(v << (i * 10) for i, v in enumerate(values[6:]))]
        self.assertEqual([packed_value(words, i, 10) for i in range(len(values))], values)

    def test_percentile_empty_and_extremes(self):
        self.assertIsNone(percentile([], 50))
        self.assertEqual([percentile([4, 1, 3, 2], p) for p in (0, 50, 100)], [1, 3, 4])


if __name__ == "__main__":
    unittest.main()
