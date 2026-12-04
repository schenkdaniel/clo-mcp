"""The trouser block, silhouette profiles, and vertical edits.

Between them these are what "baggy low-rise barrel jean" reduces to.
"""

import math
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

import pytest
from fixtures import leg_panel, scene_of

from clo_mcp.geometry import Pt, bbox, width_at
from clo_mcp.drafting.measurements import Measurements, SIZE_PRESETS, preset
from clo_mcp.drafting.trouser import TrouserOptions, draft_trouser
from clo_mcp.planner import (
    Profile, Ramp, SILHOUETTES, compose, plan_vertical_change,
    plan_width_change, silhouette_profile,
)
from clo_mcp.topology import blocking, check_plan

ALL = sorted(SIZE_PRESETS)


# ---- the block -----------------------------------------------------------

@pytest.mark.parametrize("size", ALL)
def test_every_preset_drafts_a_clean_trouser(size):
    assert draft_trouser(preset(size)).validate() == []


def test_the_inseam_fit_converges():
    """The back inseam is bisected onto the front's length, so a wide leg --
    where the natural mismatch is worst -- still closes."""
    for opts in (TrouserOptions(),
                 TrouserOptions(hip_ease_mm=300, leg_ease_mm=280),
                 TrouserOptions(thigh_mm=820, knee_mm=760, hem_mm=440)):
        blk = draft_trouser(preset("m"), opts)
        assert abs(blk.meta["inseam_fit_error_mm"]) <= 0.1, blk.meta
        assert blk.validate() == []


def test_back_inseam_ease_is_honoured():
    blk = draft_trouser(preset("m"), TrouserOptions(back_inseam_ease_mm=8.0))
    assert blk.meta["inseam_back_mm"] == pytest.approx(
        blk.meta["inseam_front_mm"] + 8.0, abs=0.1)
    assert blk.validate() == []


def test_the_two_sewn_seams_match_by_construction():
    blk = draft_trouser(preset("m"))
    f, b = blk.piece("trouser_front"), blk.piece("trouser_back")
    assert math.isclose(f.edge_length("side"), b.edge_length("side"), abs_tol=1e-6)
    assert math.isclose(f.edge_length("inseam"), b.edge_length("inseam"),
                        abs_tol=0.1), "the back inseam is fitted to the front"


def test_the_back_crotch_is_scooped_deeper_than_the_front():
    blk = draft_trouser(preset("m"))
    assert (blk.piece("trouser_back").edge_length("crotch")
            > blk.piece("trouser_front").edge_length("crotch"))


def test_derived_lower_body_figures_are_believable():
    m = preset("m").resolved()
    assert 250 <= m.rise <= 300, m.rise
    assert 740 <= m.inseam <= 830, m.inseam
    assert m.ankle < m.knee < m.thigh < m.hip


def test_a_low_rise_shortens_the_rise_and_still_sews():
    plain = draft_trouser(preset("m"))
    low = draft_trouser(preset("m"), TrouserOptions(rise_change_mm=-70))
    assert low.meta["rise_mm"] == pytest.approx(plain.meta["rise_mm"] - 70)
    assert low.validate() == []


def test_baggy_widens_the_whole_leg_and_still_sews():
    baggy = draft_trouser(
        preset("m"), TrouserOptions(hip_ease_mm=300, leg_ease_mm=280))
    assert baggy.meta["hip_at_garment_mm"] > 1290
    assert baggy.validate() == []


def test_a_barrel_leg_is_drafted_by_giving_the_widths_directly():
    """Wide at the thigh and knee, narrower at the hem -- the barrel curve."""
    blk = draft_trouser(preset("m"), TrouserOptions(
        hip_ease_mm=260, thigh_mm=820, knee_mm=760, hem_mm=440))
    assert blk.validate() == []
    assert blk.meta["knee_at_garment_mm"] > blk.meta["hem_at_garment_mm"]
    front = blk.piece("trouser_front")
    knee_y = blk.meta["knee_y_mm"]
    assert width_at(front.outline, knee_y) > width_at(front.outline, 1.0)


def test_a_modest_back_hip_difference_is_absorbed_by_the_seam():
    """A real tailored block puts more width in the back. On a 700 mm mostly
    vertical side seam, 25 mm of it lengthens the seam by under a millimetre,
    which a seam takes up -- so this should pass, and say so."""
    blk = draft_trouser(preset("m"), TrouserOptions(back_hip_extra_mm=25))
    assert blk.validate() == []
    assert any("inside what a seam absorbs" in n for n in blk.notes)


def test_a_large_back_hip_difference_is_flagged_for_truing():
    blk = draft_trouser(preset("m"), TrouserOptions(back_hip_extra_mm=60))
    problems = blk.validate()
    assert any("side" in p and "will not close" in p for p in problems)
    assert any("needs re-truing" in n for n in blk.notes)


def test_trouser_refuses_an_impossible_rise():
    with pytest.raises(ValueError, match="no room for a crotch"):
        draft_trouser(preset("m"), TrouserOptions(rise_change_mm=-400))


def test_trouser_refuses_a_leg_too_narrow_for_a_body():
    """The usual cause is passing a half-width where a circumference was
    wanted, so the message says which."""
    with pytest.raises(ValueError, match="full circumferences, not widths"):
        draft_trouser(preset("m"), TrouserOptions(knee_mm=60, hem_mm=50))


def test_trouser_refuses_bad_measurements():
    with pytest.raises(ValueError, match="will not draft"):
        draft_trouser(Measurements(height=1760, chest=970, knee=900, thigh=400))


# ---- profiles ------------------------------------------------------------

def test_profile_interpolates_and_clamps():
    pr = Profile(((0.0, 0.0), (100.0, 1.0)))
    assert pr.at(-50) == 0.0
    assert pr.at(0) == 0.0
    assert math.isclose(pr.at(50), 0.5)
    assert pr.at(100) == 1.0
    assert pr.at(500) == 1.0


def test_profile_needs_a_control_point():
    with pytest.raises(ValueError, match="at least one control point"):
        Profile(())


def test_uniform_profile_is_full_everywhere():
    assert Profile.uniform().at(-999) == 1.0
    assert Profile.uniform().at(999) == 1.0


def test_ramp_converts_to_an_equivalent_profile():
    ramp = Ramp(start_y=800.0, full_y=400.0)
    pr = ramp.as_profile()
    for y in (1000, 800, 600, 400, 0):
        assert math.isclose(ramp.at(y), pr.at(y), abs_tol=1e-9), y
    assert Ramp().as_profile().at(123) == 1.0


def test_barrel_is_full_through_the_leg_and_pulled_in_at_both_ends():
    """The shape no single ramp can express, because it is not monotonic."""
    pr = silhouette_profile("barrel", waist_y=1070, crotch_y=792, knee_y=372)
    assert pr.at(1070) < 0.4, "waist barely moves"
    assert math.isclose(pr.at(500), 1.0, abs_tol=0.01), "full through the leg"
    assert pr.at(0) < 0.5, "hem pulls back in"
    assert pr.at(500) > pr.at(1070) and pr.at(500) > pr.at(0)


def test_bootcut_opens_below_the_knee():
    """A negative scale means that height widens while the rest narrows."""
    pr = silhouette_profile("bootcut", waist_y=1070, crotch_y=792, knee_y=372)
    assert pr.at(372) > 0 and pr.at(0) < 0


def test_skinny_tightens_toward_the_hem():
    pr = silhouette_profile("skinny", waist_y=1070, crotch_y=792, knee_y=372)
    assert pr.at(0) > pr.at(372) > pr.at(1070)


@pytest.mark.parametrize("name", SILHOUETTES)
def test_every_named_silhouette_builds(name):
    pr = silhouette_profile(name, waist_y=1000, crotch_y=700, knee_y=350)
    assert isinstance(pr.at(500), float)


def test_unknown_silhouette_lists_the_known_ones():
    with pytest.raises(ValueError, match="barrel"):
        silhouette_profile("jorts", waist_y=1, crotch_y=0.5, knee_y=0.2)


def test_a_barrel_profile_moves_the_knee_more_than_the_hem():
    leg = leg_panel()
    pr = silhouette_profile("barrel", waist_y=1000, crotch_y=700, knee_y=400)
    plan = plan_width_change(leg, -40.0, profile=pr)
    by_idx = {m.point_index: abs(m.after.x - m.before.x) for m in plan.moves}
    assert by_idx[3] > by_idx[4], "knee should come in more than the hem"
    assert by_idx[3] > by_idx.get(0, 0.0), "knee more than the waist"
    assert blocking(check_plan(scene_of(leg), plan)) == []


# ---- vertical edits ------------------------------------------------------

def test_shortening_the_rise_moves_only_what_is_above_the_crotch():
    leg = leg_panel()
    plan = plan_vertical_change(leg, -60.0, pivot_y=700.0, region="above")
    moved = {m.point_index for m in plan.moves}
    # Points at or below y=700 must not move.
    assert all(leg.outline[i].y > 700.0 for i in moved)
    assert 4 not in moved and 5 not in moved
    # Everything moves down, horizontals untouched.
    for m in plan.moves:
        assert m.after.y < m.before.y
        assert math.isclose(m.after.x, m.before.x)


def test_rise_change_scales_proportionally_rather_than_translating():
    """A lower rise really is a shorter crotch curve, not a moved one."""
    leg = leg_panel()
    plan = plan_vertical_change(leg, -100.0, pivot_y=700.0, region="above")
    by_idx = {m.point_index: m.before.y - m.after.y for m in plan.moves}
    # The waist (furthest above the pivot) moves most; the hip less.
    assert by_idx[0] > by_idx[1] > 0


def test_lengthening_below_a_pivot_moves_the_hem_down():
    leg = leg_panel()
    plan = plan_vertical_change(leg, +80.0, pivot_y=400.0, region="below")
    moved = {m.point_index for m in plan.moves}
    assert moved == {4, 5}
    assert all(m.after.y < m.before.y for m in plan.moves)


def test_vertical_change_refuses_to_consume_the_whole_region():
    leg = leg_panel()
    with pytest.raises(ValueError, match="larger than the region"):
        plan_vertical_change(leg, -400.0, pivot_y=700.0, region="above")


def test_vertical_change_refuses_a_pivot_outside_the_piece():
    leg = leg_panel()
    with pytest.raises(ValueError, match="nothing above"):
        plan_vertical_change(leg, -10.0, pivot_y=1500.0, region="above")


def test_front_and_back_rise_changes_keep_the_side_seam_matched():
    """Both panels get the same treatment, so the seam between them is
    shortened identically and still closes."""
    front, back = leg_panel(0, "front"), leg_panel(1, "back")
    scene = scene_of(front, back)
    plan = compose(scene, [
        lambda sc: plan_vertical_change(sc.by_index(0), -70.0, pivot_y=700.0),
        lambda sc: plan_vertical_change(sc.by_index(1), -70.0, pivot_y=700.0),
    ], intent="low rise, both panels")
    assert blocking(check_plan(scene, plan)) == []


# ---- composition ---------------------------------------------------------

def test_composing_edits_on_the_same_points_chains_them():
    leg = leg_panel()
    scene = scene_of(leg)
    plan = compose(scene, [
        lambda sc: plan_width_change(sc.by_index(0), -40.0),
        lambda sc: plan_vertical_change(sc.by_index(0), -60.0, pivot_y=700.0),
    ], intent="narrower and lower")

    by_idx = {m.point_index: m for m in plan.moves}
    # Point 0 is a left-chain point above the pivot: both edits touch it, and
    # the single move must carry both, from its true original position.
    m0 = by_idx[0]
    assert m0.before == leg.outline[0]
    assert m0.after.x > m0.before.x, "width change applied"
    assert m0.after.y < m0.before.y, "rise change applied"
    # One move per point, not two.
    assert len(plan.moves) == len({(m.piece_index, m.point_index)
                                   for m in plan.moves})
    assert blocking(check_plan(scene, plan)) == []


def test_compose_needs_something_to_do():
    with pytest.raises(ValueError, match="nothing to compose"):
        compose(scene_of(leg_panel()), [])


def test_baggy_low_rise_barrel_composes_into_one_checked_plan():
    """The whole request, as three operations on two panels."""
    front, back = leg_panel(0, "front"), leg_panel(1, "back")
    scene = scene_of(front, back)
    barrel = silhouette_profile("barrel", waist_y=1000, crotch_y=700, knee_y=400)

    def step(fn):
        return fn

    plan = compose(scene, [
        # baggy: let the whole leg out
        lambda sc: plan_width_change(sc.by_index(0), +60.0),
        lambda sc: plan_width_change(sc.by_index(1), +60.0),
        # barrel: redistribute that width down the leg
        lambda sc: plan_width_change(sc.by_index(0), +30.0, profile=barrel),
        lambda sc: plan_width_change(sc.by_index(1), +30.0, profile=barrel),
        # low rise
        lambda sc: plan_vertical_change(sc.by_index(0), -70.0, pivot_y=700.0),
        lambda sc: plan_vertical_change(sc.by_index(1), -70.0, pivot_y=700.0),
    ], intent="baggy low-rise barrel")

    assert blocking(check_plan(scene, plan)) == []
    pred = plan.predict(scene)
    # Wider through the leg than it was.
    assert width_at(pred[0].outline, 400.0) > width_at(front.outline, 400.0)
    # Shorter above the crotch.
    assert bbox(pred[0].outline)[3] < bbox(front.outline)[3]
