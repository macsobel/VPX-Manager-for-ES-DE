#!/usr/bin/env python3
"""Triage report for upstream VPMU changes, for the sets-db workflow.

The daily Update Spike Sets Database workflow regenerates the sets
database from upstream VPMU sources. When upstream changes shape (a
new field on a set struct, a new struct, a set the generator has to
quarantine), the right next step is a human-scale classification:
read the upstream builder code that consumes the new shape and
decide what it means for set building. This module prepares that
classification. It compares the previously published database and
sets.h against the regenerated ones and writes a Markdown report
plus a small JSON verdict:

  needs_triage is true when
    - a set struct gained, lost, or changed a field, or a whole
      struct appeared or disappeared, or
    - the regenerated database quarantines a set the published
      database did not, or
    - the workflow's test gate failed (the caller passes that in).

Purely additive rows of known shapes (a new Stern game on an
existing struct, say) do not need triage: the database update flows
and the workflow's change summary already records them.

Usage (from the workflow):
    python3 backend/services/spike/triage_upstream.py \
        --old-db old.json --new-db new.json \
        --old-sets-h old.h --new-sets-h new.h \
        --old-commit SHA --new-commit SHA \
        [--tests-failed] --out-md triage.md --out-json triage.json

The verdict JSON is {"needs_triage": bool, "reasons": [str, ...]}.
The script always exits 0: triage is advisory, never a publish gate.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
from pathlib import Path


# ---------------------------------------------------------------------------
# sets.h struct parsing
# ---------------------------------------------------------------------------

def _strip_line_comments(text: str) -> str:
    """Remove // comments, respecting double-quoted strings."""
    out_lines = []
    for line in text.splitlines():
        in_str = False
        escaped = False
        cut = len(line)
        i = 0
        while i < len(line) - 1:
            ch = line[i]
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = not in_str
            elif ch == "/" and line[i + 1] == "/" and not in_str:
                cut = i
                break
            i += 1
        out_lines.append(line[:cut])
    return "\n".join(out_lines)


_STRUCT_RE = re.compile(r"\bstruct\s+([A-Za-z_]\w*)\s*\{")


def parse_structs(text: str) -> dict[str, list[str]]:
    """Map each struct name in a sets.h text to its field signatures.

    A field signature is one declaration statement with whitespace
    collapsed and any default value kept, e.g.
    ``const char* full_version = nullptr``. Order is preserved: the
    generator parses set rows positionally, so where a field sits in
    the struct is part of what a triage has to see.
    """
    text = _strip_line_comments(text)
    structs: dict[str, list[str]] = {}
    for match in _STRUCT_RE.finditer(text):
        name = match.group(1)
        depth = 1
        i = match.end()
        while i < len(text) and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        body = text[match.end():i - 1]
        fields = []
        for statement in body.split(";"):
            signature = " ".join(statement.split())
            if signature:
                fields.append(signature)
        structs[name] = fields
    return structs


def diff_structs(old: dict[str, list[str]],
                 new: dict[str, list[str]]) -> list[str]:
    """Human-readable lines describing struct changes between two
    parse_structs results. Empty when the shapes are identical."""
    lines: list[str] = []
    for name in sorted(set(new) - set(old)):
        lines.append(f"New struct `{name}` ({len(new[name])} fields).")
    for name in sorted(set(old) - set(new)):
        lines.append(f"Struct `{name}` removed ({len(old[name])} fields).")
    for name in sorted(set(old) & set(new)):
        if old[name] == new[name]:
            continue
        lines.append(f"Struct `{name}` changed:")
        matcher = difflib.SequenceMatcher(
            a=old[name], b=new[name], autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            for signature in old[name][i1:i2]:
                lines.append(f"  - removed: `{signature}`")
            for signature in new[name][j1:j2]:
                lines.append(f"  - added: `{signature}`")
    return lines


# ---------------------------------------------------------------------------
# Database comparison
# ---------------------------------------------------------------------------

def _quarantine_map(db: dict) -> dict[str, str]:
    result: dict[str, str] = {}
    entries = db.get("quarantine")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict):
                name = entry.get("set") or entry.get("name")
                if name:
                    result[str(name)] = str(entry.get("reason") or "")
    return result


def _family_counts(db: dict) -> dict[str, int]:
    data = db.get("data")
    counts: dict[str, int] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, list):
                counts[str(key)] = len(value)
    return counts


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def build_report(old_db: dict, new_db: dict,
                 old_sets_h: str, new_sets_h: str,
                 old_commit: str, new_commit: str,
                 tests_failed: bool) -> tuple[str, bool, list[str]]:
    """Return (markdown, needs_triage, reasons)."""
    reasons: list[str] = []

    struct_lines = diff_structs(parse_structs(old_sets_h),
                                parse_structs(new_sets_h))
    if struct_lines:
        reasons.append("upstream set structs changed shape")

    old_quarantine = _quarantine_map(old_db)
    new_quarantine = _quarantine_map(new_db)
    fresh_quarantine = {
        name: reason for name, reason in new_quarantine.items()
        if name not in old_quarantine
    }
    if fresh_quarantine:
        reasons.append(
            "new sets quarantined: " + ", ".join(sorted(fresh_quarantine)))

    if tests_failed:
        reasons.append("the database test gate failed")

    needs_triage = bool(reasons)

    lines = [
        "## VPMU upstream triage",
        "",
        f"Upstream VPMU moved from `{old_commit or 'unknown'}` to "
        f"`{new_commit or 'unknown'}`. This report was generated by "
        "the Update Spike Sets Database workflow so the parity work "
        "starts with the diagnosis attached.",
        "",
    ]
    if tests_failed:
        lines += [
            "### Failed run",
            "",
            "Regeneration or the database test gate failed on this "
            "run; nothing was published. See the workflow run log for "
            "the failing step.",
            "",
        ]
    if fresh_quarantine:
        lines += ["### Sets waiting (new quarantine entries)", ""]
        for name in sorted(fresh_quarantine):
            lines.append(f"- `{name}`: {fresh_quarantine[name]}")
        lines.append("")
    if struct_lines:
        lines += ["### Upstream struct changes (sets.h)", ""]
        for line in struct_lines:
            lines.append(f"- {line}" if not line.startswith("  ") else line)
        lines.append("")
    old_counts = _family_counts(old_db)
    new_counts = _family_counts(new_db)
    if old_counts or new_counts:
        lines += ["### Set counts (published -> regenerated)", ""]
        for key in sorted(set(old_counts) | set(new_counts)):
            lines.append(
                f"- {key}: {old_counts.get(key, 0)} -> "
                f"{new_counts.get(key, 0)}")
        lines.append("")
    lines += [
        "### Classification checklist",
        "",
        "For each new field or shape above: read the upstream builder "
        "code that consumes it (package.cpp, machines.cpp, sets.cpp) "
        "and decide whether it is plain data the generator should "
        "capture, new build behavior the set builders must mirror, "
        "or something that stays out of sets entirely. A quarantined "
        "set waits, named in the app's Tools page, until its shape "
        "is supported; every other set keeps flowing.",
        "",
    ]
    return "\n".join(lines), needs_triage, reasons


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _load_json(path: str) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _load_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old-db", required=True)
    parser.add_argument("--new-db", required=True)
    parser.add_argument("--old-sets-h", required=True)
    parser.add_argument("--new-sets-h", required=True)
    parser.add_argument("--old-commit", default="")
    parser.add_argument("--new-commit", default="")
    parser.add_argument("--tests-failed", action="store_true")
    parser.add_argument("--out-md", required=True)
    parser.add_argument("--out-json", required=True)
    args = parser.parse_args(argv)

    markdown, needs_triage, reasons = build_report(
        _load_json(args.old_db),
        _load_json(args.new_db),
        _load_text(args.old_sets_h),
        _load_text(args.new_sets_h),
        args.old_commit,
        args.new_commit,
        args.tests_failed,
    )
    Path(args.out_md).write_text(markdown, encoding="utf-8")
    Path(args.out_json).write_text(
        json.dumps({"needs_triage": needs_triage, "reasons": reasons},
                   indent=2) + "\n",
        encoding="utf-8")
    print(f"needs_triage={str(needs_triage).lower()}")
    for reason in reasons:
        print(f"- {reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
