# Architecture

```
Claude ──stdio──▶ clo_mcp.server ──▶ operations ──▶ client
                                         │             │
                              planner / topology    TCP + token
                                 (pure, tested)        │
                                                       ▼
                                        plugin/clo_mcp_plugin.py
                                            (inside CLO)
                                                       │
                                                  CLO Python API
```

## The event-loop problem

This is the thing every CLO integration has to solve, and it dictates the
shape of the rest.

CLO's embedded Python cannot serve requests in the background:

- a thread started from a script is frozen the moment that script returns, so
  a listener on a thread answers exactly nothing;
- a polling loop on the main thread freezes CLO's entire interface;
- there are no Qt bindings available to hang a timer off.

So we ask the OS for a timer and let **CLO's own event loop** deliver it. Qt
builds its event dispatcher on the native one, which gives a way in on both
platforms:

- **Windows** — `SetTimer` with a null window posts `WM_TIMER` to the thread's
  message queue, and Qt's dispatcher calls our callback while pumping
  messages.
- **macOS** — a `CFRunLoopTimer` added to the main run loop in the common
  modes. Qt's Cocoa dispatcher runs on CFRunLoop, so the timer fires as Qt
  processes events.

Every request therefore runs on the main thread, between UI events. CLO stays
usable, and you can watch pattern pieces move as the work happens.

Two consequences worth knowing:

- The callback object — `TIMERPROC` or `CFRunLoopTimerCallBack` — must outlive
  the function that created it or Python collects it and the next tick jumps
  into freed memory.
- Nothing may escape the callback. An exception crossing a C frame is not
  recoverable, so `tick()` is wrapped unconditionally.

Elsewhere there is a bounded blocking loop, which freezes CLO while it runs
and says so loudly. CLO ships for Windows and macOS only, so that path exists
for completeness rather than for use.

## Thin bridge, fat server

The plugin is a generic authenticated RPC — `ping`, `probe`, `call`, `batch`,
`move_points`, `exec` — and nothing else. All the pattern reasoning lives in
the MCP server.

This is the opposite of the other servers, which bake a typed handler per
operation into the plugin (one has 170). The split matters in practice:
changing the planner means restarting the MCP server, not restarting CLO and
re-registering a plugin. It also means the interesting logic is ordinary
Python that can be unit-tested without CLO anywhere near it.

`batch` exists because a round trip costs a tick. A 200-point edit done one
call at a time would be ten seconds of latency; batched it is one tick, and
CLO does not repaint midway through a half-finished pattern.

## Capability gating, not version sniffing

CLO's published docs do not match every shipped binary — one audit found 25
functions present but undocumented and one documented but absent. So `probe`
reports the live surface via `dir()` and `capabilities.py` gates features on
what is actually there. When something is missing, the error names the CLO
release that introduced it rather than failing obscurely.

This is also why the package works at all on a 2025-era build: it loses the
geometry readers and says so, instead of crashing.

## Why width changes move points horizontally

A width change is a statement about a body circumference at a given height.
Moving points horizontally keeps every point at the height it started at,
which preserves rise, inseam height, notch levels and the vertical position of
every seam intersection for free.

It has a stronger consequence. Shifting a whole side chain by the same amount
is a *pure translation* of that chain, so its length does not change at all —
not approximately, exactly. A uniform narrowing cannot unmatch a seam. There
is a test asserting this to 1e-9.

Ramped changes do alter seam lengths, because different points move by
different amounts. That is when the seam checks earn their place.

Pushing points along the outline normal instead would change every seam length
and shift notches off their body levels.

## The invariants layer

CLO will move a point anywhere you ask and will not mention the consequences.
Two passes guard against that.

**`check_plan`** runs on predicted geometry, before anything touches CLO:
frozen points, stale references, self-intersection, edge collapse, orientation
flip, width exhaustion, declared fixed lengths, seam-length equality, mirror
symmetry.

**`verify_applied`** runs on geometry re-read from CLO afterwards. This is not
belt-and-braces: a great many CLO setters return `None` whether or not they
did anything — `SetPatternPieceFabricIndex` is the usual example — so the only
honest confirmation that an edit landed is to measure again.

### Seam equality is checked by delta, not by absolute length

CLO reports a line's true curved length. We can only sum chords between
outline points. The two differ by a bias that varies with how curved the line
is, so comparing absolutes would flag every curved seam as broken.

What actually has to hold is that if one side of a seam grows by 4 mm, so does
the other. Comparing deltas survives any fixed measurement bias.

### Pairing is inferred, and says so

CLO exposes no getter for which segment is sewn to which. Two pieces sharing a
seam group are joined somewhere, and sewn segments have near-equal length, so
length is the only signal available. A pairing is `unique` when exactly one
candidate matched and `ambiguous` otherwise, and an ambiguous pairing
downgrades a would-be block to a warning — it is a question, not a fact.

A trouser leg is the honest worst case: outseam and inseam are near-identical
in length, so they genuinely cannot be told apart this way.

### Inside out is not self-intersection

Pull a panel in by more than its own width and the two side chains swap
places. The result is a perfectly simple polygon — no edge crosses any other —
so a self-intersection check passes it. The sign of the signed area is what
catches it.

This was found by a failing test, not by design.

### Width is sampled at every vertex height

Width varies with height, and a change that is comfortable at the hip can wipe
out the hem. Width is piecewise-linear between vertices, so its extremes sit
at vertex heights — sampling every vertex is exact and costs nothing at
pattern scale. Sampling a few fixed fractions, as the first version did,
misses the narrowest point.

## Index spaces

Outline points and lines live in **different index spaces**. `GetPatternLineInfo`
gives line endpoints as coordinates, not as point indices, so `line_point_span`
bridges them: snap the endpoints to the nearest vertices, then walk the ring in
whichever direction better matches the length CLO reported. CLO's own number
breaks the tie rather than an assumption about winding.

Point indices are **positional**, and `DeletePoint` / `DeleteLine` shift them.
Never cache an index across a structural edit. Every `PointMove` records the
position it was built against, and `check_plan` refuses a plan whose
assumptions have gone stale.
