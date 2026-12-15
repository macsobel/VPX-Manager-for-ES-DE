#!/usr/bin/env python3
"""Regenerate ``sets_data.py`` from VPMU's BSD-3-Clause set tables.

Maintenance script — not imported by the application at runtime (the
generated ``sets_data.py`` is). It is importable, though: the parser and
license-gate functions below can be called by tests without running
``main()``.

Source: https://github.com/VPMUnleashed/vpmu
Files:  ``src/vpmu-app/rombuild/sets.cpp``, ``sets.h`` and
``sets_data.cpp``. Only material from files whose first line is exactly
``// license:BSD-3-Clause`` is adapted; this script hard-aborts if any
of the three files fails that check.

Usage:
    python3 regen_sets_data.py [--source-dir DIR]

Without arguments the three files are downloaded from the GitHub raw
URLs. With ``--source-dir DIR`` they are read from disk instead.
The output is always written next to this script (``sets_data.py`` in
the same directory), regardless of the current working directory.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from pathlib import Path

REPO_URL = "https://github.com/VPMUnleashed/vpmu"
RAW_BASE = (
    "https://raw.githubusercontent.com/VPMUnleashed/vpmu/main/"
    "src/vpmu-app/rombuild"
)
SOURCE_FILES = ("sets.cpp", "sets.h", "sets_data.cpp")
BSD_HEADER = "// license:BSD-3-Clause"

OUTPUT_PATH = Path(__file__).resolve().parent / "sets_data.py"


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
# Rendering
# ---------------------------------------------------------------------------

_GENERATED_HEADER = '''"""GENERATED by regen_sets_data.py — do not edit by hand.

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
'''


def _fmt_files(files) -> str:
    return "[" + ", ".join(repr(tuple(f)) for f in files) + "]"


def render_sets_data(parsed: dict) -> str:
    lines = [_GENERATED_HEADER]
    lines.append(f"SPIKE2_ROOT = {_fmt_files(parsed['spike2_root'])}")
    lines.append("")
    lines.append("SPIKE2_SETS = [")
    for s in parsed["spike2_sets"]:
        lines.append(
            "    {'set': %r, 'folder': %r, 'title': %r, 'kernel': %r, "
            "'own': %s}," % (s["set"], s["folder"], s["title"],
                             tuple(s["kernel"]), _fmt_files(s["own"]))
        )
    lines.append("]")
    lines.append("")
    lines.append("SPIKE1_SETS = [")
    for s in parsed["spike1_sets"]:
        lines.append(
            "    {'set': %r, 'folder': %r, 'title': %r, 'video_key': %r, "
            "'files': %s}," % (s["set"], s["folder"], s["title"],
                               s["video_key"], _fmt_files(s["files"]))
        )
    lines.append("]")
    lines.append("")
    lines.append("CGC_ROMS = {")
    for key in sorted(parsed["cgc_roms"]):
        lines.append(f"    {key!r}: {_fmt_files(parsed['cgc_roms'][key])},")
    lines.append("}")
    lines.append("")
    lines.append(f"FH2_ROMS = {_fmt_files(parsed['fh2_roms'])}")
    lines.append("")
    return "\n".join(lines)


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
            with urllib.request.urlopen(url) as resp:  # noqa: S310 (fixed URL)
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
    OUTPUT_PATH.write_text(render_sets_data(parsed), encoding="utf-8")
    print(
        f"wrote {OUTPUT_PATH}: {len(parsed['spike2_sets'])} spike2 sets, "
        f"{len(parsed['spike1_sets'])} spike1 sets, "
        f"{len(parsed['spike2_root'])} spike2 root files, "
        f"{len(parsed['cgc_roms'])} cgc rom lists, "
        f"{len(parsed['fh2_roms'])} fh2 roms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
