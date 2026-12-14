"""Stern Spike / VPMU service.

Recognizes the files a Stern Spike 2 table needs to run on the VPMU
plugin — built ROM sets and Stern SD-card images — checks whether a
table's script is wired for VPMU (or can be converted with one of the
vendored maps), places built sets into ``pinmame/roms``, and runs
conversions with the vendored vpmu-patcher (MIT, by stenou and
contributors — see backend/services/spike/NOTICE.md).

Safety rules:
- Building a ROM set from a Stern SD-card image is OUT OF SCOPE here:
  that is VPMU.app's job, because it verifies the image against its own
  CRC database. The vendored patcher's ``rom.py`` only parses sets that
  are already built. This service never fakes a build; it reports
  ``needs_build`` with a message telling the user to build the set in
  VPMU.app.
- Conversion never modifies the original table: the patcher writes a
  ``<Table> (VPMU).vpx`` copy beside it.
- ``place_set`` never overwrites an existing set in ``pinmame/roms``
  and never deletes its source on failure.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

logger = logging.getLogger(__name__)

SPIKE_DIR = Path(__file__).parent / "spike"
MAPS_DIR = SPIKE_DIR / "maps"

# Editions Stern puts at the end of an SD-image download name.
_EDITIONS = ("le", "pro", "premium", "prem", "se")

# A built VPMU set name: <word>_<digits>[h], e.g. swars_131h, dpool_116.
_SET_NAME_RE = re.compile(r"^[a-z0-9]+_\d+[a-z]?$")

_CGAME_RE = re.compile(r'^\s*(?:Const\s+)?cGameName\s*=\s*"([^"]*)"', re.I | re.M)
_LOAD_ALT_RE = re.compile(r"\bLoadVPMALT\b", re.I)
_SYSTEM_VBS_RE = re.compile(r"""["'](?:spike2|cgc)\.vbs["']""", re.I)


# ── Stern SD-image filenames ────────────────────────────────────────


def parse_stern_filename(name):
    """Parse a Stern SD-image download name.

    ``star_wars_le-1_31_0.Release.8G.sdcard.raw.zip`` (and the bare
    ``.raw`` / ``.zip`` forms) -> ``{"game": "star_wars",
    "edition": "le", "version": "1.31.0"}``. The edition is the last
    underscore word when it is a known Stern edition, else ``None``.
    Returns None for names that are not Stern SD images.
    """
    base = Path(str(name)).name.lower()
    if ".sdcard" not in base:
        return None
    stem = base
    if stem.endswith(".zip"):
        stem = stem[: -len(".zip")]
    if stem.endswith(".raw"):
        stem = stem[: -len(".raw")]
    if not stem.endswith(".sdcard"):
        return None
    stem = stem[: -len(".sdcard")]

    game_part, sep, rest = stem.partition("-")
    if not sep or not game_part or not rest:
        return None
    version_token = rest.split(".", 1)[0]
    if not re.fullmatch(r"\d+(?:_\d+)+", version_token):
        return None
    if not re.fullmatch(r"[a-z0-9]+(?:_[a-z0-9]+)*", game_part):
        return None

    words = game_part.split("_")
    edition = None
    if len(words) > 1 and words[-1] in _EDITIONS:
        edition = words[-1]
        words = words[:-1]
    return {
        "game": "_".join(words),
        "edition": edition,
        "version": version_token.replace("_", "."),
    }


# ── File classification ─────────────────────────────────────────────


def _set_zip_info(path: Path):
    """(game_id, version_text) if ``path`` is a built VPMU set zip.

    A set zip holds ``games/<game_id>/...`` and
    ``usr/local/spike/VERSION.txt``; a leading folder prefix on the
    entries is tolerated.
    """
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            game_id = None
            version_entry = None
            for entry in names:
                parts = [p for p in entry.split("/") if p]
                for i, part in enumerate(parts):
                    if part == "games" and i + 1 < len(parts) and game_id is None:
                        game_id = parts[i + 1]
                    if parts[i : i + 3] == ["usr", "local", "spike"] and (
                        i + 3 < len(parts) and parts[i + 3] == "VERSION.txt"
                    ):
                        version_entry = entry
            if game_id is None or version_entry is None:
                return None
            version_text = None
            try:
                raw = zf.read(version_entry)
                version_text = raw.decode("utf-8", "replace").strip() or None
            except Exception:
                version_text = None
            return game_id, version_text
    except (zipfile.BadZipFile, OSError):
        return None


def inspect_spike_file(path):
    """Classify one file as a Spike set, SD image, plain ROM zip, or other.

    Returns a dict with ``filename``, ``kind`` (``set_zip`` /
    ``sd_image`` / ``rom_zip`` / ``other``) and, per kind, the parsed
    details. Plain ROM zips always classify as ``rom_zip``, never Spike.
    """
    path = Path(path)
    info = {
        "filename": path.name,
        "kind": "other",
        "game_id": None,
        "version_text": None,
        "game": None,
        "edition": None,
        "version": None,
        "contains_raw": False,
    }
    stern = parse_stern_filename(path.name)

    if path.suffix.lower() == ".zip":
        if zipfile.is_zipfile(path):
            set_info = _set_zip_info(path)
            if set_info is not None:
                info["kind"] = "set_zip"
                info["game_id"], info["version_text"] = set_info
                return info
            if stern is not None:
                info["kind"] = "sd_image"
                info.update(stern)
                try:
                    with zipfile.ZipFile(path) as zf:
                        info["contains_raw"] = any(
                            n.lower().endswith(".raw") for n in zf.namelist()
                        )
                except (zipfile.BadZipFile, OSError):
                    pass
                return info
        # Any other zip (readable or not) is just a ROM zip.
        info["kind"] = "rom_zip"
        return info

    if stern is not None:
        info["kind"] = "sd_image"
        info.update(stern)
        return info
    return info


# ── Maps ────────────────────────────────────────────────────────────

_maps_cache = None


def load_maps():
    """Read the vendored maps: [{title, set, detect, output, file, ...}]."""
    global _maps_cache
    if _maps_cache is not None:
        return _maps_cache
    maps = []
    if MAPS_DIR.is_dir():
        for entry in sorted(MAPS_DIR.iterdir()):
            if not entry.name.endswith((".shadow.json", ".vpxmap.json")):
                continue
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                logger.warning(f"Spike: unreadable map {entry.name}: {e}")
                continue
            maps.append(
                {
                    "title": data.get("title", ""),
                    "set": (data.get("vpmu") or {}).get("set"),
                    "detect": data.get("detect", []),
                    "detect_not": data.get("detect_not", []),
                    "output": data.get("output"),
                    "preferred": bool(data.get("preferred")),
                    "file": entry.name,
                }
            )
    _maps_cache = maps
    return maps


def _map_by_title(title):
    for m in load_maps():
        if m["title"] == title:
            return m
    return None


def _matched_set_for_image(parsed):
    """The VPMU set an SD image builds, via the map titled <game>_<edition>."""
    if not parsed or not parsed.get("game"):
        return None
    title = parsed["game"]
    if parsed.get("edition"):
        title = f"{title}_{parsed['edition']}"
    m = _map_by_title(title)
    return m["set"] if m else None


def _match_map_local(script_text):
    """Map matching with the maps' detect words (the patcher's rule:
    every ``detect`` word present, no ``detect_not`` word present;
    ``preferred`` maps win, then file name order)."""
    low = script_text.lower()
    fits = []
    for m in load_maps():
        words = [w.lower() for w in m.get("detect") or []]
        if not words:
            continue
        if all(w in low for w in words) and not any(
            w.lower() in low for w in m.get("detect_not") or []
        ):
            fits.append(m)
    if not fits:
        return None
    fits.sort(key=lambda m: (not m["preferred"], m["file"]))
    return fits[0]


def _match_map(script_text):
    """The map for a script: the vendored patcher's find_map first,
    falling back to the same detect-word rule over load_maps()."""
    try:
        if str(SPIKE_DIR) not in sys.path:
            sys.path.insert(0, str(SPIKE_DIR))
        from vpmu_patcher import convert as _convert

        found = _convert.find_map(script_text)
        if found:
            by_file = {m["file"]: m for m in load_maps()}
            if Path(found).name in by_file:
                return by_file[Path(found).name]
    except Exception as e:
        logger.debug(f"Spike: vendored find_map unavailable: {e}")
    return _match_map_local(script_text)


# ── Script inspection ───────────────────────────────────────────────


def extract_script(vpx_path):
    """The table's script text, via the vendored vpmu_patcher.

    Mirrors the patcher's CLI: a ``<table>.vbs`` sidecar, when present,
    is the script VPX would run, so it wins over the embedded one.
    """
    if str(SPIKE_DIR) not in sys.path:
        sys.path.insert(0, str(SPIKE_DIR))
    from vpmu_patcher import table as vpmu_table

    vpx_path = Path(vpx_path)
    sidecar = vpx_path.with_suffix(".vbs")
    if sidecar.is_file():
        text, _encoding = vpmu_table.decode_script(sidecar.read_bytes())
        return text.lstrip("\ufeff")
    return vpmu_table.Table(str(vpx_path)).script


def check_wiring(script_text):
    """Classify a script: {wiring, c_game_name, map}.

    ``wiring`` is ``wired`` when the script already loads VPMU's way
    (LoadVPMALT, or spike2.vbs / cgc.vbs), ``convertible`` when a
    vendored map matches its detect words, else ``unsupported``.
    ``map`` is the matched map dict for convertible scripts, else None.
    """
    result = {"wiring": "unsupported", "c_game_name": None, "map": None}
    if not script_text:
        return result
    found = _CGAME_RE.search(script_text)
    if found:
        result["c_game_name"] = found.group(1)
    if _LOAD_ALT_RE.search(script_text) or _SYSTEM_VBS_RE.search(script_text):
        result["wiring"] = "wired"
        return result
    matched = _match_map(script_text)
    if matched is not None:
        result["wiring"] = "convertible"
        result["map"] = matched
    return result


# ── Table status ────────────────────────────────────────────────────


def _find_vpx(table_folder: Path):
    """The table's .vpx: the original (not a ``(VPMU)`` copy) if several."""
    vpx_files = sorted(
        f for f in table_folder.glob("*.vpx") if f.is_file()
    )
    if not vpx_files:
        return None
    for f in vpx_files:
        if "(vpmu)" not in f.stem.lower():
            return f
    return vpx_files[0]


def _scan_spike_files(table_folder: Path):
    """Spike-relevant files in the table root and pinmame/roms/."""
    rows = []
    for location, folder in (
        ("table", table_folder),
        ("pinmame/roms", table_folder / "pinmame" / "roms"),
    ):
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir()):
            if not entry.is_file() or entry.suffix.lower() not in (".zip", ".raw"):
                continue
            info = inspect_spike_file(entry)
            matched_set = None
            if info["kind"] == "sd_image":
                matched_set = _matched_set_for_image(info)
            elif info["kind"] == "set_zip":
                matched_set = info["game_id"]
            rows.append(
                {
                    "filename": entry.name,
                    "kind": info["kind"],
                    "game": info["game"] or info["game_id"],
                    "edition": info["edition"],
                    "version": info["version"] or info["version_text"],
                    "matched_set": matched_set,
                    "location": location,
                }
            )
    return rows


def table_spike_status(table_folder):
    """Full Spike/VPMU status for one table folder.

    Keys: ``relevant``, ``script`` ({c_game_name, wiring, map_title} or
    None), ``required_set``, ``set_status`` (``present`` /
    ``needs_build`` / ``missing`` / None when no set is required),
    ``message`` (user-facing, always set when something needs doing),
    and ``spike_files``.
    """
    table_folder = Path(table_folder)
    status = {
        "relevant": False,
        "table_folder": str(table_folder),
        "vpx_file": None,
        "script": None,
        "required_set": None,
        "set_status": None,
        "message": "",
        "spike_files": [],
    }
    if not table_folder.is_dir():
        status["message"] = "Table folder not found."
        return status

    status["spike_files"] = _scan_spike_files(table_folder)

    wiring = None
    matched_map = None
    vpx_path = _find_vpx(table_folder)
    if vpx_path is not None:
        status["vpx_file"] = vpx_path.name
        try:
            script_text = extract_script(vpx_path)
        except Exception as e:
            logger.warning(f"Spike: could not read script of {vpx_path}: {e}")
            script_text = None
        if script_text:
            check = check_wiring(script_text)
            wiring = check["wiring"]
            matched_map = check["map"]
            status["script"] = {
                "c_game_name": check["c_game_name"],
                "wiring": wiring,
                "map_title": matched_map["title"] if matched_map else None,
            }
            if wiring == "wired" and check["c_game_name"]:
                status["required_set"] = check["c_game_name"].lower()
            elif wiring == "convertible" and matched_map:
                status["required_set"] = matched_map["set"]

    spike_files = status["spike_files"]
    status["relevant"] = bool(
        wiring in ("wired", "convertible")
        or any(f["kind"] in ("set_zip", "sd_image") for f in spike_files)
    )

    required = status["required_set"]
    roms_dir = table_folder / "pinmame" / "roms"
    messages = []
    if required:
        present = roms_dir.is_dir() and any(
            f.name.lower() == f"{required}.zip" for f in roms_dir.glob("*.zip")
        )
        if present:
            status["set_status"] = "present"
            messages.append(f"{required}.zip is in pinmame/roms.")
        else:
            image_match = any(
                f["kind"] == "sd_image" and f["matched_set"] == required
                for f in spike_files
            )
            if image_match:
                status["set_status"] = "needs_build"
                messages.append(
                    f"The ROM set {required}.zip still needs to be built from "
                    "the Stern SD-card image in VPMU.app — VPX Manager cannot "
                    "build sets (VPMU.app verifies the image against its own "
                    "CRC database). Build it there, then place the set in "
                    "pinmame/roms."
                )
            else:
                status["set_status"] = "missing"
                messages.append(
                    f"The ROM set {required}.zip is not in pinmame/roms."
                )
    for f in spike_files:
        if f["kind"] == "sd_image" and f["matched_set"] is None:
            messages.append(
                f"The set name for {f['filename']} can't be confirmed from "
                "the known maps, so it can't be matched to a table "
                "automatically."
            )
    status["message"] = " ".join(messages)
    return status


# ── Placing a built set ─────────────────────────────────────────────


def _set_name_for_zip(path: Path, game_id):
    """The VPMU set name for a built set zip, or None.

    The zip's ``games/<id>`` is matched against the maps (by title or by
    set name) and used directly when it already looks like a set name;
    the file's own stem is the fallback when it looks like a set name.
    """
    if game_id:
        for m in load_maps():
            if game_id == m["title"] or game_id == m["set"]:
                return m["set"]
        if _SET_NAME_RE.match(game_id):
            return game_id
    stem = path.stem.lower()
    if _SET_NAME_RE.match(stem):
        return stem
    return None


def place_set(table_folder, filename):
    """Move a built set zip from the table folder into pinmame/roms.

    Returns a result dict. An existing target is never overwritten
    (``already_present`` is reported instead), and the source is only
    moved once the set name is known — never deleted on failure.
    """
    table_folder = Path(table_folder)
    result = {"success": False, "set": None, "filename": filename, "error": ""}

    # The file must live directly in the table folder.
    if Path(filename).name != filename:
        result["error"] = "Invalid filename."
        return result
    source = table_folder / filename
    if not source.is_file():
        result["error"] = "File not found in the table folder."
        return result

    info = inspect_spike_file(source)
    if info["kind"] != "set_zip":
        result["error"] = "That file is not a built VPMU ROM set."
        return result

    set_name = _set_name_for_zip(source, info["game_id"])
    if not set_name:
        result["error"] = (
            "Could not tell which ROM set this is; rename it to its set "
            "name (e.g. swars_131h.zip) and try again."
        )
        return result
    result["set"] = set_name

    roms_dir = table_folder / "pinmame" / "roms"
    dest = roms_dir / f"{set_name}.zip"
    if dest.exists():
        result["already_present"] = True
        result["error"] = f"{set_name}.zip is already in pinmame/roms."
        return result

    try:
        roms_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
    except Exception as e:
        result["error"] = f"Could not move the set: {e}"
        return result

    result["success"] = True
    result["filename"] = dest.name
    logger.info(f"Spike: placed set {set_name}.zip in {roms_dir}")
    return result


# ── Conversion ──────────────────────────────────────────────────────


def _run_patcher(vpx_path: Path) -> tuple:
    """Run the vendored vpmu-patcher on one table as a subprocess.

    Mirrors pac_service._run_converter: ``sys.executable`` runs the
    patcher's CLI entry (``python -m vpmu_patcher``) with
    ``backend/services/spike`` on PYTHONPATH so the package and its
    ``maps`` folder resolve. Returns (success, output_text, error).
    """
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        # Frozen builds dispatch through main.py's "--vpmu-patcher"
        # entry, mirroring pac2vni's "--pac2vni" dispatch: the app
        # binary re-invokes itself as the patcher CLI.
        cmd = [sys.executable, "--vpmu-patcher", str(vpx_path)]
    else:
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(SPIKE_DIR) + (
            os.pathsep + existing if existing else ""
        )
        cmd = [sys.executable, "-m", "vpmu_patcher", str(vpx_path)]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=600, env=env
        )
    except subprocess.TimeoutExpired:
        return False, "", "Converter timed out after 10 minutes."
    except Exception as e:
        return False, "", f"Could not run converter: {e}"

    output = (proc.stdout or "").strip()
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        lines = [ln for ln in detail.splitlines() if ln.strip()]
        msg = lines[-1] if lines else f"Converter exited with code {proc.returncode}."
        return False, output, msg
    return True, output, ""


def convert_table(table_folder):
    """Convert a table with the vendored patcher.

    Refuses unless the table is ``convertible`` and its required set is
    already in ``pinmame/roms``. The patcher writes a
    ``<Table> (VPMU).vpx`` copy; the original is never modified.
    Returns {success, output_file, message}.
    """
    table_folder = Path(table_folder)
    result = {"success": False, "output_file": None, "message": ""}

    vpx_path = _find_vpx(table_folder)
    if vpx_path is None:
        result["message"] = "No .vpx file found in the table folder."
        return result

    status = table_spike_status(table_folder)
    script_info = status.get("script") or {}
    wiring = script_info.get("wiring")
    if wiring != "convertible":
        if wiring == "wired":
            result["message"] = (
                "This table is already wired for VPMU; there is nothing "
                "to convert."
            )
        else:
            result["message"] = (
                "This table can't be converted: no VPMU map matches its "
                "script."
            )
        return result
    if status["set_status"] != "present":
        result["message"] = status["message"] or (
            "The required ROM set is not in pinmame/roms."
        )
        return result

    ok, output, error = _run_patcher(vpx_path)
    if not ok:
        result["message"] = error
        return result

    expected = vpx_path.with_name(f"{vpx_path.stem} (VPMU).vpx")
    if expected.exists():
        result["output_file"] = expected.name
    else:
        # Fall back to any other .vpx the patcher left beside the source.
        for f in sorted(table_folder.glob("*.vpx")):
            if f.name != vpx_path.name:
                result["output_file"] = f.name
                break
    if result["output_file"] is None:
        result["message"] = (
            "The patcher reported success but no converted table was "
            "found beside the original."
        )
        return result

    result["success"] = True
    result["message"] = f"Converted table written to {result['output_file']}."
    logger.info(f"Spike: converted {vpx_path.name} -> {result['output_file']}")
    return result
