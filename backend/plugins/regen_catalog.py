"""Regenerate the published plugin catalog from the bundled manifests.

The catalog (``plugins_catalog.json`` next to this script) is the
official plugin list the app checks against the copy published on
GitHub ``main``.  It is *derived* from the bundled plugin manifests
(``bundled/<id>/plugin.json``) so the two can never drift within a
release: run this after adding or editing a bundled plugin, then
commit both regenerated files.

    python -m backend.plugins.regen_catalog [--date YYYY-MM-DD]

Also rewrites ``plugins_catalog.manifest.json`` (catalog version,
byte size, SHA-256) in the same shape the app's catalog check
verifies before adopting a downloaded catalog.
"""

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parents[1]))

from backend.plugins.registry import discover_bundled  # noqa: E402

_CATALOG_FIELDS = (
    "id",
    "name",
    "description",
    "version",
    "min_manager_version",
    "platforms",
    "order",
)


def build_catalog(catalog_version, bundled_dir=None):
    manifests, errors = discover_bundled(bundled_dir)
    if errors:
        raise SystemExit(
            "broken bundled manifests, refusing to build a catalog: "
            + "; ".join(f"{e['id']}: {e['error']}" for e in errors)
        )
    plugins = [
        {field: manifest[field] for field in _CATALOG_FIELDS}
        for manifest in sorted(
            manifests.values(), key=lambda m: (m["order"], m["name"])
        )
    ]
    return {"catalog_version": catalog_version, "plugins": plugins}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--date",
        default=date.today().isoformat(),
        help="catalog_version to stamp (YYYY-MM-DD; default: today)",
    )
    args = parser.parse_args(argv)

    catalog = build_catalog(args.date)
    raw = (json.dumps(catalog, indent=2) + "\n").encode("utf-8")
    (_HERE / "plugins_catalog.json").write_bytes(raw)
    manifest = {
        "catalog_version": args.date,
        "data_file": "plugins_catalog.json",
        "format_version": 1,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    (_HERE / "plugins_catalog.manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"wrote plugins_catalog.json ({len(raw)} bytes, "
        f"{len(catalog['plugins'])} plugins, version {args.date})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
