"""Synthetic, offline checks of wildlife extraction from a single audited frame."""
from copy import deepcopy
import unittest

from wildlife_species import observe


BOUNDS = [0, 0, 100, 80]
INSECT = "Game/Creature/4_Insect/Butterfly"
COAST = "Game/Creature/2_BioBeach/Crab"
SHADOW = "Game/Creature/3_Fish/SmallShadow"


def entity(uid, config=44001, path=INSECT, xy=(10, 20), **extra):
    return dict(guid=str(uid), config_id=config, asset_path=path, grid_xy=list(xy),
                category="creature", world_xyz=[-240, 0, -110], serial=12, **extra)


def fish(uid, refs, **extra):
    return {"logical_fish_id": uid, "shadow_guids": list(refs),
            "matched": True, "fish_config": 41001, **extra}


def frame(entities, groups=()):
    return observe({"entities": entities, "fish_groups": groups}, BOUNDS, {}, {}, {})


class WildlifeSpeciesTest(unittest.TestCase):
    def test_travel_origin_and_direct_fish_are_not_scene_templates(self):
        shadow = entity(3458764513820541001, 2, SHADOW)
        shadow["world_xyz"] = [0.5, 0.5, 0.5]
        direct = entity(44, 41023, "Game/Creature/3_Fish/Trout")
        duplicate = fish(44, [shadow["guid"]], fish_config=41023)
        rows, skipped = frame([shadow, direct], [duplicate])
        self.assertEqual(([r["config"] for r in rows], skipped), ([41023], 0))
        rows, skipped = frame([shadow, direct], [fish(101, [shadow["guid"]])])
        self.assertEqual((len(rows), skipped), (2, 0))

    def test_same_location_different_individuals_and_no_private_fields(self):
        a, b = "9007199254740993001", "9007199254740993002"
        state = {"entities": [entity(a, size_scale=50), entity(b, 43091, COAST, star=1)],
                 "star_map": {"44001": 3}, "player": {"nickname": "private"}}
        original = deepcopy(state)
        rows, skipped = observe(state, BOUNDS, {"44001": {"quality": "purple"}},
                                {"43091": "黄道蟹"}, {"黄道蟹": {"quality": "gold"}})
        self.assertEqual(skipped, 0)
        self.assertCountEqual(rows, [
            dict(kind="insect", id=a, config=44001, star="2", quality="purple"),
            dict(kind="coast", id=b, config=43091, star="1", quality="gold")])
        self.assertEqual(state, original)

    def test_star_uses_this_creature_and_preserves_base_quality(self):
        cases = [({"star": "3", "size_scale": 2}, "3"), ({"star": 4, "size_scale": 30}, "2"),
                 ({"size_scale": 29.999}, "1"), ({"size_scale": 89.9}, "2"),
                 ({"size_scale": 90}, "3"), ({"size_scale": 0}, "unknown"),
                 ({"size_scale": float("inf")}, "unknown"), ({"maxStars": 3}, "unknown"),
                 ({"color_id": 9, "star": 3}, "rainbow"), ({"is_iridescent": True}, "rainbow"),
                 ({"quality": "rainbow"}, "rainbow"), ({"rainbow": "false"}, "unknown")]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                rows, _ = observe({"entities": [entity(1, **fields)]}, BOUNDS,
                                  {"44001": "white"}, {"44001": "test"}, {"test": "purple"})
                self.assertEqual((rows[0]["star"], rows[0]["quality"]), (expected, "white"))

    def test_missing_or_untrusted_quality_is_not_white(self):
        rows, skipped = frame([entity(1, level=5, is_fish_king=True),
                               entity(2, 44107), entity(3, quality="purple")])
        self.assertEqual(skipped, 0)
        self.assertEqual([r["quality"] for r in rows], ["unknown", "gold", "purple"])

    def test_five_shadows_one_fish_and_coincident_groups_stay_separate(self):
        shadows = [entity(i, 1, SHADOW) for i in range(1, 11)]
        a = fish("8100000000000000001", [1, 2, 3, 4, 5], star=1, color_id=7)
        b = fish("8100000000000000002", [10, 9, 8, 7, 6], size_scale=90)
        expected = [dict(kind="fish", id=a["logical_fish_id"], config=41001,
                         star="rainbow", quality="gold"),
                    dict(kind="fish", id=b["logical_fish_id"], config=41001,
                         star="3", quality="gold")]
        for groups in ([a, b, a], [b, dict(a, shadow_guids=["5", "4", "3", "2", "1"])]):
            rows, skipped = observe({"entities": shadows, "fish_groups": groups}, BOUNDS,
                                    {"41001": "gold"}, {}, {})
            self.assertCountEqual(rows, expected)
            self.assertEqual(skipped, 0)
        moved = entity(21, 2, SHADOW, (22, 20))
        moved["serial"] += 1
        rows, _ = frame([moved], [dict(a, shadow_guids=[21])])
        self.assertEqual(rows[0]["id"], a["logical_fish_id"])

    def test_unresolved_groups_never_become_species(self):
        shadows = [entity(i, 1, SHADOW) for i in range(1, 6)]
        for group in (fish(6, [1, 2, 3, 4, 5], matched=False),
                      fish(0, [1, 2, 3, 4, 5]), fish(6, [1, 2, 3, 4, 5], fish_config=0)):
            self.assertEqual(frame(shadows, [group, group]), ([], 1))
        self.assertEqual(frame([], [fish(8, [55]), fish(9, [])]), ([], 2))
        self.assertEqual(frame(shadows + [entity(11, 2, SHADOW), entity(12, 2, SHADOW),
                                          entity(13, 3, SHADOW)]), ([], 4))

    def test_shadow_must_be_visible_but_need_not_be_first(self):
        hidden = entity(1, 2, SHADOW, (130, 20))
        self.assertEqual(frame([hidden], [fish(8, [1])]), ([], 0))
        rows, skipped = frame([hidden, entity(2, 1, SHADOW)], [fish(8, [1, 2])])
        self.assertEqual(([r["id"] for r in rows], skipped), (["8"], 0))
        self.assertEqual(frame([entity(1, 44001, INSECT)], [fish(8, [1])])[1], 1)

    def test_no_collectibles_ghosts_or_entities_beyond_margin(self):
        examples = [entity(1, 10504), entity(2, 150032), entity(3, 30050, "Scene/8_Shell/A"),
                    entity(4, 43001, COAST + "_piaoliuxiang"), entity(5, virtual=True),
                    entity(6, 43001, COAST + "_Wonder_150032Gugu"), entity(7, hidden=True),
                    entity(8, xy=(-20.001, 0)), entity(9, xy=(120, 100.001)),
                    entity(10, xy=(120, -20)), entity(11, xy=(-20, 100)),
                    dict(entity("8000000000000000111"), world_xyz=[1, 0, 0])]
        rows, skipped = frame(examples)
        self.assertEqual(([r["id"] for r in rows], skipped), (["10", "11"], 0))

    def test_containers_and_ecology_house_use_circular_distances(self):
        for path, radius in [("Scene/Furniture/ShengTaiShuiGang", 1),
                             ("Scene/Item/kunChongTong", 1), ("Scene/9_Building/Shengtaiwu", 2.5)]:
            container = entity(1, 1818, path)
            examples = [container, entity(2, xy=(10 + radius, 20)),
                        entity(3, 43001, COAST, (10 + radius, 20.1)), entity(4, 1, SHADOW)]
            rows, skipped = frame(examples, [fish(5, [4])])
            self.assertEqual(([r["id"] for r in rows], skipped), (["3"], 0))

    def test_ambiguous_rows_and_shared_shadows_are_not_arbitrarily_assigned(self):
        one = entity(1)
        self.assertEqual(len(frame([one, one])[0]), 1)
        for x, y in [(one, entity(1, 44002)), (entity(1, star=1), entity(1, star=3))]:
            self.assertEqual(frame([x, y, x]), ([], 1))
            self.assertEqual(frame([y, x]), ([], 1))
        shadow = entity(2, 2, SHADOW)
        self.assertEqual(frame([shadow], [fish(7, [2]), fish(8, [2])]), ([], 2))
        self.assertEqual(frame([shadow], [fish(7, [2]), fish(7, [2], fish_config=41002)]), ([], 1))

    def test_reject_bad_ids_nonfinite_grids_and_malformed_tables(self):
        invalid = [0, -1, True, 1.5, 1.0, "1e5", "９", "+2", 2**64, "7"*5000, [], None]
        self.assertEqual(frame([dict(entity(1), guid=v) for v in invalid]), ([], len(invalid)))
        self.assertEqual(frame([entity(1, 0), entity(2, True)]), ([], 2))
        self.assertEqual(frame([entity(1, xy=(1, float("nan"))), None], [None]), ([], 0))
        self.assertEqual(observe(None, [], None, [], "x"), ([], 0))
        data = {"entities": [entity(1, star={}, size_scale=True, color_id=[], quality=["white"])]}
        rows, _ = observe(data, BOUNDS, {"44001": {}}, {"44001": []}, None)
        self.assertEqual((rows[0]["star"], rows[0]["quality"]), ("unknown", "unknown"))
