"""ScoreView ``.nix`` sidecar management for Stern Spike 2 tables.

When a Stern Spike 2 table runs under VPMU, VPX's Nixie display plugin
only routes the Stern LCD onto the cabinet's ScoreView (DMD) window when
a ``<table>.nix`` layout sits beside ``<table>.vpx`` with:

- a ``- ScoreView`` section,
- a ``- Screen:`` visual whose ``Src`` is ``ctrl://VPMU/display?id=0``,
- ``Size: [1360, 768]`` (exact native resolution; Nixie validates aspect
  ratio strictly and silently discards the layout on any mismatch, such
  as ``[16, 9]``).

The layout canvas (the section's ``Width``/``Height``) is the DMD
panel's actual size when the caller knows it (``panel=(w, h)``, resolved
from the display profile / VPX ini — see
``vpmu_setup.scoreview_panel_size``), and the Screen's ``Rect`` centers
the 1360x768 LCD inside that canvas. Without a known panel the canvas
is the LCD's own size and the Rect sits at ``[0, 0]`` — the historical
behavior, which left the picture anchored to the panel's left edge
with black space on the right (560 px on a 1920-wide panel).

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


def _canvas_for(panel):
    """(canvas_w, canvas_h): the panel size when known, else the LCD's."""
    if panel:
        try:
            w, h = int(panel[0]), int(panel[1])
        except (TypeError, ValueError, IndexError):
            return SPIKE2_LCD_WIDTH, SPIKE2_LCD_HEIGHT
        if w > 0 and h > 0:
            return w, h
    return SPIKE2_LCD_WIDTH, SPIKE2_LCD_HEIGHT


def centered_offset(panel):
    """(x, y) offset that centers the LCD inside the canvas."""
    cw, ch = _canvas_for(panel)
    return (
        max(0, (cw - SPIKE2_LCD_WIDTH) // 2),
        max(0, (ch - SPIKE2_LCD_HEIGHT) // 2),
    )


def scoreview_block(panel=None):
    """The canonical ``- ScoreView`` section for ``panel`` (or None)."""
    cw, ch = _canvas_for(panel)
    ox, oy = centered_offset(panel)
    return (
        "- ScoreView\n"
        f"\tWidth: {cw}\n"
        f"\tHeight: {ch}\n"
        "\tFit: Contain\n"
        "\n"
        "\tVisuals:\n"
        "\t\t- Screen:\n"
        f"\t\t\tRect: [{ox},{oy},{SPIKE2_LCD_WIDTH},{SPIKE2_LCD_HEIGHT}]\n"
        "\t\t\tStyle: LCD\n"
        f"\t\t\tSize: [{SPIKE2_LCD_WIDTH}, {SPIKE2_LCD_HEIGHT}]\n"
        f"\t\t\tSrc: {VPMU_DISPLAY_SRC}\n"
    )


def canonical_nix(panel=None):
    """A complete canonical ``.nix`` file for ``panel`` (or None)."""
    return (
        f"# ScoreView layout for the Stern Spike LCD "
        f"({SPIKE2_LCD_WIDTH}x{SPIKE2_LCD_HEIGHT})\n\n"
        + scoreview_block(panel)
    )


CANONICAL_SCOREVIEW_BLOCK = scoreview_block()
CANONICAL_NIX = canonical_nix()

_SIZE_RE = re.compile(r"^\[\s*(\d+)\s*,\s*(\d+)\s*\]$")
_RECT_RE = re.compile(
    r"^\[\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]$"
)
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


def _parse_rect(raw: str):
    """Return (x, y, w, h) ints if ``raw`` is '[X, Y, W, H]', else None."""
    m = _RECT_RE.match(_strip_comment(raw))
    if not m:
        return None
    return tuple(int(g) for g in m.groups())


def _section_geometry(lines: list[str], sec_start: int, sec_end: int):
    """The ScoreView section's own ``Width``/``Height`` entries.

    Returns ``{"width": (line_idx, int|None) | None,
    "height": (line_idx, int|None) | None, "child_indent": str|None}``
    scanning the section's direct children (the keys before
    ``Visuals:`` at the first child's indent level).
    """
    found = {"width": None, "height": None, "child_indent": None}
    for i in range(sec_start + 1, sec_end):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind = _indent_len(line)
        if found["child_indent"] is None:
            found["child_indent"] = line[:ind]
        if ind != len(found["child_indent"]):
            continue
        if stripped.lower().startswith("visuals:"):
            break
        m = _KEY_VAL_RE.match(stripped)
        if not m:
            continue
        key = m.group(1).lower()
        if key in ("width", "height") and found[key] is None:
            try:
                val = int(_strip_comment(m.group(2)))
            except ValueError:
                val = None
            found[key] = (i, val)
    return found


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


def inspect_nix_text(text: str, panel=None) -> dict:
    """Validate `.nix` text for the Stern Spike 2 VPMU ScoreView Screen.

    ``panel`` is the DMD panel's ``(width, height)`` when known (see
    ``vpmu_setup.scoreview_panel_size``); the layout is then also
    checked against it: the section canvas must be the panel size and
    the Screen's ``Rect`` must center the LCD inside it. Without a
    panel, the historical content-sized canvas with the Rect at
    ``[0, 0]`` is what's expected. A Rect that starts outside the
    canvas is ``rect_out_of_bounds``; the right and bottom edges are
    bounded when the panel is at least as wide/tall as the LCD (a
    smaller panel is the designed ``Fit: Contain`` case — the offset
    check governs there).

    Returns ``{"valid": bool, "reason": str, "has_scoreview": bool,
    "has_vpmu_screen": bool, "size": (w, h) | None,
    "rect": (x, y, w, h) | None, "canvas": (w, h) | None}``.
    """
    base = {
        "valid": False,
        "reason": "",
        "has_scoreview": False,
        "has_vpmu_screen": False,
        "size": None,
        "rect": None,
        "canvas": None,
    }
    lines = text.splitlines()
    bounds = _find_scoreview_bounds(lines)
    if bounds is None:
        return {**base, "reason": "missing_scoreview"}
    sec_start, sec_end = bounds
    base["has_scoreview"] = True
    _v_idx, _v_ind, screens = _parse_screen_blocks(lines, sec_start, sec_end)
    if not screens:
        return {**base, "reason": "missing_screen"}

    vpmu = None
    for scr in screens:
        src_entry = scr["props"].get("src")
        if src_entry and src_entry[1].lower() == VPMU_DISPLAY_SRC.lower():
            vpmu = scr
            break
    if vpmu is None:
        return {**base, "reason": "missing_src"}
    base["has_vpmu_screen"] = True

    size_entry = vpmu["props"].get("size")
    size_val = _parse_size(size_entry[1]) if size_entry else None
    base["size"] = size_val
    if size_val != (SPIKE2_LCD_WIDTH, SPIKE2_LCD_HEIGHT):
        return {**base, "reason": "wrong_size"}

    canvas_w, canvas_h = _canvas_for(panel)
    geo = _section_geometry(lines, sec_start, sec_end)
    if geo["width"] is not None and geo["height"] is not None:
        base["canvas"] = (geo["width"][1], geo["height"][1])
        if base["canvas"] != (canvas_w, canvas_h):
            return {**base, "reason": "wrong_canvas"}

    rect_entry = vpmu["props"].get("rect")
    if rect_entry is None:
        return {**base, "reason": "missing_rect"}
    rect_val = _parse_rect(rect_entry[1])
    if rect_val is None:
        return {**base, "reason": "bad_rect"}
    base["rect"] = rect_val
    rx, ry, rw, rh = rect_val
    if (rw, rh) != (SPIKE2_LCD_WIDTH, SPIKE2_LCD_HEIGHT):
        return {**base, "reason": "rect_wrong_size"}
    if (
        rx < 0
        or ry < 0
        or (canvas_w >= SPIKE2_LCD_WIDTH and rx + rw > canvas_w)
        or (canvas_h >= SPIKE2_LCD_HEIGHT and ry + rh > canvas_h)
    ):
        return {**base, "reason": "rect_out_of_bounds"}
    if (rx, ry) != centered_offset(panel):
        return {**base, "reason": "rect_not_centered"}
    return {**base, "valid": True}


def inspect_nix(nix_path, panel=None) -> dict:
    """Inspect a ``<table>.nix`` file on disk. Never raises."""
    nix_path = Path(nix_path)
    empty = {
        "valid": False,
        "has_scoreview": False,
        "has_vpmu_screen": False,
        "size": None,
        "rect": None,
        "canvas": None,
    }
    if not nix_path.is_file():
        return {
            "exists": False,
            "reason": "missing",
            "path": str(nix_path),
            **empty,
        }
    try:
        text = nix_path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return {
            "exists": True,
            "reason": f"unreadable: {e}",
            "path": str(nix_path),
            **empty,
        }
    info = inspect_nix_text(text, panel=panel)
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


def _screen_block_lines(
    item_indent: str, prop_indent: str, newline: str, panel=None
) -> list[str]:
    ox, oy = centered_offset(panel)
    return [
        f"{item_indent}- Screen:{newline}",
        f"{prop_indent}Rect: [{ox},{oy},{SPIKE2_LCD_WIDTH},{SPIKE2_LCD_HEIGHT}]{newline}",
        f"{prop_indent}Style: LCD{newline}",
        f"{prop_indent}Size: [{SPIKE2_LCD_WIDTH}, {SPIKE2_LCD_HEIGHT}]{newline}",
        f"{prop_indent}Src: {VPMU_DISPLAY_SRC}{newline}",
    ]


def merge_spike2_nix_text(text: str, panel=None) -> str:
    """Return ``text`` merged with the required Spike 2 VPMU ScoreView Screen.

    Preserves all unrelated sections, comments, and visuals. If ``text``
    already contains a valid VPMU Screen visual, returns ``text``
    unchanged. ``panel`` is the DMD panel's ``(width, height)`` when
    known: the section canvas is normalized to it and the Screen's
    Rect is (re)centered inside it.
    """
    if inspect_nix_text(text, panel=panel)["valid"]:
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
        block = scoreview_block(panel).replace("\n", newline)
        lines.append(block)
        return "".join(lines)

    sec_start, sec_end = bounds
    unit = _detect_indent_unit(plain_lines, sec_start, sec_end)

    # Normalize the section canvas (Width/Height) to the panel in
    # effect. Existing lines are rewritten in place; missing ones are
    # inserted directly under the section header, after which every
    # index is recomputed.
    canvas_w, canvas_h = _canvas_for(panel)
    geo = _section_geometry(plain_lines, sec_start, sec_end)
    child_indent = geo["child_indent"] or unit
    inserted = False
    insert_at = sec_start + 1
    for key, val in (("Width", canvas_w), ("Height", canvas_h)):
        entry = geo[key.lower()]
        new_line = f"{child_indent}{key}: {val}{newline}"
        if entry is not None:
            lines[entry[0]] = new_line
        else:
            lines.insert(insert_at, new_line)
            insert_at += 1
            inserted = True
    if inserted:
        plain_lines = [ln.rstrip("\r\n") for ln in lines]
        bounds = _find_scoreview_bounds(plain_lines)
        sec_start, sec_end = bounds

    v_idx, v_ind, screens = _parse_screen_blocks(plain_lines, sec_start, sec_end)

    # Case 1: There is already a Screen visual targeting VPMU display 0
    # (e.g. wrong Size such as [16, 9], or a Rect that is not centered
    # for the panel in effect). Fix its Size and Rect in place.
    for scr in screens:
        src_entry = scr["props"].get("src")
        if src_entry and src_entry[1].lower() == VPMU_DISPLAY_SRC.lower():
            prop_indent = scr["prop_indent"] or (scr["indent"] + unit)
            ox, oy = centered_offset(panel)
            rect_line = (
                f"{prop_indent}Rect: [{ox},{oy},"
                f"{SPIKE2_LCD_WIDTH},{SPIKE2_LCD_HEIGHT}]{newline}"
            )
            rect_entry = scr["props"].get("rect")
            if rect_entry is not None:
                lines[rect_entry[0]] = rect_line
            else:
                at = scr["start"] + 1
                if not lines[at - 1].endswith(("\n", "\r")):
                    lines[at - 1] = lines[at - 1] + newline
                lines.insert(at, rect_line)
                # The insert shifted every later line; refresh the
                # screen parse before touching Size.
                plain_lines = [ln.rstrip("\r\n") for ln in lines]
                b2 = _find_scoreview_bounds(plain_lines)
                _v2, _vi2, screens2 = _parse_screen_blocks(
                    plain_lines, b2[0], b2[1]
                )
                scr = next(
                    s
                    for s in screens2
                    if s["props"].get("src")
                    and s["props"]["src"][1].lower()
                    == VPMU_DISPLAY_SRC.lower()
                )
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
        new_block = _screen_block_lines(item_indent, prop_indent, newline, panel)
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
        *_screen_block_lines(unit * 2, unit * 3, newline, panel),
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


def ensure_spike2_nix(vpx_path, panel=None) -> dict:
    """Ensure ``<table>.nix`` beside ``vpx_path`` has the Spike 2 Screen.

    Creates the file when absent, merges cleanly (with a timestamped
    backup) when present and missing/wrong, and leaves valid files
    untouched. ``panel`` is the DMD panel's ``(width, height)`` when
    known — the layout is then written centered for that panel.
    Never raises; returns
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
            _write_atomic(nix_path, canonical_nix(panel))
            result.update({"ok": True, "changed": True, "action": "created"})
            logger.info(f"Spike: created ScoreView layout {nix_path.name}")
            return result

        existing = nix_path.read_text(encoding="utf-8", errors="replace")
        if inspect_nix_text(existing, panel=panel)["valid"]:
            result.update({"ok": True, "changed": False, "action": "ok"})
            return result

        merged = merge_spike2_nix_text(existing, panel=panel)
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
