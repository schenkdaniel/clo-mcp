"""clo-mcp bridge -- runs inside CLO, serves requests to the MCP server.

Install once
------------
CLO can register a ``.py`` file as a plug-in:

    Plugin tab -> Plug-in Manager -> + ADD -> pick this file -> name it -> OK

On CLO V10.0.0 and later registered Python plug-ins auto-load at startup, so
after registering once the bridge comes up with CLO and you never paste a
script again.  On older builds, open it from the Plugin tab each session, or
run it from Edit > Python Script.

Re-running it replaces any listener already running in this CLO process.

Why it is built this way
------------------------
CLO's embedded Python cannot serve requests in the background.  A thread
started from a script is frozen the moment that script returns, and a polling
loop on the main thread freezes CLO's whole interface.  There are no Qt
bindings available to hang a timer off, either.

So the bridge asks the OS for a timer and lets *CLO's own event loop* deliver
it.  Both platforms have a way in, because Qt builds its event dispatcher on
the native one:

- **Windows**: ``SetTimer`` with a null window posts ``WM_TIMER`` to the
  thread's message queue, and Qt's dispatcher calls our callback while it
  pumps messages.
- **macOS**: a ``CFRunLoopTimer`` added to the main run loop in the common
  modes, which Qt's Cocoa dispatcher is itself built on.

Either way every request runs on the main thread, between UI events, and CLO
stays usable while the bridge listens.  Sockets are non-blocking and each tick
does only as much work as is already waiting.

This file stays deliberately thin: it is a generic, authenticated RPC into
CLO's API plus a small number of batched operations.  All the pattern
reasoning lives in the MCP server, which can be changed and tested without
restarting CLO or re-registering anything.

Security
--------
The listener binds to 127.0.0.1 only and requires a token that is written to
``~/.clo-mcp/bridge.json`` with owner-only permissions.  Anything able to read
that file can run arbitrary Python inside CLO with your privileges, which is
the same trust level as the CLO scripting console itself.  Do not forward the
port and do not connect untrusted clients.
"""

import json
import os
import random
import select
import socket
import string
import sys
import time
import traceback

PROTOCOL_VERSION = 2

# Every CLO call runs on CLO's GUI thread -- the timer this plug-in uses is
# dispatched by Qt's own message loop. So the time an op takes IS time the
# window cannot paint or accept input. Measuring it is the only way to tell
# "the bridge froze CLO" from "something else froze CLO", a question that
# otherwise gets answered with guesswork.
SLOW_OP_MS = 250.0
RECENT_OPS_KEPT = 20

# Kept in step with manifest.json by a test. The server compares this
# against the copy it shipped, so a CLO-side script left over from an
# earlier version is reported plainly instead of failing as "unknown op".
PLUGIN_VERSION = "0.5.3"
DEFAULT_PORT = 9877
PORT_ATTEMPTS = 10
TICK_MS = 50
WM_TIMER = 0x0113
HWND_MESSAGE = -3
WINDOW_CLASS_NAME = "ClaudeBridgeTimerWindow"

# A window class is registered process-wide and keeps the window procedure
# it was first registered with. Reusing one name means the second bridge in
# a CLO session creates its window against the FIRST bridge's procedure --
# RegisterClassW returns 1410, "class already exists", which looked
# harmless. That procedure belongs to a stopped bridge, so its tick()
# returns at once and the live bridge's timer appears never to fire: a
# valid timer id, no error, and ticks stuck at zero. A fresh name per
# bridge avoids the collision entirely.
_CLASS_SERIAL = [0]


def _unique_class_name():
    _CLASS_SERIAL[0] += 1
    return "%s_%d_%d" % (WINDOW_CLASS_NAME, os.getpid(), _CLASS_SERIAL[0])
MAX_REQUEST_BYTES = 8 * 1024 * 1024

STATE_DIR = os.path.join(os.path.expanduser("~"), ".clo-mcp")
STATE_FILE = os.path.join(STATE_DIR, "bridge.json")

# Every CLO module the bridge is willing to reach into.
API_MODULES = (
    "pattern_api",
    "fabric_api",
    "import_api",
    "export_api",
    "utility_api",
    "rest_api",
    "gui_api",
    "ApiTypes",
)

# Calls known to open a modal dialog.  While a dialog is up CLO stops servicing
# the bridge and the request times out with no way to recover, so these are
# refused by name and the caller is pointed at the non-dialog variant.
DIALOG_CALLS = {
    "ExportOBJ": "ExportOBJW(path, ApiTypes.ImportExportOption())",
    "ExportFBX": "ExportFBXW(...)",
    "ExportDXF": "ExportDXFW(...)",
    "ExportSnapshot3D": "ExportThumbnail3D(path)",
    "ImportDXF": "ImportDXFW(path, ...)",
    "ImportFile": "ImportFileW(...)",
}

_SENTINEL = "_CLO_MCP_BRIDGE_INSTANCE"


# --------------------------------------------------------------------------
# CLO API access
# --------------------------------------------------------------------------

def _modules():
    """The CLO modules importable in this build, by name."""
    found = {}
    for name in API_MODULES:
        try:
            found[name] = __import__(name)
        except Exception:
            pass
    return found


def _jsonable(value, depth=0):
    """Coerce a CLO return value into something JSON can carry."""
    if depth > 6:
        return repr(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(v, depth + 1) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v, depth + 1) for k, v in value.items()}
    # CLO hands back a few opaque option objects; expose their public fields.
    if hasattr(value, "__dict__"):
        fields = {
            k: _jsonable(v, depth + 1)
            for k, v in vars(value).items()
            if not k.startswith("_")
        }
        if fields:
            return fields
    return repr(value)


# --------------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------------

_RECENT_OPS = []


def _record(op_name, fn_name, ms):
    _RECENT_OPS.append({"op": op_name, "function": fn_name, "ms": round(ms, 1)})
    del _RECENT_OPS[:-RECENT_OPS_KEPT]


def op_stats(_params):
    """What this bridge has been doing to CLO's main thread lately."""
    slow = [r for r in _RECENT_OPS if r["ms"] >= SLOW_OP_MS]
    return {
        "recent": list(_RECENT_OPS),
        "slow_threshold_ms": SLOW_OP_MS,
        "slow": slow,
        "worst_ms": max((r["ms"] for r in _RECENT_OPS), default=0.0),
        "note": "ms is time spent inside CLO on its GUI thread. The window "
                "cannot paint during it, so anything large here is the "
                "bridge's fault and anything small here is not.",
    }


def op_ping(_params):
    bridge = _builtins_dict().get(_SENTINEL)
    return {
        "protocol": PROTOCOL_VERSION,
        "plugin_version": PLUGIN_VERSION,
        # How this bridge is being driven. A real OS timer means CLO stays
        # usable; anything else means the GUI thread is being held.
        "backend": getattr(bridge, "backend", "unknown"),
        "timer_id": getattr(bridge, "timer_id", None),
        "timer_error": getattr(bridge, "timer_error", None),
        # Rises on its own while nothing is being requested, but only if a
        # timer is really firing. Two reads with no change means it is not.
        "ticks": getattr(bridge, "ticks", 0),
        # The ops this script actually serves. More useful than the version
        # alone: it answers "can you do X" directly, so the server can tell
        # a stale script from a missing feature.
        "ops": sorted(OPS),
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "modules": sorted(_modules()),
    }


def op_probe(_params):
    """Report this build's actual API surface.

    The published docs do not match every shipped binary, so the server reads
    the surface from the live process instead of trusting a version number.
    """
    mods = _modules()
    surface = {}
    for name, mod in mods.items():
        names = []
        for attr in dir(mod):
            if attr.startswith("_"):
                continue
            try:
                if callable(getattr(mod, attr)):
                    names.append(attr)
            except Exception:
                continue
        surface[name] = sorted(names)

    version = _read_version(mods.get("utility_api"))
    return {"version": version, "surface": surface,
            "function_count": sum(len(v) for v in surface.values())}


def _read_version(util):
    """CLO reports its version in three pieces, not one.

    Verified on CLO 2026.2.180: there is no GetCLOVersion. There are
    GetMajorVersion, GetMinorVersion and GetPatchVersion, so the version has
    to be assembled. The single-getter names are still tried afterwards in
    case an older or newer build has one.
    """
    if util is None:
        return "unknown"
    parts = []
    for getter in ("GetMajorVersion", "GetMinorVersion", "GetPatchVersion"):
        fn = getattr(util, getter, None)
        if fn is None:
            parts = []
            break
        try:
            parts.append(str(fn()))
        except Exception:
            parts = []
            break
    if len(parts) == 3:
        return ".".join(parts)

    for getter in ("GetCLOVersion", "GetVersion", "GetCloVersion",
                   "GetAppVersion", "GetProgramVersion"):
        fn = getattr(util, getter, None)
        if fn is None:
            continue
        try:
            got = fn()
        except Exception:
            continue
        if got:
            return str(got)
    return "unknown"


def op_call(params):
    """Invoke one CLO API function by name."""
    module_name = params.get("module")
    fn_name = params.get("function")
    args = params.get("args") or []
    if module_name not in API_MODULES:
        raise ValueError(
            "unknown module %r; the bridge exposes %s"
            % (module_name, ", ".join(API_MODULES))
        )
    if fn_name in DIALOG_CALLS:
        raise ValueError(
            "%s opens a modal dialog. The bridge keeps answering, but this "
            "call will not return until a human dismisses it, and nobody may "
            "be watching. Use %s instead."
            % (fn_name, DIALOG_CALLS[fn_name])
        )
    mods = _modules()
    if module_name not in mods:
        raise ValueError("%s is not available in this CLO build" % module_name)
    fn = getattr(mods[module_name], fn_name, None)
    if fn is None or not callable(fn):
        raise ValueError(
            "%s.%s does not exist in this build" % (module_name, fn_name)
        )
    return _jsonable(fn(*args))


def _clear_progress_bar():
    """Force-remove a progress bar CLO left behind.

    CLO raises a progress bar for its own long operations and does not
    always take it down again when one fails part-way. What is left looks
    exactly like a freeze: the window will not paint and will not take
    input, while the event loop underneath is perfectly healthy and the
    bridge answers normally.

    DeleteProgressBar requires bForce, the same arity trap as ExportZPrjW,
    so calling it bare raises TypeError and the cleanup silently never
    happens. Pass it explicitly.

    Never raises -- it runs on cleanup paths where the real error is the
    one worth reporting.
    """
    done = []
    try:
        utility = __import__("utility_api")
    except Exception:
        return done
    for fn_name, args in (
        ("DeleteProgressBar", (True,)),
        ("Refresh3DWindow", ()),
        ("UpdatePropertyWindow", ()),
    ):
        fn = getattr(utility, fn_name, None)
        if fn is None or not callable(fn):
            continue
        try:
            fn(*args)
            done.append(fn_name)
        except Exception:
            pass
    return done


def op_import_avatar(params):
    """Load an avatar file.

    Needs its own op because ImportAvatar's second argument is a
    Marvelous::ImportExportOption, an object that has to be built inside
    CLO -- it cannot travel over the wire as JSON, so the generic call op
    cannot express it. Without this, loading an avatar meant dropping to
    raw exec, which skips every guard in the package.
    """
    path = params.get("path")
    if not path:
        raise ValueError("path is required")
    if not os.path.exists(path):
        raise ValueError("no avatar file at %s" % path)
    api_types = __import__("ApiTypes")
    import_api = __import__("import_api")
    opt = api_types.ImportExportOption()
    ok = import_api.ImportAvatar(path, opt)

    utility = __import__("utility_api")
    detail = {"loaded": bool(ok), "path": path}
    try:
        box = utility.GetAvatarBoundingBox(0)
        size = getattr(box, "size", None)
        detail["valid"] = bool(getattr(box, "valid", False))
        if size is not None:
            detail["size_mm"] = [round(getattr(size, a, 0.0), 1)
                                 for a in ("x", "y", "z")]
    except Exception as exc:
        detail["measure_error"] = repr(exc)[:120]
    # An avatar nobody can see is the same as no avatar, which is how this
    # was first noticed.
    for fn_name, args in (("SetShowHideAvatar", (0, True)),
                          ("AlignAvatarsAndGarmentToCenter", ())):
        fn = getattr(utility, fn_name, None)
        if fn is None:
            continue
        try:
            fn(*args)
            detail[fn_name] = True
        except Exception:
            pass
    return detail


def op_unstick(params):
    """Clear anything that makes CLO look frozen, and repaint it.

    The escape hatch for the state above. Safe to call at any time and
    safe to call when nothing is wrong.
    """
    return {"cleared": _clear_progress_bar()}


def op_batch(params):
    """Run several calls in one tick.

    A round trip costs a tick, so a 200-point edit done one call at a time
    would take ten seconds of wall clock.  Batching keeps an edit inside a
    single tick and, just as importantly, keeps it atomic from the user's point
    of view: CLO does not repaint midway through.

    ``stop_on_error`` defaults true, because half of a pattern edit is worse
    than none of it.
    """
    calls = params.get("calls") or []
    stop = params.get("stop_on_error", True)
    results = []
    for i, call in enumerate(calls):
        try:
            results.append({"i": i, "ok": True, "result": op_call(call)})
        except Exception as exc:
            results.append({"i": i, "ok": False,
                            "error": "%s: %s" % (type(exc).__name__, exc)})
            if stop:
                break
    return {"results": results,
            "completed": len(results),
            "requested": len(calls)}


def op_move_points(params):
    """Apply a batch of MovePatternPoint calls and read the geometry back.

    Read-back is not optional.  Several CLO setters return ``None`` whether or
    not they did anything, so the only honest confirmation that an edit landed
    is to measure the outline again afterwards.
    """
    moves = params.get("moves") or []
    mods = _modules()
    pattern = mods.get("pattern_api")
    if pattern is None:
        raise ValueError("pattern_api is not available in this CLO build")
    mover = getattr(pattern, "MovePatternPoint", None)
    if mover is None:
        raise ValueError(
            "this CLO build has no MovePatternPoint; it arrived in CLO API "
            "V8.0.3 (August 2025) and was fixed in V9.0.0 and V9.1.1"
        )

    reader = getattr(pattern, "GetPatternOutlinePoints", None)

    def read_point(pi, idx):
        if reader is None:
            return None
        try:
            pts = reader(pi)
        except Exception:
            return None
        if not pts or idx >= len(pts):
            return None
        return (float(pts[idx][0]), float(pts[idx][1]))

    applied = 0
    errors = []
    touched = []
    drifted = {}
    # CLO renormalises a piece to the origin after a move, so a batch of
    # absolute targets computed from one read goes stale as it is applied:
    # the frame slides under the moves still to come. On the trouser back
    # that showed up as six points landing a uniform 411.79mm out while
    # keeping their original y.
    #
    # Record where each piece starts and re-measure before every move, so
    # each target is expressed in the frame that exists when it is written
    # rather than the one that existed when it was planned.
    #
    # The reference cannot be the bounding box: that moves whenever the
    # shape changes, which is the whole point of the edit. It has to be a
    # point this batch does not touch, whose reported position can only
    # change if the frame moved beneath it. If every point of a piece is
    # being moved there is no such witness, and no compensation is applied.
    moved_points = {}
    for m in moves:
        moved_points.setdefault(int(m["pattern"]), set()).add(int(m["point"]))

    anchor = {}
    for pi, touched_points in moved_points.items():
        pts = []
        try:
            pts = reader(pi) if reader else []
        except Exception:
            pts = []
        spare = [i for i in range(len(pts)) if i not in touched_points]
        anchor[pi] = (spare[0], read_point(pi, spare[0])) if spare else (None, None)

    for m in moves:
        try:
            pi = int(m["pattern"])
            a_idx, a_start = anchor.get(pi, (None, None))
            shift_x = shift_y = 0.0
            if a_idx is not None and a_start is not None:
                now = read_point(pi, a_idx)
                if now is not None:
                    shift_x = now[0] - a_start[0]
                    shift_y = now[1] - a_start[1]
            if abs(shift_x) > 1e-6 or abs(shift_y) > 1e-6:
                drifted[str(pi)] = [round(shift_x, 3), round(shift_y, 3)]
            # The write frame mirrors y, so a positive drift in reported y
            # is a negative correction on the way in.
            mover(pi, int(m["point"]),
                  float(m["x"]) - shift_x,
                  float(m["y"]) + shift_y)
            applied += 1
            if pi not in touched:
                touched.append(pi)
        except Exception as exc:
            errors.append({"move": m, "error": "%s: %s" % (type(exc).__name__, exc)})
            break

    outlines = {}
    for pi in touched:
        if reader is None:
            break
        try:
            outlines[str(pi)] = _jsonable(reader(pi))
        except Exception as exc:
            errors.append({"pattern": pi, "error": "read-back failed: %s" % exc})

    return {
        "drift": drifted or None,
        "requested": len(moves),
        "applied": applied,
        "errors": errors,
        "outlines": outlines,
        "read_back": reader is not None,
    }


def op_exec(params):
    """Run a snippet with the CLO modules already imported.

    The escape hatch for anything the typed operations do not cover.  Assign to
    ``result`` to return a value.
    """
    source = params.get("source") or ""
    env = dict(_modules())
    env["result"] = None
    exec(compile(source, "<clo-mcp>", "exec"), env)  # noqa: S102 - documented escape hatch
    return _jsonable(env.get("result"))


def op_shutdown(_params):
    bridge = _builtins_dict().get(_SENTINEL)
    if bridge is not None:
        bridge.stop()
    return {"stopped": True}


OPS = {
    "ping": op_ping,
    "probe": op_probe,
    "call": op_call,
    "batch": op_batch,
    "move_points": op_move_points,
    "exec": op_exec,
    "import_avatar": op_import_avatar,
    "stats": op_stats,
    "unstick": op_unstick,
    "shutdown": op_shutdown,
}


# --------------------------------------------------------------------------
# The listener
# --------------------------------------------------------------------------

class Bridge(object):
    def __init__(self):
        self.token = "".join(
            random.choice(string.ascii_letters + string.digits) for _ in range(40)
        )
        self.sock = None
        self.port = None
        self.clients = {}
        self.timer_id = None
        self._timer_proc = None
        self._hwnd = None
        self.timer_error = None
        self.ticks = 0
        self._cf = None
        self._cf_timer = None
        self.backend = "none"
        self.stopped = False
        self.served = 0

    # -- lifecycle --------------------------------------------------------

    def start(self):
        self._bind()
        self._write_state()
        if not self._start_timer():
            reason = self.timer_error or "no OS timer available"
            # Never freeze CLO by default. The old code dropped into a
            # blocking loop here, which serves the socket perfectly well
            # while holding the GUI thread -- so the bridge looked healthy
            # and CLO looked crashed, and the printed warning went to a
            # console nobody reads. Failing loudly is the only honest
            # option; a frozen application is not a fallback.
            self.stopped = True
            try:
                self.sock.close()
            except Exception:
                pass
            message = (
                "Claude Bridge could not start.\n\n"
                "No usable timer: %s\n\n"
                "Running anyway would freeze CLO, so the bridge has not "
                "started. Please report this with the message above." % reason
            )
            print("[clo-mcp] " + message.replace("\n", " "))
            try:
                __import__("utility_api").DisplayMessageBox(message)
            except Exception:
                pass
            if os.environ.get("CLO_MCP_ALLOW_BLOCKING") == "1":
                print("[clo-mcp] CLO_MCP_ALLOW_BLOCKING=1: entering the "
                      "blocking loop. CLO will be frozen until it stops.")
                self.stopped = False
                self._blocking_loop()
                return
            raise RuntimeError(message)
        print("[clo-mcp] listening on 127.0.0.1:%d (protocol %d, %s)"
              % (self.port, PROTOCOL_VERSION, self.backend))
        print("[clo-mcp] token written to %s" % STATE_FILE)
        print("[clo-mcp] CLO stays usable; requests run between UI events.")

    def _bind(self):
        last = None
        for offset in range(PORT_ATTEMPTS):
            port = int(os.environ.get("CLO_MCP_PORT", DEFAULT_PORT)) + offset
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                if sys.platform == "win32":
                    # SO_REUSEADDR means something different on Windows: it
                    # lets a SECOND socket bind a port another socket is
                    # already listening on, and which one receives a given
                    # connection is undefined. A bridge left over from an
                    # earlier run then silently swallows requests meant for
                    # this one, which presents as a connection that opens
                    # and never answers. SO_EXCLUSIVEADDRUSE is the opposite
                    # and the one we want: the bind fails, and the loop
                    # below moves to the next port.
                    s.setsockopt(socket.SOL_SOCKET,
                                 getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
                else:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("127.0.0.1", port))
                s.listen(8)
                s.setblocking(False)
                self.sock = s
                # Read the port back rather than trusting the request: port 0
                # means "any free port", and the kernel picks it.
                self.port = s.getsockname()[1]
                return
            except OSError as exc:
                last = exc
                try:
                    s.close()
                except Exception:
                    pass
        raise RuntimeError(
            "could not bind a port in %d..%d: %s"
            % (DEFAULT_PORT, DEFAULT_PORT + PORT_ATTEMPTS - 1, last)
        )

    def _write_state(self):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
        except Exception:
            pass
        payload = {
            "port": self.port,
            "token": self.token,
            "protocol": PROTOCOL_VERSION,
            "pid": os.getpid(),
        }
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(payload, fh)
        os.replace(tmp, STATE_FILE)
        try:
            os.chmod(STATE_FILE, 0o600)
        except Exception:
            # Windows ignores POSIX modes; the file still sits in the user's
            # own profile directory.
            pass

    def _start_timer(self):
        """Hang a tick off CLO's own event loop, whichever OS this is."""
        if sys.platform.startswith("win"):
            return self._start_timer_windows()
        if sys.platform == "darwin":
            return self._start_timer_macos()
        return False

    def _start_timer_windows(self):
        """A WM_TIMER on a message-only window, dispatched by Qt's pump.

        Two things here were wrong before and both failed silently.

        ``ctypes.wintypes`` has no ``UINT_PTR``. It is not a standard member,
        so referencing it raises AttributeError, which a bare except turned
        into "no timer available" and then into a blocking loop that froze
        CLO for as long as the bridge ran. UINT_PTR is a pointer-sized
        unsigned integer, which is c_size_t.

        And a timer set with a null window posts WM_TIMER with hwnd 0. Qt
        uses null-hwnd messages for its own posted events and does not
        reliably hand them to DispatchMessage, so the callback never fires.
        Giving the timer a real message-only window means the message is
        routed to our own window procedure, which Qt's pump does deliver.
        """
        try:
            import ctypes
            from ctypes import wintypes
        except Exception:
            self.timer_error = "ctypes unavailable"
            return False

        # Pointer-sized integers. Not in wintypes; defining them is the fix.
        UINT_PTR = ctypes.c_size_t
        LONG_PTR = ctypes.c_ssize_t

        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)

            wndproc_type = ctypes.WINFUNCTYPE(
                LONG_PTR, wintypes.HWND, wintypes.UINT,
                UINT_PTR, LONG_PTR,
            )

            def _wndproc(hwnd, msg, wparam, lparam):
                if msg == WM_TIMER:
                    try:
                        self.tick()
                    except Exception:
                        traceback.print_exc()
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            class WNDCLASS(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", wndproc_type),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            user32.DefWindowProcW.restype = LONG_PTR
            user32.DefWindowProcW.argtypes = [
                wintypes.HWND, wintypes.UINT, UINT_PTR, LONG_PTR]
            user32.CreateWindowExW.restype = wintypes.HWND
            # Declare these. Without argtypes ctypes marshals a Python int
            # as a 32-bit C int, so HWND_MESSAGE (-3) arrives truncated in a
            # 64-bit HWND parameter and CreateWindowExW fails with 1400,
            # ERROR_INVALID_WINDOW_HANDLE.
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                wintypes.HINSTANCE, ctypes.c_void_p,
            ]
            user32.RegisterClassW.argtypes = [ctypes.c_void_p]
            user32.RegisterClassW.restype = wintypes.ATOM
            user32.SetTimer.restype = UINT_PTR
            user32.SetTimer.argtypes = [
                wintypes.HWND, UINT_PTR, wintypes.UINT, ctypes.c_void_p]
            user32.KillTimer.argtypes = [wintypes.HWND, UINT_PTR]

            # These must outlive this function or the next message jumps
            # into freed memory.
            self._wndproc = wndproc_type(_wndproc)
            cls = WNDCLASS()
            cls.lpfnWndProc = self._wndproc
            class_name = _unique_class_name()
            self._class_name = class_name
            cls.lpszClassName = class_name
            cls.hInstance = None
            self._wndclass = cls

            atom = user32.RegisterClassW(ctypes.byref(cls))
            if not atom:
                # With a unique name per bridge there is no benign "class
                # already exists" case left, so any failure here is real.
                self.timer_error = ("RegisterClassW failed (%d)"
                                    % ctypes.get_last_error())
                return False

            # A message-only window is tidiest, but it is not essential:
            # any real window receives WM_TIMER. If HWND_MESSAGE is
            # refused, an ordinary unmapped window does the job, so try
            # both rather than giving up on the timer.
            hwnd = None
            attempts = []
            for label, parent in (("message-only", wintypes.HWND(HWND_MESSAGE)),
                                  ("hidden top-level", None)):
                handle = user32.CreateWindowExW(
                    0, class_name, class_name, 0,
                    0, 0, 0, 0, parent, None, None, None,
                )
                if handle:
                    hwnd = handle
                    self.window_kind = label
                    break
                attempts.append("%s failed (%d)"
                                % (label, ctypes.get_last_error()))
            if not hwnd:
                self.timer_error = "CreateWindowExW: " + "; ".join(attempts)
                return False
            self._hwnd = hwnd

            # With a real window the TIMERPROC argument is null: the message
            # goes to the window procedure instead.
            timer_id = user32.SetTimer(hwnd, 1, TICK_MS, None)
            if not timer_id:
                self.timer_error = ("SetTimer failed (%d)"
                                    % ctypes.get_last_error())
                return False

            self._user32 = user32
            self.timer_id = int(timer_id)
            self.backend = "win32-message-window"
            return True
        except Exception as exc:
            # Record it. Swallowing this is what hid the bug.
            self.timer_error = "%s: %s" % (type(exc).__name__, exc)
            traceback.print_exc()
            return False

    def _start_timer_macos(self):
        """A CFRunLoopTimer on the main run loop.

        Qt's Cocoa event dispatcher runs on CFRunLoop, so a timer in the
        common modes fires while Qt processes events -- the same arrangement
        as the Windows message-queue timer, through a different door.
        """
        try:
            import ctypes
            import ctypes.util
        except Exception:
            return False
        try:
            cf = self._load_core_foundation(ctypes)
            if cf is None:
                return False

            CFAbsoluteTime = ctypes.c_double
            CFTimeInterval = ctypes.c_double
            CFOptionFlags = ctypes.c_ulong
            CFIndex = ctypes.c_long
            callback_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

            cf.CFAbsoluteTimeGetCurrent.restype = CFAbsoluteTime
            cf.CFAbsoluteTimeGetCurrent.argtypes = []
            cf.CFRunLoopGetMain.restype = ctypes.c_void_p
            cf.CFRunLoopGetMain.argtypes = []
            cf.CFRunLoopTimerCreate.restype = ctypes.c_void_p
            cf.CFRunLoopTimerCreate.argtypes = [
                ctypes.c_void_p,   # allocator
                CFAbsoluteTime,    # fireDate
                CFTimeInterval,    # interval
                CFOptionFlags,     # flags
                CFIndex,           # order
                callback_type,     # callout
                ctypes.c_void_p,   # context
            ]
            cf.CFRunLoopAddTimer.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ]
            cf.CFRunLoopTimerInvalidate.argtypes = [ctypes.c_void_p]
            cf.CFRelease.argtypes = [ctypes.c_void_p]

            def _on_tick(_timer, _info):
                # Same rule as on Windows: nothing may cross the C frame.
                try:
                    self.tick()
                except Exception:
                    traceback.print_exc()

            # Must outlive this function; see the Windows note.
            self._timer_proc = callback_type(_on_tick)

            interval = TICK_MS / 1000.0
            timer = cf.CFRunLoopTimerCreate(
                None,
                cf.CFAbsoluteTimeGetCurrent() + interval,
                interval,
                0,
                0,
                self._timer_proc,
                None,
            )
            if not timer:
                return False
            main_loop = cf.CFRunLoopGetMain()
            if not main_loop:
                cf.CFRelease(timer)
                return False
            modes = ctypes.c_void_p.in_dll(cf, "kCFRunLoopCommonModes")
            cf.CFRunLoopAddTimer(main_loop, timer, modes)

            self._cf = cf
            self._cf_timer = timer
            self.backend = "darwin-cfrunloop"
            return True
        except Exception:
            traceback.print_exc()
            return False

    @staticmethod
    def _load_core_foundation(ctypes_mod):
        path = ("/System/Library/Frameworks/CoreFoundation.framework"
                "/CoreFoundation")
        try:
            return ctypes_mod.CDLL(path)
        except OSError:
            pass
        import ctypes.util
        found = ctypes.util.find_library("CoreFoundation")
        if not found:
            return None
        try:
            return ctypes_mod.CDLL(found)
        except OSError:
            return None

    def _blocking_loop(self):
        """Last resort for platforms with no usable timer.

        This holds the main thread, so CLO is frozen for the duration.  It is
        bounded so a stray run cannot lock the application forever.
        """
        import time
        deadline = time.time() + 60 * 60
        while not self.stopped and time.time() < deadline:
            self.tick()
            time.sleep(TICK_MS / 1000.0)
        self.stop()

    def stop(self):
        self.stopped = True
        if self.timer_id and getattr(self, "_user32", None):
            try:
                # The timer belongs to our message window, so it has to be
                # killed on that window. KillTimer(None, id) only removes a
                # thread timer and leaves a window timer running, which
                # means an old bridge keeps ticking after being replaced.
                self._user32.KillTimer(getattr(self, "_hwnd", None),
                                       self.timer_id)
            except Exception:
                pass
            self.timer_id = None
        if getattr(self, "_hwnd", None) and getattr(self, "_user32", None):
            try:
                self._user32.DestroyWindow(self._hwnd)
            except Exception:
                pass
            self._hwnd = None
        if self._cf_timer and self._cf:
            try:
                self._cf.CFRunLoopTimerInvalidate(self._cf_timer)
                self._cf.CFRelease(self._cf_timer)
            except Exception:
                pass
            self._cf_timer = None
        for conn in list(self.clients):
            try:
                conn.close()
            except Exception:
                pass
        self.clients.clear()
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None
        try:
            if os.path.exists(STATE_FILE):
                os.remove(STATE_FILE)
        except Exception:
            pass
        print("[clo-mcp] bridge stopped after serving %d request(s)." % self.served)

    # -- per-tick work ----------------------------------------------------

    def tick(self):
        if self.stopped or self.sock is None:
            return
        # Proof the timer is firing. Without it there is no way to tell a
        # working timer from a blocking loop serving the same socket.
        self.ticks += 1
        self._accept()
        self._service()

    def _accept(self):
        while True:
            try:
                conn, _addr = self.sock.accept()
            except (BlockingIOError, OSError):
                return
            conn.setblocking(False)
            self.clients[conn] = b""

    def _service(self):
        if not self.clients:
            return
        readable, _, _ = select.select(list(self.clients), [], [], 0)
        for conn in readable:
            try:
                chunk = conn.recv(65536)
            except (BlockingIOError, OSError):
                continue
            if not chunk:
                self._drop(conn)
                continue
            buf = self.clients.get(conn, b"") + chunk
            if len(buf) > MAX_REQUEST_BYTES:
                self._reply(conn, {"ok": False, "error": "request too large"})
                self._drop(conn)
                continue
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if line.strip():
                    self._handle(conn, line)
            self.clients[conn] = buf

    def _handle(self, conn, line):
        request_id = None
        try:
            request = json.loads(line.decode("utf-8"))
            request_id = request.get("id")
            if request.get("token") != self.token:
                self._reply(conn, {"id": request_id, "ok": False,
                                   "error": "bad token"})
                return
            op_name = request.get("op")
            op = OPS.get(op_name)
            if op is None:
                self._reply(conn, {
                    "id": request_id, "ok": False,
                    "error": "unknown op %r; known ops: %s"
                             % (op_name, ", ".join(sorted(OPS))),
                })
                return
            started_op = time.time()
            result = op(request.get("params") or {})
            held_ms = (time.time() - started_op) * 1000.0
            self.served += 1
            params = request.get("params") or {}
            _record(op_name, params.get("function"), held_ms)
            self._reply(conn, {
                "id": request_id, "ok": True, "result": result,
                # Time this call held CLO's GUI thread.
                "ms": round(held_ms, 1),
            })
        except Exception as exc:
            # An op that failed part-way may have left a CLO progress bar
            # on screen, which presents as a frozen window. Take it down
            # before reporting, so one failed call cannot strand the UI.
            cleared = _clear_progress_bar()
            self._reply(conn, {
                "id": request_id,
                "ok": False,
                "error": "%s: %s" % (type(exc).__name__, exc),
                "traceback": traceback.format_exc(limit=8),
                "cleared": cleared or None,
            })

    def _reply(self, conn, payload):
        try:
            conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        except Exception:
            self._drop(conn)

    def _drop(self, conn):
        self.clients.pop(conn, None)
        try:
            conn.close()
        except Exception:
            pass


def _builtins_dict():
    return __builtins__ if isinstance(__builtins__, dict) else vars(__builtins__)


def main():
    store = _builtins_dict()
    previous = store.get(_SENTINEL)
    if previous is not None:
        print("[clo-mcp] replacing the listener already running in this CLO.")
        try:
            previous.stop()
        except Exception:
            traceback.print_exc()
        store.pop(_SENTINEL, None)

    bridge = Bridge()
    store[_SENTINEL] = bridge
    try:
        bridge.start()
    except Exception:
        store.pop(_SENTINEL, None)
        raise
    return bridge


if os.environ.get("CLO_MCP_NO_AUTOSTART") != "1":
    main()
