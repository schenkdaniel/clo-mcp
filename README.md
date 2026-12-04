# clo-mcp

Tell Claude what is wrong with how a garment fits, and it edits the pattern in
CLO 3D.

> **"the legs are too wide below the knee, take 20mm out of each"**
>
> Claude finds the leg panels, measures them, works out which points to move,
> checks the change will not break any seam, saves a restore point, makes the
> edit, confirms it actually landed, re-runs the simulation and shows you the
> result.

You watch all of it happen in CLO as it works.

---

## What you need

- **Windows or macOS** — this runs alongside CLO on the same machine
- **CLO 3D**, with your own licence
- **Claude Desktop** — [download here](https://claude.ai/download)

That is it. You do not need to know how to code, and you do not need to use a
terminal.

## Setting it up

### Step 1 — install the extension

1. Download **`clo-mcp.mcpb`** from the
   [Releases page](https://github.com/schenkdaniel/clo-mcp/releases).
2. In Claude Desktop, go to **Settings → Desktop app** and click **Manage**
   next to **Extensions**. On the older settings layout it is just
   **Settings → Extensions**.
3. Click **Advanced settings**, and find the **Extension Developer** section.
4. Click **Install Extension…**, pick the `clo-mcp.mcpb` you downloaded, and
   follow the prompts.

> Double-clicking the file works only if your installer registered `.mcpb`
> with the operating system, and often it has not — Windows will just ask
> which app to open it with. Use the steps above instead; they always work.

To check it took, click the **+** below the chat box and look under
**Connectors**.

### Step 2 — connect CLO

Open CLO 3D, then in Claude Desktop just type:

> set up the CLO bridge

Claude copies a small file into your **Documents** folder and registers it
with CLO for you, then tells you the one menu item to click. If it cannot
register it automatically it falls back to talking you through CLO's Plug-in
Manager, with the exact path to paste.

When that is done, type:

> check the CLO connection

**Each time you open CLO, click Plugins → Plug-in → Claude Bridge once.**
Registering the plug-in is a one-time job and the menu entry comes back every
launch, but CLO does not run the script by itself — the bridge is not
listening until you click it. If Claude says the bridge is not running, that
click is almost always what is missing.

## Using it

### Start from what CLO ships

Ask Claude:

> what's in the CLO library?

A full CLO install ships around **300 modular blocks** and a handful of
avatars — on CLO 2026.2: Men, Women and Kids, each with Button-Downs, Basic
Shirts, Polos, Jackets and Bottoms. It ships no finished garment files, so
the blocks are the starting point. They are professionally drafted and
already sewn, which makes modifying one both easier and better than building
a pattern from measurements:

> what blocks are in Men / Bottoms?

> open the men's trouser front and back, and make them baggy

If the library comes back empty, CLO has not been granted disk access — its
own library window will be empty too. That is a system setting, not something
this can fix.

### Then change the fit


Open a project in CLO and describe the problem in plain language:

> the thigh is too tight, let it out 15mm but leave the waist alone

> these jeans are too wide all the way down — take an inch off each leg

> measure the front panel for me

> what pieces are in this project?

### Drafting from measurements

Only when nothing in the library is close. Claude can draft a bodice, sleeve
and the blocks below from body measurements — useful for a figure CLO's
avatars do not match, such as a game character, or a garment CLO does not
ship. It is a starting block, not a fitted pattern; the proportions are
standard approximations and a designer will want to move them.

Every draft is checked before it is created: all four seams have to match, the
sleeve cap is fitted to the armscye by measurement rather than by a guessed
constant, and an impossible request is refused with the reason. Ask for a wide
sleeve on a high armhole and it will tell you to lower the armhole rather than
hand you a sleeve that cannot be set.

Two things worth knowing:

**Nothing changes until you say so.** When you ask for a fit change, Claude
first shows you what it would do — the width at several heights, before and
after — and waits. Nothing has touched your file at that point.

**It saves a restore point before every edit.** If you dislike the result, ask
Claude to restore the checkpoint. It also saves before opening anything into a
project with unsaved changes — partly to protect the work, and partly because
CLO puts up a modal save prompt in that case, and while that dialog is open
CLO stops answering the connection entirely.

**It keeps CLO's view on what it changed.** Anything that alters the scene is
followed by a zoom-to-fit, because a pattern imported off-screen looks
exactly like a pattern that failed to import.

## If something goes wrong

| What you see | What it means |
|---|---|
| Windows asks which app to open the `.mcpb` with | Nothing is registered for that file type. Install it from inside Claude Desktop instead — see step 1. |
| "The CLO bridge is not running" | Usually you have reopened CLO and not clicked the plug-in yet: **Plugins → Plug-in → Claude Bridge**. If it is not in that menu at all, ask Claude to set up the bridge again. |
| "CLO did not answer in 30s" | Something is waiting for a click inside CLO — usually a save prompt. Switch to CLO, answer it, and try again. Nothing here can dismiss it: while a dialog is open CLO ignores the connection completely. |
| "This CLO build cannot do what that needs" | Your CLO is too old for pattern editing. Claude will tell you which version added what. CLO 2026.2 or newer is what you want. |
| Claude says the edit did not land | CLO ignored it. Your file is untouched and the restore point is named in the reply. Nothing is broken. |
| It refuses a change | It found a real problem — a seam that would not close, or more width taken out than the piece has. Ask it to explain. |

Anything else, [open an issue](https://github.com/schenkdaniel/clo-mcp/issues)
and say what you asked for and what came back.

---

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

- The macOS event-loop timer (`CFRunLoopTimer` on the main run loop) is the
  counterpart of the Windows one and rests on Qt's Cocoa dispatcher being
  built on CFRunLoop. The routing is tested; the timer itself has not been
  run on a Mac yet.
- Side classification splits on the piece's vertical centreline, which is
  right for an upright panel (trouser leg, bodice front, sleeve) and wrong for
  a piece that wraps back on itself.
- Width changes only, so far. Length, rise and dart changes are not
  implemented.
- The grading path (`SetPatternPointsGradingPositionOffsets`, V11.0.1) is
  detected but not yet used; point moves are the current mechanism.

---

# For developers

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

## Tools

| Tool | What it does |
|---|---|
| `clo_status` | bridge health, CLO version, capability report |
| `clo_scene` | pieces with names, body regions, extents, seam groups |
| `clo_measure` | widths down a piece and every seam length |
| `clo_library` | what this CLO install ships: garments, blocks, avatars |
| `clo_open_library_item` | open a bundled garment or block by name |
| `clo_plan_fit_change` | propose one edit and check it — **touches nothing** |
| `clo_plan_garment_change` | several edits at once, composed into one checked plan |
| `clo_draft_block` | draft a trouser or bodice block from measurements |
| `clo_apply_plan` | commit a plan, then prove it landed |
| `clo_checkpoint` / `clo_restore` | restore points, since the API has no undo |
| `clo_simulate` | run the cloth sim |
| `clo_look` | snapshot the 3D and 2D windows, pictures returned inline |
| `clo_api_search` | search the functions your build actually has |
| `clo_run_python` | escape hatch, modules pre-imported |

Editing is deliberately two calls. A plan comes back with the predicted widths
before and after and a list of violations; nothing reaches CLO until you call
`clo_apply_plan`.

## Install from source

```bash
git clone https://github.com/schenkdaniel/clo-mcp
cd clo-mcp
pip install -e .
```

Register `plugin/clo_mcp_plugin.py` in CLO: **Plugin** tab -> **Plug-in
Manager** -> **+ ADD**. On CLO V10.0.0+ registered Python plug-ins auto-load
at startup.

**Claude Code:**

```bash
claude mcp add clo3d -- clo-mcp
```

CLO's Plug-in Manager takes `.py` on both platforms (alongside `.dll` on
Windows and `.dylib` on macOS). Python plug-in menu registration on macOS was
broken until CLO API V9.1.0 fixed it, so on macOS you want that or newer.

**Claude Desktop, by hand** (the `.mcpb` bundle is the easier route):
Settings -> Developer -> Edit Config. Find your interpreter with
`python -c "import sys; print(sys.executable)"`, then:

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

A note on long calls: a simulation or a render can take minutes, and some
clients time a tool call out sooner than the server does. If a
`clo_simulate` appears to fail while CLO is visibly still working, that is a
client timeout rather than a failure -- the result will be there once CLO
settles.

Prefer the `python -m` form over the `clo-mcp.exe` entry point: it has no dependency on
PATH, which is where Windows setups usually come unstuck. Check it starts
before wiring it in with `python -m clo_mcp.server` — it should sit there
silently, which is correct for an stdio server. `ModuleNotFoundError: mcp`
means the install did not take; `ModuleNotFoundError: clo_mcp` means you are
in the wrong Python.

On macOS the config lives at
`~/Library/Application Support/Claude/claude_desktop_config.json`, and
`python3` is usually the right interpreter name.

**On Windows, install into Windows Python, not WSL.** The bridge listens on
Windows' loopback and writes its token to your Windows home directory, so a
server under WSL will not find it.

**Not claude.ai.** Custom connectors on the website are brokered from
Anthropic's cloud and need a public HTTPS URL on port 443. This has to run on
the same machine as CLO, so there is nothing for the website to connect to.
Exposing it publicly would hand anyone who found it arbitrary Python
execution inside your CLO. Don't.

## Building and releasing the bundle

```bash
python scripts/build_bundle.py      # -> dist/clo-mcp.mcpb
```

Or with the official tool, `npx @anthropic-ai/mcpb pack`. The bundle uses the
`uv` server type, so dependencies resolve on first run and the user needs no
Python install of their own.

Releases are cut by pushing a version tag. CI runs the tests, builds the
bundle and attaches it, which is what makes the download link in step 1
work:

```bash
git tag v0.1.0 && git push origin v0.1.0
```

The tag must match `version` in `manifest.json` or the workflow stops:
Claude Desktop will not offer an update unless that version is bumped, so a
release whose manifest still says the old number is a silent no-op for
every existing install.

## Development

```bash
pip install -e '.[dev]'
pytest
```

219 tests. None need CLO; ten of them need the MCP SDK and skip without it.

The SDK renamed its server class between versions -- 1.x has
`mcp.server.fastmcp.FastMCP`, 2.x has `mcp.server.mcpserver.MCPServer` --
so `clo_mcp/_sdk.py` finds either, and both are allowed in the dependency
range rather than pinning anyone to an old SDK. `tests/test_server.py`
imports the entry point and checks every tool's schema builds, which is the
test that catches this class of breakage. The geometry, invariants and planner are
pure functions, and the bridge and full tool stack are tested against fakes —
including a fake that reports success while silently ignoring every edit,
which is the failure mode that matters most.

Architecture and the reasoning behind it:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
CLO API traps and version history: [docs/CLO_API_NOTES.md](docs/CLO_API_NOTES.md).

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

## Making a garment from nothing

`clo_draft_garment` drafts a whole garment from the loaded avatar's
measurements, creates the pieces, sews them, puts them on the body, drapes
them and reports whether the result stayed on. It knows a brief, skirt, top,
dress, shorts and trousers, under everyday names (thong, miniskirt, tee,
slip dress, jeans, leggings), and takes a designer's words as `style`:

    clo_draft_garment("jeans", style="baggy lowrise with slight barrel S twist")
    clo_redraft(style="mid rise")            # change one thing, keep the rest
    clo_redraft(options={"twist_mm": 30})    # or by number
    clo_undo()

`clo_vocabulary` lists what each word sets. `clo_build_garment` takes a
garment described piece by piece, for anything the recipes do not cover,
and runs the same checks. `clo_history` shows what has been done.

## Developing against a clone

Running from a clone instead of an installed `.mcpb` means a `git pull` and
a Claude Desktop restart picks up new code, with no rebuild or reinstall.

### 1. Clone it

```powershell
git clone https://github.com/schenkdaniel/clo-mcp.git
cd clo-mcp
```

### 2. Find what you have

```powershell
py -0p                 # every installed Python, with full paths
where.exe uv           # uv, if you have it
```

`uv` is the better choice: it installs the `mcp` dependency itself from
`pyproject.toml`, and it is what the bundle uses, so behaviour matches what
other people get. `winget install astral-sh.uv` if it is missing.

**It must be a Windows Python or uv, not one inside WSL.** The bridge
hands off through a file in your Windows user profile and a socket on
Windows `localhost`; WSL has its own filesystem and its own network
namespace, so a WSL interpreter will not find CLO. Anything under
`/mnt/c/...` or reported by `wsl` is the wrong one.

Avoid `C:\Users\<you>\AppData\Local\Microsoft\WindowsApps\python.exe`
as well. That is a Store stub, not an interpreter.

### 3. Point Claude Desktop at it

With `uv` (recommended):

```json
{
  "mcpServers": {
    "clo": {
      "command": "uv",
      "args": ["run", "--directory", "C:\\path\\to\\clo-mcp", "entry.py"]
    }
  }
}
```

With a Python interpreter directly — run
`<that python.exe> -m pip install "mcp>=1.2,<3"` first:

```json
{
  "mcpServers": {
    "clo": {
      "command": "C:\\Users\\you\\AppData\\Local\\Programs\\Python\\Python313\\python.exe",
      "args": ["C:\\path\\to\\clo-mcp\\entry.py"]
    }
  }
}
```

Backslashes must be doubled in JSON, or use forward slashes.

### 4. Mind which config file the app actually reads

Settings -> Developer -> Edit Config opens the file, but on a Windows
install from `claude.ai/download` the app is packaged as MSIX, which
virtualises `%APPDATA%`. The button can open a file the app never reads,
and then the server silently never appears -- no error, no log.

Check both:

```powershell
$plain = "$env:APPDATA\Claude\claude_desktop_config.json"
$msix  = "$env:LOCALAPPDATA\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Roaming\Claude\claude_desktop_config.json"
foreach ($p in @($plain, $msix)) {
  if (Test-Path $p) { "FOUND   $p" } else { "absent  $p" }
}
```

If both exist, the one under `Packages\...` is the one that counts. Edit
that, restart Claude Desktop fully, and `clo_status` should answer.

### 5. Iterating

```powershell
git pull
```

Then restart Claude Desktop for anything under `src/`.

A change under `plugin/` needs one more step, because **CLO caches the
plug-in script after its first load**. Clicking the menu entry again
re-runs the cached module, not the file on disk. Use
`Plugins -> Refresh Plug-in` first, then `Plugins -> Plug-in -> Claude
Bridge`. `clo_status` reports `plugin_version`, so you can confirm which
one is actually loaded rather than assuming.

Registering the plug-in from the clone (`<repo>\plugin\clo_mcp_plugin.py`)
rather than a copy means a pull is all that reaches CLO. Note that the
registration does not always survive a CLO restart: if `Plugins -> Plug-in`
is greyed out, add it again through Plug-in Manager.
