"""
Spike 2 Patch tool API.

Thin HTTP layer over backend.services.spike.manager, following the shape of
backend/routers/puppack.py. DIF intake follows the NVRAM tool's pattern
(backend/routers/tools.py): uploads land in a managed repository directory
under the app support dir. An additional user-pointed folder can also be
scanned. DIF files are user-supplied; nothing is downloaded or bundled.
"""

import io
import logging
import shutil
import zipfile
from pathlib import Path
from typing import List

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, File, UploadFile
# pyrefly: ignore [missing-import]
from pydantic import BaseModel

from backend.core.config import config, save_config
import backend.core.database as db
from backend.services.spike.manager import (
    DIF_EXTENSIONS,
    read_image_assignments,
    spike_patch_manager,
    write_image_assignments,
)
from backend.services.vpx_parser import VPXParser

logger = logging.getLogger("api.spike")

router = APIRouter(prefix="/api/spike", tags=["Spike 2 Patch"])


# ── DIF library (managed repo, mirrors the NVRAM repository) ────────


def get_dif_repo_dir() -> Path:
    return Path(config.support_dir) / "difs"


def ensure_dif_repo():
    get_dif_repo_dir().mkdir(parents=True, exist_ok=True)


def all_dif_files() -> list[dict]:
    """Managed DIF library + the optional user folder, deduped by name."""
    merged: dict[str, dict] = {}
    for d in spike_patch_manager.list_dif_files(config.spike_dif_dir):
        merged[d["name"].lower()] = {**d, "source": "folder"}
    for d in spike_patch_manager.list_dif_files(get_dif_repo_dir()):
        merged[d["name"].lower()] = {**d, "source": "library"}
    return sorted(merged.values(), key=lambda d: d["name"].lower())


@router.post("/difs/upload")
async def upload_difs(files: List[UploadFile] = File(...)):
    """Import .dif/.jdf files (or .zip packs containing them) to the library."""
    ensure_dif_repo()
    repo_dir = get_dif_repo_dir()
    added: list[str] = []
    errors: list[str] = []

    for file in files:
        filename = file.filename or "unknown"
        content = await file.read()

        if filename.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
                    for info in zf.infolist():
                        name = Path(info.filename).name
                        if (
                            name
                            and Path(name).suffix.lower() in DIF_EXTENSIONS
                            and not info.is_dir()
                        ):
                            with zf.open(info) as src, open(
                                repo_dir / name, "wb"
                            ) as dst:
                                shutil.copyfileobj(src, dst)
                            added.append(name)
            except zipfile.BadZipFile:
                errors.append(f"{filename}: invalid zip file.")
            except Exception as e:
                errors.append(f"{filename}: {e}")
        elif Path(filename).suffix.lower() in DIF_EXTENSIONS:
            try:
                with open(repo_dir / Path(filename).name, "wb") as f:
                    f.write(content)
                added.append(Path(filename).name)
            except Exception as e:
                errors.append(f"{filename}: {e}")
        else:
            errors.append(f"{filename}: unsupported file type (use .dif or .zip).")

    return {"success": True, "added": sorted(set(added)), "errors": errors}


@router.delete("/difs/{filename}")
async def delete_dif(filename: str):
    """Delete a DIF from the managed library."""
    file_path = get_dif_repo_dir() / Path(filename).name
    if file_path.exists():
        try:
            file_path.unlink()
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}
    return {"success": False, "error": "File not found in DIF library"}


# ── Spike game images (managed dir; SD images, NOT PinMAME ROMs) ───

IMAGE_EXTENSIONS = {".zip", ".raw"}


def get_spike_images_dir() -> Path:
    return Path(config.support_dir) / "spike_images"


def get_image_assignments_path() -> Path:
    return Path(config.support_dir) / "spike_image_assignments.json"


def list_spike_images(tables_meta: list[dict]) -> list[dict]:
    """Images on disk with their confirmed or suggested game assignment."""
    folder = get_spike_images_dir()
    assignments = read_image_assignments(get_image_assignments_path())
    images = []
    if folder.is_dir():
        for f in sorted(folder.iterdir()):
            if not (f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS):
                continue
            assignment = assignments.get(f.name) or {}
            suggested = {}
            if not assignment:
                suggested = (
                    spike_patch_manager.identify_image_game(f.name, tables_meta)
                    or {}
                )
            images.append(
                {
                    "name": f.name,
                    "path": str(f),
                    "size": f.stat().st_size,
                    "rom_name": assignment.get("rom_name", ""),
                    "display_name": assignment.get("display_name", ""),
                    "suggested_rom_name": suggested.get("rom_name", ""),
                    "suggested_display_name": suggested.get("display_name", ""),
                }
            )
    return images


def _image_effective_rom(image: dict) -> str:
    return image.get("rom_name") or image.get("suggested_rom_name") or ""


@router.post("/images/upload")
async def upload_image(file: UploadFile = File(...)):
    """
    Import one Spike SD image (.zip or .raw) into the managed images dir.

    Images are typically several GB, so the upload is STREAMED to disk in
    1 MB chunks (shutil.copyfileobj over the upload's spooled temp file);
    it is never read into memory.
    """
    filename = Path(file.filename or "").name
    if Path(filename).suffix.lower() not in IMAGE_EXTENSIONS:
        return {
            "success": False,
            "error": "Unsupported file type. Spike images are .zip or .raw.",
        }
    images_dir = get_spike_images_dir()
    images_dir.mkdir(parents=True, exist_ok=True)
    dest = images_dir / filename
    try:
        with open(dest, "wb") as out:
            shutil.copyfileobj(file.file, out, 1024 * 1024)
    except Exception as e:
        dest.unlink(missing_ok=True)
        return {"success": False, "error": f"Failed to save image: {e}"}
    return {"success": True, "name": filename, "size": dest.stat().st_size}


class ImageAssignRequest(BaseModel):
    image_name: str
    rom_name: str
    display_name: str = ""


@router.post("/images/assign")
async def assign_image(req: ImageAssignRequest):
    """Confirm or correct which game (ROM name) an image belongs to."""
    assignments = read_image_assignments(get_image_assignments_path())
    assignments[Path(req.image_name).name] = {
        "rom_name": req.rom_name,
        "display_name": req.display_name,
    }
    write_image_assignments(get_image_assignments_path(), assignments)
    return {"success": True}


@router.delete("/images/{filename}")
async def delete_image(filename: str):
    name = Path(filename).name
    file_path = get_spike_images_dir() / name
    removed = False
    if file_path.exists():
        try:
            file_path.unlink()
            removed = True
        except Exception as e:
            return {"success": False, "error": str(e)}
    assignments = read_image_assignments(get_image_assignments_path())
    if name in assignments:
        del assignments[name]
        write_image_assignments(get_image_assignments_path(), assignments)
    return {"success": True, "removed_file": removed}


# ── Scan / matching ─────────────────────────────────────────────────


class SpikeSettingsRequest(BaseModel):
    dif_dir: str


class PatchItem(BaseModel):
    table_id: int
    dif_name: str = ""  # empty = use the scan's matched DIF


class PatchRequest(BaseModel):
    items: List[PatchItem]
    # The patcher performs no source verification and matches are
    # name/token-based, so the UI must get an explicit confirmation from
    # the user and pass this flag; without it nothing is patched.
    confirm_unverified: bool = False


class ClearRequest(BaseModel):
    table_id: int


def _effective_status(table: dict, matched_dif: dict | None) -> str:
    recorded = table.get("spike_status") or ""
    if recorded:
        return recorded
    if matched_dif:
        return "dif_available"
    return "none"


async def build_scan() -> dict:
    """Tables + DIFs + the matching pass between them."""
    dif_files = all_dif_files()
    tables = await db.get_tables(limit=2000)

    metas = []
    for t in tables:
        rom_name = ""
        vpx_path = Path(t["folder_path"]) / t["filename"]
        if vpx_path.is_file():
            try:
                rom_name = VPXParser.detect_rom(vpx_path, vps_id=t.get("vps_id")) or ""
            except Exception as e:
                logger.debug(f"ROM detection failed for {t['filename']}: {e}")
        metas.append(
            {
                "filename": t["filename"],
                "display_name": t.get("display_name", ""),
                "rom_name": rom_name,
                "version": t.get("version", ""),
                "author": t.get("author", ""),
            }
        )

    matches, unmatched = spike_patch_manager.match_difs(metas, dif_files)
    images = list_spike_images(metas)
    image_by_rom: dict[str, dict] = {}
    for img in images:
        rom = _image_effective_rom(img)
        if rom and rom not in image_by_rom:
            image_by_rom[rom] = img

    out_tables = []
    for i, t in enumerate(tables):
        matched = matches.get(i)
        image = image_by_rom.get(metas[i]["rom_name"]) if metas[i]["rom_name"] else None
        out_tables.append(
            {
                "id": t["id"],
                "filename": t["filename"],
                "display_name": t["display_name"],
                "folder_path": t["folder_path"],
                "rom_name": metas[i]["rom_name"],
                "version": metas[i]["version"],
                "author": metas[i]["author"],
                "has_image": image is not None,
                "image_name": image["name"] if image else "",
                "status": _effective_status(t, matched),
                "matched_dif": matched["name"] if matched else "",
                "matched_dif_path": matched["path"] if matched else "",
                "match_reasons": matched["match_reasons"] if matched else [],
                "dif_path": t.get("spike_dif_path") or "",
                "patched_path": t.get("spike_patched_path") or "",
                "source_sha256": t.get("spike_source_sha256") or "",
                "source_size": t.get("spike_source_size") or 0,
                "patched_sha256": t.get("spike_patched_sha256") or "",
                "updated_at": t.get("spike_updated_at") or "",
            }
        )
    return {
        "tables": out_tables,
        "unmatched_difs": unmatched,
        "difs": dif_files,
        "images": images,
        "dif_dir": config.spike_dif_dir,
        "dif_repo_dir": str(get_dif_repo_dir()),
        "images_dir": str(get_spike_images_dir()),
    }


@router.get("/scan")
async def scan():
    return await build_scan()


@router.get("/tables")
async def list_spike_tables():
    return await build_scan()


@router.get("/difs")
async def list_difs():
    return {
        "dif_dir": config.spike_dif_dir,
        "dif_repo_dir": str(get_dif_repo_dir()),
        "difs": all_dif_files(),
    }


@router.post("/settings")
async def save_spike_settings(req: SpikeSettingsRequest):
    config.spike_dif_dir = str(Path(req.dif_dir).expanduser()) if req.dif_dir else ""
    save_config(config)
    return {"success": True, **(await build_scan())}


# ── Patch / clear ───────────────────────────────────────────────────


@router.post("/patch")
async def patch_tables(req: PatchRequest):
    """Patch the selected tables. One result entry per requested table."""
    scan = await build_scan()
    table_rows = {t["id"]: t for t in scan["tables"]}
    dif_by_name = {d["name"]: d for d in scan["difs"]}
    results = []

    for item in req.items:
        row = table_rows.get(item.table_id)
        if not row:
            results.append(
                {"table_id": item.table_id, "success": False,
                 "status": "error", "error": "Table not found.", "log": []}
            )
            continue

        name = row["display_name"]
        table = await db.get_table(item.table_id)
        vpx_path = Path(row["folder_path"]) / row["filename"]

        dif = None
        if item.dif_name:
            dif = dif_by_name.get(item.dif_name)
        if dif is None and row["matched_dif"]:
            dif = dif_by_name.get(row["matched_dif"])
        if dif is None:
            results.append(
                {"table_id": item.table_id, "display_name": name,
                 "success": False, "status": "no_dif",
                 "error": "No DIF file matches this table.", "log": []}
            )
            continue

        if not req.confirm_unverified:
            results.append(
                {"table_id": item.table_id, "display_name": name,
                 "success": False, "status": "needs_confirmation",
                 "error": "The patcher cannot verify that a DIF belongs to "
                          "this exact table release. Confirmation required.",
                 "log": []}
            )
            continue

        res = spike_patch_manager.patch_table(
            vpx_path,
            dif["path"],
            known_source_sha256=(table or {}).get("spike_source_sha256") or "",
            known_patched_sha256=(table or {}).get("spike_patched_sha256") or "",
        )
        if res["status"] in ("patched", "already_patched"):
            await db.update_spike_state(
                item.table_id, "patched",
                dif_path=dif["path"],
                source_sha256=res["source_sha256"],
                source_size=res["source_size"],
                patched_path=res["patched_path"],
                patched_sha256=res["patched_sha256"],
            )
        elif res["status"] in ("conflict", "error"):
            await db.update_spike_state(
                item.table_id,
                "mismatch" if res["status"] == "conflict" else "error",
                dif_path=dif["path"],
                source_sha256=res["source_sha256"],
                source_size=res["source_size"],
            )
        res["table_id"] = item.table_id
        res["display_name"] = name
        results.append(res)

    return {"results": results}


@router.post("/clear")
async def clear_spike(req: ClearRequest):
    """Remove a table's patched copy and reset its Spike state."""
    table = await db.get_table(req.table_id)
    if not table:
        return {"success": False, "error": "Table not found."}
    removed = False
    patched_path = table.get("spike_patched_path") or ""
    if patched_path:
        removed = spike_patch_manager.clear_patched(patched_path)
    await db.clear_spike_state(req.table_id)
    return {"success": True, "removed_file": removed}
