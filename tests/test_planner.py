import math
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from fixtures import leg_panel, mirrored_leg_panel, scene_of, OUTSEAM, WAIST, HEM
from clo_mcp.geometry import width_at
from clo_mcp.planner import (
    Ramp, classify_sides, plan_width_change, plan_circumference_change,
    describe_piece_extent, merge_plans,
)
from clo_mcp.topology import check_plan, blocking, BLOCK, WARN


def test_sides_are_classified():
    labels = classify_sides(leg_panel())
    assert [labels[i] for i in (0, 1, 2, 3, 4)] == ["left"] * 5
    assert [labels[i] for i in (5, 6, 7, 8, 9)] == ["right"] * 5


def test_narrowing_moves_each_side_half_the_change():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    assert len(plan.moves) == 10
    by_idx = {m.point_index: m for m in plan.moves}
    # Left chain comes in (+x), right chain comes in (-x), 10 mm each.
    assert math.isclose(by_idx[4].after.x - by_idx[4].before.x, 10.0)
    assert math.isclose(by_idx[5].after.x - by_idx[5].before.x, -10.0)
    # Heights must not shift: that is what keeps rise and notch levels intact.
    assert all(math.isclose(m.after.y, m.before.y) for m in plan.moves)


def test_narrowing_reduces_measured_width_by_the_requested_amount():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    after = leg.with_moves(plan.moves_for(leg.index))
    for y in (0.0, 400.0, 700.0, 1000.0):
        before_w = width_at(leg.outline, y)
        after_w = width_at(after.outline, y)
        assert math.isclose(after_w, before_w - 20.0, abs_tol=1e-6), y


def test_widening_is_the_same_mechanism():
    leg = leg_panel()
    after = leg.with_moves(plan_width_change(leg, +15.0).moves_for(0))
    assert math.isclose(width_at(after.outline, 400.0),
                        width_at(leg.outline, 400.0) + 15.0, abs_tol=1e-6)


def test_ramp_leaves_the_hip_alone_and_slims_the_leg():
    leg = leg_panel()
    # Nothing above the hip (y=800) moves; full effect at the knee (y=400).
    plan = plan_width_change(leg, -20.0, ramp=Ramp(start_y=800.0, full_y=400.0))
    moved = {m.point_index: abs(m.after.x - m.before.x) for m in plan.moves}
    assert 0 not in moved and 1 not in moved, "waist and hip should be untouched"
    assert math.isclose(moved[3], 10.0), "knee gets the full 10 mm"
    assert math.isclose(moved[4], 10.0), "hem below the knee stays at full"
    assert math.isclose(moved[2], 2.5), "crotch level is a quarter of the way in"

    after = leg.with_moves(plan.moves_for(0))
    assert math.isclose(width_at(after.outline, 1000.0),
                        width_at(leg.outline, 1000.0), abs_tol=1e-6)
    assert math.isclose(width_at(after.outline, 0.0),
                        width_at(leg.outline, 0.0) - 20.0, abs_tol=1e-6)


def test_ramp_values():
    r = Ramp(start_y=800.0, full_y=400.0)
    assert r.at(1000) == 0.0
    assert r.at(800) == 0.0
    assert math.isclose(r.at(600), 0.5)
    assert r.at(400) == 1.0
    assert r.at(0) == 1.0
    assert Ramp().at(123) == 1.0


def test_frozen_points_are_not_moved():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0, frozen_points=[0, 9])
    touched = {m.point_index for m in plan.moves}
    assert 0 not in touched and 9 not in touched
    assert (0, 0) in plan.frozen_points


def test_one_sided_change_only_moves_that_side():
    leg = leg_panel()
    plan = plan_width_change(leg, -10.0, sides="left")
    assert {m.point_index for m in plan.moves} == {0, 1, 2, 3, 4}
    after = leg.with_moves(plan.moves_for(0))
    assert math.isclose(width_at(after.outline, 400.0),
                        width_at(leg.outline, 400.0) - 10.0, abs_tol=1e-6)


def test_sane_narrowing_passes_the_checks():
    leg = leg_panel()
    scene = scene_of(leg)
    plan = plan_width_change(leg, -20.0, hold_lines=[WAIST])
    # The waist line is horizontal, so a symmetric narrowing shortens it --
    # declaring it fixed should be reported rather than silently accepted.
    assert any(v.kind == "hold_length_changed" for v in check_plan(scene, plan))

    plan2 = plan_width_change(leg, -20.0)
    assert blocking(check_plan(scene, plan2)) == []


def test_absurd_narrowing_is_blocked_before_it_reaches_clo():
    """Pulling in by more than the piece's width inverts it.

    The inverted ring is still a simple polygon, so self-intersection alone
    does not catch this -- the orientation and width checks have to.
    """
    leg = leg_panel()
    scene = scene_of(leg)
    plan = plan_width_change(leg, -400.0)
    kinds = {v.kind for v in blocking(check_plan(scene, plan))}
    assert "orientation_flipped" in kinds


def test_narrowing_to_a_sliver_is_blocked():
    """The hem is the narrowest part at 200 mm, so it runs out first.

    This is the case a naive "sample a few heights" check misses: at the hip
    and knee there is still width left, and only the hem is gone.
    """
    leg = leg_panel()
    scene = scene_of(leg)
    plan = plan_width_change(leg, -196.0)
    vs = blocking(check_plan(scene, plan))
    assert "width_exhausted" in {v.kind for v in vs}
    assert "orientation_flipped" not in {v.kind for v in vs}
    detail = next(v.detail for v in vs if v.kind == "width_exhausted")
    assert "height 0 mm" in detail, detail


def test_a_pinch_that_crosses_one_chain_is_caught_as_intersection():
    leg = leg_panel()
    scene = scene_of(leg)
    # Narrow hard but only below the knee, so the lower chains cross while the
    # upper panel stays put -- a genuine self-intersection.
    plan = plan_width_change(leg, -320.0, ramp=Ramp(start_y=400.0, full_y=200.0))
    kinds = {v.kind for v in blocking(check_plan(scene, plan))}
    assert kinds, "an impossible pinch must be blocked somehow"
    assert "self_intersection" in kinds or "width_exhausted" in kinds


def test_mirror_asymmetry_is_flagged():
    left, right = leg_panel(0), mirrored_leg_panel(1)
    scene = scene_of(left, right)
    plan = plan_width_change(left, -20.0)
    vs = check_plan(scene, plan)
    assert any(v.kind == "mirror_asymmetry" and v.severity == WARN for v in vs)
    # Editing both sides clears it.
    both = merge_plans(
        [plan_width_change(left, -20.0), plan_width_change(right, -20.0)],
        "both legs",
    )
    assert not any(v.kind == "mirror_asymmetry" for v in check_plan(scene, both))


def test_circumference_splits_across_panels():
    front, back = leg_panel(0, "Front"), leg_panel(1, "Back")
    scene = scene_of(front, back)
    plan = plan_circumference_change(scene, [0, 1], -20.0)
    assert plan.expected["per_panel_delta_mm"] == -10.0
    pred = plan.predict(scene)
    # Each panel loses 10 mm, so the tube loses 20 mm.
    total_before = sum(width_at(scene.by_index(i).outline, 400.0) for i in (0, 1))
    total_after = sum(width_at(pred[i].outline, 400.0) for i in (0, 1))
    assert math.isclose(total_after, total_before - 20.0, abs_tol=1e-6)


def test_merge_rejects_overlapping_plans():
    leg = leg_panel()
    import pytest
    with pytest.raises(ValueError, match="both move piece"):
        merge_plans([plan_width_change(leg, -10.0), plan_width_change(leg, -10.0)], "x")


def test_describe_piece_extent_gives_usable_ramp_heights():
    d = describe_piece_extent(leg_panel())
    assert d["height"] == 1000.0
    assert d["max_width"] == 310.0
    assert d["middle_y"] == 500.0
    assert d["near_bottom"] < d["middle"]


# ---------------------------------------------------------------------------
# Where a panel is split for a width change
# ---------------------------------------------------------------------------

# Outline of CLO 2026.2's women's trouser back (left), as reported.
REAL_TROUSER_BACK = [
    (60.29, 980.87), (30.28, 613.09), (0.82, 283.4), (32.38, 0.87),
    (75.5, 4.77), (85.02, 4.63), (94.54, 4.48), (162.16, 5.82),
    (171.68, 5.82), (181.21, 5.82), (250.75, 0.0), (257.6, 172.52),
    (342.4, 305.07), (273.87, 613.72), (225.38, 981.14), (172.02, 980.1),
    (99.92, 980.1),
]


def _real_back():
    from clo_mcp.geometry import Pt
    from clo_mcp.models import Piece
    return Piece(index=2, name="back",
                 outline=[Pt(x, y) for x, y in REAL_TROUSER_BACK], lines=[])


def test_the_split_does_not_cut_through_a_dart_notch():
    """The bounding-box centre of this panel is x = 171.6, which sits
    between two waist notches 9.5mm apart. Splitting there stretched the
    notch to 57mm when the panel was let out."""
    from clo_mcp.planner import split_position

    piece = _real_back()
    split = split_position(piece)

    n = len(piece.outline)
    crossing = []
    for i in range(n):
        a, b = piece.outline[i], piece.outline[(i + 1) % n]
        if min(a.x, b.x) < split < max(a.x, b.x):
            crossing.append(((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5)

    assert crossing, "a split must cross the outline somewhere"
    assert min(crossing) > 30.0, (
        "the split at x=%.1f crosses an edge only %.1f mm long"
        % (split, min(crossing)))


def test_the_split_stays_near_the_middle_of_the_panel():
    from clo_mcp.planner import split_position

    piece = _real_back()
    xs = [p.x for p in piece.outline]
    span = max(xs) - min(xs)

    assert min(xs) + 0.35 * span <= split_position(piece) <= min(xs) + 0.65 * span


def test_the_two_notch_points_end_up_on_the_same_side():
    from clo_mcp.planner import classify_sides

    sides = classify_sides(_real_back())

    assert sides[7] == sides[8] == sides[9], (
        "points 7, 8 and 9 are one dart's notches and must move together")
