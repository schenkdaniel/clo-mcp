# clo-mcp

Drive CLO 3D from Claude: describe a fit problem in words, get a pattern edit
that is checked before it touches your file.

```
"the legs are too wide below the knee, take 20mm out of each"
  -> finds the leg panels                      (GetPatternOnBodyDetails)
  -> measures them                             (GetPatternLineInfo, outline points)
  -> plans the point moves, ramped from the knee down
  -> checks seams still match, nothing inverts, no piece runs out of width
  -> saves a restore point
  -> applies, re-reads the geometry, proves every point landed
  -> simulates and sends back a snapshot
```

Windows. Needs your own CLO licence.

## Why another one

There are already six or so CLO MCP servers. They mostly cannot do the thing
above, for two reasons:

1. **They were built against CLO 2025.x.** The functions that let you read
   where a pattern's points *are* — `GetPatternOutlinePoints`,
   `GetPatternLineInfo`, `GetPatternOnBodyDetails` — only arrived in CLO API
   **V11.0.0 (Aug 2026)**. `MovePatternPoint` arrived in V8.0.3 and had a real
   bug until V9.0.0, which is why one server explicitly refuses to expose it.
   Without the readers you can only create pattern pieces, not edit them.
2. **They expose one thin tool per API call.** One has 170. That burns the
   model's attention, and anything unwrapped stays unreachable.

This one assumes V11, degrades honestly on older builds, and exposes a dozen
tools pitched at intents rather than at API calls.

The part none of the others have is the **invariants layer**. CLO will happily
move a point anywhere and will not mention that you just made the front
outseam 12 mm shorter than the back one. You find out when the seam refuses to
sew. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Install

```bash
git clone https://github.com/schenkdaniel/clo-mcp
cd clo-mcp
pip install -e .
```

Register the bridge inside CLO, once:

1. **Plugin** tab → **Plug-in Manager** → **+ ADD**
2. pick `plugin/clo_mcp_plugin.py`, name it, OK

On CLO **V10.0.0+** registered Python plug-ins auto-load at startup, so after
this you never paste a script again. On older builds, launch it from the
Plugin tab each session (or `Edit > Python Script`). You should see:

```
[clo-mcp] listening on 127.0.0.1:9877 (protocol 2)
[clo-mcp] CLO stays usable; requests run between UI events.
```

Then point Claude at it. Either surface works, because both run on your own
machine.

**Claude Code:**

```bash
claude mcp add clo3d -- clo-mcp
```

**Claude Desktop:** Settings -> Developer -> Edit Config, then add this and
restart Claude Desktop.

Find your interpreter first:

```cmd
python -c "import sys; print(sys.executable)"
```

```json
{
  "mcpServers": {
    "clo3d": {
      "command": "C:\\full\\path\\to\\python.exe",
      "args": ["-m", "clo_mcp.server"]
    }
  }
}
```

This form is the one to prefer: it has no dependency on PATH, which is where
Windows setups usually come unstuck. `pip install -e .` also creates a
`clo-mcp.exe` if you would rather point straight at that --

```json
{
  "mcpServers": {
    "clo3d": {
      "command": "C:\\path\\to\\your\\venv\\Scripts\\clo-mcp.exe"
    }
  }
}
```

-- and `where clo-mcp` will find it. If that prints nothing, its Scripts
folder is not on your PATH, so use the `python -m` form above rather than
fixing PATH.

Either way, check the server starts before wiring it in:

```cmd
python -m clo_mcp.server
```

It should sit there silently, which is correct -- it is an stdio server
waiting for a client. `ModuleNotFoundError: mcp` means the install did not
take; `ModuleNotFoundError: clo_mcp` means you are in the wrong Python.
Ctrl-C to quit.

**Not claude.ai.** Custom connectors on the website are brokered from
Anthropic's cloud and need a public HTTPS URL on port 443. This server has to
run on the same machine as CLO -- it talks to the bridge on `127.0.0.1` and
reads the token out of `~/.clo-mcp/bridge.json` -- so there is nothing for the
website to connect to. Exposing it publicly would hand anyone who found it
arbitrary Python execution inside your CLO. Don't.

**Install into Windows Python, not WSL.** CLO is a Windows application and the
bridge listens on Windows' loopback, writing its token to your Windows home
directory. A server running under WSL is in a different home directory and on
a different loopback, so it will not find the bridge.

Start with `clo_status` — it reports your CLO version, what it can do, and for
anything missing, which CLO release added it.

## Tools

| Tool | What it does |
|---|---|
| `clo_status` | bridge health, CLO version, capability report |
| `clo_scene` | pieces with names, body regions, extents, seam groups |
| `clo_measure` | widths down a piece and every seam length |
| `clo_plan_fit_change` | propose an edit and check it — **touches nothing** |
| `clo_apply_plan` | commit a plan, then prove it landed |
| `clo_checkpoint` / `clo_restore` | restore points, since the API has no undo |
| `clo_simulate` | run the cloth sim |
| `clo_look` | snapshot the 3D and 2D windows |
| `clo_api_search` | search the functions your build actually has |
| `clo_run_python` | escape hatch, modules pre-imported |

Editing is deliberately two calls. A plan comes back with the predicted widths
before and after and a list of violations; nothing reaches CLO until you call
`clo_apply_plan`.

## What it will refuse to do

All of these are caught before CLO is touched:

- **seam mismatch** — one side of a seam changing by more than the other
- **inside out** — a change bigger than the piece, which flips it without ever
  self-intersecting (so the obvious check misses it)
- **width exhausted** — measured at every vertex height, because a change
  that is fine at the hip can wipe out the hem
- **self-intersection** — the outline crossing itself
- **mirror asymmetry** — editing one of a mirrored pair and not the other
- **stale plan** — the geometry moved after the plan was built, which matters
  because point indices shift when points are deleted
- **silent failure** — CLO reporting success while changing nothing. Every
  edit is verified by re-reading the geometry, never by trusting the return
  value.

## Honest limits

CLO's, not this package's:

- **No headless mode, no CLI, no socket, no RPC.** CLO must be open and signed
  in on a real desktop session. Fine if you want to watch it work; not fine
  for a build server.
- **No getter for which segment is sewn to which**, no seam lengths, no notch
  data. Only which *seam groups* a piece belongs to. Pairings are therefore
  inferred from shared groups and matching lengths, and every pairing carries
  its confidence. A trouser outseam and inseam are near-identical in length,
  so that pairing is genuinely ambiguous and is reported as such rather than
  guessed at.
- **No undo through the API.** Hence checkpoints.
- **Modal dialogs stall the bridge.** Known dialog-opening calls are refused
  by name with the non-dialog variant suggested (`ExportOBJW`, not
  `ExportOBJ`).
- **Simulation is not deterministic** between runs. Don't read small drape
  differences as the effect of an edit; compare measurements.
- **Published docs don't match every build.** `clo_api_search` reads the live
  surface instead.

Mine:

- Side classification splits on the piece's vertical centreline, which is
  right for an upright panel (trouser leg, bodice front, sleeve) and wrong for
  a piece that wraps back on itself.
- Width changes only, so far. Length, rise and dart changes are not
  implemented.
- The grading path (`SetPatternPointsGradingPositionOffsets`, V11.0.1) is
  detected but not yet used; point moves are the current mechanism.

## Development

```bash
pip install -e '.[dev]'
pytest
```

91 tests, none of which need CLO. The geometry, invariants and planner are
pure functions, and the bridge and the full tool stack are tested against
fakes — including a fake that reports success while silently ignoring every
edit, which is the failure mode that matters most.

## Security

The bridge listens on 127.0.0.1 and requires a token written to
`~/.clo-mcp/bridge.json`. Anything that can read that file can run arbitrary
Python inside CLO as you — the same trust level as CLO's own scripting
console. Don't forward the port.

## Prior art and credit

This is an independent implementation, not a fork, but it stands on what
other people worked out first and it would be poor form not to say so:

- [`Ubani-Studio/clo3d-mcp`](https://github.com/Ubani-Studio/clo3d-mcp) —
  the original CLO MCP server that everything else descends from
- [`adriendelmas/clo3d-mcp-extended`](https://github.com/adriendelmas/clo3d-mcp-extended)
  and [`ttiimmaacc/mcp-for-clo3d`](https://github.com/ttiimmaacc/mcp-for-clo3d)
  — between them they established that the way to serve requests from inside
  CLO is a timer running on CLO's own event loop, the one genuinely hard
  problem here. This project reaches the same conclusion in its own code.
- [`benproj/clo-atelier`](https://github.com/benproj/clo-atelier) — the
  port-and-token handshake through a state file
- [`ZHOUCHENHAO1221/clo3d-python-bridge`](https://github.com/ZHOUCHENHAO1221/clo3d-python-bridge)
  — the most candid write-up of CLO's API traps anywhere, much of which is
  reflected in [docs/CLO_API_NOTES.md](docs/CLO_API_NOTES.md)
- [`olgakapito-jpg/clo3d-mcp`](https://github.com/olgakapito-jpg/clo3d-mcp) —
  a Windows named-pipe transport

## Licence

MIT — see [LICENSE](LICENSE).

Contains no CLO code and no part of the CLO SDK. Not affiliated with or
endorsed by CLO Virtual Fashion Inc., who own the CLO name. You need your own
CLO licence to use this.
