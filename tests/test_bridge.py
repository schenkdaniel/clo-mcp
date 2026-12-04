"""Protocol-level tests for the in-CLO bridge.

CLO itself is not here, so fake API modules are injected under the names the
bridge imports.  The listener is driven by calling ``tick()`` by hand, which is
exactly what CLO's event loop does through the Windows timer -- so this
exercises the real accept/parse/dispatch path, just with a different clock.
"""

import json
import os
import socket
import sys
import time
import types
import importlib.util
from pathlib import Path

import pytest

os.environ["CLO_MCP_NO_AUTOSTART"] = "1"

PLUGIN = Path(__file__).resolve().parents[1] / "plugin" / "clo_mcp_plugin.py"


class FakeState:
    """Mutable state behind the fake module's functions."""

    def __init__(self):
        self.moves = []
        self.outlines = {0: [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0]]}
        self.fail_on = None


def make_fake_pattern_api():
    """A genuine module object with functions in its ``__dict__``.

    This matters: ``ModuleType.__dir__`` reports only the module dict, so a
    ModuleType *subclass* with methods on the class would be invisible to the
    probe -- while real CLO modules hold plain functions in their dict.  The
    fake has to be shaped the same way or the probe test tests nothing.
    """
    state = FakeState()
    mod = types.ModuleType("pattern_api")

    def GetPatternCount():
        return 1

    def MovePatternPoint(pattern, point, x, y):
        if state.fail_on is not None and point == state.fail_on:
            raise RuntimeError("CLO refused point %d" % point)
        state.moves.append((pattern, point, x, y))
        pts = state.outlines.setdefault(pattern, [])
        while len(pts) <= point:
            pts.append([0.0, 0.0])
        pts[point] = [x, y]
        return None  # CLO really does return None here

    def GetPatternOutlinePoints(pattern):
        return state.outlines.get(pattern, [])

    def ExportOBJ(path):  # dialog-opening call, to prove it is refused
        raise AssertionError("should never be called")

    for fn in (GetPatternCount, MovePatternPoint, GetPatternOutlinePoints,
               ExportOBJ):
        setattr(mod, fn.__name__, fn)
    mod._state = state
    return mod, state


@pytest.fixture
def plugin(monkeypatch):
    fake, state = make_fake_pattern_api()
    monkeypatch.setitem(sys.modules, "pattern_api", fake)
    spec = importlib.util.spec_from_file_location("clo_mcp_plugin_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, mod)
    spec.loader.exec_module(mod)
    mod._fake = state
    return mod


@pytest.fixture
def bridge(plugin, tmp_path, monkeypatch):
    """A bound listener on an ephemeral port, driven by hand."""
    monkeypatch.setattr(plugin, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(plugin, "STATE_FILE", str(tmp_path / "bridge.json"))
    monkeypatch.setenv("CLO_MCP_PORT", "0")
    b = plugin.Bridge()
    b._bind()
    b._write_state()
    yield b
    b.stop()


# A generous wall-clock budget. The bridge answers in one tick, so this is
# only ever reached when something is wrong -- but CI runners are contended
# and a short socket timeout here reads as "no reply" when the real answer is
# "not yet", which makes the suite flaky on exactly one platform.
REPLY_BUDGET_S = 15.0


def pump_until(bridge, conn, want_lines=1, budget=REPLY_BUDGET_S):
    """Tick the bridge and collect complete reply lines, or time out.

    Non-blocking reads with a wall-clock deadline rather than a socket
    timeout: a socket timeout firing is not evidence that no reply is coming,
    just that none had arrived yet.
    """
    conn.setblocking(False)
    deadline = time.monotonic() + budget
    buf = b""
    while time.monotonic() < deadline:
        bridge.tick()
        try:
            chunk = conn.recv(1 << 20)
        except (BlockingIOError, InterruptedError):
            chunk = b""
        except OSError:
            break
        if chunk:
            buf += chunk
        lines = [l for l in buf.split(b"\n") if l.strip()]
        if len(lines) >= want_lines:
            return lines
        time.sleep(0.002)
    return [l for l in buf.split(b"\n") if l.strip()]


def ask(bridge, op, params=None, token=None):
    """Send one request and pump ticks until the reply lands."""
    conn = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
    try:
        payload = {
            "id": "t1",
            "token": bridge.token if token is None else token,
            "op": op,
            "params": params or {},
        }
        conn.sendall((json.dumps(payload) + "\n").encode())
        lines = pump_until(bridge, conn, want_lines=1)
        assert lines, f"no reply to {op!r} within {REPLY_BUDGET_S}s"
        return json.loads(lines[0].decode())
    finally:
        conn.close()


def test_state_file_carries_port_and_token(bridge, plugin):
    with open(plugin.STATE_FILE) as fh:
        state = json.load(fh)
    assert state["port"] == bridge.port
    assert state["token"] == bridge.token
    assert state["protocol"] == plugin.PROTOCOL_VERSION
    assert state["pid"] == os.getpid()


def test_bind_reports_the_port_it_actually_got(bridge):
    assert bridge.port > 0
    assert bridge.sock.getsockname()[1] == bridge.port


def test_ping_reports_available_modules(bridge):
    reply = ask(bridge, "ping")
    assert reply["ok"] is True
    assert "pattern_api" in reply["result"]["modules"]


def test_bad_token_is_refused(bridge):
    reply = ask(bridge, "ping", token="wrong")
    assert reply["ok"] is False and reply["error"] == "bad token"


def test_unknown_op_lists_the_known_ones(bridge):
    reply = ask(bridge, "nonsense")
    assert reply["ok"] is False
    assert "move_points" in reply["error"]


def test_probe_reports_the_live_surface(bridge):
    reply = ask(bridge, "probe")
    surface = reply["result"]["surface"]
    assert "GetPatternCount" in surface["pattern_api"]
    assert reply["result"]["function_count"] >= 3


def test_call_invokes_a_real_function(bridge):
    reply = ask(bridge, "call",
                {"module": "pattern_api", "function": "GetPatternCount"})
    assert reply["result"] == 1


def test_dialog_opening_calls_are_refused_with_the_alternative(bridge):
    reply = ask(bridge, "call",
                {"module": "pattern_api", "function": "ExportOBJ", "args": ["/tmp/x"]})
    assert reply["ok"] is False
    assert "modal dialog" in reply["error"]
    assert "ExportOBJW" in reply["error"]


def test_missing_function_is_named(bridge):
    reply = ask(bridge, "call",
                {"module": "pattern_api", "function": "NoSuchThing"})
    assert reply["ok"] is False and "does not exist in this build" in reply["error"]


def test_unknown_module_is_refused(bridge):
    reply = ask(bridge, "call", {"module": "os", "function": "system"})
    assert reply["ok"] is False and "unknown module" in reply["error"]


def test_move_points_applies_and_reads_back(bridge, plugin):
    reply = ask(bridge, "move_points", {"moves": [
        {"pattern": 0, "point": 0, "x": 1.0, "y": 2.0},
        {"pattern": 0, "point": 1, "x": 3.0, "y": 4.0},
    ]})
    res = reply["result"]
    assert res["applied"] == 2 and res["errors"] == []
    assert res["read_back"] is True
    assert res["outlines"]["0"][0] == [1.0, 2.0]
    assert plugin._fake.moves == [(0, 0, 1.0, 2.0), (0, 1, 3.0, 4.0)]


def test_move_points_stops_at_the_first_refusal(bridge, plugin):
    plugin._fake.fail_on = 1
    reply = ask(bridge, "move_points", {"moves": [
        {"pattern": 0, "point": 0, "x": 1.0, "y": 1.0},
        {"pattern": 0, "point": 1, "x": 2.0, "y": 2.0},
        {"pattern": 0, "point": 2, "x": 3.0, "y": 3.0},
    ]})
    res = reply["result"]
    assert res["applied"] == 1
    assert len(res["errors"]) == 1
    assert "CLO refused point 1" in res["errors"][0]["error"]
    # The third move must not have been attempted.
    assert all(m[1] != 2 for m in plugin._fake.moves)


def test_batch_stops_on_error_by_default(bridge):
    reply = ask(bridge, "batch", {"calls": [
        {"module": "pattern_api", "function": "GetPatternCount"},
        {"module": "pattern_api", "function": "NoSuchThing"},
        {"module": "pattern_api", "function": "GetPatternCount"},
    ]})
    res = reply["result"]
    assert res["completed"] == 2 and res["requested"] == 3
    assert res["results"][1]["ok"] is False


def test_batch_can_be_told_to_continue(bridge):
    reply = ask(bridge, "batch", {"stop_on_error": False, "calls": [
        {"module": "pattern_api", "function": "NoSuchThing"},
        {"module": "pattern_api", "function": "GetPatternCount"},
    ]})
    assert reply["result"]["completed"] == 2


def test_exec_escape_hatch_returns_result(bridge):
    reply = ask(bridge, "exec",
                {"source": "result = pattern_api.GetPatternCount() * 7"})
    assert reply["result"] == 7


def test_exec_error_comes_back_with_a_traceback(bridge):
    reply = ask(bridge, "exec", {"source": "result = 1/0"})
    assert reply["ok"] is False
    assert "ZeroDivisionError" in reply["error"]
    assert "traceback" in reply


def test_oversized_request_is_rejected_not_buffered(bridge, plugin, monkeypatch):
    """A client that never sends a newline must not grow the buffer forever."""
    monkeypatch.setattr(plugin, "MAX_REQUEST_BYTES", 128)
    conn = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
    try:
        conn.sendall(b"x" * 300)  # no newline, so it can never parse
        lines = pump_until(bridge, conn, want_lines=1)
        assert lines and b"too large" in lines[0]
        assert conn not in bridge.clients, "the connection should be dropped"
    finally:
        conn.close()


def test_two_requests_on_one_connection(bridge):
    conn = socket.create_connection(("127.0.0.1", bridge.port), timeout=5)
    try:
        for _ in range(2):
            conn.sendall((json.dumps({
                "id": "x", "token": bridge.token,
                "op": "ping", "params": {}}) + "\n").encode())
        lines = pump_until(bridge, conn, want_lines=2)
        assert len(lines) == 2, f"expected two replies, got {len(lines)}"
    finally:
        conn.close()


def test_tick_is_cheap_when_nothing_is_waiting(bridge):
    for _ in range(500):
        bridge.tick()
    assert bridge.served == 0


def test_stop_removes_the_state_file(bridge, plugin):
    path = plugin.STATE_FILE
    assert os.path.exists(path)
    bridge.stop()
    assert not os.path.exists(path)


# ---- platform routing for the event-loop timer ---------------------------

def test_timer_backend_is_chosen_by_platform(plugin, monkeypatch):
    """The timer is the one genuinely platform-specific piece.

    Windows gets a WM_TIMER on the message queue, macOS a CFRunLoopTimer on
    the main run loop; both are delivered by Qt's own event dispatcher.
    Neither can be exercised on Linux, so this pins the routing.
    """
    b = plugin.Bridge()
    calls = []
    monkeypatch.setattr(b, "_start_timer_windows",
                        lambda: calls.append("win") or True)
    monkeypatch.setattr(b, "_start_timer_macos",
                        lambda: calls.append("mac") or True)

    monkeypatch.setattr(plugin.sys, "platform", "win32")
    assert b._start_timer() is True
    monkeypatch.setattr(plugin.sys, "platform", "darwin")
    assert b._start_timer() is True
    assert calls == ["win", "mac"]


def test_unsupported_platform_falls_back_rather_than_pretending(plugin, monkeypatch):
    b = plugin.Bridge()
    monkeypatch.setattr(plugin.sys, "platform", "linux")
    assert b._start_timer() is False
    assert b.backend == "none"


def test_macos_timer_declines_cleanly_when_core_foundation_is_absent(
    plugin, monkeypatch
):
    """On a machine without CoreFoundation this must return False, not raise --
    a raising timer setup would take the whole bridge down on startup."""
    monkeypatch.setattr(plugin.Bridge, "_load_core_foundation",
                        staticmethod(lambda _ctypes: None))
    b = plugin.Bridge()
    assert b._start_timer_macos() is False


def test_ping_reports_platform_and_backend(bridge):
    reply = ask(bridge, "ping")
    assert "platform" in reply["result"]
    assert "backend" in reply["result"]


def test_stop_is_safe_with_no_timer_running(plugin):
    b = plugin.Bridge()
    b.stop()  # never started; must not raise
    assert b.stopped is True
