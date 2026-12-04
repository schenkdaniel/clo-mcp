# Roadmap

The goal: a designer asks for what they want in their own words, looks at it,
and asks for tweaks until it is right.

Two numbers matter, and they are far apart. The **workflow** — ask, look,
tweak, go back a version — is about two sessions of work away. The **full
operation vocabulary**, enough that almost any request lands, is more like
eight. Most of the experience arrives early and then deepens.

## 0. Verify against real CLO first

Not code. Everything in this repo is tested against fakes: 209 tests, none of
which have seen CLO. The bridge's event-loop timer, every CLO function
signature, and the whole capability probe are all assumptions until one
session runs on a real install.

This is now load-bearing. Building eight sessions of pattern operations on top
of an unverified foundation is how you discover in week six that
`MovePatternPoint` behaves differently than assumed and half the planner
needs rework. One run of `clo_status` and one applied `clo_plan_fit_change`
against a real garment de-risks all of it.

**Do this before anything below.**

## 1. Sewing — the gating gap

Right now `clo_draft_block(create=true)` builds pattern pieces in CLO and
cannot sew them. So the drafting path dead-ends at flat 2D pieces: no garment,
no drape, nothing to look at. The edit path works because it operates on
garments that are *already* sewn.

Until sewing works, "make me a baggy barrel jean" produces pieces, not a
garment.

The pieces are there: `AddSeamlinePairGroupPartial` (V11.0.1) sews
sub-segments by start/end ratio, and the block model already declares exactly
which edge sews to which, with the point spans. What is missing is the mapping
from a declared seam to a real API call, and that needs trying against a live
CLO — which is why step 0 comes first.

Effort: half a session, most of it discovery.

## 2. Declared seam effects — the architectural unlock

`EditPlan` currently has `hold_lengths`: declare what must **not** change.
That is enough for width and rise edits, which change seam lengths equally on
both sides or not at all.

It is not enough for anything else. A slash-and-spread deliberately lengthens
a seam. A dart rotation moves length from one place to another. Re-truing
changes a seam on purpose. Under the current model every one of those reads as
a bug, because the checker only knows "must not change".

The fix is to let an operation declare its intended seam-length changes, so
the checker can tell deliberate from accidental:

```
expected_seam_changes = {("front", "armscye"): +40.0}
```

Small change, and nothing past step 3 composes safely without it.

Effort: half a session.

## 3. Re-truing — the keystone

After most real operations, adjoining seams no longer match. A patternmaker
fixes this by hand, walking the seams and adjusting. The checker here
*detects* a mismatch; it cannot *fix* one.

That gap is why only four operations exist. Every length-changing operation
needs truing to follow it, or it leaves the pattern unsewable.

Re-truing is a real algorithm: given two edges that should match and a
tolerance, redistribute the difference along the shorter one while holding its
endpoints, its notches, and whatever the operation declared fixed. It is the
single highest-leverage piece of work in this document — it turns four
operations into ten.

Effort: one session. Genuinely algorithmic rather than just work.

## 4. Iteration state — what makes "tweaks" a workflow

"Make it a bit less baggy than that" needs a *that*. Today plans live in a
hash-keyed in-memory cache that dies with the session.

What is needed:

- a history of what was asked, what was done, and the checkpoint before it
- named versions, so "go back to before the taper" resolves
- re-running a previous plan with a changed magnitude, so "same but 10 mm
  less" does not mean restating everything

Checkpoints already exist; this is the record and the addressing on top.

Effort: half a session. Low difficulty, high effect on how it feels to use.

## 5. The vocabulary — what makes "just ask" work

A designer says baggy, cropped, boxy, relaxed, slim, balloon, cocoon, A-line.
Each needs a default magnitude and a set of parameters. The leg silhouettes
(barrel, bootcut, skinny, flare) are the pattern, hardcoded in
`planner.silhouette_profile`.

This wants to be a data file a designer can edit rather than constants in
Python, because the right value for "baggy" is a matter of taste and era, and
whoever is using it knows better than the code does.

Effort: half a session, plus someone with taste to fill it in.

## 6. The remaining operations

Flat pattern-making is a closed vocabulary — maybe ten primitives, and every
garment is a composition of them. Four exist. In order of how often a designer
reaches for them:

| Operation | State | Notes |
|---|---|---|
| Ease / width | **done** | `plan_width_change` |
| Length / rise | **done** | `plan_vertical_change` |
| Taper profile | **done** | `Profile`, named silhouettes |
| Grading | partly | CLO has native APIs; mostly wiring |
| Edge reshape | missing | necklines, armhole scoop, hem curve. Small. |
| Piece split / merge | missing | yokes, panels, waistbands, cuffs. Moderate. |
| Shoulder / armhole relocation | missing | raglan, dropped shoulder. Moderate. |
| Seam migration | missing | the S-twist, princess line moves. Hard. |
| Dart manipulation | missing | rotate, split, convert to seam or gather. Hard. |
| Slash and spread | missing | flare, fullness, godets, puff sleeves. Hard. |

The last three are the core skills of pattern-making and the hardest to
automate. They also want a designer's judgement on the drafting method before
anything is committed — there is more than one way to draft a spiral seam, and
only some produce something cuttable rather than something that merely looks
right in 3D.

Effort: edge reshape and piece split, one session together. Darts and
slash-and-spread, two sessions. Seam migration, one.

## 7. Closing the loop on "exactly"

"Exactly what they want" implies checking. `ExportPOM` gives CLO's own point
of measure data, so a reply can say "you asked for a 110 cm hip; it measures
109.4" rather than claiming success. Also worth fixing camera angles in
`clo_look` so two versions are actually comparable side by side.

Effort: a quarter session.

## The useful threshold

Steps 0–2, 4 and 5 — roughly two sessions — give this:

> open a bundled garment or draft a block, ask for changes in plain language,
> see them, tweak, and step back a version when a tweak was wrong

limited to the four operations that exist. That is already most of what was
asked for. Step 3 then roughly doubles what can be asked, and step 6 fills in
the rest.

The order matters more than the total. Sewing before operations, declared
effects before truing, truing before darts. Build it the other way round and
most of it gets rewritten.
