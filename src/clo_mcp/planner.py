"""Turning a description of a fit problem into concrete point moves.

Design note: width changes move points **horizontally only**.

It is tempting to push points along the outline's normal, but a width change
is a statement about a body circumference at a given height, and a horizontal
move keeps every point at the height it started at.  That preserves rise,
inseam height, notch levels and the vertical position of every seam
intersection for free.  It also means a front and a back panel given the same
horizontal treatment have their shared seams lengthened or shortened by the
same amount, so seam equality survives the edit -- which is the whole game.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Sequence

from .geometry import EPS, Pt, bbox, width_at
from .models import Piece, Scene
from .topology import EditPlan, PointMove

Side = Literal["both", "left", "right"]


@dataclass(frozen=True)
class Ramp:
    """How much of the change applies at a given height.

    ``start_y`` is where the change begins (nothing above it moves) and
    ``full_y`` is where it reaches its full value.  With both unset the change
    is uniform over the whole piece.  For "slim the leg but leave the hip
    alone", set ``start_y`` at the hip and ``full_y`` at the knee.
    """

    start_y: float | None = None
    full_y: float | None = None

    def at(self, y: float) -> float:
        if self.start_y is None and self.full_y is None:
            return 1.0
        if self.start_y is None:
            return 1.0 if y <= (self.full_y or 0.0) else 0.0
        if self.full_y is None:
            return 1.0 if y <= self.start_y else 0.0
        hi, lo = self.start_y, self.full_y
        if abs(hi - lo) < EPS:
            return 1.0 if y <= hi else 0.0
        # Heights run downward from start to full; clamp outside the band.
        if (hi > lo and y >= hi) or (hi < lo and y <= hi):
            return 0.0
        if (hi > lo and y <= lo) or (hi < lo and y >= lo):
            return 1.0
        return (hi - y) / (hi - lo)


def classify_sides(piece: Piece) -> dict[int, str]:
    """Label each outline point ``left``, ``right`` or ``centre``.

    Split on the bounding box's vertical centreline.  This is right for a
    roughly upright panel -- a trouser leg, a bodice front, a sleeve -- and
    wrong for a piece that wraps back on itself, so callers that cannot assume
    an upright panel should pass explicit point sets instead.
    """
    if len(piece.outline) < 3:
        return {}
    min_x, _, max_x, _ = bbox(piece.outline)
    centre = (min_x + max_x) / 2.0
    span = max_x - min_x
    dead = max(span * 0.02, EPS)
    out: dict[int, str] = {}
    for i, p in enumerate(piece.outline):
        if p.x < centre - dead:
            out[i] = "left"
        elif p.x > centre + dead:
            out[i] = "right"
        else:
            out[i] = "centre"
    return out


def plan_width_change(
    piece: Piece,
    delta_mm: float,
    *,
    ramp: Ramp | None = None,
    sides: Side = "both",
    frozen_points: Sequence[int] = (),
    hold_lines: Sequence[int] = (),
    intent: str = "",
) -> EditPlan:
    """Change a piece's width by ``delta_mm`` (negative narrows it).

    The change is split between the two side chains unless ``sides`` restricts
    it, so each side moves by half the total.
    """
    if len(piece.outline) < 3:
        raise ValueError(f"piece {piece.index} has too few points to edit")
    ramp = ramp or Ramp()
    labels = classify_sides(piece)
    frozen = set(frozen_points)

    active = [s for s in (("left", "right") if sides == "both" else (sides,))]
    per_side = delta_mm / len(active)

    moves: list[PointMove] = []
    for i, p in enumerate(piece.outline):
        if i in frozen:
            continue
        label = labels.get(i, "centre")
        if label not in active:
            continue
        scale = ramp.at(p.y)
        if scale <= EPS:
            continue
        # Positive delta widens, so the left chain goes further left.
        direction = -1.0 if label == "left" else 1.0
        # per_side is this chain's share of the width change, and the chain
        # moves by that full amount.
        dx = direction * per_side * scale
        if abs(dx) < EPS:
            continue
        moves.append(
            PointMove(
                piece_index=piece.index,
                point_index=i,
                before=p,
                after=Pt(p.x + dx, p.y),
            )
        )

    plan = EditPlan(
        intent=intent or f"change piece {piece.index} width by {delta_mm:+.1f} mm",
        moves=moves,
        hold_lengths=[(piece.index, ln) for ln in hold_lines],
        frozen_points=[(piece.index, i) for i in frozen],
    )
    if not moves:
        plan.notes.append(
            "no points fell inside the edited band; check the ramp heights "
            "against the piece's y range"
        )
    return plan


def merge_plans(plans: Sequence[EditPlan], intent: str) -> EditPlan:
    """Combine per-piece plans into one atomic edit.

    A multi-panel change has to be checked and committed as a unit -- half a
    circumference change is worse than none.
    """
    merged = EditPlan(intent=intent)
    seen: set[tuple[int, int]] = set()
    for p in plans:
        for m in p.moves:
            key = (m.piece_index, m.point_index)
            if key in seen:
                raise ValueError(
                    f"two plans both move piece {m.piece_index} point "
                    f"{m.point_index}; resolve the overlap before merging"
                )
            seen.add(key)
            merged.moves.append(m)
        merged.hold_lengths.extend(p.hold_lengths)
        merged.frozen_points.extend(p.frozen_points)
        merged.notes.extend(p.notes)
    return merged


def plan_circumference_change(
    scene: Scene,
    piece_indices: Sequence[int],
    circumference_delta_mm: float,
    *,
    ramp: Ramp | None = None,
    per_piece_frozen: dict[int, Sequence[int]] | None = None,
    hold_lines: dict[int, Sequence[int]] | None = None,
    intent: str = "",
) -> EditPlan:
    """Change a body circumference by splitting it across the panels that form it.

    A trouser leg's circumference at any height is the sum of the widths of the
    panels wrapping it, so a 20 mm reduction over a front and a back panel is
    10 mm off each.  Pass every panel of the tube; mirrored panels on the other
    leg should be passed too, since the same body measurement applies there.
    """
    if not piece_indices:
        raise ValueError("no pieces given")
    frozen_map = per_piece_frozen or {}
    hold_map = hold_lines or {}

    # Panels that mirror each other wrap the same tube, so the split is across
    # distinct panels of one tube, not across every piece supplied.
    per_panel = circumference_delta_mm / len(piece_indices)

    plans = [
        plan_width_change(
            scene.by_index(idx),
            per_panel,
            ramp=ramp,
            frozen_points=frozen_map.get(idx, ()),
            hold_lines=hold_map.get(idx, ()),
        )
        for idx in piece_indices
    ]
    merged = merge_plans(
        plans,
        intent or f"change circumference by {circumference_delta_mm:+.1f} mm "
        f"across {len(piece_indices)} panel(s)",
    )
    merged.expected["circumference_delta_mm"] = circumference_delta_mm
    merged.expected["per_panel_delta_mm"] = per_panel
    return merged


def measure_width_change(
    before: Piece, after: Piece, at_y: float
) -> tuple[float | None, float | None]:
    """Width of a piece at a height, before and after, for verification."""
    return width_at(before.outline, at_y), width_at(after.outline, at_y)


def describe_piece_extent(piece: Piece) -> dict[str, float]:
    """The y range and a few sample widths, so a caller can pick ramp heights."""
    min_x, min_y, max_x, max_y = bbox(piece.outline)
    samples: dict[str, float] = {}
    for frac, label in ((0.1, "near_top"), (0.5, "middle"), (0.9, "near_bottom")):
        y = max_y - (max_y - min_y) * frac
        w = width_at(piece.outline, y)
        if w is not None:
            samples[label] = round(w, 2)
            samples[f"{label}_y"] = round(y, 2)
    return {
        "min_x": round(min_x, 2),
        "max_x": round(max_x, 2),
        "min_y": round(min_y, 2),
        "max_y": round(max_y, 2),
        "height": round(max_y - min_y, 2),
        "max_width": round(max_x - min_x, 2),
        **samples,
    }
