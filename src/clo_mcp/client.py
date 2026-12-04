"""Talking to the bridge inside CLO."""

from __future__ import annotations

import json
import os
import socket
import time
from dataclasses import dataclass
from typing import Any

STATE_FILE = os.path.join(os.path.expanduser("~"), ".clo-mcp", "bridge.json")
DEFAULT_TIMEOUT = 30.0
# A simulation or a render legitimately takes a while.
LONG_TIMEOUT = 300.0

NOT_RUNNING = (
    "The CLO bridge is not running. In CLO, open the Plugin tab -> Plug-in "
    "Manager, add plugin/clo_mcp_plugin.py once, and launch it (on CLO V10 "
    "and later it then auto-loads at startup). Until then nothing here can "
    "reach CLO."
)

TIMED_OUT = (
    "CLO did not answer in {t:.0f}s. The usual cause is a modal dialog open in "
    "CLO -- while a dialog is up CLO stops servicing the bridge. Check the CLO "
    "window, dismiss anything waiting, and try again."
)


class BridgeError(RuntimeError):
    """Anything that stopped a request from completing."""


class BridgeUnreachable(BridgeError):
    """Nothing answered: CLO is closed, or the script is not running.

    Distinct from a request that reached the bridge and came back refused.
    Conflating the two produces exactly the wrong advice -- telling someone
    to restart a script that is running fine.
    """


class StalePlugin(BridgeError):
    """The bridge answered, but the script in CLO predates this server.

    Expected while iterating from a clone: pulling new code updates the
    server immediately, while the script inside CLO is whatever was loaded
    when it started.
    """


@dataclass
class BridgeState:
    port: int
    token: str
    protocol: int
    pid: int | None = None

    @staticmethod
    def read(path: str = STATE_FILE) -> "BridgeState":
        if not os.path.exists(path):
            raise BridgeUnreachable(NOT_RUNNING)
        try:
            with open(path) as fh:
                raw = json.load(fh)
            return BridgeState(
                port=int(raw["port"]),
                token=str(raw["token"]),
                protocol=int(raw.get("protocol", 0)),
                pid=raw.get("pid"),
            )
        except (OSError, ValueError, KeyError) as exc:
            raise BridgeError(
                f"the bridge state file at {path} is unreadable ({exc}). "
                "Re-launch the plugin in CLO to rewrite it."
            ) from exc


class BridgeClient:
    """One request at a time, over a fresh connection.

    The state file is re-read before every request because CLO restarting
    gives the bridge a new port and a new token, and a cached pair would fail
    in a way that looks like CLO being broken rather than simply restarted.
    """

    def __init__(self, state_file: str = STATE_FILE):
        self.state_file = state_file
        self._next_id = 0

    def available(self) -> bool:
        try:
            BridgeState.read(self.state_file)
            return True
        except BridgeError:
            return False

    def request(
        self, op: str, params: dict[str, Any] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Any:
        state = BridgeState.read(self.state_file)
        self._next_id += 1
        payload = {
            "id": f"r{self._next_id}",
            "token": state.token,
            "op": op,
            "params": params or {},
        }
        started = time.time()
        try:
            conn = socket.create_connection(("127.0.0.1", state.port), timeout=5)
        except OSError as exc:
            raise BridgeError(
                f"{NOT_RUNNING}\n\n(the state file points at port "
                f"{state.port}, but nothing is listening there: {exc})"
            ) from exc
        try:
            conn.settimeout(timeout)
            conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            line = self._read_line(conn, timeout, started)
        finally:
            try:
                conn.close()
            except OSError:
                pass

        try:
            reply = json.loads(line)
        except ValueError as exc:
            raise BridgeError(f"the bridge sent something unparseable: {exc}") from exc

        if not reply.get("ok"):
            detail = reply.get("error", "no reason given")
            if reply.get("traceback"):
                detail = f"{detail}\n{reply['traceback']}"
            # The bridge answered, so it is alive. It just does not know
            # this op, which means the script loaded in CLO is older than
            # this server.
            if detail.startswith("unknown op"):
                raise StalePlugin(
                    f"the Claude Bridge script running in CLO is older than "
                    f"this server and does not support this operation "
                    f"({detail.splitlines()[0]}). Run clo_bridge_setup, then "
                    f"in CLO click Plugins -> Plug-in -> Claude Bridge again "
                    f"to load the new script."
                )
            raise BridgeError(detail)
        return reply.get("result")

    def _read_line(self, conn: socket.socket, timeout: float, started: float) -> str:
        buf = b""
        while b"\n" not in buf:
            remaining = timeout - (time.time() - started)
            if remaining <= 0:
                raise BridgeUnreachable(TIMED_OUT.format(t=timeout))
            conn.settimeout(remaining)
            try:
                chunk = conn.recv(1 << 20)
            except socket.timeout as exc:
                raise BridgeUnreachable(TIMED_OUT.format(t=timeout)) from exc
            except OSError as exc:
                raise BridgeUnreachable(f"the connection to CLO dropped: {exc}") from exc
            if not chunk:
                raise BridgeError(
                    "CLO closed the connection without answering. If CLO is "
                    "still open, the bridge may have been stopped or replaced."
                )
            buf += chunk
        return buf.split(b"\n", 1)[0].decode("utf-8")

    # -- convenience ------------------------------------------------------

    def call(self, module: str, function: str, *args: Any, timeout: float = DEFAULT_TIMEOUT) -> Any:
        return self.request(
            "call", {"module": module, "function": function, "args": list(args)},
            timeout=timeout,
        )

    def batch(self, calls: list[dict[str, Any]], stop_on_error: bool = True,
              timeout: float = LONG_TIMEOUT) -> list[dict[str, Any]]:
        res = self.request(
            "batch", {"calls": calls, "stop_on_error": stop_on_error},
            timeout=timeout,
        )
        return res["results"]
