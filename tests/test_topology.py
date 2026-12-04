import math
import sys, os
sys.path.insert(0, os.path.dirname(__file__))

import pytest
from fixtures import (
    leg_panel, mirrored_leg_panel, box_piece, scene_of,
    OUTSEAM, HEM, INSEAM, WAIST,
)
from clo_mcp.geometry import Pt
from clo_mcp.models import Scene
from clo_mcp.planner import plan_width_change
from clo_mcp.topology import (
    EditPlan, PointMove, infer_seam_pairs, looks_mirrored, find_mirror_groups,
    check_plan, verify_applied, blocking, BLOCK, WARN, edge_lengths,
)


# ---- the line <-> point index bridge -------------------------------------

def test_line_point_span_maps_each_named_seam():
    leg = leg_panel()
    assert leg.line_point_span(OUTSEAM) == [0, 1, 2, 3, 4]
    assert leg.line_point_span(HEM) == [4, 5]
    assert leg.line_point_span(INSEAM) == [5, 6, 7, 8, 9]
    # The waist wraps the end of the ring.
    assert leg.line_point_span(WAIST) == [9, 0]


def test_line_point_span_picks_the_short_way_round():
    """Both directions reach the endpoint; CLO's own length breaks the tie."""
    leg = leg_panel()
    span = leg.line_point_span(HEM)
    assert len(span) == 2, f"took the long way round the ring: {span}"


def test_measured_length_matches_reported_for_an_unedited_piece():
    leg = leg_panel()
    for idx in (OUTSEAM, HEM, INSEAM, WAIST):
        reported = next(l for l in leg.lines if l.index == idx).length
        assert math.isclose(leg.line_length_now(idx), reported, abs_tol=1e-6)


def test_line_without_endpoints_is_reported_not_guessed():
    from clo_mcp.models import Line, Piece
    piece = Piece(index=0, outline=[Pt(0, 0), Pt(1, 0), Pt(1, 1)],
                  lines=[Line(index=0, length=1.0)])
    with pytest.raises(ValueError, match="carries no endpoints"):
        piece.line_point_span(0)


def test_unknown_point_index_is_rejected():
    with pytest.raises(IndexError, match="no index"):
        leg_panel().with_moves({99: Pt(0, 0)})


# ---- seam pairing ---------------------------------------------------------

def test_unique_pairing_from_matching_lengths():
    # Two seams join these pieces, so they share two groups: on real CLO
    # blocks one seam group is one sewing.
    a = box_piece(0, 200, 1000, [1000.0, 200.0, 1005.0, 210.0], (1, 2), "front")
    b = box_piece(1, 200, 1000, [1000.0, 300.0, 1005.0, 310.0], (1, 2), "back")
    model = infer_seam_pairs([a, b])
    assert len(model.pairs) == 2
    assert all(p.confidence == "unique" for p in model.pairs)
    assert {(p.line_a, p.line_b) for p in model.pairs} == {(0, 0), (2, 2)}


def test_two_candidates_of_the_same_length_are_ambiguous():
    a = box_piece(0, 200, 1000, [1000.0, 50.0, 60.0, 70.0], (1,))
    b = box_piece(1, 200, 1000, [1000.0, 1000.3, 55.0, 65.0], (1,))
    model = infer_seam_pairs([a, b])
    assert model.pairs and model.pairs[0].confidence == "ambiguous"


def test_a_symmetric_leg_pairs_ambiguously_and_says_so():
    """A trouser leg's outseam and inseam are near-identical in length.

    Length alone genuinely cannot tell them apart, so the model must admit it
    rather than pick one and look confident.
    """
    front, back = leg_panel(0, "front"), leg_panel(1, "back")
    model = infer_seam_pairs([front, back])
    assert model.ambiguous, "identical-length seams must not be marked unique"


def test_group_with_one_member_is_noted_not_paired():
    a = box_piece(0, 200, 1000, [1000.0, 200.0, 1000.0, 200.0], (7,))
    model = infer_seam_pairs([a])
    assert model.pairs == []
    assert any("seam group 7" in n for n in model.notes)


def test_no_pieces_is_not_an_error():
    assert infer_seam_pairs([]).pairs == []


# ---- seam length equality ------------------------------------------------

def _move(piece, point_index, to):
    return PointMove(piece.index, point_index, piece.outline[point_index], to)


def test_changing_one_side_of_a_seam_is_blocked():
    a = box_piece(0, 200, 1000, [1000.0, 200.0, 1005.0, 210.0], (1, 2), "front")
    b = box_piece(1, 200, 1000, [1000.0, 300.0, 1005.0, 310.0], (1, 2), "back")
    scene = scene_of(a, b)
    model = infer_seam_pairs([a, b])
    # Shorten piece 0's bottom edge (line 0) and leave piece 1's alone.
    plan = EditPlan(intent="test", moves=[_move(a, 1, Pt(180.0, 0.0))])
    vs = check_plan(scene, plan, model)
    mismatches = [v for v in vs if v.kind == "seam_length_mismatch"]
    assert mismatches and mismatches[0].severity == BLOCK
    assert "will not close" in mismatches[0].detail


def test_changing_both_sides_equally_is_allowed():
    a = box_piece(0, 200, 1000, [1000.0, 200.0, 1005.0, 210.0], (1, 2), "front")
    b = box_piece(1, 200, 1000, [1000.0, 300.0, 1005.0, 310.0], (1, 2), "back")
    scene = scene_of(a, b)
    model = infer_seam_pairs([a, b])
    plan = EditPlan(
        intent="test",
        moves=[_move(a, 1, Pt(180.0, 0.0)), _move(b, 1, Pt(180.0, 0.0))],
    )
    assert [v for v in check_plan(scene, plan, model)
            if v.kind == "seam_length_mismatch"] == []


def test_seam_check_tolerates_a_curved_line_measurement_bias():
    """Deltas are compared, not absolutes.

    The two pieces here report wildly different curve lengths for the same
    seam, as a curved line and our chord sum would.  An untouched seam must
    still come out clean.
    """
    a = box_piece(0, 200, 1000, [1000.0, 200.0, 1005.0, 210.0], (1,), "front")
    b = box_piece(1, 200, 1000, [1000.0, 300.0, 1005.0, 310.0], (1,), "back")
    scene = scene_of(a, b)
    model = infer_seam_pairs([a, b])
    plan = EditPlan(intent="noop", moves=[_move(a, 2, Pt(200.0, 1000.0))])
    assert [v for v in check_plan(scene, plan, model)
            if v.kind == "seam_length_mismatch"] == []


# ---- mirrors --------------------------------------------------------------

def test_mirror_detection_is_structural():
    left, right = leg_panel(0), mirrored_leg_panel(1)
    assert looks_mirrored(left, right)
    assert find_mirror_groups([left, right]) == [(0, 1)]


def test_a_piece_is_not_its_own_mirror():
    leg = leg_panel()
    assert not looks_mirrored(leg, leg)


def test_different_shapes_are_not_mirrors():
    a = box_piece(0, 200, 1000, [0, 0, 0, 0], ())
    b = box_piece(1, 300, 1000, [0, 0, 0, 0], ())
    assert not looks_mirrored(a, b)


def test_edge_lengths_wrap_the_ring():
    assert len(edge_lengths(leg_panel().outline)) == 10


# ---- staleness ------------------------------------------------------------

def test_plan_built_against_moved_geometry_is_blocked():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    # Something else edited the piece after the plan was made.
    shifted = leg.with_moves({3: Pt(99.0, 400.0)})
    vs = blocking(check_plan(scene_of(shifted), plan))
    assert any(v.kind == "stale_plan" for v in vs)
    assert "re-read the geometry" in next(
        v.detail for v in vs if v.kind == "stale_plan"
    )


def test_plan_referencing_a_missing_point_is_blocked():
    leg = leg_panel()
    plan = EditPlan(intent="x", moves=[PointMove(0, 50, Pt(0, 0), Pt(1, 1))])
    assert any(v.kind == "bad_reference" for v in blocking(check_plan(scene_of(leg), plan)))


def test_empty_plan_is_a_warning_not_a_crash():
    vs = check_plan(scene_of(leg_panel()), EditPlan(intent="nothing"))
    assert [v.kind for v in vs] == ["empty_plan"]
    assert blocking(vs) == []


# ---- post-apply verification ---------------------------------------------

def test_silent_failure_is_caught_by_remeasuring():
    """CLO setters often return None whether or not they did anything."""
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    before = scene_of(leg)
    after = scene_of(leg)  # CLO ignored the edit entirely
    vs = blocking(verify_applied(before, after, plan))
    assert any(v.kind == "move_not_applied" for v in vs)


def test_a_correctly_applied_edit_verifies_clean():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    before = scene_of(leg)
    after = scene_of(leg.with_moves(plan.moves_for(0)))
    assert blocking(verify_applied(before, after, plan)) == []


def test_partially_applied_edit_is_caught():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    moves = plan.moves_for(0)
    moves.pop(4)  # one point did not take
    after = scene_of(leg.with_moves(moves))
    vs = blocking(verify_applied(scene_of(leg), after, plan))
    assert [v.kind for v in vs] == ["move_not_applied"]
    assert vs[0].piece_index == 0


def test_vanished_piece_is_caught():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    vs = blocking(verify_applied(scene_of(leg), Scene(pieces=[]), plan))
    assert any(v.kind == "piece_vanished" for v in vs)


def test_point_count_change_is_caught():
    leg = leg_panel()
    plan = plan_width_change(leg, -20.0)
    truncated = leg.with_moves({})
    truncated.outline = truncated.outline[:5]
    vs = blocking(verify_applied(scene_of(leg), scene_of(truncated), plan))
    assert any(v.kind == "point_count_changed" for v in vs)


def test_violation_reads_cleanly():
    from clo_mcp.topology import Violation
    v = Violation("seam_length_mismatch", BLOCK, "off by 4 mm", 3)
    assert str(v) == "[block] seam_length_mismatch (piece 3): off by 4 mm"


def test_a_pointed_corner_does_not_count_as_exhausted_width():
    """Every trouser panel has a corner where it measures zero width.

    Testing the resulting width alone flagged that corner on any plan,
    reporting "0.0 mm wide, down from 0.0 mm" and blocking perfectly good
    widening edits on real CLO blocks.
    """
    from clo_mcp.models import Piece
    # A triangle: full width at the base, a point at the top.
    before = Piece(index=0, name="wedge",
                   outline=[Pt(0, 0), Pt(200, 0), Pt(100, 400)], lines=[])
    # Widen it. The apex stays a point; nothing is narrowed anywhere.
    plan = EditPlan(intent="widen", moves=[
        PointMove(0, 0, Pt(0, 0), Pt(-40, 0)),
        PointMove(0, 1, Pt(200, 0), Pt(240, 0)),
    ])

    found = check_plan(scene_of(before), plan)

    assert not [v for v in found if v.kind == "width_exhausted"], (
        "widening a piece must not be blocked by its own pointed corner")


def test_genuinely_exhausted_width_is_still_blocked():
    """The check must still catch the case it exists for."""
    from clo_mcp.models import Piece
    before = Piece(index=0, name="panel",
                   outline=[Pt(0, 0), Pt(200, 0), Pt(200, 400), Pt(0, 400)],
                   lines=[])
    # Pull both sides almost together at the top edge.
    plan = EditPlan(intent="over-narrow", moves=[
        PointMove(0, 2, Pt(200, 400), Pt(101, 400)),
        PointMove(0, 3, Pt(0, 400), Pt(99, 400)),
    ])

    found = check_plan(scene_of(before), plan)

    assert [v for v in found if v.kind == "width_exhausted"], (
        "a panel narrowed to nothing must still be caught")


# ---------------------------------------------------------------------------
# A whole panel reported slightly over
# ---------------------------------------------------------------------------

def _square_scene(offset=(0.0, 0.0), nudge=None):
    from clo_mcp.models import Piece
    pts = [Pt(0, 0), Pt(200, 0), Pt(200, 400), Pt(0, 400)]
    moved = [Pt(-30, 0), Pt(230, 0), Pt(200, 400), Pt(0, 400)]
    plan = EditPlan(intent="widen", moves=[
        PointMove(0, 0, pts[0], moved[0]), PointMove(0, 1, pts[1], moved[1])])
    landed = [Pt(p.x + offset[0], p.y + offset[1]) for p in moved]
    if nudge:
        i, dx = nudge
        landed[i] = Pt(landed[i].x + dx, landed[i].y)
    before = scene_of(Piece(index=0, name="p", outline=pts, lines=[]))
    after = scene_of(Piece(index=0, name="p", outline=landed, lines=[]))
    return before, after, plan


def test_a_uniform_shift_of_the_whole_panel_is_not_a_failed_edit():
    """CLO reports points relative to the piece's bounding box, and the box
    follows curved edges. A correct edit to the trouser back came back with
    every point 1.68mm over, and was reported as not applied."""
    before, after, plan = _square_scene(offset=(1.68, 0.0))

    assert not blocking(verify_applied(before, after, plan))


def test_one_misplaced_point_is_still_caught_inside_a_shifted_panel():
    before, after, plan = _square_scene(offset=(1.68, 0.0), nudge=(1, 25.0))

    found = blocking(verify_applied(before, after, plan))
    assert any(v.kind == "move_not_applied" for v in found)


def test_an_edit_that_did_nothing_is_still_caught():
    before, _, plan = _square_scene()

    assert blocking(verify_applied(before, before, plan))
