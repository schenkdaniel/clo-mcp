"""Regression tests against geometry read out of a real CLO.

Every other fixture in this suite is synthetic, and synthetic fixtures
share a coordinate frame between a piece's outline and its lines because
whoever wrote them put both in the same one. Real CLO does not: its
GetPatternLineInfo and GetPatternOutlinePoints agree exactly on x and
mirror each other on y. Snapping line endpoints to the nearest outline
vertex therefore matched on x alone and produced zero-length spans and
spans belonging to other lines entirely -- and no amount of synthetic
testing would have shown it.

So this file holds real coordinates, and will keep holding them.
"""

import json
import math
import sys, os
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from clo_mcp.geometry import Pt
from clo_mcp.models import build_piece

DATA = Path(__file__).parent / "data" / "clo_2026_2_trouser_front.json"


@pytest.fixture(scope="module")
def raw():
    return json.loads(DATA.read_text())


@pytest.fixture
def piece(raw):
    return build_piece(
        index=0,
        outline_raw=raw["outline"],
        line_info_raw={"lineCount": len(raw["lines"]), "lines": raw["lines"]},
        name="Pattern_903619",
        seam_groups=[0, 2, 4, 6, 8, 19, 21],
        on_body={"name": "Pattern_903619", "semantic_label": "pants_front_left",
                 "body_region": "leg_front", "arrangement": ""},
    )


def test_the_fixture_is_the_shape_clo_returned(piece):
    assert len(piece.outline) == 16
    assert len(piece.lines) == 16
    assert piece.semantic_label == "pants_front_left"


def test_the_y_axes_really_are_mirrored(piece, raw):
    """The bug's root cause, pinned so nobody 'simplifies' the fix away."""
    flip = piece.y_flip_constant()
    assert flip is not None, "this piece's axes differ and must be detected"
    assert math.isclose(flip, raw["y_flip_constant"], abs_tol=0.5)
    # x needs no correction at all.
    for i, line in enumerate(piece.lines):
        assert math.isclose(line.start.x, piece.outline[i].x, abs_tol=0.01)


def test_lines_correspond_to_outline_points_one_for_one(piece):
    assert piece.line_index_offset() == 0
    for i in range(16):
        assert piece.line_point_span(i) == [i, (i + 1) % 16]


def test_no_line_measures_zero_any_more(piece):
    """The clearest symptom of the old bug: both endpoints of a line snapped
    to the same outline vertex, so six of sixteen lines measured nothing."""
    for line in piece.lines:
        assert piece.line_length_now(line.index) > 0, (
            f"line {line.index} measured zero")


def test_a_chord_is_never_longer_than_the_arc_clo_reports(piece):
    """The sanity property of the mapping. A chord between two outline
    points cannot exceed the curved length CLO reports for that line; if it
    does, the span is walking points that do not belong to the line."""
    for line in piece.lines:
        measured = piece.line_length_now(line.index)
        assert measured <= line.length + 0.05, (
            f"line {line.index}: chord {measured:.2f} exceeds CLO's arc "
            f"{line.length:.2f}, so the span is wrong"
        )


def test_straight_lines_match_clo_exactly_and_curves_fall_short(piece):
    """GetPatternOutlinePoints gives the corner points, not a curve's
    interior, so a chord across a curved line is shorter than its arc. Here
    fifteen of sixteen lines agree with CLO to a third of a millimetre, and
    the one diagonal -- the crotch curve -- is 7.5mm short of its arc.

    This is the whole reason seam checks compare how much a length *changed*
    rather than the length itself: the gap is a property of the line, so it
    cancels out of a difference.
    """
    gaps = {ln.index: ln.length - piece.line_length_now(ln.index)
            for ln in piece.lines}
    close = [i for i, g in gaps.items() if abs(g) <= 0.35]
    assert len(close) == 15, f"expected 15 near-exact lines, got {sorted(close)}"

    curved = gaps[7]
    assert 7.0 < curved < 8.0, f"the crotch curve's gap moved: {curved:.2f}"
    assert piece.lines[7].orientation == "diagonal"


def test_every_line_measures_nearest_to_its_own_reported_length(piece):
    """The old failure was a permutation: line 15 measured 67.14, which was
    line 2's length, while line 2 measured something else again.

    Checking that no measurement equals another line's length would be
    wrong here -- four segments along the waist are all genuinely 9.525mm.
    What has to hold is that each line's own reported length is the best
    match for what it measures.
    """
    for line in piece.lines:
        measured = piece.line_length_now(line.index)
        own = abs(measured - line.length)
        better = [
            other.index for other in piece.lines
            if other.index != line.index
            and abs(measured - other.length) < own - 0.001
        ]
        assert not better, (
            f"line {line.index} measured {measured:.2f}, closer to line(s) "
            f"{better} than to its own {line.length:.2f} -- the mapping has "
            "slipped again"
        )


def test_the_longest_line_is_the_outseam_not_the_whole_ring(piece):
    """Before the fix one line measured 985mm, more than the piece is tall,
    because the span walked most of the way round the outline."""
    longest = max(piece.lines, key=lambda l: l.length)
    assert longest.index == 1 and longest.location == "right"
    assert piece.line_length_now(1) < 720


def test_the_mapping_survives_an_edit(piece):
    """with_moves carries the correspondence over; recomputing it against
    moved geometry would be both wasteful and wrong."""
    moved = piece.with_moves({1: Pt(piece.outline[1].x - 10.0,
                                    piece.outline[1].y)})
    assert moved.line_index_offset() == 0
    assert moved.line_point_span(1) == [1, 2]
    # Line 1 runs from the moved point, so it should have changed length.
    assert not math.isclose(moved.line_length_now(1),
                            piece.line_length_now(1), abs_tol=0.01)


def test_a_rotated_line_list_is_still_matched():
    """Nothing promises line 0 starts at outline point 0 forever."""
    raw = json.loads(DATA.read_text())
    lines = raw["lines"][3:] + raw["lines"][:3]
    for position, line in enumerate(lines):
        line["lineIndex"] = position
    piece = build_piece(index=0, outline_raw=raw["outline"],
                        line_info_raw={"lines": lines})
    assert piece.line_index_offset() == 3
    assert piece.line_point_span(0) == [3, 4]


def test_a_piece_whose_lines_do_not_correspond_falls_back(raw):
    """Drop a line and the one-for-one mapping no longer holds; the frames
    still have to be reconciled before snapping."""
    piece = build_piece(index=0, outline_raw=raw["outline"],
                        line_info_raw={"lines": raw["lines"][:10]})
    assert piece.line_index_offset() is None
    assert piece.y_flip_constant() is not None
    span = piece.line_point_span(1)
    assert span == [1, 2], f"fallback should still find line 1, got {span}"


# ---------------------------------------------------------------------------
# Which lines are sewn to which, on a real garment
#
# CLO says which seam groups a piece belongs to and nothing about which
# lines carry them, so the pairing is inferred. Matching single lines by
# length paired a 94.31mm crotch segment on the front with a 94.78mm hem
# segment on the back and blocked a valid edit -- while missing the real
# seams entirely, because the outseam is two lines on the front and three
# on the back and no single line of one matches a single line of the other.
# ---------------------------------------------------------------------------

def _jeans():
    import json, os
    from clo_mcp.geometry import Pt
    from clo_mcp.models import Line, Piece
    here = os.path.dirname(__file__)
    raw = json.load(open(os.path.join(here, "data", "jeans_2026_2_seams.json")))
    pieces = [
        Piece(index=int(i), name=d["label"], semantic_label=d["label"],
              seam_groups=list(d["groups"]),
              outline=[Pt(x, y) for x, y in d["outline"]],
              lines=[Line(index=k, length=float(v)) for k, v in enumerate(d["lines"])])
        for i, d in sorted(raw["pieces"].items(), key=lambda kv: int(kv[0]))
    ]
    return pieces, raw["truth"]


def _front_back_pairs():
    from clo_mcp.topology import infer_seam_pairs
    pieces, truth = _jeans()
    model = infer_seam_pairs(pieces)
    return [p for p in model.pairs if (p.piece_a, p.piece_b) == (0, 2)], truth


def test_front_and_back_are_joined_by_exactly_two_seams():
    pairs, _ = _front_back_pairs()
    assert len(pairs) == 2, "two shared seam groups means two sewings, not more"


def test_the_outseam_is_found_as_two_lines_against_three():
    pairs, truth = _front_back_pairs()
    runs = {(tuple(sorted(p.run_a)), tuple(sorted(p.run_b))) for p in pairs}
    assert (tuple(truth["outseam"]["front"]), tuple(truth["outseam"]["back"])) in runs


def test_the_inseam_is_found_despite_being_eased():
    """The front inseam is about 3% longer than the back one, on purpose."""
    pairs, truth = _front_back_pairs()
    runs = {(tuple(sorted(p.run_a)), tuple(sorted(p.run_b))) for p in pairs}
    assert (tuple(truth["inseam"]["front"]), tuple(truth["inseam"]["back"])) in runs


def test_the_crotch_curve_is_not_paired_with_a_hem_segment():
    pairs, _ = _front_back_pairs()
    assert not any(7 in p.run_a and 14 in p.run_b for p in pairs)


def test_only_the_exact_seam_is_trusted_enough_to_block():
    pairs, truth = _front_back_pairs()
    by_front = {tuple(sorted(p.run_a)): p for p in pairs}
    assert by_front[tuple(truth["outseam"]["front"])].confidence == "unique"
    assert by_front[tuple(truth["inseam"]["front"])].confidence == "ambiguous", (
        "an eased seam is a guess and must only ever warn")


def test_the_waistband_is_reported_unchecked_rather_than_guessed():
    """The band is sewn in partial stretches along one long edge, which
    length matching cannot see. Its 63.5mm end happens to match a 63.72mm
    waist segment; reporting that as a seam would be noise."""
    from clo_mcp.topology import infer_seam_pairs
    pieces, _ = _jeans()
    model = infer_seam_pairs(pieces)

    assert not [p for p in model.pairs if 4 in (p.piece_a, p.piece_b)]
    assert any("not checked" in n and "4" in n for n in model.notes)


def test_mirror_twins_are_never_presented_as_known():
    """Left and right panels have identical lines, so any edge matches any
    other and the choice between them is arbitrary."""
    from clo_mcp.topology import infer_seam_pairs
    pieces, _ = _jeans()
    twins = [p for p in infer_seam_pairs(pieces).pairs
             if (p.piece_a, p.piece_b) in ((0, 1), (2, 3))]

    assert twins
    assert all(p.confidence == "ambiguous" for p in twins)


def test_edges_break_at_corners_and_nowhere_else():
    from clo_mcp.topology import _edges
    pieces, _ = _jeans()
    front, back = pieces[0], pieces[2]

    assert [[l.index for l in e] for e in _edges(front, front.lines)] == [
        [0, 1], [2, 3, 4], [5, 6], [7, 8], [9, 10, 11, 12, 13, 14, 15]]
    assert [[l.index for l in e] for e in _edges(back, back.lines)] == [
        [0, 1, 2], [3, 4, 5, 6, 7, 8, 9], [10, 11], [12, 13], [14, 15, 16]]
