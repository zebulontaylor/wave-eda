"""Test exhaustive input transitions and directed pair selection."""

from itertools import product
import random
import unittest
from unittest.mock import patch

from width import explore


def fixture(circuit, ports, words):
    rows = []
    for i, (a, b) in enumerate(zip(words, words[1:]), 1):
        low, high = 100 - a, 100 + b
        rows.append(dict(from_hex=f"{a:x}", to_hex=f"{b:x}", launch=i, width_fs=high - low,
                         first_fs=low, last_fs=high, transitions=0 if a == b else 2))
    top, first, last = explore.ranked(rows, 4)
    return dict(launches=rows, witnesses=top, earliest=first, latest=last,
                observed_width_fs=top[0]["width_fs"] if top else 0,
                pooled_width_fs=last["last_fs"] - first["first_fs"] if first else 0)


class WidthSearch(unittest.TestCase):
    def test_enumeration_includes_quiet_pairs(self):
        for bits in range(1, 7):
            words = list(explore.all_words(bits))
            self.assertEqual(len(words), 4**bits + 1)
            self.assertEqual(set(zip(words, words[1:])), set(product(range(2**bits), repeat=2)))

    @patch.object(explore, "measure", fixture)
    def test_exhaustive_across_batches(self):
        initial = fixture(None, None, [0, 0])
        result = explore.search(None, range(7), [0, 0], initial, 5, 3)
        self.assertTrue(result["exhaustive"])
        self.assertEqual(result["additional_transitions"], 4**7)
        self.assertEqual(result["observed_width_fs"], 253)
        self.assertEqual(result["pooled_width_fs"], 254)
        self.assertEqual(len(result["witnesses"]), 3)

    @patch.object(explore, "measure", fixture)
    def test_directed_search_keeps_a_better_initial_pair(self):
        words = [65535, 65534, 65535]
        initial = fixture(None, None, words)
        result = explore.search(None, range(16), words, initial, 1, 2)
        self.assertFalse(result["exhaustive"])
        self.assertEqual(result["additional_transitions"], explore.BATCH)
        self.assertEqual(result["observed_width_fs"], 131069)
        self.assertEqual(result["witnesses"][0]["batch"], 0)
        self.assertEqual(result["pooled_width_fs"], 131070)

    def test_exact_two_bit_receiver_skew(self):
        from replay.routed import Circuit, Gate, Source
        from width.measure import measure

        circuit = Circuit({"a/Q": Source("a", 10, 20, 20), "b/Q": Source("b", 15, 100, 100)},
                          [Gate("x/D", ("a/Q",), 2, ((5, 5),) * 2),
                           Gate("y/D", ("b/Q",), 2, ((5, 5),) * 2)],
                          {"x/D": 10, "y/D": 10})
        words = [0, 1]
        initial = measure(circuit, ["a", "b"], words)
        self.assertEqual(initial["observed_width_fs"], 0)
        result = explore.search(circuit, ["a", "b"], words, initial, 1, 4)
        self.assertTrue(result["exhaustive"])
        self.assertEqual(result["additional_transitions"], 16)
        self.assertEqual(result["observed_width_fs"], 85)
        self.assertEqual(result["observed_width_fs"], initial["bound_width_fs"])
        for row in result["witnesses"]:
            a, b = explore.pair(row)
            self.assertEqual(a ^ b, 3)

    def test_proposals_stay_in_launch_bank(self):
        for bits in [1, 8, 64]:
            words = list(explore.neighbors(random.Random(1), bits, [(0, 1)]))
            self.assertEqual(len(words), explore.BATCH + 1)
            self.assertTrue(all(0 <= w < 1 << bits for w in words))
