#!/usr/bin/env python3
"""Pack the .mcpb bundle.

``npx @anthropic-ai/mcpb pack`` is the official tool, but a bundle is only a
zip with a manifest.json at its root, so this builds one with the standard
library and no network. Use either.
"""

from __future__ import annotations

import fnmatch
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist" / "clo-mcp.mcpb"

# Everything the bundle needs and nothing else.
INCLUDE = [
    "manifest.json",
    "entry.py",
    "pyproject.toml",
    "icon.png",
    "README.md",
    "LICENSE",
    "src/clo_mcp/*.py",
    "plugin/*.py",
]


def ignored(rel: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if pat.endswith("/"):
            if rel.startswith(pat) or f"/{pat}" in f"/{rel}":
                return True
        elif fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(Path(rel).name, pat):
            return True
    return False


def main() -> int:
    ignore_file = ROOT / ".mcpbignore"
    patterns = [
        line.strip()
        for line in (ignore_file.read_text().splitlines() if ignore_file.exists() else [])
        if line.strip() and not line.startswith("#")
    ]

    manifest_path = ROOT / "manifest.json"
    if not manifest_path.exists():
        print("manifest.json is missing; a bundle without one cannot install")
        return 1
    manifest = json.loads(manifest_path.read_text())
    for field in ("manifest_version", "name", "version", "description",
                  "author", "server"):
        if field not in manifest:
            print(f"manifest.json is missing the required field {field!r}")
            return 1
    if "name" not in manifest.get("author", {}):
        print("manifest.json author needs a name")
        return 1

    entry = manifest["server"].get("entry_point")
    if entry and not (ROOT / entry).exists():
        print(f"server.entry_point points at {entry}, which does not exist")
        return 1

    files: list[Path] = []
    for pattern in INCLUDE:
        matched = sorted(ROOT.glob(pattern))
        if not matched:
            print(f"  warning: nothing matched {pattern}")
        files.extend(p for p in matched if p.is_file())

    OUT.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for path in files:
            rel = path.relative_to(ROOT).as_posix()
            if ignored(rel, patterns):
                continue
            z.write(path, rel)
            written += 1

    size_kb = OUT.stat().st_size / 1024
    print(f"wrote {OUT.relative_to(ROOT)} -- {written} files, {size_kb:.0f} KB")
    print(f"  {manifest['display_name']} v{manifest['version']} "
          f"({manifest['server']['type']} server)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
