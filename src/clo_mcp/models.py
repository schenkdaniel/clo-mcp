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

from .geometry import EPS, Pt, dist, polyline_length, to_points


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
        return replace(self, outline=pts, lines=list(self.lines))

    def line_point_span(self, line_index: int) -> list[int]:
        """Outline point indices lying along ``line_index``, in order.

        CLO hands out line endpoints as coordinates, not as point indices, so
        the bridge has to be built here.  We snap the line's endpoints to the
        nearest outline vertices and then walk the ring -- choosing the
        direction whose chord length better matches the length CLO reported for
        that line, which makes CLO's own number the tie-breaker rather than a
        guess about winding.
        """
        line = next((ln for ln in self.lines if ln.index == line_index), None)
        if line is None:
            raise KeyError(f"piece {self.index} has no line {line_index}")
        if line.start is None or line.end is None:
            raise ValueError(
                f"line {line_index} on piece {self.index} carries no endpoints; "
                "this build's GetPatternLineInfo did not report them"
            )
        if len(self.outline) < 2:
            raise ValueError(f"piece {self.index} has no outline to walk")

        i0 = min(range(len(self.outline)), key=lambda i: dist(self.outline[i], line.start))
        i1 = min(range(len(self.outline)), key=lambda i: dist(self.outline[i], line.end))
        if i0 == i1:
            return [i0]

        forward = self._walk(i0, i1, +1)
        backward = self._walk(i0, i1, -1)

        def err(span: list[int]) -> float:
            chord = polyline_length([self.outline[i] for i in span])
            return abs(chord - line.length)

        return forward if err(forward) <= err(backward) else backward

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
