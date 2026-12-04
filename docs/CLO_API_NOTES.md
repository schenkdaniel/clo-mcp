# CLO API notes

Things worth knowing before writing against CLO's Python API. Collected from
CLO's own changelog and developer docs, plus the write-ups of other people who
have built bridges into CLO.

## Timeline of what matters for editing patterns

| Release | Date | What landed |
|---|---|---|
| V3.2.0 | Dec 2021 | `GetPatternPieceArea`, `GetLineLength`, bounding boxes |
| V4.0.0 | Jun 2022 | delete piece / line / point, flip, copy position |
| V8.0.3 | Aug 2025 | **`MovePatternPoint`**; `.py` files registerable as plug-ins |
| V9.0.0 | Sep 2025 | fixed `MovePatternPoint` also moving *selected* points |
| V9.1.1 | Mar 2026 | a further `MovePatternPoint` fix |
| V10.0.0 | May 2026 | Python plug-ins auto-load at startup |
| V10.0.2 | Jun 2026 | SDK moved to Qt 6.10.x — **C++ plugins must be rebuilt** |
| **V11.0.0** | **Aug 2026** | **`GetPatternOutlinePoints`, `GetPatternBaselinePoints`, `GetPatternInternalShapePoints`, `GetPatternLineInfo`, `GetIntersectionPoints`, `GetPatternOnBodyDetails`**, grading APIs |
| V11.0.1 | Oct 2026 | `SetPatternPointsGradingPositionOffsets`, `GetPatternGroupsBySeamlineConnectivity`, `AddSeamlinePairGroupPartial`, `FlipPatternNormal`, `gui_api`, `ExportThumbnail2D` |

The V11.0.0 row is the dividing line. Before it you can *create* pattern
pieces but not read where an existing one's points are, so you cannot edit a
garment you already have — which is why the servers written in 2025 cannot do
conversational fit changes.

## Shapes

- Coordinates are **millimetres, y up, in the pattern piece's own frame**
  (`CloApiPoint`) — before the piece is moved, rotated or flipped.
- `GetPatternOutlinePoints` → `list[list[float]]`. Some point-bearing calls
  carry a curve-type flag in a third slot (0 straight, 2 spline, 3 Bezier).
- `GetPatternLineInfo` → JSON with `lineCount`, `boundingBox` and `lines[]`,
  each carrying `lineIndex`, `length` (mm), `orientation`, `location`,
  `start`, `end`, `mid`, `midNorm`.
- `GetPatternOnBodyDetails` → JSON with `upperBody` and `lowerBody` arrays,
  each entry carrying `patternName`, `patternIndex`, `arrangementPosition`,
  `semanticLabel`, `bodyRegion`, `patternPosition`. This is how you identify
  a leg without parsing its name.

## Traps

**Signatures are not what you would guess, and getting one wrong is silent
until it is loud.** `ExportZPrjW` takes `(path, bCreateThumbnail)`, not
`(path)`; the one-argument call raises TypeError. That is how every restore
point in this package failed until a real CLO was put in front of it. There
is no `GetCLOVersion` either -- the version comes from `GetMajorVersion`,
`GetMinorVersion` and `GetPatchVersion`. Read `__doc__` off the bound
function before trusting an arity: CLO fills it in with the real signature.

**`GetPatternLineInfo` and `GetPatternOutlinePoints` use different y axes.**
Measured on CLO 2026.2.180: the x values agree exactly, but line coordinates
are mirrored against a per-piece constant, `y_line = C - y_outline`. Matching
a line endpoint to an outline vertex by proximity therefore matches on x
alone and produces nonsense. The two lists are in the same order, so line `i`
runs from outline point `i` to `i+1`, which is the mapping to use.

**`CheckZPRJForUnsavedChanges`** tells you whether the document is dirty.
Worth calling before any import: CLO shows a modal save prompt on a dirty
document, and a modal dialog stops the bridge dead. Saving with `ExportZPrjW`
clears the flag, so a checkpoint doubles as dialog avoidance.

**Silent failures.** Several setters return `None` whether they worked or not.
`SetPatternPieceFabricIndex` is the usual example; `SetFabricInformationW`
silently ignores `Weight` and `Thickness`. Read values back; never trust a
return.

**Modal dialogs stall any bridge.** While a dialog is open CLO stops servicing
external requests and calls time out with no recovery. Prefer the `W`
variants: `ExportOBJW(path, ImportExportOption())` not `ExportOBJ(path)`.
V11.0.0 removed direct `MessageBox` calls from `CloApi` error paths, which had
hung scripts in headless mode.

**Imports replace rather than add.** `ImportDXF` replaces the pattern set, so
a loop of imports keeps only the last file. `import_pattern_json` replaces the
whole scene, and graphics are not stored in that JSON.

**No undo worth relying on.** Save a project file as a restore point before
anything structural. Restoring a large scene can take minutes.

**Point indices are positional.** `DeletePoint` and `DeleteLine` shift them.
Re-read after any structural change.

**Lines and points are different index spaces.** Line endpoints come as
coordinates, not indices.

**No seam getter.** There is `GetSeamlinePairGroupListInPattern(patternIndex)`,
group names, and `GetPatternGroupsBySeamlineConnectivity` — but nothing
returns which segment is sewn to which, seam lengths, or notches. The docs
suggest diffing the group list before and after a call to learn a new seam's
index. `AddSeamlinePairGroupPartial` takes start/end ratios with no getter for
them.

**Fabric physics.** No function sets bending, stretch or shear individually;
the workaround is writing a `.jfab`/`.zfab` and loading it. Editing `fBuK`
there is ignored and recomputed from `fBuK_v2`.

**Simulation is non-deterministic** between runs.

**Docs drift from builds.** One audit of the surface counted 846 functions
across six modules, with 25 present but undocumented and one documented but
absent. Read the surface with `dir()` rather than trusting the documentation.

**C++ SDK is build-pinned.** A DLL works only with the exact CLO build it was
compiled against; using one from a different version can call the wrong
functions and crash. The Qt 6.10 migration in V10.0.2 forces a rebuild. This
is the main reason this project uses Python rather than the C++ SDK.

## No headless mode

There is no headless flag, no `clo --script`, no socket and no RPC. CLO must
be open, signed in, on a real desktop session. There are some headless export
paths referenced in the changelog, but no general entry point — which is why
every integration, including this one, is a listener running inside a live CLO
process.

## Modules

`pattern_api`, `fabric_api`, `import_api`, `export_api`, `utility_api`,
`rest_api`, plus `gui_api` from V11.0.1 (native CLO dialogs, tool windows and
dock panels from Python, no PySide6 needed — useful for showing progress
inside CLO itself).

`utility_api.RegisterPythonScript(path, menuPath)` registers a script under a
menu, and the Plug-in Manager accepts `.dll` and `.py` on Windows, `.dylib`
and `.py` on macOS.

## Sources

- CLO API changelog and API list — developer.clo3d.com
- `Ubani-Studio/clo3d-mcp`, `adriendelmas/clo3d-mcp-extended`,
  `ttiimmaacc/mcp-for-clo3d`, `benproj/clo-atelier`,
  `ZHOUCHENHAO1221/clo3d-python-bridge`, `olgakapito-jpg/clo3d-mcp`

## A responsive bridge does not mean CLO has no dialog up

Correcting an earlier note in this file. The import-on-dirty-document
finding was recorded as "a modal dialog stops CLO answering the bridge."
That is wrong, and the mistake matters because it was being used as a
dialog check.

On Windows the bridge runs on `SetTimer` with a TIMERPROC, which is
dispatched by *any* message loop that pumps `WM_TIMER` — including the
nested loop a modal dialog runs while it waits. So the bridge keeps
answering normally with a dialog on screen.

What actually blocks is the *call that opened the dialog*: it does not
return until a human dismisses it. So the symptom is one hung call
while every later call is fine, not a dead bridge.

Consequences:

- `clo_status` answering tells you the plugin is pumping. It tells you
  nothing about whether CLO is waiting on a human.
- `_settle_before_opening` is still correct — checkpointing first clears
  the dirty flag so the dialog never opens — but its docstring's
  reasoning needs fixing.
- There is no API to ask whether a dialog is up, so the only sound
  approach is to avoid opening one.

## `DeleteProgressBar` takes `bForce`

```
DeleteProgressBar(bForce: bool) -> None
```

Called with no argument it raises `TypeError`, which is the same trap as
`ExportZPrjW(path, bCreateThumbnail)`. A progress bar whose delete was
skipped on an error path leaves CLO looking frozen while the event loop
is perfectly healthy, and the fix is `DeleteProgressBar(True)` followed
by `Refresh3DWindow()`.

Worth assuming of any CLO function that looks like it takes no
arguments: check the arity before trusting it. Two of the four bugs
found on the first real run were this.

## The bridge froze CLO for a whole day, and every check said it was fine

The worst bug so far, because every diagnostic agreed it was not happening.

`_start_timer_windows` referenced `ctypes.wintypes.UINT_PTR`. That is not a
member of `wintypes` -- it never has been -- so the line raised
`AttributeError`, a bare `except Exception: return False` swallowed it, and
`start()` took its fallback branch into `_blocking_loop()`.

A blocking loop services the socket perfectly. So:

- `clo_status` answered, reporting a capable build
- reads came back in 4ms
- `ping`, `probe`, every tool worked
- and CLO was frozen the entire time the bridge was running

The printed warning went to CLO's Python console, which nobody reads.

Three separate wrong diagnoses came out of this before the real one: a
stranded progress bar, a modal dialog from `ImportAvatar`, and CLO's
OnlineAuth helper. Each was reasoned from a plausible mechanism. The thing
that actually found it was asking the bridge what backend it was running
on, which took one call and should have been the first one.

### UINT_PTR

Pointer-sized unsigned integer. `ctypes.c_size_t`. Its signed partner,
`LONG_PTR`, is `ctypes.c_ssize_t`. Needed for `SetTimer`, `KillTimer`, a
`TIMERPROC` and a `WNDPROC`.

### A null-window timer is not enough under Qt

With the type fixed, `SetTimer(None, 0, ms, proc)` installs cleanly and
returns a valid id -- and the callback still never fires. A null-hwnd timer
posts `WM_TIMER` with `hwnd == 0`, and Qt uses null-hwnd messages for its
own posted events rather than passing them all to `DispatchMessage`.

The fix is a message-only window (`HWND_MESSAGE`) with its own window
procedure, and `SetTimer(hwnd, id, ms, None)`. The message is then routed to
that procedure, which Qt's pump does deliver.

### Rules this leaves behind

- Never swallow an exception from platform setup. Record it and report it.
- A frozen application is not a fallback. The blocking loop now needs
  `CLO_MCP_ALLOW_BLOCKING=1`; otherwise the bridge refuses to start, says
  why, and puts it in a message box.
- `SetTimer` returning an id is not proof a timer fires. `ping` now carries
  a tick counter, and `clo_timer_health` reads it twice: if it only advances
  by the number of requests made, nothing is firing on its own.
- Ask what state something is in before theorising about why it is in it.

## MovePatternPoint takes y in the mirrored frame

The read-side y mismatch is recorded above. The write side has it too, and
that was missed for a day because nothing tested it against real CLO.

Measured on 2026.2.180 by feeding a sweep into `MovePatternPoint(0, 1, x, y)`
and reading the point back each time:

| fed y | resulting y |
|---|---|
| 0 | 1034.56 |
| 100 | 934.56 |
| 200 | 834.56 |
| 400 | 634.56 |
| 800 | 234.56 |

Exactly `y_out = C - y_fed`, slope -1. x passes through untouched, as on the
read side. C here is 1034.56, the same per-piece constant the line and
outline APIs disagree by, so one constant serves both directions.

Writing the wanted y straight through therefore mirrors every point about
C. On a trouser block that turns a widening into a shredded outline and
CLO raises "Pattern outlines and/or holes are intersecting". It is not a
subtle wrongness: a 283mm point lands at 751mm.

`MovePatternPoint(_patternIndex: int, _pointIndex: int, _x: float, _y: float)`
— four plain floats. It does not take a `CloApiPoint`, and there is no
fifth argument.

### Pieces are linked, and moves ARE mirrored across the link

`GetLinkedPatternIndex` reports the mirror twin of each panel: on the
women's trouser block, 0 <-> 1 and 2 <-> 3, with the waistband unlinked.
Moving a point on one panel moves the corresponding point on its twin.
Measured: a single point pulled 40mm inward on piece 0 changed piece 1's
width by the same -19.2mm.

An earlier version of this note said the opposite, on the strength of a
test that compared *the same point index* on both panels. Under a mirror
the corresponding point has a different index, and because CLO
renormalises each piece to the origin (below) the twin's extents looked
unchanged at that index. Compare whole-piece extents, not one index.

So a plan must name one panel of a linked pair, never both: CLO applies
the other itself, and planning both doubles the edit.

### Every piece is renormalised to the origin after an edit

`GetPatternOutlinePoints` always reports `min_x = 0` and `min_y = 0`. Move
a point somewhere negative and CLO does not keep the negative coordinate:
it translates the whole piece so the bounding box starts at the origin
again.

The symptom is a verification failure where every point of a piece is off
by the same amount -- 43.51mm on one panel, 42.79mm on another, each equal
to how far the leftmost planned point went below zero. The shape is right;
the origin moved under it.

Anything that compares a point against an absolute expected position has
to allow for this. Compare shapes, or subtract the common offset first and
only treat the residual as error.

### The rule this repeats

A read path and its write path are different code and need separate
evidence. Fixing one and assuming the other is the same mistake as trusting
a fake: both let a confident wrong answer through.

## CLO silently refuses a move that would cross the outline

`MovePatternPoint` does nothing, and reports nothing, when the move would
make the piece's outline cross itself. The point stays exactly where it
was. There is no return value and no exception, so the only way to find
out is to read the geometry back.

Applying a plan in point-index order triggers this constantly. A widening
moves every point outward, so point *n* is asked to travel into the space
still occupied by point *n+1*. Measured on 2026.2.180: point 13 of the
trouser front would not move at all, while 12, 14 and 15 all obeyed the
same instruction.

Sorting by direction of travel removes it. Rightward moves go
rightmost-first, into space already vacated; leftward moves go
leftmost-first. Nothing has to pass through anything.

This is the third distinct way CLO can accept an edit and not perform it,
after `ExportZPrjW`'s arity and the mirrored write frame. Read the
geometry back after every edit; a setter that returns cleanly has told you
nothing.

## The frame slides under a batch of moves

Six points of the trouser back landed a uniform 411.79mm out in x while
keeping their original y exactly. Unchanged y means CLO declined the move
as written; an identical x shift across all six means the piece's frame
moved beneath them partway through the batch.

CLO renormalises a piece after a move, so absolute targets computed from
one read go stale as the batch is applied: each write lands in a frame
that no longer matches the one the plan was built in. The front panel
survived it because its origin already sat at zero; the back panel starts
at `min_x = 0.82` and drifts.

The compensation needs a reference that moves only when the frame moves.
The bounding box is no use -- it shifts whenever the shape changes, which
is the entire point of the edit. Use a point the batch does not touch:
its reported position can only change if the frame moved under it. Where
every point of a piece is being moved there is no such witness and no
compensation is possible.


## The coordinate frames, stated once and correctly

Several notes above describe pieces of this from the outside -- "the y axes
are mirrored", "CLO renormalises to the origin", "the frame slides under a
batch". They were each written from one symptom. This is the model that
explains all of them, measured by moving single points and watching every
other point (CLO 2026.2.180).

There are two frames.

**The world frame** is the 2D pattern window. Every piece sits somewhere in
it, laid out beside the others. It does not move when a piece is edited.
`GetPatternLineInfo` reports in it. `MovePatternPoint` writes in it.

**The reported frame** is what `GetPatternOutlinePoints` returns: points
relative to the piece's own bounding box, y pointing the other way. It
shifts whenever the shape changes, because the box does.

For one piece, at one moment:

```
x_world = x_reported + Ox
y_world = C - y_reported
```

`Ox` and `C` are per piece and both fall out of the line data: line
endpoints are outline points seen from the world frame. On the women's
trouser block: front-left `Ox = 0`, front-right `-339.10`, back-left
`411.79`, back-right `-732.87`, waistband `-342.90`.

What each earlier symptom really was:

- *"x agrees, y is mirrored"* -- true only of the front-left panel, which
  happens to sit at world x = 0.
- *"CLO renormalises the piece to the origin"* -- nothing is renormalised.
  The reported numbers are box-relative, so moving the leftmost point
  changes all of them. The world positions of the other points did not
  change.
- *"the frame slides under a batch"* -- it does not. World targets computed
  once at the start of a batch stay valid to the end. The "drift
  compensation" built on that reading reacted to box-relative numbers and
  ran the back panel out to 2000mm; it has been removed.

So the write path converts each target once, from the frame the plan was
read in, and sends world coordinates. Only *verification* needs to know the
box moved, because it reads reported numbers back.

Two rules survive unchanged, and were real: CLO silently refuses a move
that would cross the outline (hence travel ordering), and linked panels
mirror each other's moves.

The lesson is in how long this took. Three patches were written against
three wrong explanations, each fitted to the last failure. One call that
moved one point and diffed the whole outline gave the answer immediately.

## Which way up a block is stored

CLO's women's trouser block stores the waist at y = 0 and the hem at
y = 983 in the reported frame. The rise change assumed the waist was at the
top of the range, scaled everything "above" the crotch, and so shortened
the legs by 60mm while leaving the rise at exactly 268mm. It was verified
by checking the piece's total height, which changes either way.

`planner.waist_side` now reads the orientation from the piece: from
`waist_y` when it is given, otherwise from which side of the crotch is
shorter. Rise, leg length, the silhouette's hem and the twist all use it.
Check a rise change by measuring waist-to-crotch, not total height.

## Internal lines do not follow outline edits

`MovePatternPoint` moves outline points. Darts, pocket marks and every
other internal line stay where they are in the world frame. After widening
a panel, each dart on the trouser block met the waist about 11mm from its
notches. There is no call that moves or deletes an existing internal line
(`CreateInternalShapeWithPoints` only adds), so for now the garment tools
say so in their descriptions and the caller has to check.

This is also why a rise cannot be lowered by cutting the waist edge down
on this block: the darts would be left sticking out above the new edge.
Raising the crotch toward the waist shortens the rise without touching
them, at the cost of keeping natural-waist shaping on a hip-level waist.

## Creating internal shapes, and assigning fabric

`CreateInternalShapeWithPoints(piece, [(x, y, vertexType), ...], closed)`
takes world coordinates, like `MovePatternPoint`. Fed piece-relative
numbers it draws the shape away from the piece, and the piece's reported
bounding box then stretches to include it. `GetPatternInternalShapePoints`
reads back in the reported frame. On a linked pair the shape is mirrored
onto the twin automatically.

`fabric_api.AddFabricW(path)` returns the new fabric's index.
`AssignFabricToPattern(fabricIndex, patternIndex, assignOption)` returned
false with option 0 and true with option 1. Fabric indices are not stable
across a save and reload: unused fabrics are dropped and the rest renumber.

`utility_api.GetAvatarMeasurements(0)` gives named body measurements
(waist, high hip, low hip, crotch height and so on), which is what makes it
possible to size a waistband for where it will actually sit.

## What can and cannot be removed from a piece

Measured on CLO 2026.2.180 while trying to take the darts out of the
trouser block.

- **Internal lines cannot be deleted.** `DeleteLine(piece, index)` with an
  index past the outline lines returns cleanly and does nothing; the
  internal shape count is unchanged. Nothing else in `pattern_api` or
  `utility_api` removes an internal shape. `DeleteObject` is for Object
  Browser entries (fabrics, topstitches), not pattern geometry.
- **Outline lines can.** `DeleteLine(piece, k)` on an outline line removes
  both of its end points and merges the neighbours: deleting one 9.6mm
  dart-notch segment turned 63.7 + 9.6 + 9.6 into a single 82.8mm waist
  line. The edit is mirrored onto a linked twin.
- **Whole pieces can.** `DeletePatternPiece(index)`.

So a dart cannot be removed from a piece. A dart-free panel has to be a
new piece.

## Creating a piece with curved edges

`CreatePatternWithPoints([(x, y, vertexType), ...]) -> index`, in world
coordinates. Vertex types, confirmed on a scratch piece:

- `0` straight point: a corner of the outline.
- `2` spline curve point: the edge curves through it. It is not a corner
  and does not appear in `GetPatternOutlinePoints`. A 200mm edge with one
  spline point pushed 40mm out measured 218.0mm.
- `3` Bezier curve point: a control point; the same edge measured 204.2mm.
- `1` is accepted and behaves like a curve point with no bulge. The
  documentation lists only 0, 2 and 3.

`GetPatternInputInformation(piece)` reports each outline line's type:
`"Straight type"` or an empty string for a curve. On the trouser front the
curved lines are the upper side seam, the upper inseam, the crotch curve
and the three waist stretches between dart notches.

`CutPatternAlongInternalShapes(piece, shapeIndex, cutAndSew)` cuts a piece
along an internal line and can leave the halves sewn together. That is the
route from a drawn yoke line to a real yoke seam. Not yet tried.

## A garment from scratch: create, sew, place (verified)

A two-panel thong was drafted, sewn and draped on CLO 2026.2.180 with no
library block involved. Every call worked on its first use:

- `CreatePatternWithPoints` with spline points (type 2) for the leg
  openings. Lines are numbered in the order the corner points were given,
  starting from the first: the edge from point 0 to point 1 is line 0.
  Spline points do not start a new line.
- `AddSeamlinePairGroup(pieceA, lineA, pieceB, lineB, dirA, dirB) -> bool`
  for 1:1 seams. Giving the two sides opposite directions (`True, False`)
  when the lines were drawn running opposite ways on the body produced
  seams that closed; the crotch seam showed a small spike after
  simulation that has not been explained.
- `GetArrangementList()` returns the avatar's named placement points (110
  on FV2.1_Mia; none until an avatar is loaded). `SetArrangement(piece,
  index)` puts a piece on one. `Leg_Skirt_Front` (95) and `Leg_Skirt_Back`
  (98) are hip-level and centred, which suits a brief or a skirt.
- `SetCamViewPoint(n)`: 2 front, 8 back, 4 right, 6 left, 1 and 3 the
  three-quarter views. Needed to check the back of anything.

Sizing came from `GetAvatarMeasurements`: waist and high-hip girths and
the distance between them give the body girth at the height a low band
sits, and the front and total rise give the crotch length.

None of this is wrapped in a tool yet. It was done with `clo_run_python`.

## What three more from-scratch drafts taught (4 December)

The thong was recut three times to lower the rise. Two of the cuts slid
to the floor and one was refused, and each failure was informative:

- **`CreatePatternWithPoints` returns -1 when it refuses a shape** and
  creates nothing. A spline point that makes the curve fold across
  another edge is refused this way. Check the return value before using
  it as a piece index: the next piece created takes index 0 and every
  call after that addresses the wrong piece without an error.
  `AddSeamlinePairGroup` returns `False` for a piece that does not exist.
- **`SetArrangement` returns `None` whether or not it worked.** Read the
  result back with `GetArrangementOfPattern(piece)`.
- **The placement point has to suit the height of the piece.**
  `Leg_Skirt_Front`/`Leg_Skirt_Back` (95/98) sit at thigh level; a piece
  under about 150mm tall placed there starts below the hips and drops.
  `Body_Front_Center_5` (63) and `Body_Back_Center_5` (46) sit at the
  pelvis and held a brief with an 85mm front.
  `SetArrangementPosition(piece, x, y, offset)` exists and is untried.
- **A garment that falls drags the camera with it.** After a drape that
  ends on the floor the 3D view is framed on the feet;
  `SetCamViewPoint(2)` puts it back.
- **A low band is a pattern problem, not a placement problem.** With the
  front and back both shortened the band sat below the fullest part of
  the hips and nothing held it. Keeping the back long (235mm) so the band
  rides above the seat and dips to the front, and cutting the band
  shorter (740mm against roughly 950mm of body), held with the front at
  85mm.
- **The floor for a one-piece front was about 85mm.** At 58mm it stayed
  on the body but the side straps flipped over where they met the panel,
  and more simulation did not settle them. Going lower cleanly needs the
  straps as separate pieces or elastic.

## Placing a piece anywhere on the body (verified 4 December)

`SetArrangement(piece, pointIndex)` chooses a body part: every arrangement
point belongs to a cylinder round the torso, a leg, an arm, the neck or the
head. `SetArrangementPosition(piece, x, y, offset)` then moves the piece on
that cylinder. All three arguments are ints.

- **y** is the height along the part, 0 to 100. On FV2.1 Mia's torso
  cylinder a piece's centre sat 952 mm above the floor at y=0 (the crotch)
  and 1532 mm at y=100, linear between. Legs ran 154 to 1003 mm and the
  upper arm 1141 to 1549 mm. These are world heights, which include the
  avatar's heels (113 mm on Mia: `GetAvatarBoundingBox(0).max.y` minus
  `HEIGHT_Total`).
- **x** is the position round the part. On the torso 50 is centre front and
  0 or 100 centre back. Leg points default to 75 (front) and 25 (back).
- **offset** is the distance from the body: 0 touches it, 50 is the default,
  100 stands well clear.

The builder does not trust those numbers on another avatar. It puts a
throwaway 100 mm square on each part at y=0 and y=100, reads
`GetGarmentBoundingBox()`, and converts "top edge at this height" to a
percentage from that. Other pieces are hidden with `SetPatternHide3D` while
it measures, since the box covers everything shown.

`SetArrangementShapeStyle(piece, "Flat" | "Curved")` matters for panels
wider than the part they sit on. Trouser fronts placed Curved on the leg
cylinders started with their centre edges inside the body, and the centre
front seam never closed however long the drape ran. Placed Flat with
offset 100 it closed at once.

`GetGarmentBoundingBox()` and `GetAvatarBoundingBox(i)` return an object with
`min`, `max`, `center`, `size` (each with x, y, z in mm, y up) and `valid`.
The bridge cannot serialise it, so it is read through an exec snippet. It is
what tells a worn garment from one lying on the floor.

## Sewing direction, settled

Wind every piece anticlockwise as seen from outside the garment and every
seam is `AddSeamlinePairGroup(a, lineA, b, lineB, True, False)`. Two pieces
wound the same way always run in opposite directions along a shared seam.
This held for side seams, shoulders, a crotch seam, centre front and back
seams between mirrored panels, inseams, set-in sleeve caps and a sleeve's
own underarm seam. Sewing the brief's crotch `True, True` to test it turned
the cloth inside out at the seam.

The "spike" at the crotch of the low brief is not a sewing fault. The front
is so short that the crotch seam sits at the front of the body instead of
under it, and what shows below the front is the back panel continuing.

## Fabric and elastic

- `set_fabric("jersey")` first matched `Knit_ITY_MatteJersey`, a far
  stretchier cloth than `Knit_Jersey`, and the same low brief rode up to the
  high hip and went sheer. Matching now prefers the shortest name, and
  everyday words map to the bundled fabrics (cotton to poplin, silk to
  satin, and so on): there is no fabric called cotton.
- `SetPatternPieceElastic(piece, line, True)` with
  `SetPatternPieceElasticStrengthRatio(piece, line, 92)` works: on a band
  already cut to 83% of the body it pulled the band another 22 mm up, so
  the brief leaves it off and skirts and trousers use it to grip the waist.

## Garments verified from scratch on CLO 2026.2.180

Each was created, sewn, placed and draped through the same calls the
builder makes, and stayed on the avatar: a very-low thong (top settled at
924 mm, matching the hand-made one), an A-line mini skirt, a tee with
set-in sleeves (ten seams), straight trousers and baggy low-rise jeans in
denim. A trouser crotch seam shorter than the body's own rise between the
two waist points leaves a woven cutting into the body; 40 mm of crotch ease
is the default now.

## One edge sewn to several, and a piece sewn onto another (verified)

- **`AddSeamlinePairGroupPartial(a, lineA, startA, endA, dirA, b, lineB,
  startB, endB, dirB) -> int`** sews part of a line. It returns **0 on
  success** and a negative code on failure, so it must be compared with 0,
  not tested for truth. A waistband's bottom edge was sewn to four panel
  waists in turn with spans 0-0.25, 0.25-0.5 and so on, each against the
  whole of the panel's waist, directions `True, False` as everywhere else.
- **Where the band starts decides everything.** Read left to right from
  outside, a strip that begins at centre front passes the wearer's left
  front, left back, right back, right front. It therefore has to be placed
  centred on the BACK (`around = 0`). Placed centred on the front its ends
  were at the back while they were sewn to the front, and the whole pair of
  trousers twisted round the body.
- **A patch pocket**: `CreateInternalShapeWithPoints(host, rectangle, True)`
  returns the shape's index; `AddSeamlinePairGroup(pocket, line, host,
  shapeIndex, line, True, True)` (the seven-argument overload) sews an
  outline line to an internal line. Pocket and rectangle are both drawn
  anticlockwise and lie the same way up, so these seams run the SAME
  direction on both sides, unlike seams between two edges. The pocket goes
  on the host's body part, Flat, further out, with `SetPatternLayer(i, 1)`.
  All calls succeeded and the drape was stable; the pockets have only been
  seen from a full-body back view, not up close.

Verified together as jeans drafted from "baggy lowrise with slight barrel S
twist": four panels, waistband, two back pockets, denim, top at about
1000 mm on Mia. Known flaws in that drape: the hem runs below the floor
(CLO does not stop cloth at the ground) and the waistband folds over at one
end.
