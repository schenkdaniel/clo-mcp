"""Dump this CLO build's real API surface. Run once, inside CLO.

    CLO -> Main Menu -> Edit -> Python Script
    paste this whole file into the editor, press Run

It changes nothing in your project. It reads the list of functions CLO
actually exposes, the asset folder, and the version, and writes them to

    <your Documents>\\clo-probe.json

Everything in this repo's capability model is an assumption until this has
run. One pass settles all of it.
"""

import json
import os
import sys
import traceback

MODULES = (
    "pattern_api", "fabric_api", "import_api", "export_api",
    "utility_api", "rest_api", "gui_api", "ApiTypes",
)

# The functions the server's features are gated on, and the CLO release each
# arrived in -- so the report says plainly what this build can and cannot do.
WANTED = {
    "pattern_api": [
        ("GetPatternCount", "V3.x"),
        ("GetPatternPieceName", "V3.x"),
        ("MovePatternPoint", "V8.0.3 Aug 2025"),
        ("GetPatternOutlinePoints", "V11.0.0 Aug 2026"),
        ("GetPatternLineInfo", "V11.0.0 Aug 2026"),
        ("GetPatternBaselinePoints", "V11.0.0 Aug 2026"),
        ("GetPatternInternalShapePoints", "V11.0.0 Aug 2026"),
        ("GetIntersectionPoints", "V11.0.0 Aug 2026"),
        ("GetPatternOnBodyDetails", "V11.0.0 Aug 2026"),
        ("GetSeamlinePairGroupListInPattern", "V11.x"),
        ("GetPatternGroupsBySeamlineConnectivity", "V11.0.1 Oct 2026"),
        ("AddSeamlinePairGroupPartial", "V11.0.1 Oct 2026"),
        ("SetPatternPointsGradingPositionOffsets", "V11.0.1 Oct 2026"),
        ("CreatePatternWithPoints", "V3.x"),
    ],
    "export_api": [
        ("ExportThumbnail3D", "V3.x"),
        ("ExportThumbnail2D", "V11.0.1 Oct 2026"),
        ("ExportZPrjW", "V3.x"),
        ("ExportGLTF", "V11.0.1 Oct 2026"),
        ("ExportPOM", "V3.x"),
    ],
    "import_api": [("ImportFileW", "V3.x")],
    "utility_api": [("GetCLOAssetFolderPath", "V3.x")],
}


def documents_dir():
    for key in ("USERPROFILE", "HOME"):
        base = os.environ.get(key)
        if base and os.path.isdir(os.path.join(base, "Documents")):
            return os.path.join(base, "Documents")
    return os.path.expanduser("~")


def main():
    report = {
        "python": sys.version,
        "platform": sys.platform,
        "modules_found": [],
        "modules_missing": [],
        "surface": {},
        "function_count": 0,
        "version": "unknown",
        "wanted": {},
        "assets": {},
        "errors": [],
    }

    loaded = {}
    for name in MODULES:
        try:
            loaded[name] = __import__(name)
            report["modules_found"].append(name)
        except Exception as exc:
            report["modules_missing"].append({"module": name, "error": str(exc)})

    for name, mod in loaded.items():
        names = []
        for attr in dir(mod):
            if attr.startswith("_"):
                continue
            try:
                if callable(getattr(mod, attr)):
                    names.append(attr)
            except Exception:
                continue
        report["surface"][name] = sorted(names)
    report["function_count"] = sum(len(v) for v in report["surface"].values())

    util = loaded.get("utility_api")
    if util is not None:
        for getter in ("GetCLOVersion", "GetVersion", "GetCloVersion",
                       "GetAppVersion", "GetProgramVersion"):
            fn = getattr(util, getter, None)
            if fn is None:
                continue
            try:
                got = fn()
            except Exception:
                continue
            if got:
                report["version"] = "%s -> %s" % (getter, got)
                break

    for module, entries in WANTED.items():
        have = set(report["surface"].get(module, []))
        for fn, since in entries:
            report["wanted"]["%s.%s" % (module, fn)] = {
                "present": fn in have, "since": since,
            }

    # What this install ships, which decides whether drafting matters at all.
    if util is not None and hasattr(util, "GetCLOAssetFolderPath"):
        try:
            root = util.GetCLOAssetFolderPath(True)
            report["assets"]["root"] = str(root)
            counts = {}
            listing = []
            if root and os.path.isdir(str(root)):
                for dirpath, _dirs, files in os.walk(str(root)):
                    for fname in files:
                        ext = os.path.splitext(fname)[1].lower()
                        if ext in (".zpac", ".zprj", ".zmod", ".zblc", ".avt"):
                            counts[ext] = counts.get(ext, 0) + 1
                            if len(listing) < 400:
                                listing.append(
                                    os.path.relpath(
                                        os.path.join(dirpath, fname), str(root))
                                    .replace("\\", "/"))
            else:
                report["assets"]["note"] = "asset root is not a readable directory"
            report["assets"]["counts"] = counts
            report["assets"]["files"] = sorted(listing)
        except Exception as exc:
            report["errors"].append("asset walk: %s" % exc)
            report["errors"].append(traceback.format_exc(limit=4))

    out = os.path.join(documents_dir(), "clo-probe.json")
    with open(out, "w") as fh:
        json.dump(report, fh, indent=1)

    print("=" * 62)
    print("clo-mcp probe")
    print("=" * 62)
    print("version    : %s" % report["version"])
    print("modules    : %s" % ", ".join(report["modules_found"]))
    if report["modules_missing"]:
        print("MISSING    : %s"
              % ", ".join(m["module"] for m in report["modules_missing"]))
    print("functions  : %d" % report["function_count"])
    print("")
    print("what this build can do:")
    for key in sorted(report["wanted"]):
        info = report["wanted"][key]
        print("  [%s] %-52s %s"
              % ("yes" if info["present"] else " NO", key, info["since"]))
    print("")
    if report["assets"]:
        print("assets     : %s" % report["assets"].get("root", "?"))
        print("             %s" % (report["assets"].get("counts") or "none found"))
    print("")
    print("written to : %s" % out)
    print("=" * 62)


try:
    main()
except Exception:
    traceback.print_exc()
