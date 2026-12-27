#!/usr/bin/env python3
"""Regenerate ``sets_db.json`` from VPMU's BSD-3-Clause set tables.

Maintenance script, not imported by the application at runtime (the
generated ``sets_db.json`` is loaded by ``sets_db.py``). It is
importable, though: the parser and license-gate functions below can be
called by tests without running ``main()``.

Generates format_version 3 covering all VPMU machine families: Stern
Spike 1 and 2, Chicago Gaming, Pedretti, Spooky, and American Pinball.
``parse_sets_data`` parses ``sets_data.cpp``, ``parse_sets_cpp`` parses
``sets.cpp``, and ``parse_sources`` combines both (both files are among
the three license-gated files).

Resilience design:
- Each upstream set is parsed and validated independently.
- A set that fails parsing or build-time validation is excluded from the
  emitted sets and recorded in the document's top-level ``quarantine``
  list with its ``set`` name, ``family``, and ``reason``.
- Per family, emitted entries plus quarantined entries must equal the
  upstream rows seen; any mismatch fails the regeneration loudly and
  writes nothing.
- The document's health block is its ``db_version`` (the generated
  date), its ``upstream`` ref, and its ``quarantine`` list.
- Format discipline: additive changes (new kinds, new fields, or new
  sections) do NOT bump ``format_version`` because tolerant loaders skip
  or ignore what they do not understand; ``format_version`` bumps only
  when an existing field changes meaning.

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
current working directory. If the parsed data and quarantine list are
identical to the existing ``sets_db.json``, nothing is written.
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
_STR_NC = r'"(?:[^"\\]|\\.)*"'
_OPT_STR = r"(?:" + _STR + r"|nullptr)"
_BRACE_STRS = r"\{((?:\s*" + _STR_NC + r"\s*,?)*\s*)\}"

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
_STRING_ARRAY_RE = re.compile(
    r"static\s+const\s+char\s*\*\s*const\s+(\w+)\s*\[\s*\]\s*=\s*\{(.*?)\};",
    re.DOTALL,
)


def _unescape(s: str) -> str:
    return s.replace('\\"', '"').replace("\\\\", "\\")


def _opt_unescape(s: str | None) -> str | None:
    return None if s is None else _unescape(s)


def _parse_str_list(inner: str) -> list[str]:
    return [_unescape(m.group(1)) for m in re.finditer(_STR, inner)]


def _entry(match) -> tuple:
    return (_unescape(match.group(1)), int(match.group(2), 0),
            int(match.group(3), 0))


def _strip_cpp_comments(text: str) -> str:
    """Remove // and /* ... */ C++ comments while preserving string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == '"':
            in_string = True
        out.append(ch)
        i += 1
    return "".join(out)


_STR_LIST_BODY_RE = re.compile(
    r"^\s*(?:" + _STR_NC + r"(?:\s*,\s*" + _STR_NC + r")*\s*,?)?\s*$",
    re.DOTALL,
)


def _parse_known_file_arrays_strict(
    text: str,
) -> tuple[dict[str, list], dict[str, str]]:
    """Parse ``static const KnownFile <name>[] = { ... };`` arrays strictly.

    Returns ``(arrays, errors)`` where ``errors[name]`` records the first
    row in array ``name`` that failed ``_ENTRY_RE.fullmatch`` (or had
    unbalanced braces), instead of silently skipping malformed rows.
    """
    arrays: dict[str, list] = {}
    errors: dict[str, str] = {}
    for m in _ARRAY_RE.finditer(text):
        name = m.group(1)
        body = m.group(2)
        try:
            chunks = _row_chunks(body)
        except ValueError as exc:
            errors[name] = f"KnownFile array {name!r}: {exc}"
            continue
        entries = []
        bad_reason = None
        for idx, chunk in enumerate(chunks):
            em = _ENTRY_RE.fullmatch(chunk)
            if em is None:
                bad_reason = (
                    f"KnownFile array {name!r} row {idx} did not match "
                    "expected shape"
                )
                break
            entries.append(_entry(em))
        if bad_reason is not None:
            errors[name] = bad_reason
        else:
            arrays[name] = entries
    return arrays, errors


def parse_known_file_arrays(text: str) -> dict:
    """All valid ``static const KnownFile <name>[] = { ... };`` arrays."""
    arrays, _errors = _parse_known_file_arrays_strict(text)
    return arrays


def parse_known_file_singles(text: str) -> dict:
    """Named single KnownFiles, e.g. ``kernel_2021``."""
    return {
        m.group(1): (_unescape(m.group(2)), int(m.group(3), 0),
                     int(m.group(4), 0))
        for m in _SINGLE_RE.finditer(text)
    }


def _parse_string_arrays_strict(
    text: str,
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Parse ``static const char* const <name>[] = { ... };`` arrays strictly.

    Returns ``(arrays, errors)`` where ``errors[name]`` records an array
    whose body contains non-string tokens instead of silently dropping them.
    """
    arrays: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    for m in _STRING_ARRAY_RE.finditer(text):
        name = m.group(1)
        cleaned = _strip_cpp_comments(m.group(2))
        if _STR_LIST_BODY_RE.fullmatch(cleaned) is None:
            errors[name] = (
                f"string array {name!r} contains unrecognized non-string tokens"
            )
            continue
        arrays[name] = _parse_str_list(cleaned)
    return arrays, errors


def parse_string_arrays(text: str) -> dict[str, list[str]]:
    """All valid ``static const char* const <name>[] = { ... };`` arrays."""
    arrays, _errors = _parse_string_arrays_strict(text)
    return arrays


def _proc_maker_family() -> dict[str, str]:
    """Single source of truth for P-ROC maker -> family mapping."""
    return dict(_load_sets_db_module()._PROC_MAKER_FAMILY)


def _proc_family_for_chunk(chunk: str, maker_map: dict[str, str]) -> str:
    for maker, family in maker_map.items():
        if maker in chunk:
            return family
    return "spooky"


def _block(text: str, decl_re: str) -> str | None:
    m = re.search(decl_re + r"\s*=\s*\{(.*?)\};", text, re.DOTALL)
    return m.group(1) if m else None


def _row_chunks(block: str) -> list[str]:
    """Split an array block into its top-level ``{ ... }`` row chunks.

    Skips double-quoted string literals (with backslash escapes) and C++
    comments so braces inside strings or comments do not count. Nested
    braces (such as Spike 2 inline kernels) belong to their enclosing row.
    Raises ValueError on unbalanced braces.
    """
    chunks: list[str] = []
    depth = 0
    start = -1
    in_string = False
    i = 0
    n = len(block)
    while i < n:
        ch = block[i]
        if in_string:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_string = False
        else:
            if ch == "/" and i + 1 < n and block[i + 1] == "/":
                nl = block.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if ch == "/" and i + 1 < n and block[i + 1] == "*":
                end = block.find("*/", i + 2)
                i = n if end == -1 else end + 2
                continue
            if ch == '"':
                in_string = True
            elif ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}":
                if depth == 0:
                    raise ValueError("unbalanced braces in set table block")
                depth -= 1
                if depth == 0:
                    chunks.append(block[start : i + 1])
                    start = -1
        i += 1
    if depth != 0:
        raise ValueError("unbalanced braces in set table block")
    return chunks


def _count_brace_rows(block: str) -> int:
    """Count top-level ``{ ... }`` row groups inside an array block."""
    return len(_row_chunks(block))


def _quoted_strings(text: str) -> list[str]:
    """Extract double-quoted string literals from *text*, skipping C++ comments."""
    results: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == '"':
            j = i + 1
            while j < n:
                c = text[j]
                if c == "\\":
                    j += 2
                    continue
                if c == '"':
                    results.append(_unescape(text[i + 1 : j]))
                    i = j
                    break
                j += 1
            else:
                break
        i += 1
    return results


def _extract_set_name(chunk: str, index: int) -> str | None:
    """Return the *index*-th non-empty quoted string in *chunk*, or None."""
    strings = _quoted_strings(chunk)
    if index < len(strings) and strings[index]:
        return strings[index]
    return None


def _quarantine_entry(
    chunk: str,
    set_index: int,
    family: str,
    reason: str,
    block_name: str,
) -> dict:
    """Build a quarantine entry for a failed row chunk, or raise ValueError."""
    set_name = _extract_set_name(chunk, set_index)
    if set_name is None:
        raise ValueError(
            f"{block_name}: failed to parse row and could not extract "
            f"set name ({reason})"
        )
    return {
        "set": set_name,
        "family": family,
        "reason": reason,
    }


def _decl_chunks(text: str, type_name: str) -> list[str]:
    """Extract balanced-brace ``const <type_name> <name> = { ... };`` chunks."""
    chunks: list[str] = []
    decl_re = re.compile(rf"\bconst\s+{type_name}\s+\w+\s*=\s*\{{")
    n = len(text)
    for m in decl_re.finditer(text):
        start = m.start()
        i = m.end() - 1
        depth = 0
        in_string = False
        brace_end = -1
        while i < n:
            ch = text[i]
            if in_string:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    in_string = False
            else:
                if ch == "/" and i + 1 < n and text[i + 1] == "/":
                    nl = text.find("\n", i + 2)
                    i = n if nl == -1 else nl + 1
                    continue
                if ch == "/" and i + 1 < n and text[i + 1] == "*":
                    end = text.find("*/", i + 2)
                    i = n if end == -1 else end + 2
                    continue
                if ch == '"':
                    in_string = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        brace_end = i
                        break
            i += 1
        if brace_end == -1:
            raise ValueError(f"unbalanced braces in {type_name} declaration")
        end_pos = brace_end + 1
        while end_pos < n and text[end_pos].isspace():
            end_pos += 1
        if end_pos < n and text[end_pos] == ";":
            chunks.append(text[start : end_pos + 1])
        else:
            chunks.append(text[start : brace_end + 1])
    return chunks


def parse_sets_data(text: str) -> dict:
    """Parse the full contents of ``sets_data.cpp`` into Python structures.

    Returns a dict with keys ``arrays``, ``singles``, ``spike2_root``,
    ``spike1_sets``, ``spike2_sets``, ``cgc_roms``, ``fh2_roms``,
    ``ww_roms``, ``totan_files``, ``spooky_games``, ``proc_games``,
    ``quarantine``, and ``rows_seen``. Missing sections yield empty
    lists/dicts, so small synthetic snippets can be fed to this function
    in tests.
    """
    arrays, array_errors = _parse_known_file_arrays_strict(text)
    singles = parse_known_file_singles(text)
    str_arrays, str_array_errors = _parse_string_arrays_strict(text)
    maker_map = _proc_maker_family()
    quarantine: list[dict] = []
    rows_seen: dict[str, int] = {
        "spike1": 0,
        "spike2": 0,
        "spooky": 0,
        "american_pinball": 0,
        "dutch_pinball": 0,
    }

    def resolve(name: str):
        if name in array_errors:
            raise ValueError(array_errors[name])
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
    if block is not None:
        row_re = re.compile(
            r"\{\s*" + _STR + r"\s*,\s*" + _STR + r"\s*,\s*" + _STR +
            r"\s*,\s*(true|false)\s*,\s*(\w+)\s*\}"
        )
        chunks = _row_chunks(block)
        block_quarantined = 0
        for chunk in chunks:
            rows_seen["spike1"] += 1
            r = row_re.fullmatch(chunk)
            if r is None:
                quarantine.append(_quarantine_entry(
                    chunk, 0, "spike1",
                    "spike1_sets row did not match expected shape",
                    "spike1_sets",
                ))
                block_quarantined += 1
                continue
            try:
                spike1_sets.append({
                    "set": _unescape(r.group(1)),
                    "folder": _unescape(r.group(2)),
                    "title": _unescape(r.group(3)),
                    "video_key": r.group(4) == "true",
                    "files": resolve(r.group(5)),
                })
            except ValueError as exc:
                quarantine.append(_quarantine_entry(
                    chunk, 0, "spike1", str(exc), "spike1_sets",
                ))
                block_quarantined += 1
        if len(chunks) != len(spike1_sets) + block_quarantined:
            raise ValueError(
                f"spike1_sets: chunks ({len(chunks)}) != parsed "
                f"({len(spike1_sets)}) + quarantined ({block_quarantined})"
            )

    # spike2_sets[]: kernel is a named single or an inline KnownFile.
    spike2_sets = []
    block = _block(text, r"const\s+Spike2Set\s+spike2_sets\s*\[\s*\]")
    if block is not None:
        row2_re = re.compile(
            r"\{\s*" + _STR + r"\s*,\s*" + _STR + r"\s*,\s*" + _STR +
            r"\s*,\s*(?:\{\s*" + _STR + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM +
            r"\s*\}|(\w+))\s*,\s*(\w+)\s*\}"
        )
        chunks = _row_chunks(block)
        block_quarantined = 0
        for chunk in chunks:
            rows_seen["spike2"] += 1
            r = row2_re.fullmatch(chunk)
            if r is None:
                quarantine.append(_quarantine_entry(
                    chunk, 0, "spike2",
                    "spike2_sets row did not match expected shape",
                    "spike2_sets",
                ))
                block_quarantined += 1
                continue
            try:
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
            except ValueError as exc:
                quarantine.append(_quarantine_entry(
                    chunk, 0, "spike2", str(exc), "spike2_sets",
                ))
                block_quarantined += 1
        if len(chunks) != len(spike2_sets) + block_quarantined:
            raise ValueError(
                f"spike2_sets: chunks ({len(chunks)}) != parsed "
                f"({len(spike2_sets)}) + quarantined ({block_quarantined})"
            )

    # cgc_roms_<key>(<array>) spans
    cgc_roms = {}
    for m in re.finditer(r"cgc_roms_(\w+)\s*\(\s*(\w+)\s*\)", text):
        cgc_roms[m.group(1)] = resolve(m.group(2))

    # fh2_roms(<array>)
    fh2_roms: list = []
    m = re.search(r"fh2_roms\s*\(\s*(\w+)\s*\)", text)
    if m:
        fh2_roms = resolve(m.group(1))

    # ww_roms(<array>)
    ww_roms: list = []
    m = re.search(r"ww_roms\s*\(\s*(\w+)\s*\)", text)
    if m:
        ww_roms = resolve(m.group(1))

    # totan_files(<array>)
    totan_files: list = []
    m = re.search(r"totan_files\s*\(\s*(\w+)\s*\)", text)
    if m:
        totan_files = resolve(m.group(1))

    # spooky_games[]
    spooky_games = []
    block = _block(text, r"const\s+SpookyGame\s+spooky_games\s*\[\s*\]")
    if block is not None:
        spooky_re = re.compile(
            r"\{\s*"
            + r"\s*,\s*".join([_STR] * 8)
            + r"\s*,\s*(\w+)"
            + r"(?:\s*,\s*" + _OPT_STR + r"(?:\s*,\s*" + _OPT_STR + r")?)?"
            + r"\s*\}",
            re.DOTALL,
        )
        chunks = _row_chunks(block)
        block_quarantined = 0
        for chunk in chunks:
            rows_seen["spooky"] += 1
            r = spooky_re.fullmatch(chunk)
            if r is None:
                quarantine.append(_quarantine_entry(
                    chunk, 1, "spooky",
                    "spooky_games row did not match expected shape",
                    "spooky_games",
                ))
                block_quarantined += 1
                continue
            try:
                spooky_games.append({
                    "name": _unescape(r.group(1)),
                    "set": _unescape(r.group(2)),
                    "title": _unescape(r.group(3)),
                    "code": _unescape(r.group(4)),
                    "extension": _unescape(r.group(5)),
                    "player": _unescape(r.group(6)),
                    "unity": _unescape(r.group(7)),
                    "changeset": _unescape(r.group(8)),
                    "files": resolve(r.group(9)),
                    "folder": _opt_unescape(r.group(10)),
                    "package": _opt_unescape(r.group(11)),
                })
            except ValueError as exc:
                quarantine.append(_quarantine_entry(
                    chunk, 1, "spooky", str(exc), "spooky_games",
                ))
                block_quarantined += 1
        if len(chunks) != len(spooky_games) + block_quarantined:
            raise ValueError(
                f"spooky_games: chunks ({len(chunks)}) != parsed "
                f"({len(spooky_games)}) + quarantined ({block_quarantined})"
            )

    # proc_games[]: after the roms span, the tail is positional in C++
    # struct field order: [0] kit span, [1] folder, [2] maker,
    # [3] more_kit span, [4] update_folder, [5] program,
    # [6] modules span, [7] cabinet_assets bool, [8] shared_assets bool,
    # [9] full_version, [10] maker_pinmame. Any tail token beyond index
    # 10 quarantines the row so new upstream fields are never dropped.
    proc_games = []
    block = _block(text, r"const\s+ProcGame\s+proc_games\s*\[\s*\]")
    if block is not None:
        proc_re = re.compile(
            r"\{\s*"
            + r"\s*,\s*".join([_STR] * 5)
            + r"\s*,\s*"
            + r"\s*,\s*".join([_OPT_STR] * 3)
            + r"\s*,\s*(\w+)"
            + r"((?:\s*,\s*(?:nullptr|\{\}|\w+|" + _STR + r"))*)"
            + r"\s*\}",
            re.DOTALL,
        )
        tail_tok_re = re.compile(r"(nullptr)|(\{\})|" + _STR + r"|(\w+)")
        chunks = _row_chunks(block)
        block_quarantined = 0
        for chunk in chunks:
            r = proc_re.fullmatch(chunk)
            if r is None:
                family = _proc_family_for_chunk(chunk, maker_map)
                quarantine.append(_quarantine_entry(
                    chunk, 1, family,
                    "proc_games row did not match expected shape",
                    "proc_games",
                ))
                rows_seen[family] = rows_seen.get(family, 0) + 1
                block_quarantined += 1
                continue
            try:
                tail_items: list[tuple[str, object]] = []
                for t in tail_tok_re.finditer(r.group(10)):
                    if t.group(1) is not None:
                        tail_items.append(("nullptr", None))
                    elif t.group(2) is not None:
                        tail_items.append(("empty", None))
                    elif t.group(3) is not None:
                        tail_items.append(("str", _unescape(t.group(3))))
                    elif t.group(4) is not None:
                        ident = t.group(4)
                        if ident == "true":
                            tail_items.append(("bool", True))
                        elif ident == "false":
                            tail_items.append(("bool", False))
                        else:
                            tail_items.append(("ident", ident))

                def _tail_str(idx: int) -> str | None:
                    if idx >= len(tail_items):
                        return None
                    kind, val = tail_items[idx]
                    if kind == "str":
                        return val  # type: ignore[return-value]
                    if kind == "nullptr":
                        return None
                    raise ValueError(f"proc_games tail[{idx}] expected string or nullptr, got {kind}")

                def _tail_ident(idx: int) -> str | None:
                    if idx >= len(tail_items):
                        return None
                    kind, val = tail_items[idx]
                    if kind == "ident":
                        return val  # type: ignore[return-value]
                    if kind in ("empty", "nullptr"):
                        return None
                    raise ValueError(f"proc_games tail[{idx}] expected identifier or {{}}, got {kind}")

                def _tail_bool(idx: int, default: bool) -> bool:
                    if idx >= len(tail_items):
                        return default
                    kind, val = tail_items[idx]
                    if kind == "bool":
                        return bool(val)
                    raise ValueError(
                        f"proc_games tail[{idx}] expected bool, got {kind}"
                    )

                folder = _tail_str(1)
                maker = _tail_str(2)
                more_kit = _tail_ident(3)
                update_folder = _tail_str(4)
                program = _tail_str(5)
                modules_ref = _tail_ident(6)
                modules = None
                if modules_ref is not None:
                    if modules_ref in str_array_errors:
                        raise ValueError(str_array_errors[modules_ref])
                    if modules_ref not in str_arrays:
                        raise ValueError(
                            f"reference to unknown string array {modules_ref!r}"
                        )
                    modules = list(str_arrays[modules_ref])
                cabinet_assets = _tail_bool(7, False)
                shared_assets = _tail_bool(8, True)
                full_version = _tail_str(9)
                maker_pinmame = _tail_str(10)
                python_ver = _tail_str(11)
                if len(tail_items) > 12:
                    extra = len(tail_items) - 12
                    raise ValueError(
                        "proc_games tail has unrecognized fields beyond "
                        f"index 11: {extra} extra"
                    )

                proc_games.append({
                    "name": _unescape(r.group(1)),
                    "set": _unescape(r.group(2)),
                    "title": _unescape(r.group(3)),
                    "code": _unescape(r.group(4)),
                    "package": _unescape(r.group(5)),
                    "player": _opt_unescape(r.group(6)),
                    "unity": _opt_unescape(r.group(7)),
                    "changeset": _opt_unescape(r.group(8)),
                    "files": resolve(r.group(9)),
                    "folder": folder,
                    "maker": maker,
                    "more_kit": more_kit,
                    "update_folder": update_folder,
                    "program": program,
                    "modules": modules,
                    "cabinet_assets": cabinet_assets,
                    "shared_assets": shared_assets,
                    "full_version": full_version,
                    "maker_pinmame": maker_pinmame,
                    "python": python_ver,
                })
                family = maker_map.get(maker or "Spooky Pinball", "spooky")
                rows_seen[family] = rows_seen.get(family, 0) + 1
            except ValueError as exc:
                family = _proc_family_for_chunk(chunk, maker_map)
                quarantine.append(_quarantine_entry(
                    chunk, 1, family, str(exc), "proc_games",
                ))
                rows_seen[family] = rows_seen.get(family, 0) + 1
                block_quarantined += 1
        if len(chunks) != len(proc_games) + block_quarantined:
            raise ValueError(
                f"proc_games: chunks ({len(chunks)}) != parsed "
                f"({len(proc_games)}) + quarantined ({block_quarantined})"
            )

    # FastGame rows: spooky_godot_game_rows[] (Spooky Godot, .looney, no key)
    # and fast_games[] (Barrels of Fun, .fun, OpenPGP passphrase).
    fast_games = []
    fast_re = re.compile(
        r"\{\s*"
        + r"\s*,\s*".join([_STR] * 6)
        + r"\s*,\s*\{\s*" + _STR + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*\}"
        + r"\s*,\s*(\{\s*\}|\w+)\s*\}",
        re.DOTALL,
    )
    for decl_pat, table_name, family, input_kind, key_req in (
        (
            r"const\s+FastGame\s+spooky_godot_game_rows\s*\[\s*\]",
            "spooky_godot_game_rows",
            "spooky",
            "looney",
            False,
        ),
        (
            r"const\s+FastGame\s+fast_games\s*\[\s*\]",
            "fast_games",
            "barrels_of_fun",
            "fun",
            True,
        ),
    ):
        block = _block(text, decl_pat)
        if block is None:
            continue
        chunks = _row_chunks(block)
        rows_seen[family] = rows_seen.get(family, 0) + len(chunks)
        block_parsed = 0
        block_quarantined = 0
        for chunk in chunks:
            r = fast_re.fullmatch(chunk)
            if r is None:
                quarantine.append(_quarantine_entry(
                    chunk, 1, family,
                    f"{table_name} row did not match expected shape",
                    table_name,
                ))
                block_quarantined += 1
                continue
            try:
                roms_tok = r.group(10).strip()
                files = [] if roms_tok.startswith("{") else resolve(roms_tok)
                fast_games.append({
                    "name": _unescape(r.group(1)),
                    "set": _unescape(r.group(2)),
                    "title": _unescape(r.group(3)),
                    "code": _unescape(r.group(4)),
                    "godot": _unescape(r.group(5)),
                    "package": _unescape(r.group(6)),
                    "program": (
                        _unescape(r.group(7)),
                        int(r.group(8), 0),
                        int(r.group(9), 0),
                    ),
                    "files": files,
                    "family": family,
                    "input_kind": input_kind,
                    "key_required": key_req,
                })
                block_parsed += 1
            except ValueError as exc:
                quarantine.append(_quarantine_entry(
                    chunk, 1, family, str(exc), table_name,
                ))
                block_quarantined += 1
        if len(chunks) != block_parsed + block_quarantined:
            raise ValueError(
                f"{table_name}: chunks ({len(chunks)}) != parsed "
                f"({block_parsed}) + quarantined ({block_quarantined})"
            )

    # Pinball Brothers games (pb_games[])
    pb_games = []
    block = _block(text, r"const\s+PbGame\s+pb_games\s*\[\s*\]")
    if block is not None:
        pb_re = re.compile(
            r"\{\s*"
            + r"\s*,\s*".join([_STR] * 6)
            + r"\s*,\s*(\w+)\s*,\s*(\w+)\s*,\s*(\w+)\s*\}",
            re.DOTALL,
        )
        chunks = _row_chunks(block)
        rows_seen["pinball_brothers"] = (
            rows_seen.get("pinball_brothers", 0) + len(chunks)
        )
        block_quarantined = 0
        for chunk in chunks:
            r = pb_re.fullmatch(chunk)
            if r is None:
                quarantine.append(_quarantine_entry(
                    chunk, 1, "pinball_brothers",
                    "pb_games row did not match expected shape",
                    "pb_games",
                ))
                block_quarantined += 1
                continue
            try:
                pb_games.append({
                    "name": _unescape(r.group(1)),
                    "set": _unescape(r.group(2)),
                    "title": _unescape(r.group(3)),
                    "version": _unescape(r.group(4)),
                    "image": _unescape(r.group(5)),
                    "backup": _unescape(r.group(6)),
                    "files": resolve(r.group(9)),
                })
            except ValueError as exc:
                quarantine.append(_quarantine_entry(
                    chunk, 1, "pinball_brothers", str(exc), "pb_games",
                ))
                block_quarantined += 1
        if len(chunks) != len(pb_games) + block_quarantined:
            raise ValueError(
                f"pb_games: chunks ({len(chunks)}) != parsed "
                f"({len(pb_games)}) + quarantined ({block_quarantined})"
            )

    return {
        "arrays": arrays,
        "singles": singles,
        "spike2_root": spike2_root,
        "spike1_sets": spike1_sets,
        "spike2_sets": spike2_sets,
        "cgc_roms": cgc_roms,
        "fh2_roms": fh2_roms,
        "ww_roms": ww_roms,
        "totan_files": totan_files,
        "spooky_games": spooky_games,
        "proc_games": proc_games,
        "fast_games": fast_games,
        "pb_games": pb_games,
        "quarantine": quarantine,
        "rows_seen": rows_seen,
    }


# Expansion of the VPMU_WPC_REMAKE macro in sets.cpp for Medieval Madness,
# Attack From Mars, and Monster Bash.
_WPC_REMAKE_FIELDS = {
    "emmc": "emmc.img",
    "program": "/home/debian/emumm/emumm",
    "data_dir": "/home/debian/emumm",
    "data_suffix": "",
    "data_what": "game files",
    "recursive": True,
    "skip": ["desktop.ini", "xMB_G11.rom", "xxMB_G11.rom", "sam_fram.bin"],
    "skip_suffix": [".sh", ".txt", ".rom~"],
    "more_data": ["/home/data"],
}

_CGC_GAME_RE = re.compile(
    r"const\s+CgcGame\s+\w+\s*=\s*\{\s*"
    + r"\s*,\s*".join([_STR] * 4)
    + r"\s*,\s*(?:"
    + r"(VPMU_WPC_REMAKE)"
    + r"|"
    + r"\s*,\s*".join([_STR] * 5)
    + r"\s*,\s*(true|false)\s*,\s*"
    + _BRACE_STRS + r"\s*,\s*" + _BRACE_STRS + r"\s*,\s*" + _BRACE_STRS
    + r")\s*,\s*(\w+)\s*\}\s*;",
    re.DOTALL,
)

_PEDRETTI_KIT_RE = re.compile(
    r"const\s+PedrettiKit\s+\w+\s*=\s*\{\s*"
    + r"\s*,\s*".join([_STR] * 5)
    + r"\s*,\s*" + _BRACE_STRS
    + r"\s*,\s*" + _STR
    + r"\s*,\s*" + _BRACE_STRS
    + r"\s*,\s*" + _STR
    + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM + r"\s*,\s*" + _NUM
    + r"\s*,\s*" + _STR + r"\s*,\s*" + _STR
    + r"\s*,\s*(\w+)\s*\}\s*;",
    re.DOTALL,
)


def parse_sets_cpp(text: str) -> dict:
    """Parse ``sets.cpp`` into CgcGame, PedrettiKit, and totan structures.

    Returns a dict with keys ``cgc_games``, ``pedretti_kits``, ``totan``,
    ``quarantine``, and ``rows_seen``. Missing sections yield empty
    lists/dicts, so small synthetic snippets can be fed to this function
    in tests.
    """
    quarantine: list[dict] = []
    rows_seen: dict[str, int] = {
        "cgc": 0,
        "pedretti": 0,
    }

    cgc_games = []
    cgc_chunks = _decl_chunks(text, "CgcGame")
    cgc_quarantined = 0
    for chunk in cgc_chunks:
        rows_seen["cgc"] += 1
        r = _CGC_GAME_RE.fullmatch(chunk)
        if r is None:
            quarantine.append(_quarantine_entry(
                chunk, 1, "cgc",
                "CgcGame declaration did not match expected shape",
                "cgc_games",
            ))
            cgc_quarantined += 1
            continue
        if r.group(5) is not None:
            entry = {
                "name": _unescape(r.group(1)),
                "set": _unescape(r.group(2)),
                "title": _unescape(r.group(3)),
                "code": _unescape(r.group(4)),
                "emmc": _WPC_REMAKE_FIELDS["emmc"],
                "program": _WPC_REMAKE_FIELDS["program"],
                "data_dir": _WPC_REMAKE_FIELDS["data_dir"],
                "data_suffix": _WPC_REMAKE_FIELDS["data_suffix"],
                "data_what": _WPC_REMAKE_FIELDS["data_what"],
                "recursive": _WPC_REMAKE_FIELDS["recursive"],
                "skip": list(_WPC_REMAKE_FIELDS["skip"]),
                "skip_suffix": list(_WPC_REMAKE_FIELDS["skip_suffix"]),
                "more_data": list(_WPC_REMAKE_FIELDS["more_data"]),
                "roms_span": r.group(15),
            }
        else:
            entry = {
                "name": _unescape(r.group(1)),
                "set": _unescape(r.group(2)),
                "title": _unescape(r.group(3)),
                "code": _unescape(r.group(4)),
                "emmc": _unescape(r.group(6)),
                "program": _unescape(r.group(7)),
                "data_dir": _unescape(r.group(8)),
                "data_suffix": _unescape(r.group(9)),
                "data_what": _unescape(r.group(10)),
                "recursive": r.group(11) == "true",
                "skip": _parse_str_list(r.group(12)),
                "skip_suffix": _parse_str_list(r.group(13)),
                "more_data": _parse_str_list(r.group(14)),
                "roms_span": r.group(15),
            }
        cgc_games.append(entry)
    if len(cgc_chunks) != len(cgc_games) + cgc_quarantined:
        raise ValueError(
            f"cgc_games: declarations ({len(cgc_chunks)}) != parsed "
            f"({len(cgc_games)}) + quarantined ({cgc_quarantined})"
        )

    pedretti_kits = []
    pedretti_chunks = _decl_chunks(text, "PedrettiKit")
    pedretti_quarantined = 0
    for chunk in pedretti_chunks:
        rows_seen["pedretti"] += 1
        r = _PEDRETTI_KIT_RE.fullmatch(chunk)
        if r is None:
            quarantine.append(_quarantine_entry(
                chunk, 1, "pedretti",
                "PedrettiKit declaration did not match expected shape",
                "pedretti_kits",
            ))
            pedretti_quarantined += 1
            continue
        pedretti_kits.append({
            "name": _unescape(r.group(1)),
            "set": _unescape(r.group(2)),
            "title": _unescape(r.group(3)),
            "code": _unescape(r.group(4)),
            "card": _unescape(r.group(5)),
            "packages": _parse_str_list(r.group(6)),
            "package_start": _unescape(r.group(7)),
            "sounds": _parse_str_list(r.group(8)),
            "firmware": _unescape(r.group(9)),
            "classic_at": int(r.group(10), 0),
            "classic_size": int(r.group(11), 0),
            "classic_crc": int(r.group(12), 0),
            "classic": _unescape(r.group(13)),
            "no_classic": _unescape(r.group(14)),
            "roms_span": r.group(15),
        })
    if len(pedretti_chunks) != len(pedretti_kits) + pedretti_quarantined:
        raise ValueError(
            f"pedretti_kits: declarations ({len(pedretti_chunks)}) != parsed "
            f"({len(pedretti_kits)}) + quarantined ({pedretti_quarantined})"
        )

    # The totan namespace gained a `name` declaration upstream
    # (1b067f54): the game's plain name, used only by VPMU's
    # choices.cpp for the game-picker entry and the file-picker
    # prompt. The build itself (machines.cpp) reads set, title, and
    # version only, and the database's pedretti entry schema has no
    # name field (the title carries the display string), so `name`
    # is accounted for here and deliberately not carried into the
    # entry.
    totan = {"name": "", "set": "", "title": "", "version": ""}
    m = re.search(r"namespace\s+totan\s*\{(.*?)\}", text, re.DOTALL)
    if m:
        ns_body = _strip_cpp_comments(m.group(1))
        totan_field_re = re.compile(
            r"const\s+char\s*\*\s*const\s+(name|set|title|version)\s*=\s*"
            + _STR + r"\s*;"
        )
        for field_m in totan_field_re.finditer(ns_body):
            totan[field_m.group(1)] = _unescape(field_m.group(2))
        leftover = totan_field_re.sub("", ns_body).strip()
        if leftover:
            set_name = totan.get("set") or "totan"
            rows_seen["pedretti"] += 1
            quarantine.append({
                "set": set_name,
                "family": "pedretti",
                "reason": (
                    "namespace totan contains unrecognized declaration(s): "
                    f"{leftover[:120]}"
                ),
            })
            totan = {"name": "", "set": "", "title": "", "version": ""}
    if totan.get("set"):
        rows_seen["pedretti"] += 1

    return {
        "cgc_games": cgc_games,
        "pedretti_kits": pedretti_kits,
        "totan": totan,
        "quarantine": quarantine,
        "rows_seen": rows_seen,
    }


def parse_sources(sets_data_text: str, sets_cpp_text: str) -> dict:
    """Parse both ``sets_data.cpp`` and ``sets.cpp`` into one merged dict."""
    data_parsed = parse_sets_data(sets_data_text)
    cpp_parsed = parse_sets_cpp(sets_cpp_text)
    rows_seen = dict(data_parsed.get("rows_seen", {}))
    for family, count in cpp_parsed.get("rows_seen", {}).items():
        rows_seen[family] = rows_seen.get(family, 0) + count
    merged = dict(data_parsed)
    merged.update(cpp_parsed)
    merged["quarantine"] = (
        list(data_parsed.get("quarantine", ()))
        + list(cpp_parsed.get("quarantine", ()))
    )
    merged["rows_seen"] = rows_seen
    return merged


# ---------------------------------------------------------------------------
# Machine metadata tables
# ---------------------------------------------------------------------------
# Facts about each supported machine family and set, taken from VPMU's README
# ("Making a ROM set" table) and its src/wpc driver headers; these are machine
# facts filled in by this generator rather than parsed from C++ tables.

PLAYABLE_ALL = {"windows": True, "macos": True, "linux": True}
PLAYABLE_WINDOWS_ONLY = {"windows": True, "macos": False, "linux": False}

PARTS_BY_SET = {
    "evildead_261030": [
        {"kind": "unity_player", "detail": "Unity 2022.3.6f1", "approx_mb": 18},
    ],
    "scooby_260930": [
        {"kind": "unity_player", "detail": "Unity 2022.3.36f1", "approx_mb": 18},
    ],
    "beetlejuice_261119": [
        {"kind": "unity_player", "detail": "Unity 2022.3.36f1", "approx_mb": 18},
    ],
    "tcm_121": [
        {"kind": "unity_player", "detail": "Unity 2019.3.0b10", "approx_mb": 11},
    ],
    "halloween_119": [
        {"kind": "unity_player", "detail": "Unity 2022.3.36f1", "approx_mb": 18},
    ],
    "ultraman_119": [
        {"kind": "unity_player", "detail": "Unity 2022.3.36f1", "approx_mb": 18},
    ],
    "acnc_1105": [
        {"kind": "unity_player", "detail": "Unity 2019.3.0b10", "approx_mb": 11},
        {"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 31},
    ],
    "rickmorty_230322": [
        {"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 31},
    ],
    "houdini_211025": [
        {"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 32},
    ],
    "hotwheels_211024": [
        {"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 32},
    ],
    "tank_260727b": [
        {"kind": "python_kit", "detail": "Python 3.14 and its packages", "approx_mb": 15},
    ],
    "tbl_115": [
        {"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 42},
    ],
    "bop2_121": [
        {"kind": "python_kit", "detail": "Python 2.7 and its packages", "approx_mb": 42},
    ],
    "looney_261016": [
        {"kind": "godot_engine", "detail": "Godot 4.1.2", "approx_mb": 26},
    ],
    "labyrinth_260130": [
        {"kind": "godot_engine", "detail": "Godot 4.4.1", "approx_mb": 33},
    ],
}

# Sizes of the displays as VPMU presents them to VPX (the PinMAME layout
# entries in VPMU's src/wpc drivers), which are what a .nix layout must name.
# For some games they differ from the game's own window or picture size: the
# Chicago Gaming remakes present only the 1280x320 DMD band of their 1280x768
# picture, and the P-ROC games present a 1368x768 screen whatever the game's
# own window size.
DISPLAY_LAYOUT_BY_SET = {
    # Chicago Gaming
    "pulpf_102": [],
    "pulpf_104": [],
    "ccr_115": [{"width": 1280, "height": 320}],
    "ccr_117": [{"width": 1280, "height": 320}],
    "mmr_300": [{"width": 1280, "height": 320}],
    "afmr_100": [{"width": 1280, "height": 320}],
    "mbr_103": [{"width": 1280, "height": 320}],
    # Pedretti
    "fh2_11": [{"width": 1280, "height": 390}, {"width": 480, "height": 800}],
    "whirltc_070": [{"width": 1280, "height": 390}],
    "totanr_0992": [{"width": 1920, "height": 445}],
    # Spooky
    "evildead_261030": [{"width": 1280, "height": 720}],
    "scooby_260930": [
        {"width": 1280, "height": 720},
        {"width": 540, "height": 960},
    ],
    "beetlejuice_261119": [{"width": 1280, "height": 720}],
    "tcm_121": [{"width": 1280, "height": 720}],
    "halloween_119": [{"width": 1280, "height": 720}],
    "ultraman_119": [{"width": 1280, "height": 720}],
    "looney_261016": [{"width": 1280, "height": 720}],
    # P-ROC (Spooky / American Pinball / Dutch Pinball)
    "acnc_1105": [{"width": 1368, "height": 768}],
    "rickmorty_230322": [{"width": 1368, "height": 768}],
    "houdini_211025": [
        {"width": 1368, "height": 768},
        {"width": 640, "height": 480},
    ],
    "hotwheels_211024": [{"width": 1368, "height": 768}],
    "tank_260727b": [{"width": 1368, "height": 768}],
    "tbl_115": [{"width": 1366, "height": 512}],
    "bop2_121": [{"width": 1932, "height": 588}],
    # Barrels of Fun (FAST / Godot)
    "labyrinth_260130": [
        {"width": 1280, "height": 720},
        {"width": 1280, "height": 390},
    ],
    # Pinball Brothers
    "alien_40": [
        {"width": 1366, "height": 768},
        {"width": 800, "height": 480},
    ],
}


# ---------------------------------------------------------------------------
# Rendering (JSON data file + manifest)
# ---------------------------------------------------------------------------

#: The BSD attribution text carried in the data file's "attribution"
#: field: the text that used to head the generated sets_data.py module.
ATTRIBUTION_TEXT = """GENERATED by regen_sets_data.py: do not edit by hand.

ROM set database for the machine families VPMU supports (Stern Spike 1 and 2, Chicago Gaming, Pedretti, Spooky, American Pinball, Dutch Pinball): for each set, the files PinMAME checks, by name, size and CRC-32.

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


def _parts_for_set(set_name: str, unity_version: str | None = None) -> list:
    parts = []
    for part in PARTS_BY_SET.get(set_name, ()):
        entry = dict(part)
        if entry.get("kind") == "unity_player" and unity_version:
            entry["detail"] = f"Unity {unity_version}"
        parts.append(entry)
    return parts


def _display_layout_for_set(set_name: str) -> list:
    return [dict(d) for d in DISPLAY_LAYOUT_BY_SET.get(set_name, ())]


def build_payload(parsed: dict, db_version: str,
                  upstream_commit: str | None = None) -> dict:
    """Build the sets_db.json payload object from parsed C++ tables.

    *db_version* is the upstream snapshot date (``YYYY-MM-DD``): the
    database version is the date. ``upstream_repo`` is fixed by the
    format.
    """
    cgc_sets = [
        {
            "set": g["set"],
            "title": g["title"],
            "code": g["code"],
            "roms": g["roms_span"].removeprefix("cgc_roms_"),
            "family": "cgc",
            "input_kind": "card_image",
            "key_required": False,
            "parts": [],
            "playable": dict(PLAYABLE_ALL),
            "display_layout": _display_layout_for_set(g["set"]),
        }
        for g in parsed.get("cgc_games", ())
    ]

    pedretti_sets = [
        {
            "set": k["set"],
            "title": k["title"],
            "code": k["code"],
            "roms": k["roms_span"],
            "family": "pedretti",
            "input_kind": "code_package",
            "key_required": False,
            "parts": [],
            "playable": dict(PLAYABLE_ALL),
            "display_layout": _display_layout_for_set(k["set"]),
        }
        for k in parsed.get("pedretti_kits", ())
    ]
    totan = parsed.get("totan") or {}
    if totan.get("set"):
        pedretti_sets.append({
            "set": totan["set"],
            "title": totan.get("title", ""),
            "code": totan.get("version", ""),
            "roms": "totan_files",
            "family": "pedretti",
            "input_kind": "card_image",
            "key_required": False,
            "parts": [],
            "playable": dict(PLAYABLE_ALL),
            "display_layout": _display_layout_for_set(totan["set"])
            or [{"width": 1920, "height": 445}],
        })

    spooky_sets = []
    for g in parsed.get("spooky_games", ()):
        package = g.get("package")
        ext_kind = g["extension"].removeprefix(".")
        entry = {
            "set": g["set"],
            "title": g["title"],
            "code": g["code"],
            "files": _file_list(g["files"]),
            "unity": (
                {"version": g["unity"], "changeset": g["changeset"]}
                if g["unity"] is not None
                else None
            ),
            "family": "spooky",
            "input_kind": ext_kind,
            "key_required": bool(package),
            "parts": _parts_for_set(g["set"], g["unity"]),
            "playable": dict(PLAYABLE_WINDOWS_ONLY),
            "display_layout": _display_layout_for_set(g["set"]),
        }
        folder = g.get("folder")
        if isinstance(folder, str) and folder:
            entry["folder"] = folder.rstrip("/")
        if isinstance(package, str) and package:
            entry["package"] = package
        spooky_sets.append(entry)

    maker_map = _proc_maker_family()
    proc_sets = []
    for g in parsed.get("proc_games", ()):
        # sets.h gives ProcGame::maker the default "Spooky Pinball";
        # rows that name no maker (Alice Cooper's Nightmare Castle)
        # take that default.
        maker = g["maker"] or "Spooky Pinball"
        family = maker_map.get(maker, "spooky")
        pkg_name = g["package"]
        is_pkg = pkg_name.lower().endswith(".pkg")
        entry = {
            "set": g["set"],
            "title": g["title"],
            "code": g["code"],
            "package": pkg_name,
            "maker": maker,
            "files": _file_list(g["files"]),
            "unity": (
                {"version": g["unity"], "changeset": g["changeset"]}
                if g["unity"] is not None
                else None
            ),
            "family": family,
            "input_kind": "zip" if pkg_name.lower().endswith(".zip") else "pkg",
            "key_required": is_pkg,
            "parts": _parts_for_set(g["set"], g["unity"]),
            "playable": dict(PLAYABLE_WINDOWS_ONLY),
            "display_layout": _display_layout_for_set(g["set"]),
        }
        if g.get("folder") is not None:
            entry["folder"] = g["folder"]
        if g.get("more_kit") is not None:
            entry["more_kit"] = g["more_kit"]
        if g.get("update_folder") is not None:
            entry["update_folder"] = g["update_folder"]
        if g.get("program") is not None:
            entry["program"] = g["program"]
        if g.get("modules") is not None:
            entry["modules"] = list(g["modules"])
        if g.get("cabinet_assets"):
            entry["cabinet_assets"] = True
        entry["shared_assets"] = bool(g.get("shared_assets", True))
        entry["full_version"] = g.get("full_version")
        entry["maker_pinmame"] = g.get("maker_pinmame")
        if g.get("python") is not None:
            entry["python"] = g["python"]
        proc_sets.append(entry)

    fast_sets = []
    for g in parsed.get("fast_games", ()):
        fast_sets.append({
            "set": g["set"],
            "title": g["title"],
            "code": g["code"],
            "godot": g["godot"],
            "package": g["package"],
            "program": list(g["program"]),
            "files": _file_list(g["files"]),
            "family": g["family"],
            "input_kind": g["input_kind"],
            "key_required": bool(g["key_required"]),
            "parts": _parts_for_set(g["set"]),
            "playable": dict(PLAYABLE_WINDOWS_ONLY),
            "display_layout": _display_layout_for_set(g["set"]),
        })

    pb_sets = []
    for g in parsed.get("pb_games", ()):
        pb_sets.append({
            "set": g["set"],
            "title": g["title"],
            "version": g["version"],
            "image": g["image"],
            "files": _file_list(g["files"]),
            "family": "pinball_brothers",
            "input_kind": "iso",
            "key_required": False,
            "parts": _parts_for_set(g["set"]),
            "playable": dict(PLAYABLE_WINDOWS_ONLY),
            "display_layout": _display_layout_for_set(g["set"]),
        })

    data = {
        "spike2_root": _file_list(parsed.get("spike2_root", ())),
        "spike2_sets": [
            {
                "set": s["set"],
                "folder": s["folder"],
                "title": s["title"],
                "kernel": list(s["kernel"]),
                "own": _file_list(s["own"]),
                "family": "spike2",
                "input_kind": "card_image",
                "key_required": False,
                "parts": [],
                "playable": dict(PLAYABLE_ALL),
                "display_layout": [{"width": 1360, "height": 768}],
            }
            for s in parsed.get("spike2_sets", ())
        ],
        "spike1_sets": [
            {
                "set": s["set"],
                "folder": s["folder"],
                "title": s["title"],
                "video_key": bool(s["video_key"]),
                "files": _file_list(s["files"]),
                "family": "spike1",
                "input_kind": "spk",
                "key_required": False,
                "parts": [],
                "playable": dict(PLAYABLE_ALL),
                "display_layout": [],
            }
            for s in parsed.get("spike1_sets", ())
        ],
        "cgc_roms": {
            key: _file_list(files)
            for key, files in parsed.get("cgc_roms", {}).items()
        },
        "cgc_sets": cgc_sets,
        "fh2_roms": _file_list(parsed.get("fh2_roms", ())),
        "ww_roms": _file_list(parsed.get("ww_roms", ())),
        "totan_files": _file_list(parsed.get("totan_files", ())),
        "pedretti_sets": pedretti_sets,
        "spooky_sets": spooky_sets,
        "proc_sets": proc_sets,
        "fast_sets": fast_sets,
        "pb_sets": pb_sets,
    }
    quarantine = [
        {
            "set": q["set"],
            "family": q["family"],
            "reason": q["reason"],
        }
        for q in parsed.get("quarantine", ())
    ]
    return {
        "format_version": 3,
        "db_version": db_version,
        "upstream": {
            "repo": UPSTREAM_REPO,
            "commit": upstream_commit,
        },
        "attribution": ATTRIBUTION_TEXT,
        "quarantine": quarantine,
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
        "cgc_sets": len(data["cgc_sets"]),
        "fh2_roms": len(data["fh2_roms"]),
        "ww_roms": len(data["ww_roms"]),
        "totan_files": len(data["totan_files"]),
        "pedretti_sets": len(data["pedretti_sets"]),
        "spooky_sets": len(data["spooky_sets"]),
        "proc_sets": len(data["proc_sets"]),
        "fast_sets": len(data.get("fast_sets", ())),
        "pb_sets": len(data.get("pb_sets", ())),
    }


def render_manifest(payload: dict, data_bytes: bytes) -> bytes:
    """Deterministic JSON bytes for the companion manifest."""
    quarantined = sorted(
        q["set"] for q in payload.get("quarantine", ())
        if isinstance(q, dict) and isinstance(q.get("set"), str)
    )
    manifest = {
        "format_version": payload["format_version"],
        "db_version": payload["db_version"],
        "data_file": "sets_db.json",
        "sha256": hashlib.sha256(data_bytes).hexdigest(),
        "size": len(data_bytes),
        "counts": counts_of(payload),
        "quarantined": quarantined,
        "upstream_commit": payload["upstream"]["commit"],
    }
    return _render_json(manifest)


def _read_existing(data_path: Path):
    """(data_section, quarantine_list, db_version) of an existing file, or (None, None, None)."""
    try:
        obj = json.loads(data_path.read_text(encoding="utf-8"))
        data = obj["data"]
        db_version = obj["db_version"]
        if not isinstance(db_version, str):
            return None, None, None
        quarantine = obj.get("quarantine", [])
        if not isinstance(quarantine, list):
            return None, None, None
        return data, quarantine, db_version
    except Exception:
        return None, None, None


def _load_sets_db_module():
    try:
        from backend.services.spike import sets_db as _sets_db
        return _sets_db
    except ImportError:
        import importlib.util

        _spec = importlib.util.spec_from_file_location(
            "_regen_sets_db", _HERE / "sets_db.py"
        )
        _sets_db = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_sets_db)
        return _sets_db


_SET_LIST_KEYS = (
    "spike1_sets",
    "spike2_sets",
    "cgc_sets",
    "pedretti_sets",
    "spooky_sets",
    "proc_sets",
    "fast_sets",
    "pb_sets",
)


def _reconcile_payload(payload: dict, rows_seen: dict) -> None:
    """Verify per-family emitted + quarantined == rows_seen, or raise ValueError."""
    if not isinstance(rows_seen, dict):
        raise ValueError("parsed sources missing rows_seen counts for reconciliation")
    emitted_by_family: dict[str, int] = {}
    data = payload["data"]
    for list_key in _SET_LIST_KEYS:
        for entry in data.get(list_key, ()):
            family = entry["family"]
            emitted_by_family[family] = emitted_by_family.get(family, 0) + 1

    quarantined_by_family: dict[str, int] = {}
    for q in payload.get("quarantine", ()):
        family = q["family"]
        quarantined_by_family[family] = quarantined_by_family.get(family, 0) + 1

    all_families = sorted(
        set(rows_seen) | set(emitted_by_family) | set(quarantined_by_family)
    )
    for family in all_families:
        seen = rows_seen.get(family, 0)
        emitted = emitted_by_family.get(family, 0)
        quarantined = quarantined_by_family.get(family, 0)
        if emitted + quarantined != seen:
            raise ValueError(
                f"reconciliation mismatch for family {family!r}: "
                f"emitted ({emitted}) + quarantined ({quarantined}) "
                f"!= rows_seen ({seen})"
            )


def write_database(parsed: dict, upstream_commit=None, db_version=None,
                   data_path: Path = DATA_PATH,
                   manifest_path: Path = MANIFEST_PATH):
    """Write sets_db.json + manifest unless the data and quarantine are unchanged.

    Returns (payload, changed, old_db_version). After building the payload,
    runs it through the loader's per-set partition so any build-level
    validation failures are appended to ``quarantine``, then reconciles
    per-family counts against ``parsed["rows_seen"]`` (raising ValueError
    without writing anything on a mismatch). When an existing valid data
    file's data section and quarantine list are identical to the newly
    built payload, nothing is written and ``changed`` is False. Otherwise
    the new file is stamped with *db_version* (default: today's date,
    UTC), even when that equals the existing file's date: a same-day
    regeneration rewrites the file and the manifest hash changes.
    """
    existing_data, existing_quarantine, old_db_version = _read_existing(data_path)
    if db_version is None:
        db_version = datetime.now(timezone.utc).date().isoformat()
    raw_payload = build_payload(parsed, db_version,
                                upstream_commit=upstream_commit)
    # Partition the rendered payload through the runtime loader's per-set
    # validation checks; entries dropped there become build-level quarantine
    # records.
    _sets_db = _load_sets_db_module()
    payload, skipped = _sets_db._partition_payload(raw_payload)
    quarantine = list(payload.get("quarantine", ()))
    for rec in skipped:
        if not isinstance(rec.get("set"), str):
            raise ValueError(
                f"unidentifiable build-level validation failure: {rec!r}"
            )
        quarantine.append({
            "set": rec["set"],
            "family": rec["family"],
            "reason": rec["reason"],
        })
    payload["quarantine"] = quarantine
    _reconcile_payload(payload, parsed.get("rows_seen"))
    if (existing_data is not None
            and existing_data == payload["data"]
            and existing_quarantine == payload["quarantine"]):
        return payload, False, old_db_version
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
    parsed = parse_sources(texts["sets_data.cpp"], texts["sets.cpp"])
    probe = build_payload(parsed, "1970-01-01")
    probe_counts = counts_of(probe)
    required = (
        "spike2_sets",
        "spike2_root",
        "spike1_sets",
        "cgc_sets",
        "pedretti_sets",
        "spooky_sets",
        "proc_sets",
        "ww_roms",
        "totan_files",
    )
    if any(not probe_counts[k] for k in required):
        summary = ", ".join(f"{k}={probe_counts[k]}" for k in required)
        print(
            "error: parsed sources are missing required sections "
            f"({summary}); refusing to write",
            file=sys.stderr,
        )
        return 1
    upstream_commit = None if args.source_dir else fetch_upstream_commit()
    try:
        payload, changed, old_db_version = write_database(
            parsed, upstream_commit=upstream_commit)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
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
        f"{counts['cgc_sets']} cgc sets, "
        f"{counts['fh2_roms']} fh2 roms, "
        f"{counts['ww_roms']} ww roms, "
        f"{counts['totan_files']} totan files, "
        f"{counts['pedretti_sets']} pedretti sets, "
        f"{counts['spooky_sets']} spooky sets, "
        f"{counts['proc_sets']} proc sets; "
        f"db_version {old_db_version} -> {payload['db_version']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
