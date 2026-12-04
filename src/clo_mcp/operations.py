"""The operations behind the MCP tools.

These are plain functions on a :class:`Session` so they can be exercised
without the MCP SDK and without CLO -- ``server.py`` is only a registration
shell over this module.

The shape of the tool surface is deliberate.  Other CLO servers expose a
hundred-odd thin wrappers, one per API call, which burns the model's attention
and still leaves anything unwrapped unreachable.  Here there are a dozen tools
pitched at intents, plus a generic escape hatch and a way to look up the real
signatures in the live build.  Editing is split in two on purpose: a plan is
proposed and checked without touching CLO, and only a separate call commits
it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import re
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import capabilities as caps_mod
from .capabilities import Capabilities
from .client import LONG_TIMEOUT, BridgeClient, BridgeError, BridgeUnreachable, StalePlugin
from .geometry import bbox, width_at
from .models import Scene
from .planner import (
    Ramp, describe_piece_extent, plan_circumference_change, plan_width_change,
)
from .topology import (
    EditPlan, PointMove, blocking, check_plan, infer_seam_pairs, plan_from_dict,
    plan_to_dict, verify_applied, violations_to_list,
)

# Steps for a drape when the caller did not say. Enough to settle a
# trouser without making every edit feel slow.
DEFAULT_SIMULATE_STEPS = 40

# Every CLO call runs on CLO's GUI thread, so a long one is a frozen window
# for its duration. Each bridge round trip is a separate timer tick, which
# means slicing a long job into several calls hands the main thread back to
# Qt in between and the window keeps painting. Measured at roughly 0.024s
# per simulation step, so five steps is well under a tenth of a second.
SIMULATE_CHUNK_STEPS = 5

FABRIC_WORDS = {
    "cotton": "poplin", "shirting": "poplin", "linen": "woven_plain",
    "silk": "satin", "wool": "melton", "suiting": "twill", "chino": "twill",
    "leather": "leather", "faux leather": "veganleather", "suede": "vegansuede",
    "fur": "veganfur", "knit": "knit_jersey", "stretch": "knit_jersey",
    "t-shirt": "knit_jersey", "lycra": "tricot", "spandex": "tricot",
    "swim": "tricot", "sweatshirt": "frenchterry", "fleece": "knit_fleece",
    "sheer": "chiffon", "tulle": "mesh_tulle", "lace": "knit_lace",
    "rib": "knit_rib", "scuba": "neoprene", "jeans": "denim",
}

CHECKPOINT_DIR = os.path.join(os.path.expanduser("~"), ".clo-mcp", "checkpoints")


def find_plugin_file() -> Path:
    """Locate the in-CLO plug-in, however this package was installed.

    After a pip install it lands inside the package as ``bridge_plugin.py``;
    in a checkout or an unpacked bundle it is at ``plugin/`` beside the source.
    """
    here = Path(__file__).resolve()
    candidates = [
        here.parent / "bridge_plugin.py",
        here.parents[2] / "plugin" / "clo_mcp_plugin.py",
        here.parents[1] / "plugin" / "clo_mcp_plugin.py",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError(
        "could not find the CLO plug-in file in this installation. Looked in:\n"
        + "\n".join(f"  {c}" for c in candidates)
    )


# Where CLO keeps its plug-in registry. Writing our entry here saves the
# user a trip through Plug-in Manager; the registry is a plain JSON list.
PLUGIN_REGISTRY_CANDIDATES = (
    r"C:\Users\Public\Documents\CLO\Plugins",
    "/Users/Shared/CLO/Plugins",
    os.path.join(os.path.expanduser("~"), "Documents", "CLO", "Plugins"),
)



PLUGIN_VERSION_RE = re.compile(r'^PLUGIN_VERSION\s*=\s*["\']([^"\']+)["\']', re.M)


def bundled_plugin_version() -> str | None:
    """The version of the plug-in script this server shipped with.

    Read out of the source rather than imported -- the plug-in imports CLO
    modules at the top, so it cannot be imported outside CLO.
    """
    try:
        text = find_plugin_file().read_text(encoding="utf-8")
    except (OSError, RuntimeError):
        return None
    found = PLUGIN_VERSION_RE.search(text)
    return found.group(1) if found else None


def find_plugin_registry() -> Path | None:
    """CLO's pluginSettings.json, if this install has one."""
    for folder in PLUGIN_REGISTRY_CANDIDATES:
        candidate = Path(folder) / "pluginSettings.json"
        if candidate.is_file():
            return candidate
        # A fresh install may have the folder but not the file yet.
        if Path(folder).is_dir():
            return candidate
    return None


def register_in_clo(plugin_path: Path, title: str = "Claude Bridge") -> dict[str, Any]:
    """Add the bridge to CLO's plug-in registry, so the menu entry survives.

    CLO's Plug-in Manager writes a plain JSON list, so the five clicks it
    takes can be done here instead. Existing entries are preserved and the
    previous file is kept alongside, because this is the user's CLO
    configuration and not ours to lose.

    Note this registers the plug-in; it does not run it. CLO restores the
    menu entry at startup but does not execute the script, so the bridge
    still needs one click per session.
    """
    registry = find_plugin_registry()
    if registry is None:
        return {"registered": False,
                "reason": "could not find CLO's plug-in registry on this machine"}

    wanted = str(plugin_path).replace("\\", "/")
    data: dict[str, Any] = {"plugins": [], "version": 2}
    if registry.is_file():
        try:
            data = json.loads(registry.read_text())
        except (OSError, ValueError) as exc:
            return {"registered": False,
                    "reason": f"CLO's plug-in registry is unreadable ({exc}); "
                              "register through Plug-in Manager instead",
                    "path": str(registry)}

    entries = data.setdefault("plugins", [])
    for entry in entries:
        if str(entry.get("m_PlugInFileName", "")).replace("\\", "/") == wanted:
            return {"registered": True, "already_present": True,
                    "path": str(registry), "title": entry.get("m_PlugInTitle")}

    entries.append({
        "m_AddingPositionIndex": 0,
        "m_BaseMenuTreeByObjectName": "Plugins / Plug-in",
        "m_PlugInFileName": wanted,
        "m_PlugInIconFileName": "",
        "m_PlugInTitle": title,
        "m_SourcePath": wanted,
        "m_SourceType": "script",
    })
    data.setdefault("version", 2)

    try:
        if registry.is_file():
            backup = registry.with_suffix(".json.before-clo-mcp")
            if not backup.exists():
                backup.write_text(registry.read_text())
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps(data, indent=1))
    except OSError as exc:
        return {"registered": False,
                "reason": f"could not write CLO's plug-in registry ({exc}); "
                          "register through Plug-in Manager instead",
                "path": str(registry)}
    return {"registered": True, "already_present": False,
            "path": str(registry), "title": title,
            "entries_now": len(entries)}


def _documents_dir() -> Path:
    """Somewhere the user can actually find in a file picker.

    Documents on both Windows and macOS; a dotfolder only as a last resort,
    since the point is that a person has to browse to this file by hand.
    """
    roots = []
    profile = os.environ.get("USERPROFILE")
    if profile:
        roots.append(Path(profile))
    roots.append(Path(os.path.expanduser("~")))
    for root in roots:
        docs = root / "Documents"
        if docs.is_dir():
            return docs
    return Path(os.path.expanduser("~")) / ".clo-mcp"


def _picker_hint() -> str:
    """How to paste a path into this platform's file dialog."""
    if sys.platform == "darwin":
        return ("In the file dialog press Cmd+Shift+G, paste this path and "
                "press Return: {path}")
    return "In the file picker, paste this path and open it: {path}"



def order_moves_by_travel(moves: Sequence[PointMove]) -> list[PointMove]:
    """Order point moves so none crosses a neighbour that has not moved.

    CLO refuses a move that would make the outline cross itself, and says
    nothing when it refuses -- the point simply stays where it was, and
    only a read-back notices. Applying a widening in point-index order
    walks each point into a neighbour still sitting at its original place,
    so the move is dropped. Measured on CLO 2026.2.180: point 13 of the
    trouser front would not move while 12, 14 and 15 all did.

    Sorting by direction of travel removes the problem. Points heading
    right go rightmost-first, into space already vacated; points heading
    left go leftmost-first. Nothing has to pass through anything.
    """
    def key(m: PointMove) -> tuple[int, float]:
        going_right = m.after.x >= m.before.x
        return (0 if going_right else 1,
                -m.before.x if going_right else m.before.x)

    return sorted(moves, key=key)

@dataclass


class Session:
    client: BridgeClient = field(default_factory=BridgeClient)
    _caps: Capabilities | None = None
    _plans: dict[str, tuple[dict, dict]] = field(default_factory=dict)

    # -- plumbing ---------------------------------------------------------

    def caps(self, refresh: bool = False) -> Capabilities:
        if self._caps is None or refresh:
            probe = self.client.request("probe")
            self._caps = caps_mod.from_probe(probe)
            if self._caps.version == "unknown":
                self._caps.version = self._version_from_parts()
        return self._caps

    def _version_from_parts(self) -> str:
        """Assemble the version CLO reports in three pieces.

        A bridge registered before this was fixed returns "unknown" from its
        probe, and re-registering a plug-in is a worse answer than asking
        again from here.
        """
        parts = []
        for getter in ("GetMajorVersion", "GetMinorVersion", "GetPatchVersion"):
            try:
                parts.append(str(self.client.call("utility_api", getter)))
            except Exception:
                # The version is cosmetic. Nothing about failing to read it
                # should be allowed to take down clo_status, which is the one
                # tool someone reaches for when things are already wrong.
                return "unknown"
        return ".".join(parts)

    def _scene(self, indices: Sequence[int] | None = None) -> Scene:
        from .reader import read_scene

        return read_scene(self.client, self.caps(), indices)

    def _call_variants(self, module: str, fn: str, *arg_sets, timeout: float = LONG_TIMEOUT):
        """Call a CLO function, trying each argument shape until one fits.

        CLO's signatures are not what the docs imply -- ExportZPrjW wants
        (path, bCreateThumbnail), not (path) -- and a wrong arity fails with
        a TypeError rather than anything recoverable. Rather than hard-code a
        guess per build, try the shapes we know and keep the first that works.
        """
        last: Exception | None = None
        for args in arg_sets:
            try:
                return self.client.call(module, fn, *args, timeout=timeout)
            except BridgeError as exc:
                if "incompatible function arguments" not in str(exc):
                    raise
                last = exc
        raise BridgeError(
            f"no known argument shape fits {module}.{fn} in this CLO build. "
            f"Last error: {last}"
        )

    def is_dirty(self) -> bool | None:
        """Whether the open project has unsaved changes.

        Worth knowing before an import: CLO puts up a modal save prompt when
        the document is dirty. The bridge keeps answering while that prompt
        is open -- a Windows timer is dispatched by the dialog's own message
        loop -- but the call that opened it never returns, and nobody may be
        sitting there to click it. So the prompt is worth avoiding rather
        than detecting; there is no API that reports one. None means this
        build cannot tell us whether the document is dirty.
        """
        if "CheckZPRJForUnsavedChanges" not in self.caps().surface.get("utility_api", []):
            return None
        try:
            return bool(self.client.call("utility_api", "CheckZPRJForUnsavedChanges"))
        except BridgeError:
            return None

    def fit_view(self) -> bool:
        """Zoom CLO's 3D view to everything, so the user can see the result.

        Called after anything that changes the scene. Work the user cannot
        see may as well not have happened, and a pattern imported off-screen
        looks exactly like a pattern that failed to import.
        """
        if "SetZoomView" not in self.caps().surface.get("utility_api", []):
            return False
        try:
            self.client.call("utility_api", "SetZoomView")
            return True
        except BridgeError:
            return False

    def running_plugin(self) -> dict[str, Any]:
        """What the script inside CLO reports about itself.

        Returns reachable=False when nothing answers, which is a different
        problem from a script that answers but is out of date.
        """
        try:
            pong = self.client.request("ping") or {}
        except BridgeUnreachable as exc:
            return {"reachable": False, "error": str(exc)}
        except BridgeError as exc:
            return {"reachable": True, "error": str(exc)}
        shipped = bundled_plugin_version()
        running = pong.get("plugin_version")
        return {
            "reachable": True,
            "version": running,
            "shipped": shipped,
            "ops": pong.get("ops"),
            # A script with no version predates the field, so it is stale by
            # definition rather than unknown.
            "stale": bool(shipped) and running != shipped,
        }

    def avatars(self) -> list[dict[str, Any]]:
        """The avatar files this CLO install ships with."""
        root = self.client.call("utility_api", "GetCLOAssetFolderPath", True)
        base = Path(str(root)) if root else None
        if base is None or not base.exists():
            return []
        return [
            {"name": path.stem, "group": path.parent.name, "path": str(path)}
            for path in sorted(base.rglob("*.avt"))
        ]

    def load_avatar(self, name: str = "") -> dict[str, Any]:
        """Put an avatar in the scene so the garment has a body to drape on.

        Without one a garment simulates against nothing, which looks like a
        drape that went wrong rather than a missing body.
        """
        available = self.avatars()
        if not available:
            return {"loaded": False,
                    "error": "no .avt files found in this install's assets"}
        if name:
            wanted = name.strip().lower()
            matches = [a for a in available
                       if wanted in a["name"].lower()
                       or wanted == a["group"].lower()]
            if not matches:
                return {
                    "loaded": False,
                    "error": f"no avatar matching {name!r}",
                    "available": [a["name"] for a in available],
                }
            chosen = matches[0]
        else:
            chosen = available[0]

        settled = self._settle_before_opening(f"before-avatar-{chosen['name']}")
        out = dict(self.client.request(
            "import_avatar", {"path": chosen["path"]}, timeout=LONG_TIMEOUT
        ) or {})
        out["name"] = chosen["name"]
        out["group"] = chosen["group"]
        out["view_fitted"] = self.fit_view()
        if settled:
            out.update(settled)
        if not out.get("valid"):
            out["warning"] = (
                "CLO reports no valid avatar after the import, so the garment "
                "still has nothing to drape on."
            )
        return out

    def timer_health(self) -> dict[str, Any]:
        """Prove the bridge's timer is really firing.

        A blocking loop and a working timer both answer this socket, so the
        only difference visible from outside is whether ticks advance while
        nothing is being asked of CLO.
        """
        import time as _time

        first = self.client.request("ping") or {}
        if "ticks" not in first:
            return {"known": False,
                    "note": "this plug-in predates tick counting; reload it"}
        _time.sleep(0.4)
        second = self.client.request("ping") or {}
        moved = int(second.get("ticks", 0)) - int(first.get("ticks", 0))
        return {
            "known": True,
            "backend": second.get("backend"),
            "ticks_in_400ms": moved,
            # Two requests of our own account for two ticks at most.
            "timer_firing": moved > 2,
            "note": ("the timer is firing, so CLO keeps its main thread"
                     if moved > 2 else
                     "ticks are not advancing on their own, so this bridge "
                     "is being driven by requests rather than a timer and "
                     "CLO is frozen while it runs"),
        }

    def fabrics(self) -> list[dict[str, str]]:
        """The fabric files this CLO install ships with."""
        root = self.client.call("utility_api", "GetCLOAssetFolderPath", True)
        base = Path(str(root)) if root else None
        if base is None or not base.exists():
            return []
        return [{"name": f.stem, "path": str(f)} for f in sorted(base.rglob("*.zfab"))]

    def set_fabric(self, name: str, pieces: Sequence[int] | None = None) -> dict[str, Any]:
        """Add a bundled fabric and assign it to pieces."""
        available = self.fabrics()
        wanted = name.strip().lower()
        # CLO's bundled fabrics are named by weave, not fibre. Map the words
        # people actually say onto the nearest one that ships.
        if wanted and not any(wanted in f["name"].lower() for f in available):
            wanted = FABRIC_WORDS.get(wanted, wanted)
        matches = [f for f in available if wanted and wanted in f["name"].lower()]
        # The closest name first. "jersey" matched an ITY matte jersey ahead
        # of the plain one, and a much stretchier cloth turned a low brief
        # into a high-cut one.
        matches.sort(key=lambda f: (len(f["name"]), f["name"]))
        if not matches:
            return {"assigned": False,
                    "error": f"no bundled fabric matches {name!r}",
                    "available": [f["name"] for f in available]}
        chosen = matches[0]
        index = self.client.call("fabric_api", "AddFabricW", chosen["path"])
        count = int(self.client.call("pattern_api", "GetPatternCount"))
        targets = list(pieces) if pieces else list(range(count))
        done, failed = [], []
        for piece in targets:
            # AssignFabricToPattern(_fabricIndex, _patternIndex, _assignOption).
            # Option 1 is the one that took effect on CLO 2026.2.180; 0
            # returned false there.
            ok = False
            for option in (1, 0, 2):
                try:
                    ok = bool(self.client.call(
                        "fabric_api", "AssignFabricToPattern", index, piece, option))
                except BridgeError:
                    ok = False
                if ok:
                    break
            (done if ok else failed).append(piece)
        out: dict[str, Any] = {"assigned": bool(done) and not failed,
                               "fabric": chosen["name"], "pieces": done}
        if failed:
            out["failed_pieces"] = failed
        if len(matches) > 1:
            out["other_matches"] = [f["name"] for f in matches[1:]]
        return out

    def _internal_shape_count(self, piece: int) -> int:
        n = 0
        while n < 200:
            try:
                pts = self.client.call(
                    "pattern_api", "GetPatternInternalShapePoints", piece, n)
            except BridgeError:
                break
            if not pts:
                break
            n += 1
        return n

    def add_internal_shape(self, piece: int, points: Sequence[Sequence[float]],
                           closed: bool = False) -> dict[str, Any]:
        """Draw an internal line or shape, given in the piece's own frame.

        CreateInternalShapeWithPoints works in the 2D window's world frame,
        like MovePatternPoint. Fed piece-relative numbers it draws the shape
        hundreds of millimetres away from the piece -- which then drags the
        piece's reported bounding box out to include it. So convert first,
        and read the result back.
        """
        if len(points) < 2:
            raise ValueError("an internal shape needs at least two points")
        scene = self._scene([piece])
        target = scene.by_index(piece)
        xo = target.x_offset()
        if xo is None:
            raise ValueError(
                f"cannot tell where piece {piece} sits in the 2D window, so "
                "a shape drawn on it would land in the wrong place")
        flip = target.y_flip_constant()
        world = [[float(x) + xo, (float(y) if flip is None else flip - float(y)), 0]
                 for x, y in points]
        before = self._internal_shape_count(piece)
        self.client.call("pattern_api", "CreateInternalShapeWithPoints",
                         piece, world, bool(closed))
        after = self._internal_shape_count(piece)
        if after <= before:
            return {"created": False,
                    "error": "CLO accepted the call but no new internal shape exists"}
        got = self.client.call(
            "pattern_api", "GetPatternInternalShapePoints", piece, after - 1)
        back = [[round(float(q[0]), 2), round(float(q[1]), 2)] for q in got]
        landed = len(back) == len(points) and all(
            abs(b[0] - float(w[0])) <= 1.0 and abs(b[1] - float(w[1])) <= 1.0
            for b, w in zip(back, points))
        out: dict[str, Any] = {"created": True, "landed_where_asked": landed,
                               "read_back": back, "shape_index": after - 1}
        if not landed:
            out["warning"] = ("the shape exists but not where it was asked for; "
                              "restore the last checkpoint rather than leaving it")
        return out

    def unstick(self) -> dict[str, Any]:
        """Clear whatever is making CLO look frozen, and repaint it.

        CLO raises a progress bar for its own long operations and does not
        always take it down when one fails. What is left behind looks exactly
        like a hang -- the window will not paint or take input -- while the
        event loop underneath is healthy and this bridge answers normally.

        Safe when nothing is wrong, so it is worth trying before concluding
        that CLO has crashed.
        """
        try:
            out = self.client.request("unstick", {})
        except StalePlugin as exc:
            # The bridge answered; it is simply older than this server.
            # Saying "not reachable" here would send someone to restart a
            # script that is running perfectly well.
            return {
                "cleared": [],
                "bridge_reachable": True,
                "plugin_stale": True,
                "error": str(exc),
                "note": "nothing was cleared because the script in CLO "
                        "predates this tool. Run clo_bridge_setup, re-click "
                        "Claude Bridge in CLO, then try again.",
            }
        except (BridgeError, RuntimeError) as exc:
            return {
                "cleared": [],
                "bridge_reachable": False,
                "error": str(exc),
                "note": "the bridge itself did not answer, so this is not the "
                        "stranded-progress-bar case. Check the Claude Bridge "
                        "script is still running in CLO.",
            }
        cleared = (out or {}).get("cleared") or []
        return {
            "cleared": cleared,
            "bridge_reachable": True,
            "note": (
                "progress bar cleared and the windows repainted; click into "
                "CLO to confirm"
                if "DeleteProgressBar" in cleared
                else "nothing was stranded. If CLO still will not respond, a "
                     "modal dialog is probably waiting for you -- there is no "
                     "API to read one, so it needs a human to look."
            ),
        }

    def _settle_before_opening(self, label: str) -> dict[str, Any] | None:
        """Save first if the document is dirty, so no modal prompt appears."""
        if self.is_dirty() is not True:
            return None
        try:
            saved = self.save_checkpoint(label)
        except (BridgeError, RuntimeError) as exc:
            return {"saved_first": False, "warning": (
                f"the open project has unsaved changes and could not be saved "
                f"automatically ({exc}). CLO will put up a save prompt, and "
                "the call that opens it will not return until you answer it "
                "in CLO."
            )}
        return {"saved_first": True, "checkpoint": saved}

    def _stash(self, plan: EditPlan, context: dict) -> str:
        raw = plan_to_dict(plan)
        key = hashlib.sha256(
            json.dumps(raw, sort_keys=True).encode()
        ).hexdigest()[:10]
        self._plans[key] = (raw, context)
        return key

    # -- tools ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Is the bridge up, and what can this CLO build do?"""
        if not self.client.available():
            from .client import NOT_RUNNING

            return {"connected": False, "reason": NOT_RUNNING}
        try:
            ping = self.client.request("ping")
            caps = self.caps(refresh=True)
        except BridgeError as exc:
            return {"connected": False, "reason": str(exc)}
        out: dict[str, Any] = {"connected": True, "bridge_protocol": ping.get("protocol")}
        # How the bridge is driven decides whether CLO is usable at all. A
        # blocking loop serves this socket perfectly while holding CLO's GUI
        # thread, so a healthy-looking status meant nothing until now.
        backend = ping.get("backend")
        if backend is not None:
            out["backend"] = backend
            if backend in ("none", "blocking", "unknown") or not ping.get("timer_id"):
                out["clo_is_frozen"] = True
                out["warning"] = (
                    f"the bridge has no OS timer ({backend}), so it is "
                    f"holding CLO's main thread and CLO will not respond to "
                    f"you while it runs"
                    + (f". Reason: {ping['timer_error']}"
                       if ping.get("timer_error") else "")
                )
        shipped = bundled_plugin_version()
        running = ping.get("plugin_version")
        out["plugin_version"] = running
        if shipped and running != shipped:
            # Say this up front. Otherwise it surfaces later as a single tool
            # failing for no apparent reason, which is how it was found.
            out["plugin_stale"] = True
            out["plugin_version_available"] = shipped
            out["warning"] = (
                f"the Claude Bridge script loaded in CLO is "
                f"{running or 'older than this server'}, but this server "
                f"ships {shipped}. Newer tools will fail until it is "
                f"reloaded: run clo_bridge_setup, then click Plugins -> "
                f"Plug-in -> Claude Bridge in CLO again."
            )
        out.update(caps.summary())
        missing_core = [
            f for f in ("read_lines", "identify_on_body", "edit_points")
            if not caps.has(f)
        ]
        if missing_core:
            out["warning"] = caps.explain_missing(missing_core)
        return out

    def _write_plugin_file(self) -> Path:
        """Copy the shipped plug-in next to where CLO's file picker opens."""
        source = find_plugin_file()
        target_dir = _documents_dir() / "clo-mcp"
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / "clo_mcp_plugin.py"
        shutil.copyfile(source, target)
        return target

    def bridge_setup(self, force: bool = False) -> dict[str, Any]:
        """Put the plug-in somewhere findable and give the exact clicks.

        The one step that cannot be automated: CLO only loads a plug-in a
        person has registered through its own Plug-in Manager. So the least we
        can do is place the file where a file picker will find it and name the
        path, rather than leaving someone hunting through site-packages.
        """
        if self.client.available() and not force:
            state = self.running_plugin()
            if state.get("reachable") and not state.get("error"):
                if not state.get("stale"):
                    return {
                        "already_running": True,
                        "plugin_version": state.get("version"),
                        "message": "The CLO bridge is already running and up "
                                   "to date -- nothing to set up. Try "
                                   "clo_status.",
                    }
                # Running, but older than what this server ships. Refresh the
                # file on disk regardless: the running script is already in
                # memory, so overwriting it is harmless and is the only way
                # to get the new one loaded on the next click.
                refreshed = self._write_plugin_file()
                return {
                    "already_running": True,
                    "plugin_stale": True,
                    "plugin_version_running": state.get("version"),
                    "plugin_version_available": state.get("shipped"),
                    "path": str(refreshed),
                    "steps": [
                        "Switch to CLO.",
                        "Plugins -> Plug-in -> Claude Bridge.",
                        "It reloads the refreshed script and says it is "
                        "listening.",
                        "Come back and ask me to check the connection.",
                    ],
                    "message": (
                        "The bridge is running, but the script loaded in CLO "
                        "is older than this server ships. The newer file is "
                        "now on disk; clicking Claude Bridge again loads it."
                    ),
                }

        target = self._write_plugin_file()

        registration = register_in_clo(target)

        if registration.get("registered"):
            steps = [
                "Open CLO 3D (or switch to it if it is already open).",
                "In the top menu: Plugins -> Plug-in -> Claude Bridge.",
                "A message appears saying it is listening on 127.0.0.1.",
                "Come back here and ask me to check the connection.",
            ]
            note = (
                "The plug-in is already registered in CLO, so there is no "
                "need to add it through Plug-in Manager. CLO restores the "
                "menu entry every time it starts but does not run the script "
                "by itself, so clicking it once per session is the whole "
                "job. If CLO was open while this ran, restart it so it picks "
                "the entry up."
            )
        else:
            steps = [
                "Open CLO 3D.",
                "In the top menu, click the Plugin tab, then Plug-in Manager.",
                "Click + ADD.",
                _picker_hint().format(path=target),
                "Give it a name (anything, e.g. 'Claude Bridge') and click OK.",
                "Click OK again to close Plug-in Manager.",
                "Then run it: Plugins -> Plug-in -> the name you gave it.",
                "Come back here and ask me to check the connection.",
            ]
            note = (
                "Registering it automatically did not work here ("
                + str(registration.get("reason", "unknown"))
                + "), so these are the manual steps. Once registered, the "
                "menu entry persists across restarts, but the script still "
                "has to be clicked once per CLO session."
            )

        return {
            "already_running": False,
            "plugin_file": str(target),
            "registered_automatically": bool(registration.get("registered")),
            "registration": registration,
            "steps": steps,
            "note": note,
            "platform": sys.platform,
            "copied_from": str(find_plugin_file()),
        }

    def library(self, detail: bool = False) -> dict[str, Any]:
        """What CLO actually ships, read off this install.

        Worth reading rather than assuming. CLO's bundled *garments* are thin
        -- a men's and a women's t-shirt -- but the modular **block** library
        that comes with the software is not, and what is present varies with
        version and with whether CLO was granted disk access. So ask.

        Starting from one of these beats drafting from scratch: it is
        professionally drafted, already sewn, and CLO already knows its seam
        relationships.
        """
        root = self.client.call("utility_api", "GetCLOAssetFolderPath", True)
        if not root:
            raise RuntimeError(
                "CLO did not report an asset folder path"
            )
        base = Path(str(root))
        if not base.exists():
            raise RuntimeError(
                f"CLO reports its assets at {base}, which this process cannot "
                "see. If CLO's own library window is also empty, CLO may need "
                "full disk access in your system settings."
            )

        kinds = {
            ".zpac": "garments",
            ".zprj": "projects",
            ".zmod": "blocks",
            ".zblc": "blocks_legacy",
            ".avt": "avatars",
        }
        found: dict[str, list[dict[str, str]]] = {v: [] for v in kinds.values()}
        total = 0
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            group = kinds.get(path.suffix.lower())
            if group is None:
                continue
            total += 1
            found[group].append({
                "name": path.stem,
                "path": str(path),
                "folder": str(path.parent.relative_to(base)),
            })

        out: dict[str, Any] = {"asset_root": str(base), "total": total}
        if detail:
            out.update({k: v for k, v in found.items() if v})
        else:
            # 300-odd entries as full paths is tens of kilobytes of noise.
            # Grouped counts are what a caller needs to choose; detail=True
            # gets the paths once a group has been picked.
            for group, items in found.items():
                if not items:
                    continue
                folders: dict[str, int] = {}
                for item in items:
                    folders[item["folder"]] = folders.get(item["folder"], 0) + 1
                out[group] = {
                    "count": len(items),
                    "folders": dict(sorted(folders.items(),
                                           key=lambda kv: -kv[1])),
                    "examples": [i["name"] for i in items[:5]],
                }
            out["detail_hint"] = (
                "call again with detail=true for every path, or "
                "clo_open_library_item with a name"
            )
        empty = [k for k, v in found.items() if not v]
        if empty:
            out["none_found"] = empty
        if not total:
            out["note"] = (
                "nothing found under the asset folder. If CLO's own library "
                "window is empty too, grant CLO full disk access in your "
                "system settings and restart it."
            )
        else:
            out["note"] = (
                "open one with clo_open_library_item, then edit it with "
                "clo_plan_fit_change -- a bundled garment is already drafted "
                "and sewn, so modifying one is both easier and better than "
                "drafting from measurements."
            )
        return out

    def open_library_item(self, name: str) -> dict[str, Any]:
        """Open a bundled garment, block or avatar by name."""
        # detail=True: this needs the paths, not the grouped counts.
        lib = self.library(detail=True)
        candidates: list[dict[str, str]] = []
        for group in ("garments", "projects", "blocks", "blocks_legacy", "avatars"):
            candidates.extend(lib.get(group) or [])
        if not candidates:
            raise RuntimeError("this install has no library items to open")

        # Men's and women's blocks share file names, so the folder has to be
        # usable to tell them apart: "women trouser", "Women/Trousers_Basic"
        # and a bare name all work, and every word given must be found in
        # the folder or the name.
        needle = name.strip().lower().replace("\\", "/")
        words = [w for w in re.split(r"[\s/]+", needle) if w]

        def label(c: dict[str, str]) -> str:
            folder = c["folder"].replace("\\", "/")
            return f"{folder}/{c['name']}" if folder not in ("", ".") else c["name"]

        def word_hit(word: str, text: str) -> bool:
            # "men" must not match inside "women".
            return re.search(r"(?<![a-z])" + re.escape(word), text) is not None

        full = [c for c in candidates if label(c).lower() == needle]
        exact = [c for c in candidates if c["name"].lower() == needle]
        partial = [c for c in candidates
                   if words and all(word_hit(w, label(c).lower()) for w in words)]
        hits = full or exact or partial
        if not hits:
            raise ValueError(
                f"nothing in the library matches {name!r}. Available: "
                + ", ".join(sorted(label(c) for c in candidates)[:25])
            )
        if len(hits) > 1:
            return {
                "opened": False,
                "ambiguous": [label(c) for c in hits],
                "detail": (f"{name!r} matches several items; give one of "
                           "these back exactly, folder included"),
            }

        chosen = hits[0]
        settled = self._settle_before_opening(f"before-opening-{chosen['name']}")
        for module, fn in (("import_api", "ImportFileW"),
                           ("import_api", "ImportFile")):
            if fn in self.caps().surface.get(module, []):
                self._call_variants(module, fn, (chosen["path"],),
                                    (chosen["path"], False))
                out: dict[str, Any] = {
                    "opened": True,
                    "name": chosen["name"],
                    "path": chosen["path"],
                    "via": f"{module}.{fn}",
                    "view_fitted": self.fit_view(),
                    "note": "read it with clo_scene before editing; the piece "
                            "indices are what the fit tools work against",
                }
                if settled:
                    out.update(settled)
                return out
        raise RuntimeError(
            "no file-open function in this CLO build; open it by hand: "
            + chosen["path"]
        )

    def scene(self, detail: bool = False) -> dict[str, Any]:
        """List the pieces, with enough to decide which ones a request means."""
        scene = self._scene()
        pieces = []
        for p in scene.pieces:
            entry: dict[str, Any] = {
                "index": p.index,
                "name": p.name,
                "points": len(p.outline),
                "seam_groups": p.seam_groups,
            }
            if p.semantic_label:
                entry["semantic_label"] = p.semantic_label
            if p.body_region:
                entry["body_region"] = p.body_region
            if p.outline:
                entry["extent"] = describe_piece_extent(p)
            if p.missing:
                entry["unread"] = p.missing
            if detail:
                entry["lines"] = [
                    {"index": ln.index, "length_mm": round(ln.length, 2),
                     "location": ln.location, "orientation": ln.orientation}
                    for ln in p.lines
                ]
            pieces.append(entry)

        out: dict[str, Any] = {"piece_count": len(pieces), "pieces": pieces}
        if scene.notes:
            out["notes"] = scene.notes
        if self.caps().has("seam_groups"):
            model = infer_seam_pairs(scene.pieces)
            out["seams"] = {
                "pairs_inferred": len(model.pairs),
                "ambiguous": len(model.ambiguous),
                "note": (
                    "CLO exposes no getter for which segment is sewn to which, "
                    "so pairings are inferred from shared seam groups and "
                    "matching lengths. Ambiguous ones are not treated as facts."
                ),
            }
        return out

    def measure(self, piece: int, at_heights: Sequence[float] | None = None) -> dict[str, Any]:
        """Widths and seam lengths for one piece."""
        scene = self._scene([piece])
        p = scene.by_index(piece)
        _, min_y, _, max_y = bbox(p.outline)
        if at_heights is None:
            steps = 9
            at_heights = [
                max_y - (max_y - min_y) * (i / (steps - 1)) for i in range(steps)
            ]
        widths = []
        for y in at_heights:
            w = width_at(p.outline, y)
            if w is not None:
                widths.append({"y_mm": round(y, 1), "width_mm": round(w, 2)})
        lines = []
        for ln in p.lines:
            try:
                measured = p.line_length_now(ln.index)
            except (KeyError, ValueError):
                measured = None
            lines.append({
                "index": ln.index,
                "location": ln.location,
                "reported_mm": round(ln.length, 2),
                "measured_mm": None if measured is None else round(measured, 2),
            })
        return {
            "piece": piece,
            "name": p.name,
            "semantic_label": p.semantic_label,
            "extent": describe_piece_extent(p),
            "widths": widths,
            "lines": lines,
            "note": (
                "reported_mm is CLO's curve length; measured_mm is the chord "
                "sum between outline points. They differ on curved lines, "
                "which is why edits are checked by change rather than by "
                "absolute length."
            ),
        }

    def plan_fit_change(
        self,
        pieces: Sequence[int],
        delta_mm: float,
        *,
        measurement: str = "circumference",
        start_y: float | None = None,
        full_y: float | None = None,
        sides: str = "both",
        frozen_points: dict[str, Sequence[int]] | None = None,
        hold_lines: dict[str, Sequence[int]] | None = None,
    ) -> dict[str, Any]:
        """Propose an edit and check it. Touches nothing in CLO.

        ``delta_mm`` is negative to take width out.  With ``measurement`` set
        to ``circumference`` the change is split across the panels given, since
        a leg's circumference is the sum of the panels wrapping it; with
        ``piece_width`` each named piece changes by the full amount.
        """
        self.caps().require("read_pieces", "edit_points")
        if not pieces:
            raise ValueError("name at least one piece")
        scene = self._scene(list(pieces))
        ramp = Ramp(start_y=start_y, full_y=full_y)
        frozen = {int(k): v for k, v in (frozen_points or {}).items()}
        holds = {int(k): v for k, v in (hold_lines or {}).items()}

        if measurement == "circumference":
            plan = plan_circumference_change(
                scene, list(pieces), delta_mm, ramp=ramp,
                per_piece_frozen=frozen, hold_lines=holds,
            )
        elif measurement == "piece_width":
            from .planner import merge_plans

            plan = merge_plans(
                [
                    plan_width_change(
                        scene.by_index(i), delta_mm, ramp=ramp, sides=sides,  # type: ignore[arg-type]
                        frozen_points=frozen.get(i, ()),
                        hold_lines=holds.get(i, ()),
                    )
                    for i in pieces
                ],
                f"change each piece's width by {delta_mm:+.1f} mm",
            )
        else:
            raise ValueError(
                "measurement must be 'circumference' or 'piece_width'"
            )

        model = infer_seam_pairs(scene.pieces) if self.caps().has("seam_groups") else None
        violations = check_plan(scene, plan, model)
        blockers = blocking(violations)

        before_after = []
        predicted = plan.predict(scene)
        for i in plan.piece_indices:
            p0, p1 = scene.by_index(i), predicted[i]
            _, min_y, _, max_y = bbox(p0.outline)
            rows = []
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                y = max_y - (max_y - min_y) * frac
                w0, w1 = width_at(p0.outline, y), width_at(p1.outline, y)
                if w0 is None or w1 is None:
                    continue
                rows.append({"y_mm": round(y, 1), "before_mm": round(w0, 2),
                             "after_mm": round(w1, 2), "change_mm": round(w1 - w0, 2)})
            before_after.append({"piece": i, "name": p0.name, "widths": rows})

        plan_id = self._stash(plan, {"pieces": list(plan.piece_indices)})
        return {
            "plan_id": plan_id,
            "intent": plan.intent,
            "points_moved": len(plan.moves),
            "pieces": list(plan.piece_indices),
            "effect": before_after,
            "expected": plan.expected,
            "violations": violations_to_list(violations),
            "safe_to_apply": not blockers,
            "notes": plan.notes,
            "next": (
                f"call clo_apply_plan with plan_id={plan_id!r}"
                if not blockers
                else "blocked: fix the violations above and re-plan"
            ),
        }

    def plan_garment_change(
        self,
        pieces: Sequence[int],
        *,
        width_delta_mm: float = 0.0,
        silhouette: str | None = None,
        silhouette_delta_mm: float = 0.0,
        rise_delta_mm: float = 0.0,
        length_delta_mm: float = 0.0,
        waist_y: float | None = None,
        crotch_y: float | None = None,
        knee_y: float | None = None,
        twist_mm: float = 0.0,
        width_start_y: float | None = None,
        width_full_y: float | None = None,
    ) -> dict[str, Any]:
        """Several fit changes at once, composed into one checked plan.

        "Baggy, low-rise, barrel leg" is three operations on the same points,
        so they are chained rather than merged -- each sees what the one
        before it did -- and the result is a single plan, checked as a whole
        and committed as a whole. A half-applied compound edit is worse than
        none of it.

        Pass every panel wrapping the same tube, so both get identical
        treatment and the seams between them stay matched.
        """
        from .planner import (
            compose, plan_twist, plan_vertical_change, silhouette_profile,
            waist_side,
        )

        self.caps().require("read_pieces", "edit_points")
        if not pieces:
            raise ValueError("name at least one piece")
        wants = [width_delta_mm, silhouette_delta_mm, rise_delta_mm,
                 length_delta_mm, twist_mm]
        if not any(wants) and silhouette is None:
            raise ValueError("no change asked for")

        scene = self._scene(list(pieces))
        per_panel = width_delta_mm / len(pieces) if width_delta_mm else 0.0
        sil_per_panel = (
            silhouette_delta_mm / len(pieces) if silhouette_delta_mm else 0.0)

        profile = None
        if silhouette is not None:
            missing = [n for n, v in (("waist_y", waist_y),
                                      ("crotch_y", crotch_y),
                                      ("knee_y", knee_y)) if v is None]
            if missing:
                raise ValueError(
                    f"a {silhouette} silhouette needs the heights it bends "
                    f"around; missing {', '.join(missing)}. Get them from "
                    "clo_measure -- the waist is the top of the piece, the "
                    "crotch is where the inseam starts and the knee is about "
                    "halfway down the leg."
                )
            # The hem is wherever the waist is not. Defaulting it to zero put
            # it on top of the waist for a block stored waist-at-zero.
            first = scene.by_index(pieces[0])
            ys = [pt.y for pt in first.outline]
            hem_y = (min(ys) if waist_side(first, float(crotch_y), float(waist_y)) == "above"
                     else max(ys))
            profile = silhouette_profile(
                silhouette, waist_y=float(waist_y), crotch_y=float(crotch_y),
                knee_y=float(knee_y), hem_y=hem_y)
            if not sil_per_panel:
                raise ValueError(
                    "silhouette_delta_mm says how much width the silhouette "
                    "redistributes; it cannot be zero"
                )

        width_ramp = None
        if width_start_y is not None or width_full_y is not None:
            if not per_panel:
                raise ValueError(
                    "width_start_y and width_full_y shape width_delta_mm; "
                    "give a width change for them to apply to")
            width_ramp = Ramp(start_y=width_start_y, full_y=width_full_y)

        steps: list[Any] = []
        for idx in pieces:
            if per_panel:
                # With a ramp the width change fades in between two heights,
                # which is what "baggy but keep the waist" needs: fullness
                # that starts below the waistband and is complete by the
                # hip or crotch.
                steps.append(
                    lambda sc, i=idx: plan_width_change(
                        sc.by_index(i), per_panel, ramp=width_ramp))
        for idx in pieces:
            if profile is not None:
                steps.append(
                    lambda sc, i=idx: plan_width_change(
                        sc.by_index(i), sil_per_panel, profile=profile))
        for idx in pieces:
            if rise_delta_mm:
                if crotch_y is None:
                    raise ValueError(
                        "a rise change needs crotch_y: the height the rise is "
                        "measured above. Get it from clo_measure."
                    )
                # Which side of the crotch the waist is on is read from the
                # piece, not assumed: getting it wrong changes the leg
                # length instead and leaves the rise untouched.
                steps.append(
                    lambda sc, i=idx: plan_vertical_change(
                        sc.by_index(i), rise_delta_mm,
                        pivot_y=float(crotch_y),
                        region=waist_side(sc.by_index(i), float(crotch_y), waist_y)))
        for idx in pieces:
            if length_delta_mm:
                pivot = knee_y if knee_y is not None else crotch_y
                if pivot is None:
                    raise ValueError(
                        "a length change needs knee_y or crotch_y as the "
                        "height to lengthen below"
                    )
                steps.append(
                    lambda sc, i=idx, pv=float(pivot): plan_vertical_change(
                        sc.by_index(i), length_delta_mm, pivot_y=pv,
                        region=("below" if waist_side(sc.by_index(i), pv, waist_y) == "above"
                                else "above")))
        for idx in pieces:
            if twist_mm:
                if crotch_y is None:
                    raise ValueError(
                        "a twist needs crotch_y: the height it starts from")
                steps.append(
                    lambda sc, i=idx: plan_twist(
                        sc.by_index(i), twist_mm, crotch_y=float(crotch_y),
                        waist_y=waist_y,
                        is_back="back" in (sc.by_index(i).semantic_label
                                           + sc.by_index(i).body_region).lower()))

        described = ", ".join(
            part for part in (
                f"width {width_delta_mm:+.0f} mm" if width_delta_mm else "",
                f"{silhouette} leg ({sil_per_panel:+.0f} mm per panel)"
                if profile is not None else "",
                f"rise {rise_delta_mm:+.0f} mm" if rise_delta_mm else "",
                f"length {length_delta_mm:+.0f} mm" if length_delta_mm else "",
                f"twist {twist_mm:+.0f} mm" if twist_mm else "",
            ) if part
        )
        plan = compose(scene, steps, intent=described)

        model = (infer_seam_pairs(scene.pieces)
                 if self.caps().has("seam_groups") else None)
        violations = check_plan(scene, plan, model)
        blockers = blocking(violations)
        predicted = plan.predict(scene)

        effect = []
        for i in plan.piece_indices:
            p0, p1 = scene.by_index(i), predicted[i]
            _, min_y, _, max_y = bbox(p0.outline)
            rows = []
            for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                y = max_y - (max_y - min_y) * frac
                w0, w1 = width_at(p0.outline, y), width_at(p1.outline, y)
                if w0 is None or w1 is None:
                    continue
                rows.append({"y_mm": round(y, 1), "before_mm": round(w0, 2),
                             "after_mm": round(w1, 2),
                             "change_mm": round(w1 - w0, 2)})
            effect.append({
                "piece": i, "name": p0.name, "widths": rows,
                "height_before_mm": round(max_y - min_y, 1),
                "height_after_mm": round(
                    bbox(p1.outline)[3] - bbox(p1.outline)[1], 1),
            })

        plan_id = self._stash(plan, {"pieces": list(plan.piece_indices)})
        return {
            "plan_id": plan_id,
            "intent": plan.intent,
            "operations": len(steps),
            "points_moved": len(plan.moves),
            "pieces": list(plan.piece_indices),
            "effect": effect,
            "violations": violations_to_list(violations),
            "safe_to_apply": not blockers,
            "notes": plan.notes,
            "next": (f"call clo_apply_plan with plan_id={plan_id!r}"
                     if not blockers
                     else "blocked: fix the violations above and re-plan"),
        }

    def draft_block(
        self,
        kind: str,
        *,
        size: str | None = None,
        height_mm: float | None = None,
        chest_mm: float | None = None,
        options: dict[str, Any] | None = None,
        create: bool = False,
    ) -> dict[str, Any]:
        """Draft a block from measurements, check it, and optionally create it.

        Check clo_library first -- a bundled garment or block is
        professionally drafted and already sewn, which beats this on every
        axis. Drafting is for a figure CLO's avatars do not match, such as a
        game character, or a garment it does not ship.
        """
        from .drafting import Measurements
        from .drafting.bodice import BodiceOptions
        from .drafting.measurements import preset
        from .drafting.sleeve import SleeveOptions, draft_bodice_and_sleeve
        from .drafting.trouser import TrouserOptions, draft_trouser

        if size:
            measurements = preset(size)
        elif height_mm and chest_mm:
            measurements = Measurements(height=height_mm, chest=chest_mm)
        else:
            raise ValueError(
                "give either size (xs..xxl) or both height_mm and chest_mm"
            )

        opts = dict(options or {})
        key = kind.strip().lower()
        if key in ("trouser", "trousers", "jean", "jeans", "pant", "pants"):
            block = draft_trouser(measurements, TrouserOptions(**opts))
        elif key in ("bodice", "shirt", "tee", "t-shirt", "top"):
            sleeve_keys = {f for f in vars(SleeveOptions()) }
            s_opts = {k: v for k, v in opts.items() if k in sleeve_keys}
            b_opts = {k: v for k, v in opts.items() if k not in sleeve_keys}
            block = draft_bodice_and_sleeve(
                measurements, BodiceOptions(**b_opts), SleeveOptions(**s_opts))
        else:
            raise ValueError(
                f"no block for {kind!r}; available: trouser, bodice "
                "(bodice includes a fitted sleeve)"
            )

        problems = block.validate()
        out: dict[str, Any] = {
            "block": block.name,
            "valid": not problems,
            "problems": problems,
            **block.summary(),
        }
        if problems:
            out["created"] = False
            out["advice"] = (
                "not created: a block whose seams do not match will not sew. "
                "Adjust the options and draft again."
            )
            return out

        if not create:
            out["created"] = False
            out["next"] = "call again with create=true to build it in CLO"
            return out

        self.caps().require("create_pieces")
        made: dict[str, int] = {}
        for name, piece in block.pieces.items():
            index = self.client.call(
                "pattern_api", "CreatePatternWithPoints",
                piece.to_clo_points(), timeout=LONG_TIMEOUT)
            made[name] = int(index) if isinstance(index, int) else -1
        out["created"] = True
        out["piece_indices"] = made
        out["view_fitted"] = self.fit_view()

        if self.caps().has("sew"):
            module, fn = self.caps().resolve("sew")
            out["sewing"] = {
                "available": f"{module}.{fn}",
                "done": False,
                "note": (
                    "the pieces are drafted into CLO but not sewn. The seams "
                    "they need are listed under 'seams' above, with the edge "
                    "point spans; sewing them through the API is not wired up "
                    "yet, so sew them in CLO or ask me to try via "
                    "clo_run_python."
                ),
            }
        else:
            out["sewing"] = {
                "available": None,
                "done": False,
                "note": "this CLO build exposes no sewing function the server "
                        "recognises; sew the pieces in CLO.",
            }
        return out

    def draft_garment(self, kind: str, **kwargs: Any) -> dict[str, Any]:
        """Draft a whole garment, create it, sew it, place it and drape it."""
        from . import building
        return building.draft_garment(self, kind, **kwargs)

    def build_garment(self, spec: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """Build a garment described piece by piece."""
        from . import building
        return building.build_garment(self, spec, **kwargs)

    def redraft(self, **kwargs: Any) -> dict[str, Any]:
        from . import building
        return building.redraft(self, **kwargs)

    def undo(self) -> dict[str, Any]:
        from . import building
        return building.undo(self)

    def apply_plan(
        self,
        plan_id: str,
        *,
        checkpoint: bool = True,
        simulate: bool = True,
        look: bool = True,
    ) -> dict[str, Any]:
        """Commit a proposed plan, then prove it landed.

        Order matters: checkpoint, re-check against freshly read geometry,
        apply, re-read, verify, and only then simulate.  The re-check is not
        redundant -- the scene may have moved since the plan was made, and
        point indices shift when points are deleted.
        """
        if plan_id not in self._plans:
            raise ValueError(
                f"no plan {plan_id!r} in this session; call clo_plan_fit_change "
                "first (plans are not kept across restarts)"
            )
        raw, _ctx = self._plans[plan_id]
        plan = plan_from_dict(raw)
        indices = list(plan.piece_indices)

        before = self._scene(indices)
        model = infer_seam_pairs(before.pieces) if self.caps().has("seam_groups") else None
        pre = check_plan(before, plan, model)
        if blocking(pre):
            return {
                "applied": False,
                "reason": "the plan no longer checks out against the current "
                          "geometry; nothing was changed",
                "violations": violations_to_list(blocking(pre)),
            }

        out: dict[str, Any] = {"plan_id": plan_id, "intent": plan.intent}
        if checkpoint:
            out["checkpoint"] = self.save_checkpoint(f"before-{plan_id}")

        # MovePatternPoint does not take the same y that
        # GetPatternOutlinePoints returns. Measured on CLO 2026.2.180 by
        # feeding a sweep of values and reading each back: the response is
        # exactly y_out = C - y_fed, slope -1, with x passing through
        # untouched. C is the same per-piece constant the line and outline
        # APIs already disagree by, so the read-side fix and this one share
        # it. Writing the wanted y straight through mirrors every point
        # about C, which turns a widening into a shredded outline and makes
        # CLO complain that the pattern self-intersects.
        # CLO renormalises a piece so its bounding box starts at the
        # origin: GetPatternOutlinePoints always reports min_x = min_y = 0.
        # A plan is free to compute a point at a negative coordinate -- a
        # widening pushes the centre-front edge past zero -- and CLO will
        # not keep it. It translates the whole piece instead, which leaves
        # every point off by the same amount and a verification that cannot
        # pass however correct the shape is.
        #
        # So normalise the plan the way CLO will: work out the outline this
        # edit produces, and shift the whole target set to the origin before
        # writing. Then what is written and what CLO stores agree.
        moved_by_piece: dict[int, dict[int, Any]] = {}
        for m in plan.moves:
            moved_by_piece.setdefault(m.piece_index, {})[m.point_index] = m.after

        shift: dict[int, tuple[float, float]] = {}
        for piece_index, edits in moved_by_piece.items():
            try:
                piece = before.by_index(piece_index)
            except KeyError:
                continue
            predicted = [edits.get(i, pt) for i, pt in enumerate(piece.outline)]
            if not predicted:
                continue
            shift[piece_index] = (min(pt.x for pt in predicted),
                                  min(pt.y for pt in predicted))

        ordered = order_moves_by_travel(plan.moves)

        moves = []
        unknown_frame = []
        for m in ordered:
            try:
                piece = before.by_index(m.piece_index)
            except (KeyError, ValueError, IndexError):
                piece = None
            # y_flip_constant() answers None both for "the axes agree" and
            # for "there is no line data to tell from". Those need opposite
            # treatment, so check for the evidence separately.
            has_evidence = bool(
                piece is not None
                and [pt for ln in piece.lines for pt in (ln.start, ln.end)
                     if pt is not None]
            )
            if not has_evidence:
                unknown_frame.append(m.piece_index)
                continue
            # MovePatternPoint works in the 2D window's world frame, which
            # stays put while the piece is edited. So each target converts
            # once, from the frame the plan was read in: add the piece's
            # world x position, and mirror y about its constant. The origin
            # shift above is for *verification* only -- the reported,
            # bounding-box-relative numbers move, the world does not.
            xo = piece.x_offset()
            if xo is None:
                # Line data exists but no single shift lines it up with the
                # outline, so the piece's world position is unknown.
                unknown_frame.append(m.piece_index)
                continue
            flip = piece.y_flip_constant()
            y = m.after.y if flip is None else flip - m.after.y
            moves.append({
                "pattern": m.piece_index, "point": m.point_index,
                "x": m.after.x + xo, "y": y,
            })
        if unknown_frame:
            # Guessing here corrupts geometry silently, so refuse instead.
            return {
                "applied": False,
                "reason": (
                    "cannot tell which y frame CLO wants for piece(s) "
                    + ", ".join(str(i) for i in sorted(set(unknown_frame)))
                    + ". MovePatternPoint works in the 2D window's world "
                    "frame -- offset in x and mirrored in y relative to what "
                    "the outline reports -- and that frame could not be "
                    "derived from this piece's line data, so writing would "
                    "put points in the wrong place. Nothing was changed."
                ),
                "checkpoint": out.get("checkpoint"),
            }
        result = self.client.request("move_points", {"moves": moves},
                                     timeout=LONG_TIMEOUT)
        out["moves_requested"] = result.get("requested")
        out["moves_applied"] = result.get("applied")
        if result.get("errors"):
            out["clo_errors"] = result["errors"]

        after = self._scene(indices)
        checks = verify_applied(before, after, plan, origin_shift=shift)
        out["verification"] = violations_to_list(checks)
        out["applied"] = not blocking(checks)

        if not out["applied"]:
            out["advice"] = (
                "the edit did not land as planned. The checkpoint above is the "
                "state before this attempt; restore it with clo_restore rather "
                "than editing further on top of a half-applied change."
            )
            return out

        from .building import journal_add
        journal_add("edit", plan.intent or "pattern edit",
                    (out.get("checkpoint") or {}).get("path"),
                    pieces=list(plan.piece_indices))
        out["view_fitted"] = self.fit_view()
        if simulate and self.caps().has("simulate"):
            out["simulation"] = self.simulate()
        if look and self.caps().has("look"):
            out["snapshots"] = self.look()
        return out

    # -- supporting operations -------------------------------------------

    def save_checkpoint(self, label: str = "") -> dict[str, Any]:
        """Write a restore point.

        CLO's API offers no undo worth relying on, so a saved project file is
        the only real safety net before an edit.
        """
        self.caps().require("checkpoint")
        module, fn = self.caps().resolve("checkpoint")
        os.makedirs(CHECKPOINT_DIR, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        safe = "".join(c for c in label if c.isalnum() or c in "-_") or "checkpoint"
        path = os.path.join(CHECKPOINT_DIR, f"{stamp}-{safe}.zprj").replace("\\", "/")
        # ExportZPrjW takes (path, bCreateThumbnail). Verified on CLO
        # 2026.2.180, where passing the path alone raises TypeError -- which
        # silently cost every edit its restore point until it was caught.
        self._call_variants(module, fn, (path, False), (path,))
        out = {"path": path, "via": f"{module}.{fn}",
               "exists": os.path.exists(path),
               "clears_unsaved_flag": True}
        # A note of what the file holds, so a restore can be checked against
        # it. One restored checkpoint turned out to hold damaged panels and
        # nothing said so.
        manifest = self._manifest()
        if manifest is not None:
            try:
                with open(path + ".json", "w", encoding="utf-8") as fh:
                    json.dump(manifest, fh)
                out["pieces"] = len(manifest)
            except OSError:
                pass
        return out

    def _manifest(self) -> list[dict[str, Any]] | None:
        """Name, point count and size of every piece, for checking a restore."""
        try:
            scene = self._scene()
        except (BridgeError, RuntimeError, KeyError, ValueError):
            return None
        rows = []
        for p in scene.pieces:
            if not p.outline:
                continue
            x0, y0, x1, y1 = bbox(p.outline)
            rows.append({"name": p.name, "points": len(p.outline),
                         "width_mm": round(x1 - x0, 1),
                         "height_mm": round(y1 - y0, 1)})
        return rows

    def _verify_restore(self, path: str) -> dict[str, Any]:
        now = self._manifest()
        if now is None:
            return {"verified": None, "note": "could not read the scene back"}
        out: dict[str, Any] = {"pieces": len(now)}
        try:
            with open(path + ".json", "r", encoding="utf-8") as fh:
                saved = json.load(fh)
        except (OSError, ValueError):
            out["verified"] = None
            out["note"] = ("no record of what this checkpoint held, so the "
                           "pieces are listed but not checked")
            out["contents"] = now
            return out
        diffs = []
        if len(saved) != len(now):
            diffs.append(f"{len(saved)} pieces were saved, {len(now)} came back")
        for i, (a, b) in enumerate(zip(saved, now)):
            if a.get("points") != b.get("points"):
                diffs.append(f"piece {i} ({a.get('name')}): {a.get('points')} "
                             f"points saved, {b.get('points')} now")
            elif (abs(a.get("width_mm", 0) - b.get("width_mm", 0)) > 1.0
                  or abs(a.get("height_mm", 0) - b.get("height_mm", 0)) > 1.0):
                diffs.append(
                    f"piece {i} ({a.get('name')}): saved "
                    f"{a.get('width_mm')} x {a.get('height_mm')} mm, now "
                    f"{b.get('width_mm')} x {b.get('height_mm')} mm")
        out["verified"] = not diffs
        if diffs:
            out["differences"] = diffs
            out["advice"] = ("the restored scene does not match what was "
                             "saved; do not build on it. Try an earlier "
                             "checkpoint.")
        return out

    def restore(self, path: str) -> dict[str, Any]:
        """Reopen a checkpoint. Replaces the current scene."""
        settled = self._settle_before_opening("before-restore")
        for module, fn in (("import_api", "ImportFileW"),
                           ("import_api", "ImportFile")):
            if fn in self.caps().surface.get(module, []):
                self._call_variants(module, fn, (path,), (path, False))
                out = {"restored": path, "via": f"{module}.{fn}",
                       "view_fitted": self.fit_view()}
                out["check"] = self._verify_restore(path)
                if settled:
                    out.update(settled)
                return out
        raise RuntimeError(
            "no file-open function is available in this CLO build; open the "
            f"checkpoint by hand: {path}"
        )

    def simulate(self, steps: int | None = None) -> dict[str, Any]:
        self.caps().require("simulate")
        module, fn = self.caps().resolve("simulate")
        # CLO 2026.2: Simulate(_steps: int). A bare call raises, so there is
        # no such thing as "just simulate" -- a count is always needed. The
        # earlier fallback had this backwards and only tried a bare call when
        # a count had been given, which meant the default never worked at
        # all. Try the count first, then bare, for builds that differ.
        count = DEFAULT_SIMULATE_STEPS if steps is None else steps
        # Slice it so CLO keeps painting. One Simulate(40) holds the GUI
        # thread for the whole run; eight Simulate(5) calls give it back
        # seven times on the way.
        done = 0
        chunks = 0
        while done < count:
            chunk = min(SIMULATE_CHUNK_STEPS, count - done)
            try:
                self.client.call(module, fn, chunk, timeout=LONG_TIMEOUT)
            except BridgeError:
                # A build whose Simulate takes no argument cannot be
                # sliced; run it once and stop.
                self.client.call(module, fn, timeout=LONG_TIMEOUT)
                chunks += 1
                done = count
                break
            done += chunk
            chunks += 1
        self.fit_view()
        return {
            "ran": True,
            "via": f"{module}.{fn}",
            "steps": count,
            "chunks": chunks,
            "note": (
                "cloth simulation is not deterministic between runs, so do not "
                "read small differences between two drapes as the effect of an "
                "edit; compare measurements instead."
            ),
        }

    def look(self, views: Sequence[str] = ("3d", "2d")) -> dict[str, Any]:
        """Snapshot CLO's windows and return the file paths."""
        out: dict[str, Any] = {"images": []}
        target = tempfile.mkdtemp(prefix="clo-mcp-look-")
        stamp = time.strftime("%H%M%S")
        wanted = {
            "3d": ("look", f"view3d-{stamp}.png"),
            "2d": ("look_2d", f"view2d-{stamp}.png"),
        }
        for view in views:
            spec = wanted.get(view)
            if spec is None:
                continue
            feature, filename = spec
            if not self.caps().has(feature):
                out.setdefault("unavailable", []).append(
                    {"view": view,
                     "reason": self.caps().explain_missing([feature])}
                )
                continue
            module, fn = self.caps().resolve(feature)
            path = os.path.join(target, filename)
            try:
                self.client.call(module, fn, path, timeout=LONG_TIMEOUT)
            except BridgeError as exc:
                out.setdefault("failed", []).append({"view": view, "error": str(exc)})
                continue
            out["images"].append({
                "view": view, "path": path, "via": f"{module}.{fn}",
                "exists": os.path.exists(path),
            })
        return out

    def api_search(self, query: str, limit: int = 40) -> dict[str, Any]:
        """Find real function names in this build.

        Guessing from the docs goes wrong often enough that searching the live
        surface is the right default.
        """
        needle = query.lower()
        hits = []
        for module, names in self.caps().surface.items():
            for name in names:
                if needle in name.lower():
                    hits.append(f"{module}.{name}")
        hits.sort()
        return {
            "query": query,
            "matches": hits[:limit],
            "total": len(hits),
            "truncated": len(hits) > limit,
        }

    def run_python(self, source: str, timeout: float = LONG_TIMEOUT) -> dict[str, Any]:
        """Run a snippet inside CLO with the API modules imported.

        For anything the typed operations do not cover. Assign to ``result`` to
        return a value. This bypasses every safety check in this package, so
        prefer the planning tools for geometry edits.
        """
        return {"result": self.client.request(
            "exec", {"source": source}, timeout=timeout
        )}
