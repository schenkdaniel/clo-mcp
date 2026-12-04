"""Reading the scene out of CLO.

Every read is batched into as few round trips as the data dependencies allow:
one to learn how many pieces there are, one for everything about them.  A
round trip costs a bridge tick, and a 40-piece garment read one call at a time
would be hundreds of ticks of latency for no reason.

Reads use ``stop_on_error=False`` deliberately: one piece CLO refuses to
describe should not cost us the other thirty-nine.  What could not be read is
recorded on the piece instead of raised.
"""

from __future__ import annotations

from typing import Any, Sequence

from .capabilities import Capabilities
from .client import BridgeClient, BridgeError
from .models import Piece, Scene, build_piece, parse_on_body_details


def _call(module: str, function: str, *args: Any) -> dict[str, Any]:
    return {"module": module, "function": function, "args": list(args)}


def piece_count(client: BridgeClient) -> int:
    for fn in ("GetPatternCount", "GetPatternSize"):
        try:
            got = client.call("pattern_api", fn)
        except BridgeError:
            continue
        if isinstance(got, int):
            return got
    raise BridgeError(
        "could not read the pattern count; neither GetPatternCount nor "
        "GetPatternSize is available in this CLO build"
    )


def read_scene(
    client: BridgeClient,
    caps: Capabilities,
    indices: Sequence[int] | None = None,
) -> Scene:
    """Assemble a Scene for the given pieces, or all of them."""
    caps.require("read_pieces")
    if indices is None:
        n = piece_count(client)
        indices = list(range(n))
    indices = list(indices)

    want_lines = caps.has("read_lines")
    want_seams = caps.has("seam_groups")
    want_body = caps.has("identify_on_body")

    calls: list[dict[str, Any]] = []
    layout: list[tuple[int, str]] = []

    if want_body:
        calls.append(_call("pattern_api", "GetPatternOnBodyDetails"))
        layout.append((-1, "on_body"))

    for i in indices:
        calls.append(_call("pattern_api", "GetPatternOutlinePoints", i))
        layout.append((i, "outline"))
        calls.append(_call("pattern_api", "GetPatternPieceName", i))
        layout.append((i, "name"))
        calls.append(_call("pattern_api", "GetPatternPieceFabricIndex", i))
        layout.append((i, "fabric"))
        if want_lines:
            calls.append(_call("pattern_api", "GetPatternLineInfo", i))
            layout.append((i, "lines"))
        if want_seams:
            calls.append(
                _call("pattern_api", "GetSeamlinePairGroupListInPattern", i)
            )
            layout.append((i, "seams"))

    results = client.batch(calls, stop_on_error=False)

    gathered: dict[int, dict[str, Any]] = {i: {} for i in indices}
    on_body: dict[int, dict[str, str]] = {}
    failures: list[str] = []

    for entry, (piece_index, field) in zip(results, layout):
        if not entry.get("ok"):
            failures.append(
                f"{field} for piece {piece_index}: {entry.get('error')}"
                if piece_index >= 0
                else f"{field}: {entry.get('error')}"
            )
            continue
        value = entry.get("result")
        if field == "on_body":
            try:
                on_body = parse_on_body_details(value)
            except (ValueError, TypeError) as exc:
                failures.append(f"on_body_details unparseable: {exc}")
            continue
        gathered[piece_index][field] = value

    pieces: list[Piece] = []
    for i in indices:
        data = gathered.get(i) or {}
        outline = data.get("outline")
        if not outline:
            failures.append(f"piece {i} has no readable outline; skipped")
            continue
        try:
            pieces.append(
                build_piece(
                    index=i,
                    outline_raw=outline,
                    line_info_raw=data.get("lines"),
                    name=str(data.get("name") or ""),
                    seam_groups=[int(g) for g in (data.get("seams") or [])],
                    on_body=on_body.get(i),
                    fabric_index=int(data.get("fabric", -1) or -1),
                )
            )
        except (ValueError, TypeError) as exc:
            failures.append(f"piece {i} could not be built: {exc}")

    scene = Scene(pieces=pieces, clo_version=caps.version)
    scene.notes.extend(failures)
    if not want_lines:
        scene.notes.append(
            "GetPatternLineInfo is unavailable in this build, so individual "
            "seams cannot be measured or located; seam-safety checks are "
            "limited to geometry."
        )
    if not want_body:
        scene.notes.append(
            "GetPatternOnBodyDetails is unavailable in this build, so pieces "
            "must be identified by name rather than by body region."
        )
    return scene
