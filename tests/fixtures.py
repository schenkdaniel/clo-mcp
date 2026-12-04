"""Synthetic pattern pieces for the offline tests.

``leg_panel`` is shaped like a real trouser front: a tall panel, widest around
the crotch, tapering to the hem, with four named lines standing in for the
outseam, hem, inseam and waist.
"""

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from clo_mcp.geometry import Pt, polyline_length
from clo_mcp.models import Line, Piece, Scene

#            x     y
LEG_POINTS = [
    (20, 1000),   # 0 waist, outseam side
    (10, 800),    # 1 hip
    (0, 700),     # 2 crotch level
    (30, 400),    # 3 knee
    (50, 0),      # 4 hem, outseam side
    (250, 0),     # 5 hem, inseam side
    (270, 400),   # 6 knee
    (300, 700),   # 7 crotch level
    (310, 800),   # 8 hip
    (300, 1000),  # 9 waist, inseam side
]

OUTSEAM, HEM, INSEAM, WAIST = 0, 1, 2, 3
_SPANS = {
    OUTSEAM: [0, 1, 2, 3, 4],
    HEM: [4, 5],
    INSEAM: [5, 6, 7, 8, 9],
    WAIST: [9, 0],
}


def line_from_span(outline, idxs, index, location=""):
    pts = [outline[i] for i in idxs]
    return Line(
        index=index,
        length=polyline_length(pts),
        start=pts[0],
        end=pts[-1],
        mid=pts[len(pts) // 2],
        location=location,
    )


def leg_panel(index: int = 0, name: str = "Front_Leg_L", seam_groups=(1, 2, 3)) -> Piece:
    outline = [Pt(float(x), float(y)) for x, y in LEG_POINTS]
    names = {OUTSEAM: "outseam", HEM: "hem", INSEAM: "inseam", WAIST: "waist"}
    lines = [line_from_span(outline, _SPANS[k], k, names[k]) for k in sorted(_SPANS)]
    return Piece(
        index=index,
        name=name,
        outline=outline,
        lines=lines,
        seam_groups=list(seam_groups),
        semantic_label="trouser_front",
        body_region="lowerBody",
    )


def mirrored_leg_panel(index: int = 1, name: str = "Front_Leg_R") -> Piece:
    """The same panel reflected in x, as CLO's Symmetry would produce."""
    base = leg_panel(index=index, name=name)
    axis = 330.0
    outline = [Pt(axis - p.x, p.y) for p in base.outline]
    names = {OUTSEAM: "outseam", HEM: "hem", INSEAM: "inseam", WAIST: "waist"}
    lines = [line_from_span(outline, _SPANS[k], k, names[k]) for k in sorted(_SPANS)]
    return Piece(
        index=index,
        name=name,
        outline=outline,
        lines=lines,
        seam_groups=list(base.seam_groups),
        semantic_label="trouser_front",
        body_region="lowerBody",
    )


def box_piece(index, width, height, line_lengths, seam_groups, name=""):
    """A rectangle whose reported line lengths we set by hand.

    Used for seam-pairing tests, where what matters is the lengths CLO reports
    rather than the shape.
    """
    outline = [Pt(0, 0), Pt(width, 0), Pt(width, height), Pt(0, height)]
    lines = [
        Line(index=i, length=float(L), start=outline[i], end=outline[(i + 1) % 4])
        for i, L in enumerate(line_lengths)
    ]
    return Piece(
        index=index,
        name=name or f"box{index}",
        outline=outline,
        lines=lines,
        seam_groups=list(seam_groups),
    )


def scene_of(*pieces) -> Scene:
    return Scene(pieces=list(pieces), clo_version="test")
