"""Synthetic islands. No live game, account, network or player data."""
from copy import deepcopy
from pathlib import Path
import tempfile
import time
from contextlib import closing
import unittest
from unittest.mock import patch

from wildlife_history import Conflict, History, landmarks, same_island


def frame(layout=0, uid=10000001, core="0x10", created=123, profile="domestic", travel=False):
    entities = []
    if not travel:
        for k, (cat, n) in enumerate((("building", 13), ("furniture", 62), ("tree", 139),
                                      ("bush", 144), ("flower", 301))):
            for i in range(n):
                entities.append(dict(guid=str(10000*k+i+1+layout*100000), category=cat,
                                     config_id=10001+k*100+i%8, grid_xy=[20+i%30, 15+i//30]))
    actor = "9400000000000000001"
    state = dict(pid=123, captured_at="sample", frame=1, player=dict(uid=uid, player_uid=uid,
                 guid=actor, nickname="not-for-storage"), entities=entities,
                 capture_analysis=dict(schema_ok=True), fish_groups=[])
    ident = dict(core=core, player_guid=actor)
    return (state, dict(ready=True, identity=ident, finished_identity=ident.copy(), created=created,
                        hash="content", profile=profile),
            dict(island_bounds=[0, 0, 100, 100], grid_heights_b64="test-height",
                 grid_overlay_b64="paint", terrain_id="sample"))


def add(st, guid, scale=1, color=0):
    st["entities"].append(dict(guid=str(guid), config_id=44031, category="creature",
                               grid_xy=[15, 15], asset_path="Entity/Creature/4_Insect/bug",
                               size_scale=scale, color_id=color, quality="purple"))


def count(data, fresh=None):
    return sum(row["n"] for row in data["counts"] if fresh is None or row["fresh"] == fresh)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name)
        self.log = History(self.folder)

    def test_baseline_changes_and_absent_individuals(self):
        args = frame()
        st, cand, meta = args
        add(st, 9007199254740992)
        self.log.record(*args)
        old = st["entities"].pop()
        self.log.record(*args)
        old["grid_xy"] = [17, 20]
        old["serial"] = 2
        st["entities"].append(old)
        add(st, 9007199254740993, 99)
        add(st, 9876, 30, 1)
        cand["hash"] = "repaint"
        meta.update(terrain_id="other", grid_overlay_b64="other")
        # New plants, missing minerals, a visiting player or a moving avatar
        # must not start a different island on an otherwise identical layout.
        st["players"] = {"2": {"uid": 88888888}}
        st["entities"][21]["grid_xy"] = [70, 90]
        st["entities"].append(dict(guid="50", category="mineral", config_id=5, grid_xy=[18, 14]))
        for _ in range(3):
            self.log.record(*args)
        data = self.log.report()
        self.assertEqual((len(data["islands"]), len(data["visits"])), (1, 1))
        self.assertEqual((count(data), count(data, 1)), (3, 2))
        self.assertEqual({x["star"] for x in data["counts"]}, {"1", "3", "rainbow"})
        self.assertEqual(data["visits"][0]["samples"], 5)

    def test_same_account_distinct_layout_even_if_core_and_terrain_match(self):
        home, away = frame(), frame(9)
        add(home[0], 123)
        add(away[0], 123)
        add(away[0], 789)
        self.log.record(*home)
        one = self.log.report()
        self.log.record(*away)
        two = self.log.report()
        self.assertNotEqual(one["island"], two["island"])
        self.assertEqual((count(two), count(two, 1)), (2, 0))
        self.assertEqual(count(self.log.report(one["island"])), 1)
        self.log.record(*home)
        three = self.log.report()
        self.assertEqual(three["island"], one["island"])
        self.assertEqual((count(three), count(three, 1)), (1, 0))
        self.assertEqual(len(three["visits"]), 2)
        self.assertEqual(three["visits"][0]["source"], "match")

    def test_weak_world_never_rejoins_automatically(self):
        for core in ("0x100", "0x300", "0x100"):
            args = frame(travel=True, core=core)
            self.log.record(*args)
            self.log.record(*args)
        report = self.log.report()
        self.assertEqual(len(report["islands"]), 3)
        self.assertEqual(report["visits"][0]["samples"], 2)
        self.assertEqual(report["visits"][0]["source"], "separate")

    def test_template_island_without_personal_fixtures_stays_separate(self):
        for core in ("0x10", "0x12"):
            st, candidate, terrain = frame(core=core)
            st["entities"] = [e for e in st["entities"] if e["category"] != "furniture"]
            self.log.record(st, candidate, terrain)
        self.assertEqual(len(self.log.report()["islands"]), 2)

    def test_sparse_world_with_reused_core_and_height_but_changed_tiles(self):
        args = frame(travel=True)
        add(args[0], 77)
        self.log.record(*args)
        first = self.log.report()
        args[1]["hash"] = "different-tiles"
        self.log.record(*args)
        self.log.record(*args)
        other = self.log.report()
        self.assertNotEqual(first["island"], other["island"])
        self.assertEqual((len(other["islands"]), count(other, 1)), (2, 0))
        self.assertEqual(other["visits"][0]["samples"], 2)
        args[1]["hash"] = "content"
        self.log.record(*args)
        self.assertEqual(len(self.log.report()["islands"]), 3)

    def test_well_identified_island_does_not_split_on_repainting(self):
        args = frame()
        self.log.record(*args)
        args[1]["hash"] = "repaint"
        args[2]["grid_overlay_b64"] = "new-paint"
        add(args[0], 89)
        self.log.record(*args)
        current = self.log.report()
        self.assertEqual((len(current["visits"]), len(current["islands"]), count(current, 1)), (1, 1, 1))

    def test_accounts_regions_and_stale_page_isolation(self):
        self.log.record(*frame())
        home = self.log.report()
        action = dict(revision=home["revision"], action="rename", island=home["island"], name="我的岛")
        self.log.edit(action)
        self.assertRaises(Conflict, self.log.edit, action)
        for args in (frame(uid=20000002), frame(profile="international")):
            self.log.record(*args)
            other = self.log.report()
            self.assertEqual(len(other["islands"]), 1)
            self.assertNotIn("我的岛", str(other))
            self.assertRaises(Conflict, self.log.report, home["island"])
            action["revision"] = other["revision"]
            self.assertRaises(Conflict, self.log.edit, action)
            self.assertRaises(Conflict, self.log.edit, dict(revision=other["revision"], action="move",
                              island=other["island"], visit=other["current"], target=home["island"]))
        self.log.record(*frame(created=444))
        self.assertEqual(self.log.report()["islands"][0]["name"], "我的岛")

    def test_ambiguous_identity_does_not_inherit_last_island(self):
        valid = frame()
        self.log.record(*valid)
        for field, override in ((0, {"player": {}}), (0, {"capture_analysis": {"schema_ok": False}}),
                                (1, {"ready": False}), (1, {"created": 0}), (1, {"finished_identity": {}}),
                                (1, {"hash": ""}), (2, {"grid_heights_b64": ""}),
                                (0, {"players": {valid[0]["player"]["guid"]: {"uid": 10000002}}})):
            args = deepcopy(valid)
            args[field].update(override)
            self.log.record(*args)
            self.assertEqual(self.log.report()["status"], "uncertain")
        args = deepcopy(valid)
        args[0]["player"]["uid"] += 1
        self.log.record(*args)
        self.assertIsNone(self.log.current)
        self.log.record(*valid)
        self.assertEqual([v["samples"] for v in self.log.report()["visits"]], [1, 1])

    def test_quality_recovery_and_reentry(self):
        args = frame()
        add(args[0], 5, None)
        args[0]["entities"][-1].pop("quality")
        self.log.record(*args)
        self.assertEqual(self.log.report()["counts"][0]["quality"], "unknown")
        args[0]["entities"][-1].update(quality="gold", size_scale=34)
        self.log.record(*args)
        for created in (567, 998):
            args[1]["created"] = created
            self.log.record(*args)
        self.log = History(self.folder)
        self.assertEqual(self.log.report()["status"], "empty")
        self.log.record(*args)
        data = self.log.report()
        self.assertEqual(len(data["visits"]), 4)
        self.assertEqual((count(data, 0), count(data, 1)), (1, 0))
        self.assertEqual((data["counts"][0]["star"], data["counts"][0]["quality"]), ("2", "gold"))
        self.assertEqual(count(self.log.report(visit=data["current"])), 1)
        raw = self.log.path.read_bytes()
        for value in (b"not-for-storage", b"9400000000000000001", b"test-height", b"10000001"):
            self.assertNotIn(value, raw)

    def test_move_and_undo_do_not_change_observations(self):
        args = frame()
        add(args[0], 17)
        self.log.record(*args)
        first = self.log.report()
        second = frame(travel=True, core="0x8")
        add(second[0], 33)
        self.log.record(*second)
        current = self.log.report()
        self.log.edit(dict(action="move", island=current["island"], revision=current["revision"],
                           visit=current["current"], target=first["island"]))
        together = self.log.report()
        self.assertEqual((len(together["islands"]), count(together)), (1, 2))
        self.assertEqual(count(self.log.report(visit=current["current"])), 1)
        self.log.edit(dict(action="move", revision=together["revision"], island=first["island"],
                           visit=current["current"], target=0))
        apart = self.log.report()
        self.assertEqual((len(apart["islands"]), count(apart)), (2, 1))
        self.assertEqual(count(self.log.report(first["island"])), 1)

    def test_moving_the_reference_visit_cannot_leave_a_stale_match(self):
        self.log.record(*frame(layout=1))
        a = self.log.report()
        self.log.record(*frame(layout=2))
        b = self.log.report()
        self.log.edit(dict(action="move", revision=b["revision"], island=b["island"],
                           visit=b["current"], target=a["island"]))
        self.log.record(*frame(layout=3))
        c = self.log.report()
        self.log.edit(dict(action="move", revision=c["revision"], island=a["island"],
                           visit=a["current"], target=c["island"]))
        self.log.record(*frame(layout=1))
        self.assertNotIn(self.log.report()["island"], (a["island"], c["island"]))
        self.log.record(*frame(layout=2))
        self.assertEqual(self.log.report()["island"], a["island"])

    def test_reject_invalid_actions_and_queries(self):
        self.log.record(*frame())
        r = self.log.report()
        for name in ("", " " * 5, "A"*25, "a\nb", None, 1):
            with self.assertRaises(ValueError):
                self.log.edit(dict(action="rename", revision=r["revision"], island=r["island"], name=name))
        self.assertRaises(Conflict, self.log.report, visit=9999)
        self.assertRaises(ValueError, self.log.report, span="all;drop")
        self.assertEqual(self.log.report()["revision"], r["revision"])

    def test_period_filter_is_first_seen_not_recapture(self):
        args = frame()
        add(args[0], 20)
        with patch("wildlife_history.time.time", return_value=time.time()-10*86400):
            self.log.record(*args)
        add(args[0], 21)
        self.log.record(*args)
        self.assertEqual(count(self.log.report(span="today")), 1)
        self.assertEqual(count(self.log.report(span="week"), 1), 1)
        self.assertEqual(count(self.log.report()), 2)

    def test_same_layout_different_terrain_is_not_auto_merged(self):
        state, candidate, terrain = frame()
        self.log.record(state, candidate, terrain)
        terrain["grid_heights_b64"] = "new-land"
        self.log.record(state, candidate, terrain)
        self.assertEqual(len(self.log.report()["islands"]), 2)

    def test_changed_landmarks_in_reused_instance_are_separate(self):
        args = frame()
        add(args[0], 500)
        self.log.record(*args)
        for i in range(3):
            args[0]["entities"][i]["guid"] = str(15000+i)
        add(args[0], 503)
        self.log.record(*args)
        report = self.log.report()
        self.assertEqual((len(report["islands"]), count(report, 1)), (2, 0))

    def test_wrong_db_salt_or_owner_cannot_receive_another_players_data(self):
        args = frame()
        self.log.record(*args)
        data = self.log.report()
        with closing(self.log._connect()) as db, db:
            db.execute("UPDATE islands SET actor='other'")
        add(args[0], 20)
        self.assertRaises(Conflict, self.log.record, *args)
        self.assertRaises(Conflict, self.log.report)
        self.assertRaises(Conflict, self.log.edit, dict(action="rename", name="x",
                          island=data["island"], revision=data["revision"]))
        with closing(self.log._connect()) as db, db:
            self.assertEqual(db.execute("SELECT samples FROM visits").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM seen").fetchone()[0], 0)
            db.execute("UPDATE islands SET actor=?", (self.log.account,))
            db.execute("UPDATE settings SET value='abcd' WHERE key='salt'")
        self.assertRaises(Conflict, self.log.record, *args)
        self.log.path.unlink()
        self.log.record(*args)
        report = self.log.report()
        self.assertEqual((report["visits"][0]["samples"], count(report)), (1, 1))

    def test_unresolved_profile_never_reuses_last_visitor(self):
        self.log.record(*frame())
        self.log.record(*frame(profile="auto"))
        self.assertEqual(self.log.report()["status"], "uncertain")

    def test_two_plausible_matches_fall_back_to_an_independent_visit(self):
        self.log.record(*frame())
        self.log.record(*frame(core="0x33"))
        cur = self.log.report()
        self.log.edit(dict(action="move", revision=cur["revision"], island=cur["island"],
                           visit=cur["current"], target=0))
        self.log.record(*frame(core="0x44"))
        self.assertEqual(len(self.log.report()["islands"]), 3)

    def test_flower_variants_preserve_baseline_and_new_sightings(self):
        args = frame()
        add(args[0], 101)
        self.log.record(*args)
        initial = self.log.report()
        for turn in range(5):
            for e in args[0]["entities"]:
                if e["category"] == "flower":
                    e["config_id"] += 50
            if turn == 0:
                add(args[0], 102)
            self.log.record(*args)
        report = self.log.report()
        self.assertEqual(report["current"], initial["current"])
        self.assertEqual((count(report), count(report, 1)), (2, 1))
        self.log = History(self.folder)
        self.log.record(*args)
        again = self.log.report()
        self.assertEqual((len(again["islands"]), len(again["visits"]), count(again)), (1, 2, 2))

    def test_moved_flowers_still_distinguish_layouts(self):
        args = frame()
        self.log.record(*args)
        for e in args[0]["entities"]:
            if e["category"] == "flower":
                e["grid_xy"][0] += 10
        self.log.record(*args)
        self.assertEqual(len(self.log.report()["islands"]), 2)

    def test_legacy_flower_variants_require_independent_evidence(self):
        entities = frame()[0]["entities"]
        def signature():
            return landmarks(b"test", entities, [0, 0, 100, 100], "height")
        old = signature()
        del old["layout"]
        for e in entities:
            if e["category"] == "flower":
                e["config_id"] += 100
        new = signature()
        self.assertTrue(same_island(old, new))
        new["placed"][0] = "changed"
        self.assertFalse(same_island(old, new))
        old["placed"] = new["placed"] = new["placed"][:10]
        self.assertFalse(same_island(old, new))
