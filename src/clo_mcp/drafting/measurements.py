"""Body measurements a draft needs, and how to fill in the ones you lack.

Nobody has all ten measurements to hand, least of all for a game character.
So the required set is small -- height and chest -- and everything else is
derived from standard proportional relationships, each of which is a named,
documented, overridable field rather than a number buried in the draft.

The proportions are the usual drafting approximations. They produce a
believable block, not a fitted one. A designer will want to adjust them, which
is the point of their being here rather than inline.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace


@dataclass
class Measurements:
    """All lengths in millimetres, all circumferences full (not half).

    Only ``height`` and ``chest`` are required. Any field left as None is
    derived in :meth:`resolved`.
    """

    height: float
    chest: float

    waist: float | None = None
    hip: float | None = None
    neck: float | None = None
    shoulder: float | None = None        # side neck point to shoulder tip
    across_back: float | None = None     # shoulder tip to shoulder tip, across
    nape_to_waist: float | None = None   # centre back length
    scye_depth: float | None = None      # nape down to underarm level
    sleeve_length: float | None = None   # shoulder tip to wrist
    bicep: float | None = None
    wrist: float | None = None

    # Lower body
    rise: float | None = None            # waist to crotch, sitting (crotch depth)
    inseam: float | None = None          # crotch to floor
    thigh: float | None = None
    knee: float | None = None
    ankle: float | None = None

    label: str = ""

    def resolved(self) -> "Measurements":
        """A copy with every field filled in.

        Ratios below are standard drafting proportions. Where a measurement
        relates more reliably to the chest than to height, it is taken from
        the chest.
        """
        chest = self.chest
        height = self.height
        hip = self.hip if self.hip is not None else chest * 1.03
        return replace(
            self,
            waist=self.waist if self.waist is not None else chest * 0.84,
            hip=self.hip if self.hip is not None else chest * 1.03,
            neck=self.neck if self.neck is not None else chest * 0.40,
            shoulder=self.shoulder if self.shoulder is not None else chest * 0.155,
            across_back=(
                self.across_back if self.across_back is not None else chest * 0.40
            ),
            nape_to_waist=(
                self.nape_to_waist if self.nape_to_waist is not None
                else height * 0.245
            ),
            scye_depth=(
                self.scye_depth if self.scye_depth is not None
                else chest * 0.24
            ),
            sleeve_length=(
                self.sleeve_length if self.sleeve_length is not None
                else height * 0.33
            ),
            bicep=self.bicep if self.bicep is not None else chest * 0.33,
            wrist=self.wrist if self.wrist is not None else chest * 0.18,
            rise=self.rise if self.rise is not None else height * 0.158,
            inseam=self.inseam if self.inseam is not None else height * 0.45,
            thigh=self.thigh if self.thigh is not None else hip * 0.58,
            knee=self.knee if self.knee is not None else hip * 0.40,
            ankle=self.ankle if self.ankle is not None else hip * 0.27,
        )

    def validate(self) -> list[str]:
        """Complaints about measurements that would draft into nonsense."""
        problems: list[str] = []
        m = self.resolved()
        if m.height <= 0 or m.chest <= 0:
            problems.append("height and chest must both be positive")
            return problems
        if m.height < 500 or m.height > 2500:
            problems.append(
                f"height is {m.height:.0f} mm -- measurements are in "
                "millimetres, so a person is roughly 1500-2000"
            )
        if m.chest < 400 or m.chest > 2000:
            problems.append(
                f"chest is {m.chest:.0f} mm; expected a full circumference in "
                "millimetres, roughly 700-1400 for an adult"
            )
        if m.scye_depth is not None and m.nape_to_waist is not None:
            if m.scye_depth >= m.nape_to_waist:
                problems.append(
                    f"scye depth ({m.scye_depth:.0f}) is not shorter than "
                    f"nape to waist ({m.nape_to_waist:.0f}), so the underarm "
                    "would sit at or below the waist"
                )
        if m.across_back is not None and m.across_back >= m.chest / 2:
            problems.append(
                f"across back ({m.across_back:.0f}) is at least half the chest "
                f"({m.chest:.0f}); the armscye would have no width"
            )
        if m.bicep is not None and m.wrist is not None and m.wrist > m.bicep:
            problems.append("wrist is wider than bicep")
        if m.knee is not None and m.thigh is not None and m.knee > m.thigh:
            problems.append("knee is wider than thigh")
        if m.ankle is not None and m.knee is not None and m.ankle > m.knee:
            problems.append("ankle is wider than knee")
        if m.rise is not None and m.inseam is not None:
            if m.rise + m.inseam > m.height:
                problems.append(
                    f"rise ({m.rise:.0f}) plus inseam ({m.inseam:.0f}) exceeds "
                    f"the whole height ({m.height:.0f})"
                )
        return problems

    def summary(self) -> dict[str, float]:
        m = self.resolved()
        return {
            k: round(v, 1)
            for k, v in vars(m).items()
            if isinstance(v, (int, float))
        }


# Rough unisex presets, for when there is no body to measure -- a game
# character, or a first pass. Chest-driven, which is how ready-to-wear sizing
# works.
SIZE_PRESETS: dict[str, Measurements] = {
    "xs": Measurements(height=1700, chest=860, label="XS"),
    "s": Measurements(height=1730, chest=910, label="S"),
    "m": Measurements(height=1760, chest=970, label="M"),
    "l": Measurements(height=1790, chest=1030, label="L"),
    "xl": Measurements(height=1810, chest=1100, label="XL"),
    "xxl": Measurements(height=1830, chest=1170, label="XXL"),
}


def preset(name: str) -> Measurements:
    key = name.strip().lower()
    if key not in SIZE_PRESETS:
        raise KeyError(
            f"no preset {name!r}; available: {', '.join(sorted(SIZE_PRESETS))}"
        )
    return SIZE_PRESETS[key]
