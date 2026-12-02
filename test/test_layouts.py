"""Unit tests for the layout tree algebra."""

from contextlib import contextmanager
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir, "src"))

import config
import cycle
import herdr
import layouts
from layouts import pane, split
import promote
import reshape
import smart_split


# Exported from a live herdr 0.9.1 tab: root splits right, its first branch
# splits down. Trimmed of cwd, which the algebra ignores.
LIVE = split("right",
             split("down", pane("w1C:p8R"), pane("w1C:p8Z"), ratio=0.3),
             pane("w1C:p8Y"),
             ratio=0.7)


class TestTraversal(unittest.TestCase):
    def test_pane_ids_are_in_visual_order(self):
        self.assertEqual(layouts.pane_ids(LIVE), ["w1C:p8R", "w1C:p8Z", "w1C:p8Y"])

    def test_pane_ids_of_a_lone_pane(self):
        self.assertEqual(layouts.pane_ids(pane("a")), ["a"])

    def test_split_paths_match_the_api_convention(self):
        # [] is the root, False descends into "first" — verified live against
        # set_split_ratio, where [True] here is `split_not_found`.
        self.assertEqual([(p, n["ratio"]) for p, n in layouts.splits(LIVE)],
                         [([], 0.7), ([False], 0.3)])

    def test_a_lone_pane_has_no_splits(self):
        self.assertEqual(list(layouts.splits(pane("a"))), [])


class TestShapeEqual(unittest.TestCase):
    def test_ratios_do_not_count(self):
        self.assertTrue(layouts.shape_equal(LIVE, layouts.balanced(LIVE)))

    def test_direction_counts(self):
        flipped = split("down", LIVE["first"], LIVE["second"])
        self.assertFalse(layouts.shape_equal(LIVE, flipped))

    def test_pane_order_counts(self):
        swapped = split("right", LIVE["second"], LIVE["first"])
        self.assertFalse(layouts.shape_equal(LIVE, swapped))

    def test_depth_counts(self):
        flat = split("right", pane("w1C:p8R"), pane("w1C:p8Y"))
        self.assertFalse(layouts.shape_equal(LIVE, flat))

    def test_a_pane_never_matches_a_split(self):
        self.assertFalse(layouts.shape_equal(pane("a"), split("right", pane("a"), pane("b"))))


class TestRatioPlan(unittest.TestCase):
    def test_equalize_plan_hits_every_off_split(self):
        self.assertEqual(layouts.ratio_plan(LIVE, layouts.balanced(LIVE)),
                         [([], 0.5), ([False], 0.5)])

    def test_splits_already_on_target_are_left_out(self):
        target = layouts.balanced(LIVE)
        target["ratio"] = 0.7                      # root already there
        self.assertEqual(layouts.ratio_plan(LIVE, target), [([False], 0.5)])

    def test_an_equalized_tab_replans_to_nothing(self):
        self.assertEqual(layouts.ratio_plan(layouts.balanced(LIVE), layouts.balanced(LIVE)), [])

    def test_differing_shapes_are_rejected(self):
        flat = split("right", pane("w1C:p8R"), pane("w1C:p8Y"))
        with self.assertRaises(ValueError):
            layouts.ratio_plan(LIVE, flat)


def axis_shares(node, direction, share=1.0):
    """Compute each pane's fraction of the tab along `direction`."""
    if layouts.is_pane(node):
        return {node["pane_id"]: share}
    if node["direction"] == direction:
        left = axis_shares(node["first"], direction, share * node["ratio"])
        right = axis_shares(node["second"], direction, share * (1.0 - node["ratio"]))
    else:
        left = axis_shares(node["first"], direction, share)
        right = axis_shares(node["second"], direction, share)
    left.update(right)
    return left


class TestConstructors(unittest.TestCase):
    def test_balanced_keeps_shape_and_pane_order(self):
        even = layouts.balanced(LIVE)
        self.assertEqual(layouts.pane_ids(even), layouts.pane_ids(LIVE))
        self.assertEqual([r for _, r in layouts.ratio_plan(even, even)], [])
        self.assertTrue(all(n["ratio"] == 0.5 for _, n in layouts.splits(even)))

    def test_balanced_equalizes_right_and_left_leaning_chains(self):
        right_chain = split("right", pane("a"), split("right", pane("b"), pane("c"), ratio=0.8), ratio=0.7)
        left_chain = split("right", split("right", pane("a"), pane("b"), ratio=0.2), pane("c"), ratio=0.9)
        for tree in (right_chain, left_chain):
            even = layouts.balanced(tree)
            shares = axis_shares(even, "right")
            for pid in ("a", "b", "c"):
                self.assertAlmostEqual(shares[pid], 1.0 / 3.0, places=6)

    def test_balanced_counts_orthogonal_subtree_as_one_slot(self):
        # right(down(right(a, b), c), d): left block counts as 1 slot along right,
        # so left and right halves split 50/50 rather than 2/3 to 1/3.
        nested = split("right",
                       split("down", split("right", pane("a"), pane("b"), ratio=0.2), pane("c"), ratio=0.8),
                       pane("d"),
                       ratio=0.7)
        even = layouts.balanced(nested)
        self.assertAlmostEqual(even["ratio"], 0.5)
        self.assertAlmostEqual(even["first"]["ratio"], 0.5)
        self.assertAlmostEqual(even["first"]["first"]["ratio"], 0.5)

    def test_balanced_clamps_deep_chain_and_reaches_fixed_point(self):
        chain = pane("p11")
        for i in range(10, -1, -1):
            chain = split("right", pane("p%d" % i), chain, ratio=0.5)
        even = layouts.balanced(chain)
        self.assertEqual(even["ratio"], layouts.RATIO_MIN)
        self.assertEqual(layouts.ratio_plan(even, layouts.balanced(even)), [])

    def test_tiled_builds_equal_balanced_binary_tree(self):
        for count in (2, 3, 4, 5, 12):
            ids = ["p%d" % i for i in range(count)]
            tree = layouts.tiled(ids, "right")
            self.assertEqual(layouts.pane_ids(tree), ids)
            self.assertTrue(layouts.is_uniform(tree, "right"))
            shares = axis_shares(tree, "right")
            for pid in ids:
                self.assertAlmostEqual(shares[pid], 1.0 / count, places=6)
            for _, node in layouts.splits(tree):
                self.assertGreaterEqual(node["ratio"], layouts.RATIO_MIN)
                self.assertLessEqual(node["ratio"], layouts.RATIO_MAX)
            self.assertEqual(layouts.ratio_plan(tree, layouts.balanced(tree)), [])

    def test_tiled_of_one_pane_has_no_split(self):
        self.assertEqual(layouts.tiled(["a"]), pane("a"))

    def test_tiled_rejects_an_empty_tab(self):
        with self.assertRaises(ValueError):
            layouts.tiled([])

    def test_is_uniform_distinguishes_uniform_and_mixed_trees(self):
        self.assertFalse(layouts.is_uniform(pane("a"), "right"))
        self.assertFalse(layouts.is_uniform(LIVE, "right"))
        self.assertFalse(layouts.is_uniform(LIVE, "down"))
        left_cols = split("right", split("right", pane("a"), pane("b")), pane("c"))
        self.assertTrue(layouts.is_uniform(left_cols, "right"))
        self.assertFalse(layouts.is_uniform(left_cols, "down"))


class TestParentSplit(unittest.TestCase):
    def test_finds_the_split_a_nested_pane_hangs_off(self):
        self.assertIs(layouts.parent_split(LIVE, "w1C:p8Z"), LIVE["first"])

    def test_finds_the_root_for_a_top_level_pane(self):
        self.assertIs(layouts.parent_split(LIVE, "w1C:p8Y"), LIVE)

    def test_a_lone_pane_has_no_parent(self):
        self.assertIsNone(layouts.parent_split(pane("a"), "a"))

    def test_an_unknown_pane_has_no_parent(self):
        self.assertIsNone(layouts.parent_split(LIVE, "w1C:nope"))


class TestNextInCycle(unittest.TestCase):
    PRESETS = [1 / 3.0, 0.5, 2 / 3.0]

    def test_an_exact_preset_advances_by_one(self):
        self.assertEqual(layouts.next_in_cycle(0.5, self.PRESETS), 2 / 3.0)

    def test_the_last_preset_wraps(self):
        self.assertEqual(layouts.next_in_cycle(2 / 3.0, self.PRESETS), 1 / 3.0)

    def test_a_hand_dragged_ratio_lands_on_the_next_one_up(self):
        self.assertEqual(layouts.next_in_cycle(0.43, self.PRESETS), 0.5)

    def test_a_ratio_above_every_preset_wraps(self):
        self.assertEqual(layouts.next_in_cycle(0.9, self.PRESETS), 1 / 3.0)

    def test_float_noise_does_not_stall_the_cycle(self):
        self.assertEqual(layouts.next_in_cycle(1 / 3.0 + 1e-9, self.PRESETS), 0.5)


class TestInsertPlan(unittest.TestCase):
    """The plan has to rebuild the tree exactly, or a reshape scrambles the tab."""

    TREES = {
        "lone pane": pane("a"),
        "one split": split("right", pane("a"), pane("b"), ratio=0.4),
        "nested right": split("right", pane("a"), split("down", pane("b"), pane("c"))),
        # the shape naive left-to-right insertion cannot reach: the outer split's
        # first branch is itself a split
        "nested left": split("right", split("down", pane("a"), pane("b")), pane("c")),
        "deep both sides": split("down",
                                 split("right", pane("a"), pane("b"), ratio=0.2),
                                 split("right", pane("c"), split("down", pane("d"), pane("e"))),
                                 ratio=0.6),
        "live tab": LIVE,
    }

    def rebuild(self, target):
        tree = pane(layouts.first_pane(target))
        for pane_id, target_id, direction, ratio in layouts.insert_plan(target):
            tree = layouts.apply_insert(tree, pane_id, target_id, direction, ratio)
        return tree

    def test_every_tree_is_rebuilt_exactly(self):
        for name, target in self.TREES.items():
            self.assertEqual(self.rebuild(target), target, name)

    def test_a_lone_pane_needs_no_moves(self):
        self.assertEqual(layouts.insert_plan(pane("a")), [])

    def test_one_move_per_pane_beyond_the_anchor(self):
        for name, target in self.TREES.items():
            self.assertEqual(len(layouts.insert_plan(target)),
                             len(layouts.pane_ids(target)) - 1, name)

    def test_the_anchor_is_never_moved(self):
        for name, target in self.TREES.items():
            moved = [pane_id for pane_id, _, _, _ in layouts.insert_plan(target)]
            self.assertNotIn(layouts.first_pane(target), moved, name)

    def test_a_pane_only_splits_off_one_already_placed(self):
        for name, target in self.TREES.items():
            placed = set([layouts.first_pane(target)])
            for pane_id, target_id, _, _ in layouts.insert_plan(target):
                self.assertIn(target_id, placed, "%s: %s" % (name, target_id))
                placed.add(pane_id)


class TestNextPreset(unittest.TestCase):
    IDS = ["a", "b", "c"]
    COLUMNS = layouts.tiled(IDS, "right")
    ROWS = layouts.tiled(IDS, "down")

    def test_a_tab_already_in_a_preset_advances(self):
        self.assertEqual(cycle.next_preset(self.COLUMNS, ["columns", "rows"]), "rows")

    def test_the_last_preset_wraps(self):
        self.assertEqual(cycle.next_preset(self.ROWS, ["columns", "rows"]), "columns")

    def test_an_unrecognised_shape_starts_over(self):
        odd = split("right", split("down", pane("a"), pane("b")), pane("c"))
        self.assertEqual(cycle.next_preset(odd, ["columns", "rows"]), "columns")

    def test_ratios_do_not_stop_a_preset_from_matching(self):
        stretched = layouts.balanced(self.COLUMNS, ratio=0.8)
        self.assertEqual(cycle.next_preset(stretched, ["columns", "rows"]), "rows")

    def test_a_single_preset_cycles_to_itself(self):
        # the uniform direction already matches, so cycle.main takes the ratio-only fast path
        self.assertEqual(cycle.next_preset(self.COLUMNS, ["columns"]), "columns")

    def test_left_leaning_columns_are_recognized_as_columns(self):
        left_cols = split("right", split("right", pane("a"), pane("b")), pane("c"))
        self.assertEqual(cycle.next_preset(left_cols, ["columns", "rows"]), "rows")


class TestSmartSplitDirection(unittest.TestCase):
    def test_min_width_flips_narrow_horizontal_split_to_down(self):
        self.assertEqual(smart_split.direction_for({"width": 90, "height": 25},
                                                   min_width=60, min_height=10), "down")

    def test_min_height_flips_short_vertical_split_to_right(self):
        self.assertEqual(smart_split.direction_for({"width": 120, "height": 18},
                                                   cell_aspect=8.0, min_width=50, min_height=10),
                         "right")

    def test_keeps_preferred_when_both_sides_violate_floor(self):
        self.assertEqual(smart_split.direction_for({"width": 90, "height": 18},
                                                   min_width=60, min_height=10), "right")

    def test_preferred_direction_flips_when_below_floor(self):
        self.assertEqual(smart_split.direction_for({"width": 90, "height": 25},
                                                   min_width=60, min_height=10,
                                                   preferred="right"), "down")

    def test_never_flips_into_single_row_or_column_axis(self):
        self.assertEqual(smart_split.direction_for({"width": 80, "height": 1},
                                                   min_width=41, min_height=0), "right")
        self.assertEqual(smart_split.direction_for({"width": 1, "height": 20},
                                                   min_width=0, min_height=15), "down")


class TestReshapeValidationAndHelpers(unittest.TestCase):
    def test_validate_target_rejects_mismatched_or_duplicate_panes(self):
        current = split("right", pane("a"), pane("b"))
        with self.assertRaises(ValueError):
            reshape._validate_target(current, split("right", pane("a"), pane("c")))
        with self.assertRaises(ValueError):
            reshape._validate_target(current, split("right", pane("a"), pane("a")))
        with self.assertRaises(ValueError):
            reshape._validate_target(current, split("right", pane("b"), pane("a")))
        with self.assertRaises(ValueError):
            reshape._validate_target(current, split("right", pane("a"), pane(None)))

    def test_action_context_ignores_env_without_action_id(self):
        saved = {k: os.environ.get(k) for k in ("HERDR_PLUGIN_ACTION_ID",
                                                "HERDR_PLUGIN_CONTEXT_JSON",
                                                "HERDR_PANE_ID", "HERDR_TAB_ID")}
        try:
            os.environ.pop("HERDR_PLUGIN_ACTION_ID", None)
            os.environ["HERDR_PANE_ID"] = "w1:p9"
            self.assertEqual(herdr.action_context(), (None, None))

            os.environ["HERDR_PLUGIN_ACTION_ID"] = "herdr-panes.smart-split"
            os.environ["HERDR_PLUGIN_CONTEXT_JSON"] = json.dumps({
                "focused_pane_id": "w1:p2",
                "tab_id": "w1:t1",
            })
            self.assertEqual(herdr.action_context(), ("w1:p2", "w1:t1"))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_tab_lock_reenters_in_same_process_and_blocks_second_fd(self):
        tmpdir = tempfile.mkdtemp()
        saved = os.environ.get("HERDR_PLUGIN_STATE_DIR")
        os.environ["HERDR_PLUGIN_STATE_DIR"] = tmpdir
        try:
            with herdr.tab_lock("w1:t1"):
                with herdr.tab_lock("w1:t1"):
                    pass
                # Simulate another process holding the lock by clearing _HELD_LOCKS temporarily
                herdr._HELD_LOCKS.discard("w1:t1")
                try:
                    with self.assertRaises(RuntimeError):
                        with herdr.tab_lock("w1:t1"):
                            pass
                finally:
                    herdr._HELD_LOCKS.add("w1:t1")
        finally:
            if saved is None:
                os.environ.pop("HERDR_PLUGIN_STATE_DIR", None)
            else:
                os.environ["HERDR_PLUGIN_STATE_DIR"] = saved
            shutil.rmtree(tmpdir)

    def test_state_dir_respects_xdg_state_home(self):
        saved_dir = os.environ.pop("HERDR_PLUGIN_STATE_DIR", None)
        saved_xdg = os.environ.pop("XDG_STATE_HOME", None)
        try:
            os.environ["XDG_STATE_HOME"] = "/tmp/custom-xdg-state"
            self.assertEqual(herdr._state_dir(),
                             "/tmp/custom-xdg-state/herdr/plugins/herdr-panes")
        finally:
            if saved_dir is not None:
                os.environ["HERDR_PLUGIN_STATE_DIR"] = saved_dir
            if saved_xdg is not None:
                os.environ["XDG_STATE_HOME"] = saved_xdg
            else:
                os.environ.pop("XDG_STATE_HOME", None)


@contextmanager
def _noop_lock(_tab_id):
    yield


class TestActionSafety(unittest.TestCase):
    def test_cycle_main_left_leaning_single_preset_uses_ratio_fast_path(self):
        left_cols = split("right", split("right", pane("a"), pane("b"), ratio=0.5), pane("c"), ratio=0.5)
        layout = {"workspace_id": "w1", "tab_id": "w1:t1", "focused_pane_id": "a",
                  "zoomed": False, "root": left_cols}
        ratio_calls = []
        with mock.patch.object(config, "load", return_value=dict(config.DEFAULTS, cycle=["columns"])), \
             mock.patch.object(herdr, "target_layout", return_value=(layout, "a")), \
             mock.patch.object(herdr, "tab_lock", side_effect=_noop_lock), \
             mock.patch.object(herdr, "export", return_value={"layout": layout}), \
             mock.patch.object(herdr, "set_split_ratio",
                               side_effect=lambda path, ratio, tab_id=None: ratio_calls.append((path, ratio, tab_id))), \
             mock.patch.object(reshape, "reshape", side_effect=AssertionError("should not reshape")):
            self.assertEqual(cycle.main(), 0)
        self.assertEqual(len(ratio_calls), 1)
        self.assertEqual(ratio_calls[0][0], [])
        self.assertAlmostEqual(ratio_calls[0][1], 2.0 / 3.0, places=6)
        self.assertEqual(ratio_calls[0][2], "w1:t1")

    def test_smart_split_rejects_pane_moved_out_before_lock(self):
        initial = {"workspace_id": "w1", "tab_id": "w1:t1", "focused_pane_id": "p2",
                   "zoomed": False, "root": split("right", pane("p1"), pane("p2"))}
        after = {"workspace_id": "w1", "tab_id": "w1:t1", "focused_pane_id": "p1",
                 "zoomed": False, "root": pane("p1")}
        with mock.patch.object(config, "load", return_value=dict(config.DEFAULTS)), \
             mock.patch.object(herdr, "target_layout", return_value=(initial, "p2")), \
             mock.patch.object(herdr, "tab_lock", side_effect=_noop_lock), \
             mock.patch.object(herdr, "export", return_value={"layout": after}), \
             mock.patch.object(herdr, "call", side_effect=AssertionError("must not split")):
            with self.assertRaises(RuntimeError):
                smart_split.main()

    def test_promote_raises_when_swap_is_refused(self):
        layout = {"workspace_id": "w1", "tab_id": "w1:t1", "focused_pane_id": "p2",
                  "zoomed": False, "root": split("right", pane("p1"), pane("p2"))}
        with mock.patch.object(herdr, "target_layout", return_value=(layout, "p2")), \
             mock.patch.object(herdr, "tab_lock", side_effect=_noop_lock), \
             mock.patch.object(herdr, "export", return_value={"layout": layout}), \
             mock.patch.object(herdr, "call", return_value={"swap": {"changed": False, "reason": "cross_tab"}}):
            with self.assertRaises(RuntimeError) as caught:
                promote.main()
        self.assertIn("cross_tab", str(caught.exception))

    def test_rollback_leaves_concurrently_added_pane_and_checks_anchor(self):
        original = split("right", pane("a"), pane("b"))
        moved = []
        # A concurrent pane "x" appeared in the source tab while "b" is in staging; rollback must not park "x".
        tab_now = split("right", split("down", pane("a"), pane("x")), pane("b"))
        def fake_export(tab_id=None, pane_id=None):
            if tab_id == "w1:tS":
                return {"layout": {"root": split("right", pane("s1"), pane("b"))}}
            return {"layout": {"root": tab_now}}

        with mock.patch.object(herdr, "export", side_effect=fake_export), \
             mock.patch.object(reshape, "_park", side_effect=lambda ids, _src, _sid: moved.extend(ids)), \
             mock.patch.object(reshape, "_rebuild"):
            reshape._rollback("w1:t1", "w1:tS", original, "a", ["a", "b"])
        self.assertEqual(moved, ["b"])

        # If nothing was moved into staging yet (e.g., first park check refused), rollback is a no-op
        # and must not park untouched panes like "c" into staging.
        three_orig = split("right", pane("a"), split("right", pane("b"), pane("c")))
        def fake_export_empty_staging(tab_id=None, pane_id=None):
            if tab_id == "w1:tS":
                return {"layout": {"root": pane("s1")}}
            return {"layout": {"root": split("right", pane("a"), pane("c"))}}

        with mock.patch.object(herdr, "export", side_effect=fake_export_empty_staging), \
             mock.patch.object(reshape, "_park", side_effect=AssertionError("must not park")), \
             mock.patch.object(reshape, "_rebuild", side_effect=AssertionError("must not rebuild")):
            reshape._rollback("w1:t1", "w1:tS", three_orig, "a", ["a", "b", "c"])

        # If some pane was parked in staging while another original pane vanished, abort before parking more.
        def fake_export_missing_pane(tab_id=None, pane_id=None):
            if tab_id == "w1:tS":
                return {"layout": {"root": split("right", pane("s1"), pane("b"))}}
            return {"layout": {"root": pane("a")}}

        with mock.patch.object(herdr, "export", side_effect=fake_export_missing_pane), \
             mock.patch.object(reshape, "_park", side_effect=AssertionError("must not park")):
            with self.assertRaises(reshape.ReshapeFailed) as caught:
                reshape._rollback("w1:t1", "w1:tS", three_orig, "a", ["a", "b", "c"])
        self.assertIn("left scope", str(caught.exception))

        # If the anchor vanished, rollback must abort rather than emptying the tab.
        with mock.patch.object(herdr, "export", return_value={"layout": {"root": pane("x")}}), \
             mock.patch.object(reshape, "_park", side_effect=AssertionError("must not park")):
            with self.assertRaises(reshape.ReshapeFailed) as caught:
                reshape._rollback("w1:t1", "w1:tS", original, "a", ["a", "b"])
        self.assertIn("anchor", str(caught.exception))

    def test_move_detects_unexpected_previous_tab_id(self):
        with mock.patch.object(herdr, "call",
                               return_value={"move_result": {"changed": True,
                                                             "previous_tab_id": "w1:tOther"}}):
            with self.assertRaises(reshape.ReshapeFailed) as caught:
                reshape._move("p2", expected_source_tab="w1:tS", type="tab", tab_id="w1:t1", split="right")
        self.assertIn("w1:tOther", str(caught.exception))

    def test_park_and_rebuild_refuse_panes_moved_to_third_tab(self):
        # _park must refuse moving "b" if it already left source tab w1:t1
        with mock.patch.object(herdr, "export", return_value={"layout": {"root": pane("a")}}), \
             mock.patch.object(reshape, "_move", side_effect=AssertionError("must not move")):
            with self.assertRaises(reshape.ReshapeFailed) as caught:
                reshape._park(["b"], "w1:t1", "w1:tS")
        self.assertIn("left source tab", str(caught.exception))

        # _rebuild must refuse moving "b" if it already left staging tab w1:tS
        target = split("down", pane("a"), pane("b"))
        def fake_export(tab_id=None, pane_id=None):
            if tab_id == "w1:tS":
                return {"layout": {"root": pane("s1")}}
            return {"layout": {"root": pane("a")}}

        with mock.patch.object(herdr, "export", side_effect=fake_export), \
             mock.patch.object(reshape, "_move", side_effect=AssertionError("must not move")):
            with self.assertRaises(reshape.ReshapeFailed) as caught:
                reshape._rebuild(target, "w1:t1", "w1:tS")
        self.assertIn("left staging tab", str(caught.exception))

    def test_tab_create_timeout_reports_orphan_staging_without_closing_any_pane(self):
        current = split("right", pane("a"), pane("b"))
        target = split("down", pane("a"), pane("b"))
        layout = {"workspace_id": "w1", "tab_id": "w1:t1", "focused_pane_id": "a",
                  "zoomed": False, "root": current}
        created_label = {}

        def fake_call(method, **params):
            if method == "tab.create":
                created_label["label"] = params["label"]
                raise RuntimeError("herdr timed out waiting for tab.create")
            if method == "tab.list":
                return {"tabs": [{"tab_id": "w1:tOrphan", "workspace_id": "w1",
                                  "label": created_label["label"]}]}
            if method == "pane.close":
                raise AssertionError("must not close pane without trusted root_pane id")
            return {}

        with mock.patch.object(herdr, "tab_lock", side_effect=_noop_lock), \
             mock.patch.object(reshape, "_active_layout", return_value={"tab_id": "w1:t1", "focused_pane_id": "a"}), \
             mock.patch.object(herdr, "export", return_value={"layout": {"focused_pane_id": "a", "root": current}}), \
             mock.patch.object(herdr, "call", side_effect=fake_call):
            with self.assertRaises(reshape.ReshapeFailed) as caught:
                reshape.reshape(layout, target)
        self.assertIn("w1:tOrphan", str(caught.exception))

    def test_background_zoomed_reshape_returns_foreground_to_prior_pane(self):
        current = split("right", pane("b1"), pane("b2"))
        target = split("down", pane("b1"), pane("b2"))
        layout = {"workspace_id": "w1", "tab_id": "w1:tB", "focused_pane_id": "b2",
                  "zoomed": True, "root": current}
        calls = []
        state = {"w1:tB": ["b1", "b2"], "w1:tS": ["s1"]}
        # Before reshape: foreground is tab A / pane a1. After zoom off: herdr focused tab B / b1.
        active_snapshots = iter([
            {"tab_id": "w1:tA", "focused_pane_id": "a1"},
            {"tab_id": "w1:tB", "focused_pane_id": "b1"},
        ])

        def fake_export(tab_id=None, pane_id=None):
            ids = state[tab_id]
            return {"layout": {"tab_id": tab_id, "focused_pane_id": ids[0],
                               "root": layouts.tiled(ids, "right")}}

        def fake_call(method, **params):
            calls.append((method, params))
            if method == "tab.create":
                return {"tab": {"tab_id": "w1:tS"}, "root_pane": {"pane_id": "s1"}}
            if method == "pane.move":
                pid = params["pane_id"]
                dst = params["destination"]["tab_id"]
                for tid, ids in state.items():
                    if pid in ids:
                        ids.remove(pid)
                state[dst].append(pid)
                return {"move_result": {"changed": True}}
            return {}

        with mock.patch.object(herdr, "tab_lock", side_effect=_noop_lock), \
             mock.patch.object(reshape, "_active_layout", side_effect=lambda: next(active_snapshots)), \
             mock.patch.object(herdr, "call", side_effect=fake_call), \
             mock.patch.object(herdr, "export", side_effect=fake_export):
            self.assertTrue(reshape.reshape(layout, target))

        tail = [(m, p.get("pane_id"), p.get("mode")) for m, p in calls if m in ("pane.zoom", "pane.focus")]
        self.assertEqual(tail, [
            ("pane.zoom", "b2", "off"),
            ("pane.zoom", "b2", "on"),
            ("pane.focus", "a1", None),
        ])

    def test_restore_covers_background_focus_user_switch_and_failed_rollback(self):
        # 1. Background unzoomed tab restores internal non-anchor focus then returns foreground
        calls = []
        with mock.patch.object(reshape, "_active_layout",
                               return_value={"tab_id": "w1:tA", "focused_pane_id": "a1"}), \
             mock.patch.object(herdr, "export",
                               return_value={"layout": {"focused_pane_id": "b1"}}), \
             mock.patch.object(herdr, "call",
                               side_effect=lambda m, **p: calls.append((m, p.get("pane_id"), p.get("mode")))):
            reshape._restore_focus_and_zoom("w1:tB", "b2", None, False, "a1")
        self.assertEqual(calls, [("pane.focus", "b2", None), ("pane.focus", "a1", None)])

        # 2. Foreground zoomed tab where user switched away still restores zoom then returns to user's tab
        calls.clear()
        with mock.patch.object(reshape, "_active_layout",
                               return_value={"tab_id": "w1:tC", "focused_pane_id": "c1"}), \
             mock.patch.object(herdr, "call",
                               side_effect=lambda m, **p: calls.append((m, p.get("pane_id"), p.get("mode")))):
            reshape._restore_focus_and_zoom("w1:tB", "b2", "b2", True, "b2")
        self.assertEqual(calls, [("pane.zoom", "b2", "on"), ("pane.focus", "c1", None)])

        # 3. Background zoomed tab whose rollback failed still gives foreground back to prior_pane
        calls.clear()
        with mock.patch.object(reshape, "_active_layout",
                               return_value={"tab_id": "w1:tB", "focused_pane_id": "b1"}), \
             mock.patch.object(herdr, "call",
                               side_effect=lambda m, **p: calls.append((m, p.get("pane_id"), p.get("mode")))):
            reshape._restore_focus_and_zoom("w1:tB", "b2", "b2", False, "a1", rollback_failed=True)
        self.assertEqual(calls, [("pane.focus", "a1", None)])

        # 4. User switched onto an originally background unzoomed tab mid-reshape: keep user there
        calls.clear()
        with mock.patch.object(reshape, "_active_layout",
                               return_value={"tab_id": "w1:tB", "focused_pane_id": "b2"}), \
             mock.patch.object(herdr, "export",
                               return_value={"layout": {"focused_pane_id": "b2"}}), \
             mock.patch.object(herdr, "call",
                               side_effect=lambda m, **p: calls.append((m, p.get("pane_id"), p.get("mode")))):
            reshape._restore_focus_and_zoom("w1:tB", "b2", None, False, "a1")
        self.assertEqual(calls, [])

        # 5. pane.zoom(mode="on") commits on server then times out: still returns foreground to prior_pane
        calls.clear()
        def rezoom_timeout(method, **params):
            calls.append((method, params.get("pane_id"), params.get("mode")))
            if method == "pane.zoom" and params.get("mode") == "on":
                raise RuntimeError("herdr timed out waiting for pane.zoom")
            return {}

        with mock.patch.object(reshape, "_active_layout",
                               return_value={"tab_id": "w1:tB", "focused_pane_id": "b1"}), \
             mock.patch.object(herdr, "call", side_effect=rezoom_timeout):
            with self.assertRaises(RuntimeError) as caught:
                reshape._restore_focus_and_zoom("w1:tB", "b2", "b2", False, "a1")
        self.assertIn("timed out", str(caught.exception))
        self.assertEqual(calls, [("pane.zoom", "b2", "on"), ("pane.focus", "a1", None)])

    def test_zoom_restore_runs_even_if_zoom_off_or_close_staging_fails(self):
        current = split("right", pane("a"), pane("b"))
        target = split("down", pane("a"), pane("b"))
        layout = {"workspace_id": "w1", "tab_id": "w1:t1", "focused_pane_id": "a",
                  "zoomed": True, "root": current}

        # Case 1: pane.zoom off times out after taking effect on the server
        restored = []
        def zoom_off_timeout(method, **params):
            if method == "pane.zoom" and params.get("mode") == "off":
                raise RuntimeError("herdr timed out waiting for pane.zoom")
            if method == "pane.zoom" and params.get("mode") == "on":
                restored.append(params["pane_id"])
            if method == "tab.list":
                return {"tabs": []}
            return {}

        with mock.patch.object(herdr, "tab_lock", side_effect=_noop_lock), \
             mock.patch.object(reshape, "_active_layout", return_value={"tab_id": "w1:t1", "focused_pane_id": "a"}), \
             mock.patch.object(herdr, "call", side_effect=zoom_off_timeout):
            with self.assertRaises(RuntimeError) as caught:
                reshape.reshape(layout, target)
        self.assertIn("timed out", str(caught.exception))
        self.assertEqual(restored, ["a"])

        # Case 2: rebuild succeeds, _close_staging fails, restore still runs and cleanup error propagates
        restored.clear()
        state = {"w1:t1": ["a", "b"], "w1:tS": ["s1"]}
        def fake_export(tab_id=None, pane_id=None):
            ids = state[tab_id]
            return {"layout": {"tab_id": tab_id, "focused_pane_id": ids[0],
                               "root": layouts.tiled(ids, "right")}}

        def close_fails(method, **params):
            if method == "tab.create":
                return {"tab": {"tab_id": "w1:tS"}, "root_pane": {"pane_id": "s1"}}
            if method == "pane.move":
                pid = params["pane_id"]
                dst = params["destination"]["tab_id"]
                for tid, ids in state.items():
                    if pid in ids:
                        ids.remove(pid)
                state[dst].append(pid)
                return {"move_result": {"changed": True}}
            if method == "pane.close":
                raise RuntimeError("herdr timed out waiting for pane.close")
            if method == "pane.zoom" and params.get("mode") == "on":
                restored.append(params["pane_id"])
            return {}

        with mock.patch.object(herdr, "tab_lock", side_effect=_noop_lock), \
             mock.patch.object(reshape, "_active_layout", return_value={"tab_id": "w1:t1", "focused_pane_id": "a"}), \
             mock.patch.object(herdr, "call", side_effect=close_fails), \
             mock.patch.object(herdr, "export", side_effect=fake_export):
            with self.assertRaises(RuntimeError) as caught:
                reshape.reshape(layout, target)
        self.assertIn("pane.close", str(caught.exception))
        self.assertEqual(restored, ["a"])


if __name__ == "__main__":
    unittest.main()
