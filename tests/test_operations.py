"""End-to-end tests through the whole stack against a fake CLO.

Covers probe -> capabilities -> scene read -> plan -> check -> apply ->
read-back -> verify, which is the path a real fit change takes.
"""

import pathlib
import json
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest
from fixtures import LEG_POINTS, _SPANS, OUTSEAM, HEM, INSEAM, WAIST

from clo_mcp.client import BridgeClient, BridgeError
from clo_mcp.geometry import Pt, polyline_length
from clo_mcp.operations import DEFAULT_SIMULATE_STEPS, SIMULATE_CHUNK_STEPS, Session
from clo_mcp.topology import PointMove

V11_SURFACE = {
    "pattern_api": [
        "GetPatternCount", "GetPatternOutlinePoints", "GetPatternLineInfo",
        "GetPatternOnBodyDetails", "MovePatternPoint", "GetPatternPieceName",
        "GetPatternPieceFabricIndex", "GetSeamlinePairGroupListInPattern",
        "SetPatternPointsGradingPositionOffsets",
        "GetPatternGroupsBySeamlineConnectivity",
        "GetPatternInternalShapePoints", "CreateInternalShapeWithPoints",
    ],
    "export_api": ["ExportZPrjW", "ExportThumbnail3D", "ExportThumbnail2D"],
    "import_api": ["ImportFileW"],
    "utility_api": ["Simulate", "GetCLOVersion", "SetZoomView",
                    "CheckZPRJForUnsavedChanges", "DeleteProgressBar",
                    "Refresh3DWindow", "UpdatePropertyWindow",
                    "GetCLOAssetFolderPath"],
    "fabric_api": ["AddFabricW", "AssignFabricToPattern"],
}


_CURRENT = object()


class FakeClo(BridgeClient):
    """A CLO stand-in: two trouser panels, sewn, editable."""

    def __init__(self, surface=None, ignore_moves=False, version="11.0.1"):
        super().__init__(state_file="(fake)")
        self.surface = {k: sorted(v) for k, v in (surface or V11_SURFACE).items()}
        self.ignore_moves = ignore_moves
        self.version = version
        self.outlines = {
            0: [[float(x), float(y)] for x, y in LEG_POINTS],
            1: [[float(x), float(y)] for x, y in LEG_POINTS],
        }
        self.names = {0: "Trouser_Front_L", 1: "Trouser_Back_L"}
        self.simulated = 0
        self.last_sim_steps = None
        self.sim_steps_total = 0
        self.sim_step_sizes = []
        self.asset_root = None
        self.y_flip = None
        self.renormalise = True
        self.world_x = {}      # piece index -> where it sits in the 2D window
        self.fabrics = []
        self.piece_fabric = {}
        self.internal = {}
        self._frames = {}
        self.avatar_loaded = None
        # A healthy bridge by default: a real OS timer, ticking on its own.
        self.backend = "win32-message-window"
        self.timer_id = 1
        self.timer_error = None
        self.ticks = 0
        self.free_running = True
        self.written = []
        self.zoomed = 0
        self.dirty = False
        # CLO leaves a progress bar up when one of its own long operations
        # fails. Nothing in the API reports it; it just stops the window
        # painting. Modelled so the suite can prove we take it down.
        self.progress_bar_up = False
        self.repainted = 0
        self.plugin_version = _CURRENT
        self.ops = {"ping", "probe", "call", "batch", "move_points",
                    "exec", "unstick", "stats", "import_avatar",
                    "shutdown"}

    # -- transport --------------------------------------------------------

    def available(self):
        return True

    def request(self, op, params=None, timeout=None):
        params = params or {}
        if op == "ping":
            # The real plug-in reports its own version and op list so the
            # server can spot a script left over from an older install.
            # Defaults to "current" so only tests that ask for skew see it.
            from clo_mcp.operations import bundled_plugin_version
            self.ticks += 1
            return {
                "protocol": 2,
                "plugin_version": (bundled_plugin_version()
                                   if self.plugin_version is _CURRENT
                                   else self.plugin_version),
                "ops": sorted(self.ops),
                "backend": self.backend,
                "timer_id": self.timer_id,
                "timer_error": self.timer_error,
                "ticks": self.ticks,
                "modules": sorted(self.surface),
            }
        if op == "probe":
            return {"version": self.version, "surface": self.surface,
                    "function_count": sum(len(v) for v in self.surface.values())}
        if op == "call":
            try:
                return self._dispatch(params["module"], params["function"],
                                      params.get("args") or [])
            except Exception as exc:
                # The real bridge returns {"ok": false, "error": "..."} and
                # the client turns that into a BridgeError. A fake that
                # raises the original exception type lets code pass here
                # that would fail against CLO.
                raise BridgeError(f"{type(exc).__name__}: {exc}") from exc
        if op not in self.ops:
            from clo_mcp.client import StalePlugin
            raise StalePlugin(
                "the Claude Bridge script running in CLO is older than this "
                "server and does not support this operation (unknown op %r). "
                "Run clo_bridge_setup, then in CLO click Plugins -> Plug-in "
                "-> Claude Bridge again to load the new script." % op
            )
        if op == "import_avatar":
            path = params.get("path")
            if not path or not os.path.exists(path):
                raise BridgeError("no avatar file at %s" % path)
            self.avatar_loaded = path
            return {"loaded": True, "path": path, "valid": True,
                    "size_mm": [1228.3, 1868.1, 277.4]}
        if op == "unstick":
            cleared = []
            for fn, a in (("DeleteProgressBar", (True,)),
                          ("Refresh3DWindow", ()),
                          ("UpdatePropertyWindow", ())):
                if self._have("utility_api", fn):
                    self._dispatch("utility_api", fn, list(a))
                    cleared.append(fn)
            return {"cleared": cleared}
        if op == "batch":
            out = []
            for i, c in enumerate(params.get("calls") or []):
                try:
                    out.append({"i": i, "ok": True, "result": self._dispatch(
                        c["module"], c["function"], c.get("args") or [])})
                except Exception as exc:
                    out.append({"i": i, "ok": False, "error": str(exc)})
                    if params.get("stop_on_error", True):
                        break
            return {"results": out, "completed": len(out),
                    "requested": len(params.get("calls") or [])}
        if op == "move_points":
            return self._move(params.get("moves") or [])
        raise AssertionError(f"unexpected op {op}")

    # -- the fake API -----------------------------------------------------

    def _have(self, module, fn):
        return fn in self.surface.get(module, [])

    def _dispatch(self, module, fn, args):
        if not self._have(module, fn):
            raise RuntimeError(f"{module}.{fn} does not exist in this build")
        if fn == "GetPatternCount":
            return len(self.outlines)
        if fn == "GetCLOVersion":
            return self.version
        if fn == "GetPatternOutlinePoints":
            return [list(p) for p in self.outlines[int(args[0])]]
        if fn == "GetPatternPieceName":
            return self.names[int(args[0])]
        if fn == "GetPatternPieceFabricIndex":
            return 0
        if fn == "GetSeamlinePairGroupListInPattern":
            return [1, 2]
        if fn == "GetPatternLineInfo":
            return self._line_info(int(args[0]))
        if fn == "GetPatternOnBodyDetails":
            return json.dumps({"upperBody": [], "lowerBody": [
                {"patternName": self.names[i], "patternIndex": i,
                 "semanticLabel": "trouser_leg", "bodyRegion": "lowerBody",
                 "arrangementPosition": "leg_front", "patternPosition": "front"}
                for i in sorted(self.outlines)
            ]})
        if fn == "ExportZPrjW":
            # Real CLO 2026.2 signature: (path, bCreateThumbnail). Passing
            # the path alone raises TypeError, which once cost every edit
            # its restore point. The fake enforces it so the suite catches
            # that rather than the user.
            if len(args) != 2:
                raise TypeError(
                    "ExportZPrjW(): incompatible function arguments. The "
                    "following argument types are supported:\n    1. "
                    "(_filePath: str, _bCreateThumbnail: bool) -> str"
                )
            self.dirty = False
            path = args[0]
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"fake")
            self.written.append(path)
            return path
        if fn == "DeleteProgressBar":
            # Real signature is (bForce: bool). Bare calls raise, which is
            # how a cleanup path silently never runs.
            if len(args) != 1:
                raise TypeError(
                    "DeleteProgressBar(): incompatible function arguments. "
                    "The following argument types are supported:\n    1. "
                    "(bForce: bool) -> None"
                )
            self.progress_bar_up = False
            return None
        if fn in ("Refresh3DWindow", "UpdatePropertyWindow"):
            self.repainted += 1
            return None
        if fn == "GetCLOAssetFolderPath":
            return self.asset_root or ""
        if fn == "AddFabricW":
            if not os.path.exists(args[0]):
                raise RuntimeError("no fabric file at %s" % args[0])
            self.fabrics.append(args[0])
            return len(self.fabrics) - 1
        if fn == "AssignFabricToPattern":
            # Real signature: (_fabricIndex, _patternIndex, _assignOption).
            # Only option 1 took effect on CLO 2026.2.180.
            if len(args) != 3:
                raise TypeError("AssignFabricToPattern(): incompatible function arguments")
            if args[2] != 1:
                return False
            self.piece_fabric[int(args[1])] = int(args[0])
            return True
        if fn == "GetPatternInternalShapePoints":
            shapes = self.internal.get(int(args[0]), [])
            k = int(args[1])
            return [list(q) for q in shapes[k]] if k < len(shapes) else []
        if fn == "CreateInternalShapeWithPoints":
            # World coordinates in, like MovePatternPoint.
            pi = int(args[0])
            self.internal.setdefault(pi, []).append(
                [list(self._to_reported(pi, float(x), float(y))) for x, y, _ in args[1]])
            return 0
        if fn == "CheckZPRJForUnsavedChanges":
            return self.dirty
        if fn == "SetZoomView":
            self.zoomed += 1
            return None
        if fn in ("ExportThumbnail3D", "ExportThumbnail2D"):
            path = args[0]
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(b"fake")
            self.written.append(path)
            return path
        if fn == "Simulate":
            # Real signature is (_steps: int). A bare call raises, which is
            # how clo_simulate's default shipped broken.
            if len(args) != 1:
                raise TypeError(
                    "Simulate(): incompatible function arguments. The "
                    "following argument types are supported:\n    1. "
                    "(_steps: int) -> bool"
                )
            self.simulated += 1
            self.last_sim_steps = int(args[0])
            self.sim_steps_total += int(args[0])
            self.sim_step_sizes.append(int(args[0]))
            return None
        if fn == "ImportFileW":
            return True
        raise AssertionError(f"fake has no behaviour for {fn}")

    # -- the two coordinate frames -----------------------------------------
    #
    # Modelled on what CLO 2026.2.180 was measured doing. Each piece sits
    # somewhere in the 2D window's world frame, which never moves.
    # GetPatternOutlinePoints reports points relative to the piece's own
    # bounding box, so those numbers shift whenever the shape changes.
    # GetPatternLineInfo and MovePatternPoint both speak world coordinates,
    # with y mirrored. self.outlines holds the REPORTED numbers.

    def _frame(self, pi):
        if pi not in self._frames:
            pts = self.outlines[pi]
            self._frames[pi] = {
                "ox": float(self.world_x.get(pi, 0.0)),   # world x of reported x=0
                "c": self.y_flip,                         # world y of reported y=0, mirrored
                "oy": 0.0,                                # used when y is not mirrored
                "base_x": min(q[0] for q in pts),
                "base_y": min(q[1] for q in pts),
            }
        return self._frames[pi]

    def _to_world(self, pi, x, y):
        f = self._frame(pi)
        wy = (y + f["oy"]) if f["c"] is None else (f["c"] - y)
        return x + f["ox"], wy

    def _to_reported(self, pi, wx, wy):
        f = self._frame(pi)
        y = (wy - f["oy"]) if f["c"] is None else (f["c"] - wy)
        return wx - f["ox"], y

    def _renormalise(self, pi):
        """Keep reported coordinates anchored to the bounding box."""
        f = self._frame(pi)
        pts = self.outlines[pi]
        dx = min(q[0] for q in pts) - f["base_x"]
        dy = min(q[1] for q in pts) - f["base_y"]
        if not dx and not dy:
            return
        self.outlines[pi] = [[q[0] - dx, q[1] - dy] for q in pts]
        f["ox"] += dx                 # the world has not moved; the box has
        if f["c"] is None:
            f["oy"] += dy
        else:
            f["c"] -= dy

    def _line_info(self, index):
        pts = [Pt(x, y) for x, y in self.outlines[index]]
        names = {OUTSEAM: "outseam", HEM: "hem", INSEAM: "inseam", WAIST: "waist"}
        lines = []
        for key in sorted(_SPANS):
            span = [pts[i] for i in _SPANS[key]]
            lines.append({
                "lineIndex": key,
                "length": polyline_length(span),
                "orientation": "vertical" if key in (OUTSEAM, INSEAM) else "horizontal",
                "location": names[key],
                "start": dict(zip("xy", self._to_world(index, span[0].x, span[0].y))),
                "end": dict(zip("xy", self._to_world(index, span[-1].x, span[-1].y))),
                "mid": dict(zip("xy", self._to_world(
                    index, span[len(span) // 2].x, span[len(span) // 2].y))),
            })
        return json.dumps({"lineCount": len(lines), "lines": lines})

    def _move(self, moves):
        applied = 0
        touched = []
        for m in moves:
            pi, pt = int(m["pattern"]), int(m["point"])
            if not self.ignore_moves:
                # MovePatternPoint takes world coordinates. A caller that
                # sends bounding-box-relative numbers lands the point in the
                # wrong place, which is the only way a test can notice.
                rx, ry = self._to_reported(pi, float(m["x"]), float(m["y"]))
                self.outlines[pi][pt] = [rx, ry]
                if self.renormalise:
                    self._renormalise(pi)
            applied += 1
            if pi not in touched:
                touched.append(pi)
        return {"requested": len(moves), "applied": applied, "errors": [],
                "read_back": True,
                "outlines": {str(i): [list(p) for p in self.outlines[i]]
                             for i in touched}}


@pytest.fixture
def session(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    return Session(client=FakeClo())


# ---- status and scene ----------------------------------------------------

def test_status_reports_a_capable_build(session):
    st = session.status()
    assert st["connected"] is True
    assert st["clo_version"] == "11.0.1"
    for feature in ("read_pieces", "read_lines", "identify_on_body",
                    "edit_points", "seam_groups", "grading", "look", "look_2d"):
        assert feature in st["can"], feature
    assert "warning" not in st


def test_status_on_a_2025_build_names_what_is_missing(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    old = dict(V11_SURFACE)
    old["pattern_api"] = [
        f for f in V11_SURFACE["pattern_api"]
        if f not in ("GetPatternLineInfo", "GetPatternOnBodyDetails",
                     "SetPatternPointsGradingPositionOffsets")
    ]
    st = Session(client=FakeClo(surface=old, version="2025.2.236")).status()
    assert "read_lines" in st["cannot"]
    assert "GetPatternLineInfo" in st["warning"]
    assert "V11.0.0 (Aug 2026)" in st["warning"], "should say which release added it"
    # The things that did exist in 2025 still work.
    assert "edit_points" in st["can"]


def test_scene_lists_pieces_with_body_labels_and_extents(session):
    sc = session.scene()
    assert sc["piece_count"] == 2
    first = sc["pieces"][0]
    assert first["name"] == "Trouser_Front_L"
    assert first["semantic_label"] == "trouser_leg"
    assert first["body_region"] == "lowerBody"
    assert first["extent"]["height"] == 1000.0
    assert first["seam_groups"] == [1, 2]
    assert sc["seams"]["pairs_inferred"] > 0


def test_scene_detail_exposes_named_seams(session):
    sc = session.scene(detail=True)
    locations = {l["location"] for l in sc["pieces"][0]["lines"]}
    assert {"outseam", "inseam", "hem", "waist"} <= locations


def test_measure_gives_widths_down_the_piece(session):
    m = session.measure(0)
    widths = {w["y_mm"]: w["width_mm"] for w in m["widths"]}
    assert widths[1000.0] == 280.0
    assert widths[0.0] == 200.0
    assert any(l["location"] == "outseam" for l in m["lines"])


# ---- the headline flow ---------------------------------------------------

def test_plan_then_apply_narrows_the_leg(session):
    plan = session.plan_fit_change([0, 1], -20.0)
    assert plan["safe_to_apply"] is True
    assert plan["expected"]["per_panel_delta_mm"] == -10.0
    # Each panel loses 10 mm at every height.
    for piece in plan["effect"]:
        for row in piece["widths"]:
            assert math.isclose(row["change_mm"], -10.0, abs_tol=0.01)

    out = session.apply_plan(plan["plan_id"])
    assert out["applied"] is True
    assert out["moves_applied"] == plan["points_moved"]
    assert out["verification"] == []
    assert os.path.exists(out["checkpoint"]["path"])
    assert out["simulation"]["ran"] is True
    assert out["snapshots"]["images"]

    # And the change is really in the geometry now.
    after = session.measure(0)
    assert {w["y_mm"]: w["width_mm"] for w in after["widths"]}[0.0] == 190.0


def test_ramped_plan_leaves_the_hip_alone(session):
    plan = session.plan_fit_change([0, 1], -20.0, start_y=800.0, full_y=400.0)
    assert plan["safe_to_apply"] is True
    rows = {r["y_mm"]: r["change_mm"] for r in plan["effect"][0]["widths"]}
    assert rows[1000.0] == 0.0, "the waist must not move"
    assert math.isclose(rows[0.0], -10.0, abs_tol=0.01), "the hem gets it all"


def test_silent_failure_is_caught_and_the_user_is_pointed_at_the_checkpoint(
    tmp_path, monkeypatch
):
    """CLO reporting success while changing nothing is the failure mode that
    makes the other servers untrustworthy."""
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    s = Session(client=FakeClo(ignore_moves=True))
    plan = s.plan_fit_change([0, 1], -20.0)
    out = s.apply_plan(plan["plan_id"])
    assert out["applied"] is False
    assert out["moves_applied"] == plan["points_moved"], "CLO claimed success"
    kinds = {v["kind"] for v in out["verification"]}
    assert "move_not_applied" in kinds
    assert "clo_restore" in out["advice"]
    assert "simulation" not in out, "must not simulate a failed edit"


def test_an_impossible_request_is_refused_before_touching_clo(session):
    plan = session.plan_fit_change([0, 1], -600.0)
    assert plan["safe_to_apply"] is False
    kinds = {v["kind"] for v in plan["violations"] if v["severity"] == "block"}
    assert kinds & {"orientation_flipped", "width_exhausted", "self_intersection"}
    out = session.apply_plan(plan["plan_id"])
    assert out["applied"] is False
    assert session.client.written == [], "nothing should have been written"


def test_a_plan_goes_stale_if_the_scene_moves_underneath_it(session):
    plan = session.plan_fit_change([0, 1], -20.0)
    # Someone edits in CLO between the plan and the apply.
    session.client.outlines[0][3] = [99.0, 400.0]
    out = session.apply_plan(plan["plan_id"])
    assert out["applied"] is False
    assert "no longer checks out" in out["reason"]
    assert any(v["kind"] == "stale_plan" for v in out["violations"])


def test_unknown_plan_id_is_rejected(session):
    with pytest.raises(ValueError, match="no plan"):
        session.apply_plan("deadbeef")


def test_piece_width_mode_changes_each_piece_fully(session):
    plan = session.plan_fit_change([0], -20.0, measurement="piece_width")
    assert math.isclose(plan["effect"][0]["widths"][0]["change_mm"], -20.0,
                        abs_tol=0.01)


def test_bad_measurement_mode_is_rejected(session):
    with pytest.raises(ValueError, match="circumference"):
        session.plan_fit_change([0], -10.0, measurement="nonsense")


def test_a_uniform_width_change_leaves_seam_lengths_untouched(session):
    """The property the horizontal-move design exists for.

    Shifting a whole side chain by the same amount is a pure translation of
    that chain, so its length is unchanged to the last decimal -- the seam
    cannot come unmatched, and the checker correctly reports the seam as not
    even touched.
    """
    from clo_mcp.planner import plan_width_change
    from clo_mcp.reader import read_scene

    scene = read_scene(session.client, session.caps(), [0])
    piece = scene.by_index(0)
    plan = plan_width_change(piece, -20.0)
    after = piece.with_moves(plan.moves_for(0))
    for line in (OUTSEAM, INSEAM):
        assert math.isclose(after.line_length_now(line),
                            piece.line_length_now(line), abs_tol=1e-9)


def test_ambiguous_seams_are_warned_about_not_treated_as_facts(session):
    """A leg's outseam and inseam are the same length, so pairing them by
    length is a guess -- it must come back as a warning, not a block.

    A ramped change is used here because a uniform one does not alter seam
    lengths at all (see the test above), so there would be nothing to warn
    about.
    """
    plan = session.plan_fit_change([0, 1], -20.0, start_y=800.0, full_y=400.0)
    warns = [v for v in plan["violations"] if v["severity"] == "warn"]
    assert any(v["kind"] == "ambiguous_seam_touched" for v in warns), warns
    assert plan["safe_to_apply"] is True


# ---- supporting tools ----------------------------------------------------

def test_api_search_reads_the_live_surface(session):
    session.status()
    hits = session.api_search("outline")
    assert "pattern_api.GetPatternOutlinePoints" in hits["matches"]
    assert session.api_search("zzzznope")["total"] == 0


def test_checkpoint_writes_a_file(session):
    cp = session.save_checkpoint("my-label")
    assert cp["exists"] is True
    assert "my-label" in cp["path"]
    assert cp["via"] == "export_api.ExportZPrjW"


def test_look_returns_both_views(session):
    session.status()
    out = session.look()
    assert {i["view"] for i in out["images"]} == {"3d", "2d"}
    assert all(i["exists"] for i in out["images"])


def test_look_explains_an_unavailable_view(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    surface = dict(V11_SURFACE)
    surface["export_api"] = ["ExportZPrjW", "ExportThumbnail3D"]
    s = Session(client=FakeClo(surface=surface))
    out = s.look()
    assert {i["view"] for i in out["images"]} == {"3d"}
    assert out["unavailable"][0]["view"] == "2d"


def test_run_python_escape_hatch(session):
    session.client.request = (
        lambda op, params=None, timeout=None: 42 if op == "exec" else None
    )
    assert session.run_python("result = 42")["result"] == 42


def test_scene_notes_the_limits_of_an_old_build(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    old = dict(V11_SURFACE)
    old["pattern_api"] = [f for f in V11_SURFACE["pattern_api"]
                          if f != "GetPatternLineInfo"]
    sc = Session(client=FakeClo(surface=old)).scene()
    assert any("GetPatternLineInfo is unavailable" in n for n in sc["notes"])
    # Editing is still possible, just with weaker seam checking.
    assert sc["piece_count"] == 2


# ---- first-run setup -----------------------------------------------------

def test_bridge_setup_copies_the_plugin_somewhere_findable(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Documents").mkdir()

    client = FakeClo()
    monkeypatch.setattr(client, "available", lambda: False)
    out = Session(client=client).bridge_setup()

    assert out["already_running"] is False
    placed = os.path.join(str(tmp_path), "Documents", "clo-mcp",
                          "clo_mcp_plugin.py")
    assert out["plugin_file"] == placed
    assert os.path.exists(placed)
    # The real plug-in, not a stub.
    assert "clo-mcp bridge" in open(placed).read()
    # The path the user must paste appears in the steps they are shown.
    assert any(placed in step for step in out["steps"])
    assert any("Plug-in Manager" in step for step in out["steps"])


def test_bridge_setup_says_nothing_to_do_when_already_connected(session):
    out = session.bridge_setup()
    assert out["already_running"] is True
    assert "already running" in out["message"]


def test_the_plugin_file_is_locatable_in_this_install():
    from clo_mcp.operations import find_plugin_file
    path = find_plugin_file()
    assert path.is_file()
    assert "clo-mcp bridge" in path.read_text()


def test_setup_steps_use_the_right_file_picker_for_the_platform(
    tmp_path, monkeypatch
):
    """Pasting a path into a macOS file dialog needs Cmd+Shift+G, which is not
    discoverable -- someone following the steps has to be told."""
    import clo_mcp.operations as ops
    monkeypatch.delenv("USERPROFILE", raising=False)
    monkeypatch.setattr(ops.os.path, "expanduser", lambda _p: str(tmp_path))
    (tmp_path / "Documents").mkdir()
    client = FakeClo()
    monkeypatch.setattr(client, "available", lambda: False)

    monkeypatch.setattr(ops.sys, "platform", "darwin")
    mac = Session(client=client).bridge_setup()
    assert any("Cmd+Shift+G" in step for step in mac["steps"])
    assert mac["platform"] == "darwin"

    monkeypatch.setattr(ops.sys, "platform", "win32")
    win = Session(client=client).bridge_setup()
    assert not any("Cmd+Shift+G" in step for step in win["steps"])
    assert any("paste this path and open it" in step for step in win["steps"])


# ---- the bundled library -------------------------------------------------

def _fake_assets(tmp_path):
    root = tmp_path / "Assets"
    (root / "Garment").mkdir(parents=True)
    (root / "Avatar").mkdir(parents=True)
    (root / "Modular" / "Womens_Jackets").mkdir(parents=True)
    for rel in ("Garment/Male_T-shirt.zpac", "Garment/Female_T-shirt.zpac",
                "Avatar/Female_Emma.avt",
                "Modular/Womens_Jackets/Single_Breasted.zmod",
                "Modular/Womens_Jackets/Double_Breasted.zmod",
                "Garment/notes.txt"):
        (root / rel).write_bytes(b"x")
    return root


def test_library_reads_what_the_install_actually_ships(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    root = _fake_assets(tmp_path)
    client = FakeClo()
    client.surface["utility_api"] = sorted(
        client.surface["utility_api"] + ["GetCLOAssetFolderPath"])
    monkeypatch.setattr(
        client, "_dispatch",
        lambda mod, fn, args, _o=client._dispatch: (
            str(root) if fn == "GetCLOAssetFolderPath" else _o(mod, fn, args)))

    session = Session(client=client)

    # Grouped by default: a real install has ~300 blocks and returning every
    # path is tens of kilobytes the caller did not ask for.
    lib = session.library()
    assert lib["total"] == 5, "the .txt must not be counted"
    assert lib["garments"]["count"] == 2
    assert lib["blocks"]["count"] == 2
    assert "Womens_Jackets" in next(iter(lib["blocks"]["folders"]))
    assert set(lib["garments"]["examples"]) == {
        "Male_T-shirt", "Female_T-shirt"}
    assert "detail_hint" in lib
    assert "clo_open_library_item" in lib["note"]

    # detail=True gives the paths.
    full = session.library(detail=True)
    assert {g["name"] for g in full["garments"]} == {
        "Male_T-shirt", "Female_T-shirt"}
    assert full["avatars"][0]["name"] == "Female_Emma"
    assert all("path" in b for b in full["blocks"])
    assert "detail_hint" not in full


def test_library_explains_an_empty_asset_folder(tmp_path, monkeypatch):
    """CLO's own library goes empty without disk access, and the fix is a
    system setting rather than anything in this package."""
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    empty = tmp_path / "Assets"
    empty.mkdir()
    client = FakeClo()
    client.surface["utility_api"] = sorted(
        client.surface["utility_api"] + ["GetCLOAssetFolderPath"])
    monkeypatch.setattr(
        client, "_dispatch",
        lambda mod, fn, args, _o=client._dispatch: (
            str(empty) if fn == "GetCLOAssetFolderPath" else _o(mod, fn, args)))
    lib = Session(client=client).library()
    assert lib["total"] == 0
    assert "full disk access" in lib["note"]


def test_opening_a_library_item_by_partial_name(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    root = _fake_assets(tmp_path)
    client = FakeClo()
    client.surface["utility_api"] = sorted(
        client.surface["utility_api"] + ["GetCLOAssetFolderPath"])
    opened = []
    real = client._dispatch

    def dispatch(mod, fn, args):
        if fn == "GetCLOAssetFolderPath":
            return str(root)
        if fn == "ImportFileW":
            opened.append(args[0])
            return True
        return real(mod, fn, args)

    monkeypatch.setattr(client, "_dispatch", dispatch)
    s = Session(client=client)

    out = s.open_library_item("Single_Breasted")
    assert out["opened"] is True and out["via"] == "import_api.ImportFileW"
    assert opened and opened[0].endswith("Single_Breasted.zmod")

    # "T-shirt" matches two, so it must ask rather than guess.
    amb = s.open_library_item("T-shirt")
    assert amb["opened"] is False
    assert sorted(amb["ambiguous"]) == ["Garment/Female_T-shirt",
                                        "Garment/Male_T-shirt"]

    with pytest.raises(ValueError, match="nothing in the library matches"):
        s.open_library_item("tuxedo")


def test_version_is_assembled_from_the_three_getters(tmp_path, monkeypatch):
    """CLO 2026.2 has no GetCLOVersion.

    It has GetMajorVersion, GetMinorVersion and GetPatchVersion, so a probe
    that finds no single getter must ask for the pieces rather than give up
    and report 'unknown'.
    """
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    client = FakeClo(version="unknown")
    client.surface["utility_api"] = sorted(client.surface["utility_api"] + [
        "GetMajorVersion", "GetMinorVersion", "GetPatchVersion"])
    real = client._dispatch
    parts = {"GetMajorVersion": 2026, "GetMinorVersion": 2, "GetPatchVersion": 180}
    monkeypatch.setattr(
        client, "_dispatch",
        lambda mod, fn, args: parts[fn] if fn in parts else real(mod, fn, args))

    assert Session(client=client).caps().version == "2026.2.180"


def test_version_stays_unknown_when_the_pieces_are_missing(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    client = FakeClo(version="unknown")
    assert Session(client=client).caps().version == "unknown"


# ---- registering the plug-in in CLO --------------------------------------

def test_registering_writes_cloes_plugin_list(tmp_path, monkeypatch):
    """CLO's Plug-in Manager just writes a JSON list, so the five clicks it
    takes can be done for the user instead."""
    import clo_mcp.operations as ops
    plugins = tmp_path / "CLO" / "Plugins"
    plugins.mkdir(parents=True)
    registry = plugins / "pluginSettings.json"
    registry.write_text(json.dumps({"plugins": [], "version": 2}))
    monkeypatch.setattr(ops, "PLUGIN_REGISTRY_CANDIDATES", (str(plugins),))

    out = ops.register_in_clo(Path(str(tmp_path / "clo_mcp_plugin.py")))
    assert out["registered"] is True and out["already_present"] is False

    data = json.loads(registry.read_text())
    entry = data["plugins"][0]
    assert entry["m_PlugInTitle"] == "Claude Bridge"
    assert entry["m_SourceType"] == "script"
    assert entry["m_BaseMenuTreeByObjectName"] == "Plugins / Plug-in"
    assert entry["m_PlugInFileName"].endswith("clo_mcp_plugin.py")
    assert "\\" not in entry["m_PlugInFileName"], "CLO stores forward slashes"


def test_registering_keeps_other_plugins_and_backs_the_file_up(tmp_path, monkeypatch):
    """This is the user's CLO configuration, not ours to lose."""
    import clo_mcp.operations as ops
    plugins = tmp_path / "Plugins"
    plugins.mkdir()
    registry = plugins / "pluginSettings.json"
    existing = {"plugins": [{"m_PlugInTitle": "SomeoneElse",
                             "m_PlugInFileName": "C:/other/thing.dll",
                             "m_SourceType": "dll"}], "version": 2}
    registry.write_text(json.dumps(existing))
    monkeypatch.setattr(ops, "PLUGIN_REGISTRY_CANDIDATES", (str(plugins),))

    ops.register_in_clo(Path("C:/x/clo_mcp_plugin.py"))
    data = json.loads(registry.read_text())
    titles = [p["m_PlugInTitle"] for p in data["plugins"]]
    assert titles == ["SomeoneElse", "Claude Bridge"]
    backup = plugins / "pluginSettings.json.before-clo-mcp"
    assert backup.exists()
    assert json.loads(backup.read_text()) == existing


def test_registering_twice_is_a_no_op(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    plugins = tmp_path / "Plugins"
    plugins.mkdir()
    (plugins / "pluginSettings.json").write_text('{"plugins": [], "version": 2}')
    monkeypatch.setattr(ops, "PLUGIN_REGISTRY_CANDIDATES", (str(plugins),))
    path = Path("C:/x/clo_mcp_plugin.py")
    ops.register_in_clo(path)
    second = ops.register_in_clo(path)
    assert second["already_present"] is True
    data = json.loads((plugins / "pluginSettings.json").read_text())
    assert len(data["plugins"]) == 1


def test_an_unreadable_registry_falls_back_to_the_manual_steps(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    plugins = tmp_path / "Plugins"
    plugins.mkdir()
    (plugins / "pluginSettings.json").write_text("{ not json")
    monkeypatch.setattr(ops, "PLUGIN_REGISTRY_CANDIDATES", (str(plugins),))
    out = ops.register_in_clo(Path("C:/x/p.py"))
    assert out["registered"] is False
    assert "Plug-in Manager" in out["reason"]


def test_no_registry_anywhere_is_reported_not_crashed(monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "PLUGIN_REGISTRY_CANDIDATES", ("/nope/nowhere",))
    out = ops.register_in_clo(Path("/x/p.py"))
    assert out["registered"] is False and "could not find" in out["reason"]


def test_setup_tells_the_user_it_only_needs_one_click(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Documents").mkdir()
    plugins = tmp_path / "Plugins"
    plugins.mkdir()
    (plugins / "pluginSettings.json").write_text('{"plugins": [], "version": 2}')
    monkeypatch.setattr(ops, "PLUGIN_REGISTRY_CANDIDATES", (str(plugins),))
    client = FakeClo()
    monkeypatch.setattr(client, "available", lambda: False)

    out = Session(client=client).bridge_setup()
    assert out["registered_automatically"] is True
    assert not any("Plug-in Manager" in s for s in out["steps"])
    assert any("Claude Bridge" in s for s in out["steps"])
    # The distinction that caused the confusion in the first place.
    assert "does not run the script by itself" in out["note"]


# ---- signatures, dirty documents, and keeping the view in sync -----------

def test_checkpoint_passes_the_thumbnail_flag(session):
    """CLO's ExportZPrjW wants (path, bCreateThumbnail).

    Calling it with the path alone raises TypeError, which meant every
    restore point silently failed -- the one safeguard every edit leans on.
    """
    cp = session.save_checkpoint("sig")
    assert cp["exists"] is True
    assert cp["clears_unsaved_flag"] is True


def test_call_variants_tries_the_next_shape(session):
    calls = []
    real = session.client._dispatch

    def dispatch(mod, fn, args):
        calls.append(len(args))
        if fn == "Simulate" and len(args) != 2:
            raise TypeError("incompatible function arguments")
        return None

    session.client._dispatch = dispatch
    session._call_variants("utility_api", "Simulate", (), (1,), (1, 2))
    assert calls == [0, 1, 2], "should try each shape in order"
    session.client._dispatch = real


def test_call_variants_gives_up_with_a_useful_message(session):
    def dispatch(mod, fn, args):
        raise TypeError("incompatible function arguments")
    session.client._dispatch = dispatch
    with pytest.raises(Exception, match="no known argument shape fits"):
        session._call_variants("utility_api", "Nope", (), (1,))


def test_real_errors_are_not_swallowed_by_the_variant_search(session):
    def dispatch(mod, fn, args):
        raise RuntimeError("CLO is on fire")
    session.client._dispatch = dispatch
    with pytest.raises(Exception, match="on fire"):
        session._call_variants("utility_api", "Simulate", (), (1,))


def test_a_dirty_document_is_saved_before_opening_anything(tmp_path, monkeypatch):
    """An import against unsaved changes makes CLO show a modal save prompt,
    and while that is up CLO stops answering the bridge entirely. Saving
    first avoids the prompt and protects the work in one move."""
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    root = _fake_assets(tmp_path)
    client = FakeClo()
    client.dirty = True
    client.surface["utility_api"] = sorted(
        client.surface["utility_api"] + ["GetCLOAssetFolderPath"])
    real = client._dispatch
    monkeypatch.setattr(
        client, "_dispatch",
        lambda mod, fn, args: str(root) if fn == "GetCLOAssetFolderPath"
        else real(mod, fn, args))

    s = Session(client=client)
    out = s.open_library_item("Single_Breasted")
    assert out["opened"] is True
    assert out["saved_first"] is True
    assert out["checkpoint"]["exists"] is True
    assert client.dirty is False, "saving should have cleared the flag"


def test_a_clean_document_is_opened_without_a_needless_save(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    root = _fake_assets(tmp_path)
    client = FakeClo()
    client.dirty = False
    client.surface["utility_api"] = sorted(
        client.surface["utility_api"] + ["GetCLOAssetFolderPath"])
    real = client._dispatch
    monkeypatch.setattr(
        client, "_dispatch",
        lambda mod, fn, args: str(root) if fn == "GetCLOAssetFolderPath"
        else real(mod, fn, args))
    out = Session(client=client).open_library_item("Single_Breasted")
    assert "saved_first" not in out
    assert client.written == [], "nothing should have been saved"


def test_the_view_is_fitted_after_the_scene_changes(session):
    """Work the user cannot see may as well not have happened: a pattern
    imported off-screen looks exactly like one that failed to import."""
    before = session.client.zoomed
    plan = session.plan_fit_change([0, 1], -20.0)
    out = session.apply_plan(plan["plan_id"], simulate=False, look=False)
    assert out["applied"] is True
    assert out["view_fitted"] is True
    assert session.client.zoomed > before


def test_is_dirty_reports_none_when_the_build_cannot_tell(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))
    surface = dict(V11_SURFACE)
    surface["utility_api"] = [f for f in V11_SURFACE["utility_api"]
                              if f != "CheckZPRJForUnsavedChanges"]
    assert Session(client=FakeClo(surface=surface)).is_dirty() is None


# ---------------------------------------------------------------------------
# Unfreezing CLO
#
# A stranded progress bar is indistinguishable from a crash to anyone
# looking at the window, and it was the first thing that happened in real
# use. These pin the recovery.
# ---------------------------------------------------------------------------

def test_unstick_takes_down_a_stranded_progress_bar():
    clo = FakeClo()
    clo.progress_bar_up = True
    s = Session(client=clo)

    out = s.unstick()

    assert clo.progress_bar_up is False
    assert "DeleteProgressBar" in out["cleared"]
    assert out["bridge_reachable"] is True


def test_unstick_repaints_the_windows_too():
    """Clearing the bar is not enough; the window has to be told to paint."""
    clo = FakeClo()
    clo.progress_bar_up = True
    s = Session(client=clo)

    s.unstick()

    assert clo.repainted >= 1


def test_unstick_is_harmless_when_nothing_is_wrong():
    clo = FakeClo()
    s = Session(client=clo)

    out = s.unstick()

    assert out["bridge_reachable"] is True
    assert clo.progress_bar_up is False


def test_delete_progress_bar_must_be_called_with_bforce():
    """The arity trap that cost every checkpoint its restore point, again.

    DeleteProgressBar(bForce) raises when called bare, so a cleanup path
    that omits it silently never runs and the UI stays stranded.
    """
    clo = FakeClo()
    with pytest.raises(Exception):
        clo._dispatch("utility_api", "DeleteProgressBar", [])

    clo.progress_bar_up = True
    clo._dispatch("utility_api", "DeleteProgressBar", [True])
    assert clo.progress_bar_up is False


def test_unstick_reports_plainly_when_the_bridge_is_gone():
    """A dead bridge is a different problem and must not look like this one."""
    clo = FakeClo()

    def refuse(op, params=None, timeout=None):
        raise BridgeError("connection refused")

    clo.request = refuse
    s = Session(client=clo)

    out = s.unstick()

    assert out["bridge_reachable"] is False
    assert out["cleared"] == []
    assert "Claude Bridge" in out["note"]


def test_unstick_says_a_dialog_may_be_waiting_when_nothing_was_stranded():
    """If nothing was stuck, the honest answer is that a human must look."""
    clo = FakeClo()
    clo.surface["utility_api"] = [
        f for f in clo.surface["utility_api"] if f != "DeleteProgressBar"
    ]
    s = Session(client=clo)

    out = s.unstick()

    assert "DeleteProgressBar" not in out["cleared"]
    assert "modal dialog" in out["note"]


# ---------------------------------------------------------------------------
# Version skew between the server and the script loaded in CLO
#
# Iterating from a clone means a pull updates the server at once while the
# script inside CLO stays whatever was loaded when it started. The first
# time this happened the failure was reported as "bridge not reachable",
# which sends you to restart a script that is running perfectly well.
# ---------------------------------------------------------------------------

def test_plugin_version_matches_the_manifest():
    """They are compared at runtime, so they must not drift."""
    import json
    from clo_mcp.operations import bundled_plugin_version

    root = pathlib.Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "manifest.json").read_text())

    assert bundled_plugin_version() == manifest["version"]


def test_status_warns_when_the_script_in_clo_is_older():
    clo = FakeClo()
    clo.plugin_version = "0.1.0"

    st = Session(client=clo).status()

    assert st["connected"] is True
    assert st["plugin_stale"] is True
    assert st["plugin_version"] == "0.1.0"
    assert "clo_bridge_setup" in st["warning"]


def test_status_is_quiet_when_the_script_is_current():
    st = Session(client=FakeClo()).status()

    assert st.get("plugin_stale") is not True
    assert "warning" not in st


def test_an_op_the_old_script_lacks_is_not_reported_as_unreachable():
    """The bug this came from.

    The bridge answered "unknown op", which means it is alive. Calling that
    unreachable is the wrong diagnosis and the wrong advice.
    """
    clo = FakeClo()
    clo.ops.discard("unstick")

    out = Session(client=clo).unstick()

    assert out["bridge_reachable"] is True
    assert out["plugin_stale"] is True
    assert "predates" in out["note"]


def test_stale_and_unreachable_are_different_exception_types():
    from clo_mcp.client import BridgeError, BridgeUnreachable, StalePlugin

    assert issubclass(BridgeUnreachable, BridgeError)
    assert issubclass(StalePlugin, BridgeError)
    assert not issubclass(StalePlugin, BridgeUnreachable)


def test_bridge_setup_refreshes_the_file_when_the_running_script_is_stale(
    tmp_path, monkeypatch
):
    """The case that blocked the upgrade.

    bridge_setup used to return "already running, nothing to do" whenever a
    bridge answered, so there was no way to get a newer script onto disk
    without killing the old one first.
    """
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Documents").mkdir()

    clo = FakeClo()
    clo.plugin_version = "0.1.0"
    monkeypatch.setattr(clo, "available", lambda: True)

    out = Session(client=clo).bridge_setup()

    assert out["plugin_stale"] is True
    assert out["plugin_version_running"] == "0.1.0"
    placed = tmp_path / "Documents" / "clo-mcp" / "clo_mcp_plugin.py"
    assert placed.exists(), "the newer script must reach disk"
    assert "PLUGIN_VERSION" in placed.read_text(encoding="utf-8")
    assert any("Claude Bridge" in step for step in out["steps"])


def test_bridge_setup_does_nothing_when_the_running_script_is_current(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Documents").mkdir()

    clo = FakeClo()
    monkeypatch.setattr(clo, "available", lambda: True)

    out = Session(client=clo).bridge_setup()

    assert out["already_running"] is True
    assert out.get("plugin_stale") is not True
    assert not (tmp_path / "Documents" / "clo-mcp").exists()


def test_bridge_setup_force_rewrites_even_when_current(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "Documents").mkdir()

    clo = FakeClo()
    monkeypatch.setattr(clo, "available", lambda: True)

    out = Session(client=clo).bridge_setup(force=True)

    assert out["already_running"] is False
    assert (tmp_path / "Documents" / "clo-mcp" / "clo_mcp_plugin.py").exists()


def test_simulate_always_passes_a_step_count():
    """CLO 2026.2's Simulate(_steps: int) raises on a bare call.

    The default path used to send no argument and only fall back to a bare
    call when a count *had* been given, so `clo_simulate()` with no
    arguments could never succeed.
    """
    clo = FakeClo()
    s = Session(client=clo)

    out = s.simulate()

    assert out["ran"] is True
    assert out["steps"] == DEFAULT_SIMULATE_STEPS
    assert clo.sim_steps_total == DEFAULT_SIMULATE_STEPS


def test_simulate_honours_an_explicit_step_count():
    clo = FakeClo()
    Session(client=clo).simulate(steps=7)

    assert clo.sim_steps_total == 7


def test_a_bare_simulate_call_raises_in_the_fake_too():
    """Guards the guard: if the fake ever accepts a bare call again, the
    test above stops proving anything."""
    clo = FakeClo()
    with pytest.raises(Exception):
        clo._dispatch("utility_api", "Simulate", [])


def test_simulation_is_sliced_so_clo_keeps_painting():
    """Every CLO call runs on CLO's GUI thread, so one long Simulate is one
    long freeze. Each bridge round trip is a separate timer tick, so
    slicing hands the main thread back to Qt between slices."""
    clo = FakeClo()

    out = Session(client=clo).simulate(steps=40)

    assert out["steps"] == 40
    assert clo.sim_steps_total == 40
    assert out["chunks"] > 1, "a 40-step drape must not be one blocking call"
    assert max(clo.sim_step_sizes) <= SIMULATE_CHUNK_STEPS


def test_slicing_still_adds_up_for_an_awkward_count():
    clo = FakeClo()
    Session(client=clo).simulate(steps=13)

    assert clo.sim_steps_total == 13
    assert max(clo.sim_step_sizes) <= SIMULATE_CHUNK_STEPS


def test_a_build_whose_simulate_takes_no_argument_still_runs():
    """Cannot be sliced, so it runs once rather than failing."""
    clo = FakeClo()
    real = clo._dispatch

    def only_bare(module, fn, args):
        if fn == "Simulate" and len(args) != 0:
            raise RuntimeError("this build takes no argument")
        if fn == "Simulate":
            clo.simulated += 1
            return None
        return real(module, fn, args)

    clo._dispatch = only_bare
    out = Session(client=clo).simulate(steps=40)

    assert out["ran"] is True
    assert clo.simulated == 1


# ---------------------------------------------------------------------------
# Avatars
#
# Importing a block brings pattern pieces and no body, so a garment
# simulates against nothing. That is not obviously a missing avatar when
# you look at it -- it reads as a drape that went wrong.
# ---------------------------------------------------------------------------

def _fake_avatar_assets(tmp_path):
    for group, names in (("Female", ["FV2.1_Mia"]),
                         ("Male", ["MV2.1_Luka"]),
                         ("Mannequin", ["FV2.1_Mannequin"])):
        d = tmp_path / "Avatar" / group
        d.mkdir(parents=True)
        for n in names:
            (d / (n + ".avt")).write_bytes(b"fake avatar")
    return tmp_path


def test_avatars_are_discovered_from_the_install(tmp_path):
    clo = FakeClo()
    clo.asset_root = str(_fake_avatar_assets(tmp_path))

    found = Session(client=clo).avatars()

    assert {a["name"] for a in found} == {
        "FV2.1_Mia", "MV2.1_Luka", "FV2.1_Mannequin"}
    assert {a["group"] for a in found} == {"Female", "Male", "Mannequin"}


def test_load_avatar_matches_on_part_of_a_name(tmp_path):
    clo = FakeClo()
    clo.asset_root = str(_fake_avatar_assets(tmp_path))

    out = Session(client=clo).load_avatar("mia")

    assert out["loaded"] is True
    assert out["name"] == "FV2.1_Mia"
    assert clo.avatar_loaded.endswith("FV2.1_Mia.avt")


def test_load_avatar_matches_on_a_group(tmp_path):
    clo = FakeClo()
    clo.asset_root = str(_fake_avatar_assets(tmp_path))

    out = Session(client=clo).load_avatar("Mannequin")

    assert out["name"] == "FV2.1_Mannequin"


def test_a_wrong_avatar_name_lists_the_real_ones(tmp_path):
    clo = FakeClo()
    clo.asset_root = str(_fake_avatar_assets(tmp_path))

    out = Session(client=clo).load_avatar("Brenda")

    assert out["loaded"] is False
    assert "FV2.1_Mia" in out["available"]


def test_load_avatar_warns_when_clo_reports_no_valid_avatar(tmp_path):
    """ImportAvatar returning true is not proof a body arrived."""
    clo = FakeClo()
    clo.asset_root = str(_fake_avatar_assets(tmp_path))
    real = clo.request

    def no_body(op, params=None, timeout=None):
        if op == "import_avatar":
            return {"loaded": True, "valid": False}
        return real(op, params, timeout)

    clo.request = no_body
    out = Session(client=clo).load_avatar("mia")

    assert "warning" in out


def test_load_avatar_checkpoints_a_dirty_document_first(tmp_path):
    """An import against unsaved changes makes CLO raise a modal."""
    clo = FakeClo()
    clo.asset_root = str(_fake_avatar_assets(tmp_path))
    clo.dirty = True

    out = Session(client=clo).load_avatar("mia")

    assert out.get("saved_first") is True
    assert clo.dirty is False


# ---------------------------------------------------------------------------
# Is the bridge holding CLO's main thread?
#
# The failure that hid all day. With no usable OS timer the bridge fell
# into a loop that serves this socket perfectly while never returning the
# GUI thread to Qt -- so every health check passed and CLO was frozen the
# whole time. Nothing distinguished the two states from outside.
# ---------------------------------------------------------------------------

def test_status_is_quiet_when_a_real_timer_is_driving_the_bridge():
    st = Session(client=FakeClo()).status()

    assert st["backend"] == "win32-message-window"
    assert st.get("clo_is_frozen") is not True
    assert "warning" not in st


def test_status_says_clo_is_frozen_when_there_is_no_timer():
    clo = FakeClo()
    clo.backend = "none"
    clo.timer_id = None
    clo.timer_error = "module 'ctypes.wintypes' has no attribute 'UINT_PTR'"

    st = Session(client=clo).status()

    assert st["connected"] is True, "the bridge answers; that was the trap"
    assert st["clo_is_frozen"] is True
    assert "main thread" in st["warning"]
    assert "UINT_PTR" in st["warning"], "say why, not just that"


def test_a_backend_name_without_a_timer_id_still_counts_as_frozen():
    clo = FakeClo()
    clo.timer_id = None

    st = Session(client=clo).status()

    assert st["clo_is_frozen"] is True


def test_timer_health_sees_ticks_advancing_on_their_own():
    clo = FakeClo()
    real = clo.request

    def ticking(op, params=None, timeout=None):
        # Stand in for a timer firing while nobody is asking anything.
        if op == "ping":
            clo.ticks += 20
        return real(op, params, timeout)

    clo.request = ticking
    out = Session(client=clo).timer_health()

    assert out["timer_firing"] is True


def test_timer_health_catches_a_bridge_that_only_moves_when_asked():
    """A blocking loop ticks only while servicing a request, so its count
    advances by exactly the requests made -- never on its own."""
    clo = FakeClo()
    out = Session(client=clo).timer_health()

    assert out["timer_firing"] is False
    assert "frozen" in out["note"]


def test_timer_health_is_honest_about_an_older_plugin():
    clo = FakeClo()
    real = clo.request

    def no_ticks(op, params=None, timeout=None):
        got = dict(real(op, params, timeout) or {})
        got.pop("ticks", None)
        return got

    clo.request = no_ticks
    out = Session(client=clo).timer_health()

    assert out["known"] is False


# ---------------------------------------------------------------------------
# The y frame on the WRITE path
#
# GetPatternOutlinePoints and MovePatternPoint do not share a y axis. The
# read-side mismatch was found and fixed in the morning; the write side was
# never checked, so every point edit this package made mirrored the point
# about a per-piece constant. Against a real CLO block that turned a
# widening into a self-intersecting outline.
# ---------------------------------------------------------------------------

def test_a_move_lands_where_the_plan_asked_when_clo_mirrors_y(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))

    clo = FakeClo()
    clo.y_flip = 1034.56          # the constant measured on CLO 2026.2.180
    s = Session(client=clo)

    before = [list(p) for p in clo.outlines[0]]
    plan = s.plan_fit_change(pieces=[0], delta_mm=-20.0)
    assert plan["safe_to_apply"], plan.get("violations")
    out = s.apply_plan(plan["plan_id"], simulate=False, look=False)

    assert out["applied"] is True, out.get("verification")
    after = clo.outlines[0]
    # Nothing may have been mirrored: a flipped point shows up as a huge
    # y change on an edit that only moved x.
    for i, (b, a) in enumerate(zip(before, after)):
        assert abs(a[1] - b[1]) < 1.0, (
            "point %d moved in y by %.1f mm on a width-only edit"
            % (i, a[1] - b[1]))


def test_the_same_edit_is_unmirrored_when_the_axes_agree(tmp_path, monkeypatch):
    """A build whose frames match must not have the correction applied."""
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))

    clo = FakeClo()
    clo.y_flip = None
    s = Session(client=clo)

    before = [list(p) for p in clo.outlines[0]]
    plan = s.plan_fit_change(pieces=[0], delta_mm=-20.0)
    out = s.apply_plan(plan["plan_id"], simulate=False, look=False)

    assert out["applied"] is True
    for b, a in zip(before, clo.outlines[0]):
        assert abs(a[1] - b[1]) < 1.0


def test_writing_is_refused_when_the_y_frame_cannot_be_determined(tmp_path, monkeypatch):
    """Guessing the frame corrupts geometry silently, so refuse instead."""
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))

    clo = FakeClo()
    clo.y_flip = 1034.56
    s = Session(client=clo)
    plan = s.plan_fit_change(pieces=[0], delta_mm=-20.0)

    # A build that reports no line endpoints leaves nothing to derive from.
    real = clo._line_info
    clo._line_info = lambda i: json.dumps({"lineCount": 0, "lines": []})
    out = s.apply_plan(plan["plan_id"], simulate=False, look=False)
    clo._line_info = real

    assert out["applied"] is False
    assert "y frame" in out["reason"]


def test_a_widening_that_crosses_the_origin_still_verifies(tmp_path, monkeypatch):
    """The failure that blocked the first real garment edit.

    Widening a trouser panel pushes its centre-front edge past x=0. CLO
    will not store a negative coordinate -- it translates the whole piece
    back to the origin -- so every point reported as misplaced by the same
    43mm while the shape was perfectly correct.
    """
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))

    clo = FakeClo()
    clo.y_flip = 1034.56
    clo.renormalise = True
    s = Session(client=clo)

    # Let the panel out far enough that the plan reaches a negative x.
    plan = s.plan_fit_change(pieces=[0], delta_mm=160.0)
    assert plan["safe_to_apply"], plan.get("violations")
    out = s.apply_plan(plan["plan_id"], simulate=False, look=False)

    assert out["applied"] is True, out.get("verification")


def test_the_shape_is_right_even_though_the_origin_moved(tmp_path, monkeypatch):
    """What matters is the piece's size, not where CLO parks it."""
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))

    clo = FakeClo()
    clo.y_flip = 1034.56
    s = Session(client=clo)

    before_pts = [list(p) for p in clo.outlines[0]]
    width_before = max(p[0] for p in before_pts) - min(p[0] for p in before_pts)

    plan = s.plan_fit_change(pieces=[0], delta_mm=160.0)
    s.apply_plan(plan["plan_id"], simulate=False, look=False)

    after = clo.outlines[0]
    width_after = max(p[0] for p in after) - min(p[0] for p in after)
    assert abs((width_after - width_before) - 160.0) < 2.0, (
        "the panel should be 160mm wider regardless of where its origin is")
    assert min(p[0] for p in after) == 0.0, "CLO always reports min_x of zero"


def test_moves_are_ordered_so_a_point_never_crosses_a_stationary_neighbour():
    """CLO refuses a move that would make the outline cross itself, and
    says nothing when it does -- the point stays put and only a read-back
    notices. Measured on 2026.2.180: point 13 of the trouser front would
    not move while 12, 14 and 15 all did, because index order walked it
    into a neighbour that had not moved yet."""
    from clo_mcp.operations import order_moves_by_travel

    # Four points in a row, all shifting right by 50mm. In index order the
    # first would land on top of the second.
    moves = [PointMove(0, i, Pt(x, 0.0), Pt(x + 50.0, 0.0))
             for i, x in enumerate((0.0, 40.0, 80.0, 120.0))]

    ordered = order_moves_by_travel(moves)

    assert [m.point_index for m in ordered] == [3, 2, 1, 0], (
        "rightward moves must run rightmost-first")


def test_leftward_moves_run_the_other_way():
    from clo_mcp.operations import order_moves_by_travel

    moves = [PointMove(0, i, Pt(x, 0.0), Pt(x - 50.0, 0.0))
             for i, x in enumerate((0.0, 40.0, 80.0, 120.0))]

    ordered = order_moves_by_travel(moves)

    assert [m.point_index for m in ordered] == [0, 1, 2, 3]


def test_a_widening_moves_both_sides_outward_without_collision():
    """The real case: a panel let out moves its left edge left and its
    right edge right, and neither group may walk through the other."""
    from clo_mcp.operations import order_moves_by_travel

    moves = [
        PointMove(0, 0, Pt(0.0, 0.0), Pt(-30.0, 0.0)),     # left edge, left
        PointMove(0, 1, Pt(100.0, 0.0), Pt(130.0, 0.0)),   # right edge, right
        PointMove(0, 2, Pt(60.0, 0.0), Pt(90.0, 0.0)),     # right-ish, right
        PointMove(0, 3, Pt(40.0, 0.0), Pt(10.0, 0.0)),     # left-ish, left
    ]

    ordered = order_moves_by_travel(moves)
    rightward = [m.before.x for m in ordered if m.after.x >= m.before.x]
    leftward = [m.before.x for m in ordered if m.after.x < m.before.x]

    assert rightward == sorted(rightward, reverse=True)
    assert leftward == sorted(leftward)


# ---------------------------------------------------------------------------
# A piece that does not sit at the world origin
#
# The trouser front happens to sit at world x = 0 in CLO's 2D window, so
# writing bounding-box-relative x "worked" on it and the mismatch went
# unnoticed. The back panel beside it sits 411.79mm to the right, and every
# write to it landed 411.79mm out. Two workarounds were built on the wrong
# explanation before one point was moved at a time and watched.
# ---------------------------------------------------------------------------

def test_a_piece_away_from_the_world_origin_is_edited_correctly(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))

    clo = FakeClo()
    clo.y_flip = 1037.11
    clo.world_x = {0: 411.79}        # as measured for the trouser back
    s = Session(client=clo)

    before = [list(q) for q in clo.outlines[0]]
    width_before = max(q[0] for q in before) - min(q[0] for q in before)

    plan = s.plan_fit_change(pieces=[0], delta_mm=160.0)
    assert plan["safe_to_apply"], plan.get("violations")
    out = s.apply_plan(plan["plan_id"], simulate=False, look=False)

    assert out["applied"] is True, out.get("verification")
    after = clo.outlines[0]
    width_after = max(q[0] for q in after) - min(q[0] for q in after)
    assert abs((width_after - width_before) - 160.0) < 2.0


def test_the_world_offset_is_read_from_the_line_data():
    clo = FakeClo()
    clo.y_flip = 1037.11
    clo.world_x = {0: 411.79, 1: -339.1}
    scene = Session(client=clo)._scene([0, 1])

    assert abs(scene.by_index(0).x_offset() - 411.79) < 0.01
    assert abs(scene.by_index(1).x_offset() + 339.1) < 0.01


def test_seams_still_measure_on_a_piece_away_from_the_origin():
    """The line-to-point mapping was checked on x, which only matched for
    a piece sitting at world zero."""
    clo = FakeClo()
    clo.y_flip = 1037.11
    clo.world_x = {0: 411.79}
    piece = Session(client=clo)._scene([0]).by_index(0)

    assert piece.line_index_offset() is not None or all(
        piece.line_length_now(ln.index) > 0 for ln in piece.lines)
    for ln in piece.lines:
        assert abs(piece.line_length_now(ln.index) - ln.length) < 1.0


# ---------------------------------------------------------------------------
# Fabric and internal shapes
# ---------------------------------------------------------------------------

def _fake_fabrics(tmp_path):
    d = tmp_path / "Fabric"
    d.mkdir(parents=True)
    for n in ("V2_Woven_Denim_1", "V2_Knit_Jersey_1"):
        (d / (n + ".zfab")).write_bytes(b"fake fabric")
    return tmp_path


def test_a_bundled_fabric_goes_on_every_piece(tmp_path):
    clo = FakeClo()
    clo.asset_root = str(_fake_fabrics(tmp_path))

    out = Session(client=clo).set_fabric("denim")

    assert out["assigned"] is True
    assert out["fabric"] == "V2_Woven_Denim_1"
    assert set(clo.piece_fabric) == {0, 1}


def test_a_fabric_can_go_on_chosen_pieces_only(tmp_path):
    clo = FakeClo()
    clo.asset_root = str(_fake_fabrics(tmp_path))

    Session(client=clo).set_fabric("denim", [1])

    assert set(clo.piece_fabric) == {1}


def test_an_unknown_fabric_lists_what_the_install_has(tmp_path):
    clo = FakeClo()
    clo.asset_root = str(_fake_fabrics(tmp_path))

    out = Session(client=clo).set_fabric("tweed")

    assert out["assigned"] is False
    assert "V2_Woven_Denim_1" in out["available"]


def test_an_internal_shape_lands_where_asked_on_a_piece_away_from_the_origin():
    """Fed piece-relative numbers, CLO drew the first pocket 220mm off the
    panel. The shape has to be converted to the world frame first."""
    clo = FakeClo()
    clo.y_flip = 1037.11
    clo.world_x = {0: 369.62}
    pocket = [[150.0, 185.0], [290.0, 185.0], [290.0, 310.0], [220.0, 335.0], [150.0, 310.0]]

    out = Session(client=clo).add_internal_shape(0, pocket, closed=True)

    assert out["created"] is True
    assert out["landed_where_asked"] is True
    assert out["read_back"] == [[float(x), float(y)] for x, y in pocket]


def test_an_internal_shape_that_did_not_appear_is_reported():
    clo = FakeClo()
    clo.y_flip = 1037.11
    real = clo._dispatch
    clo._dispatch = lambda m, f, a: 0 if f == "CreateInternalShapeWithPoints" else real(m, f, a)

    out = Session(client=clo).add_internal_shape(0, [[10.0, 10.0], [50.0, 50.0]])

    assert out["created"] is False


def test_library_items_with_the_same_name_are_told_apart_by_folder(tmp_path):
    for who in ("Men", "Women"):
        d = tmp_path / "Blocks" / who
        d.mkdir(parents=True)
        (d / "Trousers_Basic.zmod").write_bytes(b"x")
    fake = FakeClo()
    fake.asset_root = str(tmp_path)
    s = Session(client=fake)
    vague = s.open_library_item("Trousers_Basic")
    assert vague["opened"] is False
    assert sorted(vague["ambiguous"]) == ["Blocks/Men/Trousers_Basic",
                                          "Blocks/Women/Trousers_Basic"]
    # "men" must not match inside "women".
    assert s.open_library_item("men trousers")["path"].replace("\\", "/").endswith(
        "Blocks/Men/Trousers_Basic.zmod")
    assert s.open_library_item("women trousers")["opened"] is True
    assert s.open_library_item("Blocks/Women/Trousers_Basic")["opened"] is True


def test_a_ramped_width_change_in_the_one_shot_tool_leaves_the_waist(session):
    scene = session.scene(detail=False)
    piece = scene["pieces"][0]
    measure = session.measure(0)
    ys = [row["y_mm"] for row in measure["widths"]]
    top, bottom = max(ys), min(ys)
    out = session.plan_garment_change(
        [0, 1], width_delta_mm=80,
        width_start_y=top, width_full_y=(top + bottom) / 2)
    rows = out["effect"][0]["widths"]
    assert abs(rows[0]["change_mm"]) < 1.0            # at the waist: untouched
    assert rows[-1]["change_mm"] == pytest.approx(40, abs=2)   # full below


def test_a_ramp_with_no_width_change_is_refused(session):
    with pytest.raises(ValueError):
        session.plan_garment_change([0, 1], rise_delta_mm=-20, waist_y=1000,
                                    crotch_y=700, width_start_y=900)
