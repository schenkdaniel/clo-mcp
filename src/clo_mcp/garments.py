"""Whole garments drafted from a body, ready to create, sew and place.

``drafting`` holds blocks: foundations a pattern cutter works from. This
module holds garments -- a brief, a skirt, a tank, a tee, a dress -- described
completely enough that a builder can create the pieces in CLO, sew them, put
them on the avatar and drape them without anyone choosing a line index.

Three things were learnt the hard way on CLO 2026.2.180 and are fixed here
rather than left to whoever drafts next:

* every named edge is one CLO line. Corners are straight points (type 0) and
  a curve's interior points are spline points (type 2), which do not start a
  new line, so ``edge index == line index``.
* every piece is wound anticlockwise as seen from outside the garment. Two
  pieces wound the same way always meet running in opposite directions along
  a shared seam, so every seam is sewn (forward, backward) and nothing has to
  be worked out per seam.
* a piece is placed by the height of its top edge on a body cylinder, not by
  a named point, because the named points suit one piece height each.

Nothing here talks to CLO; it is plain geometry and fully testable offline.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable

XY = tuple[float, float]

SEAM_TOL_MM = 2.0
MIN_EDGE_MM = 5.0


# --------------------------------------------------------------------------
# The body
# --------------------------------------------------------------------------

@dataclass
class Body:
    """Barefoot measurements in millimetres. Defaults are CLO's FV2.1 Mia."""

    height: float = 1755.0
    bust: float = 814.0
    underbust: float = 662.0
    waist: float = 608.0
    high_hip: float = 805.0
    low_hip: float = 953.0
    thigh: float = 553.0
    mid_thigh: float = 449.0
    knee: float = 343.0
    calf: float = 334.0
    ankle: float = 210.0
    bicep: float = 257.0
    wrist: float = 141.0
    armhole: float = 384.0
    neck_base: float = 355.0
    across_shoulder: float = 377.0
    arm_length: float = 589.0
    front_rise: float = 321.0
    total_rise: float = 739.0
    hps_h: float = 1500.0          # high point of shoulder, at the neck
    shoulder_h: float = 1455.0     # shoulder tip
    apex_h: float = 1290.0
    underbust_h: float = 1235.0
    waist_h: float = 1142.0
    high_hip_h: float = 1011.0
    low_hip_h: float = 879.0
    crotch_h: float = 841.0
    mid_thigh_h: float = 663.0
    knee_h: float = 483.0
    calf_h: float = 333.0
    ankle_h: float = 86.0
    source: str = "default (FV2.1 Mia)"

    # CLO's measurement name -> field here.
    _CLO_NAMES = {
        "HEIGHT_Total": "height", "CIRCUMFERENCE_Bust": "bust",
        "CIRCUMFERENCE_UnderBust": "underbust", "CIRCUMFERENCE_Waist": "waist",
        "CIRCUMFERENCE_HighHip": "high_hip", "CIRCUMFERENCE_LowHip": "low_hip",
        "CIRCUMFERENCE_Thigh": "thigh", "CIRCUMFERENCE_MidThigh": "mid_thigh",
        "CIRCUMFERENCE_Knee": "knee", "CIRCUMFERENCE_Calf": "calf",
        "CIRCUMFERENCE_Ankle": "ankle", "CIRCUMFERENCE_Bicep": "bicep",
        "CIRCUMFERENCE_Wrist": "wrist", "CIRCUMFERENCE_Armhole": "armhole",
        "CIRCUMFERENCE_NeckBase": "neck_base",
        "LENGTH_AcrossShoulder": "across_shoulder", "LENGTH_Arm": "arm_length",
        "LENGTH_Front_Rise": "front_rise", "LENGTH_Total_Rise": "total_rise",
        "HEIGHT_HPS": "hps_h", "HEIGHT_Shoulder": "shoulder_h",
        "HEIGHT_APEX": "apex_h", "HEIGHT_UnderBust": "underbust_h",
        "HEIGHT_Waist": "waist_h", "HEIGHT_HighHip": "high_hip_h",
        "HEIGHT_LowHip": "low_hip_h", "HEIGHT_Crotch": "crotch_h",
        "HEIGHT_MidThigh": "mid_thigh_h", "HEIGHT_Knee": "knee_h",
        "HEIGHT_Calf": "calf_h", "HEIGHT_Ankle": "ankle_h",
    }
    _REPR = re.compile(r"measurementName='(\w+)'.*?value=([-\d.eE]+)")

    @classmethod
    def from_clo(cls, measurements: Any) -> "Body":
        """Build from what ``GetAvatarMeasurements`` returned.

        The bridge hands the measurement objects over as their repr strings,
        so that is what is parsed. Anything CLO does not report keeps the
        default.
        """
        body = cls()
        found = 0
        for item in measurements or []:
            if isinstance(item, dict):
                name, value = item.get("measurementName"), item.get("value")
            else:
                m = cls._REPR.search(str(item))
                name, value = (m.group(1), m.group(2)) if m else (None, None)
            attr = cls._CLO_NAMES.get(str(name))
            if attr is None or value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number > 0:
                setattr(body, attr, number)
                found += 1
        if found:
            body.source = f"avatar ({found} measurements read)"
        return body

    @property
    def back_rise(self) -> float:
        return self.total_rise - self.front_rise

    def girth_below_waist(self, drop: float) -> float:
        """Body circumference ``drop`` mm below the natural waist."""
        d1 = self.waist_h - self.high_hip_h
        d2 = self.waist_h - self.low_hip_h
        if drop <= 0:
            return self.waist
        if drop <= d1:
            return self.waist + (self.high_hip - self.waist) * drop / d1
        if drop <= d2:
            return self.high_hip + (self.low_hip - self.high_hip) * (drop - d1) / (d2 - d1)
        return self.low_hip


# --------------------------------------------------------------------------
# The description of a garment
# --------------------------------------------------------------------------

@dataclass
class Edge:
    """One edge of a piece: where it starts, and any curve points along it.

    The edge runs from ``start`` to the next edge's ``start``.
    """

    name: str
    start: XY
    curve: list[XY] = field(default_factory=list)


@dataclass
class Placement:
    """Where a piece goes on the avatar before draping.

    ``cylinder`` is any arrangement point on the wanted body part; it only
    selects the part. ``around`` is the position round that part in percent
    (on the torso 50 is centre front and 0 centre back). ``top_h`` is the
    barefoot height of the piece's top edge.
    """

    cylinder: str
    around: int | None      # None keeps the named point's own position
    top_h: float
    offset: int = 50
    # Flat pieces stand clear of the body instead of wrapping the part. A
    # panel wider than the part it is placed on (a trouser front on a leg)
    # has to be flat, or its far edge starts inside the body and the drape
    # never frees it.
    flat: bool = False


@dataclass
class Piece:
    name: str
    edges: list[Edge]
    placement: Placement

    def corners(self) -> list[XY]:
        return [e.start for e in self.edges]

    def edge_index(self, name: str) -> int:
        for i, e in enumerate(self.edges):
            if e.name == name:
                return i
        raise KeyError(
            f"piece {self.name!r} has no edge {name!r}; it has: "
            + ", ".join(e.name for e in self.edges))

    def edge_path(self, name: str) -> list[XY]:
        i = self.edge_index(name)
        nxt = self.edges[(i + 1) % len(self.edges)].start
        return [self.edges[i].start, *self.edges[i].curve, nxt]

    def edge_length(self, name: str) -> float:
        return _length(self.edge_path(name))

    def outline(self) -> list[XY]:
        out: list[XY] = []
        for e in self.edges:
            out.append(e.start)
            out.extend(e.curve)
        return out

    def bounds(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.outline()]
        ys = [p[1] for p in self.outline()]
        return min(xs), min(ys), max(xs), max(ys)

    @property
    def width(self) -> float:
        b = self.bounds()
        return b[2] - b[0]

    @property
    def height(self) -> float:
        b = self.bounds()
        return b[3] - b[1]

    def clo_points(self, dx: float = 0.0, dy: float = 0.0) -> list[list[float]]:
        """Points for ``CreatePatternWithPoints``: corners 0, curve points 2."""
        out: list[list[float]] = []
        for e in self.edges:
            out.append([round(e.start[0] + dx, 3), round(e.start[1] + dy, 3), 0])
            out.extend([round(x + dx, 3), round(y + dy, 3), 2] for x, y in e.curve)
        return out


@dataclass
class Seam:
    a: tuple[str, str]
    b: tuple[str, str]
    ease_mm: float = 0.0     # how much longer side a is meant to be
    note: str = ""
    # Sew only part of side a, as fractions along the edge. This is how one
    # long edge (a waistband) is sewn to several shorter ones in turn.
    a_span: tuple[float, float] | None = None

    def a_fraction(self) -> float:
        return 1.0 if self.a_span is None else self.a_span[1] - self.a_span[0]


@dataclass
class Patch:
    """A rectangle sewn flat onto a piece on three sides: a patch pocket."""

    name: str
    on: str
    x: float          # bottom-left corner, in the host piece's coordinates
    y: float
    width: float
    height: float


@dataclass
class Elastic:
    piece: str
    edge: str
    ratio: int = 80          # finished length as a percentage of the cut edge


@dataclass
class Garment:
    kind: str
    pieces: list[Piece]
    seams: list[Seam]
    elastics: list[Elastic] = field(default_factory=list)
    fabric: str = "knit_jersey"
    options: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # Lowest barefoot height the garment's top may end up at and still count
    # as being worn. Below it, the drape fell.
    worn_above_h: float = 0.0
    patches: list[Patch] = field(default_factory=list)

    def piece(self, name: str) -> Piece:
        for p in self.pieces:
            if p.name == name:
                return p
        raise KeyError(f"no piece {name!r}; there are: "
                       + ", ".join(p.name for p in self.pieces))

    def validate(self) -> list[str]:
        """Everything that would stop this creating, sewing or draping."""
        problems: list[str] = []
        names = [p.name for p in self.pieces]
        if len(set(names)) != len(names):
            problems.append("two pieces share a name")
        for p in self.pieces:
            outline = p.outline()
            if len(p.edges) < 3:
                problems.append(f"{p.name}: needs at least three edges")
                continue
            if len({e.name for e in p.edges}) != len(p.edges):
                problems.append(f"{p.name}: two edges share a name")
            area = _signed_area(outline)
            if abs(area) < 100.0:
                problems.append(f"{p.name}: outline encloses no area")
            elif area < 0:
                problems.append(
                    f"{p.name}: outline is wound clockwise; every piece must "
                    "run anticlockwise so seams can be sewn without working "
                    "out a direction for each")
            for e in p.edges:
                if p.edge_length(e.name) < MIN_EDGE_MM:
                    problems.append(
                        f"{p.name}.{e.name}: only {p.edge_length(e.name):.1f} mm long")
            if _self_crossing(outline):
                problems.append(f"{p.name}: outline crosses itself")
        for s in self.seams:
            try:
                la = self.piece(s.a[0]).edge_length(s.a[1]) * s.a_fraction()
                lb = self.piece(s.b[0]).edge_length(s.b[1])
            except KeyError as exc:
                problems.append(f"seam {s.a} to {s.b}: {exc.args[0]}")
                continue
            if s.a_span is not None and not 0.0 <= s.a_span[0] < s.a_span[1] <= 1.0:
                problems.append(f"seam {s.a[0]}.{s.a[1]}: span {s.a_span} is "
                                "not a rising pair of fractions within 0..1")
            gap = la - (lb + s.ease_mm)
            if abs(gap) > SEAM_TOL_MM:
                problems.append(
                    f"seam {s.a[0]}.{s.a[1]} ({la:.1f} mm) to "
                    f"{s.b[0]}.{s.b[1]} ({lb:.1f} mm) is off by {gap:+.1f} mm")
        for el in self.elastics:
            try:
                self.piece(el.piece).edge_index(el.edge)
            except KeyError as exc:
                problems.append(f"elastic: {exc.args[0]}")
        for patch in self.patches:
            try:
                x0, y0, x1, y1 = self.piece(patch.on).bounds()
            except KeyError as exc:
                problems.append(f"patch {patch.name}: {exc.args[0]}")
                continue
            if not (x0 < patch.x and patch.x + patch.width < x1
                    and y0 < patch.y and patch.y + patch.height < y1):
                problems.append(f"patch {patch.name} does not fit on {patch.on}")
        return problems

    def summary(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "options": dict(self.options),
            "fabric": self.fabric,
            "pieces": {
                p.name: {
                    "width_mm": round(p.width, 1),
                    "height_mm": round(p.height, 1),
                    "edges": {e.name: round(p.edge_length(e.name), 1)
                              for e in p.edges},
                } for p in self.pieces
            },
            "seams": [
                {"a": f"{s.a[0]}.{s.a[1]}", "b": f"{s.b[0]}.{s.b[1]}",
                 "a_mm": round(self.piece(s.a[0]).edge_length(s.a[1]) * s.a_fraction(), 1),
                 "b_mm": round(self.piece(s.b[0]).edge_length(s.b[1]), 1)}
                for s in self.seams
            ],
            "elastic": [f"{e.piece}.{e.edge} to {e.ratio}%" for e in self.elastics],
            "patches": [f"{p.name} on {p.on}" for p in self.patches],
            "notes": list(self.notes),
        }


def garment_from_dict(spec: dict[str, Any]) -> Garment:
    """Build a Garment from plain data, for a garment no recipe covers.

    ``{"kind": "...", "fabric": "...", "pieces": [{"name", "edges": [{"name",
    "start": [x, y], "curve": [[x, y], ...]}], "place": {"cylinder", "around",
    "top_h", "offset"}}], "seams": [{"a": "piece.edge", "b": "piece.edge"}],
    "elastic": [{"piece", "edge", "ratio"}]}``
    """
    def ref(text: str) -> tuple[str, str]:
        piece, _, edge = str(text).partition(".")
        if not edge:
            raise ValueError(f"a seam side is written piece.edge, not {text!r}")
        return piece, edge

    pieces = []
    for p in spec.get("pieces") or []:
        place = p.get("place") or {}
        pieces.append(Piece(
            name=str(p["name"]),
            edges=[Edge(str(e["name"]), (float(e["start"][0]), float(e["start"][1])),
                        [(float(x), float(y)) for x, y in e.get("curve") or []])
                   for e in p["edges"]],
            placement=Placement(
                cylinder=str(place.get("cylinder", "Body_Front_Center_5")),
                around=(None if place.get("around", 50) is None
                        else int(place.get("around", 50))),
                top_h=float(place.get("top_h", 1100.0)),
                offset=int(place.get("offset", 50)),
                flat=bool(place.get("flat", False))),
        ))
    seams = [Seam(ref(s["a"]), ref(s["b"]), float(s.get("ease_mm", 0.0)),
                  a_span=(tuple(float(v) for v in s["a_span"])  # type: ignore[arg-type]
                          if s.get("a_span") else None))
             for s in spec.get("seams") or []]
    patches = [Patch(str(q["name"]), str(q["on"]), float(q["x"]), float(q["y"]),
                     float(q["width"]), float(q["height"]))
               for q in spec.get("patches") or []]
    elastics = [Elastic(str(e["piece"]), str(e["edge"]), int(e.get("ratio", 80)))
                for e in spec.get("elastic") or []]
    if not pieces:
        raise ValueError("a garment needs at least one piece")
    return Garment(kind=str(spec.get("kind", "custom")), pieces=pieces,
                   seams=seams, elastics=elastics,
                   fabric=str(spec.get("fabric", "knit_jersey")),
                   options=dict(spec.get("options") or {}), patches=patches,
                   worn_above_h=float(spec.get("worn_above_h", 0.0)))


# --------------------------------------------------------------------------
# Geometry helpers
# --------------------------------------------------------------------------

def _length(path: list[XY]) -> float:
    return sum(math.dist(path[i], path[i + 1]) for i in range(len(path) - 1))


def _signed_area(pts: list[XY]) -> float:
    n = len(pts)
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]
                     for i in range(n))


def _self_crossing(pts: list[XY]) -> bool:
    def ccw(a: XY, b: XY, c: XY) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if (j + 1) % n == i:
                continue
            c, d = pts[j], pts[(j + 1) % n]
            if (ccw(a, b, c) * ccw(a, b, d) < 0) and (ccw(c, d, a) * ccw(c, d, b) < 0):
                return True
    return False


def _quad(p0: XY, c: XY, p1: XY, n: int = 4) -> list[XY]:
    """Interior points of a quadratic Bezier, endpoints excluded."""
    out = []
    for i in range(1, n + 1):
        t = i / (n + 1)
        u = 1 - t
        out.append((u * u * p0[0] + 2 * u * t * c[0] + t * t * p1[0],
                    u * u * p0[1] + 2 * u * t * c[1] + t * t * p1[1]))
    return out


def _mirror(points: list[XY]) -> list[XY]:
    return [(-x, y) for x, y in points]


def _symmetric_piece(name: str, right: list[tuple[str, XY, list[XY]]],
                     top: tuple[str, list[XY], XY],
                     bottom_name: str, placement: Placement) -> Piece:
    """A piece symmetric about x = 0, from its right-hand edges.

    ``right`` lists the edges up the right side, bottom to top, each as
    (name, start, curve). ``top`` is the edge across the top from right to
    left as (name, curve, start). The left edges are generated running back
    down, named with ``_r`` swapped for ``_l``, and the bottom edge closes
    the ring left to right -- so the piece is wound anticlockwise.
    """
    top_name, top_curve, top_start = top
    first = right[0][1]
    edges = [Edge(bottom_name, (-first[0], first[1]))]
    edges += [Edge(n, start, list(curve)) for n, start, curve in right]
    edges.append(Edge(top_name, top_start, list(top_curve)))
    ends = [e[1] for e in right[1:]] + [top_start]
    for (edge_name, _start, curve), end in reversed(list(zip(right, ends))):
        left = edge_name[:-2] + "_l" if edge_name.endswith("_r") else edge_name + "_l"
        edges.append(Edge(left, (-end[0], end[1]), _mirror(list(reversed(curve)))))
    return Piece(name, edges, placement)


# --------------------------------------------------------------------------
# What the words mean
# --------------------------------------------------------------------------

Recipe = Callable[[Body, dict[str, Any]], Garment]

# kind -> {phrase: options it sets}. Phrases are matched whole, longest first.
VOCABULARY: dict[str, dict[str, dict[str, Any]]] = {
    "brief": {
        "high waisted": {"front_drop_mm": 30}, "high rise": {"front_drop_mm": 30},
        "mid rise": {"front_drop_mm": 80},
        "low rise": {"front_drop_mm": 126}, "low waisted": {"front_drop_mm": 126},
        "very low": {"front_drop_mm": 236, "side_mm": 12},
        "ultra low": {"front_drop_mm": 236, "side_mm": 12},
        "thong": {"back": "thong"}, "g-string": {"back": "thong", "side_mm": 10},
        "cheeky": {"back": "cheeky"}, "bikini": {"back": "bikini"},
        "full": {"back": "full"}, "string": {"side_mm": 10},
    },
    "skirt": {
        "micro": {"length": "micro"}, "mini": {"length": "mini"},
        "knee": {"length": "knee"}, "midi": {"length": "midi"},
        "maxi": {"length": "maxi"},
        "pencil": {"shape": "pencil"}, "straight": {"shape": "straight"},
        "a-line": {"shape": "a-line"}, "a line": {"shape": "a-line"},
        "flared": {"shape": "flared"}, "full": {"shape": "flared"},
        "low rise": {"drop_mm": 80}, "low waisted": {"drop_mm": 80},
        "very low": {"drop_mm": 140},
        "high waisted": {"drop_mm": 0},
    },
    "top": {
        "cropped": {"length": "crop"}, "crop": {"length": "crop"},
        "waist length": {"length": "waist"}, "hip length": {"length": "hip"},
        "tunic": {"length": "tunic"}, "longline": {"length": "tunic"},
        "fitted": {"fit": "fitted"}, "tight": {"fit": "fitted"},
        "regular": {"fit": "regular"}, "relaxed": {"fit": "relaxed"},
        "oversized": {"fit": "oversized"}, "baggy": {"fit": "oversized"},
        "boxy": {"fit": "relaxed", "waist_shaping": False},
        "scoop": {"neck_depth_mm": 170, "neck_width_mm": 200},
        "high neck": {"neck_depth_mm": 70, "neck_width_mm": 160},
        "crew": {"neck_depth_mm": 80, "neck_width_mm": 170},
        "deep": {"neck_depth_mm": 230}, "plunge": {"neck_depth_mm": 280},
        "wide neck": {"neck_width_mm": 260}, "boat neck": {"neck_width_mm": 280, "neck_depth_mm": 40},
        "thin strap": {"strap_mm": 25}, "spaghetti": {"strap_mm": 15},
        "wide strap": {"strap_mm": 80},
        "sleeveless": {"sleeve": "none"}, "tank": {"sleeve": "none"},
        "cap sleeve": {"sleeve": "cap"}, "short sleeve": {"sleeve": "short"},
        "elbow sleeve": {"sleeve": "elbow"}, "long sleeve": {"sleeve": "long"},
    },
    "dress": {
        "micro": {"length": "micro"}, "mini": {"length": "mini"},
        "knee": {"length": "knee"}, "midi": {"length": "midi"},
        "maxi": {"length": "maxi"},
        "bodycon": {"shape": "bodycon", "fit": "fitted"},
        "shift": {"shape": "shift", "fit": "regular"},
        "a-line": {"shape": "a-line"}, "a line": {"shape": "a-line"},
        "flared": {"shape": "flared"},
        "slip": {"strap_mm": 15, "neck_depth_mm": 200, "neck_width_mm": 220},
    },
    "shorts": {
        "micro": {"inseam_mm": 30}, "hot pants": {"inseam_mm": 30},
        "short": {"inseam_mm": 80}, "mid thigh": {"inseam_mm": 150},
        "bermuda": {"inseam_mm": 300}, "knee": {"inseam_mm": 340},
        "back pockets": {"back_pockets": True}, "pockets": {"back_pockets": True},
        "elastic waist": {"waistband_mm": 0}, "no waistband": {"waistband_mm": 0},
    },
    "trousers": {
        "cropped": {"length": "cropped"}, "ankle": {"length": "ankle"},
        "full length": {"length": "full"},
        "skinny": {"leg": "skinny"}, "slim": {"leg": "slim"},
        "straight": {"leg": "straight"}, "wide": {"leg": "wide"},
        "wide leg": {"leg": "wide"}, "baggy": {"ease_mm": 140, "leg?": "baggy"},
        "barrel": {"leg": "barrel"}, "slight barrel": {"leg": "slight barrel"},
        "flared": {"leg": "flared"},
        "bootcut": {"leg": "flared"},
        "back pockets": {"back_pockets": True}, "pockets": {"back_pockets": True},
        "no pockets": {"back_pockets": False},
        "elastic waist": {"waistband_mm": 0}, "no waistband": {"waistband_mm": 0},
        "slight twist": {"twist_mm": 12}, "slight s twist": {"twist_mm": 12},
        "s twist": {"twist_mm": 20},
        "twisted": {"twist_mm": 25}, "twist": {"twist_mm": 20},
        "twisted seam": {"twist_mm": 25},
    },
}
# Lower-body words shared by shorts and trousers.
for _kind in ("shorts", "trousers"):
    VOCABULARY[_kind].update({
        "high waisted": {"drop_mm": 0}, "high rise": {"drop_mm": 0},
        "mid rise": {"drop_mm": 50},
        "low rise": {"drop_mm": 100}, "low waisted": {"drop_mm": 100},
        "very low": {"drop_mm": 150}, "ultra low": {"drop_mm": 150},
        "fitted": {"ease_mm": 20}, "relaxed": {"ease_mm": 80},
        "oversized": {"ease_mm": 160},
    })
# A dress understands everything a top does about its upper half.
for _phrase, _opts in VOCABULARY["top"].items():
    if _phrase not in ("cropped", "crop", "waist length", "hip length", "tunic",
                       "longline"):
        VOCABULARY["dress"].setdefault(_phrase, _opts)

ALIASES = {
    "thong": ("brief", {"back": "thong"}),
    "g-string": ("brief", {"back": "thong", "side_mm": 10}),
    "knickers": ("brief", {}), "panties": ("brief", {}), "underwear": ("brief", {}),
    "bikini bottom": ("brief", {"back": "bikini"}), "briefs": ("brief", {}),
    "skirt": ("skirt", {}), "miniskirt": ("skirt", {"length": "mini"}),
    "mini skirt": ("skirt", {"length": "mini"}),
    "pencil skirt": ("skirt", {"shape": "pencil", "length": "knee"}),
    "tank": ("top", {"sleeve": "none"}), "tank top": ("top", {"sleeve": "none"}),
    "vest": ("top", {"sleeve": "none"}), "camisole": ("top", {"sleeve": "none", "strap_mm": 15}),
    "cami": ("top", {"sleeve": "none", "strap_mm": 15}),
    "crop top": ("top", {"sleeve": "none", "length": "crop"}),
    "top": ("top", {}), "tee": ("top", {"sleeve": "short"}),
    "t-shirt": ("top", {"sleeve": "short"}), "tshirt": ("top", {"sleeve": "short"}),
    "long sleeve tee": ("top", {"sleeve": "long"}),
    "dress": ("dress", {}), "slip dress": ("dress", {"strap_mm": 15, "neck_depth_mm": 200,
                                                     "neck_width_mm": 220}),
    "shorts": ("shorts", {}), "hot pants": ("shorts", {"inseam_mm": 30}),
    "trousers": ("trousers", {}), "pants": ("trousers", {}),
    "jeans": ("trousers", {"fabric": "denim", "back_pockets": True}),
    "leggings": ("trousers", {"leg": "skinny", "ease_mm": -40, "fabric": "knit_jersey"}),
}


def resolve_kind(kind: str) -> tuple[str, dict[str, Any]]:
    key = kind.strip().lower()
    if key in RECIPES:
        return key, {}
    if key in ALIASES:
        base, opts = ALIASES[key]
        return base, dict(opts)
    raise ValueError(
        f"no recipe for {kind!r}. Known: {', '.join(sorted(set(RECIPES) | set(ALIASES)))}. "
        "For anything else, describe the pieces and seams to clo_build_garment.")


def resolve_style(kind: str, style: str | list[str] | None) -> tuple[dict[str, Any], list[str]]:
    """Turn a designer's words into options. Returns (options, words not understood)."""
    if not style:
        return {}, []
    text = " ".join(style) if isinstance(style, (list, tuple)) else str(style)
    text = " " + re.sub(r"[,;/]+", " ", text.lower()).strip() + " "
    text = re.sub(r"\s+", " ", text)
    for joined, apart in (("lowrise", "low rise"), ("highrise", "high rise"),
                          ("midrise", "mid rise"), ("low-rise", "low rise"),
                          ("high-rise", "high rise"), ("mid-rise", "mid rise"),
                          ("wide-leg", "wide leg"), ("s-twist", "s twist")):
        text = text.replace(joined, apart)
    words = VOCABULARY.get(kind, {})
    options: dict[str, Any] = {}
    soft: dict[str, Any] = {}
    for phrase in sorted(words, key=len, reverse=True):
        token = f" {phrase} "
        if token in text:
            for key, value in words[phrase].items():
                # A key ending in "?" is what the word implies unless
                # another word says otherwise: "baggy" means a baggy leg,
                # but "baggy barrel" is a barrel leg cut baggy.
                if key.endswith("?"):
                    soft[key[:-1]] = value
                else:
                    options[key] = value
            text = text.replace(token, " ")
    for key, value in soft.items():
        options.setdefault(key, value)
    filler = {"and", "with", "a", "the", "very", "slightly", "slight", "bit", "of", "style", "seam",
              "rise", "waisted", "cut", "length", "fit", "leg", "neck", "sleeve"}
    unknown = [w for w in text.split() if w not in filler]
    return options, unknown


# --------------------------------------------------------------------------
# Recipes
# --------------------------------------------------------------------------

def brief(body: Body, options: dict[str, Any]) -> Garment:
    """A brief or thong: front, back, two side seams and a crotch seam."""
    o = {"front_drop_mm": 126.0, "back": "bikini", "side_mm": 20.0,
         "crotch_mm": 45.0, "band_stretch": 0.83, "elastic": False,
         "fabric": "knit_jersey", **options}
    notes: list[str] = []
    front_drop = float(o["front_drop_mm"])
    # Past a low rise the back stays up: a band that drops as far behind as
    # in front sits below the fullest part of the seat and nothing holds it.
    back_drop = min(front_drop, 150.0 + max(0.0, front_drop - 150.0) * 0.4)
    front_h = body.front_rise - front_drop
    if front_h < 80.0:
        notes.append(
            f"front asked for {front_h:.0f} mm tall; held at 80 mm, the least "
            "that drapes cleanly with the straps cut in one with the front")
        front_h = 80.0
    back_h = max(body.back_rise - back_drop, front_h + 60.0)
    girth = body.girth_below_waist((front_drop + back_drop) / 2.0)
    half = girth * float(o["band_stretch"]) / 4.0     # half of one panel's band
    side = float(o["side_mm"])
    cr = float(o["crotch_mm"]) / 2.0
    fullness = {"thong": 0.06, "cheeky": 0.3, "bikini": 0.55, "full": 0.8}
    if o["back"] not in fullness:
        raise ValueError(f"back is one of {', '.join(fullness)}, not {o['back']!r}")

    def panel(name: str, h: float, k: float, around: int, top_h: float) -> Piece:
        ctrl = (cr + k * (half - cr), 0.73 * (h - side))
        right = [("leg_r", (cr, 0.0), [ctrl]),
                 ("side_r", (half, h - side), [])]
        return _symmetric_piece(
            name, right, ("waist", [], (half, h)), "crotch",
            Placement("Body_Front_Center_5", around, top_h))

    # Height the band sits at: the crotch plus the panel's own height is an
    # over-estimate (the cloth also runs under the body), which is the right
    # side to err on -- the drape pulls a high start down, not a low one up.
    front = panel("front", front_h, 0.17, 50, body.waist_h - front_drop + 20.0)
    back = panel("back", back_h, fullness[o["back"]], 0, body.waist_h - back_drop + 20.0)
    seams = [Seam(("front", "crotch"), ("back", "crotch")),
             Seam(("front", "side_r"), ("back", "side_l")),
             Seam(("front", "side_l"), ("back", "side_r"))]
    elastics = []
    if o["elastic"]:
        # The band is already cut shorter than the body. Elastic on top of
        # that tightens it further and it rides up about 20 mm.
        elastics = [Elastic("front", "waist", 92), Elastic("back", "waist", 92)]
    return Garment("brief", [front, back], seams, elastics, str(o["fabric"]), o,
                   notes, worn_above_h=body.crotch_h * 0.9)


_SKIRT_LENGTHS = ("micro", "mini", "knee", "midi", "maxi")


def _hem_height(body: Body, length: Any) -> float:
    """Barefoot height of a hem named by a word, or a length below the waist."""
    table = {
        "micro": body.crotch_h - 60.0,
        "mini": (body.crotch_h + body.mid_thigh_h) / 2.0 - 20.0,
        "knee": body.knee_h + 20.0,
        "midi": (body.knee_h + body.ankle_h) / 2.0 + 40.0,
        "maxi": body.ankle_h + 20.0,
    }
    if isinstance(length, str):
        if length not in table:
            raise ValueError(f"length is one of {', '.join(table)} or a number of mm")
        return table[length]
    return body.waist_h - float(length)


def skirt(body: Body, options: dict[str, Any]) -> Garment:
    """A two-panel skirt with shaped side seams and an elastic waist."""
    o = {"length": "mini", "shape": "a-line", "drop_mm": 20.0, "hip_ease_mm": 30.0,
         "elastic": True, "fabric": "twill", **options}
    drop = float(o["drop_mm"])
    top_h = body.waist_h - drop
    hem_h = _hem_height(body, o["length"])
    length = top_h - hem_h
    if length < 150.0:
        raise ValueError(f"that leaves a skirt {length:.0f} mm long; lower the hem or raise the waist")
    waist_w = body.girth_below_waist(drop) / 2.0
    hip_w = (body.low_hip + float(o["hip_ease_mm"])) / 2.0
    hip_y = length - (top_h - body.low_hip_h)       # hip line, measured up from the hem
    below = max(hip_y, 0.0)
    flare = {"pencil": -0.06, "straight": 0.0, "a-line": 0.22, "flared": 0.55}
    if o["shape"] not in flare:
        raise ValueError(f"shape is one of {', '.join(flare)}, not {o['shape']!r}")
    hem_w = hip_w + 2.0 * flare[o["shape"]] * below
    hem_w = max(hem_w, hip_w * 0.86)

    def panel(name: str, around: int) -> Piece:
        curve: list[XY] = []
        if hip_y > 40.0:
            curve = [(hip_w / 2.0, hip_y)]
        else:
            # Shorter than the hip depth: the hem is the widest line.
            pass
        hw = hem_w / 2.0 if hip_y > 40.0 else max(hem_w, hip_w) / 2.0
        right = [("side_r", (hw, 0.0), curve)]
        return _symmetric_piece(name, right, ("waist", [], (waist_w / 2.0, length)),
                                "hem", Placement("Body_Front_Center_5", around, top_h + 10.0))

    front, back = panel("front", 50), panel("back", 0)
    seams = [Seam(("front", "side_r"), ("back", "side_l")),
             Seam(("front", "side_l"), ("back", "side_r"))]
    elastics = ([Elastic("front", "waist", 94), Elastic("back", "waist", 94)]
                if o["elastic"] else [])
    return Garment("skirt", [front, back], seams, elastics, str(o["fabric"]), o,
                   worn_above_h=body.low_hip_h)


_FIT_EASE = {"fitted": -50.0, "regular": 40.0, "relaxed": 120.0, "oversized": 260.0}
_SLEEVES = {"none": 0.0, "cap": 60.0, "short": 180.0, "elbow": 300.0, "long": None}


def _torso(body: Body, o: dict[str, Any], hem_h: float, hem_extra: float,
           kind: str) -> tuple[list[Piece], list[Seam], dict[str, float]]:
    """Front and back of anything hung from the shoulders."""
    if o["fit"] not in _FIT_EASE:
        raise ValueError(f"fit is one of {', '.join(_FIT_EASE)}, not {o['fit']!r}")
    ease = _FIT_EASE[o["fit"]] + float(o.get("ease_mm", 0.0))
    sleeved = o.get("sleeve", "none") != "none"
    length = body.hps_h - hem_h
    neck_w = float(o["neck_width_mm"])
    if sleeved:
        # A set-in sleeve needs the shoulder seam to reach the shoulder tip.
        shoulder_x = body.across_shoulder / 2.0 + (ease > 100.0) * 30.0
    else:
        shoulder_x = neck_w / 2.0 + float(o["strap_mm"])
    shoulder_x = max(shoulder_x, neck_w / 2.0 + 12.0)
    slope = (body.hps_h - body.shoulder_h) / max(body.across_shoulder / 2.0 - 60.0, 60.0)
    shoulder_y = length - slope * (shoulder_x - neck_w / 2.0)
    if sleeved:
        # Deep enough that the armhole is as long as the arm is round.
        underarm_h = body.shoulder_h - body.armhole / 2.0 - 10.0 - (ease > 100.0) * 30.0
    else:
        underarm_h = body.apex_h + 30.0 - (ease > 100.0) * 30.0
    y_ua = length - (body.hps_h - underarm_h)
    if y_ua < 80.0:
        # A hem at or above the underarm leaves no side seam. Take it down
        # to the shortest that still has one.
        length += 80.0 - y_ua
        shoulder_y += 80.0 - y_ua
        y_ua = 80.0
    bust_w = (body.bust + ease) / 2.0
    if bust_w / 2.0 < shoulder_x + 5.0 and not sleeved:
        shoulder_x = bust_w / 2.0 - 5.0
        shoulder_y = length - slope * (shoulder_x - neck_w / 2.0)
    shaping = bool(o.get("waist_shaping", True)) and ease < 100.0
    waist_w = (body.waist + ease + 40.0) / 2.0 if shaping else bust_w
    hip_w = max((body.low_hip + ease + 30.0) / 2.0, waist_w) if shaping else max(
        bust_w, (body.low_hip + 40.0) / 2.0)
    y_waist = length - (body.hps_h - body.waist_h)
    y_hip = length - (body.hps_h - body.low_hip_h)

    # Width at the hem: follow the body down to wherever the hem falls.
    if y_hip >= 0:           # hem at or below the hip
        hem_w = hip_w + hem_extra
    elif y_waist > 0:        # hem between waist and hip
        t = y_waist / (y_waist - y_hip)
        hem_w = waist_w + (hip_w - waist_w) * t + hem_extra
    else:                    # hem above the waist
        t = min(max(y_ua / (y_ua - y_waist), 0.0), 1.0)
        hem_w = bust_w + (waist_w - bust_w) * t + hem_extra
    side_curve: list[XY] = []
    if y_hip > 40.0:
        side_curve.append((hip_w / 2.0, y_hip))
    if y_waist > 40.0 and y_ua - y_waist > 40.0:
        side_curve.append((waist_w / 2.0, y_waist))

    def panel(name: str, neck_depth: float, around: int) -> Piece:
        under = (bust_w / 2.0, y_ua)
        tip = (shoulder_x, shoulder_y)
        neck_pt = (neck_w / 2.0, length)
        scye = _quad(under, (shoulder_x - 8.0, y_ua + 10.0), tip, 3)
        right = [("side_r", (hem_w / 2.0, 0.0), list(side_curve)),
                 ("armhole_r", under, scye),
                 ("shoulder_r", tip, [])]
        neck = _quad(neck_pt, (0.0, length - 2.0 * neck_depth),
                     (-neck_pt[0], neck_pt[1]), 5)
        return _symmetric_piece(name, right, ("neck", neck, neck_pt), "hem",
                                Placement("Body_Front_Center_5", around,
                                          body.hps_h + 15.0))

    front = panel("front", float(o["neck_depth_mm"]), 50)
    back = panel("back", float(o.get("back_neck_depth_mm", 30.0)), 0)
    seams = [Seam(("front", "side_r"), ("back", "side_l")),
             Seam(("front", "side_l"), ("back", "side_r")),
             Seam(("front", "shoulder_r"), ("back", "shoulder_l")),
             Seam(("front", "shoulder_l"), ("back", "shoulder_r"))]
    dims = {"armhole_mm": front.edge_length("armhole_r"), "underarm_h": underarm_h,
            "shoulder_x": shoulder_x, "ease": ease}
    return [front, back], seams, dims


def _sleeves(body: Body, o: dict[str, Any], dims: dict[str, float]
             ) -> tuple[list[Piece], list[Seam]]:
    """Two set-in sleeves, each cap split at the shoulder point.

    The cap is drawn to the armhole's own length, front half and back half,
    so the two cap seams close exactly.
    """
    kind = o["sleeve"]
    if kind not in _SLEEVES:
        raise ValueError(f"sleeve is one of {', '.join(_SLEEVES)}, not {kind!r}")
    length = _SLEEVES[kind]
    if length is None:
        length = body.arm_length - 10.0
    scye = dims["armhole_mm"]
    bicep_w = body.bicep + max(dims["ease"], 0.0) * 0.5 + 50.0
    # Half the sleeve's width has to be shorter than the armhole it sews to,
    # or no cap can join them.
    half = min(bicep_w / 2.0, scye * 0.85)
    # The straight line from underarm to crown is cut 4% short of the
    # armhole; bowing the cap outwards makes up the rest.
    cap_h = math.sqrt((scye * 0.96) ** 2 - half ** 2)
    # The hem follows the arm: just over the bicep when short, just over
    # the wrist when long.
    taper = min(length / max(body.arm_length, 1.0), 1.0)
    upper = body.bicep + 40.0 + max(dims["ease"], 0.0) * 0.4
    hem_half = min((upper + (body.wrist + 60.0 - upper) * taper) / 2.0, half)

    def fitted_cap() -> list[XY]:
        start, crown = (half, length), (0.0, length + cap_h)
        chord = math.dist(start, crown)
        nx, ny = cap_h / chord, half / chord          # outward normal
        mid = ((start[0] + crown[0]) / 2.0, (start[1] + crown[1]) / 2.0)
        lo, hi = 0.0, chord
        pts: list[XY] = []
        for _ in range(40):
            bow = (lo + hi) / 2.0
            ctrl = (mid[0] + nx * bow, mid[1] + ny * bow)
            pts = _quad(start, ctrl, crown, 4)
            if _length([start, *pts, crown]) < scye:
                lo = bow
            else:
                hi = bow
        return pts

    right_curve = fitted_cap()                 # from underarm up to the crown

    def sleeve(name: str, cylinder: str) -> Piece:
        edges = [
            Edge("hem", (-hem_half, 0.0)),
            Edge("under_r", (hem_half, 0.0)),
            Edge("cap_r", (half, length), list(right_curve)),
            Edge("cap_l", (0.0, length + cap_h), _mirror(list(reversed(right_curve)))),
            Edge("under_l", (-half, length)),
        ]
        return Piece(name, edges, Placement(cylinder, None, body.shoulder_h + 20.0, 60))

    left = sleeve("sleeve_l", "Arm_Outside_1_L")
    right = sleeve("sleeve_r", "Arm_Outside_1_R")
    seams = [
        # Seen from outside, the wearer's left sleeve has the front of the
        # garment on its left-hand (-x) side, and the right sleeve mirrors it.
        Seam(("sleeve_l", "cap_l"), ("front", "armhole_r")),
        Seam(("sleeve_l", "cap_r"), ("back", "armhole_l")),
        Seam(("sleeve_l", "under_r"), ("sleeve_l", "under_l")),
        Seam(("sleeve_r", "cap_r"), ("front", "armhole_l")),
        Seam(("sleeve_r", "cap_l"), ("back", "armhole_r")),
        Seam(("sleeve_r", "under_r"), ("sleeve_r", "under_l")),
    ]
    return [left, right], seams


def top(body: Body, options: dict[str, Any]) -> Garment:
    """A tank, camisole or tee: front, back, and sleeves if asked for."""
    o = {"length": "hip", "fit": "fitted", "sleeve": "none",
         "neck_depth_mm": 130.0, "neck_width_mm": 190.0, "strap_mm": 60.0,
         "fabric": "knit_jersey", **options}
    hems = {"crop": body.underbust_h - 30.0, "waist": body.waist_h - 20.0,
            "hip": body.high_hip_h - 30.0, "tunic": body.low_hip_h - 60.0}
    if isinstance(o["length"], str):
        if o["length"] not in hems:
            raise ValueError(f"length is one of {', '.join(hems)} or a number of mm")
        hem_h = hems[o["length"]]
    else:
        hem_h = body.hps_h - float(o["length"])
    pieces, seams, dims = _torso(body, o, hem_h, 0.0, "top")
    if o["sleeve"] != "none":
        more_pieces, more_seams = _sleeves(body, o, dims)
        pieces += more_pieces
        seams += more_seams
    return Garment("top", pieces, seams, [], str(o["fabric"]), o,
                   worn_above_h=body.waist_h)


def dress(body: Body, options: dict[str, Any]) -> Garment:
    """A dress cut in one from shoulder to hem."""
    o = {"length": "knee", "shape": "a-line", "fit": "fitted", "sleeve": "none",
         "neck_depth_mm": 150.0, "neck_width_mm": 200.0, "strap_mm": 50.0,
         "fabric": "knit_jersey", **options}
    hem_h = _hem_height(body, o["length"]) if isinstance(o["length"], str) else (
        body.hps_h - float(o["length"]))
    below_hip = max(body.low_hip_h - hem_h, 0.0)
    flare = {"bodycon": -0.05, "shift": 0.0, "a-line": 0.2, "flared": 0.5}
    if o["shape"] not in flare:
        raise ValueError(f"shape is one of {', '.join(flare)}, not {o['shape']!r}")
    pieces, seams, dims = _torso(body, o, hem_h, 2.0 * flare[o["shape"]] * below_hip,
                                 "dress")
    if o["sleeve"] != "none":
        more_pieces, more_seams = _sleeves(body, o, dims)
        pieces += more_pieces
        seams += more_seams
    return Garment("dress", pieces, seams, [], str(o["fabric"]), o,
                   worn_above_h=body.waist_h)


_LEGS = {  # (knee ease, hem ease) over the body's knee and ankle, full girth
    "skinny": (10.0, 20.0), "slim": (70.0, 150.0), "straight": (150.0, 290.0),
    "wide": (260.0, 460.0), "baggy": (340.0, 480.0),
    "barrel": (360.0, 220.0), "slight barrel": (280.0, 230.0),
    "flared": (60.0, 330.0),
}


def _legs(body: Body, o: dict[str, Any], hem_h: float, kind: str) -> Garment:
    """Four leg panels: shorts or trousers, with an elastic waist.

    Each panel is one leg's front or back. The crotch curve is cut into the
    centre edge, the two legs join down centre front and centre back, and
    each leg closes along its inseam and outseam.
    """
    drop = float(o["drop_mm"])
    ease = float(o["ease_mm"])
    top_h = body.waist_h - drop
    # The crotch seam has to be at least as long as the body's own rise
    # between the two waist points, or a woven cuts into the body at the
    # front. 15 mm of clearance left it about 35 mm short on FV2.1 Mia.
    crotch_h = body.crotch_h - float(o.get("crotch_ease_mm", 40.0))
    rise = top_h - crotch_h
    length = top_h - hem_h
    inseam = length - rise
    if inseam < 20.0:
        raise ValueError("that hem is at or above the crotch; lower it")
    waist_q = body.girth_below_waist(drop) / 4.0
    hip_q = (body.low_hip + ease) / 4.0
    thigh_w = hip_q + body.low_hip / 14.0          # one panel at the crotch line
    leg = _LEGS.get(str(o.get("leg", "straight")))
    if leg is None:
        raise ValueError(f"leg is one of {', '.join(_LEGS)}, not {o.get('leg')!r}")
    knee_len = crotch_h - body.knee_h              # crotch line down to the knee
    if inseam > knee_len + 60.0:
        knee_w = (body.knee + leg[0] + ease * 0.5) / 2.0
        hem_w = (body.ankle + leg[1] + ease * 0.5) / 2.0
    else:
        knee_w = None
        t = inseam / max(knee_len, 1.0)
        hem_w = thigh_w - (thigh_w - (body.knee + leg[0] + ease * 0.5) / 2.0) * t * 0.8

    twist = float(o.get("twist_mm", 0.0))

    def panel(name: str, ext: float, around: int | None, cylinder: str, flip: bool,
              turn: float = 0.0) -> Piece:
        """One leg panel, outseam on the right. ``flip`` mirrors it."""
        y_cr = inseam                                  # crotch line
        y_knee = inseam - knee_len
        x_side = hip_q                                 # outseam at the hip
        x_centre = 0.0
        fork = (x_centre - ext, y_cr)                  # crotch point
        mid = (x_side + fork[0]) / 2.0                 # leg centre line
        # A twisted leg: the hem is turned on the leg so the outseam swings
        # to the front and the inseam to the back as they go down. The front
        # panel's hem slides towards its inseam and the back panel's towards
        # its outseam, half as far at the knee.
        hem_l, hem_r = (mid - hem_w / 2.0 + turn, 0.0), (mid + hem_w / 2.0 + turn, 0.0)
        out_curve: list[XY] = []
        in_curve: list[XY] = []
        if knee_w is not None and y_knee > 40.0:
            out_curve.append((mid + knee_w / 2.0 + turn / 2.0, y_knee))
            in_curve.append((mid - knee_w / 2.0 + turn / 2.0, y_knee))
        y_hip = length - (top_h - body.low_hip_h)
        out_curve.append((x_side, max(y_hip, y_cr + 10.0)))
        waist_l = (x_centre, length)
        waist_r = (x_centre + waist_q, length)
        centre_curve = _quad(waist_l, (x_centre, y_cr + ext * 0.15), fork, 3)
        edges = [
            Edge("hem", hem_l),
            Edge("outseam", hem_r, out_curve),
            Edge("waist", waist_r),
            Edge("centre", waist_l, centre_curve),
            Edge("inseam", fork, list(reversed(in_curve))),
        ]
        if flip:
            # Mirror in x and reverse the order to stay anticlockwise.
            mirrored = []
            n = len(edges)
            starts = [e.start for e in edges]
            for i in range(n - 1, -1, -1):
                e = edges[i]
                end = starts[(i + 1) % n]
                mirrored.append(Edge(e.name, (-end[0], end[1]),
                                     _mirror(list(reversed(e.curve)))))
            # Start the ring at the hem for a tidy line order.
            k = next(i for i, e in enumerate(mirrored) if e.name == "hem")
            edges = mirrored[k:] + mirrored[:k]
        return Piece(name, edges, Placement(cylinder, around, top_h + 15.0,
                                            offset=100, flat=True))

    front_ext = body.low_hip / 20.0
    back_ext = body.low_hip / 11.0
    # Seen from outside: on the front, the wearer's left leg is on the right.
    pieces = [
        panel("front_l", front_ext, None, "Leg_Front_L", False, -twist),
        panel("front_r", front_ext, None, "Leg_Front_R", True, -twist),
        panel("back_r", back_ext, None, "Leg_Back_R", False, twist),
        panel("back_l", back_ext, None, "Leg_Back_L", True, twist),
    ]
    seams = [
        Seam(("front_l", "centre"), ("front_r", "centre")),
        Seam(("back_l", "centre"), ("back_r", "centre")),
        Seam(("front_l", "outseam"), ("back_l", "outseam")),
        Seam(("front_r", "outseam"), ("back_r", "outseam")),
        Seam(("front_l", "inseam"), ("back_l", "inseam")),
        Seam(("front_r", "inseam"), ("back_r", "inseam")),
    ]
    notes: list[str] = []
    band_h = float(o.get("waistband_mm", 40.0))
    elastics: list[Elastic] = []
    if band_h > 0:
        # One strip right round, its ends meeting at centre front. Read left
        # to right from outside it passes the wearer's left front, left
        # back, right back and right front, so it is placed centred on the
        # back. Cut 3% short of the waist it is sewn to, so it grips.
        order = ["front_l", "back_l", "back_r", "front_r"]
        waists = [next(p for p in pieces if p.name == n).edge_length("waist")
                  for n in order]
        total = sum(waists)
        band_len = total * 0.97
        band = Piece("waistband", [
            Edge("bottom", (-band_len / 2.0, 0.0)), Edge("end_r", (band_len / 2.0, 0.0)),
            Edge("top", (band_len / 2.0, band_h)), Edge("end_l", (-band_len / 2.0, band_h)),
        ], Placement("Body_Front_Center_5", 0, top_h + band_h + 10.0, offset=100))
        pieces.append(band)
        run = 0.0
        for name, w in zip(order, waists):
            seams.append(Seam(("waistband", "bottom"), (name, "waist"),
                              ease_mm=round(w * 0.97 - w, 3),
                              a_span=(run / total, (run + w) / total)))
            run += w
        seams.append(Seam(("waistband", "end_r"), ("waistband", "end_l")))
    elif o.get("elastic", True):
        elastics = [Elastic(p.name, "waist", 92) for p in pieces]

    patches: list[Patch] = []
    if o.get("back_pockets"):
        pw, ph = 130.0, 140.0
        y0 = length - 70.0 - ph
        if y0 < inseam + 10.0:
            notes.append("back pockets left off: the rise is too short to fit them")
        else:
            x0 = hip_q / 2.0 - pw / 2.0 + 10.0
            patches = [Patch("pocket_r", "back_r", x0, y0, pw, ph),
                       Patch("pocket_l", "back_l", -(x0 + pw), y0, pw, ph)]
    g = Garment(kind, pieces, seams, elastics, str(o["fabric"]), o, notes,
                worn_above_h=body.low_hip_h, patches=patches)
    # Front and back leg seams differ a little because the back fork
    # reaches further; ease the difference rather than refuse it, as a
    # cutter would. More than 4% is a drafting fault and is left to fail.
    for s in g.seams:
        if s.a[1] in ("inseam", "outseam"):
            la = g.piece(s.a[0]).edge_length(s.a[1])
            lb = g.piece(s.b[0]).edge_length(s.b[1])
            if abs(la - lb) <= max(0.04 * max(la, lb), 8.0):
                s.ease_mm = round(la - lb, 3)
    return g


def shorts(body: Body, options: dict[str, Any]) -> Garment:
    o = {"inseam_mm": 80.0, "drop_mm": 50.0, "ease_mm": 60.0, "leg": "straight",
         "elastic": True, "fabric": "twill", **options}
    hem_h = body.crotch_h - float(o.get("crotch_ease_mm", 40.0)) - float(o["inseam_mm"])
    return _legs(body, o, hem_h, "shorts")


def trousers(body: Body, options: dict[str, Any]) -> Garment:
    o = {"length": "full", "drop_mm": 50.0, "ease_mm": 60.0, "leg": "straight",
         "elastic": True, "fabric": "twill", **options}
    hems = {"cropped": body.calf_h - 40.0, "ankle": body.ankle_h + 30.0,
            "full": body.ankle_h - 30.0}
    if isinstance(o["length"], str):
        if o["length"] not in hems:
            raise ValueError(f"length is one of {', '.join(hems)} or a number of mm")
        hem_h = hems[o["length"]]
    else:
        hem_h = body.waist_h - float(o["drop_mm"]) - float(o["length"])
    return _legs(body, o, hem_h, "trousers")


RECIPES: dict[str, Recipe] = {
    "brief": brief, "skirt": skirt, "top": top, "dress": dress,
    "shorts": shorts, "trousers": trousers,
}


def draft(kind: str, body: Body, options: dict[str, Any] | None = None,
          style: str | list[str] | None = None) -> tuple[Garment, list[str]]:
    """Draft a garment by name. Returns it and any style words not understood."""
    base, preset = resolve_kind(kind)
    from_words, unknown = resolve_style(base, style)
    merged = {**preset, **from_words, **(options or {})}
    garment = RECIPES[base](body, merged)
    garment.options = {k: v for k, v in garment.options.items()}
    return garment, unknown
