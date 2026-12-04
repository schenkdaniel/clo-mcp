"""Planar geometry for CLO pattern pieces.

All coordinates are millimetres in the pattern piece's own frame, y up,
matching CLO's ``CloApiPoint``.  Nothing in this module imports CLO, so it
runs and is tested outside the application.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

# Pattern work is done in millimetres.  A tenth of a millimetre is far below
# what a cutting table can hold, so it is a safe floor for "the same point".
EPS = 1e-4


@dataclass(frozen=True)
class Pt:
    x: float
    y: float

    def __add__(self, other: "Pt") -> "Pt":
        return Pt(self.x + other.x, self.y + other.y)

    def __sub__(self, other: "Pt") -> "Pt":
        return Pt(self.x - other.x, self.y - other.y)

    def __mul__(self, k: float) -> "Pt":
        return Pt(self.x * k, self.y * k)

    __rmul__ = __mul__

    def norm(self) -> float:
        return math.hypot(self.x, self.y)

    def unit(self) -> "Pt":
        n = self.norm()
        if n < EPS:
            return Pt(0.0, 0.0)
        return Pt(self.x / n, self.y / n)

    def as_tuple(self) -> tuple[float, float]:
        return (self.x, self.y)


def to_points(raw: Iterable[Sequence[float]]) -> list[Pt]:
    """Accept CLO's ``list[list[float]]`` shape, tolerating a third element.

    ``GetPatternOutlinePoints`` returns rows of floats.  Some CLO calls carry a
    curve-type flag in a third slot; we keep only x and y.
    """
    out: list[Pt] = []
    for row in raw:
        vals = list(row)
        if len(vals) < 2:
            raise ValueError(f"point needs at least x and y, got {vals!r}")
        out.append(Pt(float(vals[0]), float(vals[1])))
    return out


def dot(a: Pt, b: Pt) -> float:
    return a.x * b.x + a.y * b.y


def cross(a: Pt, b: Pt) -> float:
    return a.x * b.y - a.y * b.x


def dist(a: Pt, b: Pt) -> float:
    return (a - b).norm()


def polyline_length(pts: Sequence[Pt]) -> float:
    """Length of an open chain of points."""
    return sum(dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def perimeter(poly: Sequence[Pt]) -> float:
    """Length of a closed ring."""
    if len(poly) < 2:
        return 0.0
    return polyline_length(poly) + dist(poly[-1], poly[0])


def signed_area(poly: Sequence[Pt]) -> float:
    """Shoelace area.  Positive when the ring winds counter-clockwise."""
    if len(poly) < 3:
        return 0.0
    total = 0.0
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        total += cross(a, b)
    return total / 2.0


def is_ccw(poly: Sequence[Pt]) -> bool:
    return signed_area(poly) > 0.0


def bbox(poly: Sequence[Pt]) -> tuple[float, float, float, float]:
    """(min_x, min_y, max_x, max_y)."""
    if not poly:
        raise ValueError("bbox of an empty ring")
    xs = [p.x for p in poly]
    ys = [p.y for p in poly]
    return (min(xs), min(ys), max(xs), max(ys))


def width_at(poly: Sequence[Pt], y: float) -> float | None:
    """Horizontal extent of the ring at height ``y``.

    This is how a flat piece's contribution to a body circumference is read:
    the span between the leftmost and rightmost crossings of the scanline.
    Returns None when the scanline misses the piece.
    """
    xs: list[float] = []
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        lo, hi = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
        if y < lo - EPS or y > hi + EPS:
            continue
        if abs(b.y - a.y) < EPS:
            # Horizontal edge sitting on the scanline: both ends count.
            xs.extend([a.x, b.x])
            continue
        t = (y - a.y) / (b.y - a.y)
        if -EPS <= t <= 1 + EPS:
            xs.append(a.x + t * (b.x - a.x))
    if not xs:
        return None
    return max(xs) - min(xs)


def _orient(a: Pt, b: Pt, c: Pt) -> float:
    return cross(b - a, c - a)


def _on_segment(a: Pt, b: Pt, p: Pt) -> bool:
    """True when p lies within the bounding box of segment ab (assumes collinear)."""
    return (
        min(a.x, b.x) - EPS <= p.x <= max(a.x, b.x) + EPS
        and min(a.y, b.y) - EPS <= p.y <= max(a.y, b.y) + EPS
    )


def segments_cross(a: Pt, b: Pt, c: Pt, d: Pt) -> bool:
    """True when segment ab and segment cd share a point.

    Collinear overlap counts: in a pattern outline it means the ring has
    doubled back on itself, which is just as broken as a clean crossing.
    """
    d1 = _orient(c, d, a)
    d2 = _orient(c, d, b)
    d3 = _orient(a, b, c)
    d4 = _orient(a, b, d)

    if ((d1 > EPS and d2 < -EPS) or (d1 < -EPS and d2 > EPS)) and (
        (d3 > EPS and d4 < -EPS) or (d3 < -EPS and d4 > EPS)
    ):
        return True

    # Collinear / touching cases.
    if abs(d1) <= EPS and _on_segment(c, d, a):
        return True
    if abs(d2) <= EPS and _on_segment(c, d, b):
        return True
    if abs(d3) <= EPS and _on_segment(a, b, c):
        return True
    if abs(d4) <= EPS and _on_segment(a, b, d):
        return True
    return False


def self_intersections(poly: Sequence[Pt]) -> list[tuple[int, int]]:
    """Indices of edge pairs that cross.

    Edge i runs from poly[i] to poly[i+1] (wrapping).  Edges that share a
    vertex are skipped, since they always touch by construction.  Pattern
    pieces run to a few hundred points, so the quadratic sweep is fine.
    """
    n = len(poly)
    if n < 4:
        return []
    hits: list[tuple[int, int]] = []
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        for j in range(i + 1, n):
            # Adjacent edges, and the wrap-around pair, share a vertex.
            if j == i or j == (i + 1) % n or (j + 1) % n == i:
                continue
            c, d = poly[j], poly[(j + 1) % n]
            if segments_cross(a, b, c, d):
                hits.append((i, j))
    return hits


def vertex_normal(poly: Sequence[Pt], i: int, outward: bool = True) -> Pt:
    """Unit normal at vertex ``i``, averaged from its two incident edges.

    Pointing outward means away from the ring's interior, whichever way the
    ring happens to wind -- CLO does not promise an orientation, so we read it
    off the signed area rather than assuming.
    """
    n = len(poly)
    if n < 3:
        raise ValueError("normal needs at least a triangle")
    prev_pt = poly[(i - 1) % n]
    here = poly[i]
    next_pt = poly[(i + 1) % n]

    e_in = (here - prev_pt).unit()
    e_out = (next_pt - here).unit()

    # Left normal of a CCW ring points inward; flip per winding.
    def left_normal(e: Pt) -> Pt:
        return Pt(-e.y, e.x)

    nrm = (left_normal(e_in) + left_normal(e_out)).unit()
    if nrm.norm() < EPS:
        # Degenerate spike: fall back to one edge.
        nrm = left_normal(e_out)

    interior_is_left = is_ccw(poly)
    pointing_outward = not interior_is_left
    if outward != pointing_outward:
        nrm = nrm * -1.0
    return nrm
