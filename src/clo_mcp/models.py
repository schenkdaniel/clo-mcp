"""The scene model: what we read out of CLO and hand around internally.

The parsers here are deliberately forgiving.  CLO's JSON payloads differ
between builds, point-bearing fields turn up as either ``{"x":..,"y":..}`` or
``[x, y]``, and the published docs do not always match the shipped binary --
one audit of the surface found 25 functions present but undocumented and one
documented but absent.  So we read what is there and record what is missing
rather than asserting a shape.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any, Sequence

from .geometry import Pt, dist, polyline_length, to_points


def _parse_pt(raw: Any) -> Pt | None:
    """Read a point from either a mapping or a sequence."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        if "x" in raw and "y" in raw:
            return Pt(float(raw["x"]), float(raw["y"]))
        return None
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        return Pt(float(raw[0]), float(raw[1]))
    return None


@dataclass(frozen=True)
class Line:
    """One outline or internal line, as ``GetPatternLineInfo`` reports it."""

    index: int
    length: float
    start: Pt | None = None
    end: Pt | None = None
    mid: Pt | None = None
    orientation: str = ""
    location: str = ""
    internal: bool = False

    @staticmethod
    def from_json(obj: dict[str, Any], internal: bool = False) -> "Line":
        return Line(
            index=int(obj.get("lineIndex", obj.get("index", -1))),
            length=float(obj.get("length", 0.0)),
            start=_parse_pt(obj.get("start")),
            end=_parse_pt(obj.get("end")),
            mid=_parse_pt(obj.get("mid")),
            orientation=str(obj.get("orientation", "")),
            location=str(obj.get("location", "")),
            internal=internal,
        )


# Two points a tenth of a millimetre apart are the same point on a pattern.
LINE_MATCH_TOL_MM = 0.5

_UNSET = object()


@dataclass
class Piece:
    """A pattern piece: its outline points plus whatever metadata we could read.

    ``outline`` is the authoritative geometry.  ``lines`` is CLO's own
    segmentation of that outline, which is what seam and topstitch calls index
    against -- the two live in different index spaces, which is why
    :func:`line_point_span` exists.
    """

    index: int
    name: str = ""
    outline: list[Pt] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    seam_groups: list[int] = field(default_factory=list)
    semantic_label: str = ""
    body_region: str = ""
    fabric_index: int = -1
    arrangement: str = ""
    missing: list[str] = field(default_factory=list)
    # Worked out once per piece, then reused.
    _line_offset: Any = _UNSET
    _y_flip: Any = _UNSET
    _x_off: Any = _UNSET

    def with_moves(self, moves: dict[int, Pt]) -> "Piece":
        """A copy with the given outline points relocated.  Used to predict the
        result of an edit before committing it to CLO."""
        pts = list(self.outline)
        for i, p in moves.items():
            if not 0 <= i < len(pts):
                raise IndexError(
                    f"piece {self.index} has {len(pts)} outline points, "
                    f"no index {i}"
                )
            pts[i] = p
        # Resolve the correspondence against the *original* geometry and
        # carry the answer over. It has to be resolved first: the check runs
        # on x, and moving a point changes x, so recomputing it against the
        # edited outline would fail to find a mapping that is still correct.
        return replace(self, outline=pts, lines=list(self.lines),
                       _line_offset=self.line_index_offset(),
                       _y_flip=self.y_flip_constant(),
                       _x_off=self.x_offset())

    def line_point_span(self, line_index: int) -> list[int]:
        """Outline point indices lying along ``line_index``, in order.

        The two APIs do not share a coordinate frame. Measured on CLO
        2026.2.180: ``GetPatternLineInfo`` and ``GetPatternOutlinePoints``
        agree exactly on x, but their y axes are mirrored against a per-piece
        constant, ``y_line = C - y_outline``. Snapping a line endpoint to the
        nearest outline vertex therefore matches on x alone and returns
        nonsense -- zero-length spans, or spans belonging to a different
        line entirely.

        They are, however, in the same order: line *i* runs from outline
        point *i* to *i+1*. That is checked against x, the axis the two
        agree on, so a build that orders them differently is detected rather
        than silently mismeasured.
        """
        line = next((ln for ln in self.lines if ln.index == line_index), None)
        if line is None:
            raise KeyError(f"piece {self.index} has no line {line_index}")
        if len(self.outline) < 2:
            raise ValueError(f"piece {self.index} has no outline to walk")

        offset = self.line_index_offset()
        if offset is not None:
            position = self.lines.index(line)
            n = len(self.outline)
            start = (position + offset) % n
            return [start, (start + 1) % n]

        # No index correspondence: fall back to snapping, with the frames
        # reconciled first.
        if line.start is None or line.end is None:
            raise ValueError(
                f"line {line_index} on piece {self.index} carries no "
                "endpoints, and its lines do not correspond to its outline "
                "points, so it cannot be located"
            )
        flip = self.y_flip_constant()
        xo = self.x_offset() or 0.0
        start_pt = self._to_outline_frame(Pt(line.start.x - xo, line.start.y), flip)
        end_pt = self._to_outline_frame(Pt(line.end.x - xo, line.end.y), flip)

        i0 = min(range(len(self.outline)),
                 key=lambda i: dist(self.outline[i], start_pt))
        i1 = min(range(len(self.outline)),
                 key=lambda i: dist(self.outline[i], end_pt))
        if i0 == i1:
            return [i0]

        forward = self._walk(i0, i1, +1)
        backward = self._walk(i0, i1, -1)

        def err(span: list[int]) -> float:
            chord = polyline_length([self.outline[i] for i in span])
            return abs(chord - line.length)

        return forward if err(forward) <= err(backward) else backward

    def line_index_offset(self) -> int | None:
        """How far the line list is rotated against the outline, if at all.

        Returns the offset k such that line *i* spans outline points *i+k*
        and *i+k+1*, or None when no rotation lines them up. Checked on x,
        because that is the axis the two APIs agree on.
        """
        if self._line_offset is not _UNSET:
            return self._line_offset

        self._line_offset = None
        n = len(self.outline)
        if n < 3 or len(self.lines) != n:
            return None
        if any(ln.start is None or ln.end is None for ln in self.lines):
            return None

        xo = self.x_offset() or 0.0
        for k in range(n):
            ok = True
            for position, ln in enumerate(self.lines):
                assert ln.start is not None and ln.end is not None
                a = self.outline[(position + k) % n]
                b = self.outline[(position + k + 1) % n]
                if (abs(ln.start.x - xo - a.x) > LINE_MATCH_TOL_MM
                        or abs(ln.end.x - xo - b.x) > LINE_MATCH_TOL_MM):
                    ok = False
                    break
            if ok:
                self._line_offset = k
                return k
        return None

    def x_offset(self) -> float | None:
        """Where this piece sits in CLO's 2D window, along x.

        ``GetPatternOutlinePoints`` reports points relative to the piece's
        own bounding box. ``GetPatternLineInfo`` and ``MovePatternPoint``
        both work in the 2D window's world frame, where each piece sits
        wherever it was laid out. Measured on CLO 2026.2.180: the women's
        trouser front sits at world x = 0, which is why it looked as though
        the two APIs "agree on x"; the back panel next to it sits 411.79mm
        to the right, and every write to it landed 411.79mm out.

        The world frame does not move when the piece is edited -- only the
        bounding-box-relative numbers do -- so this is read once and stays
        valid for a whole batch of moves.

        None means there is no line data to derive it from.
        """
        if self._x_off is not _UNSET:
            return self._x_off
        self._x_off = None
        ends = [pt for ln in self.lines for pt in (ln.start, ln.end)
                if pt is not None]
        if not ends or not self.outline:
            return None

        # Every line endpoint is some outline point seen from the world
        # frame, so the offset is whichever shift lands all of them on
        # outline points. Comparing the two minimums is not enough: where a
        # line spans several points its endpoints are only a subset, and the
        # leftmost outline point need not be among them.
        xs = [pt.x for pt in self.outline]

        def misses(d: float) -> int:
            return sum(
                1 for e in ends
                if min(abs(e.x - d - x) for x in xs) > LINE_MATCH_TOL_MM
            )

        candidates = [min(e.x for e in ends) - min(xs)]
        candidates += [ends[0].x - x for x in xs]
        best = min(candidates, key=lambda d: (misses(d), abs(d)))
        if misses(best) == 0:
            self._x_off = 0.0 if abs(best) <= LINE_MATCH_TOL_MM else best
        return self._x_off

    def y_flip_constant(self) -> float | None:
        """The constant C in ``y_line = C - y_outline``, if the axes differ.

        None means the two already share a frame.
        """
        if self._y_flip is not _UNSET:
            return self._y_flip

        self._y_flip = None
        ends = [p for ln in self.lines for p in (ln.start, ln.end)
                if p is not None]
        if not ends or not self.outline:
            return None

        same = max(abs(max(p.y for p in ends) - max(p.y for p in self.outline)),
                   abs(min(p.y for p in ends) - min(p.y for p in self.outline)))
        if same <= LINE_MATCH_TOL_MM:
            return None

        # Under a mirror, the highest outline point is the lowest line point.
        candidate = max(p.y for p in self.outline) + min(p.y for p in ends)
        flipped = max(abs((candidate - max(p.y for p in self.outline))
                          - min(p.y for p in ends)),
                      abs((candidate - min(p.y for p in self.outline))
                          - max(p.y for p in ends)))
        if flipped <= LINE_MATCH_TOL_MM:
            self._y_flip = candidate
        return self._y_flip

    @staticmethod
    def _to_outline_frame(point: Pt, flip: float | None) -> Pt:
        return point if flip is None else Pt(point.x, flip - point.y)

    def _walk(self, i0: int, i1: int, step: int) -> list[int]:
        n = len(self.outline)
        span = [i0]
        i = i0
        for _ in range(n):
            i = (i + step) % n
            span.append(i)
            if i == i1:
                break
        return span

    def line_length_now(self, line_index: int) -> float:
        """Length of a line measured from the current outline points.

        After an edit CLO's cached ``length`` is stale, so anything that checks
        an edit has to measure the geometry itself.
        """
        span = self.line_point_span(line_index)
        return polyline_length([self.outline[i] for i in span])


@dataclass
class Scene:
    pieces: list[Piece] = field(default_factory=list)
    clo_version: str = "unknown"
    project: str = ""
    notes: list[str] = field(default_factory=list)

    def by_index(self, index: int) -> Piece:
        for p in self.pieces:
            if p.index == index:
                return p
        raise KeyError(f"no piece with index {index}")

    def by_name(self, name: str) -> list[Piece]:
        lowered = name.lower()
        return [p for p in self.pieces if lowered in p.name.lower()]


# --------------------------------------------------------------------------
# Parsers for the raw CLO payloads
# --------------------------------------------------------------------------

def parse_line_info(raw: str | dict[str, Any]) -> list[Line]:
    """Parse ``GetPatternLineInfo``'s JSON."""
    obj = json.loads(raw) if isinstance(raw, str) else raw
    lines = obj.get("lines") or []
    return [Line.from_json(ln) for ln in lines]


def parse_on_body_details(raw: str | dict[str, Any]) -> dict[int, dict[str, str]]:
    """Parse ``GetPatternOnBodyDetails`` into {patternIndex: {...}}.

    This is what turns "the legs" into piece indices without guessing from
    names: each entry carries a semanticLabel and a bodyRegion.
    """
    obj = json.loads(raw) if isinstance(raw, str) else raw
    out: dict[int, dict[str, str]] = {}
    for region_key in ("upperBody", "lowerBody"):
        for entry in obj.get(region_key) or []:
            try:
                idx = int(entry["patternIndex"])
            except (KeyError, TypeError, ValueError):
                continue
            out[idx] = {
                "name": str(entry.get("patternName", "")),
                "semantic_label": str(entry.get("semanticLabel", "")),
                "body_region": str(entry.get("bodyRegion", region_key)),
                "arrangement": str(entry.get("arrangementPosition", "")),
            }
    return out


def build_piece(
    index: int,
    outline_raw: Sequence[Sequence[float]],
    line_info_raw: str | dict[str, Any] | None = None,
    name: str = "",
    seam_groups: Sequence[int] = (),
    on_body: dict[str, str] | None = None,
    fabric_index: int = -1,
) -> Piece:
    missing: list[str] = []
    outline = to_points(outline_raw)

    lines: list[Line] = []
    if line_info_raw:
        try:
            lines = parse_line_info(line_info_raw)
        except (ValueError, TypeError, KeyError) as exc:
            missing.append(f"line_info unparseable: {exc}")
    else:
        missing.append("line_info")

    ob = on_body or {}
    if not ob:
        missing.append("on_body_details")

    return Piece(
        index=index,
        name=name or ob.get("name", ""),
        outline=outline,
        lines=lines,
        seam_groups=list(seam_groups),
        semantic_label=ob.get("semantic_label", ""),
        body_region=ob.get("body_region", ""),
        arrangement=ob.get("arrangement", ""),
        fabric_index=fabric_index,
        missing=missing,
    )
