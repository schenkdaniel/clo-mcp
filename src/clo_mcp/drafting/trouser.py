"""The trouser block: front and back leg panels.

Frame: x = 0 at the crotch point, increasing toward the side seam; y = 0 at
the hem, increasing upward to the waist. Millimetres.

Two decisions worth stating, because they are what keep the block honest.

The panels share the same side profile, so the side seam matches exactly by
construction.

The inseam cannot match by construction: the back crotch point sits further
in than the front's, so the back inseam naturally runs a different length,
and the wider the leg the worse it gets.

Real drafting fixes this where it comes from -- the back crotch sits *lower*
than the front -- so that is the handle used here. The back crotch drop is
fitted by bisection until the back inseam matches the front's plus whatever
ease is asked for. Dropping the crotch lengthens the inseam monotonically,
which is what makes a bisection valid, and it is a real drafting move rather
than a distortion of the curve.

Real tailored trousers put more width in the back than the front, and
``back_hip_extra_mm`` allows it. A modest amount is absorbed: the side seam
runs some 700 mm and is mostly vertical, so 25 mm of extra back hip lengthens
it by under a millimetre, which a seam takes up without complaint. Past
roughly 50 mm the difference stops being absorbable and the validator says
so -- correctly, because a real draft would re-true the side seam at that
point and there is no operation for that yet.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..geometry import Pt, polyline_length, self_intersections
from .block import (
    SEAM_TOL_MM, DraftedBlock, DraftedPiece, OutlineBuilder, SeamDeclaration,
)
from .curves import cubic_bezier, quad_bezier
from .measurements import Measurements


# A leg narrower than this around is not a garment; usually a sign someone
# has passed a half-width where a circumference was wanted.
MIN_LEG_GIRTH_MM = 170.0

# A real block drops the back crotch a few millimetres to a couple of
# centimetres. Past this something else is wrong with the draft.
MAX_BACK_CROTCH_DROP_MM = 45.0

# Below this the natural front/back inseam difference is left alone rather
# than shaped out: a seam absorbs it, and reshaping would cost more than it
# buys.
# Matched to the seam tolerance: anything the validator would accept is left
# alone.
NATURAL_INSEAM_TOL_MM = SEAM_TOL_MM


@dataclass
class TrouserOptions:
    """Drafting choices for a trouser block.

    ``hip_ease_mm`` is added to the full hip circumference: 40 is close, 120
    relaxed, 300 or more baggy.

    ``rise_change_mm`` is negative for a lower rise. Low-rise jeans sit
    40-80 mm below the natural waist.

    The leg widths are full circumferences at that level, or None to take the
    body measurement plus ``leg_ease_mm``. Setting them explicitly is how a
    silhouette is drawn: a barrel leg is a wide knee with a narrower hem.
    """

    hip_ease_mm: float = 60.0
    waist_ease_mm: float = 30.0
    leg_ease_mm: float = 60.0
    rise_change_mm: float = 0.0
    length_change_mm: float = 0.0
    thigh_mm: float | None = None
    knee_mm: float | None = None
    hem_mm: float | None = None
    knee_level: float = 0.47          # fraction of the inseam up from the hem
    front_crotch_extension: float = 0.0625   # of the hip
    back_crotch_extension: float = 0.125     # of the hip
    back_hip_extra_mm: float = 0.0
    back_inseam_ease_mm: float = 0.0
    samples: int = 14


def back_crotch_x_of(front_ext: float, back_ext: float) -> float:
    """Where the back crotch point sits, relative to the front's at x=0."""
    return front_ext - back_ext


def draft_trouser(
    measurements: Measurements, options: TrouserOptions | None = None
) -> DraftedBlock:
    """Draft a front and back leg panel for one leg."""
    opts = options or TrouserOptions()
    m = measurements.resolved()
    problems = measurements.validate()
    if problems:
        raise ValueError(
            "these measurements will not draft:\n"
            + "\n".join(f"  - {p}" for p in problems)
        )

    assert m.hip is not None and m.rise is not None and m.inseam is not None
    assert m.thigh is not None and m.knee is not None and m.ankle is not None

    rise = m.rise + opts.rise_change_mm
    inseam = m.inseam + opts.length_change_mm
    if rise <= 40:
        raise ValueError(
            f"a rise of {rise:.0f} mm leaves no room for a crotch; "
            f"rise_change_mm of {opts.rise_change_mm:.0f} is too deep a cut"
        )
    if inseam <= 100:
        raise ValueError(f"an inseam of {inseam:.0f} mm is not a leg")

    waist_y = inseam + rise
    crotch_y = inseam
    knee_y = inseam * opts.knee_level

    # Quarter measures: each panel covers a quarter of the body.
    quarter_hip = (m.hip + opts.hip_ease_mm) / 4
    quarter_waist = (m.waist + opts.waist_ease_mm) / 4  # type: ignore[operator]

    # Leg widths are given as full circumferences; a panel carries a quarter.
    thigh_full = opts.thigh_mm if opts.thigh_mm is not None else m.thigh + opts.leg_ease_mm
    knee_full = opts.knee_mm if opts.knee_mm is not None else m.knee + opts.leg_ease_mm
    hem_full = opts.hem_mm if opts.hem_mm is not None else m.ankle + opts.leg_ease_mm
    quarter_thigh = thigh_full / 4
    quarter_knee = knee_full / 4
    quarter_hem = hem_full / 4

    if min(thigh_full, knee_full, hem_full) < MIN_LEG_GIRTH_MM:
        raise ValueError(
            f"a leg narrower than {MIN_LEG_GIRTH_MM:.0f} mm around will not go "
            f"over a body: thigh {thigh_full:.0f}, knee {knee_full:.0f}, hem "
            f"{hem_full:.0f} mm. These are full circumferences, not widths."
        )

    front_ext = m.hip * opts.front_crotch_extension
    back_ext = m.hip * opts.back_crotch_extension

    # The side seam and the inner edge below the crotch are shared between the
    # panels, so the side seam matches by construction.
    side_waist = quarter_waist + front_ext
    side_hip = quarter_hip + front_ext

    # Below the crotch the leg is centred on its own grain line, which runs
    # midway between the crotch point and the side seam -- not on the centre
    # front. Centring it on the centre front instead makes the inner edge
    # swing outward past the knee and back in to the crotch, which is not what
    # an inseam does and leaves the front measuring longer than the back.
    leg_centre = side_hip / 2.0
    side_knee = leg_centre + quarter_knee
    side_hem = leg_centre + quarter_hem
    inner_knee = leg_centre - quarter_knee
    inner_hem = leg_centre - quarter_hem
    hip_y = crotch_y + rise * 0.42

    if inner_knee <= back_crotch_x_of(front_ext, back_ext):
        raise ValueError(
            f"the leg is too wide for its rise: the knee reaches x="
            f"{inner_knee:.0f} mm, past the back crotch point at "
            f"x={back_crotch_x_of(front_ext, back_ext):.0f} mm, so the inseam "
            "would double back. Narrow the leg or deepen the rise."
        )

    front = _panel(
        name="trouser_front",
        centre_edge="centre_front",
        crotch_x=0.0,
        extension=front_ext,
        crotch_y=crotch_y,
        waist_y=waist_y,
        knee_y=knee_y,
        hip_y=hip_y,
        side_waist=side_waist,
        side_hip=side_hip,
        side_knee=side_knee,
        side_hem=side_hem,
        inner_knee=inner_knee,
        inner_hem=inner_hem,
        crotch_depth_factor=0.46,
        opts=opts,
    )
    back_crotch_x = back_crotch_x_of(front_ext, back_ext)
    front_inseam = front.edge_length("inseam")
    # Real drafting eases the back inseam onto the front, so the back is the
    # longer side by that amount.
    target_inseam = front_inseam + opts.back_inseam_ease_mm

    # Only reshape when it is worth reshaping for. The natural mismatch is
    # often a fraction of a millimetre, well inside what a seam absorbs, and
    # distorting the curve to chase it would change the pattern's shape for
    # no benefit.
    natural = polyline_length(_inseam_curve(
        inner_hem, inner_knee, back_crotch_x, crotch_y, knee_y, opts))
    if abs(natural - target_inseam) <= NATURAL_INSEAM_TOL_MM:
        drop, achieved = 0.0, natural
    else:
        drop, achieved = _fit_back_crotch_drop(
            target_inseam, inner_hem, inner_knee, back_crotch_x,
            crotch_y, knee_y, opts,
        )

    back = _panel(
        name="trouser_back",
        centre_edge="centre_back",
        crotch_x=back_crotch_x,
        extension=front_ext,
        crotch_y=crotch_y,
        waist_y=waist_y,
        knee_y=knee_y,
        hip_y=hip_y,
        crotch_drop=drop,
        side_waist=side_waist + opts.back_hip_extra_mm,
        side_hip=side_hip + opts.back_hip_extra_mm,
        side_knee=side_knee,
        side_hem=side_hem,
        inner_knee=inner_knee,
        inner_hem=inner_hem,
        # A back crotch is scooped deeper than a front one.
        crotch_depth_factor=0.62,
        opts=opts,
    )

    # Shaping the inseam hard enough can bow it through the rest of the
    # outline. A self-intersecting panel is useless, so say so here with the
    # actual remedy rather than hand it back to be discovered later.
    if drop and self_intersections(back.outline):
        raise ValueError(
            f"dropping the back crotch {drop:.0f} mm to match the inseam folds "
            "the panel through itself. Reduce back_inseam_ease_mm, or reduce "
            "back_crotch_extension so the two inseams start closer together."
        )

    notes = [
        "One leg: cut each panel twice, mirrored, for a pair.",
        "The side seam and inseam match by construction, so the leg will sew.",
        "A dartless block. Waist shaping, pockets, a fly and a waistband are "
        "manipulations of this, not part of it.",
    ]
    if opts.back_hip_extra_mm:
        side_gap = abs(
            back.edge_length("side") - front.edge_length("side"))
        notes.append(
            f"back_hip_extra_mm is {opts.back_hip_extra_mm:.0f}, which makes "
            f"the back side seam {side_gap:.1f} mm longer than the front's."
            + (" That is inside what a seam absorbs."
               if side_gap <= SEAM_TOL_MM
               else " That is too much to absorb; the side seam needs "
                    "re-truing, and the validator will flag it.")
        )

    return DraftedBlock(
        name="trouser",
        pieces={front.name: front, back.name: back},
        seams=[
            SeamDeclaration(
                name="side",
                a=[("trouser_front", "side")],
                b=[("trouser_back", "side")],
            ),
            SeamDeclaration(
                name="inseam",
                a=[("trouser_back", "inseam")],
                b=[("trouser_front", "inseam")],
                ease_mm=opts.back_inseam_ease_mm,
                note="the back inseam carries the ease, worked onto the front "
                     "as the leg is closed",
            ),
        ],
        meta={
            "rise_mm": round(rise, 1),
            "inseam_mm": round(inseam, 1),
            "waist_y_mm": round(waist_y, 1),
            "crotch_y_mm": round(crotch_y, 1),
            "knee_y_mm": round(knee_y, 1),
            "hip_y_mm": round(hip_y, 1),
            "hip_at_garment_mm": round(quarter_hip * 4, 1),
            "thigh_at_garment_mm": round(thigh_full, 1),
            "knee_at_garment_mm": round(knee_full, 1),
            "hem_at_garment_mm": round(hem_full, 1),
            "inseam_front_mm": round(front_inseam, 1),
            "inseam_back_mm": round(achieved, 1),
            "back_crotch_drop_mm": round(drop, 2),
            "inseam_fit_error_mm": round(achieved - target_inseam, 2),
            "inseam_shaped": drop != 0.0,
            "measurements": m.summary(),
        },
        notes=notes,
    )


def _inseam_curve(
    inner_hem: float,
    inner_knee: float,
    crotch_x: float,
    crotch_y: float,
    knee_y: float,
    opts: TrouserOptions,
) -> list[Pt]:
    """The inner leg edge, from hem up to the crotch point."""
    return cubic_bezier(
        Pt(inner_hem, 0.0),
        Pt(inner_hem - (inner_hem - inner_knee) * 0.2, knee_y * 0.45),
        Pt(inner_knee, knee_y + (crotch_y - knee_y) * 0.30),
        Pt(crotch_x, crotch_y),
        samples=opts.samples,
    )


def _fit_back_crotch_drop(
    target_mm: float,
    inner_hem: float,
    inner_knee: float,
    crotch_x: float,
    crotch_y: float,
    knee_y: float,
    opts: TrouserOptions,
) -> tuple[float, float]:
    """How far to drop the back crotch so its inseam matches the front's.

    Lengthening the inseam by lowering its top endpoint is monotone, so a
    bisection is valid -- and a lower back crotch is what a real trouser block
    has anyway, which is why this is the right handle rather than bending the
    curve.
    """
    def length_at(drop: float) -> float:
        return polyline_length(_inseam_curve(
            inner_hem, inner_knee, crotch_x, crotch_y - drop, knee_y, opts))

    lo, hi = 0.0, MAX_BACK_CROTCH_DROP_MM
    # The back inseam runs longer than the front -- it reaches further in to
    # its crotch point -- so dropping the back crotch is what brings the two
    # together, and length falls monotonically as it drops.
    if length_at(lo) < target_mm - 0.02:
        raise ValueError(
            f"the back inseam is only {length_at(lo):.1f} mm against a target "
            f"of {target_mm:.1f} mm, and it cannot be lengthened by dropping "
            "the crotch. Increase back_crotch_extension, or reduce "
            "back_inseam_ease_mm."
        )
    if length_at(hi) > target_mm:
        raise ValueError(
            f"matching the back inseam to {target_mm:.1f} mm would need the "
            f"back crotch dropped more than {MAX_BACK_CROTCH_DROP_MM:.0f} mm, "
            "which is past what a block should do. Reduce "
            "back_crotch_extension so the two inseams start closer together."
        )

    achieved = length_at(lo)
    for _ in range(60):
        mid = (lo + hi) / 2
        achieved = length_at(mid)
        if abs(achieved - target_mm) <= 0.02:
            return mid, achieved
        if achieved > target_mm:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2, achieved


def _panel(
    *,
    name: str,
    centre_edge: str,
    crotch_x: float,
    extension: float,
    crotch_y: float,
    waist_y: float,
    knee_y: float,
    hip_y: float,
    side_waist: float,
    side_hip: float,
    side_knee: float,
    side_hem: float,
    inner_knee: float,
    inner_hem: float,
    crotch_depth_factor: float,
    opts: TrouserOptions,
    crotch_drop: float = 0.0,
) -> DraftedPiece:
    """One leg panel, walked anticlockwise from the hem at the inseam."""
    b = OutlineBuilder()

    # Inseam: hem, out past the knee, up to the crotch point.
    crotch_point = Pt(crotch_x, crotch_y - crotch_drop)
    b.add("inseam", _inseam_curve(
        inner_hem, inner_knee, crotch_x, crotch_y - crotch_drop, knee_y, opts))
    # Crotch curve, then straight up the centre line to the waist.
    curve_top = Pt(extension, crotch_y + (waist_y - crotch_y) * crotch_depth_factor)
    b.add("crotch", quad_bezier(
        crotch_point,
        Pt(extension, crotch_point.y + (curve_top.y - crotch_point.y) * 0.25),
        curve_top,
        samples=opts.samples,
    ))
    b.add(centre_edge, [curve_top, Pt(extension, waist_y)])
    b.add("waist", [Pt(extension, waist_y), Pt(side_waist, waist_y)])
    # Side seam: waist, over the hip, in to the knee, out to the hem.
    b.add("side", cubic_bezier(
        Pt(side_waist, waist_y),
        Pt(side_hip, hip_y + (waist_y - hip_y) * 0.35),
        Pt(side_knee + (side_hip - side_knee) * 0.35, knee_y + (hip_y - knee_y) * 0.4),
        Pt(side_knee, knee_y),
        samples=opts.samples,
    ))
    b.add("side_lower", [Pt(side_knee, knee_y), Pt(side_hem, 0.0)])
    b.close("hem")
    return b.finish(name, note="one leg; cut two, mirrored")
