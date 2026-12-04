"""Parametric pattern blocks.

A block (or sloper) is the foundation a garment is drafted from, not a
garment itself. Flat pattern-making works by manipulating blocks: add ease,
drop a shoulder, slash and spread, change a neckline, add a collar. So a
correct bodice block plus a sleeve that sets into it is worth more to a
designer than any number of finished garments -- she can draft anything from
the first and only edit the second.

Everything here is ordinary geometry with no CLO dependency, so it is fully
testable offline and the drafts can be checked before anything is created in
CLO.
"""

from .measurements import Measurements, SIZE_PRESETS
from .block import DraftedBlock, DraftedPiece, SeamDeclaration
from .bodice import draft_bodice
from .sleeve import draft_sleeve

__all__ = [
    "Measurements", "SIZE_PRESETS", "DraftedBlock", "DraftedPiece",
    "SeamDeclaration", "draft_bodice", "draft_sleeve",
]
