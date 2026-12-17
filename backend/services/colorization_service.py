"""DMD Colorization Converter service.

One tool for every DMD color file a user may have, so nobody has to
know which format they are holding:

- Pin2DMD ``.pac`` files are converted by the vendored pac2vni
  (see :mod:`backend.services.pac_service`) into the ``pin2dmd.pal`` +
  ``pin2dmd.vni`` pair VPX's VNI plugin loads.
- Serum ``.cRZ`` files are converted by the ``serum-concentrate``
  helper (see :mod:`backend.services.serum_service`) into the
  ``<rom>.cROMc`` file VPX 10.9's Serum plugin loads.

Routing is purely by file extension. This module owns the combined
library scan (color files whose converted counterpart is missing),
the batch converter, the drop-a-file flow (classify an uploaded file,
convert or place it into a chosen table's colorization folder), the
table list behind the drop target dropdown, and PAC key discovery.

Safety rules (shared with the Pac2VNI service):
- Source files are never deleted, moved, or modified; conversion
  only adds output files.
- When a drop would replace an existing converted file, the old one
  is backed up first (timestamped sibling copy, the manager's usual
  convention) and the replacement is noted in the result.
- One file's failure never stops the rest of a batch.
- Conversions are refused while VPX is running (the other tools'
  deferral rule): VPX rewrites its folders on exit and loads
  colorizations at table start, so converting mid-session is a race.
"""

import logging
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from backend.services import pac_service, serum_service
from backend.services.pac_service import _row_id
from backend.services.vpmu_setup import vpx_running

logger = logging.getLogger(__name__)

__all__ = [
    "backup_existing",
    "convert_colorizations",
    "discover_pac_key",
    "handle_drop",
    "list_tables",
    "scan_colorizations",
    "suggest_table",
]

VPX_RUNNING_ERROR = "Visual Pinball X is running. Close it first, then convert."
NEEDS_KEY_ERROR = "This file needs your PAC key to convert."


# ── Backups ─────────────────────────────────────────────────────────


def backup_existing(path) -> Path:
    """Copy ``path`` to a timestamped sibling backup; return its path.

    Follows the manager's file-backup convention (see
    ``vpmu_setup._backup_ini``): ``<name>.before-dmd-converter-<stamp>``
    sitting next to the original.
    """
    path = Path(path)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = Path(f"{path}.before-dmd-converter-{stamp}")
    counter = 1
    while backup.exists():
        counter += 1
        backup = Path(f"{path}.before-dmd-converter-{stamp}-{counter}")
    shutil.copy2(path, backup)
    return backup


def _clear_for_replacement(dest: Path) -> bool:
    """Back up and remove ``dest`` if present. Returns True if replaced."""
    if not dest.exists():
        return False
    backup_existing(dest)
    dest.unlink()
    return True


# ── Combined library scan ───────────────────────────────────────────


def _zip_members(zip_path: Path, suffix: str) -> list:
    """Member infos of ``zip_path`` whose names end with ``suffix``."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            return [
                info
                for info in zf.infolist()
                if not info.is_dir() and info.filename.lower().endswith(suffix)
            ]
    except zipfile.BadZipFile:
        logger.warning(f"Colorization scan: unreadable zip {zip_path}")
        return []


def scan_colorizations(tables_dir) -> list:
    """List unconverted .pac/.cRZ files under <table>/pinmame/altcolor/<rom>/.

    A .pac counts as converted when any ``.pal`` file sits in its
    folder (VPX's VNI plugin needs the palette above all); a .cRZ
    counts as converted when ``<rom>.cROMc`` sits in its folder.
    Loose files and files inside .zip archives in the same folders
    are both found. Rows carry ``kind``: ``"pac"`` or ``"serum"``.
    """
    tables_dir = Path(tables_dir)
    rows = []
    if not tables_dir.is_dir():
        return rows

    for table_dir in sorted(tables_dir.iterdir()):
        if not table_dir.is_dir():
            continue
        altcolor_dir = table_dir / "pinmame" / "altcolor"
        if not altcolor_dir.is_dir():
            continue
        for rom_dir in sorted(altcolor_dir.iterdir()):
            if not rom_dir.is_dir():
                continue
            entries = [e for e in sorted(rom_dir.iterdir()) if e.is_file()]
            has_pal = any(e.suffix.lower() == ".pal" for e in entries)
            cromc_name = f"{rom_dir.name}.cromc"
            has_cromc = any(e.name.lower() == cromc_name for e in entries)

            def add(kind, filename, path, size, zipped, member):
                rows.append(
                    {
                        "id": _row_id(tables_dir, rom_dir, path.name, member)
                        if zipped
                        else _row_id(tables_dir, rom_dir, filename),
                        "kind": kind,
                        "table": table_dir.name,
                        "rom": rom_dir.name,
                        "filename": filename,
                        "path": str(path),
                        "size": size,
                        "zipped": zipped,
                        "member": member,
                    }
                )

            for entry in entries:
                suffix = entry.suffix.lower()
                if suffix == ".pac":
                    if not has_pal:
                        add("pac", entry.name, entry, entry.stat().st_size, False, "")
                elif suffix == ".crz":
                    if not has_cromc:
                        add(
                            "serum",
                            entry.name,
                            entry,
                            entry.stat().st_size,
                            False,
                            "",
                        )
                elif suffix == ".zip":
                    if not has_pal:
                        for info in _zip_members(entry, ".pac"):
                            member_name = Path(info.filename).name
                            if member_name:
                                add(
                                    "pac",
                                    member_name,
                                    entry,
                                    info.file_size,
                                    True,
                                    info.filename,
                                )
                    if not has_cromc:
                        for info in _zip_members(entry, ".crz"):
                            member_name = Path(info.filename).name
                            if member_name:
                                add(
                                    "serum",
                                    member_name,
                                    entry,
                                    info.file_size,
                                    True,
                                    info.filename,
                                )
    return rows


# ── Batch conversion (in place) ─────────────────────────────────────


def _extract_member(row, tmp_dir: Path) -> Path:
    """Materialize a row's source file (loose or zip member) in tmp_dir."""
    if not row["zipped"]:
        return Path(row["path"])
    dest = tmp_dir / Path(row["member"]).name
    with zipfile.ZipFile(row["path"]) as zf:
        with zf.open(row["member"]) as source, open(dest, "wb") as target:
            shutil.copyfileobj(source, target)
    return dest


def _convert_pac_row(row, key: str) -> dict:
    result = {"id": row["id"], "kind": "pac", "success": False, "error": ""}
    rom_dir = Path(row["path"]).parent
    if rom_dir.is_dir() and any(
        e.suffix.lower() == ".pal" for e in rom_dir.iterdir() if e.is_file()
    ):
        result["error"] = "Already converted (a .pal file exists)."
        return result
    if not pac_service.is_valid_key(key):
        result["error"] = (
            "Needs your PAC key — enter it above, then convert again."
        )
        result["needs_key"] = True
        return result

    try:
        with tempfile.TemporaryDirectory(prefix="dmd-pac-") as tmp:
            tmp_dir = Path(tmp)
            pac_path = _extract_member(row, tmp_dir)
            if not pac_path.is_file():
                result["error"] = "Source .pac file no longer exists."
                return result
            out_dir = tmp_dir / "out"
            out_dir.mkdir()
            ok, error = pac_service._run_converter(pac_path, key.strip(), out_dir)
            if not ok:
                result["error"] = error
                return result

            pal_src = out_dir / "pin2dmd.pal"
            anim_src = out_dir / "pin2dmd.vni"
            if not anim_src.exists():
                fsq_src = out_dir / "pin2dmd.fsq"
                if fsq_src.exists():
                    anim_src = fsq_src
            if (
                not pal_src.exists()
                or pal_src.stat().st_size == 0
                or not anim_src.exists()
                or anim_src.stat().st_size == 0
            ):
                result["error"] = "Converter did not produce a complete pin2dmd pair."
                return result

            replaced = False
            sizes = {}
            for src in (pal_src, anim_src):
                dest = rom_dir / src.name
                if _clear_for_replacement(dest):
                    replaced = True
                shutil.move(str(src), str(dest))
                sizes[src.suffix.lstrip(".")] = dest.stat().st_size

            result["success"] = True
            result["pal_size"] = sizes.get("pal", 0)
            result["vni_size"] = sizes.get("vni", sizes.get("fsq", 0))
            if "fsq" in sizes:
                result["fsq"] = True
            if replaced:
                result["replaced"] = True
            logger.info(
                f"DMD Converter: converted PAC {row['table']}/{row['rom']}/"
                f"{row['filename']}"
            )
    except Exception as e:
        result["error"] = str(e)
    return result


def _convert_serum_row(row, support_dir=None, opener=None) -> dict:
    result = {"id": row["id"], "kind": "serum", "success": False, "error": ""}
    rom_dir = Path(row["path"]).parent
    dest = rom_dir / f"{row['rom']}.cROMc"
    if dest.exists():
        result["error"] = "Already converted (.cROMc exists)."
        return result

    try:
        with tempfile.TemporaryDirectory(prefix="dmd-serum-") as tmp:
            crz_path = _extract_member(row, Path(tmp))
            if not crz_path.is_file():
                result["error"] = "Source .cRZ file no longer exists."
                return result
            ok, error = serum_service.convert_crz(
                crz_path, dest, support_dir=support_dir, opener=opener
            )
            if not ok:
                result["error"] = error
                return result
            result["success"] = True
            result["cromc_size"] = dest.stat().st_size
            logger.info(
                f"DMD Converter: converted Serum {row['table']}/{row['rom']}/"
                f"{row['filename']} ({result['cromc_size']} bytes)"
            )
    except Exception as e:
        result["error"] = str(e)
    return result


def convert_colorizations(tables_dir, key: str, ids: list,
                            support_dir=None, opener=None) -> list:
    """Convert the scan rows whose ids are in ``ids``, in request order.

    Re-scans the library and matches by id, so callers can only
    convert files the scan actually found. One row's failure never
    stops the batch. While VPX is running every row is refused with
    the standard deferral message.
    """
    rows_by_id = {row["id"]: row for row in scan_colorizations(tables_dir)}
    running = vpx_running()
    results = []
    for row_id in ids:
        row = rows_by_id.get(row_id)
        if row is None:
            results.append(
                {
                    "id": row_id,
                    "kind": "",
                    "success": False,
                    "error": "Not found in scan (already converted or removed).",
                }
            )
            continue
        if running:
            results.append(
                {
                    "id": row_id,
                    "kind": row["kind"],
                    "success": False,
                    "error": VPX_RUNNING_ERROR,
                }
            )
            continue
        # The shared per-table write lock (the JobStore's registry,
        # keyed the way import jobs key it): a conversion must not
        # write a table folder while an import/update job or another
        # tool operation is writing it. A busy table fails just its
        # own row; the batch carries on.
        from backend.services.job_store import job_store

        lock_key = f"folder:{row['table']}"
        if not job_store.acquire_table_lock(lock_key, "tool:pac-convert"):
            results.append(
                {
                    "id": row_id,
                    "kind": row["kind"],
                    "success": False,
                    "error": "Another import or update is already "
                    "running for this table.",
                }
            )
            continue
        try:
            if row["kind"] == "pac":
                results.append(_convert_pac_row(row, key))
            else:
                results.append(
                    _convert_serum_row(row, support_dir=support_dir, opener=opener)
                )
        finally:
            job_store.release_table_lock(lock_key, "tool:pac-convert")
    return results


# ── Table list + drop-target suggestion ─────────────────────────────


def list_tables(tables, rom_detector=None) -> list:
    """Dropdown rows for every scanned table whose ROM is known.

    ``tables`` are database rows (dicts with id / display_name /
    folder_path / filename). Tables without a detectable ROM cannot
    receive color files and are left out.
    """
    if rom_detector is None:
        from backend.services.vpx_parser import VPXParser

        rom_detector = VPXParser.detect_rom
    out = []
    for table in tables or []:
        folder = table.get("folder_path") or ""
        filename = table.get("filename") or ""
        if not folder or not filename:
            continue
        try:
            rom = rom_detector(Path(folder) / filename, vps_id=table.get("vps_id"))
        except Exception:
            rom = None
        if not rom:
            continue
        out.append(
            {
                "id": table.get("id"),
                "name": table.get("display_name") or Path(folder).name,
                "folder": folder,
                "rom": rom,
            }
        )
    out.sort(key=lambda r: r["name"].lower())
    return out


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def suggest_table(filename, tables):
    """Best drop-target guess for a dropped filename, or None.

    An exact ROM-name match wins (``afm_113b.cRZ`` → the table whose
    ROM is ``afm_113b``); otherwise a filename that spells out the
    table's name matches by normalized containment.
    """
    stem = Path(filename or "").stem.strip().lower()
    if not stem:
        return None
    for table in tables or []:
        if (table.get("rom") or "").lower() == stem:
            return table
    nstem = _norm(stem)
    if len(nstem) >= 4:
        for table in tables or []:
            if nstem in _norm(table.get("name")):
                return table
    return None


# ── Drop-a-file flow ────────────────────────────────────────────────


def _classify_zip(zip_path: Path) -> dict:
    """Decide what a dropped .zip holds: a source file or ready outputs."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = [i for i in zf.infolist() if not i.is_dir()]
    except zipfile.BadZipFile:
        return {"action": "error", "error": "That zip file could not be read."}
    by_suffix = {}
    for info in members:
        suffix = Path(info.filename).suffix.lower()
        by_suffix.setdefault(suffix, []).append(info.filename)
    if by_suffix.get(".pac"):
        return {"action": "pac", "member": by_suffix[".pac"][0]}
    if by_suffix.get(".crz"):
        return {"action": "serum", "member": by_suffix[".crz"][0]}
    if by_suffix.get(".cromc"):
        return {"action": "ready-cromc", "member": by_suffix[".cromc"][0]}
    if by_suffix.get(".pal"):
        pair = {"pal": by_suffix[".pal"][0]}
        if by_suffix.get(".vni"):
            pair["anim"] = by_suffix[".vni"][0]
        elif by_suffix.get(".fsq"):
            pair["anim"] = by_suffix[".fsq"][0]
        return {"action": "ready-pair", "members": pair}
    return {"action": "error", "error": "No color file found inside that zip."}


def classify_upload(path, filename) -> dict:
    """Route an uploaded file by extension: pac / serum / ready / error."""
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pac":
        return {"action": "pac", "member": None}
    if suffix == ".crz":
        return {"action": "serum", "member": None}
    if suffix == ".cromc":
        return {"action": "ready-cromc", "member": None}
    if suffix == ".pal":
        return {"action": "ready-pair", "members": {"pal": None}}
    if suffix in (".vni", ".fsq"):
        return {
            "action": "error",
            "error": "A .vni file needs its .pal file too — "
            "drop both together, or drop a zip holding the pair.",
        }
    if suffix == ".zip":
        return _classify_zip(Path(path))
    shown = suffix or "(no extension)"
    return {
        "action": "error",
        "error": f"Files of type {shown} can't be used here. "
        "Drop a .pac, .cRZ, or .zip file.",
    }


def _extract_to(src_path: Path, member, tmp_dir: Path) -> Path:
    """Copy an uploaded file (or one zip member) into tmp_dir."""
    if member is None:
        dest = tmp_dir / Path(src_path).name
        shutil.copy2(src_path, dest)
        return dest
    dest = tmp_dir / Path(member).name
    with zipfile.ZipFile(src_path) as zf:
        with zf.open(member) as source, open(dest, "wb") as target:
            shutil.copyfileobj(source, target)
    return dest


def _place_ready_file(src: Path, dest: Path, result: dict) -> None:
    """Copy a ready output into place, backing up any file it replaces."""
    if _clear_for_replacement(dest):
        result["replaced"] = True
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    result["outputs"].append(dest.name)


def handle_drop(source_path, filename, target, key: str,
                support_dir=None, opener=None) -> dict:
    """Convert or place one dropped file into the target table's folder.

    ``target`` is a dropdown row: {folder, rom, name}. Output files
    are named after the target ROM and written into
    ``<folder>/pinmame/altcolor/<rom>/``. Existing outputs are backed
    up before being replaced (and the result says so).
    """
    result = {
        "success": False,
        "error": "",
        "needs_key": False,
        "action": "",
        "table": (target or {}).get("name", ""),
        "rom": (target or {}).get("rom", ""),
        "outputs": [],
        "replaced": False,
    }
    if vpx_running():
        result["error"] = VPX_RUNNING_ERROR
        return result
    if not target or not target.get("folder") or not target.get("rom"):
        result["error"] = "Choose a table first."
        return result

    source_path = Path(source_path)
    if not source_path.is_file():
        result["error"] = "The uploaded file could not be read."
        return result

    rom = target["rom"]
    rom_dir = Path(target["folder"]) / "pinmame" / "altcolor" / rom

    plan = classify_upload(source_path, filename)
    result["action"] = plan["action"]
    if plan["action"] == "error":
        result["error"] = plan["error"]
        return result

    try:
        with tempfile.TemporaryDirectory(prefix="dmd-drop-") as tmp:
            tmp_dir = Path(tmp)
            if plan["action"] == "pac":
                if not pac_service.is_valid_key(key):
                    result["needs_key"] = True
                    result["error"] = NEEDS_KEY_ERROR
                    return result
                pac_path = _extract_to(source_path, plan.get("member"), tmp_dir)
                # Convert into a staging dir first (output named after
                # the ROM), then place — a failed conversion never
                # disturbs files already in the table's folder.
                stage_dir = tmp_dir / "converted"
                stage_dir.mkdir()
                converted = pac_service.convert_pac_file(
                    pac_path, key, stage_dir, rom
                )
                if not converted["success"]:
                    result["error"] = converted["error"]
                    return result
                for name in converted["outputs"]:
                    _place_ready_file(stage_dir / name, rom_dir / name, result)
                result["pal_size"] = converted.get("pal_size", 0)
                result["vni_size"] = converted.get("vni_size", 0)
                if converted.get("fsq"):
                    result["fsq"] = True

            elif plan["action"] == "serum":
                crz_path = _extract_to(source_path, plan.get("member"), tmp_dir)
                dest = rom_dir / f"{rom}.cROMc"
                # Convert to a temp output first so a failed conversion
                # never disturbs a working file already in place.
                tmp_out = tmp_dir / f"{rom}.cROMc"
                ok, error = serum_service.convert_crz(
                    crz_path, tmp_out, support_dir=support_dir, opener=opener
                )
                if not ok:
                    result["error"] = error
                    return result
                _place_ready_file(tmp_out, dest, result)
                result["cromc_size"] = dest.stat().st_size

            elif plan["action"] == "ready-cromc":
                src = _extract_to(source_path, plan.get("member"), tmp_dir)
                _place_ready_file(src, rom_dir / f"{rom}.cROMc", result)

            elif plan["action"] == "ready-pair":
                members = plan["members"]
                pal_src = _extract_to(source_path, members.get("pal"), tmp_dir)
                pal_stem = pal_src.stem.lower()
                pal_name = (
                    pal_src.name if pal_stem in ("pin2dmd", rom.lower())
                    else f"{rom}.pal"
                )
                _place_ready_file(pal_src, rom_dir / pal_name, result)
                anim_member = members.get("anim")
                if anim_member is not None:
                    anim_src = _extract_to(source_path, anim_member, tmp_dir)
                    anim_stem = anim_src.stem.lower()
                    anim_name = (
                        anim_src.name
                        if anim_stem in ("pin2dmd", rom.lower())
                        else f"{rom}{anim_src.suffix}"
                    )
                    _place_ready_file(anim_src, rom_dir / anim_name, result)

            result["success"] = True
            if result["replaced"]:
                result["note"] = "Existing files were backed up and replaced."
            logger.info(
                f"DMD Converter: dropped {filename} -> {result['table']} "
                f"({rom}): {', '.join(result['outputs'])}"
            )
    except Exception as e:
        result["error"] = str(e)
    return result


# ── PAC key discovery ───────────────────────────────────────────────


def _read_dmddevice_key(path: Path):
    """The vni.key value from a DmdDevice.ini-style file, or None."""
    try:
        from backend.services.pac.pac2vni import read_key_from_config

        return read_key_from_config(str(path))
    except Exception:
        return None


def discover_pac_key(tables_dir=None):
    """Find a usable PAC key in the user's existing VPX files.

    Looks at ``[Plugin.VNI] PacKey`` in VPinballX.ini first, then for
    a ``dmddevice.ini`` (``vni.key``) in the VPX user folder, the
    tables folder, and the global PinMAME folder. Returns
    ``(key, source_label)`` or ``(None, None)``. Only keys that pass
    :func:`pac_service.is_valid_key` are returned.
    """
    try:
        from backend.services import vpmu_setup

        user_dir = vpmu_setup.find_vpx_user_dir()
        app = vpmu_setup.find_vpx_app()
        ini = vpmu_setup._find_ini(user_dir, app)
        if ini:
            value = vpmu_setup.ini_get(ini, "Plugin.VNI", "PacKey")
            if value and pac_service.is_valid_key(value):
                return value.strip(), "VPinballX.ini"
    except Exception as e:
        logger.debug(f"PAC key discovery (VPX ini) failed: {e}")
        user_dir = None

    candidates = []
    if user_dir:
        candidates.append(Path(user_dir) / "dmddevice.ini")
    if tables_dir:
        candidates.append(Path(tables_dir) / "dmddevice.ini")
        candidates.append(Path(tables_dir).parent / "dmddevice.ini")
    try:
        from backend.core.config import config

        candidates.append(config.expanded_global_pinmame_dir / "dmddevice.ini")
    except Exception:
        pass
    candidates.append(Path.home() / "dmddevice.ini")

    seen = set()
    for candidate in candidates:
        try:
            resolved = str(candidate)
            if resolved in seen or not candidate.is_file():
                continue
            seen.add(resolved)
            value = _read_dmddevice_key(candidate)
            if value and pac_service.is_valid_key(value):
                return value.strip(), "dmddevice.ini"
        except Exception:
            continue
    return None, None
