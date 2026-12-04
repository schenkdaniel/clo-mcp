"""Drafted pieces, the seams between them, and checking a draft holds up.

The payoff of authoring a pattern rather than reading one back from CLO: the
seam map is *declared*, not inferred. When editing an existing garment the
pairings have to be guessed from shared seam groups and matching lengths,
which on a trouser leg is genuinely ambiguous. Here we know which edge sews
to which because we said so, and a draft can be checked exactly before
anything is created.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..geometry import Pt, polyline_length, self_intersections, signed_area

# A seam this far out will still close; CLO eases the remainder.
SEAM_TOL_MM = 1.0
MIN_EDGE_MM = 0.5


@dataclass
class DraftedPiece:
    """One pattern piece: a closed outline plus named edges along it.

    ``edges`` maps an edge name to the outline indices it spans, in order.
    That is what lets a seam be declared between ``front.shoulder`` and
    ``back.shoulder`` and then measured.
    """

    name: str
    outline: list[Pt]
    edges: dict[str, list[int]] = field(default_factory=dict)
    cut_on_fold: bool = False
    note: str = ""

    def edge_points(self, edge: str) -> list[Pt]:
        if edge not in self.edges:
            raise KeyError(
                f"piece {self.name!r} has no edge {edge!r}; it has: "
                f"{', '.join(sorted(self.edges))}"
            )
        return [self.outline[i] for i in self.edges[edge]]

    def edge_length(self, edge: str) -> float:
        return polyline_length(self.edge_points(edge))

    def to_clo_points(self) -> list[list[float]]:
        """The shape ``CreatePatternWithPoints`` wants.

        The third element is CLO's curve-type flag; 0 means a straight run to
        the next point. Curves are already sampled into points here, so every
        flag is 0 and CLO cannot reinterpret a control point differently from
        the geometry the draft was checked against.
        """
        return [[p.x, p.y, 0] for p in self.outline]

    def bounds(self) -> tuple[float, float, float, float]:
        xs = [p.x for p in self.outline]
        ys = [p.y for p in self.outline]
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class SeamDeclaration:
    """Which edges sew to which.

    Both sides are lists because a seam is not always one edge to one edge: a
    sleeve cap sets into the front *and* back armscyes together, and it is
    their combined length it has to match.

    ``ease_mm`` is how much longer the ``a`` side is meant to be. A sleeve cap
    carries positive ease so it can be eased into the armscye; a seam that
    should match exactly carries zero.
    """

    name: str
    a: list[tuple[str, str]]
    b: list[tuple[str, str]]
    ease_mm: float = 0.0
    note: str = ""


@dataclass
class DraftedBlock:
    """A set of pieces, the seams between them, and how it was drafted."""

    name: str
    pieces: dict[str, DraftedPiece] = field(default_factory=dict)
    seams: list[SeamDeclaration] = field(default_factory=list)
    meta: dict[str, object] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def piece(self, name: str) -> DraftedPiece:
        if name not in self.pieces:
            raise KeyError(
                f"no piece {name!r} in block {self.name!r}; it has: "
                f"{', '.join(sorted(self.pieces))}"
            )
        return self.pieces[name]

    def seam_lengths(self, seam: SeamDeclaration) -> tuple[float, float]:
        a = sum(self.piece(p).edge_length(e) for p, e in seam.a)
        b = sum(self.piece(p).edge_length(e) for p, e in seam.b)
        return a, b

    def validate(self, tol_mm: float = SEAM_TOL_MM) -> list[str]:
        """Everything that would make this draft fail to sew or simulate.

        This is the quality gate that makes parametric drafting workable
        without pattern-making knowledge: a draft whose seams match will set
        together cleanly, and one whose sleeve cap is 15 mm short of its
        armscye will not, and says so here instead of in the 3D window.
        """
        problems: list[str] = []

        for name, piece in sorted(self.pieces.items()):
            if len(piece.outline) < 3:
                problems.append(f"{name}: only {len(piece.outline)} points")
                continue
            if abs(signed_area(piece.outline)) < 1.0:
                problems.append(f"{name}: outline encloses no area")
            hits = self_intersections(piece.outline)
            if hits:
                problems.append(
                    f"{name}: outline crosses itself at edge pairs "
                    + ", ".join(f"{i}x{j}" for i, j in hits[:3])
                )
            n = len(piece.outline)
            for i in range(n):
                a, b = piece.outline[i], piece.outline[(i + 1) % n]
                d = ((a.x - b.x) ** 2 + (a.y - b.y) ** 2) ** 0.5
                if d < MIN_EDGE_MM:
                    problems.append(
                        f"{name}: edge {i} is {d:.3f} mm, under the "
                        f"{MIN_EDGE_MM} mm floor"
                    )
                    break
            for edge, idxs in sorted(piece.edges.items()):
                bad = [i for i in idxs if not 0 <= i < n]
                if bad:
                    problems.append(
                        f"{name}.{edge}: refers to points {bad} outside the "
                        f"outline's {n}"
                    )

        for seam in self.seams:
            try:
                a_len, b_len = self.seam_lengths(seam)
            except KeyError as exc:
                problems.append(f"seam {seam.name!r}: {exc}")
                continue
            expected = b_len + seam.ease_mm
            gap = a_len - expected
            if abs(gap) > tol_mm:
                problems.append(
                    f"seam {seam.name!r}: "
                    f"{self._describe(seam.a)} is {a_len:.1f} mm but "
                    f"{self._describe(seam.b)} is {b_len:.1f} mm"
                    + (f" plus {seam.ease_mm:.1f} mm ease" if seam.ease_mm else "")
                    + f" -- off by {gap:+.1f} mm, so it will not close"
                )
        return problems

    @staticmethod
    def _describe(side: list[tuple[str, str]]) -> str:
        return " + ".join(f"{p}.{e}" for p, e in side)

    def summary(self) -> dict[str, object]:
        out: dict[str, object] = {
            "block": self.name,
            "pieces": {},
            "seams": [],
        }
        for name, piece in sorted(self.pieces.items()):
            min_x, min_y, max_x, max_y = piece.bounds()
            out["pieces"][name] = {  # type: ignore[index]
                "points": len(piece.outline),
                "width_mm": round(max_x - min_x, 1),
                "height_mm": round(max_y - min_y, 1),
                "cut_on_fold": piece.cut_on_fold,
                "edges": {
                    e: round(piece.edge_length(e), 1) for e in sorted(piece.edges)
                },
            }
        for seam in self.seams:
            a_len, b_len = self.seam_lengths(seam)
            out["seams"].append({  # type: ignore[union-attr]
                "name": seam.name,
                "a": self._describe(seam.a),
                "b": self._describe(seam.b),
                "a_mm": round(a_len, 1),
                "b_mm": round(b_len, 1),
                "ease_mm": seam.ease_mm,
                "matches": abs(a_len - (b_len + seam.ease_mm)) <= SEAM_TOL_MM,
            })
        out["meta"] = dict(self.meta)
        if self.notes:
            out["notes"] = list(self.notes)
        return out


class OutlineBuilder:
    """Accumulate a closed outline while recording where each edge sits.

    Curves arrive already sampled and include both endpoints, so a shared
    corner would otherwise land in the list twice and read as a zero-length
    edge. Adjoining runs are welded instead.
    """

    def __init__(self) -> None:
        self.points: list[Pt] = []
        self.edges: dict[str, list[int]] = {}

    def add(self, name: str, run: list[Pt]) -> None:
        if len(run) < 2:
            raise ValueError(f"edge {name!r} needs at least two points")
        if name in self.edges:
            raise ValueError(f"edge {name!r} added twice")
        if self.points and _same(self.points[-1], run[0]):
            start = len(self.points) - 1
            self.points.extend(run[1:])
        else:
            start = len(self.points)
            self.points.extend(run)
        self.edges[name] = list(range(start, len(self.points)))

    def close(self, name: str) -> None:
        """Declare the final edge, running from the last point back to the first."""
        if not self.points:
            raise ValueError("nothing to close")
        if _same(self.points[-1], self.points[0]):
            # The last run already landed on the start point; drop the
            # duplicate so the ring does not carry a zero-length edge.
            self.points.pop()
            for edge, idxs in self.edges.items():
                self.edges[edge] = [
                    0 if i == len(self.points) else i for i in idxs
                ]
        self.edges[name] = [len(self.points) - 1, 0]

    def finish(self, name: str, **kwargs) -> DraftedPiece:
        return DraftedPiece(
            name=name, outline=list(self.points), edges=dict(self.edges), **kwargs
        )


def _same(a: Pt, b: Pt, tol: float = 1e-6) -> bool:
    return abs(a.x - b.x) <= tol and abs(a.y - b.y) <= tol
