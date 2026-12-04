"""The bodice block: front and back.

This is the foundation. Shirts, tees, jackets and dress bodices are all
manipulations of it, and the sleeve is drafted to the armscye this produces,
so everything downstream depends on getting it reasonable.

Every drafting constant is a named field on :class:`BodiceOptions` rather than
a number inline, because the proportions below are standard approximations
that produce a believable block, not a fitted one. Someone who knows
pattern-making will want to move them, and should be able to without reading
the geometry.

Frame: x = 0 on the centre fold, increasing toward the side seam; y = 0 at the
waist, increasing upward. Millimetres throughout, which is what CLO wants.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..geometry import Pt
from .block import DraftedBlock, DraftedPiece, OutlineBuilder, SeamDeclaration
from .curves import cubic_bezier, quad_bezier
from .measurements import Measurements


@dataclass
class BodiceOptions:
    """Drafting choices, all adjustable.

    ``ease_mm`` is added to the full chest circumference, so 60 is a close
    fit, 150 is relaxed and 300 or more is properly oversized.

    ``shoulder_extra_mm`` and ``scye_lower_mm`` go together. Extending the
    shoulder outward without lowering the underarm shrinks the armhole, which
    is the opposite of what a dropped-shoulder silhouette needs -- so a
    dropped shoulder wants both, roughly in step.
    """

    ease_mm: float = 60.0
    waist_ease_mm: float | None = None
    length_mm: float | None = None
    back_neck_rise_mm: float = 20.0
    back_shoulder_drop_mm: float = 40.0
    front_shoulder_drop_mm: float = 45.0
    front_neck_extra_mm: float = 15.0
    shoulder_extra_mm: float = 0.0
    scye_lower_mm: float = 0.0
    waist_suppression_mm: float = 0.0
    armscye_pull: float = 0.75
    samples: int = 16

    def resolved_waist_ease(self) -> float:
        return self.ease_mm if self.waist_ease_mm is None else self.waist_ease_mm


def draft_bodice(
    measurements: Measurements, options: BodiceOptions | None = None
) -> DraftedBlock:
    """Draft a front and back bodice half, each cut on the centre fold."""
    opts = options or BodiceOptions()
    m = measurements.resolved()
    problems = measurements.validate()
    if problems:
        raise ValueError(
            "these measurements will not draft:\n" + "\n".join(f"  - {p}" for p in problems)
        )

    length = opts.length_mm if opts.length_mm is not None else m.nape_to_waist
    assert length is not None and m.scye_depth is not None
    if m.scye_depth + opts.scye_lower_mm >= length:
        raise ValueError(
            f"the underarm would sit at or below the hem: scye depth "
            f"{m.scye_depth:.0f} mm plus {opts.scye_lower_mm:.0f} mm of "
            f"lowering, against a length of {length:.0f} mm. Lengthen the "
            "block or raise the armhole."
        )

    quarter_chest = m.chest / 4 + opts.ease_mm / 4
    quarter_waist = m.waist / 4 + opts.resolved_waist_ease() / 4  # type: ignore[operator]
    side_x = quarter_chest
    waist_x = max(side_x - opts.waist_suppression_mm, min(quarter_waist, side_x))
    scye_y = length - m.scye_depth - opts.scye_lower_mm
    neck_w = m.neck / 5  # type: ignore[operator]
    half_across = m.across_back / 2  # type: ignore[operator]
    shoulder_len = m.shoulder + opts.shoulder_extra_mm  # type: ignore[operator]
    side_neck = Pt(neck_w, length + opts.back_neck_rise_mm)

    if shoulder_len <= opts.back_shoulder_drop_mm or shoulder_len <= opts.front_shoulder_drop_mm:
        raise ValueError(
            f"a shoulder of {shoulder_len:.0f} mm cannot fall by "
            f"{max(opts.back_shoulder_drop_mm, opts.front_shoulder_drop_mm):.0f} mm; "
            "reduce the shoulder drop"
        )

    back = _half(
        name="bodice_back",
        centre_edge="centre_back",
        side_neck=side_neck,
        centre_neck=Pt(0.0, length),
        shoulder_drop=opts.back_shoulder_drop_mm,
        shoulder_len=shoulder_len,
        side_x=side_x,
        waist_x=waist_x,
        scye_y=scye_y,
        half_across=half_across,
        opts=opts,
        neck_control=lambda cn, sn: Pt(sn.x * 0.55, cn.y),
    )

    front_neck_depth = neck_w + opts.front_neck_extra_mm
    front = _half(
        name="bodice_front",
        centre_edge="centre_front",
        side_neck=side_neck,
        centre_neck=Pt(0.0, side_neck.y - front_neck_depth),
        shoulder_drop=opts.front_shoulder_drop_mm,
        shoulder_len=shoulder_len,
        side_x=side_x,
        waist_x=waist_x,
        scye_y=scye_y,
        half_across=half_across,
        opts=opts,
        # A front neck is scooped, so the control sits low and inboard.
        neck_control=lambda cn, sn: Pt(sn.x * 0.62, cn.y + (sn.y - cn.y) * 0.12),
    )

    block = DraftedBlock(
        name="bodice",
        pieces={back.name: back, front.name: front},
        seams=[
            SeamDeclaration(
                name="shoulder",
                a=[("bodice_front", "shoulder")],
                b=[("bodice_back", "shoulder")],
                note="straight seam; both sides are the shoulder measurement",
            ),
            SeamDeclaration(
                name="side",
                a=[("bodice_front", "side")],
                b=[("bodice_back", "side")],
            ),
        ],
        meta={
            "ease_mm": opts.ease_mm,
            "length_mm": round(length, 1),
            "quarter_chest_mm": round(quarter_chest, 1),
            "scye_y_mm": round(scye_y, 1),
            "scye_lower_mm": opts.scye_lower_mm,
            "armscye_front_mm": round(front.edge_length("armscye"), 1),
            "armscye_back_mm": round(back.edge_length("armscye"), 1),
            "armscye_total_mm": round(
                front.edge_length("armscye") + back.edge_length("armscye"), 1
            ),
            "measurements": m.summary(),
        },
        notes=[
            "Each piece is half the body, cut on the centre fold.",
            "A dartless block, which suits knits and relaxed shapes. Bust or "
            "waist shaping is a manipulation of this, not part of it.",
            "The proportions are standard approximations. Expect to adjust "
            "BodiceOptions once you have seen it on a body.",
        ],
    )
    return block


def _half(
    *,
    name: str,
    centre_edge: str,
    side_neck: Pt,
    centre_neck: Pt,
    shoulder_drop: float,
    shoulder_len: float,
    side_x: float,
    waist_x: float,
    scye_y: float,
    half_across: float,
    opts: BodiceOptions,
    neck_control,
) -> DraftedPiece:
    """One bodice half.

    Walked anticlockwise from the waist at the fold: up the fold, round the
    neck, out along the shoulder, down the armscye, down the side seam, and
    back along the hem.
    """
    # The shoulder is a straight run of its measured length, so its horizontal
    # reach follows from the drop. This is what keeps the front and back
    # shoulder seams the same length even when they slope differently.
    reach = (shoulder_len**2 - shoulder_drop**2) ** 0.5
    tip = Pt(side_neck.x + reach, side_neck.y - shoulder_drop)
    under = Pt(side_x, scye_y)
    rise = tip.y - under.y
    if rise <= 0:
        raise ValueError(
            f"{name}: the shoulder tip is at or below the underarm, so there "
            "is no armscye to draft"
        )

    b = OutlineBuilder()
    b.add(centre_edge, [Pt(0.0, 0.0), centre_neck])
    b.add("neck", quad_bezier(
        centre_neck, neck_control(centre_neck, side_neck), side_neck,
        samples=opts.samples,
    ))
    b.add("shoulder", [side_neck, tip])
    b.add("armscye", cubic_bezier(
        tip,
        Pt(tip.x + (under.x - tip.x) * 0.10, tip.y - rise * 0.52),
        Pt(under.x - (under.x - half_across) * opts.armscye_pull,
           under.y + rise * 0.26),
        under,
        samples=opts.samples,
    ))
    b.add("side", [under, Pt(waist_x, 0.0)])
    b.close("hem")
    return b.finish(
        name,
        cut_on_fold=True,
        note=f"half body; fold on {centre_edge.replace('_', ' ')}",
    )
