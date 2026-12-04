"""What this CLO build can actually do.

The published API docs do not match every shipped binary, and the functions
needed to edit an existing pattern arrived across several releases.  Rather
than reading a version string and hoping, we ask the live process what
functions it has and gate features on that.  When something is missing we can
then say which release introduced it instead of failing obscurely.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# function name -> the CLO API release that introduced it, for error messages
INTRODUCED = {
    "MovePatternPoint": "V8.0.3 (Aug 2025); bugs fixed in V9.0.0 and V9.1.1",
    "GetPatternOutlinePoints": "V11.0.0 (Aug 2026)",
    "GetPatternBaselinePoints": "V11.0.0 (Aug 2026)",
    "GetPatternInternalShapePoints": "V11.0.0 (Aug 2026)",
    "GetPatternLineInfo": "V11.0.0 (Aug 2026)",
    "GetIntersectionPoints": "V11.0.0 (Aug 2026)",
    "GetPatternOnBodyDetails": "V11.0.0 (Aug 2026)",
    "SetPatternPointsGradingPositionOffsets": "V11.0.1 (Oct 2026)",
    "GetPatternGroupsBySeamlineConnectivity": "V11.0.1 (Oct 2026)",
    "ExportThumbnail2D": "V11.0.1 (Oct 2026)",
}


@dataclass(frozen=True)
class Feature:
    name: str
    summary: str
    #  Every function in a group must be present for the feature to work.
    required: tuple[tuple[str, str], ...]
    #  Any one of these will do; the first present is used.
    alternatives: tuple[tuple[str, tuple[str, ...]], ...] = ()


FEATURES: tuple[Feature, ...] = (
    Feature(
        "read_pieces",
        "list pattern pieces and read their outlines",
        (("pattern_api", "GetPatternCount"),
         ("pattern_api", "GetPatternOutlinePoints")),
    ),
    Feature(
        "read_lines",
        "measure individual seams and locate them on a piece",
        (("pattern_api", "GetPatternLineInfo"),),
    ),
    Feature(
        "identify_on_body",
        "work out which piece is a leg, a sleeve or a front without guessing "
        "from its name",
        (("pattern_api", "GetPatternOnBodyDetails"),),
    ),
    Feature(
        "edit_points",
        "change a piece's shape",
        (("pattern_api", "MovePatternPoint"),),
    ),
    Feature(
        "seam_groups",
        "see which pieces are sewn together, so an edit can keep seams matched",
        (("pattern_api", "GetSeamlinePairGroupListInPattern"),),
    ),
    Feature(
        "create_pieces",
        "draft new pattern pieces into the scene",
        (("pattern_api", "CreatePatternWithPoints"),),
    ),
    Feature(
        "sew",
        "sew drafted pieces together, rather than leaving that to be done by "
        "hand in CLO",
        (),
        (("pattern_api", ("AddSeamlinePairGroup", "AddSeamlinePairGroupPartial",
                          "AddSeamlinePair", "AddSegmentSewing")),),
    ),
    Feature(
        "grading",
        "resize through CLO's own grading machinery rather than moving points",
        (("pattern_api", "SetPatternPointsGradingPositionOffsets"),),
    ),
    Feature(
        "look",
        "take snapshots back for review",
        (),
        (("export_api", ("ExportThumbnail3D", "ExportStdViewImage")),),
    ),
    Feature(
        "look_2d",
        "snapshot the 2D pattern window as displayed",
        (),
        (("export_api", ("ExportThumbnail2D", "ExportSnapshot2D")),),
    ),
    Feature(
        "simulate",
        "run the cloth simulation",
        (),
        (("utility_api", ("Simulate", "SimulateGarment", "StartSimulation",
                          "SimulationOn", "DoSimulation")),),
    ),
    Feature(
        "checkpoint",
        "save a restore point before editing, since CLO offers no undo here",
        (),
        (("export_api", ("ExportZPrj", "ExportZPrjW", "SaveProject")),),
    ),
)


@dataclass
class Capabilities:
    version: str = "unknown"
    surface: dict[str, list[str]] = field(default_factory=dict)
    resolved: dict[str, tuple[str, str]] = field(default_factory=dict)
    present: set[str] = field(default_factory=set)
    gaps: dict[str, list[str]] = field(default_factory=dict)

    def has(self, feature: str) -> bool:
        return feature in self.present

    def resolve(self, key: str) -> tuple[str, str]:
        """The (module, function) chosen for an alternatives-based feature."""
        if key not in self.resolved:
            raise KeyError(
                f"no function available in this CLO build for '{key}'"
            )
        return self.resolved[key]

    def require(self, *features: str) -> None:
        missing = [f for f in features if f not in self.present]
        if missing:
            raise RuntimeError(self.explain_missing(missing))

    def explain_missing(self, features: list[str]) -> str:
        lines = ["This CLO build cannot do what that needs."]
        lines.append(f"Reported version: {self.version}")
        for name in features:
            feat = next((f for f in FEATURES if f.name == name), None)
            summary = feat.summary if feat else name
            lines.append(f"\n- {name}: cannot {summary}")
            for fn in self.gaps.get(name, []):
                # gaps record "module.Function"; INTRODUCED is keyed by the
                # bare function name.
                since = INTRODUCED.get(fn.rsplit(".", 1)[-1])
                when = f" -- added in CLO API {since}" if since else ""
                lines.append(f"    missing: {fn}{when}")
        lines.append(
            "\nIf your CLO predates these, upgrading is the only fix; the "
            "functions do not exist to be worked around."
        )
        return "\n".join(lines)

    def summary(self) -> dict[str, object]:
        return {
            "clo_version": self.version,
            "functions_found": sum(len(v) for v in self.surface.values()),
            "modules": sorted(self.surface),
            "can": sorted(self.present),
            "cannot": {k: v for k, v in self.gaps.items()},
        }


def from_probe(probe: dict[str, object]) -> Capabilities:
    surface_raw = probe.get("surface") or {}
    surface = {str(k): list(v) for k, v in surface_raw.items()}  # type: ignore[union-attr]
    caps = Capabilities(version=str(probe.get("version", "unknown")), surface=surface)

    def have(module: str, fn: str) -> bool:
        return fn in surface.get(module, [])

    for feat in FEATURES:
        missing: list[str] = []
        for module, fn in feat.required:
            if not have(module, fn):
                missing.append(f"{module}.{fn}")
        for module, options in feat.alternatives:
            chosen = next((fn for fn in options if have(module, fn)), None)
            if chosen is None:
                missing.append(
                    f"{module}.({' or '.join(options)})"
                )
            else:
                caps.resolved[feat.name] = (module, chosen)
        if missing:
            caps.gaps[feat.name] = missing
        else:
            caps.present.add(feat.name)
    return caps
