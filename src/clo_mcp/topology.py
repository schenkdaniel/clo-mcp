"""Seam topology and the invariants that make an edit safe.

Why this module exists
----------------------
CLO will happily move a pattern point anywhere you ask.  It will not tell you
that you have just made the front outseam 12 mm shorter than the back one, and
the first you hear of it is a simulation that tears or a seam that refuses to
sew.  CLO's API also gives no getter for which segment is sewn to which, no
seam lengths, and no notch data -- only which *seam groups* a piece takes part
in.  So the pairing has to be inferred, and every inference here carries its
confidence so a caller can refuse to act on a guess.

The checks fall into two passes:

``check_plan``    runs on predicted geometry, before anything touches CLO.
``verify_applied`` runs on geometry re-read from CLO afterwards, because a
                  great many CLO setters return ``None`` whether they worked or
                  not, so the only honest confirmation is to measure again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Sequence

from .geometry import (
    EPS, Pt, dist, self_intersections, signed_area, width_at,
)
from .models import Piece, Scene

# A seam that is off by less than this will still sew; CLO eases the rest.
SEAM_TOL_MM = 1.0
# Below this an edge is a degenerate spike that upsets the mesher.
MIN_EDGE_MM = 0.5
# A panel narrower than this is not a garment piece any more.
MIN_WIDTH_MM = 5.0
# How far the realised area may drift from the predicted area before we say so.
AREA_DRIFT_FRAC = 0.25

BLOCK = "block"
WARN = "warn"


@dataclass(frozen=True)
class PointMove:
    piece_index: int
    point_index: int
    before: Pt
    after: Pt

    @property
    def distance(self) -> float:
        return dist(self.before, self.after)


@dataclass
class EditPlan:
    """A proposed edit, together with what must stay true if it is correct."""

    intent: str
    moves: list[PointMove] = field(default_factory=list)
    hold_lengths: list[tuple[int, int]] = field(default_factory=list)
    frozen_points: list[tuple[int, int]] = field(default_factory=list)
    expected: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def piece_indices(self) -> list[int]:
        seen: list[int] = []
        for m in self.moves:
            if m.piece_index not in seen:
                seen.append(m.piece_index)
        return seen

    def moves_for(self, piece_index: int) -> dict[int, Pt]:
        return {
            m.point_index: m.after
            for m in self.moves
            if m.piece_index == piece_index
        }

    def predict(self, scene: Scene) -> dict[int, Piece]:
        """The pieces as they would be if this plan were applied."""
        return {
            idx: scene.by_index(idx).with_moves(self.moves_for(idx))
            for idx in self.piece_indices
        }


@dataclass(frozen=True)
class SeamPair:
    group: int
    piece_a: int
    line_a: int
    piece_b: int
    line_b: int
    length_a: float
    length_b: float
    confidence: str  # "unique" when only one candidate matched, else "ambiguous"

    def involves(self, piece_index: int, line_index: int) -> bool:
        return (self.piece_a == piece_index and self.line_a == line_index) or (
            self.piece_b == piece_index and self.line_b == line_index
        )


@dataclass
class SeamModel:
    pairs: list[SeamPair] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def pairs_touching(self, piece_index: int) -> list[SeamPair]:
        return [p for p in self.pairs if piece_index in (p.piece_a, p.piece_b)]

    @property
    def ambiguous(self) -> list[SeamPair]:
        return [p for p in self.pairs if p.confidence != "unique"]


@dataclass(frozen=True)
class Violation:
    kind: str
    severity: str
    detail: str
    piece_index: int | None = None

    def __str__(self) -> str:
        where = f" (piece {self.piece_index})" if self.piece_index is not None else ""
        return f"[{self.severity}] {self.kind}{where}: {self.detail}"


def blocking(violations: Iterable[Violation]) -> list[Violation]:
    return [v for v in violations if v.severity == BLOCK]


# --------------------------------------------------------------------------
# Seam pairing
# --------------------------------------------------------------------------

def infer_seam_pairs(
    pieces: Sequence[Piece], tol_mm: float = SEAM_TOL_MM
) -> SeamModel:
    """Guess which lines are sewn to which, from shared seam groups and length.

    CLO tells us a piece belongs to seam group *g* but not which of its lines
    carries that seam.  Two pieces sharing *g* are joined somewhere, and sewn
    segments have (near) equal length, so length is the only signal available.
    A match is ``unique`` when exactly one line on the other piece is within
    tolerance; anything else is ``ambiguous`` and callers should treat it as a
    question rather than a fact.
    """
    model = SeamModel()
    if not pieces:
        return model

    groups: dict[int, list[Piece]] = {}
    for p in pieces:
        for g in p.seam_groups:
            groups.setdefault(g, []).append(p)

    for g, members in sorted(groups.items()):
        if len(members) < 2:
            model.notes.append(
                f"seam group {g} appears on only piece "
                f"{members[0].index if members else '?'}; its partner is outside "
                "the pieces supplied"
            )
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                model.pairs.extend(_match_lines(g, a, b, tol_mm, model))
    return model


def _match_lines(
    group: int, a: Piece, b: Piece, tol_mm: float, model: SeamModel
) -> list[SeamPair]:
    a_lines = [ln for ln in a.lines if not ln.internal]
    b_lines = [ln for ln in b.lines if not ln.internal]
    if not a_lines or not b_lines:
        model.notes.append(
            f"seam group {group}: no outline lines read for piece "
            f"{a.index if not a_lines else b.index}, so no pairing was attempted"
        )
        return []

    out: list[SeamPair] = []
    used_b: set[int] = set()
    # Longest lines first: they are the structural seams and the least likely
    # to collide with an unrelated line of similar length.
    for ln_a in sorted(a_lines, key=lambda l: -l.length):
        cands = [
            ln_b
            for ln_b in b_lines
            if ln_b.index not in used_b
            and abs(ln_b.length - ln_a.length) <= tol_mm
        ]
        if not cands:
            continue
        best = min(cands, key=lambda l: abs(l.length - ln_a.length))
        used_b.add(best.index)
        out.append(
            SeamPair(
                group=group,
                piece_a=a.index,
                line_a=ln_a.index,
                piece_b=b.index,
                line_b=best.index,
                length_a=ln_a.length,
                length_b=best.length,
                confidence="unique" if len(cands) == 1 else "ambiguous",
            )
        )
    return out


# --------------------------------------------------------------------------
# Mirror detection
# --------------------------------------------------------------------------

def edge_lengths(poly: Sequence[Pt]) -> list[float]:
    n = len(poly)
    return [dist(poly[i], poly[(i + 1) % n]) for i in range(n)]


def looks_mirrored(a: Piece, b: Piece, tol_mm: float = SEAM_TOL_MM) -> bool:
    """Whether two pieces are plausibly a mirrored pair.

    Structure decides it -- same point count, same edge-length multiset, same
    area magnitude -- because names are unreliable.  A matching ``_L``/``_R``
    suffix is a bonus signal, never the whole case.
    """
    if a.index == b.index:
        return False
    if len(a.outline) != len(b.outline) or len(a.outline) < 3:
        return False
    ea = sorted(edge_lengths(a.outline))
    eb = sorted(edge_lengths(b.outline))
    if any(abs(x - y) > tol_mm for x, y in zip(ea, eb)):
        return False
    area_a, area_b = abs(signed_area(a.outline)), abs(signed_area(b.outline))
    scale = max(area_a, area_b, 1.0)
    return abs(area_a - area_b) / scale <= 0.01


def find_mirror_groups(
    pieces: Sequence[Piece], tol_mm: float = SEAM_TOL_MM
) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for i in range(len(pieces)):
        for j in range(i + 1, len(pieces)):
            if looks_mirrored(pieces[i], pieces[j], tol_mm):
                out.append((pieces[i].index, pieces[j].index))
    return out


# --------------------------------------------------------------------------
# Pre-flight checks
# --------------------------------------------------------------------------

def check_plan(
    scene: Scene,
    plan: EditPlan,
    model: SeamModel | None = None,
    tol_mm: float = SEAM_TOL_MM,
) -> list[Violation]:
    """Everything we can know before touching CLO."""
    violations: list[Violation] = []
    if not plan.moves:
        return [Violation("empty_plan", WARN, "the plan moves no points")]

    try:
        predicted = plan.predict(scene)
    except (IndexError, KeyError) as exc:
        return [Violation("bad_reference", BLOCK, str(exc))]

    violations += _check_frozen(plan)
    violations += _check_stale_positions(scene, plan)

    for idx, piece in predicted.items():
        violations += _check_ring_sanity(piece)

    if model is not None:
        violations += _check_seams(scene, predicted, plan, model, tol_mm)

    violations += _check_orientation(scene, predicted)
    violations += _check_width_survives(scene, predicted)
    violations += _check_hold_lengths(scene, predicted, plan, tol_mm)
    violations += _check_mirrors(scene, plan)
    return violations


def _check_frozen(plan: EditPlan) -> list[Violation]:
    frozen = set(plan.frozen_points)
    out = []
    for m in plan.moves:
        if (m.piece_index, m.point_index) in frozen and m.distance > EPS:
            out.append(
                Violation(
                    "frozen_point_moved",
                    BLOCK,
                    f"point {m.point_index} is frozen by this plan but would "
                    f"move {m.distance:.2f} mm",
                    m.piece_index,
                )
            )
    return out


def _check_stale_positions(scene: Scene, plan: EditPlan) -> list[Violation]:
    """Each move records where it believed the point was.

    Point indices are positional, and ``DeletePoint``/``DeleteLine`` shift
    them, so a plan built before a structural edit can silently target the
    wrong vertex.  Comparing against the recorded position catches that.
    """
    out = []
    for m in plan.moves:
        piece = scene.by_index(m.piece_index)
        if not 0 <= m.point_index < len(piece.outline):
            out.append(
                Violation(
                    "bad_reference",
                    BLOCK,
                    f"point index {m.point_index} is outside piece "
                    f"{m.piece_index}'s {len(piece.outline)} points",
                    m.piece_index,
                )
            )
            continue
        actual = piece.outline[m.point_index]
        if dist(actual, m.before) > tolerance_for_staleness():
            out.append(
                Violation(
                    "stale_plan",
                    BLOCK,
                    f"point {m.point_index} is now at "
                    f"({actual.x:.2f}, {actual.y:.2f}) but the plan was built "
                    f"when it was at ({m.before.x:.2f}, {m.before.y:.2f}); "
                    "re-read the geometry and re-plan",
                    m.piece_index,
                )
            )
    return out


def tolerance_for_staleness() -> float:
    return 0.01


def _check_ring_sanity(piece: Piece) -> list[Violation]:
    out = []
    hits = self_intersections(piece.outline)
    if hits:
        shown = ", ".join(f"{i}x{j}" for i, j in hits[:4])
        more = "" if len(hits) <= 4 else f" and {len(hits) - 4} more"
        out.append(
            Violation(
                "self_intersection",
                BLOCK,
                f"the edited outline would cross itself at edge pairs {shown}{more}",
                piece.index,
            )
        )
    n = len(piece.outline)
    for i in range(n):
        d = dist(piece.outline[i], piece.outline[(i + 1) % n])
        if d < MIN_EDGE_MM:
            out.append(
                Violation(
                    "edge_collapse",
                    BLOCK,
                    f"edge {i} would be {d:.3f} mm long, under the "
                    f"{MIN_EDGE_MM} mm floor",
                    piece.index,
                )
            )
    if abs(signed_area(piece.outline)) < EPS:
        out.append(
            Violation(
                "degenerate_piece", BLOCK, "the edited outline encloses no area",
                piece.index,
            )
        )
    return out


def _check_seams(
    scene: Scene,
    predicted: dict[int, Piece],
    plan: EditPlan,
    model: SeamModel,
    tol_mm: float,
) -> list[Violation]:
    """Check that both halves of every touched seam change by the same amount.

    We compare *deltas*, not absolute lengths.  CLO reports a line's true
    curved length while we can only sum chords between outline points, so the
    two numbers differ by a systematic bias that varies with how curved the
    line is.  Comparing absolutes would flag every curved seam as broken.  What
    actually has to hold is that if one side of a seam grows by 4 mm, so does
    the other -- and that survives any fixed measurement bias.
    """
    out: list[Violation] = []
    empty: dict[int, Piece] = {}
    for pair in model.pairs:
        a_before = _measure(empty, scene, pair.piece_a, pair.line_a)
        b_before = _measure(empty, scene, pair.piece_b, pair.line_b)
        a_after = _measure(predicted, scene, pair.piece_a, pair.line_a)
        b_after = _measure(predicted, scene, pair.piece_b, pair.line_b)
        if None in (a_before, b_before, a_after, b_after):
            out.append(
                Violation(
                    "seam_unverifiable",
                    WARN,
                    f"seam group {pair.group} between pieces {pair.piece_a} and "
                    f"{pair.piece_b} could not be measured, so its length "
                    "equality was not checked",
                    pair.piece_a,
                )
            )
            continue

        da = a_after - a_before
        db = b_after - b_before
        if abs(da) <= tolerance_for_staleness() and abs(db) <= tolerance_for_staleness():
            continue

        skew = abs(da - db)
        if skew > tol_mm:
            sev = BLOCK if pair.confidence == "unique" else WARN
            out.append(
                Violation(
                    "seam_length_mismatch",
                    sev,
                    f"seam group {pair.group}: piece {pair.piece_a} line "
                    f"{pair.line_a} would change by {da:+.2f} mm but piece "
                    f"{pair.piece_b} line {pair.line_b} by {db:+.2f} mm "
                    f"-- the two sides would differ by {skew:.2f} mm and the "
                    f"seam will not close (pairing confidence: {pair.confidence})",
                    pair.piece_a,
                )
            )
        elif pair.confidence != "unique":
            out.append(
                Violation(
                    "ambiguous_seam_touched",
                    WARN,
                    f"seam group {pair.group} pairing between pieces "
                    f"{pair.piece_a} and {pair.piece_b} was inferred from "
                    f"length alone; both sides change by about {da:+.2f} mm so "
                    "the seam should still close, but confirm it is the seam "
                    "you meant",
                    pair.piece_a,
                )
            )
    return out


def _measure(
    predicted: dict[int, Piece], scene: Scene, piece_index: int, line_index: int
) -> float | None:
    piece = predicted.get(piece_index)
    if piece is None:
        try:
            piece = scene.by_index(piece_index)
        except KeyError:
            return None
    try:
        return piece.line_length_now(line_index)
    except (KeyError, ValueError):
        return None


def _check_hold_lengths(
    scene: Scene,
    predicted: dict[int, Piece],
    plan: EditPlan,
    tol_mm: float,
) -> list[Violation]:
    out = []
    for piece_index, line_index in plan.hold_lengths:
        try:
            before = scene.by_index(piece_index).line_length_now(line_index)
        except (KeyError, ValueError) as exc:
            out.append(
                Violation(
                    "unmeasurable_line",
                    WARN,
                    f"line {line_index} was declared fixed but cannot be "
                    f"measured: {exc}",
                    piece_index,
                )
            )
            continue
        after = _measure(predicted, scene, piece_index, line_index)
        if after is None:
            continue
        if abs(after - before) > tol_mm:
            out.append(
                Violation(
                    "hold_length_changed",
                    BLOCK,
                    f"line {line_index} was declared fixed at {before:.2f} mm "
                    f"but would become {after:.2f} mm",
                    piece_index,
                )
            )
    return out


def _check_mirrors(scene: Scene, plan: EditPlan) -> list[Violation]:
    """A mirrored pair must be edited together or the garment goes lopsided."""
    out = []
    edited = set(plan.piece_indices)
    for a, b in find_mirror_groups(scene.pieces):
        if (a in edited) != (b in edited):
            missed = b if a in edited else a
            out.append(
                Violation(
                    "mirror_asymmetry",
                    WARN,
                    f"piece {missed} looks like the mirror of piece "
                    f"{a if a in edited else b} but is not in this plan; the "
                    "two sides would no longer match",
                    missed,
                )
            )
    return out


def _check_orientation(
    scene: Scene, predicted: dict[int, Piece]
) -> list[Violation]:
    """Catch a piece turned inside out.

    Pull a panel in by more than its own width and the two side chains swap
    places.  The result is still a perfectly simple polygon -- no edge crosses
    any other -- so the self-intersection check passes it, but the piece now
    winds the other way and is mirrored, which is not what anyone asked for.
    The sign of the signed area is what gives it away.
    """
    out = []
    for idx, after in predicted.items():
        try:
            before = scene.by_index(idx)
        except KeyError:
            continue
        a0, a1 = signed_area(before.outline), signed_area(after.outline)
        if abs(a0) < EPS or abs(a1) < EPS:
            continue
        if (a0 > 0) != (a1 > 0):
            out.append(
                Violation(
                    "orientation_flipped",
                    BLOCK,
                    "the edit would turn the piece inside out -- the change is "
                    "larger than the piece itself, so its two sides crossed "
                    "over each other",
                    idx,
                )
            )
    return out


def _check_width_survives(
    scene: Scene, predicted: dict[int, Piece]
) -> list[Violation]:
    """Refuse an edit that leaves a piece with no width left to speak of.

    A piece's width varies with height, so a change that is comfortable at the
    hip can wipe out the hem.  Width is piecewise-linear between vertices, so
    its extremes sit at vertex heights -- sampling every vertex y is exact and
    costs nothing at pattern scale.
    """
    out = []
    for idx, after in predicted.items():
        try:
            before = scene.by_index(idx)
        except KeyError:
            continue
        heights = sorted({round(p.y, 6) for p in before.outline})
        worst: tuple[float, float, float] | None = None
        for y in heights:
            w0 = width_at(before.outline, y)
            w1 = width_at(after.outline, y)
            if w0 is None or w1 is None:
                continue
            # Only a sample the edit actually narrowed can be exhausted.
            # Every piece with a pointed corner measures zero width at that
            # corner's height, before and after, so testing w1 alone blocks
            # every widening plan on an ordinary trouser panel with the
            # nonsense "0.0 mm wide, down from 0.0 mm".
            if w1 >= w0 - EPS:
                continue
            if w1 < MIN_WIDTH_MM and (worst is None or w1 < worst[2]):
                worst = (y, w0, w1)
        if worst is not None:
            y, w0, w1 = worst
            out.append(
                Violation(
                    "width_exhausted",
                    BLOCK,
                    f"at height {y:.0f} mm the piece would be {w1:.1f} mm wide, "
                    f"down from {w0:.1f} mm -- there is not that much width to "
                    "take out there",
                    idx,
                )
            )
    return out


# --------------------------------------------------------------------------
# Post-apply verification
# --------------------------------------------------------------------------

def verify_applied(
    before: Scene,
    after: Scene,
    plan: EditPlan,
    tol_mm: float = SEAM_TOL_MM,
    origin_shift: dict[int, tuple[float, float]] | None = None,
) -> list[Violation]:
    """Confirm CLO actually did what the plan said.

    Many CLO setters report nothing on failure, so a plan that "succeeded" may
    have changed nothing at all.  We measure the result instead of trusting it.

    ``origin_shift`` carries the per-piece translation the caller applied to
    the plan before writing, because CLO renormalises every piece so its
    bounding box starts at the origin. Without it a correct edit whose plan
    reached a negative coordinate reports every single point as misplaced by
    the same amount -- the shape is right and the origin moved under it.
    """
    origin_shift = origin_shift or {}

    # Reported coordinates are relative to the piece's bounding box, and
    # that box follows curved edges, not just corner points. So a correct
    # edit can come back with every point of a panel off by the same small
    # amount -- 1.68mm on the trouser back -- because a curve now bulges
    # slightly further than it did. That is the box moving, not the shape.
    # Measure the shift each piece has in common, across all of its points,
    # and judge each point against that rather than against zero. Using
    # every point keeps one genuinely misplaced point from hiding itself.
    planned: dict[int, dict[int, Pt]] = {}
    for m in plan.moves:
        planned.setdefault(m.piece_index, {})[m.point_index] = m.after
    common: dict[int, tuple[float, float]] = {}
    for piece_index, targets in planned.items():
        try:
            was, now = before.by_index(piece_index), after.by_index(piece_index)
        except KeyError:
            continue
        if len(was.outline) != len(now.outline) or not now.outline:
            continue
        sx, sy = origin_shift.get(piece_index, (0.0, 0.0))
        rx, ry = [], []
        for i, landed_pt in enumerate(now.outline):
            want = targets.get(i, was.outline[i])
            rx.append(landed_pt.x - (want.x - sx))
            ry.append(landed_pt.y - (want.y - sy))
        rx.sort(); ry.sort()
        common[piece_index] = (rx[len(rx) // 2], ry[len(ry) // 2])
    out: list[Violation] = []
    moved_any = False
    for m in plan.moves:
        try:
            piece = after.by_index(m.piece_index)
        except KeyError:
            out.append(
                Violation(
                    "piece_vanished",
                    BLOCK,
                    f"piece {m.piece_index} is no longer in the scene",
                    m.piece_index,
                )
            )
            continue
        if not 0 <= m.point_index < len(piece.outline):
            out.append(
                Violation(
                    "point_count_changed",
                    BLOCK,
                    f"piece {m.piece_index} now has {len(piece.outline)} points; "
                    f"point {m.point_index} is gone",
                    m.piece_index,
                )
            )
            continue
        landed = piece.outline[m.point_index]
        dx, dy = origin_shift.get(m.piece_index, (0.0, 0.0))
        cx, cy = common.get(m.piece_index, (0.0, 0.0))
        expected = Pt(m.after.x - dx + cx, m.after.y - dy + cy)
        err = dist(landed, expected)
        if err > tol_mm:
            out.append(
                Violation(
                    "move_not_applied",
                    BLOCK,
                    f"point {m.point_index} should be at "
                    f"({expected.x:.2f}, {expected.y:.2f}) but is at "
                    f"({landed.x:.2f}, {landed.y:.2f}), off by {err:.2f} mm",
                    m.piece_index,
                )
            )
        elif m.distance > EPS:
            moved_any = True

    if plan.moves and not moved_any and not out:
        out.append(
            Violation(
                "no_op",
                BLOCK,
                "every move reported success but nothing in the geometry "
                "changed; CLO silently ignored the edit",
            )
        )

    landed_pieces: dict[int, Piece] = {}
    for idx in plan.piece_indices:
        try:
            landed_pieces[idx] = after.by_index(idx)
        except KeyError:
            continue
    for piece in landed_pieces.values():
        out += _check_ring_sanity(piece)
    out += _check_orientation(before, landed_pieces)
    out += _check_width_survives(before, landed_pieces)

    expected_delta = plan.expected.get("area_delta_mm2")
    if expected_delta:
        for idx in plan.piece_indices:
            try:
                a0 = abs(signed_area(before.by_index(idx).outline))
                a1 = abs(signed_area(after.by_index(idx).outline))
            except KeyError:
                continue
            got = a1 - a0
            if abs(got - expected_delta) > abs(expected_delta) * AREA_DRIFT_FRAC:
                out.append(
                    Violation(
                        "area_drift",
                        WARN,
                        f"expected an area change near {expected_delta:.0f} mm^2 "
                        f"but measured {got:.0f} mm^2",
                        idx,
                    )
                )
    return out


# --------------------------------------------------------------------------
# Serialisation
#
# A plan crosses the tool boundary twice: once when it is proposed for review
# and once when it is applied.  It has to survive the round trip exactly --
# including the positions each move was built against, which is what makes the
# staleness check possible.
# --------------------------------------------------------------------------

def plan_to_dict(plan: EditPlan) -> dict:
    return {
        "intent": plan.intent,
        "moves": [
            {
                "piece": m.piece_index,
                "point": m.point_index,
                "from": [m.before.x, m.before.y],
                "to": [m.after.x, m.after.y],
            }
            for m in plan.moves
        ],
        "hold_lengths": [list(x) for x in plan.hold_lengths],
        "frozen_points": [list(x) for x in plan.frozen_points],
        "expected": dict(plan.expected),
        "notes": list(plan.notes),
    }


def plan_from_dict(raw: dict) -> EditPlan:
    moves = [
        PointMove(
            piece_index=int(m["piece"]),
            point_index=int(m["point"]),
            before=Pt(float(m["from"][0]), float(m["from"][1])),
            after=Pt(float(m["to"][0]), float(m["to"][1])),
        )
        for m in raw.get("moves", [])
    ]
    return EditPlan(
        intent=str(raw.get("intent", "")),
        moves=moves,
        hold_lengths=[(int(a), int(b)) for a, b in raw.get("hold_lengths", [])],
        frozen_points=[(int(a), int(b)) for a, b in raw.get("frozen_points", [])],
        expected={str(k): float(v) for k, v in (raw.get("expected") or {}).items()},
        notes=list(raw.get("notes", [])),
    )


def violations_to_list(violations: Iterable[Violation]) -> list[dict]:
    return [
        {
            "kind": v.kind,
            "severity": v.severity,
            "detail": v.detail,
            "piece": v.piece_index,
        }
        for v in violations
    ]
