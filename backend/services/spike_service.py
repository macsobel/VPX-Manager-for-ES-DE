"""Stern Spike / VPMU service.

Recognizes the files a Stern Spike table needs to run — for Spike 2,
the VPMU plugin (built ROM sets and Stern SD-card images); for
Spike 1, PinMAME's built-in emulation (flat built sets, SD-card
images and Stern ``.spk`` packages) — checks whether a table's script
is wired for its system (or, for Spike 2, can be converted with one
of the vendored maps), places built sets into ``pinmame/roms``, and
runs conversions with the vendored vpmu-patcher (MIT, by stenou and
contributors — see backend/services/spike/NOTICE.md). Spike 1 has no
plugin, no conversion and no .nix layout: its readiness is VPX 10.9
plus ``spike1.vbs``, checked separately so a Spike 1 table never
reports a VPMU problem. Spike 3 is refused plainly — PinMAME does
not emulate it.

Safety rules:
- Building a ROM set from a Stern SD-card image is done by the in-repo
  set builder (:mod:`backend.services.spike.set_builder`, a port of
  VPMU's builder): it identifies the image against the CRC database in
  ``sets_data`` and verifies every ROM file's CRC-32 as it writes the
  set. ``run_spike_pipeline`` drives it; a set is only ever built from
  an image that classifies as a match for the table's required set.
- Conversion never modifies the original table's bytes: the patcher
  writes its own copy, the original is stored as
  ``<Table> (Original).zip``, and the converted copy takes the plain
  table name (see convert_table / sync_conversion_state).
- ``place_set`` never overwrites an existing set in ``pinmame/roms``
  and never deletes its source on failure.
- An uploaded SD-card image is never filed into the library: it is
  processed from the upload's staging copy (``extra_files``), only
  the built set is kept, and the staged copy is cleared by the caller
  when processing ends, whatever the outcome.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from .spike import nix_layout, pkg, set_builder, spk

logger = logging.getLogger(__name__)

SPIKE_DIR = Path(__file__).parent / "spike"
MAPS_DIR = SPIKE_DIR / "maps"

# Editions Stern puts at the end of an SD-image download name.
_EDITIONS = ("le", "pro", "premium", "prem", "se")

# A built VPMU set name: <word>_<digits>[h], e.g. swars_131h, dpool_116.
_SET_NAME_RE = re.compile(r"^[a-z0-9]+_\d+[a-z]?$")

_CGAME_RE = re.compile(r'^\s*(?:Const\s+)?cGameName\s*=\s*"([^"]*)"', re.I | re.M)
_CONTROLLER_GAMENAME_RE = re.compile(r'\bController\.GameName\s*=\s*"([^"]+)"', re.I)
_LOAD_ALT_RE = re.compile(r"\bLoadVPMALT\b", re.I)
_VPMU_CONTROLLER_RE = re.compile(r"""CreateObject\s*\(\s*["']VPMU\.Controller["']\s*\)""", re.I)
_PINMAME_CONTROLLER_RE = re.compile(r"""CreateObject\s*\(\s*["']VPinMAME\.Controller["']\s*\)""", re.I)
_SYSTEM_VBS_RE = re.compile(r"""["'](?:spike2|cgc)\.vbs["']""", re.I)
_CGC_VBS_RE = re.compile(r"""["']cgc\.vbs["']""", re.I)

# Known Chicago Gaming Company (CGC) and Pedretti Gaming sets run by VPMU.
_CGC_SET_NAMES = frozenset({
    "afmr_100",
    "ccr_115",
    "ccr_117",
    "mmr_300",
    "mbr_103",
    "pulpf_102",
})
_PEDRETTI_SET_NAMES = frozenset({
    "fh2_11",
    "totanr_0992",
    "whirltc_070",
})
_SPIKE2_VBS_RE = re.compile(r"""["']spike2\.vbs["']""", re.I)
_SPIKE1_VBS_RE = re.compile(r"""["']spike1\.vbs["']""", re.I)
# A VBScript comment runs from ' to end of line. Stripping is naive
# (an apostrophe inside a string literal also truncates the line),
# which is acceptable for cGameName / loader detection and strictly
# better than matching commented-out assignments — Spike 1 scripts in
# the wild carry commented Pro/LE cGameName variants.
_VBS_COMMENT_RE = re.compile(r"'[^\n]*")
_SPIKE3_NAME_RE = re.compile(r"spike\s*3", re.I)


def _platform_key():
    """Current OS key matching sets_db playable dicts."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux"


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
    # Newer Stern SD downloads append a platform suffix after the version,
    # e.g. "godzilla_le-1_16_0_spike2.Release.8G.sdcard.raw.zip".
    version_token = re.sub(r"_spike\d+$", "", version_token)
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


_SPIKE1_NAME_RE = re.compile(
    r"^(?P<game>[a-z0-9]+(?:_[a-z0-9]+)*?)-(?P<version>\d+(?:_\d+)+)$")


def _pad_version(version):
    """Pad a dotted version to three parts ("1.17" -> "1.17.0")."""
    parts = version.split(".")
    while len(parts) < 3:
        parts.append("0")
    return ".".join(parts)


def _version_key(version):
    """A version as a tuple of ints padded to 3 parts, or None.

    Compares "1.01" and "1.1.0" as equal, which plain string compare
    (and zero-padding) does not."""
    if not version:
        return None
    try:
        parts = tuple(int(p) for p in str(version).split("."))
    except ValueError:
        return None
    return (parts + (0, 0, 0))[:3]


def parse_spike1_filename(name):
    """Parse a Spike 1 game-code download name.

    ``ghostbusters_le-1_17.iso`` / ``Ghostbusters_le-1_17_0.spk`` /
    ``GOT_LE-1_37_0.spk`` -> ``{"game": "ghostbusters", "edition":
    "le", "version": "1.17.0"}`` (the filename's two-part version is
    padded to the database's three parts). Returns None for names
    that are not Spike 1 downloads — including every ``.sdcard``
    name, which is Spike 2.
    """
    base = Path(str(name)).name.lower()
    if ".sdcard" in base:
        return None
    stem = base
    for suffix in (".zip", ".iso", ".spk", ".raw", ".img"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    for suffix in (".iso", ".spk"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    m = _SPIKE1_NAME_RE.match(stem)
    if not m:
        return None
    words = m.group("game").split("_")
    edition = None
    if len(words) > 1 and words[-1] in _EDITIONS:
        edition = words[-1]
        words = words[:-1]
    return {
        "game": "_".join(words),
        "edition": edition,
        "version": _pad_version(m.group("version").replace("_", ".")),
    }


# ── File classification ─────────────────────────────────────────────


def _set_zip_info(path: Path):
    """(game_id, version_text) if ``path`` is a built VPMU set zip.

    A real VPMU set zip holds the game folder's files at their
    relative paths (``game``, ``image.bin``, ``assets/...``), the
    root partition's files under ``root/...`` (including
    ``root/usr/local/spike/VERSION.txt``) and the kernel as
    ``boot/zImage``. The game folder's name is not recorded in the
    entry names, so for this layout game_id comes back None and the
    caller identifies the set by the zip's file name instead.

    Sets written by this app's own earlier builder put the game
    files under ``games/<game_id>/...``; that legacy layout is still
    recognised (and yields its game_id) so existing files keep
    classifying, but VPMU itself cannot use such a zip.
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
            if version_entry is None:
                return None
            if game_id is None:
                # The real VPMU layout: game files at the top level,
                # VERSION.txt under root/. Anything else that merely
                # contains a VERSION.txt is not a set.
                top_level = {n for n in names if "/" not in n}
                if version_entry != "root/usr/local/spike/VERSION.txt":
                    return None
                if not {"game", "image.bin"} <= top_level:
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


_JUNK_ZIP_BASENAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}


def _spike1_set_zip_info(path: Path):
    """Recognize a Spike 1 set zip from its central directory only.

    A Spike 1 set is a flat zip: the set's files under bare names, no
    directories. Recognition reads only ZipInfo records (name, size,
    stored CRC) — never payloads — so a ~1 GB set classifies without
    a CRC pass. Returns ``{"state", "set", "video_key"}`` or None:

    - ``directory_match`` — the zip directory's names, sizes and
      CRCs all match a database set. (Directory only: the file
      contents themselves were not read, so this is a match against
      the set definition, not a verification of the payloads.)
    - ``modified`` — names and sizes match a set but a CRC differs:
      a modified or mismatched set, shown but never trusted.
    - ``shape_only`` — no database match, but the flat shape with
      ``game`` + ``image.bin`` and no Spike 2 markers is a Spike 1
      set (e.g. a pre-built ``gbust_112.zip``); the set is then
      identified by the zip's file name.
    """
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError):
        return None
    entries = {}  # bare name -> ZipInfo
    for zi in infos:
        if zi.filename.endswith("/"):
            continue
        parts = [p for p in zi.filename.replace("\\", "/").split("/") if p]
        if parts and parts[0] == ".":
            parts = parts[1:]
        if not parts or parts[0] == "__MACOSX":
            continue
        if len(parts) != 1:
            return None  # nested layout: not a flat Spike 1 set
        bare = parts[0]
        if bare in _JUNK_ZIP_BASENAMES:
            continue
        if bare in entries:
            return None  # duplicate bare name: ambiguous
        entries[bare] = zi
    if not entries:
        return None
    names = set(entries)
    if "conagent" in names or "VERSION.txt" in names:
        return None  # Spike 2 markers
    for entry in set_builder.spike1_sets():
        want = {n: (s, c) for n, s, c in entry.get("files", [])}
        if set(want) != names:
            continue
        if all(entries[n].file_size == want[n][0]
               and entries[n].CRC == want[n][1] for n in want):
            return {"state": "directory_match", "set": entry["set"],
                    "video_key": bool(entry.get("video_key"))}
        if all(entries[n].file_size == want[n][0] for n in want):
            return {"state": "modified", "set": entry["set"],
                    "video_key": bool(entry.get("video_key"))}
    if "game" in names and "image.bin" in names:
        return {"state": "shape_only", "set": None, "video_key": False}
    return None


def _sniff_card_image(path):
    """Header sniff for a card image whose name says nothing.

    Returns ``("sd_image", None)`` for an MBR-partitioned raw image,
    ``("iso9660", detail)`` for a real ISO 9660 disc image, else None.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(0x8006)
    except OSError:
        return None
    if len(head) > 0x8005 and head[0x8001:0x8006] == b"CD001":
        return ("iso9660", (
            "This is an ISO 9660 disc image (a real .iso), not a Stern "
            "SD-card image — Stern's '.iso' downloads are raw card "
            "images, not disc images."))
    if len(head) >= 512 and head[510:512] == b"\x55\xaa":
        return ("sd_image", None)
    return None


def _is_squashfs_file(path):
    """True when ``path`` begins with a SquashFS magic header (Spike 2 .spk)."""
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"hsqs"
    except OSError:
        return False


def _folder_from_parsed(parsed):
    if not parsed:
        return ""
    folder = parsed.get("game") or ""
    if parsed.get("edition"):
        folder = f"{folder}_{parsed['edition']}"
    return folder


def _is_spike2_only_folder(folder):
    if not folder:
        return False
    low = folder.lower()
    rows = [
        r for r in _sets_db_index()
        if (r.get("folder") or "").lower() == low
    ]
    return bool(rows) and all(r.get("system") == "spike2" for r in rows)


def inspect_spike_file(path):
    """Classify one file as a Spike set, SD image, .spk package, plain
    ROM zip, or other.

    Returns a dict with ``filename``, ``kind`` (``set_zip`` /
    ``sd_image`` / ``spk`` / ``spike3`` / ``rom_zip`` / ``other``),
    ``system`` (``spike1`` / ``spike2`` / ``spike3`` / None — a hint
    from the name and layout; classification by folder + version is
    authoritative), and, per kind, the parsed details. For a Spike 1
    set zip, ``spike1`` holds the central-directory recognition (see
    :func:`_spike1_set_zip_info`). Plain ROM zips always classify as
    ``rom_zip``, never Spike.
    """
    path = Path(path)
    info = {
        "filename": path.name,
        "kind": "other",
        "system": None,
        "detail": None,
        "game_id": None,
        "version_text": None,
        "game": None,
        "edition": None,
        "version": None,
        "contains_raw": False,
        "spike1": None,
    }
    name_lower = path.name.lower()

    # Spike 3 downloads are refused by name, whatever the container.
    if _SPIKE3_NAME_RE.search(name_lower):
        info["kind"] = "spike3"
        info["system"] = "spike3"
        info["detail"] = (
            "a Spike 3 download — Spike 3 isn't supported, because "
            "PinMAME doesn't emulate Spike 3")
        return info

    if path.suffix.lower() == ".7z":
        from backend.services import vpmu_setup
        if vpmu_setup.find_vpmu_cli() is not None:
            info["kind"] = "vpmu_package"
            info["detail"] = "a .7z game-code archive (processed via VPMU --build)"
            return info
        info["detail"] = (
            "This is a .7z archive. Install VPMU (Tools -> VPMU) to build "
            "from .7z archives directly, or extract it and use the image inside.")
        return info

    if path.suffix.lower() == ".code":
        info["kind"] = "vpmu_package"
        info["system"] = "pedretti"
        info["detail"] = "a Pedretti Gaming .code package (processed via VPMU --build)"
        return info

    if path.suffix.lower() == ".pkg":
        info["kind"] = "vpmu_package"
        info["system"] = None
        info["detail"] = "a Spooky / American Pinball .pkg game software package"
        return info

    if path.suffix.lower() == ".ed":
        info["kind"] = "vpmu_package"
        info["system"] = "spooky"
        info["detail"] = "a Spooky .ed game software package"
        return info

    if path.suffix.lower() == ".scooby":
        info["kind"] = "vpmu_package"
        info["system"] = "spooky"
        info["detail"] = "a Spooky .scooby game software package"
        return info

    if path.suffix.lower() == ".beetlejuice":
        info["kind"] = "vpmu_package"
        info["system"] = "spooky"
        info["detail"] = "a Spooky .beetlejuice game software package"
        return info

    if path.suffix.lower() == ".looney":
        info["kind"] = "vpmu_package"
        info["system"] = "spooky"
        info["detail"] = "a Spooky .looney game software package (processed via VPMU --build)"
        return info

    if path.suffix.lower() == ".fun":
        info["kind"] = "vpmu_package"
        info["system"] = "barrels_of_fun"
        info["detail"] = "a Barrels of Fun .fun game software package (processed via VPMU --build)"
        return info

    if path.suffix.lower() == ".iso":
        lower_iso = path.name.lower()
        pb_sets = getattr(set_builder._load_db(None), "PB_SETS", None) or []
        if any((e.get("image") or "").lower() == lower_iso for e in pb_sets):
            info["kind"] = "vpmu_package"
            info["system"] = "pinball_brothers"
            info["detail"] = "a Pinball Brothers .iso restore image (processed via VPMU --build)"
            return info

    if path.suffix.lower() == ".img":
        info["kind"] = "vpmu_package"
        info["detail"] = "a raw disk image (processed via VPMU --build)"
        return info

    if path.suffix.lower() == ".spk":
        parsed = parse_spike1_filename(path.name)
        if spk.is_spk(path):
            info["kind"] = "spk"
            info["system"] = "spike1"
            if parsed is not None:
                info.update(parsed)
            return info
        if _is_squashfs_file(path) or _is_spike2_only_folder(
                _folder_from_parsed(parsed)):
            info["kind"] = "spk"
            info["system"] = "spike2"
            if parsed is not None:
                info.update(parsed)
            info["detail"] = (
                "This .spk file is a Stern Spike 2 USB update package, "
                "which can't build a Spike 2 ROM set — use the full "
                "SD-card image (.sdcard.raw.zip) instead.")
            return info
        info["detail"] = (
            "This .spk file has no SPKS package header — it may be "
            "corrupt, or not a Stern game-code package.")
        return info

    stern = parse_stern_filename(path.name)
    spike1_name = parse_spike1_filename(path.name)

    if path.suffix.lower() == ".zip":
        if zipfile.is_zipfile(path):
            set_info = _set_zip_info(path)
            if set_info is not None:
                info["kind"] = "set_zip"
                info["system"] = "spike2"
                info["game_id"], info["version_text"] = set_info
                return info
            s1_info = _spike1_set_zip_info(path)
            if s1_info is not None:
                info["kind"] = "set_zip"
                info["system"] = "spike1"
                info["spike1"] = s1_info
                return info
            spk_entry, is_split_spk = spk.zip_spk_entry(path)
            if spk_entry is not None or name_lower.endswith(".spk.zip"):
                parsed = spike1_name
                if parsed is None and spk_entry is not None:
                    entry_name = Path(spk_entry.filename).name
                    entry_name = re.sub(
                        r"\.spk\.\d+(?:\.\d+)*$", ".spk",
                        entry_name, flags=re.IGNORECASE)
                    parsed = parse_spike1_filename(entry_name)
                if not is_split_spk and spk.is_spk(path):
                    info["kind"] = "spk"
                    info["system"] = "spike1"
                    if parsed is not None:
                        info.update(parsed)
                    return info
                info["kind"] = "spk"
                if parsed is not None:
                    info.update(parsed)
                if is_split_spk or _is_spike2_only_folder(
                        _folder_from_parsed(parsed)):
                    info["system"] = "spike2"
                    info["detail"] = (
                        "This .spk.zip is a Stern Spike 2 USB update "
                        "package, which can't build a Spike 2 ROM set — "
                        "use the full SD-card image (.sdcard.raw.zip) "
                        "instead.")
                else:
                    info["detail"] = (
                        "This .spk.zip has no SPKS package header — it "
                        "may be a Spike 2 USB update or not a valid "
                        "Spike 1 .spk package.")
                return info
            if stern is not None:
                info["kind"] = "sd_image"
                info["system"] = "spike2"
                info.update(stern)
                try:
                    with zipfile.ZipFile(path) as zf:
                        info["contains_raw"] = any(
                            n.lower().endswith(".raw") for n in zf.namelist()
                        )
                except (zipfile.BadZipFile, OSError):
                    pass
                return info
            if spike1_name is not None:
                info["kind"] = "sd_image"
                info["system"] = "spike1"
                info.update(spike1_name)
                try:
                    with zipfile.ZipFile(path) as zf:
                        info["contains_raw"] = any(
                            n.lower().endswith((".raw", ".iso"))
                            for n in zf.namelist()
                        )
                except (zipfile.BadZipFile, OSError):
                    pass
                return info
            # A renamed download: a zip holding a single card image.
            try:
                with zipfile.ZipFile(path) as zf:
                    entries = [i for i in zf.infolist() if not i.is_dir()]
            except (zipfile.BadZipFile, OSError):
                entries = []
            if len(entries) == 1 and entries[0].filename.lower().endswith(
                    (".raw", ".iso", ".img")):
                info["kind"] = "sd_image"
                info["contains_raw"] = entries[0].filename.lower().endswith(
                    ".raw")
                info["detail"] = (
                    "This zip holds a raw SD-card image, but its game "
                    "and version can't be told from the file name.")
                return info
            # A plain P-ROC update zip (such as Dutch Pinball's TBL-v1.15.zip).
            try:
                from backend.services.spike import family_builder
                proc_ident = family_builder.identify_proc_package(path)
                if proc_ident.get("matched_set"):
                    matched_entry = set_builder.set_entry(proc_ident["matched_set"])
                    info["kind"] = "vpmu_package"
                    info["system"] = (
                        matched_entry.get("family") if matched_entry else "spooky"
                    )
                    info["detail"] = "a VPMU P-ROC game software update zip"
                    return info
            except Exception:
                pass
        # Any other zip (readable or not) is just a ROM zip.
        info["kind"] = "rom_zip"
        return info

    if stern is not None:
        info["kind"] = "sd_image"
        info["system"] = "spike2"
        info.update(stern)
        return info
    if spike1_name is not None:
        info["kind"] = "sd_image"
        info["system"] = "spike1"
        info.update(spike1_name)
        return info
    # Header sniffing: an MBR signature means a raw card image even
    # under a meaningless name; CD001 means a real disc image, which
    # is never a Stern card image.
    sniff = _sniff_card_image(path)
    if sniff is not None:
        sniff_kind, sniff_detail = sniff
        if sniff_kind == "sd_image":
            info["kind"] = "sd_image"
            info["detail"] = (
                "This looks like a raw SD-card image, but its game "
                "and version can't be told from the file name.")
            return info
        info["detail"] = sniff_detail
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
    """The VPMU set an SD image builds, via sets_db then the patcher maps."""
    if not parsed or not parsed.get("game"):
        return None
    title = parsed["game"]
    if parsed.get("edition"):
        title = f"{title}_{parsed['edition']}"
    version = parsed.get("version")
    if version:
        exact = _set_for_folder_version(_sets_db_index(), title, version)
        if exact is not None:
            return exact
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
        # pyrefly: ignore[missing-import]
        from vpmu_patcher import convert as _convert

        _convert.map_folder = lambda: str(MAPS_DIR)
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
    # pyrefly: ignore[missing-import]
    from vpmu_patcher import table as vpmu_table

    vpx_path = Path(vpx_path)
    sidecar = vpx_path.with_suffix(".vbs")
    if sidecar.is_file():
        text, _encoding = vpmu_table.decode_script(sidecar.read_bytes())
        return text.lstrip("\ufeff")
    return vpmu_table.Table(str(vpx_path)).script


def _strip_vbs_comments(text):
    """Remove VBScript ``'`` comments (see _VBS_COMMENT_RE)."""
    return _VBS_COMMENT_RE.sub("", text)


def _system_for_set(set_name):
    """``spike1`` / ``spike2`` / ``cgc`` / ``pedretti`` / None for a set name."""
    if not set_name:
        return None
    name = str(set_name).lower()
    if name in set_builder.spike1_set_names():
        return "spike1"
    if name in _CGC_SET_NAMES:
        return "cgc"
    if name in _PEDRETTI_SET_NAMES:
        return "pedretti"
    entry = set_builder.set_entry(name)
    if entry is not None and entry.get("family"):
        return entry["family"]
    for row in _sets_db_index():
        if row.get("set") == name:
            return row.get("system")
    return None


def check_wiring(script_text):
    """Classify a script: {wiring, c_game_name, map, system}.

    Returns {"wiring", "c_game_name", "map", "system"}. ``wiring`` is
    "spike1" for a Spike 1 table (PinMAME), "wired" when the table
    already runs VPMU's way (a spike2.vbs or cgc.vbs load, or making
    VPMU.Controller directly; LoadVPMALT alone is not proof, since
    original tables use it with PinMAME's controller), "pinmame" when
    the table makes PinMAME's controller instead (an original table,
    never reclassified as a VPMU one), "convertible" when a vendored
    map matches an as-yet-unconverted Spike table, and "unsupported"
    otherwise, including a script that makes both controllers, whose
    wiring cannot be told from the script alone. ``map`` is the
    matched vendored map (or None); ``system`` is the required set's
    system, the loaded system script's, or None. Comments are stripped
    before the cGameName and loader matching, so a commented-out
    ``cGameName`` (Spike 1 scripts often carry Pro/LE variants that
    way) never wins over the live one; map matching still sees the raw
    text, because the maps' detect words legitimately live in header
    comments.
    """
    result = {"wiring": "unsupported", "c_game_name": None, "map": None,
              "system": None}
    if not script_text:
        return result
    code = _strip_vbs_comments(script_text)
    found = _CGAME_RE.search(code)
    if found:
        result["c_game_name"] = found.group(1)
    elif _VPMU_CONTROLLER_RE.search(code):
        found_gn = _CONTROLLER_GAMENAME_RE.search(code)
        if found_gn:
            result["c_game_name"] = found_gn.group(1)
    cg = (result["c_game_name"] or "").lower()
    if _SPIKE1_VBS_RE.search(code) or cg in set_builder.spike1_set_names():
        result["wiring"] = "spike1"
        result["system"] = "spike1"
        return result
    has_vpmu_controller = bool(_VPMU_CONTROLLER_RE.search(code))
    has_pinmame_controller = bool(_PINMAME_CONTROLLER_RE.search(code))
    if has_vpmu_controller and has_pinmame_controller:
        # Makes both controllers: which one runs depends on the
        # script's control flow, so leave the wiring unsupported
        # (unknown) rather than guessing a family.
        return result
    if _SYSTEM_VBS_RE.search(code) or has_vpmu_controller:
        result["wiring"] = "wired"
        result["system"] = _system_for_set(cg) or (
            "cgc" if _CGC_VBS_RE.search(code)
            else ("spike2" if _SPIKE2_VBS_RE.search(code) else None)
        )
        return result
    matched = _match_map(script_text)
    if matched is not None:
        result["wiring"] = "convertible"
        result["map"] = matched
        result["system"] = _system_for_set(matched.get("set"))
    elif has_pinmame_controller:
        # Wired to PinMAME's controller: an original table, not a
        # VPMU one. It needs no VPMU set and makes no system claim.
        result["wiring"] = "pinmame"
    return result


def _required_set_from_check(check):
    """The set a checked script needs, or None.

    A wired or Spike 1 script needs the set named by its own
    ``cGameName``; a convertible script needs its matched map's set.
    Anything else needs no set.
    """
    if check["wiring"] in ("wired", "spike1") and check["c_game_name"]:
        return check["c_game_name"].lower()
    if check["wiring"] == "convertible" and check["map"]:
        return check["map"]["set"]
    return None


def expected_for_script(script_text):
    """The set + expected SD image for a script, or None.

    None for a normal table (not wired for VPMU and not convertible).
    For a wired or convertible script: ``{"set", "folder", "version",
    "image_display"}`` from the set database; when the required set is
    not in the database the folder/version/image fields are None.
    """
    if not script_text:
        return None
    check = check_wiring(script_text)
    required = _required_set_from_check(check)
    if not required:
        return None
    system = check.get("system") or _system_for_set(required)
    entry = set_builder.set_entry(required)
    if entry is not None:
        key_required = bool(entry.get("key_required", False))
        family = entry.get("family")
        input_kind = entry.get("input_kind")
        playable_here = (
            (entry.get("playable") or {}).get(_platform_key()) is not False
        )
    else:
        key_required = False
        family = None
        input_kind = None
        playable_here = True
    expected = set_builder.expected_image(required)
    if expected is None:
        return {
            "set": required,
            "system": system,
            "folder": None,
            "version": None,
            "image_display": None,
            "key_required": key_required,
            "family": family,
            "input_kind": input_kind,
            "playable_here": playable_here,
        }
    return {
        "set": required,
        "system": system,
        **expected,
        "key_required": key_required,
        "family": family,
        "input_kind": input_kind,
        "playable_here": playable_here,
    }


# ── Game-code classification ────────────────────────────────────────


def _sets_db_index():
    """The known sets as [{"set", "folder", "version"}] (set_builder)."""
    return set_builder.sets_index()


def _scoreview_priority_info():
    """ScoreView renderer-priority check via vpmu_setup, or None."""
    try:
        from backend.services import vpmu_setup

        env = vpmu_setup._resolve({})
        ini_path = vpmu_setup._find_ini(env["user_dir"], env["app"])
        return vpmu_setup.check_scoreview_priority(ini_path)
    except Exception:
        return None


def _nix_panel_size():
    """The DMD panel's (width, height) for .nix centering, or None."""
    try:
        from backend.services import vpmu_setup

        return vpmu_setup.scoreview_panel_size()
    except Exception:
        return None


def _is_spike2_table(required_set, wiring, script_text=None):
    """True when a table is a Stern Spike 2 table (uses the 1360x768 LCD).

    The set check is filtered to Spike 2 rows: the index also carries
    Spike 1 sets, which must never make a table "Spike 2" (that would
    pull in the .nix layout, ScoreView and VPMU readiness)."""
    if wiring == "convertible":
        return True
    if wiring == "spike1":
        return False
    if required_set:
        spike2_sets = {row["set"] for row in _sets_db_index()
                       if row.get("system") == "spike2"}
        if str(required_set).lower() in spike2_sets:
            return True
    if script_text and _SPIKE2_VBS_RE.search(script_text):
        return True
    return False


def _is_spike1_table(required_set, wiring, script_text=None):
    """True when a table is a Stern Spike 1 table (PinMAME emulation)."""
    if wiring == "spike1":
        return True
    if required_set and str(required_set).lower() in \
            set_builder.spike1_set_names():
        return True
    return False


def check_spike1_readiness(**overrides):
    """Spike 1 (PinMAME) readiness for the user's VPX install.

    Spike 1 needs no plugin: VPX 10.9 or newer (PinMAME's Spike 1
    support and ``spike1.vbs`` ship with 10.9) and the ``spike1.vbs``
    script present. Returns None when no VPX install can be located
    at all, so callers skip the stage instead of alarming the user;
    otherwise ``{"ready", "vpx_version", "vpx_version_ok",
    "script_present", "missing", "message"}``. Kept separate from
    the VPMU readiness on purpose: a Spike 1-only user must never see
    a "VPMU not installed" problem.
    """
    try:
        from backend.services import vpmu_setup

        env = vpmu_setup._resolve(overrides)
    except Exception as e:
        logger.debug(f"Spike: spike1 readiness unavailable: {e}")
        return None
    user_dir, app = env["user_dir"], env["app"]
    if not user_dir and not app:
        return None
    version = vpmu_setup.vpx_version(user_dir, app)
    v_ok = False
    if version:
        m = re.match(r"\s*(\d+(?:\.\d+)*)", str(version))
        if m:
            parts = tuple(int(p) for p in m.group(1).split("."))
            v_ok = (parts + (0, 0, 0))[:3] >= (10, 9, 0)
    loc = vpmu_setup.script_locations("spike1.vbs", user_dir, app)
    script_present = bool(loc and Path(loc).is_file())
    missing = []
    if not v_ok:
        missing.append("vpx_version")
    if not script_present:
        missing.append("script:spike1.vbs")
    message = ""
    if missing:
        parts = []
        if "vpx_version" in missing:
            parts.append(
                "Spike 1 tables need Visual Pinball X 10.9 or newer "
                "(PinMAME's Spike 1 support ships with 10.9)")
        if "script:spike1.vbs" in missing:
            parts.append(
                "the spike1.vbs script is missing from the VPX "
                "scripts folder")
        message = "Spike 1 is not ready yet: " + "; ".join(parts) + "."
    return {
        "ready": not missing,
        "vpx_version": version,
        "vpx_version_ok": v_ok,
        "script_present": script_present,
        "missing": missing,
        "message": message,
    }


def _sets_db_info():
    """Set-database version/source in use (db_update.current_db_info).

    Lazily imported like vpmu_setup below, and never raises: status
    display must survive a broken update module.
    """
    try:
        from backend.services.spike import db_update

        return db_update.current_db_info()
    except Exception as e:
        logger.warning(f"Spike: sets-db info unavailable: {e}")
        return {"db_version": None, "source": "bundled"}


def _set_for_folder_version(index, folder, version):
    """The set for a (folder, version), or None.

    Folder compare is case-insensitive (Spike 1 database folders are
    mixed-case — ``WN``, ``GOT_LE`` — while download names and VERSION
    strings are not) and versions compare numerically (``1.01`` ==
    ``1.1.0``)."""
    if not folder or not version:
        return None
    want_key = _version_key(version)
    for row in index:
        if (row.get("folder") or "").lower() != folder.lower():
            continue
        if row.get("version") == version or \
                _version_key(row.get("version")) == want_key:
            return row["set"]
    return None


def _classify_spk(path, info, index, required_set):
    """Classify a .spk (or .spk.zip) package: identify by content,
    explain plainly when it's a Spike 2 USB update or the version can't
    be built."""
    folder = info.get("game") or ""
    if info.get("edition"):
        folder = f"{folder}_{info['edition']}"
    required_is_spike2 = bool(
        required_set and _system_for_set(required_set) == "spike2"
    )
    folder_rows = [
        row for row in index
        if folder and (row.get("folder") or "").lower() == folder.lower()
    ]
    is_spike2_spk = (
        info.get("system") == "spike2"
        or (folder_rows and all(r.get("system") == "spike2" for r in folder_rows))
    )
    if is_spike2_spk or (required_is_spike2 and not spk.is_spk(path)):
        expected = (
            set_builder.expected_image(required_set)
            if required_is_spike2 else None
        )
        img_hint = (
            f" ({expected['image_display']})"
            if expected and expected.get("image_display")
            else " (.sdcard.raw.zip)"
        )
        return {
            "state": "incompatible",
            "set": None,
            "detail": (
                f"{path.name} is a Stern .spk USB update package, which "
                "can't build a Spike 2 ROM set — use the full SD-card "
                f"image{img_hint} instead."
            ),
        }
    if not spk.is_spk(path):
        return {
            "state": "unrecognized",
            "set": None,
            "detail": info.get("detail") or (
                f"{path.name} has no SPKS package header — it may be "
                "a Spike 2 USB update or corrupt."
            ),
        }
    try:
        ident = set_builder.identify_source(path)
    except Exception:
        ident = None
    if ident and ident.get("delta_update"):
        return {
            "state": "unrecognized",
            "set": None,
            "detail": (
                f"{path.name} is an update-only (delta) .spk package: "
                "it has no image.bin, so it can't make a complete ROM "
                "set on its own."),
        }
    matched = ident.get("matched_set") if ident else None
    if matched:
        if required_set and matched == required_set:
            return {
                "state": "match",
                "set": matched,
                "detail": f"{path.name} is the game code for {matched}.",
            }
        return {
            "state": "incompatible",
            "set": matched,
            "detail": f"{path.name} is the game code for {matched}.",
        }
    # Content didn't identify it; fall back to the file name.
    folder = info.get("game") or ""
    if info.get("edition"):
        folder = f"{folder}_{info['edition']}"
    version = info.get("version")
    exact = _set_for_folder_version(index, folder, version) if version else None
    if exact is not None:
        if exact in set_builder.PINMAME_SPIKE1_EXTRA:
            return {
                "state": "incompatible",
                "set": exact,
                "detail": (
                    f"PinMAME supports {exact}, but this builder's "
                    "database doesn't carry its file list yet, so the "
                    "set can't be built."),
            }
        return {
            "state": "unrecognized",
            "set": None,
            "detail": (
                f"{path.name} is named for {exact}, but its contents "
                "don't match that set."),
        }
    if folder and any((row.get("folder") or "").lower() == folder.lower()
                      for row in index):
        return {
            "state": "incompatible",
            "set": None,
            "detail": (
                f"{path.name} is a recognized game ({folder}), but "
                f"version {version} isn't a set this builder knows — "
                "it may be a version PinMAME doesn't support, or one "
                "the builder database hasn't caught up with yet."),
        }
    return {
        "state": "unrecognized",
        "set": None,
        "detail": f"{path.name} could not be matched to a known game.",
    }


def _classify_spike1_set_zip(path, info, required_set, known_sets):
    """Classify a Spike 1 set zip by its central-directory recognition.

    A directory match wins over the file name; a modified set is
    never trusted; a shape-only (structurally Spike 1) zip is
    identified by its file-name stem, which keeps pre-built sets
    placeable."""
    rec = info.get("spike1") or {}
    stem = path.stem.lower()
    state = rec.get("state")
    rec_set = rec.get("set")
    if state == "directory_match" and rec_set:
        # Say what was actually checked: the zip directory's names,
        # sizes and CRCs against the set definition — the file
        # contents were not read.
        detail = (
            f"{path.name} matches the {rec_set} set definition "
            "(file names, sizes and CRCs from the zip directory; "
            "the file contents were not read)."
        )
        if required_set and rec_set == required_set:
            return {
                "state": "match",
                "set": rec_set,
                "detail": detail,
            }
        return {
            "state": "incompatible",
            "set": rec_set,
            "detail": detail,
        }
    if state == "modified" and rec_set:
        return {
            "state": "unrecognized",
            "set": None,
            "detail": (
                f"{path.name} has the right file names and sizes for "
                f"the {rec_set} set, but some contents differ "
                "(modified or mismatched Spike 1 set), so it can't "
                "be trusted."),
        }
    if stem in known_sets and stem in set_builder.spike1_set_names():
        if required_set and stem == required_set:
            return {
                "state": "match",
                "set": stem,
                "detail": f"{path.name} is the {stem} set.",
            }
        return {
            "state": "incompatible",
            "set": stem,
            "detail": f"{path.name} is the {stem} set.",
        }
    return {
        "state": "unrecognized",
        "set": None,
        "detail": (
            f"{path.name} looks like a Spike 1 set (a flat game + "
            "image.bin zip) but could not be matched to a known set."),
    }


def classify_game_code_file(path, required_set):
    """Classify one file against a table's required set.

    Returns {"state", "set", "detail"} where ``state`` is:

    - ``match`` — this file is (or builds) exactly ``required_set``;
      a set zip whose *contents* are the required game counts even
      when its file name is wrong (the pipeline renames it).
    - ``incompatible`` — recognized game code, but not the set this
      table needs (another game, or another version of the game).
    - ``unrecognized`` — looks like Stern game code but cannot be
      matched to any known set.
    - ``not_game_code`` — a plain ROM zip or other file.

    ``required_set`` may be None (the table is not wired/convertible,
    so it has no set requirement). Choice for that case: a file that is
    exactly a known set is reported ``incompatible`` — it is real game
    code, but there is no requirement it could ever satisfy on this
    table — and anything else game-code-shaped is ``unrecognized``.
    """
    path = Path(path)
    info = inspect_spike_file(path)
    kind = info["kind"]

    if kind == "spike3":
        return {
            "state": "incompatible",
            "set": None,
            "detail": f"{path.name} is {info['detail']}.",
        }

    if kind in ("rom_zip", "other"):
        return {
            "state": "not_game_code",
            "set": None,
            "detail": info.get("detail") or "Not Stern game code.",
        }

    index = _sets_db_index()
    known_sets = {row["set"] for row in index}

    if kind == "vpmu_package":
        try:
            ident = set_builder.identify_source(path)
        except Exception:
            ident = None
        matched = ident.get("matched_set") if ident else None
        if required_set and matched == required_set:
            return {
                "state": "match",
                "set": required_set,
                "detail": "This is the game software for the set this table needs.",
            }
        if matched and matched != required_set:
            return {
                "state": "incompatible",
                "set": matched,
                "detail": "This package is for a different set than this table needs.",
            }
        if required_set:
            suffix = path.suffix.lower()
            suffix_to_kind = {
                ".pkg": "pkg",
                ".ed": "ed",
                ".scooby": "scooby",
                ".beetlejuice": "beetlejuice",
                ".looney": "looney",
                ".fun": "fun",
                ".iso": "iso",
                ".code": "code_package",
                ".img": "card_image",
                ".zip": "zip",
            }
            fits = suffix == ".7z"
            if not fits and suffix in suffix_to_kind:
                entry = set_builder.set_entry(required_set)
                if (
                    entry is not None
                    and entry.get("input_kind") == suffix_to_kind[suffix]
                ):
                    fits = True
            if fits:
                return {
                    "state": "match",
                    "set": required_set,
                    "detail": (
                        "This file will be checked against the set this "
                        "table needs when the set is built."
                    ),
                }
            return {
                "state": "unrecognized",
                "set": None,
                "detail": (
                    f"{path.name} could not be matched to the {required_set} "
                    "set this table needs."
                ),
            }
        return {
            "state": "unrecognized",
            "set": None,
            "detail": (
                f"{path.name} is a VPMU game package, but this table does "
                "not declare a VPMU set."
            ),
        }

    if kind == "spk":
        return _classify_spk(path, info, index, required_set)

    if kind == "set_zip" and info.get("system") == "spike1":
        return _classify_spike1_set_zip(path, info, required_set, known_sets)

    if kind == "set_zip":
        stem = path.stem.lower()
        if required_set and stem == required_set:
            return {
                "state": "match",
                "set": required_set,
                "detail": f"{path.name} is the {required_set} set.",
            }
        if stem in known_sets:
            return {
                "state": "incompatible",
                "set": stem,
                "detail": f"{path.name} is the {stem} set.",
            }
        contents = _set_zip_info(path)
        if contents is not None:
            folder, version_text = contents
            parsed_version = None
            if version_text:
                m = re.search(r"\d+(?:\.\d+)+", version_text)
                if m:
                    parsed_version = m.group(0)
            if required_set:
                expected = set_builder.expected_image(required_set)
                if expected is not None and expected["folder"] == folder:
                    exp_version = expected.get("version")
                    if (
                        parsed_version is None
                        or exp_version is None
                        or parsed_version == exp_version
                    ):
                        return {
                            "state": "match",
                            "set": required_set,
                            "detail": (
                                f"{path.name} contains the {folder} game code "
                                f"for {required_set}; only its name is wrong."
                            ),
                        }
            folder_sets = [r for r in index if r["folder"] == folder]
            if folder_sets:
                contents_set = (
                    _set_for_folder_version(index, folder, parsed_version)
                    if parsed_version
                    else None
                )
                return {
                    "state": "incompatible",
                    "set": contents_set,
                    "detail": (
                        f"{path.name} contains game code for {folder}"
                        + (f" ({parsed_version})" if parsed_version else "")
                        + ", not the set this table needs."
                    ),
                }
        return {
            "state": "unrecognized",
            "set": None,
            "detail": f"{path.name} could not be matched to a known set.",
        }

    # sd_image: identify by the (folder, version) parsed from its name.
    folder = info["game"] or ""
    if info["edition"]:
        folder = f"{folder}_{info['edition']}"
    version = info["version"]
    exact = _set_for_folder_version(index, folder, version)
    if exact is not None:
        if required_set and exact == required_set:
            return {
                "state": "match",
                "set": exact,
                "detail": f"{path.name} is the image for {exact}.",
            }
        return {
            "state": "incompatible",
            "set": exact,
            "detail": f"{path.name} is the image for {exact}.",
        }
    folder_rows = [row for row in index
                   if (row.get("folder") or "").lower() == folder.lower()
                   and folder]
    if folder_rows:
        if any(row.get("system") == "spike1" for row in folder_rows):
            detail = (
                f"{path.name} is a recognized game ({folder}), but "
                f"version {version} isn't a set this builder knows — "
                "it may be a version PinMAME doesn't support, or one "
                "the builder database hasn't caught up with yet."
            )
        else:
            detail = (
                f"{path.name} is a recognized game ({folder}), but "
                f"version {version} is not one this table is known to "
                "work with."
            )
        return {
            "state": "incompatible",
            "set": None,
            "detail": detail,
        }
    return {
        "state": "unrecognized",
        "set": None,
        "detail": f"{path.name} could not be matched to a known game.",
    }


# ── Table status ────────────────────────────────────────────────────


def _find_vpx(table_folder: Path):
    """The table's primary .vpx.

    The plain-stem file is the table: before conversion it is the
    original, after conversion it is the converted table (the original
    is stored away as ``<stem> (Original).zip`` and is not a .vpx at
    all). A legacy `` (VPMU)``-suffixed file — the converted name from
    an earlier design — is the fallback when no plain file exists.
    """
    vpx_files = sorted(f for f in table_folder.glob("*.vpx") if f.is_file())
    if not vpx_files:
        return None
    for f in vpx_files:
        stem = f.stem.lower()
        if "(vpmu)" not in stem and "(original)" not in stem:
            return f
    for f in vpx_files:
        if "(vpmu)" in f.stem.lower():
            return f
    return vpx_files[0]


ORIGINAL_ZIP_SUFFIX = " (Original).zip"


def _stored_original(table_folder: Path):
    """The stored-original zip in a table folder, or None.

    After a conversion, the original table is kept as
    ``<stem> (Original).zip`` (holding the original .vpx under its
    plain name). A .zip is not a table file for ES-DE, VPX's built-in
    frontend, or this manager's scanner, so the stored original never
    shows up as a second table anywhere.
    """
    matches = sorted(
        f
        for f in table_folder.glob(f"*{ORIGINAL_ZIP_SUFFIX}")
        if f.is_file()
    )
    return matches[0] if matches else None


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
            if not entry.is_file() or entry.suffix.lower() not in (
                    ".zip", ".raw", ".iso", ".spk", ".pkg", ".ed", ".scooby",
                    ".beetlejuice", ".looney", ".fun", ".code"):
                continue
            info = inspect_spike_file(entry)
            matched_set = None
            if info["kind"] == "sd_image" or (
                    info["kind"] == "spk" and info.get("system") != "spike2"):
                matched_set = _matched_set_for_image(info)
            elif info["kind"] == "set_zip":
                matched_set = info["game_id"] or (
                    info.get("spike1") or {}).get("set")
            rows.append(
                {
                    "filename": entry.name,
                    "kind": info["kind"],
                    "system": info.get("system"),
                    "game": info["game"] or info["game_id"] or matched_set,
                    "edition": info["edition"],
                    "version": info["version"] or info["version_text"],
                    "matched_set": matched_set,
                    "location": location,
                }
            )
    return rows


def _video_key_file_state(roms_dir, set_name):
    """State of <set_name>.txt in roms_dir: 'ok', 'invalid', or 'missing'."""
    path = Path(roms_dir) / f"{set_name}.txt"
    if not path.is_file():
        return "missing"
    try:
        with open(path, "rb") as f:
            raw = f.read(512)
    except OSError:
        return "invalid"
    text = raw.decode("latin-1").replace("\r", " ").replace("\n", " ")
    return "ok" if pkg.video_key_digits(text) else "invalid"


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
        "expected": None,
        "game_code": [],
        # The full known-set index, so the edit-files UI can classify a
        # dropped game-code file as match / incompatible / unrecognized
        # the same way the upload page does.
        "spike_index": set_builder.sets_index(),
        # Which set database is in use (version date + bundled /
        # downloaded), for status display.
        "sets_db": _sets_db_info(),
        # Conversion state: whether this folder's plain .vpx is a
        # converted table, and the stored original's filename when
        # one is kept. Filled in at the end of table_spike_status.
        "conversion": {"converted": False, "stored_original": None},
        # Stern Spike 2 ScoreView layout (.nix) and renderer-priority
        # status (only populated for Spike 2 tables).
        "is_spike2": False,
        "nix": None,
        "scoreview_priority": None,
        # The table's system: "spike1" / "spike2" / None. Spike 1
        # tables also get "spike1_readiness" (VPX >= 10.9 + spike1.vbs;
        # None when no VPX install can be located) and "video_key"
        # (True when the required set needs its <set>.txt key file
        # beside the zip).
        "system": None,
        "spike1_readiness": None,
        "video_key": False,
        # State of the required set's <set>.txt key file
        # ("ok" / "invalid" / "missing") for video_key sets.
        "video_key_file": None,
        "set_info": None,
    }
    if not table_folder.is_dir():
        status["message"] = "Table folder not found."
        return status

    status["spike_files"] = _scan_spike_files(table_folder)

    wiring = None
    matched_map = None
    script_text = None
    system = None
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
            system = check.get("system")
            status["script"] = {
                "c_game_name": check["c_game_name"],
                "wiring": wiring,
                "map_title": matched_map["title"] if matched_map else None,
            }
            status["required_set"] = _required_set_from_check(check)

    spike_files = status["spike_files"]
    if system is None and status["required_set"]:
        system = _system_for_set(status["required_set"])
    if system is None and any(
            f.get("system") == "spike1" for f in spike_files):
        system = "spike1"
    status["system"] = system
    status["relevant"] = bool(
        wiring in ("wired", "convertible", "spike1")
        or any(f["kind"] in ("set_zip", "sd_image", "spk", "spike3", "vpmu_package")
               for f in spike_files)
    )

    required = status["required_set"]
    roms_dir = table_folder / "pinmame" / "roms"
    messages = []
    if required:
        present = roms_dir.is_dir() and any(
            f.name.lower() == f"{required}.zip" for f in roms_dir.glob("*.zip")
        )
        if system == "spike1":
            for entry in set_builder.spike1_sets():
                if entry.get("set") == required:
                    status["video_key"] = bool(entry.get("video_key"))
                    break
            if status["video_key"]:
                status["video_key_file"] = _video_key_file_state(
                    roms_dir, required
                )
        if present:
            invalid = False
            if system == "spike1":
                rec = _spike1_set_zip_info(roms_dir / f"{required}.zip")
                invalid = bool(rec and rec.get("state") == "modified")
            if invalid:
                status["set_status"] = "invalid"
                messages.append(
                    f"{required}.zip is in pinmame/roms, but its "
                    "contents don't match the known set (modified or "
                    "mismatched Spike 1 set), so it can't be trusted."
                )
            else:
                status["set_status"] = "present"
                messages.append(f"{required}.zip is in pinmame/roms.")
                if status["video_key"]:
                    if status["video_key_file"] == "missing":
                        messages.append(
                            f"This set also needs its video key file: "
                            f"{required}.txt goes beside {required}.zip in "
                            "pinmame/roms.")
                    elif status["video_key_file"] == "invalid":
                        messages.append(
                            f"The {required}.txt in pinmame/roms holds no "
                            "video key, so the game's LCD videos will not "
                            "play until that file holds the key (32 hex "
                            "digits).")
        else:
            image_match = any(
                (f["kind"] == "sd_image"
                 or (f["kind"] == "spk" and f.get("system") != "spike2"))
                and f["matched_set"] == required
                for f in spike_files
            )
            if image_match:
                status["set_status"] = "needs_build"
                if system == "spike1":
                    messages.append(
                        f"The set {required}.zip still needs to be built "
                        "from the Spike 1 game code in this folder."
                    )
                else:
                    messages.append(
                        f"The set {required}.zip still needs to be built from "
                        "the Stern SD-card image in this folder."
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

    if required:
        status["expected"] = set_builder.expected_image(required)
        entry = set_builder.set_entry(required)
        if entry is not None:
            playable = entry.get("playable") or {}
            status["set_info"] = {
                "set": entry["set"],
                "family": entry.get("family"),
                "key_required": bool(entry.get("key_required", False)),
                "input_kind": entry.get("input_kind"),
                "playable_here": playable.get(_platform_key()) is not False,
            }
    for f in spike_files:
        if f["kind"] not in ("set_zip", "sd_image", "spk", "spike3", "vpmu_package"):
            continue
        base = table_folder if f["location"] == "table" else roms_dir
        classified = classify_game_code_file(base / f["filename"], required)
        status["game_code"].append({"file": f["filename"], **classified})
    if system == "spike1":
        status["spike1_readiness"] = check_spike1_readiness()
        readiness1 = status["spike1_readiness"]
        if readiness1 is not None and not readiness1.get("ready"):
            status["message"] = " ".join(
                part for part in (status["message"],
                                  readiness1.get("message") or "") if part)
    status["conversion"] = conversion_state(table_folder)
    if vpx_path is not None and _is_spike2_table(required, wiring, script_text):
        status["is_spike2"] = True
        status["nix"] = nix_layout.inspect_nix(
            vpx_path.with_suffix(".nix"), panel=_nix_panel_size()
        )
        status["scoreview_priority"] = _scoreview_priority_info()
    elif vpx_path is not None and required:
        layout_entry = set_builder.set_entry(required)
        layout = (layout_entry or {}).get("display_layout") or []
        if layout:
            status["nix"] = nix_layout.inspect_layout(
                vpx_path.with_suffix(".nix"), layout, panel=_nix_panel_size()
            )
    return status


# ── Placing a built set ─────────────────────────────────────────────


def _set_name_for_zip(path: Path, game_id, version_text=None, expected_set=None):
    """The VPMU set name for a built set zip, or None.

    Matches against ``expected_set`` (when compatible), the full sets
    database (by folder + version), the vendored maps (by title or set
    name), a ``game_id`` that already looks like a set name, and
    finally the file's own stem when it looks like a set name.
    """
    parsed_version = None
    if version_text:
        m = re.search(r"\d+(?:\.\d+)+", version_text)
        if m:
            parsed_version = m.group(0)
    if expected_set and game_id:
        expected = set_builder.expected_image(expected_set)
        if expected is not None and expected["folder"] == game_id:
            exp_version = expected.get("version")
            if (
                parsed_version is None
                or exp_version is None
                or parsed_version == exp_version
            ):
                return expected_set
    if game_id:
        if parsed_version:
            exact = _set_for_folder_version(_sets_db_index(), game_id, parsed_version)
            if exact is not None:
                return exact
        for m in load_maps():
            if game_id == m["title"] or game_id == m["set"]:
                return m["set"]
        if _SET_NAME_RE.match(game_id):
            return game_id
    stem = path.stem.lower()
    if _SET_NAME_RE.match(stem):
        return stem
    return None


def place_set(table_folder, filename, expected_set=None):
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
        result["error"] = "That file is not a built ROM set."
        return result

    set_name = None
    if info.get("system") == "spike1":
        rec = info.get("spike1") or {}
        if rec.get("state") == "modified":
            result["error"] = (
                "That zip has the right file names and sizes for the "
                f"{rec.get('set')} set, but some contents differ "
                "(modified or mismatched Spike 1 set), so it can't "
                "be trusted.")
            return result
        set_name = rec.get("set")
        if not set_name:
            stem = source.stem.lower()
            if _SET_NAME_RE.match(stem) and \
                    stem in set_builder.spike1_set_names():
                set_name = stem
    if not set_name:
        set_name = _set_name_for_zip(
            source,
            info["game_id"],
            version_text=info.get("version_text"),
            expected_set=expected_set,
        )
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
        repo_root = str(Path(__file__).resolve().parents[2])
        paths = [repo_root, str(SPIKE_DIR)]
        if existing:
            paths.append(existing)
        env["PYTHONPATH"] = os.pathsep.join(paths)
        cmd = [
            sys.executable,
            "-m",
            "backend.services.spike.run_patcher_cli",
            str(vpx_path),
        ]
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
        if "No module named 'pythoncom'" in detail or "No module named 'win32com'" in detail:
            return (
                False,
                output,
                "In-place .vpx conversion via vpmu-patcher currently requires Windows "
                "(pywin32) to rewrite compound .vpx files; pre-wired VPMU tables and "
                "ROM set building work natively on macOS/Linux.",
            )
        lines = [ln for ln in detail.splitlines() if ln.strip()]
        msg = lines[-1] if lines else f"Converter exited with code {proc.returncode}."
        return False, output, msg
    return True, output, ""


def convert_table(table_folder):
    """Convert a table with the vendored patcher.

    Refuses unless the table is ``convertible`` and its required set is
    already in ``pinmame/roms``. The patcher writes its converted copy
    under a temporary name; this function then stores the original as
    ``<Table> (Original).zip`` (the original .vpx inside, under its
    plain name, plus its .vbs sidecar when it has one) and renames the
    converted copy onto the plain ``<Table>.vpx`` name, so the table's
    existing companions (.directb2s, .ini, .info, medias) keep serving
    it and every frontend shows exactly one table. The stored original
    is the re-conversion source and is restored automatically if the
    converted file is removed (see sync_conversion_state).
    Returns {success, output_file, message}.
    """
    table_folder = Path(table_folder)
    result = {"success": False, "output_file": None, "message": ""}

    vpx_path = _find_vpx(table_folder)
    if vpx_path is None:
        result["message"] = "No .vpx file found in the table folder."
        return result
    if _stored_original(table_folder) is not None:
        result["message"] = (
            "This table already has a stored original; it has already "
            "been converted."
        )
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

    existing_vpx = {f.name for f in table_folder.glob("*.vpx") if f.is_file()}
    ok, output, error = _run_patcher(vpx_path)
    if not ok:
        result["message"] = error
        return result

    expected = vpx_path.with_name(f"{vpx_path.stem} (VPMU).vpx")
    converted_path = None
    if expected.exists():
        converted_path = expected
    else:
        # Fall back only to a newly created .vpx the patcher wrote.
        for f in sorted(table_folder.glob("*.vpx")):
            if f.name not in existing_vpx:
                converted_path = f
                break
    if converted_path is None:
        result["message"] = (
            "The patcher reported success but no converted table was "
            "found beside the original."
        )
        return result

    stored = _store_original(vpx_path)
    if stored is None:
        result["message"] = (
            "Could not store the original table; conversion was not "
            "applied."
        )
        try:
            converted_path.unlink()
        except OSError:
            pass
        return result

    try:
        converted_path.replace(vpx_path)
    except OSError as e:
        # Roll back: remove the unplaced converted copy and restore the
        # original from its stored zip.
        try:
            converted_path.unlink()
        except OSError:
            pass
        _restore_original(table_folder)
        result["message"] = f"Could not install the converted table: {e}"
        return result

    # Align patcher-generated sidecars with the plain table stem: move
    # the .nix file onto the plain stem and drop duplicate (VPMU)
    # copies of companions the plain stem already owns.
    if converted_path.stem != vpx_path.stem:
        patcher_nix = converted_path.with_suffix(".nix")
        if patcher_nix.is_file():
            try:
                patcher_nix.replace(vpx_path.with_suffix(".nix"))
            except OSError as e:
                logger.warning(f"Spike: could not rename {patcher_nix.name}: {e}")
        for ext in (".directb2s", ".ini", ".pov"):
            dup = converted_path.with_suffix(ext)
            if dup.is_file():
                plain_comp = vpx_path.with_suffix(ext)
                try:
                    if plain_comp.exists():
                        dup.unlink()
                    else:
                        dup.replace(plain_comp)
                except OSError as e:
                    logger.warning(f"Spike: could not clean up {dup.name}: {e}")

    result["success"] = True
    result["output_file"] = vpx_path.name
    result["message"] = (
        f"Converted table installed as {vpx_path.name}; the original "
        f"is stored as {stored.name}."
    )
    logger.info(
        f"Spike: converted {vpx_path.name} (original stored as {stored.name})"
    )
    return result


# ── Conversion state: the stored original ──────────────────────────
#
# A converted table keeps the plain <Table>.vpx name (the converted
# file), so ES-DE, VPX's built-in frontend, and this manager each see
# exactly one table, and the companions keyed to the plain stem keep
# serving it. The original is stored as ``<Table> (Original).zip`` in
# the same folder — not a table file for any frontend or scanner, so
# no hidden flags are needed. The zip holds the original .vpx under
# its plain name (plus its .vbs sidecar, when it has one), so a
# restore is a straight extract. If the converted file is removed,
# sync_conversion_state restores the original from the zip (verified
# against the zip's CRCs) and removes the zip.


def _store_original(vpx_path: Path):
    """Zip the original table (and its .vbs sidecar) for storage.

    Writes to a temp file beside the table, verifies it, atomically
    renames it onto ``<stem> (Original).zip``, then removes the loose
    original files. Returns the zip path, or None on failure (loose
    files left untouched in that case).
    """
    stored = vpx_path.with_name(f"{vpx_path.stem}{ORIGINAL_ZIP_SUFFIX}")
    sidecar = vpx_path.with_suffix(".vbs")
    has_sidecar = sidecar.is_file()
    tmp_zip = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(vpx_path.parent),
            prefix=f".{vpx_path.stem}.",
            suffix=".orig.zip.tmp",
        )
        os.close(fd)
        tmp_zip = Path(tmp_name)
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_STORED) as zf:
            zf.write(vpx_path, arcname=vpx_path.name)
            if has_sidecar:
                zf.write(sidecar, arcname=sidecar.name)
        with zipfile.ZipFile(tmp_zip) as zf:
            if zf.testzip() is not None:
                raise zipfile.BadZipFile("stored original failed CRC check")
            names = set(zf.namelist())
        if vpx_path.name not in names or (
            has_sidecar and sidecar.name not in names
        ):
            raise zipfile.BadZipFile("stored original is missing entries")
        os.replace(tmp_zip, stored)
        tmp_zip = None
    except (OSError, zipfile.BadZipFile) as e:
        logger.warning(f"Spike: could not store original {vpx_path.name}: {e}")
        if tmp_zip is not None:
            try:
                tmp_zip.unlink()
            except OSError:
                pass
        return None
    try:
        vpx_path.unlink()
        if has_sidecar:
            sidecar.unlink()
    except OSError as e:
        logger.warning(
            f"Spike: stored {stored.name} but could not remove the "
            f"loose original {vpx_path.name}: {e}"
        )
    return stored


def _restore_original(table_folder: Path):
    """Restore the stored original onto its plain name.

    Extracts the .vpx (and .vbs sidecar) from ``<stem> (Original).zip``
    after verifying every entry's CRC, via temp files + atomic replace,
    then removes the zip. Returns True on success; on any failure the
    zip is left in place, no partial files are left behind, and False
    is returned.
    """
    stored = _stored_original(table_folder)
    if stored is None:
        return False
    stem = stored.name[: -len(ORIGINAL_ZIP_SUFFIX)]
    vpx_name = f"{stem}.vpx"
    staged_files = []  # [(tmp_path, target_path)]
    try:
        with zipfile.ZipFile(stored) as zf:
            bad = zf.testzip()
            if bad is not None:
                logger.warning(
                    f"Spike: stored original {stored.name} is corrupt "
                    f"(CRC mismatch in {bad}); not restoring"
                )
                return False
            names = set(zf.namelist())
            if vpx_name not in names:
                logger.warning(
                    f"Spike: stored original {stored.name} does not "
                    f"contain {vpx_name}; not restoring"
                )
                return False
            for entry in (vpx_name, f"{stem}.vbs"):
                if entry in names:
                    target = table_folder / entry
                    fd, tmp_name = tempfile.mkstemp(
                        dir=str(table_folder),
                        prefix=f".{entry}.",
                        suffix=".restore.tmp",
                    )
                    tmp_path = Path(tmp_name)
                    staged_files.append((tmp_path, target))
                    with zf.open(entry) as src, os.fdopen(fd, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        for tmp_path, target in staged_files:
            os.replace(tmp_path, target)
        staged_files.clear()
    except (OSError, zipfile.BadZipFile) as e:
        logger.warning(f"Spike: could not restore {stored.name}: {e}")
        for tmp_path, _target in staged_files:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        return False
    try:
        stored.unlink()
    except OSError:
        pass
    logger.info(f"Spike: restored original table from {stored.name}")
    return True


def supersede_conversion(table_folder):
    """Drop the stored original because a new upload superseded it.

    Called when the user uploads a replacement table file for a table
    that was previously converted: the new upload becomes the table of
    record, so the previous stored original (the old version's
    original) must not linger as a third version or a stale pairing.
    The caller replaces the plain .vpx itself and re-runs the
    pipeline, which converts the new upload fresh and stores ITS
    original. Returns True when a stored original was removed.
    """
    table_folder = Path(table_folder)
    stored = _stored_original(table_folder)
    if stored is None:
        return False
    try:
        stored.unlink()
        logger.info(
            f"Spike: removed stored original {stored.name} "
            "(superseded by a new table upload)"
        )
        return True
    except OSError as e:
        logger.warning(f"Spike: could not remove {stored.name}: {e}")
        return False


def conversion_state(table_folder):
    """Read-only conversion state for one table folder.

    Returns {"converted", "stored_original"}: ``converted`` is True
    when a stored original exists (the plain .vpx is then the
    converted table), or when only a legacy `` (VPMU)``-suffixed
    converted file is present. Never raises.
    """
    state = {"converted": False, "stored_original": None}
    try:
        table_folder = Path(table_folder)
        stored = _stored_original(table_folder)
        if stored is not None:
            state["converted"] = True
            state["stored_original"] = stored.name
            return state
        for f in table_folder.glob("*.vpx"):
            if "(vpmu)" in f.stem.lower():
                state["converted"] = True
                break
    except Exception as e:
        logger.debug(f"Spike: conversion state check failed: {e}")
    return state


def sync_conversion_state(table_folder):
    """Reconcile a folder's conversion state; returns the state.

    - Legacy layout (plain original + `` (VPMU)`` converted copy, no
      stored zip): normalized — the original is stored as a zip and
      the converted copy takes the plain name.
    - Stored original present but the plain .vpx gone (the converted
      copy was removed): the original is restored from the zip.
    Never raises.
    """
    table_folder = Path(table_folder)
    try:
        stored = _stored_original(table_folder)
        vpx_files = [f for f in table_folder.glob("*.vpx") if f.is_file()]
        plain = [f for f in vpx_files if "(vpmu)" not in f.stem.lower()]
        legacy = [f for f in vpx_files if "(vpmu)" in f.stem.lower()]
        if stored is None and plain and legacy:
            original = plain[0]
            converted = legacy[0]
            if _store_original(original) is not None:
                try:
                    converted.replace(original)
                    logger.info(
                        f"Spike: normalized legacy conversion in "
                        f"{table_folder.name}: converted table now "
                        f"{original.name}, original stored as zip"
                    )
                except OSError as e:
                    logger.warning(
                        f"Spike: could not rename legacy converted "
                        f"table {converted.name}: {e}"
                    )
                    _restore_original(table_folder)
        elif stored is not None and not vpx_files:
            _restore_original(table_folder)
    except Exception as e:
        logger.debug(f"Spike: conversion state sync failed: {e}")
    return conversion_state(table_folder)


# ── Pipeline ────────────────────────────────────────────────────────


def _check_readiness():
    """VPMU setup readiness via the vpmu_setup service, or None.

    Imported lazily: vpmu_setup imports this module, so a top-level
    import would be circular. If the module is absent (or errors), the
    pipeline degrades gracefully and treats readiness as satisfied.
    """
    try:
        from backend.services import vpmu_setup

        return vpmu_setup.check_readiness(repair=True)
    except Exception as e:
        logger.debug(f"Spike: readiness check unavailable: {e}")
        return None


def _detect_cabinet_assets_zip(table_folder, entry, package_path=None):
    """Auto-detect a single cabinet /game zip in table_folder for sets
    whose database entry has cabinet_assets=True.

    Looks for top-level .zip files in table_folder other than the set's
    own update package (derived from entry['package'], plus package_path
    itself when supplied). Returns the single candidate Path if exactly
    one exists, else None (zero or 2+ candidates leave it unset).
    """
    if not entry or not entry.get("cabinet_assets"):
        return None
    table_folder = Path(table_folder)
    if not table_folder.is_dir():
        return None
    own_pkg_name = (entry.get("package") or "").lower()
    own_path_resolved = None
    if package_path is not None:
        try:
            own_path_resolved = Path(package_path).resolve()
        except OSError:
            own_path_resolved = Path(package_path)
    candidates = []
    for child in sorted(table_folder.iterdir()):
        if not child.is_file() or child.suffix.lower() != ".zip":
            continue
        if own_pkg_name and child.name.lower() == own_pkg_name:
            continue
        if own_path_resolved is not None:
            try:
                if child.resolve() == own_path_resolved:
                    continue
            except OSError:
                if child == own_path_resolved:
                    continue
        candidates.append(child)
    if len(candidates) == 1:
        return candidates[0]
    return None


def _ensure_set_placed(
    table_folder,
    status,
    classified,
    key=None,
    parts_consent=False,
    fetcher=None,
    cabinet_assets_path=None,
):
    """Get the required set into pinmame/roms from matching game code.

    ``classified`` rows are classify_game_code_file results plus
    ``file``/``kind``/``location``/``path``. Returns (steps, error,
    build_info): error is None when the set is present afterwards (or
    was already), else a plain-language message; build_info carries
    parts_needed and parts_info from any family build. Cases, in order:
    already present; a matching set zip already in pinmame/roms under a
    wrong name (renamed, never overwriting); a matching set zip in the
    table root (place_set); a matching SD image or package
    (set_builder.build_set).
    """
    steps = []
    build_info = {"parts_needed": None, "parts_info": []}
    required = status["required_set"]
    if not required:
        return steps, None, build_info
    if status["set_status"] == "present":
        steps.append(f"{required}.zip is already in pinmame/roms.")
        return steps, None, build_info

    roms_dir = table_folder / "pinmame" / "roms"
    matches = [c for c in classified if c["state"] == "match"]

    for c in matches:
        if c["kind"] == "set_zip" and c["location"] == "pinmame/roms":
            target = roms_dir / f"{required}.zip"
            if target.exists():
                steps.append(f"{required}.zip is already in pinmame/roms.")
                return steps, None, build_info
            try:
                roms_dir.mkdir(parents=True, exist_ok=True)
                c["path"].rename(target)
            except OSError as e:
                return (
                    steps,
                    f"Could not rename {c['file']} to {required}.zip: {e}",
                    build_info,
                )
            steps.append(f"Renamed {c['file']} to {required}.zip in pinmame/roms.")
            return steps, None, build_info

    for c in matches:
        if c["kind"] == "set_zip" and c["location"] == "table":
            placed = place_set(table_folder, c["file"], expected_set=required)
            if placed["success"] or placed.get("already_present"):
                steps.append(f"Placed {required}.zip in pinmame/roms.")
                return steps, None, build_info
            return steps, placed["error"] or "Could not place the set.", build_info

    for c in matches:
        if c["kind"] in ("sd_image", "spk", "vpmu_package"):
            entry = set_builder.set_entry(required)
            effective_cabinet = (
                cabinet_assets_path
                if cabinet_assets_path is not None
                else _detect_cabinet_assets_zip(
                    table_folder, entry, package_path=c["path"]
                )
            )
            if c["kind"] == "vpmu_package" or _system_for_set(required) in ("cgc", "pedretti"):
                suffix = Path(c["path"]).suffix.lower()
                if c["kind"] == "vpmu_package" and suffix in (".pkg", ".ed", ".scooby", ".beetlejuice", ".code", ".zip"):
                    built = set_builder.build_set(
                        c["path"],
                        out_dir=roms_dir,
                        expected_set=required,
                        key=key,
                        parts_consent=parts_consent,
                        fetcher=fetcher,
                        cabinet_assets_path=effective_cabinet,
                    )
                    build_info = {
                        "parts_needed": built.get("parts_needed"),
                        "parts_info": list(built.get("parts_info") or []),
                    }
                    if built["success"] or built.get("already_present"):
                        steps.append(
                            f"Built {required}.zip from {c['file']}."
                        )
                        return steps, None, build_info
                    if built.get("parts_needed"):
                        err = built.get("error") or (
                            f"Additional parts are required to build {required}."
                        )
                        return steps, err, build_info
                    if entry is not None and (
                        entry.get("key_required") or entry.get("cabinet_assets")
                    ):
                        # The CLI route cannot supply the key or cabinet
                        # assets zip this set needs, so its error would
                        # only mask the build's own guidance.
                        return steps, built["error"] or (
                            f"Could not build the {required} set from {c['file']}."
                        ), build_info
                from backend.services import vpmu_setup
                cli_res = vpmu_setup.build_rom_set_with_vpmu_cli(c["path"], roms_dir)
                if cli_res["success"]:
                    steps.append(
                        f"Built {required}.zip from {c['file']} using VPMU."
                    )
                    return steps, None, build_info
                return steps, cli_res["error"] or (
                    f"Could not build the {required} set from {c['file']} using VPMU."
                ), build_info
            built = set_builder.build_set(
                c["path"],
                out_dir=roms_dir,
                expected_set=required,
                key=key,
                parts_consent=parts_consent,
                fetcher=fetcher,
                cabinet_assets_path=effective_cabinet,
            )
            build_info = {
                "parts_needed": built.get("parts_needed"),
                "parts_info": list(built.get("parts_info") or []),
            }
            if built["success"] or built.get("already_present"):
                steps.append(
                    f"Built {required}.zip from {c['file']}."
                )
                return steps, None, build_info
            if built.get("parts_needed"):
                err = built.get("error") or (
                    f"Additional parts are required to build {required}."
                )
                return steps, err, build_info
            # Fall back to the VPMU CLI if installed and set_builder could not handle it.
            from backend.services import vpmu_setup
            if vpmu_setup.find_vpmu_cli() is not None:
                cli_res = vpmu_setup.build_rom_set_with_vpmu_cli(c["path"], roms_dir)
                if cli_res["success"]:
                    steps.append(
                        f"Built {required}.zip from {c['file']} using VPMU."
                    )
                    return steps, None, build_info
            return steps, built["error"] or (
                f"Could not build the {required} set from {c['file']}."
            ), build_info

    return steps, None, build_info


def _run_spike1_pipeline(table_folder, status, result, staged_files):
    """The Spike 1 pipeline: place/build the required set from the
    folder's (or staging's) game code, then report the video key and
    the Spike 1 readiness. No VPMU readiness gate, no conversion, no
    .nix — PinMAME emulates Spike 1 itself."""
    steps = result["steps"]
    stages = result["stages"]
    required = status["required_set"]
    roms_dir = table_folder / "pinmame" / "roms"

    classified = []
    for row in status["spike_files"]:
        if row["kind"] not in ("set_zip", "sd_image", "spk", "spike3"):
            continue
        base = (
            table_folder
            if row["location"] == "table"
            else table_folder / "pinmame" / "roms"
        )
        entry = classify_game_code_file(base / row["filename"], required)
        entry.update(
            {
                "file": row["filename"],
                "kind": row["kind"],
                "location": row["location"],
                "path": base / row["filename"],
            }
        )
        classified.append(entry)
    for extra in staged_files:
        entry = classify_game_code_file(extra, required)
        entry.update(
            {
                "file": extra.name,
                "kind": inspect_spike_file(extra)["kind"],
                "location": "staging",
                "path": extra,
            }
        )
        classified.append(entry)

    states = [c["state"] for c in classified]
    if "incompatible" in states:
        result["match_state"] = "incompatible"
    elif "unrecognized" in states:
        result["match_state"] = "unrecognized"
    elif "match" in states:
        result["match_state"] = "match"

    error = ""
    blockers = [c for c in classified
                if c["state"] in ("incompatible", "unrecognized")]
    if blockers:
        blocker = next(
            (c for c in blockers if c["state"] == "incompatible"),
            blockers[0])
        if blocker["state"] == "incompatible":
            if required:
                if blocker.get("set"):
                    error = (
                        f"The game code file {blocker['file']} is for "
                        f"{blocker['set']}, not the {required} this table needs."
                    )
                elif blocker.get("detail"):
                    error = blocker["detail"]
                else:
                    error = (
                        f"The game code file {blocker['file']} is not "
                        f"compatible with the {required} set this table needs."
                    )
            else:
                error = (
                    f"The game code file {blocker['file']} is Stern game "
                    "code, but this table does not use a Stern ROM set."
                )
        else:
            error = (
                f"The game code file {blocker['file']} could not be "
                "recognized as a known Stern set, so it was not used."
            )
    elif required:
        place_steps, place_error, _build_info = _ensure_set_placed(
            table_folder, status, classified)
        steps.extend(place_steps)
        if place_error:
            error = place_error

    final = table_spike_status(table_folder)
    result["status"] = final

    if not error and required and final["set_status"] != "present":
        error = final["message"] or (
            f"The ROM set {required}.zip is not in pinmame/roms."
        )

    if required:
        if final["set_status"] == "present":
            stages.append(
                {
                    "name": "ROM set",
                    "status": "ok",
                    "detail": f"{required}.zip is in pinmame/roms.",
                }
            )
        else:
            stages.append(
                {
                    "name": "ROM set",
                    "status": "error",
                    "detail": error or f"{required}.zip is missing.",
                }
            )
    elif error:
        stages.append(
            {"name": "Game code", "status": "error", "detail": error})

    if required and final.get("video_key") and \
            final["set_status"] == "present":
        key_state = final.get("video_key_file") or _video_key_file_state(
            roms_dir, required
        )
        if key_state != "ok":
            if key_state == "invalid":
                key_detail = (
                    f"The {required}.txt beside {required}.zip in "
                    "pinmame/roms holds no video key: replace its contents "
                    "with the set's video key (32 hex digits)."
                )
            else:
                key_detail = (
                    f"This set needs its video key file: "
                    f"{required}.txt goes beside {required}.zip in "
                    "pinmame/roms (it is not inside the zip)."
                )
            stages.append(
                {
                    "name": "Video key",
                    "status": "error",
                    "detail": key_detail,
                }
            )

    readiness1 = check_spike1_readiness()
    result["spike1_readiness"] = readiness1
    if readiness1 is not None:
        if readiness1.get("ready"):
            stages.append(
                {
                    "name": "Spike 1 readiness",
                    "status": "ok",
                    "detail": "VPX 10.9 or newer with spike1.vbs is ready.",
                }
            )
        else:
            r_msg = readiness1.get("message") or "Spike 1 is not ready yet."
            stages.append(
                {"name": "Spike 1 readiness", "status": "error",
                 "detail": r_msg}
            )
            if not error:
                error = r_msg

    result["error"] = error
    result["success"] = not error
    return result


def run_spike_pipeline(
    table_folder,
    extra_files=None,
    key=None,
    parts_consent=False,
    fetcher=None,
    cabinet_assets_path=None,
):
    """Run the whole Spike setup for one table folder.

    Checks (and repairs) VPMU setup readiness, classifies any Stern
    game code in the folder against the table's required set, applies
    a matching set (rename / place / build from the SD image), then
    converts the table when it is convertible and its set is present.
    Incompatible or unrecognized game code is never applied.

    ``extra_files`` are game-code files that live OUTSIDE the folder:
    an upload's staging copies. A staged SD-card image is built from
    where it sits and is never copied into the folder: the built set
    is the only artifact the pipeline keeps, and the caller clears the
    staging copy when processing ends (success or failure alike).

    Returns {"ran", "success", "error", "steps", "match_state",
    "readiness", "status", "parts_needed", "parts_info"}; ``ran`` is
    False for tables with nothing Spike about them.
    """
    table_folder = Path(table_folder)
    result = {
        "ran": False,
        "success": False,
        "error": "",
        "steps": [],
        "stages": [],
        "match_state": None,
        "readiness": None,
        "status": None,
        "parts_needed": None,
        "parts_info": [],
    }
    status = table_spike_status(table_folder)
    result["status"] = status
    staged_sd_files = []
    for extra in extra_files or []:
        extra_path = Path(extra)
        if not extra_path.is_file():
            continue
        if inspect_spike_file(extra_path)["kind"] in (
            "sd_image", "spk", "vpmu_package"
        ):
            staged_sd_files.append(extra_path)
    if not status["relevant"] and not staged_sd_files:
        if _stored_original(table_folder) is not None:
            conv_state = sync_conversion_state(table_folder)
            if result["status"] is not None:
                result["status"]["conversion"] = conv_state
        return result
    result["ran"] = True
    steps = result["steps"]
    required = status["required_set"]

    # Spike 1 tables run their own pipeline: no VPMU readiness gate,
    # no conversion, no .nix — just the set, the video key, and the
    # separate Spike 1 readiness (VPX >= 10.9 + spike1.vbs).
    if status.get("system") == "spike1":
        return _run_spike1_pipeline(
            table_folder, status, result, staged_sd_files)

    readiness = _check_readiness()
    result["readiness"] = readiness
    if readiness is not None:
        steps.append(
            "VPMU setup is ready."
            if readiness.get("ready")
            else "VPMU setup is not fully ready."
        )

    # Classify the game code on disk against the required set.
    classified = []
    for row in status["spike_files"]:
        if row["kind"] not in ("set_zip", "sd_image", "spk", "spike3", "vpmu_package"):
            continue
        base = (
            table_folder
            if row["location"] == "table"
            else table_folder / "pinmame" / "roms"
        )
        entry = classify_game_code_file(base / row["filename"], required)
        entry.update(
            {
                "file": row["filename"],
                "kind": row["kind"],
                "location": row["location"],
                "path": base / row["filename"],
            }
        )
        classified.append(entry)

    # Staged uploads (outside the folder) join the same classification.
    # Only SD-card images are staged this way; they are processed from
    # staging and never filed into the library.
    for extra in staged_sd_files:
        entry = classify_game_code_file(extra, required)
        entry.update(
            {
                "file": extra.name,
                "kind": inspect_spike_file(extra)["kind"],
                "location": "staging",
                "path": extra,
            }
        )
        classified.append(entry)

    states = [c["state"] for c in classified]
    if "incompatible" in states:
        result["match_state"] = "incompatible"
    elif "unrecognized" in states:
        result["match_state"] = "unrecognized"
    elif "match" in states:
        result["match_state"] = "match"

    error = ""
    blockers = [c for c in classified if c["state"] in ("incompatible", "unrecognized")]
    if blockers:
        # Wrong or unknown game code is never applied. Prefer reporting
        # an incompatible file (we know what it is) over an unrecognized
        # one.
        blocker = next(
            (c for c in blockers if c["state"] == "incompatible"), blockers[0]
        )
        if blocker["state"] == "incompatible":
            if required:
                if blocker.get("set"):
                    error = (
                        f"The game code file {blocker['file']} is for "
                        f"{blocker['set']}, not the {required} this table needs."
                    )
                elif blocker.get("detail"):
                    error = blocker["detail"]
                else:
                    error = (
                        f"The game code file {blocker['file']} is not "
                        f"compatible with the {required} set this table needs."
                    )
            else:
                error = (
                    f"The game code file {blocker['file']} is Stern game "
                    "code, but this table does not use a Stern ROM set."
                )
        else:
            error = (
                f"The game code file {blocker['file']} could not be "
                "recognized as a known Stern set, so it was not used."
            )
    elif required is None:
        # Relevant but with no set requirement and no game code to
        # apply: nothing to do in the set steps.
        pass
    else:
        place_steps, place_error, build_info = _ensure_set_placed(
            table_folder,
            status,
            classified,
            key=key,
            parts_consent=parts_consent,
            fetcher=fetcher,
            cabinet_assets_path=cabinet_assets_path,
        )
        result["parts_needed"] = build_info.get("parts_needed")
        result["parts_info"] = build_info.get("parts_info", [])
        steps.extend(place_steps)
        if place_error:
            error = place_error

    # Refresh status after any set work.
    final = table_spike_status(table_folder)
    result["status"] = final

    stages = result["stages"]
    if not error and required and final["set_status"] != "present":
        error = final["message"] or (
            f"The ROM set {required}.zip is not in pinmame/roms."
        )

    if required:
        if final["set_status"] == "present":
            stages.append(
                {
                    "name": "ROM set",
                    "status": "ok",
                    "detail": f"{required}.zip is in pinmame/roms.",
                }
            )
        else:
            stages.append(
                {
                    "name": "ROM set",
                    "status": "error",
                    "detail": error or f"{required}.zip is missing.",
                }
            )
    elif error:
        stages.append({"name": "Game code", "status": "error", "detail": error})

    script_info = final.get("script") or {}
    if not error:
        if (
            script_info.get("wiring") == "convertible"
            and final["set_status"] == "present"
        ):
            converted = convert_table(table_folder)
            if converted["success"]:
                steps.append(converted["message"])
                final = table_spike_status(table_folder)
                result["status"] = final
                stages.append(
                    {
                        "name": "Table conversion",
                        "status": "ok",
                        "detail": converted["message"],
                    }
                )
            else:
                error = converted["message"] or "Conversion failed."
                stages.append(
                    {
                        "name": "Table conversion",
                        "status": "error",
                        "detail": error,
                    }
                )
        elif script_info.get("wiring") == "wired":
            stages.append(
                {
                    "name": "Table conversion",
                    "status": "skipped",
                    "detail": "Already wired for VPMU.",
                }
            )

    # Always ensure the ScoreView .nix layout for Spike 2 tables even if
    # conversion or another stage reported an error.
    if final.get("is_spike2"):
        vpx_path = _find_vpx(table_folder)
        if vpx_path is not None:
            panel = _nix_panel_size()
            nix_res = nix_layout.ensure_spike2_nix(vpx_path, panel=panel)
            if nix_res.get("ok"):
                if nix_res.get("changed"):
                    verb = "Created" if nix_res["action"] == "created" else "Updated"
                    detail = f"{verb} ScoreView layout {Path(nix_res['path']).name}."
                    steps.append(detail)
                else:
                    detail = f"{Path(nix_res['path']).name} is valid."
                final["nix"] = nix_layout.inspect_nix(
                    vpx_path.with_suffix(".nix"), panel=panel
                )
                stages.append(
                    {"name": "ScoreView layout (.nix)", "status": "ok", "detail": detail}
                )
            else:
                nix_err = nix_res.get("error") or (
                    f"Could not write ScoreView layout {vpx_path.with_suffix('.nix').name}."
                )
                stages.append(
                    {
                        "name": "ScoreView layout (.nix)",
                        "status": "error",
                        "detail": nix_err,
                    }
                )
                if not error:
                    error = nix_err

    # Generalized form of the Spike 2 stage above for the other VPMU
    # families, keyed off the sets database's display_layout for the
    # table's resolved set (which check_wiring also resolves for
    # scriptless tables from their Controller.GameName literal).
    if not final.get("is_spike2") and final.get("required_set"):
        layout_entry = set_builder.set_entry(final["required_set"])
        layout = (layout_entry or {}).get("display_layout") or []
        if layout:
            vpx_path = _find_vpx(table_folder)
            if vpx_path is not None:
                panel = _nix_panel_size()
                nix_res = nix_layout.ensure_layout_nix(
                    vpx_path, layout, panel=panel
                )
                if nix_res.get("ok"):
                    if nix_res.get("changed"):
                        verb = (
                            "Created"
                            if nix_res["action"] == "created"
                            else "Updated"
                        )
                        detail = (
                            f"{verb} ScoreView layout "
                            f"{Path(nix_res['path']).name}."
                        )
                        steps.append(detail)
                    else:
                        detail = f"{Path(nix_res['path']).name} is valid."
                    final["nix"] = nix_layout.inspect_layout(
                        vpx_path.with_suffix(".nix"), layout, panel=panel
                    )
                    stages.append(
                        {
                            "name": "ScoreView layout (.nix)",
                            "status": "ok",
                            "detail": detail,
                        }
                    )
                else:
                    nix_err = nix_res.get("error") or (
                        f"Could not write ScoreView layout "
                        f"{vpx_path.with_suffix('.nix').name}."
                    )
                    stages.append(
                        {
                            "name": "ScoreView layout (.nix)",
                            "status": "error",
                            "detail": nix_err,
                        }
                    )
                    if not error:
                        error = nix_err

    if readiness is not None:
        if readiness.get("ready"):
            stages.append(
                {"name": "VPMU readiness", "status": "ok", "detail": "VPMU is ready."}
            )
        else:
            r_msg = readiness.get("message") or "VPMU is not set up yet."
            stages.append(
                {"name": "VPMU readiness", "status": "error", "detail": r_msg}
            )
            if not error:
                error = r_msg

    # Reconcile the conversion state (stored original / restore)
    # with whatever this run (or a manual file change) left behind.
    conv_state = sync_conversion_state(table_folder)
    if result["status"] is not None:
        result["status"]["conversion"] = conv_state

    result["error"] = error
    result["success"] = not error
    return result


def set_video_key(table_folder, key):
    """Store a typed video key in <set>.txt beside a video_key Spike 1 set."""
    table_folder = Path(table_folder)
    status = table_spike_status(table_folder)
    required = status.get("required_set")
    if not status.get("video_key") or not required:
        return {
            "success": False,
            "error": "This table's set does not use a video key.",
        }
    if status.get("set_status") != "present":
        return {
            "success": False,
            "error": (
                "The set is not in pinmame/roms yet: the video key file "
                "goes beside the set zip, so build or place the set first."
            ),
        }
    roms_dir = table_folder / "pinmame" / "roms"
    target = roms_dir / f"{required}.txt"
    if _video_key_file_state(roms_dir, required) == "ok":
        return {
            "success": True,
            "message": f"The video key is in {required}.txt beside the set already.",
            "status": table_spike_status(table_folder),
        }
    digits = pkg.video_key_digits(key or "")
    if not digits:
        return {
            "success": False,
            "error": "That is not such a key. " + pkg.VIDEO_KEY_FORMAT,
        }
    target.write_bytes((digits + "\n").encode("ascii"))
    return {
        "success": True,
        "message": (
            f"The video key is in {required}.txt beside the set. "
            "It cannot be checked here: the game's videos show whether "
            "it is the right one."
        ),
        "status": table_spike_status(table_folder),
    }
