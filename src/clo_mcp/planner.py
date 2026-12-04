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

from dataclasses import dataclass
from typing import Callable, Literal, Sequence

from .geometry import EPS, Pt, bbox, width_at
from .models import Piece, Scene
from .topology import EditPlan, PointMove

Side = Literal["both", "left", "right"]


@dataclass(frozen=True)
class Profile:
    """How much of a width change applies at each height.

    A list of (height, scale) control points, interpolated linearly and
    clamped beyond the ends. This is what a silhouette *is*, geometrically: a
    barrel leg is full scale through the thigh and knee and much less at the
    waist and hem, which no single ramp can express because it is not
    monotonic.

    Front and back panels must be given the same profile. Then every point at
    a given height moves by the same amount on both, so the seams between
    them change identically and stay matched -- the property the whole edit
    path depends on.
    """

    points: tuple[tuple[float, float], ...]

    def __post_init__(self) -> None:
        if len(self.points) < 1:
            raise ValueError("a profile needs at least one control point")

    def at(self, y: float) -> float:
        pts = sorted(self.points, key=lambda p: p[0])
        if y <= pts[0][0]:
            return pts[0][1]
        if y >= pts[-1][0]:
            return pts[-1][1]
        for (y0, s0), (y1, s1) in zip(pts, pts[1:]):
            if y0 <= y <= y1:
                if abs(y1 - y0) < EPS:
                    return s1
                t = (y - y0) / (y1 - y0)
                return s0 + (s1 - s0) * t
        return pts[-1][1]

    @staticmethod
    def uniform() -> "Profile":
        return Profile(((0.0, 1.0),))


# The named silhouettes, as width profiles. This is the whole mapping from
# fashion vocabulary to geometry: a shape is where the width goes.
SILHOUETTES = ("straight", "barrel", "bootcut", "skinny", "wide", "flare", "tapered")


def silhouette_profile(
    name: str, *, waist_y: float, crotch_y: float, knee_y: float, hem_y: float = 0.0
) -> Profile:
    """Build a width profile for a named leg shape.

    Scales are relative: 1.0 takes the full change asked for, 0.3 takes less,
    1.4 takes more than asked. So a barrel at -100 mm pulls the waist in a
    little, the thigh and knee fully, and the hem hard.
    """
    key = name.strip().lower()
    thigh_y = crotch_y - (crotch_y - knee_y) * 0.25
    table = {
        "straight": ((waist_y, 1.0), (hem_y, 1.0)),
        # Full through the leg, pulled in at both ends: the barrel curve.
        "barrel": ((waist_y, 0.25), (crotch_y, 0.85), (thigh_y, 1.0),
                   (knee_y, 1.0), (hem_y, 0.35)),
        # Close at the knee, opening below it.
        "bootcut": ((waist_y, 0.2), (crotch_y, 0.5), (knee_y, 0.9),
                    (hem_y, -0.4)),
        "skinny": ((waist_y, 0.2), (crotch_y, 0.6), (knee_y, 1.1),
                   (hem_y, 1.4)),
        "tapered": ((waist_y, 0.0), (crotch_y, 0.3), (knee_y, 0.9),
                    (hem_y, 1.3)),
        # Full and getting fuller.
        "wide": ((waist_y, 0.3), (crotch_y, 0.9), (knee_y, 1.1), (hem_y, 1.2)),
        "flare": ((waist_y, 0.2), (crotch_y, 0.6), (knee_y, 0.8),
                  (hem_y, 1.6)),
    }
    if key not in table:
        raise ValueError(
            f"unknown silhouette {name!r}; known: {', '.join(SILHOUETTES)}"
        )
    return Profile(table[key])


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

    def as_profile(self) -> Profile:
        if self.start_y is None and self.full_y is None:
            return Profile.uniform()
        lo = self.full_y if self.full_y is not None else self.start_y
        hi = self.start_y if self.start_y is not None else self.full_y
        assert lo is not None and hi is not None
        return Profile(((hi, 0.0), (lo, 1.0)))


def split_position(piece: Piece) -> float:
    """The x at which a panel is divided into a left and a right half.

    A width change moves the two halves apart, so every edge that crosses
    the split is stretched by the full amount. The bounding box's centre is
    the obvious place and the wrong one whenever it happens to fall inside
    a short edge: on CLO's women's trouser back the centre lands between the
    two notches of a waist dart, 9.5mm apart, and letting the panel out
    would have stretched that notch to 57mm.

    So look at the gaps between neighbouring point positions in the middle
    of the panel, score each by the shortest edge that crosses it, and take
    the one nearest the centre among those that score well. A long edge
    absorbs the change; a notch does not.
    """
    min_x, _, max_x, _ = bbox(piece.outline)
    centre = (min_x + max_x) / 2.0
    span = max_x - min_x
    if span <= EPS:
        return centre

    lo, hi = min_x + 0.35 * span, min_x + 0.65 * span
    xs = sorted({round(pt.x, 4) for pt in piece.outline})
    n = len(piece.outline)
    edges = [(piece.outline[i], piece.outline[(i + 1) % n]) for i in range(n)]

    def shortest_crossing(x: float) -> float:
        crossing = [
            ((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5
            for a, b in edges
            if min(a.x, b.x) < x < max(a.x, b.x)
        ]
        return min(crossing) if crossing else float("inf")

    candidates = [(a + b) / 2.0 for a, b in zip(xs, xs[1:])
                  if b - a > EPS and lo <= (a + b) / 2.0 <= hi]
    if not candidates:
        return centre
    best = max(shortest_crossing(x) for x in candidates)
    if best == float("inf"):
        good = candidates
    else:
        good = [x for x in candidates if shortest_crossing(x) >= 0.75 * best]
    return min(good, key=lambda x: abs(x - centre))


def classify_sides(piece: Piece) -> dict[int, str]:
    """Label each outline point ``left``, ``right`` or ``centre``.

    Split on a vertical line near the bounding box's centre, placed by
    ``split_position`` so it does not cut through a short edge. This is
    right for a roughly upright panel -- a trouser leg, a bodice front, a
    sleeve -- and wrong for a piece that wraps back on itself, so callers
    that cannot assume an upright panel should pass explicit point sets
    instead.
    """
    if len(piece.outline) < 3:
        return {}
    split = split_position(piece)
    out: dict[int, str] = {}
    for i, p in enumerate(piece.outline):
        if p.x < split - EPS:
            out[i] = "left"
        elif p.x > split + EPS:
            out[i] = "right"
        else:
            out[i] = "centre"
    return out


def plan_width_change(
    piece: Piece,
    delta_mm: float,
    *,
    ramp: Ramp | None = None,
    profile: Profile | None = None,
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
    if profile is None:
        profile = (ramp or Ramp()).as_profile()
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
        scale = profile.at(p.y)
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
            "no points fell inside the edited band; check the profile heights "
            "against the piece's y range"
        )
    return plan


def plan_vertical_change(
    piece: Piece,
    delta_mm: float,
    *,
    pivot_y: float,
    region: Literal["above", "below"] = "above",
    span_mm: float | None = None,
    frozen_points: Sequence[int] = (),
    intent: str = "",
) -> EditPlan:
    """Lengthen or shorten one end of a piece, pivoting at a height.

    This is how a rise or a hem length changes. Everything on the chosen side
    of ``pivot_y`` is scaled toward or away from it, so the shape of what sits
    there is preserved in proportion rather than squashed -- which matters for
    a crotch curve, where a lower rise really does mean a shorter curve and
    not a translated one.

    Points move vertically only, so horizontal widths are untouched.
    """
    if len(piece.outline) < 3:
        raise ValueError(f"piece {piece.index} has too few points to edit")
    above = region == "above"
    if span_mm is None:
        _, min_y, _, max_y = bbox(piece.outline)
        span_mm = (max_y - pivot_y) if above else (pivot_y - min_y)
    if span_mm <= EPS:
        raise ValueError(
            f"there is nothing {region} y={pivot_y:.0f} mm on this piece to "
            "lengthen or shorten"
        )
    if span_mm + delta_mm <= EPS:
        raise ValueError(
            f"taking {abs(delta_mm):.0f} mm off a {span_mm:.0f} mm span would "
            "leave nothing; the change is larger than the region it applies to"
        )

    factor = (span_mm + delta_mm) / span_mm
    frozen = set(frozen_points)
    moves: list[PointMove] = []
    for i, p in enumerate(piece.outline):
        if i in frozen:
            continue
        on_side = (p.y > pivot_y + EPS) if above else (p.y < pivot_y - EPS)
        if not on_side:
            continue
        new_y = pivot_y + (p.y - pivot_y) * factor
        if abs(new_y - p.y) < EPS:
            continue
        moves.append(
            PointMove(
                piece_index=piece.index,
                point_index=i,
                before=p,
                after=Pt(p.x, new_y),
            )
        )

    plan = EditPlan(
        intent=intent or (
            f"change piece {piece.index} by {delta_mm:+.1f} mm {region} "
            f"y={pivot_y:.0f}"
        ),
        moves=moves,
        frozen_points=[(piece.index, i) for i in frozen],
    )
    plan.expected["vertical_delta_mm"] = delta_mm
    if not moves:
        plan.notes.append(
            f"no points sit {region} y={pivot_y:.0f} mm on this piece"
        )
    return plan


def waist_side(piece: Piece, crotch_y: float, waist_y: float | None = None) -> str:
    """Whether the waist lies ``above`` (greater y) or ``below`` the crotch.

    It cannot be assumed. CLO's women's trouser block stores the waist at
    y = 0 with the hem at y = 983, the reverse of what the first version of
    the rise change took for granted -- so "rise -60" scaled everything on
    the other side of the crotch and shortened the legs by 60mm, leaving
    the rise exactly as it was. Total height changed either way, which is
    all that was being checked.

    With no waist height given, the waist is the shorter side of the crotch:
    a rise is a few hundred millimetres and a leg is most of a metre.
    """
    if waist_y is not None and abs(waist_y - crotch_y) > EPS:
        return "above" if waist_y > crotch_y else "below"
    _, min_y, _, max_y = bbox(piece.outline)
    return "above" if (max_y - crotch_y) < (crotch_y - min_y) else "below"


def inseam_side(piece: Piece, crotch_y: float, waist_y: float | None = None) -> str:
    """Which side of a leg panel, ``left`` or ``right``, carries the inseam.

    Both sides are widest near the crotch -- one at the crotch point, the
    other at the hip -- so the extreme alone does not tell them apart. What
    does is how far the waist edge sits in from that extreme: the side seam
    runs almost straight up to the waist, while the crotch curve hooks well
    inward before it gets there.
    """
    side = waist_side(piece, crotch_y, waist_y)
    _, min_y, _, max_y = bbox(piece.outline)
    waist = max_y if side == "above" else min_y
    band = max(abs(waist - crotch_y) * 0.12, 1.0)
    waist_pts = [pt for pt in piece.outline if abs(pt.y - waist) <= band]
    if len(waist_pts) < 2:
        raise ValueError(
            f"piece {piece.index} has no recognisable waist edge near "
            f"y={waist:.0f}, so its inseam side cannot be found")
    min_x, _, max_x, _ = bbox(piece.outline)
    left_hook = min(pt.x for pt in waist_pts) - min_x
    right_hook = max_x - max(pt.x for pt in waist_pts)
    return "left" if left_hook > right_hook else "right"


def plan_twist(
    piece: Piece,
    twist_mm: float,
    *,
    crotch_y: float,
    waist_y: float | None = None,
    is_back: bool = False,
    intent: str = "",
) -> EditPlan:
    """Shear a leg panel below the crotch so its seams spiral round the leg.

    A twisted-seam jean has the outseam drifting toward the front as it
    goes down. On the flat pattern that is a shear: nothing moves at the
    crotch, the hem slides sideways by ``twist_mm``, and everything between
    moves in proportion. The front panel slides toward its inseam -- giving
    width away at the outseam and taking it at the inseam -- and the back
    panel slides toward its outseam, so the two seams move the same way
    round the leg and both panels keep their widths.

    The two sides of each seam no longer change length by quite the same
    amount; that small difference is what makes the leg twist when sewn.
    """
    if len(piece.outline) < 3:
        raise ValueError(f"piece {piece.index} has too few points to edit")
    side = waist_side(piece, crotch_y, waist_y)
    _, min_y, _, max_y = bbox(piece.outline)
    hem = min_y if side == "above" else max_y
    span = abs(hem - crotch_y)
    if span <= EPS:
        raise ValueError(f"piece {piece.index} has no leg below the crotch to twist")

    toward_inseam = not is_back
    inseam = inseam_side(piece, crotch_y, waist_y)
    go_left = (inseam == "left") == toward_inseam
    direction = -1.0 if go_left else 1.0

    moves: list[PointMove] = []
    for i, pt in enumerate(piece.outline):
        below = (pt.y < crotch_y - EPS) if side == "above" else (pt.y > crotch_y + EPS)
        if not below:
            continue
        share = abs(pt.y - crotch_y) / span
        dx = direction * twist_mm * share
        if abs(dx) < EPS:
            continue
        moves.append(PointMove(piece.index, i, pt, Pt(pt.x + dx, pt.y)))

    plan = EditPlan(
        intent=intent or f"twist piece {piece.index} by {twist_mm:+.1f} mm at the hem",
        moves=moves,
    )
    plan.expected["twist_mm"] = twist_mm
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


def compose(
    scene: Scene, steps: Sequence[Callable[[Scene], EditPlan]], intent: str = ""
) -> EditPlan:
    """Chain edits that touch the same points, into one atomic plan.

    "Baggy, low-rise, barrel leg" is three operations on the same vertices, so
    they cannot simply be merged -- the second has to see what the first did.
    Each step is handed the geometry as it would stand after the ones before
    it, and the result is a single plan whose moves run from the real starting
    positions to the final ones.

    One plan matters because a half-applied compound edit is worse than none:
    it is checked as a whole and committed as a whole.
    """
    if not steps:
        raise ValueError("nothing to compose")

    final: dict[tuple[int, int], PointMove] = {}
    holds: list[tuple[int, int]] = []
    frozen: list[tuple[int, int]] = []
    notes: list[str] = []
    expected: dict[str, float] = {}
    current = scene

    for step in steps:
        plan = step(current)
        notes.extend(plan.notes)
        holds.extend(plan.hold_lengths)
        frozen.extend(plan.frozen_points)
        expected.update(plan.expected)
        for m in plan.moves:
            key = (m.piece_index, m.point_index)
            origin = final[key].before if key in final else m.before
            final[key] = PointMove(
                piece_index=m.piece_index,
                point_index=m.point_index,
                before=origin,
                after=m.after,
            )
        if plan.moves:
            predicted = plan.predict(current)
            current = Scene(
                pieces=[predicted.get(p.index, p) for p in current.pieces],
                clo_version=current.clo_version,
                project=current.project,
                notes=list(current.notes),
            )

    out = EditPlan(
        intent=intent or f"{len(steps)} edits applied together",
        moves=[final[k] for k in sorted(final)],
        hold_lengths=holds,
        frozen_points=frozen,
        expected=expected,
        notes=notes,
    )
    return out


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
