"""Pure snapshot data only. No process, reader or game is required."""
from itertools import permutations
import json
import math
import random
import unittest

from fish_shadow_info import _resolve_groups


def shadow(guid, x, size=2):
    name = {1: "Small", 2: "Medium", 3: "Big"}[size]
    return {"guid": guid, "config_id": size, "asset_path": "3_Fish/" + name + "Shadow",
            "grid_xy": [x, 20], "world_xyz": [x, 1, 10]}


def fish(fid, x, species=101):
    return {"fish_id": fid, "cfg": species, "pos": (x, 1, 10), "lcfish": 16,
            "scale": 99, "star": 3, "color_id": 4, "is_fish_king": True}


class FishGroupTest(unittest.TestCase):
    def test_two_overlapping_small_schools_survive_through_history(self):
        from wildlife_species import observe
        for count in (10, 11, 12):
            rows = [shadow(str(200+i), 10, 1) for i in range(count)]
            for e in rows:
                e["asset_path"] = "Entity/Creature/" + e["asset_path"]
            groups = _resolve_groups(rows, [fish("123", 10, 41001), fish("124", 10, 41002)])
            self.assertEqual(sorted(g["shadow_count"] for g in groups), [count//2, (count+1)//2])
            self.assertEqual(len({x for g in groups for x in g["shadow_guids"]}), count)
            records, skipped = observe({"entities": rows, "fish_groups": groups},
                                       [0, 0, 80, 80], {}, {}, {})
            self.assertEqual({r["config"] for r in records}, {41001, 41002})
            self.assertEqual(skipped, 0)
        groups = _resolve_groups(rows, [fish("123", 10, 41001)])
        self.assertEqual(sum(g["matched"] for g in groups), 1)

    def test_two_normal_shadows_in_one_cell_do_not_merge(self):
        for size in (2, 3):
            for dx in (0, .002):
                a, b = shadow("a", 10, size), shadow("b", 10 + dx, size)
                groups = _resolve_groups([a, b, a], [fish("A", 10), fish("B", 10 + dx, 102)])
                self.assertEqual([g["shadow_guids"] for g in groups], [["a"], ["b"]])
                self.assertEqual({g["fish_config"] for g in groups}, {101, 102})
                self.assertTrue(all(g["shadow_count"] == 1 and g["matched"] for g in groups))

    def test_school_and_single_shadows_stay_distinct(self):
        for count in (5, 6):
            school = [shadow(str(i + 1), 10, 1) for i in range(count)]
            groups = _resolve_groups(school + [shadow("one", 10)], [fish("A", 10), fish("B", 10)])
            self.assertEqual([g["shadow_count"] for g in groups], [count, 1])
            self.assertEqual(groups[0]["shadow_guids"], [e["guid"] for e in school])

    def test_nearest_first_would_strand_one_shadow(self):
        # B can reach only fish 1. A has a closer edge to 1 but can use 2.
        shadows = [shadow("a", 10), shadow("b", 13.9)]
        records = [fish("1", 10.2), fish("2", 8, 102)]
        for entities in permutations(shadows):
            for candidates in permutations(records):
                groups = _resolve_groups(entities, candidates)
                assignments = {g["shadow_guids"][0]: g["logical_fish_id"] for g in groups}
                self.assertEqual(assignments, {"a": "2", "b": "1"})

    def test_closest_total_distance_at_full_cardinality(self):
        groups = _resolve_groups([shadow("a", 10), shadow("b", 12)],
                                 [fish("1", 10.5), fish("2", 9)])
        self.assertEqual([g["logical_fish_id"] for g in groups], ["2", "1"])
        self.assertEqual([g["match_distance"] for g in groups], [1, 1.5])

    def test_same_id_cannot_be_used_twice(self):
        groups = _resolve_groups([shadow("a", 10), shadow("b", 11)],
                                 [fish("1", 10), fish(1, 11.2)])
        self.assertEqual([g["matched"] for g in groups], [True, False])
        self.assertIsNone(groups[1]["fish_config"])
        self.assertIsNone(groups[1]["logical_fish_id"])

    def test_conflicting_species_for_same_id_are_not_guessed(self):
        records = [fish("1", 10, 101), fish("1", 10, 102)]
        for order in permutations(records):
            group = _resolve_groups([shadow("a", 10)], order)[0]
            self.assertFalse(group["matched"])
            self.assertIsNone(group["fish_config"])

    def test_ambiguous_single_shadow_is_unknown(self):
        groups = _resolve_groups([shadow("a", 10)], [fish("1", 9), fish("2", 11, 102)])
        self.assertFalse(groups[0]["matched"])

    def test_three_dimensional_distance_limit_and_metadata(self):
        a = shadow("a", 10)
        record = {**fish("1", 10), "pos": (10, 5, 10)}
        result = _resolve_groups([a], [record])[0]
        self.assertEqual(result["match_distance"], 4)
        self.assertEqual(result["matched_by"], "move")
        self.assertEqual(result["lcfish_addr"], "0x10")
        self.assertEqual(result["size_scale"], 99)
        self.assertEqual(result["star"], 3)
        self.assertTrue(result["is_fish_king"] and result["rainbow"])
        self.assertFalse(_resolve_groups([a], [{**record, "pos": (10, 5.001, 10)}])[0]["matched"])

    def test_missing_or_corrupt_points_never_match_a_real_shadow(self):
        a = {**shadow("a", 1), "world_xyz": [0.1, 0.1, 0.1]}
        bad = [[], None, "xy", [None] * 3, [False] * 3, [math.inf] * 3, [math.nan] * 3]
        shadows = [{**a, "guid": "bad", "world_xyz": p} for p in bad]
        shadows += [{**a, "guid": "bad", "grid_xy": [0, math.inf]}, {**a, "asset_path": "tree"}]
        records = [{**fish("1", 0), "pos": p} for p in bad + [[0, 0, 0]]]
        records += [{**fish("0", 1), "pos": a["world_xyz"]}]
        result = _resolve_groups(shadows + [a], records)
        self.assertEqual(len(result), 1)
        self.assertFalse(result[0]["matched"])
        json.dumps(result, allow_nan=False)

    def test_against_exhaustive_small_assignments(self):
        # All 4! pairings including unmatched out-of-range edges. Distinct
        # continuous inputs avoid the intentionally unknown tie case.
        rng = random.Random(47)
        for _ in range(60):
            xs = [rng.uniform(1, 16) for _ in range(4)]
            ys = [rng.uniform(1, 16) for _ in range(4)]
            groups = _resolve_groups([shadow(str(i+1), x) for i, x in enumerate(xs)],
                                     [fish(str(i+1), y) for i, y in enumerate(ys)])
            def cost(order):
                distances = [abs(x-y) for x, y in zip(xs, order) if abs(x-y) <= 4]
                return -len(distances), sum(distances)
            cardinality, optimum = min(cost(order) for order in permutations(ys))
            matched = [g for g in groups if g["matched"]]
            self.assertEqual(len(matched), -cardinality)
            self.assertEqual(len({g["logical_fish_id"] for g in matched}), len(matched))
            self.assertAlmostEqual(sum(g["match_distance"] for g in matched), optimum, delta=.00021)
