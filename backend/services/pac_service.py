"""Pac2VNI Converter service.

Scans the table library for Pin2DMD ``.pac`` colorization files that have
not been converted yet and converts them into the ``pin2dmd.pal`` +
``pin2dmd.vni`` pairs that VPX's VNI plugin can load (VPX has no native
PAC support on macOS).

Conversion is done by the vendored pac2vni script (GPL-3.0, by
KrakenByte — see backend/services/pac/NOTICE.md), run as a subprocess
with the user's key passed via its ``--key`` flag. The key is never
logged and never written anywhere by this service.

Safety rules:
- A ROM folder that already has ``pin2dmd.vni`` (or ``pin2dmd.fsq``)
  beside the ``.pac`` is considered converted and is never listed or
  overwritten.
- Source ``.pac`` / ``.zip`` files are never deleted, moved, or modified;
  conversion only adds the output pair to the folder.
- One file's failure never stops the rest of the batch.
"""

import logging
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

logger = logging.getLogger(__name__)

PAC2VNI_SCRIPT = Path(__file__).parent / "pac" / "pac2vni.py"

KEY_HELP_URL = "https://www.vpforums.org/index.php?showtopic=56287"
_KEY_RE = re.compile(r"^[0-9a-fA-F]{32}$")

# Extensions that mark a ROM folder as already converted.
_CONVERTED_MARKERS = ("pin2dmd.vni", "pin2dmd.fsq")


def is_valid_key(key: str) -> bool:
    """A PAC key is 32 hex characters (16 bytes)."""
    return bool(key) and bool(_KEY_RE.match(key.strip()))


def mask_key(key: str) -> str:
    """Fixed-length mask; never reveals any part of the key."""
    return "••••••••••••" if key else ""


def _row_id(tables_dir: Path, rom_dir: Path, filename: str, member: str = "") -> str:
    rel = rom_dir.relative_to(tables_dir).as_posix()
    if member:
        return f"{rel}/{filename}::{member}"
    return f"{rel}/{filename}"


def scan_tables(tables_dir) -> list:
    """List unconverted .pac files under <table>/pinmame/altcolor/<rom>/.

    Finds loose .pac files and .pac files inside .zip archives sitting in
    the same folders (zipped rows carry ``zipped: True`` and the member
    name). Folders that already hold a converted pair are skipped.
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
            if any((rom_dir / marker).exists() for marker in _CONVERTED_MARKERS):
                continue
            for entry in sorted(rom_dir.iterdir()):
                if not entry.is_file():
                    continue
                suffix = entry.suffix.lower()
                if suffix == ".pac":
                    rows.append(
                        {
                            "id": _row_id(tables_dir, rom_dir, entry.name),
                            "table": table_dir.name,
                            "rom": rom_dir.name,
                            "filename": entry.name,
                            "path": str(entry),
                            "size": entry.stat().st_size,
                            "zipped": False,
                            "member": "",
                        }
                    )
                elif suffix == ".zip":
                    try:
                        with zipfile.ZipFile(entry) as zf:
                            members = [
                                info
                                for info in zf.infolist()
                                if not info.is_dir()
                                and info.filename.lower().endswith(".pac")
                            ]
                    except zipfile.BadZipFile:
                        logger.warning(f"Pac2VNI scan: unreadable zip {entry}")
                        continue
                    for info in members:
                        member_name = Path(info.filename).name
                        if not member_name:
                            continue
                        rows.append(
                            {
                                "id": _row_id(
                                    tables_dir, rom_dir, entry.name, info.filename
                                ),
                                "table": table_dir.name,
                                "rom": rom_dir.name,
                                "filename": member_name,
                                "path": str(entry),
                                "size": info.file_size,
                                "zipped": True,
                                "member": info.filename,
                            }
                        )
    return rows


def _run_converter(pac_path: Path, key: str, out_dir: Path) -> tuple:
    """Run the vendored pac2vni on one .pac into out_dir.

    Returns (success, error_message). The command line (which contains
    the key) is never logged; converter output is scrubbed of the key
    before being used in messages.
    """
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--pac2vni"]
    else:
        cmd = [sys.executable, str(PAC2VNI_SCRIPT)]
    cmd += [
        str(pac_path),
        "--key",
        key,
        "--lang",
        "en",
        "-o",
        str(out_dir),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=600
        )
    except subprocess.TimeoutExpired:
        return False, "Converter timed out after 10 minutes."
    except Exception as e:
        return False, f"Could not run converter: {e}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        detail = detail.replace(key, "***")
        # Keep only the last meaningful line for the UI.
        lines = [ln for ln in detail.splitlines() if ln.strip()]
        msg = lines[-1] if lines else f"Converter exited with code {proc.returncode}."
        return False, msg
    return True, ""


def _convert_row(row: dict, key: str) -> dict:
    """Convert one scan row. Returns a per-row result dict."""
    result = {"id": row["id"], "success": False, "error": ""}
    rom_dir = Path(row["path"]).parent if not row["zipped"] else Path(row["path"]).parent

    if any((rom_dir / marker).exists() for marker in _CONVERTED_MARKERS):
        result["error"] = "Already converted (pin2dmd pair exists)."
        return result

    try:
        with tempfile.TemporaryDirectory(prefix="pac2vni-") as tmp:
            tmp_dir = Path(tmp)
            if row["zipped"]:
                pac_path = tmp_dir / Path(row["member"]).name
                with zipfile.ZipFile(row["path"]) as zf:
                    with zf.open(row["member"]) as source, open(
                        pac_path, "wb"
                    ) as target:
                        shutil.copyfileobj(source, target)
            else:
                pac_path = Path(row["path"])
                if not pac_path.exists():
                    result["error"] = "Source .pac file no longer exists."
                    return result

            out_dir = tmp_dir / "out"
            out_dir.mkdir()
            ok, error = _run_converter(pac_path, key, out_dir)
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

            # Never overwrite an existing pair.
            for src in (pal_src, anim_src):
                dest = rom_dir / src.name
                if dest.exists():
                    result["error"] = f"{src.name} already exists; not overwritten."
                    return result
            sizes = {}
            for src in (pal_src, anim_src):
                dest = rom_dir / src.name
                shutil.move(str(src), str(dest))
                sizes[src.suffix.lstrip(".")] = dest.stat().st_size

            result["success"] = True
            result["pal_size"] = sizes.get("pal", 0)
            result["vni_size"] = sizes.get("vni", sizes.get("fsq", 0))
            if "fsq" in sizes:
                result["fsq"] = True
            logger.info(
                f"Pac2VNI: converted {row['table']}/{row['rom']}/{row['filename']} "
                f"(pal {result['pal_size']} bytes, anim {result['vni_size']} bytes)"
            )
    except Exception as e:
        result["error"] = str(e)
    return result


def convert_pac_file(pac_path, key: str, dest_dir, stem: str) -> dict:
    """Convert one loose .pac file into ``dest_dir`` as ``<stem>.pal`` +
    ``<stem>.vni`` (or ``<stem>.fsq``).

    Used by the DMD Colorization Converter's drop path, where the
    output pair is named after the target table's ROM (VPX's VNI
    plugin looks for the ROM-named pair first). Existing files are
    never overwritten — the caller backs them up first if it wants
    replacement. Returns a result dict like the scan-row converter's.
    """
    result = {"success": False, "error": "", "outputs": []}
    pac_path = Path(pac_path)
    dest_dir = Path(dest_dir)
    if not is_valid_key(key):
        result["error"] = "No valid PAC key saved. Enter the 32-character key first."
        return result
    if not pac_path.is_file():
        result["error"] = "Source .pac file no longer exists."
        return result

    try:
        with tempfile.TemporaryDirectory(prefix="pac2vni-drop-") as tmp:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            ok, error = _run_converter(pac_path, key.strip(), out_dir)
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

            planned = [
                (pal_src, dest_dir / f"{stem}.pal"),
                (anim_src, dest_dir / f"{stem}{anim_src.suffix}"),
            ]
            for _src, dest in planned:
                if dest.exists():
                    result["error"] = f"{dest.name} already exists; not overwritten."
                    return result
            dest_dir.mkdir(parents=True, exist_ok=True)
            sizes = {}
            for src, dest in planned:
                shutil.move(str(src), str(dest))
                sizes[dest.suffix.lstrip(".")] = dest.stat().st_size
                result["outputs"].append(dest.name)

            result["success"] = True
            result["pal_size"] = sizes.get("pal", 0)
            result["vni_size"] = sizes.get("vni", sizes.get("fsq", 0))
            if "fsq" in sizes:
                result["fsq"] = True
    except Exception as e:
        result["error"] = str(e)
    return result


def convert_rows(tables_dir, key: str, ids: list) -> list:
    """Convert the scan rows whose ids are in ``ids``.

    Re-scans the library and matches by id, so callers can only convert
    files the scan actually found inside the tables directory. Every
    requested id gets a result entry, in request order.
    """
    if not is_valid_key(key):
        return [
            {
                "id": row_id,
                "success": False,
                "error": "No valid PAC key saved. Enter the 32-character key first.",
            }
            for row_id in ids
        ]

    rows_by_id = {row["id"]: row for row in scan_tables(tables_dir)}
    results = []
    for row_id in ids:
        row = rows_by_id.get(row_id)
        if row is None:
            results.append(
                {
                    "id": row_id,
                    "success": False,
                    "error": "Not found in scan (already converted or removed).",
                }
            )
            continue
        results.append(_convert_row(row, key.strip()))
    return results
