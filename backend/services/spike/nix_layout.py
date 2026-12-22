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
``vpmu_setup.scoreview_panel_size``), and the Screen's ``Rect`` scales
the 1360:768 LCD proportionally to fit and center inside that canvas
while keeping ``Size: [1360, 768]`` exact. Without a known panel the
canvas is the LCD's own size and the Rect sits at ``[0, 0, 1360, 768]``.

Safety rules:
- If ``<table>.nix`` already exists and already has a valid VPMU Screen
  entry, the file is left untouched.
- If ``<table>.nix`` exists and needs repair or merging, a timestamped
  backup (``<table>.nix.before-vpmu-<stamp>``) is written first, all
  unrelated sections and visuals are preserved, and the updated file is
  written atomically via temp file + ``os.replace``.

Alongside the Spike 2 single-display API, this module also provides a
generalized layout-driven API (``ensure_layout_nix`` and friends) for any
VPMU game with one or more displays: displays are stacked vertically in
display-id order, fitted as one composed picture into the panel canvas
when known, and validated or merged using the same backup and atomic-write
safety rules.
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


def fitted_rect(panel):
    """(x, y, w, h) of the largest 1360:768 Screen centered inside the canvas."""
    cw, ch = _canvas_for(panel)
    if (cw, ch) == (SPIKE2_LCD_WIDTH, SPIKE2_LCD_HEIGHT):
        return (0, 0, SPIKE2_LCD_WIDTH, SPIKE2_LCD_HEIGHT)
    scale = min(cw / SPIKE2_LCD_WIDTH, ch / SPIKE2_LCD_HEIGHT)
    rw = max(1, min(cw, int(round(SPIKE2_LCD_WIDTH * scale))))
    rh = max(1, min(ch, int(round(SPIKE2_LCD_HEIGHT * scale))))
    ox = (cw - rw) // 2
    oy = (ch - rh) // 2
    return (ox, oy, rw, rh)


def centered_offset(panel):
    """(x, y) offset that centers the fitted LCD inside the canvas."""
    ox, oy, _rw, _rh = fitted_rect(panel)
    return (ox, oy)


def scoreview_block(panel=None):
    """The canonical ``- ScoreView`` section for ``panel`` (or None)."""
    cw, ch = _canvas_for(panel)
    ox, oy, rw, rh = fitted_rect(panel)
    return (
        "- ScoreView\n"
        f"\tWidth: {cw}\n"
        f"\tHeight: {ch}\n"
        "\tFit: Contain\n"
        "\n"
        "\tVisuals:\n"
        "\t\t- Screen:\n"
        f"\t\t\tRect: [{ox},{oy},{rw},{rh}]\n"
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
    the Screen's ``Rect`` must match the aspect-fitted, centered box
    inside it. Without a panel, the native 1360x768 canvas with Rect
    ``[0, 0, 1360, 768]`` is expected. A Rect extending outside the
    canvas is ``rect_out_of_bounds``.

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
    exp_x, exp_y, exp_w, exp_h = fitted_rect(panel)
    rx, ry, rw, rh = rect_val
    if (rw, rh) != (exp_w, exp_h):
        return {**base, "reason": "rect_wrong_size"}
    if rx < 0 or ry < 0 or rx + rw > canvas_w or ry + rh > canvas_h:
        return {**base, "reason": "rect_out_of_bounds"}
    if (rx, ry) != (exp_x, exp_y):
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
    ox, oy, rw, rh = fitted_rect(panel)
    return [
        f"{item_indent}- Screen:{newline}",
        f"{prop_indent}Rect: [{ox},{oy},{rw},{rh}]{newline}",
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
            ox, oy, rw, rh = fitted_rect(panel)
            rect_line = f"{prop_indent}Rect: [{ox},{oy},{rw},{rh}]{newline}"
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


# Generalized multi-display VPMU layout API.

_VPMU_DISPLAY_SRC_RE = re.compile(
    r"^ctrl://vpmu/display\?id=(\d+)$", re.IGNORECASE
)


def _normalize_displays(displays) -> list[tuple[int, int]]:
    """Normalize a sequence of (w, h) pairs or {"width", "height"} dicts."""
    if not displays:
        return []
    out: list[tuple[int, int]] = []
    for entry in displays:
        if isinstance(entry, dict):
            w, h = int(entry["width"]), int(entry["height"])
        else:
            w, h = int(entry[0]), int(entry[1])
        out.append((w, h))
    return out


def composed_canvas(displays) -> tuple[int, int]:
    """(width, height) of displays stacked vertically in display-id order."""
    norm = _normalize_displays(displays)
    if not norm:
        return (0, 0)
    return (max(w for w, _h in norm), sum(h for _w, h in norm))


def layout_canvas(displays, panel=None) -> tuple[int, int]:
    """The canvas in effect: valid ``panel`` when given, else composed canvas."""
    if panel:
        try:
            w, h = int(panel[0]), int(panel[1])
        except (TypeError, ValueError, IndexError):
            pass
        else:
            if w > 0 and h > 0:
                return (w, h)
    return composed_canvas(displays)


def layout_rects(displays, panel=None) -> list[tuple[int, int, int, int]]:
    """List of (x, y, w, h) screen rects, one per display in id order."""
    norm = _normalize_displays(displays)
    if not norm:
        return []
    native: list[tuple[int, int, int, int]] = []
    y_cur = 0
    for w, h in norm:
        native.append((0, y_cur, w, h))
        y_cur += h

    cw0, ch0 = composed_canvas(norm)
    cw, ch = layout_canvas(norm, panel)
    if (cw, ch) == (cw0, ch0):
        return native

    s = min(cw / cw0, ch / ch0)
    scaled_w = int(round(cw0 * s))
    scaled_h = int(round(ch0 * s))
    ox = (cw - scaled_w) // 2
    oy = (ch - scaled_h) // 2

    rects: list[tuple[int, int, int, int]] = []
    for x, y, w, h in native:
        ex0 = ox + int(round(x * s))
        ey0 = oy + int(round(y * s))
        ex1 = ox + int(round((x + w) * s))
        ey1 = oy + int(round((y + h) * s))
        ex0 = max(0, min(cw - 1, ex0))
        ey0 = max(0, min(ch - 1, ey0))
        rw = max(1, min(cw - ex0, ex1 - ex0))
        rh = max(1, min(ch - ey0, ey1 - ey0))
        rects.append((ex0, ey0, rw, rh))
    return rects


def _layout_screen_lines(
    displays, item_indent: str, prop_indent: str, newline: str, panel=None
) -> list[str]:
    norm = _normalize_displays(displays)
    rects = layout_rects(norm, panel)
    out: list[str] = []
    for idx, ((nw, nh), (rx, ry, rw, rh)) in enumerate(zip(norm, rects)):
        out.extend(
            [
                f"{item_indent}- Screen:{newline}",
                f"{prop_indent}Rect: [{rx},{ry},{rw},{rh}]{newline}",
                f"{prop_indent}Style: LCD{newline}",
                f"{prop_indent}Size: [{nw}, {nh}]{newline}",
                f"{prop_indent}Src: ctrl://VPMU/display?id={idx}{newline}",
            ]
        )
    return out


def layout_block(displays, panel=None) -> str:
    """The canonical ``- ScoreView`` section for ``displays`` and ``panel``."""
    norm = _normalize_displays(displays)
    cw, ch = layout_canvas(norm, panel)
    lines = [
        "- ScoreView\n",
        f"\tWidth: {cw}\n",
        f"\tHeight: {ch}\n",
        "\tFit: Contain\n",
        "\n",
        "\tVisuals:\n",
    ]
    lines.extend(_layout_screen_lines(norm, "\t\t", "\t\t\t", "\n", panel))
    return "".join(lines)


def canonical_layout_nix(displays, panel=None) -> str:
    """A complete canonical ``.nix`` file for ``displays`` and ``panel``."""
    norm = _normalize_displays(displays)
    dims = " + ".join(f"{w}x{h}" for w, h in norm)
    noun = "display" if len(norm) == 1 else "displays"
    return (
        f"# ScoreView layout for the VPMU {noun} ({dims})\n\n"
        + layout_block(norm, panel)
    )


def inspect_layout_text(text: str, displays, panel=None) -> dict:
    """Validate ``.nix`` text against a VPMU display layout and optional panel."""
    norm = _normalize_displays(displays)
    base = {
        "valid": False,
        "reason": "",
        "has_scoreview": False,
        "has_vpmu_screen": False,
        "size": None,
        "rect": None,
        "canvas": None,
        "sizes": [],
        "rects": [],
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

    vpmu_by_id: dict[int, list[dict]] = {}
    for scr in screens:
        src_entry = scr["props"].get("src")
        if not src_entry:
            continue
        m = _VPMU_DISPLAY_SRC_RE.match(src_entry[1])
        if m:
            did = int(m.group(1))
            vpmu_by_id.setdefault(did, []).append(scr)

    if not vpmu_by_id:
        return {**base, "reason": "missing_src"}
    base["has_vpmu_screen"] = True

    expected_ids = set(range(len(norm)))
    if set(vpmu_by_id.keys()) != expected_ids or any(
        len(vpmu_by_id[i]) != 1 for i in expected_ids
    ):
        if 0 in vpmu_by_id:
            scr0 = vpmu_by_id[0][0]
            s0 = scr0["props"].get("size")
            r0 = scr0["props"].get("rect")
            base["size"] = _parse_size(s0[1]) if s0 else None
            base["rect"] = _parse_rect(r0[1]) if r0 else None
        return {**base, "reason": "missing_src"}

    ordered = [vpmu_by_id[i][0] for i in range(len(norm))]
    found_sizes = []
    for scr in ordered:
        size_entry = scr["props"].get("size")
        found_sizes.append(_parse_size(size_entry[1]) if size_entry else None)
    base["sizes"] = found_sizes
    if found_sizes:
        base["size"] = found_sizes[0]

    for found_sz, expected_sz in zip(found_sizes, norm):
        if found_sz != expected_sz:
            return {**base, "reason": "wrong_size"}

    canvas_w, canvas_h = layout_canvas(norm, panel)
    geo = _section_geometry(lines, sec_start, sec_end)
    if geo["width"] is not None and geo["height"] is not None:
        base["canvas"] = (geo["width"][1], geo["height"][1])
        if base["canvas"] != (canvas_w, canvas_h):
            return {**base, "reason": "wrong_canvas"}

    expected_rects = layout_rects(norm, panel)
    found_rects = []
    for scr in ordered:
        rect_entry = scr["props"].get("rect")
        if rect_entry is None:
            base["rects"] = found_rects
            if found_rects:
                base["rect"] = found_rects[0]
            return {**base, "reason": "missing_rect"}
        rect_val = _parse_rect(rect_entry[1])
        if rect_val is None:
            base["rects"] = found_rects
            if found_rects:
                base["rect"] = found_rects[0]
            return {**base, "reason": "bad_rect"}
        found_rects.append(rect_val)
    base["rects"] = found_rects
    if found_rects:
        base["rect"] = found_rects[0]

    for rect_val, exp_rect in zip(found_rects, expected_rects):
        rx, ry, rw, rh = rect_val
        if rx < 0 or ry < 0 or rx + rw > canvas_w or ry + rh > canvas_h:
            return {**base, "reason": "wrong_rect"}
        if rect_val != exp_rect:
            return {**base, "reason": "wrong_rect"}

    return {**base, "valid": True}


def merge_layout_nix_text(text: str, displays, panel=None) -> str:
    """Return ``text`` merged with the canonical VPMU ScoreView screens.

    Preserves all unrelated sections, comments, and non-VPMU visuals.
    If ``text`` is already valid for ``displays`` and ``panel``, returns
    ``text`` unchanged.
    """
    norm = _normalize_displays(displays)
    if not norm:
        return text
    if inspect_layout_text(text, norm, panel=panel)["valid"]:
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
        block = layout_block(norm, panel).replace("\n", newline)
        lines.append(block)
        return "".join(lines)

    sec_start, sec_end = bounds
    unit = _detect_indent_unit(plain_lines, sec_start, sec_end)

    v_idx, _v_ind, screens = _parse_screen_blocks(plain_lines, sec_start, sec_end)
    saved_item_indent = screens[0]["indent"] if screens else None
    saved_prop_indent = (
        screens[0]["prop_indent"] if screens and screens[0]["prop_indent"] else None
    )

    vpmu_screens = [
        scr
        for scr in screens
        if scr["props"].get("src")
        and _VPMU_DISPLAY_SRC_RE.match(scr["props"]["src"][1])
    ]
    if vpmu_screens:
        for scr in reversed(vpmu_screens):
            del_end = scr["end"]
            while del_end > scr["start"] + 1 and not plain_lines[del_end - 1].strip():
                del_end -= 1
            del lines[scr["start"]:del_end]
        plain_lines = [ln.rstrip("\r\n") for ln in lines]
        sec_start, sec_end = _find_scoreview_bounds(plain_lines)

    canvas_w, canvas_h = layout_canvas(norm, panel)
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
        sec_start, sec_end = _find_scoreview_bounds(plain_lines)

    v_idx, v_ind, screens = _parse_screen_blocks(plain_lines, sec_start, sec_end)

    if v_idx is not None:
        v_prefix = plain_lines[v_idx][:v_ind]
        if screens:
            item_indent = screens[0]["indent"]
            prop_indent = screens[0]["prop_indent"] or (item_indent + unit)
        else:
            item_indent = saved_item_indent or (v_prefix + unit)
            prop_indent = saved_prop_indent or (item_indent + unit)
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
        new_block = _layout_screen_lines(norm, item_indent, prop_indent, newline, panel)
        lines[insert_at:insert_at] = new_block
        return "".join(lines)

    insert_at = sec_end
    while insert_at > sec_start + 1 and not plain_lines[insert_at - 1].strip():
        insert_at -= 1
    if insert_at > 0 and not lines[insert_at - 1].endswith(("\n", "\r")):
        lines[insert_at - 1] = lines[insert_at - 1] + newline
    visuals_block = [
        f"{newline}",
        f"{unit}Visuals:{newline}",
        *_layout_screen_lines(norm, unit * 2, unit * 3, newline, panel),
    ]
    lines[insert_at:insert_at] = visuals_block
    return "".join(lines)


def inspect_layout(nix_path, displays, panel=None) -> dict:
    """Inspect a ``<table>.nix`` file on disk against ``displays``. Never raises."""
    nix_path = Path(nix_path)
    empty = {
        "valid": False,
        "has_scoreview": False,
        "has_vpmu_screen": False,
        "size": None,
        "rect": None,
        "canvas": None,
        "sizes": [],
        "rects": [],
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
    info = inspect_layout_text(text, displays, panel=panel)
    return {"exists": True, "path": str(nix_path), **info}


def ensure_layout_nix(vpx_path, displays, panel=None) -> dict:
    """Ensure ``<table>.nix`` beside ``vpx_path`` matches ``displays``.

    Creates the file when absent, merges cleanly (with a timestamped
    backup) when present and missing or wrong, and leaves valid files
    untouched. ``displays`` entries may be ``{"width", "height"}``
    dicts or ``(w, h)`` pairs; an empty layout returns ok with no action
    and never creates or touches a file. Never raises; returns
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
        norm = _normalize_displays(displays)
        if not norm:
            result.update({"ok": True, "changed": False, "action": "none"})
            return result

        if not nix_path.is_file():
            _write_atomic(nix_path, canonical_layout_nix(norm, panel))
            result.update({"ok": True, "changed": True, "action": "created"})
            logger.info(f"VPMU layout: created ScoreView layout {nix_path.name}")
            return result

        existing = nix_path.read_text(encoding="utf-8", errors="replace")
        if inspect_layout_text(existing, norm, panel=panel)["valid"]:
            result.update({"ok": True, "changed": False, "action": "ok"})
            return result

        merged = merge_layout_nix_text(existing, norm, panel=panel)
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
            f"VPMU layout: updated ScoreView layout {nix_path.name} "
            f"(backup saved as {backup.name})"
        )
        return result
    except Exception as e:
        logger.warning(f"VPMU layout: could not update {nix_path.name}: {e}")
        result["error"] = str(e)
        return result
