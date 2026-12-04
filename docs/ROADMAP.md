# Roadmap

The goal: a designer asks for what they want in their own words, looks at it,
and asks for tweaks until it is right.

Updated after the first run against a real CLO (2026.2.180, Windows). That
run changed the plan more than any amount of further design would have, so
the headline is what it settled and what it broke.

## What the first real run settled

**Everything connects.** The bridge came up, the Windows event-loop timer
worked, CLO stayed responsive while being driven, and the whole read path —
pieces, semantic labels, body regions, line info, seam groups — returned real
data about a real garment.

**Nothing is missing.** 1102 functions across all eight modules, and every
one of the twelve capabilities this server gates on is present. That includes
`sew`, which the previous version of this document called the gating gap. It
is not a gap; it is unimplemented, which is a different and much smaller
problem.

**The library is far larger than assumed.** Around 300 modular blocks across
Men, Women and Kids — Button-Downs, Basic Shirts, Polos, Jackets, Bottoms —
plus six avatars, and no finished garment files. Blocks import additively and
arrive already sewn with fabrics attached, so assembling a trouser is a matter
of importing front, back and waistband.

**Four bugs, none of which a fake would have caught.** They are worth listing
because they say what kind of testing this project actually needs:

| Bug | Consequence |
|---|---|
| `ExportZPrjW` takes `(path, bCreateThumbnail)` | every checkpoint silently failed — the restore point each edit depends on |
| Line and outline APIs use mirrored y axes | seam measurement returned zeros and other lines' lengths |
| No `GetCLOVersion`; it is three getters | version reported as unknown |
| Import on a dirty document opens a modal | CLO stops answering the bridge entirely until a human clicks |

The fakes passed throughout. Fakes share a coordinate frame between a piece's
outline and its lines, accept whatever arity the code offers, and never put a
dialog up. `tests/data/` now holds real CLO geometry for this reason, and
should keep growing.

## Where it stands

Working against real CLO today: connect, read the scene with semantic
labels, measure, plan a width or silhouette or rise change, check it against
the invariants, checkpoint, apply, verify, simulate, snapshot, and open
anything from the library.

Not yet: sewing drafted pieces, any operation beyond width and vertical
changes, and re-truing.

## The path from here

### 1. Sewing — now straightforward

The capability is present and the block model already declares which edge
sews to which, with point spans. What is missing is the call. Until it
exists, `clo_draft_block(create=true)` leaves flat pieces rather than a
garment.

Half a session.

### 2. Declared seam effects — the architectural unlock

`EditPlan` can say what must *not* change. That covers width and rise, which
move both sides of a seam equally or not at all. It does not cover anything
else: slash-and-spread lengthens a seam deliberately, dart rotation moves
length around, re-truing changes seams on purpose. Under the current model
every one of those reads as a bug.

Let an operation declare its intended seam-length changes, so the checker can
tell deliberate from accidental. Nothing past step 3 composes without it.

Half a session.

### 3. Re-truing — the keystone

After most real operations, adjoining seams stop matching. A patternmaker
walks the seams and adjusts. This package *detects* a mismatch and cannot
*fix* one, which is the actual reason only four operations exist.

Given two edges that should match, redistribute the difference along the
shorter one while holding its endpoints, its notches and whatever the
operation declared fixed. It turns four operations into ten.

One session. Genuinely algorithmic rather than just work.

### 4. Iteration state — what makes "tweaks" a workflow

"A bit less baggy than that" needs a *that*. Plans live in a hash-keyed
in-memory cache that dies with the session. Needs a history of what was asked
and done, named versions, and re-running a plan with a changed magnitude.

Half a session. Low difficulty, high effect on how it feels.

### 5. The vocabulary — what makes "just ask" work

Baggy, cropped, boxy, relaxed, slim, balloon, cocoon, A-line. The leg
silhouettes are the pattern, hardcoded in `planner.silhouette_profile`; this
wants to be a data file a designer edits, because the right value for "baggy"
is taste and whoever is using it knows better than the code.

Half a session, plus someone with taste.

### 6. The remaining operations

Flat pattern-making is a closed vocabulary. Four of about ten exist.

| Operation | State |
|---|---|
| Ease / width | done |
| Length / rise | done |
| Taper profile | done |
| Grading | capability present, unwired |
| Edge reshape | missing — necklines, armhole scoop, hem curve. Small. |
| Piece split / merge | missing — yokes, panels, waistbands. Moderate. |
| Shoulder / armhole relocation | missing — raglan, dropped shoulder. Moderate. |
| Seam migration | missing — the S-twist. Hard. |
| Dart manipulation | missing. Hard. |
| Slash and spread | missing. Hard. |

The last three are the core skills of pattern-making, and want a designer's
judgement on the drafting method before anything is committed.

### 7. Smaller things the real run exposed

- **Library names collide.** `Trousers_Front Pants` exists under both Men and
  Women, and `open_library_item` matches on name alone, so it cannot tell
  them apart. It needs to match on folder too.
- **Assembling a garment** from front, back and waistband blocks should be
  one call, not three imports and a guess.
- **`ExportPOM`** gives CLO's own point-of-measure data, so a reply can say
  "you asked for a 110cm hip; it measures 109.4" instead of claiming success.
- **Fixed camera angles** in `clo_look`, so two versions can be compared.

## The useful threshold

Steps 1, 2, 4 and 5 — roughly two sessions — give this:

> open a block, ask for changes in plain language, see them, tweak, and step
> back a version when a tweak was wrong

limited to the operations that exist. Step 3 then roughly doubles what can be
asked for, and step 6 fills in the rest.

The order still matters more than the total: sewing before operations,
declared effects before truing, truing before darts.

## One standing rule

Everything above is unverified until it has run against CLO once. That was
true of the whole package this morning, and four bugs were waiting. Build a
step, run it against a real garment, then write the test with the real
numbers in it.

## Status after the first full garment (4 December)

A baggy, very-low-rise, barrel-leg jean with a twisted seam was built on
CLO's women's trouser block through this server: width, ramped fullness,
rise, barrel taper, twist, waistband, denim, pocket outlines and a yoke
line. Verified on CLO 2026.2.180: `clo_plan_fit_change`, `clo_apply_plan`,
`clo_checkpoint`, `clo_restore`, `clo_load_avatar`, `clo_simulate`,
`clo_look`, `clo_set_fabric`, `clo_add_internal_shape`, and the rise and
twist paths of `clo_plan_garment_change` (planned on the real garment; the
twist itself was applied by hand before the tool existed).

Known faults, in the order they should be fixed:

1. ~~**Seam pairing is inferred from line length and gets it wrong.**~~
   Reworked. Pairing is still an inference -- CLO exposes no call saying
   which line is sewn to which -- but it now matches runs of lines that
   stay within one edge of a piece (edges are split at corners), takes one
   pairing per shared seam group, and only trusts a match enough to block
   an edit when it is long, exact and uncontested. Eased seams warn.
   Mirror twins are never presented as known, and a seam sewn in partial
   stretches (the waistband) is reported as unchecked rather than guessed.
   Tested against the real jeans; not yet re-run inside CLO.
2. **Internal lines do not follow outline edits.** Darts end up millimetres
   from their notches, and pocket marks stay behind when the rise moves.
   Nothing in the API moves or deletes an internal line.
3. **Darts cannot be removed from a piece** -- confirmed, the API has no
   way to delete an internal line. The route is to redraw each panel as a
   new piece from its current outline (curved edges are possible: spline
   vertex type 2), take the dart intake out of the waist, sew the new
   pieces together, place them on the avatar and delete the originals.
   Creating and deleting pieces is verified. Still to build and test:
   recovering curve shape from a reported arc length, sewing new pieces
   (`AddSeamlinePairGroup`, never yet called), and 3D arrangement.
4. **Pockets are drawn outlines**, not sewn pieces, and carry no
   topstitching.
5. **The one-shot garment tool has no ramp**, so fullness that starts
   below the waist needs `clo_plan_fit_change` called separately.
6. **Restoring a checkpoint is not verified.** One restored state turned
   out to hold damaged panels; a restore should read back and say what it
   brought.
7. ~~**Nothing drafts and sews a garment from scratch as a tool.**~~
   Built. `clo_draft_garment` drafts a brief, skirt, top, dress, shorts or
   trousers from the avatar's own measurements, creates the pieces, sews
   them, places them by height, drapes them and reports whether the result
   stayed on the body. `clo_build_garment` does the same for a garment
   described piece by piece, so anything can be drafted with the checks in
   place. `clo_redraft` changes the last garment by word or number,
   `clo_vocabulary` says what each word means, `clo_history` and `clo_undo`
   keep track. Verified live through the same calls: thong, mini skirt,
   tee with set-in sleeves, straight trousers, baggy low-rise jeans. The
   tools themselves have only been run against the fake so far.
8. **Elastic works; binding and separate straps do not exist yet.** Skirt
   and trouser waists are elasticated. A brief lower than an 85 mm front
   still needs its straps as separate pieces.
9. ~~**The crotch seam of the from-scratch brief spikes after draping.**~~
   Explained: the seam sits at the front of the body on so short a front.
   A gusset piece would move it.
10. **Recipes are bases, not finished garments.** Trousers and shorts have
    a waistband, and jeans have back patch pockets; nothing has facings,
    hems, collars, cuffs, plackets, darts, front pockets, a fly or
    topstitching. Dresses and tops have
    no bust shaping, so a woven one will not fit closely.
11. ~~**Restoring a checkpoint is not verified.**~~ A checkpoint now saves
    a note of each piece's point count and size, and a restore reads the
    scene back and compares.
12. ~~**Library items with the same name cannot be told apart.**~~ The
    folder is now part of the match ("women trousers").
13. ~~**The one-shot garment tool has no ramp.**~~ `width_start_y` and
    `width_full_y` fade the width change in.
14. **Still open, with why.** Internal lines cannot be moved or deleted
    through the API, so darts and marks on library blocks still do not
    follow an edit; drafting the garment from scratch avoids them
    altogether. Removing darts by redrawing a library panel needs the
    panel's existing seams, which the API will not report. Re-truing a seam
    after an edit is not built. Skirts have no waistband because sewing a
    band to half of a panel's waist needs a partial span on the reversed
    side, which is untested.
15. **The new tools have not been run as tools inside CLO.** Every step
    was verified live through the same API calls, and the tools pass
    against a fake modelled on what was seen, but `clo_draft_garment` itself
    first runs when the server is restarted on the new code.
