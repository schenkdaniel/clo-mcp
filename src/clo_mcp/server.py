"""MCP entry point.

A thin registration shell: every tool here forwards straight to
:mod:`clo_mcp.operations`, which is where the behaviour and the tests live.
Keeping them apart means the logic can be changed and tested without CLO or
the MCP SDK present.
"""

from __future__ import annotations

from typing import Any

from ._sdk import Image, build_server
from .client import BridgeError
from .operations import Session

mcp = build_server("clo-mcp")
session = Session()


def _guard(fn, *args, **kwargs) -> Any:
    """Turn internal failures into something a model can act on."""
    try:
        return fn(*args, **kwargs)
    except BridgeError as exc:
        return {"error": "bridge", "detail": str(exc)}
    except (RuntimeError, ValueError, KeyError, IndexError) as exc:
        return {"error": type(exc).__name__, "detail": str(exc)}


@mcp.tool()
def clo_status() -> Any:
    """Check the CLO bridge and report what this CLO build can and cannot do.

    Call this first in a session. It names any missing API functions and the
    CLO release that introduced them, so a capability gap is obvious rather
    than showing up later as a confusing failure.
    """
    return _guard(session.status)


@mcp.tool()
def clo_bridge_setup(force: bool = False) -> Any:
    """Set up the CLO side of the connection.

    Copies the plug-in CLO needs into the user's Documents folder and returns
    the exact path and the numbered clicks to register it. Use this whenever
    someone is connecting CLO for the first time, or when clo_status says the
    bridge is not running. Read the steps out to them one at a time rather
    than dumping the list.
    """
    return _guard(session.bridge_setup, force)


@mcp.tool()
def clo_library(detail: bool = False) -> Any:
    """List the blocks, garments and avatars this CLO install ships with.

    Check this before drafting anything from scratch. A bundled block is
    professionally drafted, already sewn, and CLO already knows its seam
    relationships, so modifying one is both easier and better than building a
    pattern from measurements.

    Returns grouped counts by folder. A full CLO install has around 300
    modular blocks, so pass detail=true only once you know which group you
    want.
    """
    return _guard(session.library, detail=detail)


@mcp.tool()
def clo_open_library_item(name: str) -> Any:
    """Open one of CLO's bundled garments, blocks or avatars by name.

    Follow it with clo_scene to see the pieces, then clo_plan_fit_change to
    alter the fit.
    """
    return _guard(session.open_library_item, name)


@mcp.tool()
def clo_scene(detail: bool = False) -> Any:
    """List the pattern pieces in the open project.

    Each piece comes with its index, name, body region and semantic label
    where CLO can supply them, its point count, its extent in millimetres and
    its seam groups. Set detail to include every line with its length, which
    is what you need to identify a particular seam.
    """
    return _guard(session.scene, detail=detail)


@mcp.tool()
def clo_measure(piece: int, at_heights: list[float] | None = None) -> Any:
    """Measure one piece: its width at a series of heights, and every seam length.

    Use this before planning a fit change, to see where a piece is actually
    too wide and to pick the heights an edit should ramp between.
    """
    return _guard(session.measure, piece, at_heights)


@mcp.tool()
def clo_plan_fit_change(
    pieces: list[int],
    delta_mm: float,
    measurement: str = "circumference",
    start_y: float | None = None,
    full_y: float | None = None,
    sides: str = "both",
) -> Any:
    """Propose a width change and check it. Changes nothing in CLO.

    delta_mm is negative to take width out. With measurement="circumference"
    the change is divided between the panels you list, because a leg's
    circumference is the sum of the panels wrapping it, so pass every panel of
    that tube. With measurement="piece_width" each piece changes by the full
    amount.

    start_y and full_y ramp the change: nothing above start_y moves and the
    full change applies at and below full_y. That is how you slim a leg
    without touching the hip.

    Returns a plan_id, the predicted width at several heights before and
    after, and any invariant violations. Review those, then call
    clo_apply_plan. A plan that would unmatch a seam, turn a piece inside out
    or exhaust its width comes back with safe_to_apply false.
    """
    return _guard(
        session.plan_fit_change, pieces, delta_mm,
        measurement=measurement, start_y=start_y, full_y=full_y, sides=sides,
    )


@mcp.tool()
def clo_plan_garment_change(
    pieces: list[int],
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
) -> Any:
    """Several fit changes at once, as one checked plan. Changes nothing yet.

    This is the tool for a request with more than one adjective in it. "Baggy
    low-rise barrel jean" is three operations on the same points, and they
    have to be chained so each sees what the one before it did:

    - width_delta_mm: overall girth. Positive lets it out. Split across the
      panels you name, so pass every panel of the tube.
    - silhouette + silhouette_delta_mm: redistributes width down the leg.
      One of straight, barrel, bootcut, skinny, tapered, wide, flare. A
      barrel is full through the thigh and knee and pulled in at the hem,
      which no single taper can express. Needs waist_y, crotch_y and knee_y.
    - rise_delta_mm: negative for a lower rise. Needs crotch_y.
    - width_start_y, width_full_y: fade the width change in between two
      heights instead of applying it everywhere. For "baggy but keep the
      waist", start at the waistband and reach full at the hip or crotch.
      Heights are in the piece's own reported coordinates, from clo_measure.
    - length_delta_mm: positive to lengthen the leg. Needs knee_y or crotch_y.
    - twist_mm: a twisted-seam leg. The hem slides sideways by this much and
      the crotch stays put, so the outseam spirals toward the front. 15-25 is
      slight. Needs crotch_y.

    Pass waist_y whenever you can. Some blocks store the waist at y = 0 and
    the hem at the top of the range, and the rise, length and twist all need
    to know which way up the piece is.

    These edits move outline points only. Darts, pocket marks and other
    internal lines stay where they are, so check them afterwards.

    Get the heights from clo_measure first: the waist is the top of the piece,
    the crotch is where the inseam starts, the knee is about halfway down.

    Returns one plan_id covering everything, with before and after widths and
    any violations. Apply it with clo_apply_plan.
    """
    return _guard(
        session.plan_garment_change, pieces,
        width_delta_mm=width_delta_mm, silhouette=silhouette,
        silhouette_delta_mm=silhouette_delta_mm, rise_delta_mm=rise_delta_mm,
        length_delta_mm=length_delta_mm, waist_y=waist_y, crotch_y=crotch_y,
        knee_y=knee_y, twist_mm=twist_mm,
        width_start_y=width_start_y, width_full_y=width_full_y,
    )


@mcp.tool()
def clo_draft_garment(
    kind: str,
    style: str | None = None,
    options: dict | None = None,
    create: bool = True,
    replace: bool = True,
    simulate_steps: int | None = None,
) -> Any:
    """Make a whole garment from nothing: draft, create, sew, place, drape.

    This is the tool for "make me a ..." when no library garment is the right
    starting point. kind is brief, skirt, top, dress, shorts or trousers, or
    an everyday name for one: thong, miniskirt, pencil skirt, tank, cami,
    crop top, tee, slip dress, hot pants, jeans, leggings.

    style takes the designer's own words -- "very low thong", "maxi flared",
    "oversized long sleeve", "wide leg low rise". Words that were not
    understood come back with the list that is. options sets the same things
    as numbers when a word is not precise enough (front_drop_mm, drop_mm,
    length, neck_depth_mm, strap_mm, ease_mm, inseam_mm, fabric ...); call
    clo_vocabulary to see what each word sets.

    The garment is sized from the loaded avatar's own measurements, so load
    an avatar first. It replaces the pieces in the scene unless replace is
    false, which adds it alongside them (a top over a skirt); the scene is
    checkpointed first either way.

    Read the result: on_body false means the drape slid off and the advice
    says why. Then call clo_look. To change the garment afterwards use
    clo_redraft, not this.
    """
    return _guard(
        session.draft_garment, kind, style=style, options=options,
        create=create, replace=replace, simulate_steps=simulate_steps,
    )


@mcp.tool()
def clo_redraft(
    style: str | None = None,
    options: dict | None = None,
    simulate_steps: int | None = None,
) -> Any:
    """Change the garment last made with clo_draft_garment and rebuild it.

    This is how "a bit lower", "make it longer", "wider straps" work on a
    drafted garment: give only what changes, as style words or as options,
    and everything else is kept. For "a bit" with no number, move the option
    by about 10-15% of its current value (the current options come back in
    every result and in clo_history).

    Not for garments opened from the library or edited by hand in CLO; those
    are changed with clo_plan_garment_change and clo_plan_fit_change.
    """
    return _guard(session.redraft, style=style, options=options,
                  simulate_steps=simulate_steps)


@mcp.tool()
def clo_build_garment(
    spec: dict,
    replace: bool = True,
    simulate_steps: int | None = None,
) -> Any:
    """Build a garment no recipe covers, described piece by piece.

    Use clo_draft_garment when it has the garment. This is for everything
    else: you design the pieces, this creates, sews, places and drapes them
    with the same checks.

    spec = {"kind": "cape", "fabric": "wool", "worn_above_h": 1100,
      "pieces": [{"name": "front",
                  "edges": [{"name": "hem", "start": [-200, 0]},
                            {"name": "side_r", "start": [200, 0],
                             "curve": [[230, 150]]},
                            {"name": "waist", "start": [180, 300]},
                            {"name": "side_l", "start": [-180, 300],
                             "curve": [[-230, 150]]}],
                  "place": {"cylinder": "Body_Front_Center_5", "around": 50,
                            "top_h": 1120}}, ...],
      "seams": [{"a": "front.side_r", "b": "back.side_l"}, ...],
      "elastic": [{"piece": "front", "edge": "waist", "ratio": 90}]}

    Rules that make it work:
    - millimetres, y up, each piece in its own coordinates (x = 0 on its
      centre line is conventional).
    - list a piece's edges anticlockwise as seen from OUTSIDE the garment:
      along the bottom left to right, up the right side, back across the top,
      down the left. An edge runs from its start to the next edge's start;
      curve points are passed through in order.
    - seen from outside, the right side of a front piece is the wearer's
      left, and the right side of a back piece is the wearer's right. So a
      side seam is front.side_r to back.side_l.
    - place.cylinder is any arrangement point on the right body part
      (Body_Front_Center_5 for the torso and hips, Leg_Front_L, Leg_Back_R,
      Arm_Outside_1_L ...). around is the position round it in percent --
      on the torso 50 is centre front and 0 centre back; leave it null to
      keep the named point's own. top_h is the barefoot height in mm of the
      piece's top edge; get body heights from clo_run_python with
      utility_api.GetAvatarMeasurements(0).
    - worn_above_h is the height the garment's top must stay above to count
      as worn, so a fall is caught.
    - anything hanging from a band below the waist needs the band shorter
      than the body there (about 0.83 of it in jersey) and the back taller
      than the front, or it slides off.

    The spec is checked before anything is created: seams must match in
    length within 2 mm (give ease_mm on a seam meant to differ).
    """
    return _guard(session.build_garment, spec, replace=replace,
                  simulate_steps=simulate_steps)


@mcp.tool()
def clo_vocabulary(kind: str | None = None) -> Any:
    """What the style words mean for clo_draft_garment and clo_redraft.

    With no kind it lists the garments and the words each understands. With
    a kind it gives the options every word sets, which is how to find the
    number behind a word before nudging it.
    """
    from .building import vocabulary
    return _guard(vocabulary, kind)


@mcp.tool()
def clo_history(limit: int = 15) -> Any:
    """What has been drafted and edited so far, most recent last.

    Each entry has what was done, the options used and the checkpoint from
    just before it. Read this to work out what "the last change" or "like
    before" refers to.
    """
    from .building import history
    return _guard(history, limit)


@mcp.tool()
def clo_undo() -> Any:
    """Go back to just before the most recent draft or edit.

    Reopens the checkpoint saved before it, replacing the current scene, and
    checks that what came back matches what was saved.
    """
    return _guard(session.undo)


@mcp.tool()
def clo_draft_block(
    kind: str,
    size: str | None = None,
    height_mm: float | None = None,
    chest_mm: float | None = None,
    options: dict | None = None,
    create: bool = False,
) -> Any:
    """Draft a pattern block from measurements and check it.

    Check clo_library first. A bundled garment or block is professionally
    drafted and already sewn, which beats this on every axis. Draft only for a
    figure CLO's avatars do not match, such as a game character, or a garment
    CLO does not ship.

    kind is "trouser" or "bodice" (bodice includes a sleeve fitted to its own
    armscye). Give either size ("xs" to "xxl") or both height_mm and chest_mm;
    everything else is derived and can be overridden through options.

    Useful options for a trouser: hip_ease_mm (60 close, 300 baggy),
    rise_change_mm (negative for low-rise), thigh_mm / knee_mm / hem_mm as
    full circumferences to draw a silhouette directly. For a bodice:
    ease_mm, shoulder_extra_mm and scye_lower_mm together for a dropped
    shoulder, length_mm, cap_ease_mm.

    Returns every piece with its edge lengths, every seam with whether it
    matches, and any problems. Nothing is created unless create=true, and a
    block whose seams do not match is never created.
    """
    return _guard(
        session.draft_block, kind, size=size, height_mm=height_mm,
        chest_mm=chest_mm, options=options, create=create,
    )


@mcp.tool()
def clo_apply_plan(
    plan_id: str, checkpoint: bool = True, simulate: bool = True, look: bool = True,
) -> Any:
    """Commit a plan from clo_plan_fit_change, then verify it actually landed.

    Saves a restore point first, re-checks the plan against freshly read
    geometry, applies the moves, reads the geometry back and confirms every
    point moved where it should. CLO's setters often report nothing on
    failure, so this verification is the only real confirmation.
    """
    return _guard(
        session.apply_plan, plan_id,
        checkpoint=checkpoint, simulate=simulate, look=look,
    )


@mcp.tool()
def clo_checkpoint(label: str = "") -> Any:
    """Save a restore point of the current project.

    Worth doing before anything irreversible: CLO's API has no undo to rely
    on, so a saved file is the only way back.
    """
    return _guard(session.save_checkpoint, label)


@mcp.tool()
def clo_load_avatar(name: str = "") -> Any:
    """Put an avatar in the scene so a garment has a body to drape on.

    Importing a block or garment brings pattern pieces only -- no body. A
    garment then simulates against nothing, which reads as a drape that went
    wrong rather than a missing avatar.

    Call with no name for the first available, or part of one (\"Mia\",
    \"Female\", \"Mannequin\"). A wrong name comes back with the list.
    """
    return _guard(session.load_avatar, name)


@mcp.tool()
def clo_avatars() -> Any:
    """List the avatar files this CLO install ships with."""
    return _guard(session.avatars)


@mcp.tool()
def clo_timer_health() -> Any:
    """Check the bridge is not holding CLO's main thread.

    A bridge with no working OS timer falls back to driving itself, which
    serves this connection perfectly while CLO stays frozen. Everything else
    looks healthy in that state, so this is the check that tells them apart.
    """
    return _guard(session.timer_health)


@mcp.tool()
def clo_set_fabric(name: str, pieces: list[int] | None = None) -> Any:
    """Put one of CLO's bundled fabrics on the garment.

    name is part of a fabric's file name -- "denim", "jersey", "leather".
    With no pieces listed it goes on every piece. A name that matches nothing
    comes back with the fabrics this install actually has.
    """
    return _guard(session.set_fabric, name, pieces)


@mcp.tool()
def clo_add_internal_shape(piece: int, points: list[list[float]],
                           closed: bool = False) -> Any:
    """Draw an internal line or shape on a piece: a pocket outline, a
    pocket opening, a placement mark.

    points are [x, y] pairs in the piece's own coordinates, as clo_scene and
    clo_measure report them. On a mirrored pair CLO draws the same shape on
    the twin, so add it to one panel only.

    This is a drawn line, not a sewn pocket. It is read back after creation
    and the reply says whether it landed where asked.
    """
    return _guard(session.add_internal_shape, piece, points, closed)


@mcp.tool()
def clo_unstick() -> Any:
    """Unfreeze CLO when its window has stopped painting or taking input.

    CLO leaves a progress bar up when one of its own long operations fails
    part-way, which looks identical to a crash while the process underneath
    is fine. This takes it down and repaints the windows.

    Harmless when nothing is wrong, so try it before restarting CLO. If it
    reports nothing was stranded and CLO is still unresponsive, a modal
    dialog is waiting for a human -- no API can read one.
    """
    return _guard(session.unstick)


@mcp.tool()
def clo_restore(path: str) -> Any:
    """Reopen a checkpoint, replacing whatever is currently open.

    Use the path clo_checkpoint returned, or the one named in a failed
    clo_apply_plan. This discards unsaved changes in the open project, so say
    what it will do before calling it.
    """
    return _guard(session.restore, path)


@mcp.tool()
def clo_simulate(steps: int | None = None) -> Any:
    """Run the cloth simulation so the garment drapes on the avatar.

    Worth doing after any edit that changes shape, and before clo_look --
    otherwise the snapshot shows the previous drape.

    Two things to know. The simulation is not deterministic between runs, so
    small differences between two drapes are not evidence that an edit did
    anything; compare measurements instead. And it can take minutes on a
    heavy garment, long enough that a client may time the call out while CLO
    is still working perfectly well.
    """
    return _guard(session.simulate, steps)


@mcp.tool()
def clo_look(views: list[str] | None = None) -> Any:
    """Snapshot CLO's 3D and 2D windows and return the pictures.

    Use this to see the result of an edit. Pass ["3d"] or ["2d"] for one view.

    The images come back in the reply itself rather than as file paths, so
    this works in a client with no filesystem tool of its own -- Claude
    Desktop, for one.
    """
    result = _guard(session.look, tuple(views) if views else ("3d", "2d"))
    if not isinstance(result, dict):
        return result
    return _with_images(result)


def _with_images(result: dict[str, Any]) -> Any:
    """Attach the actual pictures to a look result.

    Paths are kept in the text part so they can be passed to other tools, but
    the pixels travel inline: a client that cannot read local files would
    otherwise get a path it can do nothing with.
    """
    if Image is None:
        result["inlined"] = 0
        result["note"] = (
            "this MCP SDK has no image helper, so only the file paths are "
            "returned; a client without a filesystem tool will not be able to "
            "show them"
        )
        return result
    blocks: list[Any] = []
    attached = 0
    for entry in result.get("images") or []:
        path = entry.get("path")
        if not path or not entry.get("exists"):
            continue
        try:
            blocks.append(Image(path=path))
            attached += 1
        except (OSError, ValueError) as exc:
            entry["inline_error"] = str(exc)
    result["inlined"] = attached
    if not blocks:
        return result
    return [result, *blocks]


@mcp.tool()
def clo_api_search(query: str, limit: int = 40) -> Any:
    """Search the CLO API functions this build actually has.

    CLO's published docs do not match every shipped binary, so search here
    rather than working from the documentation before calling clo_run_python.
    """
    return _guard(session.api_search, query, limit)


@mcp.tool()
def clo_run_python(source: str) -> Any:
    """Run Python inside CLO with the API modules already imported.

    The escape hatch for anything the tools above do not cover. Assign to
    `result` to return a value. Coordinates are millimetres, y up, in the
    pattern piece's own frame.

    This bypasses every safety check in this package, so for geometry edits
    prefer clo_plan_fit_change, which will not let you unmatch a seam.
    """
    return _guard(session.run_python, source)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
