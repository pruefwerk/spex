"""Exhaustive oracle via assignments to numbered waves, independent of the subset DP."""

import sys
import unittest
from itertools import product
from pathlib import Path
from random import Random

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixture"))
from solver import solve


def intervals(needs, jobs, weights, assigned):
    uses = {r: [assigned[k] for k in needs if r in needs[k]] for r in set().union(*needs.values())}
    peaks, exposure, waves = [], 0, []
    for i in range(max(assigned.values()) + 1):
        active = sorted(r for r, times in uses.items() if min(times) <= i <= max(times))
        peaks.append(sum(weights.get(r, 1) for r in active))
        exposure += peaks[-1] * sum(jobs[k] for k in needs if assigned[k] == i)
        waves.append(
            dict(
                active=active,
                start=[r for r in active if min(uses[r]) == i],
                stop=[r for r in active if max(uses[r]) == i],
            )
        )
    return (max(peaks), len(waves), exposure), waves


def exhaustive(needs, jobs, weights, priority, bound):
    for count in range(1, bound + 1):
        for indices in product(range(count), repeat=len(needs)):
            if len(set(indices)) != count:
                continue
            order = dict(zip(needs, indices))
            if any(order[p] > order[k] for p in priority for k in needs if k not in priority):
                continue
            yield intervals(needs, jobs, weights, order)[0]


def ordered_oracle(names, needs, jobs, weights, bound):
    # Enumerate cuts between consecutive cases. Compute actual endpoint
    # intervals from each assignment without using prefix costs or the solver.
    for cuts in product((0, 1), repeat=len(names) - 1):
        if sum(cuts) < bound:
            assigned = {k: sum(cuts[:i]) for i, k in enumerate(names)}
            yield intervals(needs, jobs, weights, assigned)[0]


class SolverTests(unittest.TestCase):
    def check_exposure(self, needs, jobs, weights, priority, bound, alternatives, ordered):
        optimum = min((peak, exposure, waves) for peak, waves, exposure in alternatives)
        result = solve(
            needs,
            jobs,
            weights=weights,
            max_waves=bound,
            priority=priority,
            ordered=ordered,
            minimize_exposure=True,
            limit=optimum[0],
        )
        self.assertEqual((result["peak"], result["exposure"], result["waveCount"]), optimum)
        assignment = {k: i for i, w in enumerate(result["waves"]) for k in w["cases"]}
        actual, _ = intervals(needs, jobs, weights, assignment)
        self.assertEqual((actual[0], actual[2], actual[1]), optimum)

    def test_exact_oracle_and_lifetimes(self):
        rng = Random(1977)
        for n in range(1, 6):
            for _ in range(10):
                needs = {str(i): set(rng.sample("abcde", rng.randint(1, 3))) for i in range(n)}
                jobs = {k: rng.randint(1, 6) for k in needs}
                weights = {
                    r: rng.randint(1, 4)
                    for r in sorted(set().union(*needs.values()))
                    if rng.randrange(2)
                }
                priority = set(rng.sample(list(needs), rng.randint(0, n)))
                bound = rng.randint(1, n)
                alternatives = list(exhaustive(needs, jobs, weights, priority, bound))
                expected = min(alternatives)
                self.check_exposure(needs, jobs, weights, priority, bound, alternatives, False)
                result = solve(
                    needs,
                    jobs,
                    weights=weights,
                    max_waves=bound,
                    priority=priority,
                    limit=expected[0],
                )
                self.assertEqual(
                    (result["peak"], result["waveCount"], result["exposure"]), expected
                )
                order = [k for w in result["waves"] for k in w["cases"]]
                self.assertCountEqual(order, needs.keys())
                self.assertEqual(set(order[: len(priority)]), priority)
                assignment = {k: i for i, w in enumerate(result["waves"]) for k in w["cases"]}
                actual, timeline = intervals(needs, jobs, weights, assignment)
                self.assertEqual(actual, expected)
                for w, fields in zip(result["waves"], timeline, strict=True):
                    self.assertTrue(w["cases"])
                    self.assertEqual(w, dict(fields, cases=w["cases"]))

    def test_fixed_order_against_all_cuts(self):
        rng = Random(1978)
        for n in [1, 2, 3, 5, 7, 9, 13]:
            names = [str(i) for i in range(n)]
            needs = {k: set(rng.sample("abcdefg", rng.randint(1, 3))) for k in names}
            jobs = {k: rng.randint(1, 6) for k in names}
            priority = set(names[1::3])
            order = sorted(priority) + sorted(set(names) - priority)
            used = set().union(*needs.values())
            weights = {k: v for k, v in {"b": 7, "d": 3}.items() if k in used}
            for bound in {1, 2, 3, n}:
                options = dict(weights=weights, max_waves=bound, priority=priority)
                alternatives = list(ordered_oracle(order, needs, jobs, weights, bound))
                expected = min(alternatives)
                self.check_exposure(needs, jobs, weights, priority, bound, alternatives, True)
                result = solve(needs, jobs, ordered=True, **options)
                self.assertEqual(
                    (result["peak"], result["waveCount"], result["exposure"]), expected
                )
                self.assertEqual([k for w in result["waves"] for k in w["cases"]], order)
                assignment = {k: i for i, w in enumerate(result["waves"]) for k in w["cases"]}
                actual, timeline = intervals(needs, jobs, weights, assignment)
                self.assertEqual(actual, expected)
                for w, fields in zip(result["waves"], timeline, strict=True):
                    self.assertTrue(w["cases"])
                    self.assertEqual(w, dict(fields, cases=w["cases"]))
                if n > 12:
                    self.assertEqual(solve(needs, jobs, **options), result)
                if expected[0] > 1:
                    with self.assertRaises(ValueError):
                        solve(needs, jobs, ordered=True, limit=expected[0] - 1, **options)

    def test_fixed_order_keeps_resources_across_gaps(self):
        needs = {"A": {"x"}, "B": {"y"}, "C": {"x"}}
        jobs = dict.fromkeys(needs, 1)
        self.assertEqual(solve(needs, jobs)["peak"], 1)
        self.assertEqual(solve(needs, jobs, ordered=True)["peak"], 2)

    def test_shared_endpoint_survives_unused_middle_wave(self):
        needs = {"A": set("abc"), "B": set("bef"), "C": set("af")}
        result = solve(needs, dict.fromkeys(needs, 1))
        self.assertEqual((result["peak"], result["exposure"]), (3, 9))
        self.assertEqual(
            result["waves"][1], dict(cases=["C"], active=list("abf"), start=["f"], stop=["a"])
        )

    def test_prefix_peak_allows_fewer_suffix_waves(self):
        needs = {"big": set("abc"), "first": {"d"}, "second": {"e"}}
        result = solve(needs, dict.fromkeys(needs, 1), priority=["big"])
        self.assertEqual((result["peak"], result["waveCount"], result["exposure"]), (3, 2, 7))
        for ordered in (True, False):
            options = dict(ordered=ordered, priority=["big"], minimize_exposure=True)
            split = solve(needs, dict.fromkeys(needs, 1), **options)
            self.assertEqual((split["peak"], split["waveCount"], split["exposure"]), (3, 3, 5))
            limited = solve(needs, dict.fromkeys(needs, 1), max_waves=2, **options)
            self.assertEqual(limited, result)

    def test_spex_and_deterministic_ties(self):
        first = ["reading-1", "reading-2"]
        needs = dict.fromkeys(first, {"mqtt", "kafka", "graphql", "keycloak"})
        needs["static"] = {"mongo", "kafka"}
        needs.update(
            {k: {k} for k in ("echo", "redis", "postgres", "influx", "rabbit", "temporal", "opa")}
        )
        jobs = {k: 4 if k in first else 2 if k in ("static", "rabbit", "opa") else 1 for k in needs}
        for bound, peak, exposure in [(1, 12, 228), (2, 6, 114), (3, 5, 81), (4, 4, 65)]:
            result = solve(needs, jobs, max_waves=bound, priority=first)
            self.assertEqual(
                (result["peak"], result["waveCount"], result["exposure"]), (peak, bound, exposure)
            )
            other = solve(
                dict(reversed(needs.items())), jobs, max_waves=bound, priority=reversed(first)
            )
            self.assertEqual(result, other)
            with self.assertRaises(ValueError):
                solve(needs, jobs, max_waves=bound, priority=first, limit=peak - 1)
        self.assertEqual(solve(needs, jobs, priority=first), result)
        low = solve(needs, jobs, priority=first, minimize_exposure=True, limit=4)
        lower_bound = sum(jobs[k] * len(needs[k]) for k in needs)
        self.assertEqual(lower_bound, 45)
        self.assertEqual((low["peak"], low["waveCount"], low["exposure"]), (4, 9, lower_bound))
        with self.assertRaises(ValueError):
            solve(needs, jobs, priority=first, minimize_exposure=True, limit=3)

    def test_validation(self):
        needs, jobs = {"case": {"one"}}, {"case": 2}
        for missing in ({}, {"case": set()}, {"case": "one"}, {"case": {""}}, {"case": {None}}):
            with self.assertRaises(ValueError):
                solve(missing, jobs)
        for invalid in ({}, {"case": 1, "other": 1}, {"case": False}, {"case": float("inf")}):
            with self.assertRaises(ValueError):
                solve(needs, invalid)
        for args in (
            dict(weights={"two": 1}),
            dict(weights={"one": 0}),
            dict(weights={"one": float("nan")}),
            dict(priority=["unknown"]),
            dict(priority="case"),
            dict(limit=-1),
            dict(max_waves=True),
            dict(ordered=1),
            dict(minimize_exposure=1),
        ):
            with self.assertRaises(ValueError):
                solve(needs, jobs, **args)
        many = {str(i): {str(i)} for i in range(1200)}
        counts = dict.fromkeys(many, 1)
        self.assertEqual(solve(many, counts)["waveCount"], 1200)
        self.assertEqual(solve(many, counts, max_waves=1)["exposure"], 1200**2)


if __name__ == "__main__":
    unittest.main()
