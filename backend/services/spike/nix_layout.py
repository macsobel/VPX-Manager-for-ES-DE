"""ScoreView ``.nix`` sidecar management for Stern Spike 2 tables.

When a Stern Spike 2 table runs under VPMU, VPX's Nixie display plugin
only routes the Stern LCD onto the cabinet's ScoreView (DMD) window when
a ``<table>.nix`` layout sits beside ``<table>.vpx`` with:

- a ``- ScoreView`` section,
- a ``- Screen:`` visual whose ``Src`` is ``ctrl://VPMU/display?id=0``,
- ``Size: [1360, 768]`` (exact native resolution; Nixie validates aspect
  ratio strictly and silently discards the layout on any mismatch, such
  as ``[16, 9]``).

Safety rules:
- If ``<table>.nix`` already exists and already has a valid VPMU Screen
  entry, the file is left untouched.
- If ``<table>.nix`` exists and needs repair or merging, a timestamped
  backup (``<table>.nix.before-vpmu-<stamp>``) is written first, all
  unrelated sections and visuals are preserved, and the updated file is
  written atomically via temp file + ``os.replace``.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

SPIKE2_LCD_WIDTH = 1360
SPIKE2_LCD_HEIGHT = 768
VPMU_DISPLAY_SRC = "ctrl://VPMU/display?id=0"

CANONICAL_SCOREVIEW_BLOCK = (
    "- ScoreView\n"
    f"\tWidth: {SPIKE2_LCD_WIDTH}\n"
    f"\tHeight: {SPIKE2_LCD_HEIGHT}\n"
    "\tFit: Contain\n"
    "\n"
    "\tVisuals:\n"
    "\t\t- Screen:\n"
    f"\t\t\tRect: [0,0,{SPIKE2_LCD_WIDTH},{SPIKE2_LCD_HEIGHT}]\n"
    "\t\t\tStyle: LCD\n"
    f"\t\t\tSize: [{SPIKE2_LCD_WIDTH}, {SPIKE2_LCD_HEIGHT}]\n"
    f"\t\t\tSrc: {VPMU_DISPLAY_SRC}\n"
)

CANONICAL_NIX = (
    f"# ScoreView layout for the Stern Spike LCD "
    f"({SPIKE2_LCD_WIDTH}x{SPIKE2_LCD_HEIGHT})\n\n"
    + CANONICAL_SCOREVIEW_BLOCK
)

_SIZE_RE = re.compile(r"^\[\s*(\d+)\s*,\s*(\d+)\s*\]$")
_SECTION_RE = re.compile(r"^-\s+([^\s:#]+)\s*:?\s*(?:#.*)?$")
_KEY_VAL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*)\s*:\s*(.*)$")


def _indent_len(line: str) -> int:
    """Leading whitespace count (tabs count as 1 unit each for nesting)."""
    count = 0
    for ch in line:
        if ch in (" ", "\t"):
            count += 1
        else:
            break
    return count


def _strip_comment(value: str) -> str:
    """Strip an inline # comment outside quotes."""
    val = value.strip()
    if "#" in val:
        # Don't strip inside a URL fragment, though VPMU URIs have none.
        idx = val.find(" #")
        if idx != -1:
            val = val[:idx].strip()
    return val.strip("\"'")


def _parse_size(raw: str):
    """Return (width, height) ints if ``raw`` is '[W, H]', else None."""
    m = _SIZE_RE.match(_strip_comment(raw))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _find_scoreview_bounds(lines: list[str]):
    """Return (start_idx, end_idx) of the top-level ``- ScoreView`` section.

    Returns None when no ``- ScoreView`` section is present.
    """
    start = None
    for i, raw in enumerate(lines):
        if raw and raw[0] not in (" ", "\t", "#"):
            m = _SECTION_RE.match(raw.strip())
            if m:
                if start is not None:
                    return start, i
                if m.group(1).lower() == "scoreview":
                    start = i
    if start is not None:
        return start, len(lines)
    return None


def _parse_screen_blocks(lines: list[str], sec_start: int, sec_end: int):
    """Locate ``- Screen:`` visual blocks inside ``Visuals:`` of ScoreView.

    Returns ``(visuals_idx, visuals_indent, screens)`` where each screen
    is a dict:
        ``{"start": int, "end": int, "indent": str, "prop_indent": str,
           "props": {key_lower: (line_idx, raw_value)}}``
    """
    visuals_idx = None
    visuals_indent = None
    visuals_end = sec_end

    for i in range(sec_start + 1, sec_end):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind = _indent_len(lines[i])
        if visuals_idx is None:
            if stripped.lower().startswith("visuals:"):
                visuals_idx = i
                visuals_indent = ind
        else:
            if ind <= visuals_indent:
                visuals_end = i
                break

    if visuals_idx is None:
        return None, None, []

    screens = []
    cur = None
    for i in range(visuals_idx + 1, visuals_end):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind = _indent_len(line)
        if stripped.startswith("-"):
            if cur is not None:
                cur["end"] = i
                screens.append(cur)
                cur = None
            item_name = stripped[1:].strip().rstrip(":").lower()
            if item_name == "screen":
                cur = {
                    "start": i,
                    "end": visuals_end,
                    "item_indent_len": ind,
                    "indent": line[:ind],
                    "prop_indent": None,
                    "props": {},
                }
        elif cur is not None:
            if ind <= cur["item_indent_len"]:
                cur["end"] = i
                screens.append(cur)
                cur = None
                continue
            if cur["prop_indent"] is None:
                cur["prop_indent"] = line[:ind]
            m = _KEY_VAL_RE.match(stripped)
            if m:
                cur["props"][m.group(1).lower()] = (i, _strip_comment(m.group(2)))

    if cur is not None:
        cur["end"] = visuals_end
        screens.append(cur)

    return visuals_idx, visuals_indent, screens


def inspect_nix_text(text: str) -> dict:
    """Validate `.nix` text for the Stern Spike 2 VPMU ScoreView Screen.

    Returns ``{"valid": bool, "reason": str, "has_scoreview": bool,
    "has_vpmu_screen": bool, "size": (w, h) | None}``.
    """
    lines = text.splitlines()
    bounds = _find_scoreview_bounds(lines)
    if bounds is None:
        return {
            "valid": False,
            "reason": "missing_scoreview",
            "has_scoreview": False,
            "has_vpmu_screen": False,
            "size": None,
        }
    sec_start, sec_end = bounds
    _v_idx, _v_ind, screens = _parse_screen_blocks(lines, sec_start, sec_end)
    if not screens:
        return {
            "valid": False,
            "reason": "missing_screen",
            "has_scoreview": True,
            "has_vpmu_screen": False,
            "size": None,
        }

    saw_vpmu_src = False
    last_size = None
    for scr in screens:
        src_entry = scr["props"].get("src")
        size_entry = scr["props"].get("size")
        src_val = src_entry[1].lower() if src_entry else ""
        size_val = _parse_size(size_entry[1]) if size_entry else None
        if src_val == VPMU_DISPLAY_SRC.lower():
            saw_vpmu_src = True
            last_size = size_val
            if size_val == (SPIKE2_LCD_WIDTH, SPIKE2_LCD_HEIGHT):
                return {
                    "valid": True,
                    "reason": "",
                    "has_scoreview": True,
                    "has_vpmu_screen": True,
                    "size": size_val,
                }

    if saw_vpmu_src:
        return {
            "valid": False,
            "reason": "wrong_size",
            "has_scoreview": True,
            "has_vpmu_screen": True,
            "size": last_size,
        }
    return {
        "valid": False,
        "reason": "missing_src",
        "has_scoreview": True,
        "has_vpmu_screen": False,
        "size": None,
    }


def inspect_nix(nix_path) -> dict:
    """Inspect a ``<table>.nix`` file on disk. Never raises."""
    nix_path = Path(nix_path)
    if not nix_path.is_file():
        return {
            "exists": False,
            "valid": False,
            "reason": "missing",
            "path": str(nix_path),
            "has_scoreview": False,
            "has_vpmu_screen": False,
            "size": None,
        }
    try:
        text = nix_path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return {
            "exists": True,
            "valid": False,
            "reason": f"unreadable: {e}",
            "path": str(nix_path),
            "has_scoreview": False,
            "has_vpmu_screen": False,
            "size": None,
        }
    info = inspect_nix_text(text)
    return {"exists": True, "path": str(nix_path), **info}


def _detect_indent_unit(lines: list[str], sec_start: int, sec_end: int) -> str:
    """Detect whether the ScoreView section indents with tabs or spaces."""
    for i in range(sec_start + 1, sec_end):
        line = lines[i]
        if not line.strip() or line.strip().startswith("#"):
            continue
        if line.startswith("\t"):
            return "\t"
        if line.startswith(" "):
            spaces = len(line) - len(line.lstrip(" "))
            return " " * max(2, spaces)
    return "\t"


def _screen_block_lines(item_indent: str, prop_indent: str, newline: str) -> list[str]:
    return [
        f"{item_indent}- Screen:{newline}",
        f"{prop_indent}Rect: [0,0,{SPIKE2_LCD_WIDTH},{SPIKE2_LCD_HEIGHT}]{newline}",
        f"{prop_indent}Style: LCD{newline}",
        f"{prop_indent}Size: [{SPIKE2_LCD_WIDTH}, {SPIKE2_LCD_HEIGHT}]{newline}",
        f"{prop_indent}Src: {VPMU_DISPLAY_SRC}{newline}",
    ]


def merge_spike2_nix_text(text: str) -> str:
    """Return ``text`` merged with the required Spike 2 VPMU ScoreView Screen.

    Preserves all unrelated sections, comments, and visuals. If ``text``
    already contains a valid VPMU Screen visual, returns ``text``
    unchanged.
    """
    if inspect_nix_text(text)["valid"]:
        return text

    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    plain_lines = [ln.rstrip("\r\n") for ln in lines]

    def _ensure_trailing_nl(lst: list[str]):
        if lst and not lst[-1].endswith(("\n", "\r")):
            lst[-1] = lst[-1] + newline

    bounds = _find_scoreview_bounds(plain_lines)
    if bounds is None:
        _ensure_trailing_nl(lines)
        if lines and lines[-1].strip() != "":
            lines.append(newline)
        block = CANONICAL_SCOREVIEW_BLOCK.replace("\n", newline)
        lines.append(block)
        return "".join(lines)

    sec_start, sec_end = bounds
    unit = _detect_indent_unit(plain_lines, sec_start, sec_end)
    v_idx, v_ind, screens = _parse_screen_blocks(plain_lines, sec_start, sec_end)

    # Case 1: There is already a Screen visual targeting VPMU display 0
    # (e.g. wrong Size such as [16, 9]). Fix its Size in place.
    for scr in screens:
        src_entry = scr["props"].get("src")
        if src_entry and src_entry[1].lower() == VPMU_DISPLAY_SRC.lower():
            prop_indent = scr["prop_indent"] or (scr["indent"] + unit)
            size_entry = scr["props"].get("size")
            size_line = (
                f"{prop_indent}Size: [{SPIKE2_LCD_WIDTH}, {SPIKE2_LCD_HEIGHT}]{newline}"
            )
            if size_entry is not None:
                lines[size_entry[0]] = size_line
            else:
                insert_at = scr["end"]
                while insert_at > scr["start"] + 1 and not plain_lines[insert_at - 1].strip():
                    insert_at -= 1
                _ensure_trailing_nl(lines[:insert_at])
                if insert_at > 0 and not lines[insert_at - 1].endswith(("\n", "\r")):
                    lines[insert_at - 1] = lines[insert_at - 1] + newline
                lines.insert(insert_at, size_line)
            return "".join(lines)

    # Case 2: ScoreView has a Visuals: block, but no VPMU Screen yet.
    # Append our managed Screen visual at the end of Visuals: while
    # preserving every existing visual.
    if v_idx is not None:
        v_prefix = plain_lines[v_idx][:v_ind]
        if screens:
            item_indent = screens[0]["indent"]
            prop_indent = screens[0]["prop_indent"] or (item_indent + unit)
            insert_at = screens[-1]["end"]
        else:
            item_indent = v_prefix + unit
            prop_indent = item_indent + unit
            # Find end of Visuals: block
            insert_at = sec_end
            for i in range(v_idx + 1, sec_end):
                st = plain_lines[i].strip()
                if st and not st.startswith("#") and _indent_len(plain_lines[i]) <= v_ind:
                    insert_at = i
                    break
        while insert_at > v_idx + 1 and not plain_lines[insert_at - 1].strip():
            insert_at -= 1
        if insert_at > 0 and not lines[insert_at - 1].endswith(("\n", "\r")):
            lines[insert_at - 1] = lines[insert_at - 1] + newline
        new_block = _screen_block_lines(item_indent, prop_indent, newline)
        lines[insert_at:insert_at] = new_block
        return "".join(lines)

    # Case 3: ScoreView exists but has no Visuals: block at all.
    insert_at = sec_end
    while insert_at > sec_start + 1 and not plain_lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at > 0 and not lines[insert_at - 1].endswith(("\n", "\r")):
        lines[insert_at - 1] = lines[insert_at - 1] + newline
    visuals_block = [
        f"{newline}",
        f"{unit}Visuals:{newline}",
        *_screen_block_lines(unit * 2, unit * 3, newline),
    ]
    lines[insert_at:insert_at] = visuals_block
    return "".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _backup_nix(nix_path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = Path(f"{nix_path}.before-vpmu-{stamp}")
    if backup.exists():
        # Avoid clobbering if called twice in the same second.
        n = 1
        while Path(f"{nix_path}.before-vpmu-{stamp}-{n}").exists():
            n += 1
        backup = Path(f"{nix_path}.before-vpmu-{stamp}-{n}")
    shutil.copy2(nix_path, backup)
    return backup


def ensure_spike2_nix(vpx_path) -> dict:
    """Ensure ``<table>.nix`` beside ``vpx_path`` has the Spike 2 Screen.

    Creates the file when absent, merges cleanly (with a timestamped
    backup) when present and missing/wrong, and leaves valid files
    untouched. Never raises; returns
    ``{"ok", "changed", "action", "path", "backup", "error"}``.
    """
    vpx_path = Path(vpx_path)
    nix_path = vpx_path.with_suffix(".nix")
    result = {
        "ok": False,
        "changed": False,
        "action": "none",
        "path": str(nix_path),
        "backup": None,
        "error": "",
    }
    try:
        if not nix_path.is_file():
            _write_atomic(nix_path, CANONICAL_NIX)
            result.update({"ok": True, "changed": True, "action": "created"})
            logger.info(f"Spike: created ScoreView layout {nix_path.name}")
            return result

        existing = nix_path.read_text(encoding="utf-8", errors="replace")
        if inspect_nix_text(existing)["valid"]:
            result.update({"ok": True, "changed": False, "action": "ok"})
            return result

        merged = merge_spike2_nix_text(existing)
        backup = _backup_nix(nix_path)
        _write_atomic(nix_path, merged)
        result.update(
            {
                "ok": True,
                "changed": True,
                "action": "merged",
                "backup": str(backup),
            }
        )
        logger.info(
            f"Spike: updated ScoreView layout {nix_path.name} "
            f"(backup saved as {backup.name})"
        )
        return result
    except Exception as e:
        logger.warning(f"Spike: could not update {nix_path.name}: {e}")
        result["error"] = str(e)
        return result
