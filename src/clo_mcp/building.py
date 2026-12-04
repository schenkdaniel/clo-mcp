"""Create a drafted garment in CLO: pieces, seams, placement, drape, proof.

This is the from-scratch path, and each step below is here because skipping
it cost a failed drape on CLO 2026.2.180:

* ``CreatePatternWithPoints`` returns -1 for a shape it refuses and creates
  nothing, after which every later index is off by one. Each piece is checked
  as it is made and the whole build is unwound if one is refused.
* ``SetArrangement`` returns None whether or not it worked, and a named point
  only suits one piece height. Pieces are positioned by measured height on
  the body part instead, and the position is read back.
* A garment that is cut wrong does not error, it slides to the floor. The
  drape is measured afterwards and a fall is reported as a failure.
"""

from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING, Any

from .client import LONG_TIMEOUT, BridgeError
from .garments import (
    RECIPES, Body, Garment, Piece, draft, garment_from_dict, resolve_kind,
    resolve_style,
)

if TYPE_CHECKING:  # pragma: no cover
    from .operations import Session

DRAPE_STEPS = 120
PIECE_GAP_MM = 80.0

_BOUNDS = """
def _box(b):
    if not getattr(b, 'valid', True):
        return None
    return [float(b.min.x), float(b.min.y), float(b.min.z),
            float(b.max.x), float(b.max.y), float(b.max.z)]
try:
    garment = _box(utility_api.GetGarmentBoundingBox())
except Exception:
    garment = None
try:
    avatar = _box(utility_api.GetAvatarBoundingBox(0))
except Exception:
    avatar = None
result = {'garment': garment, 'avatar': avatar}
"""


def journal_path() -> str:
    from . import operations
    return os.path.join(os.path.dirname(operations.CHECKPOINT_DIR), "journal.json")


def journal_read() -> list[dict[str, Any]]:
    try:
        with open(journal_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def journal_write(entries: list[dict[str, Any]]) -> None:
    path = journal_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(entries[-200:], fh, indent=1)


def journal_add(action: str, summary: str, checkpoint: str | None,
                **detail: Any) -> dict[str, Any]:
    entries = journal_read()
    entry = {"n": (entries[-1]["n"] + 1) if entries else 1,
             "when": time.strftime("%Y-%m-%d %H:%M:%S"), "action": action,
             "summary": summary, "checkpoint_before": checkpoint, **detail}
    entries.append(entry)
    journal_write(entries)
    return entry


class Builder:
    def __init__(self, session: "Session") -> None:
        self.s = session
        self.c = session.client

    # -- reading the scene --------------------------------------------------

    def call(self, fn: str, *args: Any, module: str = "pattern_api") -> Any:
        return self.c.call(module, fn, *args, timeout=LONG_TIMEOUT)

    def has(self, fn: str, module: str = "pattern_api") -> bool:
        return fn in self.s.caps().surface.get(module, [])

    def bounds(self) -> dict[str, Any]:
        try:
            got = self.c.request("exec", {"source": _BOUNDS}, timeout=LONG_TIMEOUT)
        except BridgeError:
            return {}
        return got if isinstance(got, dict) else {}

    def body(self) -> Body:
        if not self.has("GetAvatarMeasurements", "utility_api"):
            return Body()
        try:
            return Body.from_clo(self.call("GetAvatarMeasurements", 0, module="utility_api"))
        except BridgeError:
            return Body()

    def arrangement_points(self) -> dict[str, int]:
        """Arrangement point name -> index. Empty until an avatar is loaded."""
        if not self.has("GetArrangementList"):
            return {}
        try:
            raw = self.call("GetArrangementList")
        except BridgeError:
            return {}
        out: dict[str, int] = {}
        for item in raw or []:
            if isinstance(item, dict) and "ArrangementName" in item:
                try:
                    out[str(item["ArrangementName"])] = int(item["ArrangementIndex"])
                except (KeyError, TypeError, ValueError):
                    continue
        return out

    def count(self) -> int:
        return int(self.call("GetPatternCount"))

    def _hide(self, indices: list[int], hidden: bool) -> None:
        if not self.has("SetPatternHide3D"):
            return
        for i in indices:
            try:
                self.call("SetPatternHide3D", i, hidden)
            except BridgeError:
                pass

    # -- placing ------------------------------------------------------------

    def calibrate(self, cylinders: dict[str, int], others: list[int]) -> dict[str, Any]:
        """Measure where 0% and 100% fall on each body part, in world mm.

        A throwaway square is put on each part at both ends and its box
        read. That turns "the top edge sits at this height" into the
        percentage ``SetArrangementPosition`` wants, on whatever avatar is
        loaded, with no table of the avatar's proportions.
        """
        self._hide(others, True)
        probe = int(self.call("CreatePatternWithPoints",
                              [[-5000.0, 0.0, 0], [-4900.0, 0.0, 0],
                               [-4900.0, 100.0, 0], [-5000.0, 100.0, 0]]))
        out: dict[str, Any] = {}
        try:
            if probe < 0:
                return out
            for name, index in cylinders.items():
                self.call("SetArrangement", probe, index)
                around = self._around(probe)
                ys = []
                for pct in (0, 100):
                    self.call("SetArrangementPosition", probe, around, pct, 50)
                    box = (self.bounds().get("garment") or None)
                    ys.append(None if box is None else (box[1] + box[4]) / 2.0)
                if None not in ys and abs(ys[1] - ys[0]) > 1.0:
                    out[name] = {"y0": ys[0], "y100": ys[1], "around": around}
        finally:
            if probe >= 0:
                try:
                    self.call("DeletePatternPiece", probe)
                except BridgeError:
                    pass
            self._hide(others, False)
        return out

    def _around(self, piece: int) -> int:
        try:
            got = self.call("GetArrangementOfPattern", piece)
            return int(float(got.get("ArrangementOffsetX", 50)))
        except (BridgeError, AttributeError, TypeError, ValueError):
            return 50

    # -- the build ------------------------------------------------------------

    def build(self, garment: Garment, *, replace: bool = True,
              simulate_steps: int | None = None, body: Body | None = None,
              record: bool = True) -> dict[str, Any]:
        s = self.s
        s.caps().require("create_pieces", "sew")
        out: dict[str, Any] = {"garment": garment.kind, **garment.summary()}

        problems = garment.validate()
        if problems:
            out.update(created=False, problems=problems, advice=(
                "not created: the draft would not sew or drape as described. "
                "Change the options and draft again."))
            return out

        points = self.arrangement_points()
        if not points:
            out.update(created=False, advice=(
                "no avatar is loaded, so there is nothing to place the pieces "
                "on. Call clo_load_avatar first, then draft again."))
            return out
        missing = sorted({p.placement.cylinder for p in garment.pieces} - set(points))
        if missing:
            out.update(created=False, advice=(
                f"this avatar has no arrangement point named {', '.join(missing)}"))
            return out

        existing = self.count()
        checkpoint = None
        if existing:
            try:
                checkpoint = s.save_checkpoint(f"before-{garment.kind}")["path"]
            except (BridgeError, RuntimeError, KeyError):
                checkpoint = None
            out["checkpoint"] = checkpoint
        if existing and replace:
            for i in range(existing - 1, -1, -1):
                self.call("DeletePatternPiece", i)
            if self.count():
                out.update(created=False, advice=(
                    "could not clear the existing pieces; start a new project "
                    "in CLO or pass replace=false to add alongside them."))
                return out
            existing = 0
        others = list(range(existing))

        body = body or self.body()
        box = self.bounds()
        avatar_box = box.get("avatar")
        heel = (avatar_box[4] - body.height) if avatar_box else 0.0
        if not -20.0 <= heel <= 250.0:
            heel = 0.0
        cylinders = {p.placement.cylinder: points[p.placement.cylinder]
                     for p in garment.pieces}
        scale = self.calibrate(cylinders, others)

        # -- create, checking every piece -----------------------------------
        made: dict[str, int] = {}
        origin: dict[str, tuple[float, float]] = {}
        cursor = 0.0
        if others:
            cursor = 2500.0
        failure = None
        for piece in garment.pieces:
            min_x, min_y, _max_x, _max_y = piece.bounds()
            pts = piece.clo_points(dx=cursor - min_x, dy=-min_y)
            before = self.count()
            index = self.call("CreatePatternWithPoints", pts)
            index = int(index) if isinstance(index, (int, float)) else -1
            if index < 0 or self.count() != before + 1:
                failure = (f"CLO refused the shape of {piece.name!r} "
                           f"({piece.width:.0f} x {piece.height:.0f} mm)")
                break
            made[piece.name] = index
            origin[piece.name] = (cursor - min_x, -min_y)
            cursor += piece.width + PIECE_GAP_MM
            if self.has("SetPatternPieceName"):
                try:
                    self.call("SetPatternPieceName", index, piece.name)
                except BridgeError:
                    pass
            lines = self._line_count(index)
            if lines is not None and lines != len(piece.edges):
                failure = (f"{piece.name!r} came out with {lines} lines for "
                           f"{len(piece.edges)} edges, so its seams would land "
                           "on the wrong lines")
                break
        if failure:
            for index in sorted(made.values(), reverse=True):
                try:
                    self.call("DeletePatternPiece", index)
                except BridgeError:
                    pass
            if self.count() > existing:
                self.call("DeletePatternPiece", self.count() - 1)
            out.update(created=False, problems=[failure], advice=(
                "nothing was left behind. A refused shape is usually a curve "
                "folding across another edge: make the piece taller or the "
                "curve gentler and draft again."))
            return out
        out["created"] = True
        out["piece_indices"] = made

        # -- sew --------------------------------------------------------------
        sewn, unsewn = [], []
        for seam in garment.seams:
            pa, pb = garment.piece(seam.a[0]), garment.piece(seam.b[0])
            if seam.a_span is None:
                ok = self.call("AddSeamlinePairGroup",
                               made[pa.name], pa.edge_index(seam.a[1]),
                               made[pb.name], pb.edge_index(seam.b[1]), True, False)
            else:
                # Returns 0 on success and a negative code on failure, so it
                # must not be tested for truth.
                code = self.call("AddSeamlinePairGroupPartial",
                                 made[pa.name], pa.edge_index(seam.a[1]),
                                 float(seam.a_span[0]), float(seam.a_span[1]), True,
                                 made[pb.name], pb.edge_index(seam.b[1]),
                                 0.0, 1.0, False)
                ok = code == 0
            label = f"{seam.a[0]}.{seam.a[1]} to {seam.b[0]}.{seam.b[1]}"
            (sewn if ok else unsewn).append(label)
        out["sewn"] = sewn
        if unsewn:
            out["unsewn"] = unsewn

        # -- place ------------------------------------------------------------
        placed = {}
        for piece in garment.pieces:
            placed[piece.name] = self._place(piece, made[piece.name], points,
                                             scale, heel)
        out["placement"] = placed

        # -- patches ----------------------------------------------------------
        patched = []
        for patch in garment.patches:
            done = self._patch(garment, patch, made, origin, cursor, points,
                               scale, heel)
            cursor += patch.width + PIECE_GAP_MM
            patched.append(done)
        if patched:
            out["patches"] = patched

        # -- elastic, fabric --------------------------------------------------
        elastic = []
        if garment.elastics and self.has("SetPatternPieceElastic"):
            for el in garment.elastics:
                piece = garment.piece(el.piece)
                index, line = made[piece.name], piece.edge_index(el.edge)
                try:
                    self.call("SetPatternPieceElastic", index, line, True)
                    if self.has("SetPatternPieceElasticStrengthRatio"):
                        self.call("SetPatternPieceElasticStrengthRatio",
                                  index, line, int(el.ratio))
                    elastic.append(f"{el.piece}.{el.edge}")
                except BridgeError:
                    continue
        out["elastic_applied"] = elastic
        try:
            fabric = s.set_fabric(garment.fabric, pieces=sorted(made.values()))
            out["fabric"] = fabric.get("fabric") if fabric.get("assigned") else None
            if not fabric.get("assigned"):
                out["fabric_note"] = (
                    f"no bundled fabric matches {garment.fabric!r}; left on "
                    "CLO's default. clo_set_fabric lists what this install has.")
        except (BridgeError, RuntimeError):
            out["fabric"] = None

        # -- drape and prove ----------------------------------------------------
        steps = DRAPE_STEPS if simulate_steps is None else int(simulate_steps)
        if steps > 0 and s.caps().has("simulate"):
            s.simulate(steps)
            out["simulated_steps"] = steps
            self._hide(others, True)
            box = self.bounds().get("garment")
            self._hide(others, False)
            if box:
                top = box[4] - heel
                bottom = box[1] - heel
                out["drape"] = {"top_h_mm": round(top, 1), "bottom_h_mm": round(bottom, 1)}
                worn = top >= garment.worn_above_h
                out["on_body"] = worn
                if not worn:
                    out["advice"] = (
                        f"the garment slid off: its top ended {top:.0f} mm above "
                        f"the floor, and it has to stay above {garment.worn_above_h:.0f}. "
                        "Nothing held it up -- shorten the band or waist, keep "
                        "the back longer than the front, or raise the rise -- "
                        "then draft again."
                        + (f" The scene before this is saved at {checkpoint}."
                           if checkpoint else ""))
            if self.has("SetCamViewPoint", "utility_api"):
                try:
                    self.call("SetCamViewPoint", 2, module="utility_api")
                except BridgeError:
                    pass
        if unsewn and "advice" not in out:
            out["advice"] = ("some seams were refused by CLO and are open: "
                             + "; ".join(unsewn))
        if record:
            journal_add(
                "draft", f"{garment.kind} drafted", checkpoint,
                kind=garment.kind, options=_plain(garment.options),
                replace=replace, pieces=sorted(made.values()),
                on_body=out.get("on_body"))
        out["next"] = ("call clo_look to see it. To change it, call "
                       "clo_redraft with the options or style words to change.")
        return out

    def _patch(self, garment: Garment, patch: Any, made: dict[str, int],
               origin: dict[str, tuple[float, float]], cursor: float,
               points: dict[str, int], scale: dict[str, Any], heel: float
               ) -> dict[str, Any]:
        """Sew a rectangle onto a piece along its sides and bottom.

        The host gets an internal rectangle where the patch goes, and the
        patch's bottom and two sides are sewn to the matching internal lines.
        Patch and rectangle are both drawn anticlockwise and lie the same way
        up, so here the two sides of each seam run the SAME direction.
        """
        host = garment.piece(patch.on)
        ox, oy = origin[host.name]
        x0, y0 = patch.x + ox, patch.y + oy
        w, h = patch.width, patch.height
        info: dict[str, Any] = {"name": patch.name, "on": patch.on}
        if not (self.has("CreateInternalShapeWithPoints")):
            info["made"] = False
            return info
        shape = self.call("CreateInternalShapeWithPoints", made[host.name],
                          [[x0, y0, 0], [x0 + w, y0, 0], [x0 + w, y0 + h, 0],
                           [x0, y0 + h, 0]], True)
        index = self.call("CreatePatternWithPoints",
                          [[cursor, 0.0, 0], [cursor + w, 0.0, 0],
                           [cursor + w, h, 0], [cursor, h, 0]])
        index = int(index) if isinstance(index, (int, float)) else -1
        if index < 0:
            info["made"] = False
            return info
        made[patch.name] = index
        if self.has("SetPatternPieceName"):
            self.call("SetPatternPieceName", index, patch.name)
        info["sewn"] = [bool(self.call("AddSeamlinePairGroup", index, line,
                                       made[host.name], int(shape), line,
                                       True, True)) for line in (0, 1, 3)]
        # On the same body part as its host, standing further off, and on an
        # outer layer so the drape lays it on top rather than through.
        hp = host.placement
        top_h = hp.top_h - (host.height - (patch.y - host.bounds()[1] + h))
        from .garments import Piece as _Piece, Edge as _Edge, Placement as _Placement
        ghost = _Piece(patch.name, [_Edge("b", (0.0, 0.0)), _Edge("r", (w, 0.0)),
                                    _Edge("t", (w, h)), _Edge("l", (0.0, h))],
                       _Placement(hp.cylinder, hp.around, top_h,
                                  offset=hp.offset + 70, flat=True))
        info["placement"] = self._place(ghost, index, points, scale, heel)
        if self.has("SetPatternLayer"):
            try:
                self.call("SetPatternLayer", index, 1)
            except BridgeError:
                pass
        info["made"] = True
        return info

    def _line_count(self, index: int) -> int | None:
        if not self.has("GetPatternLineInfo"):
            return None
        try:
            raw = self.call("GetPatternLineInfo", index)
            obj = json.loads(raw) if isinstance(raw, str) else raw
            return int(obj.get("lineCount", len(obj.get("lines") or [])))
        except (BridgeError, ValueError, AttributeError, TypeError):
            return None

    def _place(self, piece: Piece, index: int, points: dict[str, int],
               scale: dict[str, Any], heel: float) -> dict[str, Any]:
        pl = piece.placement
        self.call("SetArrangement", index, points[pl.cylinder])
        info: dict[str, Any] = {"on": pl.cylinder}
        if pl.flat and self.has("SetArrangementShapeStyle"):
            try:
                self.call("SetArrangementShapeStyle", index, "Flat")
                info["shape"] = "flat"
            except BridgeError:
                pass
        cal = scale.get(pl.cylinder)
        if cal is None or not self.has("SetArrangementPosition"):
            info["note"] = "left on the named point; height could not be set"
            return info
        centre = pl.top_h + heel - piece.height / 2.0
        pct = (centre - cal["y0"]) / (cal["y100"] - cal["y0"]) * 100.0
        clamped = int(round(min(max(pct, 0.0), 100.0)))
        around = cal["around"] if pl.around is None else pl.around
        self.call("SetArrangementPosition", index, int(around), clamped, int(pl.offset))
        info.update(around_pct=int(around), height_pct=clamped)
        if abs(pct - clamped) > 0.5:
            info["note"] = (f"wanted {pct:.0f}% up this body part; held at "
                            f"{clamped}%, the end of its range")
        try:
            got = self.call("GetArrangementOfPattern", index)
            info["confirmed"] = (isinstance(got, dict)
                                 and got.get("ArrangementName") == pl.cylinder)
        except BridgeError:
            info["confirmed"] = False
        return info


def _plain(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return {k: (v if isinstance(v, (str, int, float, bool, type(None))) else str(v))
                for k, v in dict(value).items()}


# --------------------------------------------------------------------------
# Session-level entry points
# --------------------------------------------------------------------------

def draft_garment(session: "Session", kind: str, *, style: Any = None,
                  options: dict[str, Any] | None = None, create: bool = True,
                  replace: bool = True, simulate_steps: int | None = None
                  ) -> dict[str, Any]:
    builder = Builder(session)
    body = builder.body() if create else Body()
    garment, unknown = draft(kind, body, options, style)
    if not create:
        out = {"created": False, **garment.summary(),
               "problems": garment.validate(),
               "next": "call again with create=true to build it in CLO"}
    else:
        out = builder.build(garment, replace=replace,
                            simulate_steps=simulate_steps, body=body)
    out["body"] = body.source
    if unknown:
        out["words_not_understood"] = unknown
        out["vocabulary"] = vocabulary(resolve_kind(kind)[0])["words"]
    return out


def build_garment(session: "Session", spec: dict[str, Any], *, replace: bool = True,
                  simulate_steps: int | None = None) -> dict[str, Any]:
    return Builder(session).build(garment_from_dict(spec), replace=replace,
                                  simulate_steps=simulate_steps)


def redraft(session: "Session", *, style: Any = None,
            options: dict[str, Any] | None = None,
            simulate_steps: int | None = None) -> dict[str, Any]:
    """Draft the last garment again with some options changed."""
    entries = journal_read()
    last = next((e for e in reversed(entries) if e.get("action") == "draft"), None)
    if last is None:
        raise ValueError(
            "nothing has been drafted yet in this project; call "
            "clo_draft_garment first")
    kind = last["kind"]
    words, unknown = resolve_style(kind, style)
    merged = {**(last.get("options") or {}), **words, **(options or {})}
    changed = {k: v for k, v in merged.items()
               if (last.get("options") or {}).get(k) != v}
    if not changed:
        return {"created": False, "advice": "nothing to change: those options "
                "are what the garment already has", "options": merged,
                "words_not_understood": unknown,
                "vocabulary": vocabulary(kind)["words"]}
    builder = Builder(session)
    body = builder.body()
    garment = RECIPES[kind](body, merged)
    replace = bool(last.get("replace", True))
    if not replace and last.get("checkpoint_before"):
        # It was added alongside other pieces: go back to before it existed.
        session.restore(last["checkpoint_before"])
    out = builder.build(garment, replace=replace, simulate_steps=simulate_steps,
                        body=body)
    out["changed"] = changed
    if unknown:
        out["words_not_understood"] = unknown
        out["vocabulary"] = vocabulary(kind)["words"]
    return out


def vocabulary(kind: str | None = None) -> dict[str, Any]:
    from .garments import ALIASES, VOCABULARY
    if kind:
        base = resolve_kind(kind)[0]
        return {"kind": base, "words": {w: o for w, o in sorted(VOCABULARY[base].items())}}
    return {
        "garments": sorted(RECIPES),
        "also_understood": {a: b for a, (b, _) in sorted(ALIASES.items())},
        "words": {k: sorted(v) for k, v in VOCABULARY.items()},
        "note": ("pass words as style, e.g. style='very low thong'. Anything "
                 "a word sets can also be given as a number in options."),
    }


def history(limit: int = 15) -> dict[str, Any]:
    entries = journal_read()
    return {"entries": entries[-limit:], "total": len(entries),
            "note": "clo_undo goes back to before the most recent entry"}


def undo(session: "Session") -> dict[str, Any]:
    entries = journal_read()
    while entries and not entries[-1].get("checkpoint_before"):
        dropped = entries.pop()
        if dropped.get("action") == "draft":
            # A draft into an empty scene has no checkpoint: undoing it is
            # clearing the pieces it made.
            b = Builder(session)
            for i in range(b.count() - 1, -1, -1):
                b.call("DeletePatternPiece", i)
            journal_write(entries)
            return {"undone": dropped["summary"], "how": "pieces removed",
                    "pieces_left": b.count()}
    if not entries:
        return {"undone": None, "advice": "nothing recorded to undo"}
    last = entries.pop()
    restored = session.restore(last["checkpoint_before"])
    journal_write(entries)
    return {"undone": last["summary"], "restored": restored}
