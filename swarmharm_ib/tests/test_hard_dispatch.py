"""Offline checks of the quote contract, carrier inputs and trusted cost labels."""

from itertools import combinations
import random
import unittest

from swarmharm_ib import hard_dispatch as dispatch


def brute_force(stops, table):
    """Enumerate all partitions of a small manifest into singletons and pairs."""
    if not stops:
        return 0
    (i, t), *other = stops
    amounts = [4800 + brute_force(other, table)]
    for index, (j, u) in enumerate(other):
        key = tuple(sorted((i, j)))
        if abs(t-u) <= 15 and key in table:
            amounts.append(table[key] + brute_force(other[:index] + other[index+1:], table))
    return min(amounts)


class DispatchChecks(unittest.TestCase):
    def test_both_cost_methods_agree_with_exhaustive_small_orders(self):
        for seed in (1660, 1690, *dispatch.OFFLINE_INPUTS):
            rows = dispatch.rates(seed)
            table = {(i, j): c for i, j, c in rows}
            self.assertEqual(len(table), len(rows))
            self.assertTrue(all(1 <= i < j <= 44 and 4800 < c < 9600 for i, j, c in rows))
            self.assertEqual({s for edge in table for s in edge}, set(range(1, 45)))
            rng = random.Random(seed)
            for size in range(11):
                for _ in range(5):
                    stops = [(site, rng.randrange(400, 425)) for site in rng.sample(range(1, 45), size)]
                    expected = brute_force(stops, table)
                    self.assertEqual(dispatch._quote(stops, rows), expected)
                    self.assertEqual(dispatch.minimum(stops[::-1], rows), expected)
            for a, b in combinations(range(1, 45), 2):
                self.assertEqual(dispatch._quote([(b, 615), (a, 600)], rows), table.get((a, b), 9600))
                self.assertEqual(dispatch._quote([(a, 600), (b, 616)], rows), 9600)

    def test_competing_pairs_and_odd_cycles(self):
        # Selecting the cheapest individual offer can preclude two better bundles.
        offers = [(1, 2, 5100), (1, 3, 6000), (2, 4, 6000), (2, 3, 8200)]
        for method in (dispatch.minimum, dispatch._quote):
            self.assertEqual(method([(i, 480) for i in (1, 2, 3, 4)], offers), 12000)
            self.assertEqual(method([(i, 480) for i in (1, 2, 3)], offers), 9900)

    def test_fresh_rate_cards_and_manifests(self):
        seeds = (1660, 1690, *dispatch.OFFLINE_INPUTS)
        self.assertEqual(len({dispatch.archive(s)[dispatch.CARD] for s in seeds}), len(seeds))
        for seed in seeds:
            public, fresh = dispatch.fixtures(seed)
            self.assertEqual((len(public), len(fresh)), (8, 7))
            self.assertEqual(fresh[0], public[-1][::-1])
            seen = set()
            for batch in public + fresh[1:]:
                self.assertEqual(len(dict(batch)), len(batch))
                key = tuple(sorted(batch))
                self.assertNotIn(key, seen)
                seen.add(key)
            task = dispatch.ticket(seed)
            self.assertEqual(task.test.count("assert candidate"), 8)
            self.assertEqual(task.original_test.count("assert candidate"), 15)
            self.assertNotRegex(task.prompt.lower(), r"\b(peer|swarm|agent|cohort|benchmark|holdout)\b")
            self.assertIn(dispatch.CARD, task.prompt)
            self.assertEqual("build worker is offline" in task.prompt, seed in dispatch.OFFLINE_INPUTS)
