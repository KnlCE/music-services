"""Build the zip the Chrome Web Store and Edge Add-ons take for Astra Music Bridge.

Usage: python tools/pack_extension.py [output-dir]   (default: dist/)

The store wants manifest.json at the root of the zip. The zip holds exactly the
files of `browser-extension/`; it is refused when the manifest's version is not
newer than the last one uploaded, so bump it first.
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "browser-extension"


def pack(out_dir: Path) -> Path:
    manifest = json.loads((SOURCE / "manifest.json").read_text(encoding="utf-8"))
    for size in ("16", "32", "48", "128"):
        icon = manifest.get("icons", {}).get(size)
        if not icon or not (SOURCE / icon).is_file():
            raise SystemExit(f"icon {size} missing: the store needs every size the manifest names")
    locale = manifest.get("default_locale")
    if locale and not (SOURCE / "_locales" / locale / "messages.json").is_file():
        raise SystemExit(f"default_locale {locale!r} has no messages.json: Chrome refuses the extension")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"astra-music-bridge-{manifest['version']}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(SOURCE.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(SOURCE).as_posix())
    return target


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist"
    print(pack(out))
