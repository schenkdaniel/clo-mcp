import math
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from clo_mcp.geometry import (
    Pt, to_points, polyline_length, perimeter, signed_area, is_ccw, bbox,
    width_at, segments_cross, self_intersections, vertex_normal, dist,
)

SQ_CCW = [Pt(0, 0), Pt(10, 0), Pt(10, 10), Pt(0, 10)]
SQ_CW = list(reversed(SQ_CCW))


def test_to_points_tolerates_curve_flag():
    pts = to_points([[0.0, -300.0, 0], [0.0, -200.0, 3]])
    assert pts == [Pt(0.0, -300.0), Pt(0.0, -200.0)]


def test_lengths_and_area():
    assert math.isclose(polyline_length(SQ_CCW), 30.0)
    assert math.isclose(perimeter(SQ_CCW), 40.0)
    assert math.isclose(signed_area(SQ_CCW), 100.0)
    assert math.isclose(signed_area(SQ_CW), -100.0)
    assert is_ccw(SQ_CCW) and not is_ccw(SQ_CW)
    assert bbox(SQ_CCW) == (0, 0, 10, 10)


def test_width_at_scanline():
    assert math.isclose(width_at(SQ_CCW, 5.0), 10.0)
    # A taper: wide at the bottom, narrow at the top.
    trap = [Pt(0, 0), Pt(20, 0), Pt(15, 10), Pt(5, 10)]
    assert math.isclose(width_at(trap, 0.0), 20.0)
    assert math.isclose(width_at(trap, 10.0), 10.0)
    assert math.isclose(width_at(trap, 5.0), 15.0)
    assert width_at(trap, 99.0) is None


def test_segments_cross():
    assert segments_cross(Pt(0, 0), Pt(10, 10), Pt(0, 10), Pt(10, 0))
    assert not segments_cross(Pt(0, 0), Pt(1, 0), Pt(0, 5), Pt(1, 5))
    # Collinear overlap counts as a crossing.
    assert segments_cross(Pt(0, 0), Pt(10, 0), Pt(5, 0), Pt(15, 0))


def test_clean_ring_has_no_self_intersections():
    assert self_intersections(SQ_CCW) == []
    assert self_intersections(SQ_CW) == []


def test_bowtie_is_detected():
    bowtie = [Pt(0, 0), Pt(10, 10), Pt(10, 0), Pt(0, 10)]
    assert self_intersections(bowtie) != []


def test_outward_normal_points_away_from_interior():
    # Mid-edge vertex on the right wall of the square.
    ring = [Pt(0, 0), Pt(10, 0), Pt(10, 5), Pt(10, 10), Pt(0, 10)]
    n = vertex_normal(ring, 2, outward=True)
    assert n.x > 0.9 and abs(n.y) < 0.1
    n_in = vertex_normal(ring, 2, outward=False)
    assert n_in.x < -0.9

    # Same geometry wound the other way must give the same outward direction.
    rev = list(reversed(ring))
    i = rev.index(Pt(10, 5))
    n_rev = vertex_normal(rev, i, outward=True)
    assert n_rev.x > 0.9, f"winding changed the outward normal: {n_rev}"


def test_corner_normal_bisects():
    n = vertex_normal(SQ_CCW, 0, outward=True)
    assert n.x < 0 and n.y < 0
    assert math.isclose(n.norm(), 1.0, abs_tol=1e-9)
