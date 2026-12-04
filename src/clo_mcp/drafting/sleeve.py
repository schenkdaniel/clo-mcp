"""The sleeve block, with its cap fitted to the armscye it has to set into.

This is where drafts usually fail. A sleeve cap has to be very slightly
longer than the armscye it sets into -- the difference is the ease that lets
it curve over the shoulder -- and if the two lengths disagree by more than a
few millimetres the sleeve will not set, and you find out when the simulation
tears or puckers.

So the cap height is not a constant here. The cap is drafted, measured, and
the height adjusted until the cap length matches the armscye plus the ease
asked for. Cap length rises monotonically with cap height, so a bisection
converges in a few dozen steps and lands inside a tenth of a millimetre.

Frame: x = 0 at the front underarm, increasing across to the back underarm;
y = 0 at the wrist, increasing upward.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..geometry import Pt, polyline_length
from .block import DraftedBlock, DraftedPiece, OutlineBuilder, SeamDeclaration
from .curves import chain, cubic_bezier
from .measurements import Measurements

# Converge the cap to well inside pattern tolerance.
FIT_TOL_MM = 0.05
MAX_FIT_STEPS = 60


@dataclass
class SleeveOptions:
    """Drafting choices for the sleeve.

    ``cap_ease_mm`` is how much longer the cap is than the armscye. Around
    10-20 mm suits a woven set-in sleeve; a knit tee wants little or none,
    and a dropped-shoulder silhouette wants none at all.
    """

    bicep_ease_mm: float = 60.0
    wrist_ease_mm: float = 40.0
    cap_ease_mm: float = 12.0
    length_mm: float | None = None
    apex_bias: float = 0.5
    samples: int = 16


def cap_curve(bicep_w: float, cap_height: float, body_len: float,
              opts: SleeveOptions) -> list[Pt]:
    """The cap, as two cubics meeting at the apex.

    The front half is shallower than the back, which is what gives a real cap
    its asymmetry: the back of the shoulder needs more length over it.
    """
    apex = Pt(bicep_w * opts.apex_bias, body_len + cap_height)
    front_under = Pt(0.0, body_len)
    back_under = Pt(bicep_w, body_len)

    front = cubic_bezier(
        front_under,
        Pt(bicep_w * 0.06, body_len + cap_height * 0.40),
        Pt(bicep_w * 0.21, body_len + cap_height * 1.03),
        apex,
        samples=opts.samples,
    )
    back = cubic_bezier(
        apex,
        Pt(bicep_w * 0.72, body_len + cap_height * 1.04),
        Pt(bicep_w * 0.95, body_len + cap_height * 0.46),
        back_under,
        samples=opts.samples,
    )
    return chain(front, back)


def fit_cap_height(
    bicep_w: float, target_mm: float, opts: SleeveOptions
) -> tuple[float, float]:
    """Find the cap height whose cap length is ``target_mm``.

    Returns (cap_height, achieved_length). Raises when the target cannot be
    reached, with the reason, because silently drafting a cap 40 mm short is
    worse than refusing.
    """
    if target_mm <= 0:
        raise ValueError("the armscye length must be positive")

    def length_at(h: float) -> float:
        # Vertical position cancels out: the cap's shape, and so its length,
        # depends only on its height and the bicep width.
        return polyline_length(cap_curve(bicep_w, h, 0.0, opts))

    lo, hi = 0.5, bicep_w * 1.5
    if length_at(hi) < target_mm:
        raise ValueError(
            f"a cap on a {bicep_w:.0f} mm bicep line cannot reach "
            f"{target_mm:.0f} mm even at its tallest. Either widen the sleeve "
            "(more bicep ease) or reduce the armscye -- a smaller chest ease "
            "or a shallower armhole."
        )
    if length_at(lo) > target_mm:
        raise ValueError(
            f"even a flat cap on a {bicep_w:.0f} mm bicep line is longer than "
            f"the {target_mm:.0f} mm armscye. Either reduce the bicep ease, or "
            "lengthen the armhole with BodiceOptions.scye_lower_mm -- a wide "
            "sleeve needs a low armhole, which is what a dropped shoulder is."
        )

    achieved = 0.0
    for _ in range(MAX_FIT_STEPS):
        mid = (lo + hi) / 2
        achieved = length_at(mid)
        if abs(achieved - target_mm) <= FIT_TOL_MM:
            return mid, achieved
        if achieved < target_mm:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2, achieved


def draft_sleeve(
    measurements: Measurements,
    armscye_mm: float,
    options: SleeveOptions | None = None,
) -> DraftedBlock:
    """Draft a one-piece sleeve to set into an armscye of ``armscye_mm``."""
    opts = options or SleeveOptions()
    m = measurements.resolved()
    assert m.bicep is not None and m.wrist is not None

    bicep_w = m.bicep + opts.bicep_ease_mm
    wrist_w = m.wrist + opts.wrist_ease_mm
    if wrist_w > bicep_w:
        raise ValueError(
            f"the wrist ({wrist_w:.0f} mm) is wider than the bicep "
            f"({bicep_w:.0f} mm); reduce the wrist ease"
        )

    target = armscye_mm + opts.cap_ease_mm
    cap_height, achieved = fit_cap_height(bicep_w, target, opts)

    total_len = opts.length_mm if opts.length_mm is not None else m.sleeve_length
    assert total_len is not None
    body_len = total_len - cap_height
    if body_len <= 10.0:
        raise ValueError(
            f"the cap alone is {cap_height:.0f} mm and the sleeve is only "
            f"{total_len:.0f} mm long, leaving nothing below the armhole. "
            "Lengthen the sleeve."
        )

    inset = (bicep_w - wrist_w) / 2
    b = OutlineBuilder()
    b.add("side_front", [Pt(inset, 0.0), Pt(0.0, body_len)])
    b.add("cap", cap_curve(bicep_w, cap_height, body_len, opts))
    b.add("side_back", [Pt(bicep_w, body_len), Pt(bicep_w - inset, 0.0)])
    b.close("wrist")
    sleeve = b.finish(
        "sleeve",
        note="one-piece set-in sleeve; cut two, mirrored",
    )

    return DraftedBlock(
        name="sleeve",
        pieces={"sleeve": sleeve},
        seams=[
            SeamDeclaration(
                name="sleeve_underarm",
                a=[("sleeve", "side_front")],
                b=[("sleeve", "side_back")],
                note="the sleeve's own seam, joining its two sides",
            )
        ],
        meta={
            "cap_height_mm": round(cap_height, 1),
            "cap_length_mm": round(achieved, 1),
            "cap_target_mm": round(target, 1),
            "cap_fit_error_mm": round(achieved - target, 2),
            "armscye_mm": round(armscye_mm, 1),
            "cap_ease_mm": opts.cap_ease_mm,
            "bicep_width_mm": round(bicep_w, 1),
            "wrist_width_mm": round(wrist_w, 1),
            "length_mm": round(total_len, 1),
        },
        notes=[
            f"The cap was fitted by bisection to {achieved:.1f} mm against a "
            f"target of {target:.1f} mm, so it will set into the armscye.",
            "Cut two, mirrored.",
        ],
    )


def combine(
    bodice: DraftedBlock, sleeve: DraftedBlock, cap_ease_mm: float
) -> DraftedBlock:
    """Merge a bodice and a sleeve, declaring the armscye seam between them.

    The sleeve cap sets into the front and back armscyes together, so that
    seam is one cap edge against two bodice edges -- which is why a seam
    declaration takes lists rather than a single edge each side.
    """
    pieces = {**bodice.pieces, **sleeve.pieces}
    clashes = set(bodice.pieces) & set(sleeve.pieces)
    if clashes:
        raise ValueError(f"both blocks define {', '.join(sorted(clashes))}")

    seams = list(bodice.seams) + list(sleeve.seams)
    seams.append(
        SeamDeclaration(
            name="armscye",
            a=[("sleeve", "cap")],
            b=[("bodice_front", "armscye"), ("bodice_back", "armscye")],
            ease_mm=cap_ease_mm,
            note="the cap is longer than the armscye by the ease, which is "
                 "worked in as the sleeve is set",
        )
    )
    return DraftedBlock(
        name="bodice_and_sleeve",
        pieces=pieces,
        seams=seams,
        meta={**bodice.meta, "sleeve": sleeve.meta},
        notes=list(bodice.notes) + list(sleeve.notes),
    )


def draft_bodice_and_sleeve(
    measurements: Measurements,
    bodice_options=None,
    sleeve_options: SleeveOptions | None = None,
) -> DraftedBlock:
    """The usual entry point: a bodice with a sleeve that sets into it."""
    from .bodice import draft_bodice

    bodice = draft_bodice(measurements, bodice_options)
    sopts = sleeve_options or SleeveOptions()
    armscye = float(bodice.meta["armscye_total_mm"])  # type: ignore[arg-type]
    sleeve = draft_sleeve(measurements, armscye, sopts)
    return combine(bodice, sleeve, sopts.cap_ease_mm)
