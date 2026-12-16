#!/usr/bin/env python3
"""Regenerate ``sets_db.json`` from VPMU's BSD-3-Clause set tables.

Maintenance script — not imported by the application at runtime (the
generated ``sets_db.json`` is loaded by ``sets_db.py``). It is
importable, though: the parser and license-gate functions below can be
called by tests without running ``main()``.

Source: https://github.com/VPMUnleashed/vpmu
Files:  ``src/vpmu-app/rombuild/sets.cpp``, ``sets.h`` and
``sets_data.cpp``. Only material from files whose first line is exactly
``// license:BSD-3-Clause`` is adapted; this script hard-aborts if any
of the three files fails that check.

Usage:
    python3 regen_sets_data.py [--source-dir DIR]

Without arguments the three files are downloaded from the GitHub raw
URLs. With ``--source-dir DIR`` they are read from disk instead.
The output is always written next to this script (``sets_db.json`` and
``sets_db.manifest.json`` in the same directory), regardless of the
current working directory. If the parsed data is identical to the
existing ``sets_db.json``'s data section, nothing is written.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO_URL = "https://github.com/VPMUnleashed/vpmu"
RAW_BASE = (
    "https://raw.githubusercontent.com/VPMUnleashed/vpmu/main/"
    "src/vpmu-app/rombuild"
)
SOURCE_FILES = ("sets.cpp", "sets.h", "sets_data.cpp")
BSD_HEADER = "// license:BSD-3-Clause"

_HERE = Path(__file__).resolve().parent
DATA_PATH = _HERE / "sets_db.json"
MANIFEST_PATH = _HERE / "sets_db.manifest.json"
UPSTREAM_REPO = "VPMUnleashed/vpmu"
COMMITS_API_URL = (
    "https://api.github.com/repos/VPMUnleashed/vpmu/commits"
    "?path=src/vpmu-app/rombuild/sets_data.cpp&per_page=1"
)


class LicenseError(RuntimeError):
    """A source file did not carry the required BSD-3-Clause header."""


# ---------------------------------------------------------------------------
# License gate
# ---------------------------------------------------------------------------

def verify_license_header(text: str, filename: str = "<string>") -> None:
    """Raise :class:`LicenseError` unless *text*'s first line is the BSD header."""
    first_line = text.splitlines()[0] if text.splitlines() else ""
    if first_line != BSD_HEADER:
        raise LicenseError(
            f"{filename}: first line is {first_line!r}, expected exactly "
            f"{BSD_HEADER!r}; refusing to adapt material that is not "
            "marked BSD-3-Clause"
        )


# Backwards/alternate name for the same gate.
verify_bsd_header = verify_license_header


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

_NUM = r"(0[xX][0-9a-fA-F]+|\d+)"
_STR = r'"((?:[^"\\]|\\.)*)"'

_ENTRY_RE = re.compile(
    r"\{\s*" + _STR + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*\}"
)
_ARRAY_RE = re.compile(
    r"static\s+const\s+KnownFile\s+(\w+)\s*\[\s*\]\s*=\s*\{(.*?)\};",
    re.DOTALL,
)
_SINGLE_RE = re.compile(
    r"static\s+const\s+KnownFile\s+(\w+)\s*=\s*\{\s*" + _STR +
    r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*\}\s*;"
)


def _unescape(s: str) -> str:
    return s.replace('\\"', '"').replace("\\\\", "\\")


def _entry(match) -> tuple:
    return (_unescape(match.group(1)), int(match.group(2), 0),
            int(match.group(3), 0))


def parse_known_file_arrays(text: str) -> dict:
    """All ``static const KnownFile <name>[] = { ... };`` arrays."""
    arrays = {}
    for m in _ARRAY_RE.finditer(text):
        arrays[m.group(1)] = [_entry(e) for e in _ENTRY_RE.finditer(m.group(2))]
    return arrays


def parse_known_file_singles(text: str) -> dict:
    """Named single KnownFiles, e.g. ``kernel_2021``."""
    return {
        m.group(1): (_unescape(m.group(2)), int(m.group(3), 0),
                     int(m.group(4), 0))
        for m in _SINGLE_RE.finditer(text)
    }


def _block(text: str, decl_re: str) -> str:
    m = re.search(decl_re + r"\s*=\s*\{(.*?)\};", text, re.DOTALL)
    return m.group(1) if m else ""


def parse_sets_data(text: str) -> dict:
    """Parse the full contents of ``sets_data.cpp`` into Python structures.

    Returns a dict with keys ``arrays``, ``singles``, ``spike2_root``,
    ``spike1_sets``, ``spike2_sets``, ``cgc_roms`` and ``fh2_roms``.
    Missing sections yield empty lists/dicts, so small synthetic
    snippets can be fed to this function in tests.
    """
    arrays = parse_known_file_arrays(text)
    singles = parse_known_file_singles(text)

    def resolve(name: str):
        if name not in arrays:
            raise ValueError(f"reference to unknown KnownFile array {name!r}")
        return list(arrays[name])

    # spike2_root(<array>)
    spike2_root: list = []
    m = re.search(r"spike2_root\s*\(\s*(\w+)\s*\)", text)
    if m:
        spike2_root = resolve(m.group(1))

    # spike1_sets[]
    spike1_sets = []
    block = _block(text, r"const\s+KnownSet\s+spike1_sets\s*\[\s*\]")
    row_re = re.compile(
        r"\{\s*" + _STR + r"\s*,\s*" + _STR + r"\s*,\s*" + _STR +
        r"\s*,\s*(true|false)\s*,\s*(\w+)\s*\}"
    )
    for r in row_re.finditer(block):
        spike1_sets.append({
            "set": _unescape(r.group(1)),
            "folder": _unescape(r.group(2)),
            "title": _unescape(r.group(3)),
            "video_key": r.group(4) == "true",
            "files": resolve(r.group(5)),
        })

    # spike2_sets[] — kernel is a named single or an inline KnownFile.
    spike2_sets = []
    block = _block(text, r"const\s+Spike2Set\s+spike2_sets\s*\[\s*\]")
    row2_re = re.compile(
        r"\{\s*" + _STR + r"\s*,\s*" + _STR + r"\s*,\s*" + _STR +
        r"\s*,\s*(?:\{\s*" + _STR + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM +
        r"\s*\}|(\w+))\s*,\s*(\w+)\s*\}"
    )
    for r in row2_re.finditer(block):
        if r.group(7) is not None:  # named single, e.g. kernel_2021
            if r.group(7) not in singles:
                raise ValueError(f"unknown kernel single {r.group(7)!r}")
            kernel = singles[r.group(7)]
        else:  # inline { "boot/zImage", size, crc }
            kernel = (_unescape(r.group(4)), int(r.group(5), 0),
                      int(r.group(6), 0))
        spike2_sets.append({
            "set": _unescape(r.group(1)),
            "folder": _unescape(r.group(2)),
            "title": _unescape(r.group(3)),
            "kernel": kernel,
            "own": resolve(r.group(8)),
        })

    # cgc_roms_<key>(<array>) spans
    cgc_roms = {}
    for m in re.finditer(r"cgc_roms_(\w+)\s*\(\s*(\w+)\s*\)", text):
        cgc_roms[m.group(1)] = resolve(m.group(2))

    # fh2_roms(<array>)
    fh2_roms: list = []
    m = re.search(r"fh2_roms\s*\(\s*(\w+)\s*\)", text)
    if m:
        fh2_roms = resolve(m.group(1))

    return {
        "arrays": arrays,
        "singles": singles,
        "spike2_root": spike2_root,
        "spike1_sets": spike1_sets,
        "spike2_sets": spike2_sets,
        "cgc_roms": cgc_roms,
        "fh2_roms": fh2_roms,
    }


# ---------------------------------------------------------------------------
# Rendering (JSON data file + manifest)
# ---------------------------------------------------------------------------

#: The BSD attribution text carried in the data file's "attribution"
#: field — the text that used to head the generated sets_data.py module.
ATTRIBUTION_TEXT = """GENERATED by regen_sets_data.py — do not edit by hand.

Stern Spike / Chicago Gaming / FunHouse 2.0 ROM set database: for each
set, the files PinMAME checks, by name, size and CRC-32.

Source: https://github.com/VPMUnleashed/vpmu
    src/vpmu-app/rombuild/sets_data.cpp (with sets.h / sets.cpp)

Attribution and license: this data is adapted from files in the VPMU
repository (VPMUnleashed/vpmu, by the PinMAME/VPMU authors) whose first
line marks them ``// license:BSD-3-Clause``; under that repository's
licensing note those files are under the BSD 3-Clause License.
Redistribution and use in source and binary forms, with or without
modification, are permitted provided that (1) redistributions of source
code retain the above copyright notice, this list of conditions and
the following disclaimer; (2) redistributions in binary form reproduce
the above copyright notice, this list of conditions and the following
disclaimer in the documentation and/or other materials provided with
the distribution; and (3) neither the name of the copyright holder nor
the names of its contributors may be used to endorse or promote
products derived from this software without specific prior written
permission. THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND
CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES ARE
DISCLAIMED; IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

Regenerate with:
    python3 backend/services/spike/regen_sets_data.py [--source-dir DIR]
"""


def _file_list(files) -> list:
    return [[name, size, crc] for name, size, crc in files]


def build_payload(parsed: dict, db_version: str,
                  upstream_commit: str | None = None) -> dict:
    """Build the sets_db.json payload object from parsed C++ tables.

    *db_version* is the upstream snapshot date (``YYYY-MM-DD``) — the
    database version is the date. ``upstream_repo`` is fixed by the
    format.
    """
    data = {
        "spike2_root": _file_list(parsed["spike2_root"]),
        "spike2_sets": [
            {
                "set": s["set"],
                "folder": s["folder"],
                "title": s["title"],
                "kernel": list(s["kernel"]),
                "own": _file_list(s["own"]),
            }
            for s in parsed["spike2_sets"]
        ],
        "spike1_sets": [
            {
                "set": s["set"],
                "folder": s["folder"],
                "title": s["title"],
                "video_key": bool(s["video_key"]),
                "files": _file_list(s["files"]),
            }
            for s in parsed["spike1_sets"]
        ],
        "cgc_roms": {
            key: _file_list(files)
            for key, files in parsed["cgc_roms"].items()
        },
        "fh2_roms": _file_list(parsed["fh2_roms"]),
    }
    return {
        "format_version": 1,
        "db_version": db_version,
        "upstream": {
            "repo": UPSTREAM_REPO,
            "commit": upstream_commit,
        },
        "attribution": ATTRIBUTION_TEXT,
        "data": data,
    }


def _render_json(obj) -> bytes:
    text = json.dumps(obj, sort_keys=True, indent=1, ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def render_data_file(payload: dict) -> bytes:
    """Deterministic JSON bytes for the data file."""
    return _render_json(payload)


def counts_of(payload: dict) -> dict:
    data = payload["data"]
    return {
        "spike2_sets": len(data["spike2_sets"]),
        "spike1_sets": len(data["spike1_sets"]),
        "spike2_root": len(data["spike2_root"]),
        "cgc_lists": len(data["cgc_roms"]),
        "fh2_roms": len(data["fh2_roms"]),
    }


def render_manifest(payload: dict, data_bytes: bytes) -> bytes:
    """Deterministic JSON bytes for the companion manifest."""
    manifest = {
        "format_version": 1,
        "db_version": payload["db_version"],
        "data_file": "sets_db.json",
        "sha256": hashlib.sha256(data_bytes).hexdigest(),
        "size": len(data_bytes),
        "counts": counts_of(payload),
        "upstream_commit": payload["upstream"]["commit"],
    }
    return _render_json(manifest)


def _read_existing(data_path: Path):
    """(data_section, db_version) of an existing file, or (None, None)."""
    try:
        obj = json.loads(data_path.read_text(encoding="utf-8"))
        data = obj["data"]
        db_version = obj["db_version"]
        if not isinstance(db_version, str):
            return None, None
        return data, db_version
    except Exception:
        return None, None


def write_database(parsed: dict, upstream_commit=None, db_version=None,
                   data_path: Path = DATA_PATH,
                   manifest_path: Path = MANIFEST_PATH):
    """Write sets_db.json + manifest unless the data is unchanged.

    Returns (payload, changed, old_db_version). When an existing valid
    data file's data section is identical to the newly parsed data,
    nothing is written and ``changed`` is False. Otherwise the new
    file is stamped with *db_version* (default: today's date, UTC) —
    even when that equals the existing file's date: a same-day
    regeneration rewrites the file and the manifest hash changes.
    """
    existing_data, old_db_version = _read_existing(data_path)
    probe = build_payload(parsed, "1970-01-01",
                          upstream_commit=upstream_commit)
    if existing_data is not None and existing_data == probe["data"]:
        return probe, False, old_db_version
    if db_version is None:
        db_version = datetime.now(timezone.utc).date().isoformat()
    payload = build_payload(parsed, db_version,
                            upstream_commit=upstream_commit)
    # Validate the rendered payload through the runtime loader's strict
    # schema checks before writing anything to disk.
    try:
        from backend.services.spike import sets_db as _sets_db
    except ImportError:
        import importlib.util

        _spec = importlib.util.spec_from_file_location(
            "_regen_sets_db", _HERE / "sets_db.py"
        )
        _sets_db = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_sets_db)
    _sets_db.validate_payload(payload)
    data_bytes = render_data_file(payload)
    data_path.write_bytes(data_bytes)
    manifest_path.write_bytes(render_manifest(payload, data_bytes))
    return payload, True, old_db_version


def fetch_upstream_commit() -> str | None:
    """Latest commit sha touching sets_data.cpp upstream, or None."""
    try:
        req = urllib.request.Request(
            COMMITS_API_URL, headers={"User-Agent": "vpx-manager-regen"})
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
            commits = json.loads(resp.read().decode("utf-8"))
        sha = commits[0]["sha"]
        return sha if isinstance(sha, str) and sha else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Obtaining sources + main
# ---------------------------------------------------------------------------

def obtain_sources(source_dir: str | None) -> dict:
    """Return {filename: text} for the three source files, license-verified."""
    texts = {}
    for name in SOURCE_FILES:
        if source_dir:
            text = (Path(source_dir) / name).read_text(encoding="utf-8")
        else:
            url = f"{RAW_BASE}/{name}"
            with urllib.request.urlopen(url, timeout=15) as resp:  # noqa: S310 (fixed URL)
                text = resp.read().decode("utf-8")
        verify_license_header(text, name)
        texts[name] = text
    return texts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source-dir", default=None,
                    help="directory containing sets.cpp, sets.h, sets_data.cpp "
                         "(default: download from GitHub)")
    args = ap.parse_args(argv)
    try:
        texts = obtain_sources(args.source_dir)
    except LicenseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    parsed = parse_sets_data(texts["sets_data.cpp"])
    if (not parsed["spike2_sets"]
            or not parsed["spike2_root"]
            or not parsed["spike1_sets"]):
        print(
            "error: parsed sets_data.cpp is missing required sections "
            f"(spike2_sets={len(parsed['spike2_sets'])}, "
            f"spike2_root={len(parsed['spike2_root'])}, "
            f"spike1_sets={len(parsed['spike1_sets'])}); refusing to write",
            file=sys.stderr,
        )
        return 1
    upstream_commit = None if args.source_dir else fetch_upstream_commit()
    payload, changed, old_db_version = write_database(
        parsed, upstream_commit=upstream_commit)
    if not changed:
        print("unchanged")
        return 0
    counts = counts_of(payload)
    print(
        f"wrote {DATA_PATH} (+ {MANIFEST_PATH.name}): "
        f"{counts['spike2_sets']} spike2 sets, "
        f"{counts['spike1_sets']} spike1 sets, "
        f"{counts['spike2_root']} spike2 root files, "
        f"{counts['cgc_lists']} cgc rom lists, "
        f"{counts['fh2_roms']} fh2 roms; "
        f"db_version {old_db_version} -> {payload['db_version']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
