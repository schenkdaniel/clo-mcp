"""Tests for the parametric blocks.

The claim this module makes is that someone who does not know pattern-making
can get a base that will actually sew together. These tests are that claim:
every seam matches, every outline is sane, and an impossible request is
refused with a reason rather than drafted into something broken.
"""

import math
import sys, os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from clo_mcp.geometry import Pt, polyline_length
from clo_mcp.drafting.measurements import Measurements, SIZE_PRESETS, preset
from clo_mcp.drafting.curves import quad_bezier, cubic_bezier, chain
from clo_mcp.drafting.block import (
    DraftedBlock, DraftedPiece, OutlineBuilder, SeamDeclaration,
)
from clo_mcp.drafting.bodice import BodiceOptions, draft_bodice
from clo_mcp.drafting.sleeve import (
    SleeveOptions, cap_curve, combine, draft_bodice_and_sleeve, draft_sleeve,
    fit_cap_height,
)

ALL_PRESETS = sorted(SIZE_PRESETS)


# ---- measurements --------------------------------------------------------

def test_only_height_and_chest_are_required():
    m = Measurements(height=1760, chest=970).resolved()
    assert all(v is not None for v in vars(m).values() if not isinstance(v, str))
    assert m.validate() == []


def test_derived_figures_land_in_believable_bands():
    """A 970 mm chest should give an armscye near 450 and a shoulder near 445
    across. If the ratios drift, the blocks stop looking like clothes."""
    m = preset("m").resolved()
    assert 370 <= m.neck <= 410
    assert 140 <= m.shoulder <= 165
    assert 220 <= m.scye_depth <= 250
    assert 400 <= m.nape_to_waist <= 460


def test_explicit_measurements_are_not_overwritten():
    m = Measurements(height=1760, chest=970, shoulder=123.0).resolved()
    assert m.shoulder == 123.0


def test_centimetres_are_caught_as_a_unit_mistake():
    problems = Measurements(height=176, chest=97).validate()
    assert any("millimetres" in p for p in problems)


def test_impossible_measurements_are_rejected():
    assert any("scye depth" in p for p in
               Measurements(height=1760, chest=970, scye_depth=900,
                            nape_to_waist=430).validate())
    assert any("across back" in p for p in
               Measurements(height=1760, chest=970, across_back=600).validate())
    assert any("wrist is wider" in p for p in
               Measurements(height=1760, chest=970, bicep=200,
                            wrist=300).validate())
    assert Measurements(height=0, chest=0).validate()


def test_preset_lookup():
    assert preset("M").label == "M"
    assert preset(" l ").chest == 1030
    with pytest.raises(KeyError, match="no preset"):
        preset("enormous")


# ---- curves --------------------------------------------------------------

def test_bezier_hits_its_endpoints():
    a, b = Pt(0, 0), Pt(10, 10)
    q = quad_bezier(a, Pt(10, 0), b, samples=8)
    assert q[0] == a and q[-1] == b and len(q) == 9
    c = cubic_bezier(a, Pt(3, 0), Pt(7, 10), b, samples=4)
    assert c[0] == a and c[-1] == b and len(c) == 5


def test_a_curve_needs_at_least_one_segment():
    with pytest.raises(ValueError, match="at least one segment"):
        quad_bezier(Pt(0, 0), Pt(1, 1), Pt(2, 0), samples=0)


def test_chain_welds_shared_joints():
    first = [Pt(0, 0), Pt(1, 0)]
    second = [Pt(1, 0), Pt(2, 0)]
    assert chain(first, second) == [Pt(0, 0), Pt(1, 0), Pt(2, 0)]
    assert chain([], first) == first


# ---- the outline builder -------------------------------------------------

def test_builder_records_contiguous_edge_spans():
    b = OutlineBuilder()
    b.add("a", [Pt(0, 0), Pt(10, 0)])
    b.add("b", [Pt(10, 0), Pt(10, 10)])
    b.close("c")
    piece = b.finish("test")
    assert piece.outline == [Pt(0, 0), Pt(10, 0), Pt(10, 10)]
    assert piece.edges["a"] == [0, 1]
    assert piece.edges["b"] == [1, 2]
    assert piece.edges["c"] == [2, 0]
    assert math.isclose(piece.edge_length("a"), 10.0)


def test_builder_refuses_a_duplicate_edge_name():
    b = OutlineBuilder()
    b.add("a", [Pt(0, 0), Pt(1, 0)])
    with pytest.raises(ValueError, match="added twice"):
        b.add("a", [Pt(1, 0), Pt(2, 0)])


def test_builder_drops_a_closing_duplicate_point():
    """A run that lands back on the start must not leave a zero-length edge."""
    b = OutlineBuilder()
    b.add("a", [Pt(0, 0), Pt(10, 0)])
    b.add("b", [Pt(10, 0), Pt(10, 10)])
    b.add("c", [Pt(10, 10), Pt(0, 0)])
    b.close("d")
    piece = b.finish("t")
    assert len(piece.outline) == 3
    assert all(
        polyline_length(piece.edge_points(e)) > 0.5 for e in ("a", "b", "c")
    )


def test_unknown_edge_name_lists_what_exists():
    piece = DraftedPiece("p", [Pt(0, 0), Pt(1, 0), Pt(1, 1)], {"hem": [0, 1]})
    with pytest.raises(KeyError, match="hem"):
        piece.edge_length("sleeve")


def test_clo_point_format():
    piece = DraftedPiece("p", [Pt(1.5, 2.5), Pt(3, 4), Pt(0, 9)])
    assert piece.to_clo_points() == [[1.5, 2.5, 0], [3, 4, 0], [0, 9, 0]]


# ---- block validation ----------------------------------------------------

def test_validation_catches_a_seam_that_will_not_close():
    short = DraftedPiece("a", [Pt(0, 0), Pt(100, 0), Pt(100, 50)],
                         {"edge": [0, 1]})
    long = DraftedPiece("b", [Pt(0, 0), Pt(140, 0), Pt(140, 50)],
                        {"edge": [0, 1]})
    blk = DraftedBlock("t", {"a": short, "b": long}, [
        SeamDeclaration("joint", [("a", "edge")], [("b", "edge")])
    ])
    problems = blk.validate()
    assert any("will not close" in p and "-40" in p for p in problems)


def test_validation_accepts_a_seam_inside_its_ease():
    a = DraftedPiece("a", [Pt(0, 0), Pt(110, 0), Pt(110, 50)], {"e": [0, 1]})
    b = DraftedPiece("b", [Pt(0, 0), Pt(100, 0), Pt(100, 50)], {"e": [0, 1]})
    blk = DraftedBlock("t", {"a": a, "b": b}, [
        SeamDeclaration("j", [("a", "e")], [("b", "e")], ease_mm=10.0)
    ])
    assert blk.validate() == []


def test_validation_catches_a_crossed_outline():
    bowtie = DraftedPiece("x", [Pt(0, 0), Pt(10, 10), Pt(10, 0), Pt(0, 10)])
    assert any("crosses itself" in p
               for p in DraftedBlock("t", {"x": bowtie}).validate())


def test_validation_catches_a_seam_naming_a_missing_piece():
    blk = DraftedBlock("t", {}, [SeamDeclaration("j", [("nope", "e")], [])])
    assert any("no piece" in p for p in blk.validate())


# ---- the bodice ----------------------------------------------------------

@pytest.mark.parametrize("size", ALL_PRESETS)
def test_every_preset_drafts_a_clean_bodice(size):
    assert draft_bodice(preset(size)).validate() == []


def test_front_and_back_shoulders_match_despite_different_slopes():
    """The shoulder is a straight run of its measured length, so deriving the
    horizontal reach from the drop keeps both sides equal even though the
    front slopes more."""
    blk = draft_bodice(preset("m"), BodiceOptions(
        back_shoulder_drop_mm=30, front_shoulder_drop_mm=60))
    front = blk.piece("bodice_front").edge_length("shoulder")
    back = blk.piece("bodice_back").edge_length("shoulder")
    assert math.isclose(front, back, abs_tol=1e-6)
    assert blk.validate() == []


def test_side_seams_match():
    blk = draft_bodice(preset("l"))
    assert math.isclose(blk.piece("bodice_front").edge_length("side"),
                        blk.piece("bodice_back").edge_length("side"),
                        abs_tol=1e-6)


def test_ease_lands_in_the_garment_width():
    tight = draft_bodice(preset("m"), BodiceOptions(ease_mm=0))
    loose = draft_bodice(preset("m"), BodiceOptions(ease_mm=400))
    # Each piece is a quarter of the circumference, so 400 of ease is 100 wide.
    assert math.isclose(
        loose.meta["quarter_chest_mm"] - tight.meta["quarter_chest_mm"],
        100.0, abs_tol=0.1)


def test_front_neck_is_deeper_than_the_back():
    blk = draft_bodice(preset("m"))
    assert (blk.piece("bodice_front").edge_length("neck")
            > blk.piece("bodice_back").edge_length("neck"))


def test_lowering_the_armhole_lengthens_the_armscye():
    plain = draft_bodice(preset("m"))
    dropped = draft_bodice(preset("m"), BodiceOptions(scye_lower_mm=80))
    assert dropped.meta["armscye_total_mm"] > plain.meta["armscye_total_mm"]
    assert dropped.validate() == []


def test_bodice_refuses_an_armhole_below_the_hem():
    with pytest.raises(ValueError, match="at or below the hem"):
        draft_bodice(preset("m"), BodiceOptions(length_mm=200))


def test_bodice_refuses_a_shoulder_drop_longer_than_the_shoulder():
    with pytest.raises(ValueError, match="cannot fall by"):
        draft_bodice(preset("m"), BodiceOptions(back_shoulder_drop_mm=400))


def test_bodice_refuses_bad_measurements_with_the_reasons():
    with pytest.raises(ValueError, match="will not draft"):
        draft_bodice(Measurements(height=176, chest=97))


# ---- the sleeve ----------------------------------------------------------

def test_cap_length_rises_with_cap_height():
    """What makes the bisection valid."""
    lengths = [polyline_length(cap_curve(380, h, 0.0, SleeveOptions()))
               for h in (20, 60, 100, 160, 220)]
    assert lengths == sorted(lengths)


@pytest.mark.parametrize("size", ALL_PRESETS)
@pytest.mark.parametrize("cap_ease", [0.0, 12.0, 25.0])
def test_cap_fits_the_armscye_for_every_preset_and_ease(size, cap_ease):
    blk = draft_bodice_and_sleeve(
        preset(size), None, SleeveOptions(cap_ease_mm=cap_ease))
    assert blk.validate() == []
    assert abs(blk.meta["sleeve"]["cap_fit_error_mm"]) <= 0.1


def test_fit_cap_height_hits_its_target():
    h, achieved = fit_cap_height(380.0, 450.0, SleeveOptions())
    assert abs(achieved - 450.0) <= 0.05
    assert 0 < h < 380.0


def test_an_unreachable_cap_says_which_way_to_go():
    with pytest.raises(ValueError, match="widen the sleeve"):
        fit_cap_height(100.0, 900.0, SleeveOptions())
    with pytest.raises(ValueError, match="scye_lower_mm"):
        fit_cap_height(600.0, 200.0, SleeveOptions())


def test_sleeve_refuses_a_wrist_wider_than_the_bicep():
    with pytest.raises(ValueError, match="wider than the bicep"):
        draft_sleeve(preset("m"), 450.0,
                     SleeveOptions(wrist_ease_mm=400, bicep_ease_mm=0))


def test_sleeve_refuses_to_be_shorter_than_its_own_cap():
    with pytest.raises(ValueError, match="Lengthen the sleeve"):
        draft_sleeve(preset("m"), 450.0, SleeveOptions(length_mm=80))


def test_sleeve_underarm_seams_match_each_other():
    blk = draft_sleeve(preset("m"), 450.0)
    s = blk.piece("sleeve")
    assert math.isclose(s.edge_length("side_front"),
                        s.edge_length("side_back"), abs_tol=1e-6)


# ---- combined ------------------------------------------------------------

def test_the_armscye_seam_pairs_one_cap_against_two_armscyes():
    blk = draft_bodice_and_sleeve(preset("m"))
    seam = next(s for s in blk.seams if s.name == "armscye")
    assert seam.a == [("sleeve", "cap")]
    assert sorted(seam.b) == [("bodice_back", "armscye"),
                              ("bodice_front", "armscye")]
    a_len, b_len = blk.seam_lengths(seam)
    assert math.isclose(a_len, b_len + seam.ease_mm, abs_tol=0.1)


def test_combine_refuses_clashing_piece_names():
    blk = draft_bodice(preset("m"))
    with pytest.raises(ValueError, match="both blocks define"):
        combine(blk, blk, 0.0)


def test_an_oversized_tee_drafts_cleanly():
    """The thing actually asked for: 300 mm of ease, dropped shoulder, wide
    shallow-capped sleeve."""
    blk = draft_bodice_and_sleeve(
        preset("m"),
        BodiceOptions(ease_mm=300, shoulder_extra_mm=70, scye_lower_mm=80,
                      back_shoulder_drop_mm=55, front_shoulder_drop_mm=60,
                      length_mm=700, front_neck_extra_mm=25),
        SleeveOptions(cap_ease_mm=0.0, bicep_ease_mm=140, wrist_ease_mm=90,
                      length_mm=300),
    )
    assert blk.validate() == []
    assert math.isclose(blk.meta["quarter_chest_mm"] * 4, 1270, abs_tol=1)
    assert blk.piece("bodice_front").bounds()[3] >= 700


def test_a_wide_sleeve_on_a_high_armhole_is_refused_with_the_remedy():
    """A real drafting mistake, caught before anything reaches CLO.

    Extending the shoulder and steepening its slope both shrink the armhole,
    so a wide sleeve stops fitting it. The refusal names the knob that fixes
    it, and the next assertion is that the knob really does.
    """
    too_high = BodiceOptions(ease_mm=300, shoulder_extra_mm=70,
                             back_shoulder_drop_mm=70,
                             front_shoulder_drop_mm=75, length_mm=680)
    wide = SleeveOptions(bicep_ease_mm=140, cap_ease_mm=0.0, length_mm=300)
    with pytest.raises(ValueError, match="scye_lower_mm"):
        draft_bodice_and_sleeve(preset("m"), too_high, wide)

    lowered = BodiceOptions(**{**vars(too_high), "scye_lower_mm": 80})
    fixed = draft_bodice_and_sleeve(preset("m"), lowered, wide)
    assert fixed.validate() == []


def test_a_dropped_shoulder_gives_a_shallow_cap():
    """Sanity check on the physics rather than on a hand-computed number: a
    wide sleeve set into a long armhole needs almost no cap height, which is
    exactly what a dropped-shoulder tee looks like."""
    blk = draft_bodice_and_sleeve(
        preset("m"),
        BodiceOptions(ease_mm=300, shoulder_extra_mm=70),
        SleeveOptions(bicep_ease_mm=140, cap_ease_mm=0.0),
    )
    assert blk.validate() == []
    cap_h = blk.meta["sleeve"]["cap_height_mm"]
    assert cap_h < 60, f"a dropped shoulder should barely have a cap, got {cap_h}"
    # And a close-fitting sleeve on the same body needs a tall one.
    fitted = draft_bodice_and_sleeve(preset("m"))
    assert fitted.meta["sleeve"]["cap_height_mm"] > cap_h * 2


def test_summary_reports_every_seam_as_matching():
    s = draft_bodice_and_sleeve(preset("m")).summary()
    assert len(s["seams"]) == 4
    assert all(seam["matches"] for seam in s["seams"])
    assert set(s["pieces"]) == {"bodice_front", "bodice_back", "sleeve"}
