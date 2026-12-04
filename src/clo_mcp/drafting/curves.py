"""Curve sampling for drafted outlines.

Pattern curves -- necklines, armscyes, sleeve caps -- are drawn by hand or as
splines. CLO's ``CreatePatternWithPoints`` accepts a per-point curve flag, but
we sample to polylines here instead, for two reasons: the lengths we check
invariants against are measured the same way CLO's outline points will be read
back, and a sampled curve cannot surprise us with a control point CLO
interprets differently.
"""

from __future__ import annotations

from ..geometry import Pt

# Enough segments that a sampled curve's chord length is within a few tenths
# of a millimetre of the true arc, which is below pattern tolerance.
DEFAULT_SAMPLES = 16


def quad_bezier(p0: Pt, c: Pt, p1: Pt, samples: int = DEFAULT_SAMPLES) -> list[Pt]:
    """Sample a quadratic Bezier, endpoints included."""
    if samples < 1:
        raise ValueError("a curve needs at least one segment")
    out = []
    for i in range(samples + 1):
        t = i / samples
        u = 1 - t
        out.append(
            Pt(
                u * u * p0.x + 2 * u * t * c.x + t * t * p1.x,
                u * u * p0.y + 2 * u * t * c.y + t * t * p1.y,
            )
        )
    return out


def cubic_bezier(
    p0: Pt, c1: Pt, c2: Pt, p1: Pt, samples: int = DEFAULT_SAMPLES
) -> list[Pt]:
    """Sample a cubic Bezier, endpoints included."""
    if samples < 1:
        raise ValueError("a curve needs at least one segment")
    out = []
    for i in range(samples + 1):
        t = i / samples
        u = 1 - t
        out.append(
            Pt(
                u**3 * p0.x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t**3 * p1.x,
                u**3 * p0.y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t**3 * p1.y,
            )
        )
    return out


def chain(*runs: list[Pt]) -> list[Pt]:
    """Join sampled runs, dropping the duplicated joint points.

    Each curve includes both endpoints, so a shared corner would otherwise
    appear twice and read as a zero-length edge.
    """
    out: list[Pt] = []
    for run in runs:
        if not run:
            continue
        if out and _same(out[-1], run[0]):
            out.extend(run[1:])
        else:
            out.extend(run)
    return out


def _same(a: Pt, b: Pt, tol: float = 1e-6) -> bool:
    return abs(a.x - b.x) <= tol and abs(a.y - b.y) <= tol
