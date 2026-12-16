from __future__ import annotations

import os
import shutil

"""
File upload router — VPinFE-style table import with individual typed file fields.
Each file type has its own upload endpoint for proper routing into the
self-contained table folder structure.

Table folder structure:
  Table Name (Manufacturer Year)/
  ├── Table Name.vpx
  ├── Table Name.directb2s
  ├── Table Name.vbs
  ├── Table Name.ini
  ├── music/
  ├── pupvideos/
  ├── medias/           (wheel.png, bg.png, table.png, table.mp4, etc.)
  └── pinmame/
      ├── roms/
      ├── altcolor/
      ├── altsound/
      ├── nvram/
      ├── ini/
      └── cfg/
"""
import io
import logging
import tempfile
import zipfile
from pathlib import Path
from typing import List, Optional, Union

# pyrefly: ignore [missing-import]
from fastapi import APIRouter, BackgroundTasks, File, Form, UploadFile, HTTPException, Request

from backend.core.config import config
from backend.core.display_utils import get_effective_rotation
from backend.services.vps_matcher import vps_matcher

# Optional archive support
try:
    # pyrefly: ignore [missing-import]
    import py7zr
except ImportError:
    py7zr = None

try:
    # pyrefly: ignore [missing-import]
    import patoolib
except ImportError:
    patoolib = None

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/upload", tags=["upload"])


def _sanitize_folder_name(name: str) -> str:
    """Remove characters that are invalid in folder names."""
    return "".join(c for c in name if c not in '<>:"/\\|?*')


def _safe_relative_parts(rel_path: str) -> tuple[str, ...]:
    """Strip root/drive/traversal segments from an uploaded relative path."""
    cleaned = rel_path.replace("\\", "/")
    parts = [p for p in Path(cleaned).parts if p not in ("", "/", "\\", ".", "..")]
    return tuple(parts)


def _safe_extract_zip(zf: zipfile.ZipFile, dest: Path) -> None:
    """Validate all zip members stay within dest (prevent Zip Slip) then extract."""
    dest_resolved = dest.resolve()
    for member in zf.infolist():
        norm_name = member.filename.replace("\\", "/")
        target = (dest_resolved / norm_name).resolve()
        if target != dest_resolved and not target.is_relative_to(dest_resolved):
            raise ValueError(f"Unsafe zip member path: {member.filename}")
    zf.extractall(dest)


def _cleanup_staged(path: Path) -> None:
    """Remove a staged upload file and its temp directory (if we created it)."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    parent = path.parent
    if parent.name.startswith("vpx-upload-"):
        try:
            parent.rmdir()
        except OSError:
            pass


async def _stage_upload(upload) -> Path | None:
    """Write an UploadFile to a temp staging file, in chunks.

    Preserves the upload's basename inside a private temp directory so
    filename-based classifiers (such as Stern SD-image detection) see
    the real name. The caller owns the returned file and must clean it
    up via :func:`_cleanup_staged` when done.
    """
    import tempfile

    safe_name = Path(upload.filename or "upload.bin").name or "upload.bin"
    tmp_dir = Path(tempfile.mkdtemp(prefix="vpx-upload-"))
    staged = tmp_dir / safe_name
    try:
        with open(staged, "wb") as out:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
    except Exception as e:
        logger.error(f"Failed to stage upload {upload.filename}: {e}")
        _cleanup_staged(staged)
        return None
    return staged


def _stage_bytes(content: bytes, filename: str) -> Path | None:
    """Write already-read bytes to a temp staging file (see _stage_upload)."""
    import tempfile

    safe_name = Path(filename or "upload.bin").name or "upload.bin"
    tmp_dir = Path(tempfile.mkdtemp(prefix="vpx-upload-"))
    staged = tmp_dir / safe_name
    try:
        with open(staged, "wb") as out:
            out.write(content)
    except Exception as e:
        logger.error(f"Failed to stage {filename}: {e}")
        _cleanup_staged(staged)
        return None
    return staged


async def _run_spike_pipeline_if_game_code(
    table_dir: Path, candidate_paths, staged_paths=()
):
    """Run the Spike pipeline when a candidate file is Stern game code.

    ``candidate_paths`` are files already saved in the table folder;
    ``staged_paths`` are upload staging copies (SD-card images) that
    the pipeline processes in place — they are never filed into the
    library, and they are unlinked here when processing ends, whether
    the pipeline succeeded, failed, or rejected them. Only the
    pipeline's result record (and any built set) is retained.

    Returns the pipeline result dict, an error record if the pipeline
    itself raised, or None when none of the files is a built set zip
    or an SD-card image. Never raises: a Spike failure must not fail
    the surrounding upload.
    """
    import asyncio

    from backend.services import spike_service

    staged_paths = [Path(p) for p in staged_paths]
    try:
        has_game_code = any(
            Path(p).is_file()
            and spike_service.inspect_spike_file(p)["kind"]
            in ("set_zip", "sd_image")
            for p in list(candidate_paths) + staged_paths
        )
        if not has_game_code:
            return None
        return await asyncio.to_thread(
            spike_service.run_spike_pipeline,
            str(table_dir),
            [str(p) for p in staged_paths],
        )
    except Exception as e:
        logger.error(f"Spike pipeline failed during upload: {e}")
        return {"ran": True, "success": False, "error": str(e)}
    finally:
        for p in staged_paths:
            _cleanup_staged(p)


def _ensure_table_subfolders(table_dir: Path):
    """Pre-create the standard self-contained table structure."""
    for sub in [
        "music",
        "pupvideos",
        "medias",
        "pinmame/roms",
        "pinmame/altcolor",
        "pinmame/altsound",
        "pinmame/nvram",
        "pinmame/cfg",
    ]:
        (table_dir / sub).mkdir(parents=True, exist_ok=True)


@router.get("/import-nvram")
async def import_nvram(name: str):
    """Fetch an NVRAM file from the master repository to be used in an upload slot."""
    nvram_repo_dir = Path(config.support_dir) / "nvrams"
    if not nvram_repo_dir.exists():
        raise HTTPException(status_code=404, detail="NVRAM repository not found")

    safe_name = Path(name).name
    if not safe_name or safe_name != name or any(c in safe_name for c in "*?["):
        raise HTTPException(status_code=400, detail="Invalid NVRAM filename")

    # Search recursively for the exact filename
    target_file = next(
        (f for f in nvram_repo_dir.rglob("*") if f.is_file() and f.name == safe_name),
        None,
    )
    if not target_file or not target_file.resolve().is_relative_to(nvram_repo_dir.resolve()):
        raise HTTPException(
            status_code=404, detail=f"NVRAM {safe_name} not found in repository"
        )

    # pyrefly: ignore [missing-import]
    from fastapi.responses import FileResponse

    return FileResponse(
        target_file, media_type="application/octet-stream", filename=safe_name
    )


@router.post("/parse-vpx")
async def parse_vpx(
    vpx_file: UploadFile = File(...), vps_id: Optional[str] = Form(None)
):
    """Parse a .vpx file to extract expected ROMs before import."""
    import tempfile

    from backend.services.vpx_parser import VPXParser

    with tempfile.NamedTemporaryFile(delete=False, suffix=".vpx") as tmp:
        content = await vpx_file.read()
        tmp.write(content)
        tmp_path = tmp.name

    try:
        roms = VPXParser.process_vpx_table(
            tmp_path, extract_sidecar=False, vps_id=vps_id
        )
        logger.info(
            f"Analyzed VPX {vpx_file.filename} (VPS: {vps_id}), found ROMs: {roms}"
        )

        # Check master NVRAM repo for matching files (recursive search)
        nvram_repo_dir = Path(config.support_dir) / "nvrams"
        matched_nvram = []
        if nvram_repo_dir.exists():
            # Index all files in the repo for fast lookup
            all_repo_files = {
                f.name.lower(): f.name
                for f in nvram_repo_dir.rglob("*.nv")
                if f.is_file()
            }

            for rom_obj in roms:
                rom_name = (
                    rom_obj.get("version") if isinstance(rom_obj, dict) else rom_obj
                )
                if not rom_name:
                    continue

                nv_key = f"{rom_name.lower()}.nv"
                if nv_key in all_repo_files:
                    matched_nvram.append(all_repo_files[nv_key])

        # NEW: Check for auto-patch via VBS Manager
        vbs_sidecar = Path(tmp_path).with_suffix(".vbs")
        patch_info = None

        from backend.services.vbs_manager import vbs_manager

        extract_result = await vbs_manager.extract_vbs(Path(tmp_path))

        if extract_result.get("success") and vbs_sidecar.exists():
            vbs_hash = vbs_manager.calculate_vbs_hash(vbs_sidecar)
            if vbs_hash:
                hashes = await vbs_manager.get_patch_hashes()
                # Find original hash match
                patch_entry = next(
                    (item for item in hashes if item.get("sha256") == vbs_hash), None
                )
                if patch_entry and patch_entry.get("patched", {}).get("url"):
                    patch_info = {
                        "vbs_hash": vbs_hash,
                        "patch_url": patch_entry["patched"]["url"],
                    }
            if vbs_sidecar.exists():
                try:
                    vbs_sidecar.unlink()  # Clean up extracted sidecar
                except FileNotFoundError:
                    pass

        # NEW: Check for AltColors via VPS
        altcolors = []
        if vps_id:
            from backend.services.vps_matcher import vps_matcher

            altcolors = vps_matcher.get_altcolors_by_vps_id(vps_id)

        # Spike/VPMU: what set (and SD image) this table's script needs,
        # plus the index of known sets. Never fail the parse over this.
        spike_expected = None
        spike_index = []
        try:
            from backend.services import spike_service
            from backend.services.spike import set_builder as spike_set_builder

            script_text = spike_service.extract_script(tmp_path)
            spike_expected = spike_service.expected_for_script(script_text)
            spike_index = spike_set_builder.sets_index()
        except Exception as e:
            logger.warning(f"Spike: parse-vpx spike check failed: {e}")

        return {
            "success": True,
            "roms": roms,
            "altcolors": altcolors,
            "nvram": matched_nvram,
            "patch_info": patch_info,
            "spike_expected": spike_expected,
            "spike_index": spike_index,
        }
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


@router.post("/import-table")
async def import_table(
    background_tasks: BackgroundTasks,
    table_name: str = Form(...),
    manufacturer: str = Form(""),
    year: str = Form(""),
    vps_id: str = Form(""),
    table_type: str = Form(""),
    vps_version: str = Form(""),
    vps_table_url: str = Form(""),
    ipdb_id: str = Form(""),
    vpx_file: UploadFile = File(...),
    directb2s_file: Optional[UploadFile] = File(None),
    rom_files: List[UploadFile] = File([]),
    puppack_file: Union[UploadFile, List[UploadFile], None] = File(None),
    flexdmd_file: Union[UploadFile, List[UploadFile], None] = File(None),
    music_file: Union[UploadFile, List[UploadFile], None] = File(None),
    altsound_file: Union[UploadFile, List[UploadFile], None] = File(None),
    altcolor_file: Union[UploadFile, List[UploadFile], None] = File(None),
    vbs_file: Optional[UploadFile] = File(None),
    ini_file: Optional[UploadFile] = File(None),
    nvram_files: Optional[str] = Form(None),
    uploaded_nvram_files: List[UploadFile] = File([]),
    auto_scrape: bool = Form(False),
):
    """
    Import a new table with all associated files in one operation.
    Creates the folder structure and routes each file to its correct location.
    """
    # 1. Standardize metadata from VPS if ID provided (Authoritative 100% match logic)
    if vps_id:
        vps_entry = vps_matcher.get_entry(vps_id)
        if vps_entry:
            table_name = vps_entry.get("name") or table_name
            manufacturer = vps_entry.get("manufacturer") or manufacturer
            year = str(vps_entry.get("year", "")) or year
            logger.info(
                f"VPIN-MANAGER: Using authoritative VPS metadata for ID {vps_id}: {table_name} ({manufacturer} {year})"
            )
    import backend.core.database as db
    from backend.services.table_file_service import TableFileService

    tables_dir = config.expanded_tables_dir
    tables_dir.mkdir(parents=True, exist_ok=True)

    # Build standardized name
    standard_name = TableFileService.get_standard_name(table_name, manufacturer, year)
    folder_name = standard_name
    table_dir = tables_dir / folder_name

    if table_dir.exists():
        return {
            "success": False,
            "error": f"Folder already exists: {folder_name}",
            "folder": folder_name,
        }

    _ensure_table_subfolders(table_dir)

    results = []

    # 1. VPX file (required) — save to table root with standardized name
    vpx_content = await vpx_file.read()
    new_vpx_filename = f"{standard_name}.vpx"
    vpx_target = table_dir / new_vpx_filename
    with open(vpx_target, "wb") as f:
        f.write(vpx_content)
    results.append(
        {"type": "vpx", "file": new_vpx_filename, "destination": str(vpx_target)}
    )

    # 2. DirectB2S (optional) — save to table root with standardized name
    if directb2s_file and directb2s_file.filename:
        b2s_content = await directb2s_file.read()
        if b2s_content:
            ext = Path(directb2s_file.filename).suffix
            new_b2s_filename = f"{standard_name}{ext}"
            b2s_target = table_dir / new_b2s_filename
            with open(b2s_target, "wb") as f:
                f.write(b2s_content)
            results.append(
                {
                    "type": "backglass",
                    "file": new_b2s_filename,
                    "destination": str(b2s_target),
                }
            )

    # 3. ROMs (optional) — save to pinmame/roms/. Each file is staged
    # first so a Stern SD-card image can be special-cased: images are
    # processed from staging by the Spike pipeline (step 12) and are
    # never filed into the library — only the built set is kept.
    staged_images = []
    try:
        for rf in rom_files:
            if rf and rf.filename:
                staged = await _stage_upload(rf)
                if staged is None:
                    continue
                kind = None
                try:
                    from backend.services import spike_service

                    kind = spike_service.inspect_spike_file(staged)["kind"]
                except Exception:
                    kind = None
                if kind == "sd_image":
                    staged_images.append(staged)
                    results.append(
                        {
                            "type": "rom",
                            "file": rf.filename,
                            "destination": None,
                            "spike_staging": True,
                        }
                    )
                else:
                    rom_target = table_dir / "pinmame" / "roms" / rf.filename
                    rom_target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(staged, rom_target)
                    _cleanup_staged(staged)
                    results.append(
                        {"type": "rom", "file": rf.filename, "destination": str(rom_target)}
                    )

        # 4. PUP Pack (optional) — extract or save loose files
        if puppack_file:
            pup_dest = table_dir / "pupvideos"
            result = await _process_slot_media(puppack_file, pup_dest, "PUP Pack")
            results.append(result)

        if flexdmd_file:
            flexdmd_dest = table_dir
            result = await _process_slot_media(flexdmd_file, flexdmd_dest, "FlexDMD")
            results.append(result)

        # 5. Music (optional) — extract or save loose files
        if music_file:
            music_dest = table_dir / "music"
            result = await _process_slot_media(music_file, music_dest, "Music")
            results.append(result)

        # 6. AltSound (optional) — extract or save loose files
        if altsound_file:
            altsound_dest = table_dir / "pinmame" / "altsound"
            result = await _process_slot_media(altsound_file, altsound_dest, "AltSound")
            results.append(result)

        # 7. AltColor (optional) — save to pinmame/altcolor/ with potential rom-specific subfolder
        if altcolor_file:
            # Determine if we should use a rom-specific subfolder
            # Priority: 1. User manual upload filename base, 2. First detected ROM name
            altcolor_base_dest = table_dir / "pinmame" / "altcolor"

            # If we have a rom from detection or VPS, use it as a subfolder for better isolation
            rom_subfolder = ""
            if rom_files and rom_files[0].filename:
                rom_subfolder = Path(rom_files[0].filename).stem
            elif rom_files and isinstance(rom_files, list) and len(rom_files) > 0:
                rom_subfolder = Path(rom_files[0].filename).stem
            elif results:
                # Try to find a rom result
                rom_res = next((r for r in results if r["type"] == "rom"), None)
                if rom_res:
                    rom_subfolder = Path(rom_res["file"]).stem

            # Fallback to VPS rom version if available
            if not rom_subfolder and rom_files:
                # This is a bit complex, let's keep it simple for now:
                # Use pinmame/altcolor/<filename_stem> if it's a single file,
                # or pinmame/altcolor/ if it's a zip.
                pass

            result = await _process_slot_media(
                altcolor_file, altcolor_base_dest, "AltColor", wrap_in_subfolder=True
            )
            results.append(result)

        # 8. Sidecar Files (optional)
        if vbs_file and vbs_file.filename:
            vbs_content = await vbs_file.read()
            target = table_dir / f"{standard_name}.vbs"
            with open(target, "wb") as f:
                f.write(vbs_content)
            results.append(
                {"type": "vbs_override", "status": "saved", "destination": str(target)}
            )

        if ini_file and ini_file.filename:
            ini_content = await ini_file.read()
            target = table_dir / f"{standard_name}.ini"
            with open(target, "wb") as f:
                f.write(ini_content)
            results.append({"type": "ini", "status": "saved", "destination": str(target)})
            # Extra safety: wipe out any orphaned pinmame/ini subfolder if it was created
            old_ini_dir = table_dir / "pinmame" / "ini"
            if old_ini_dir.exists():
                shutil.rmtree(old_ini_dir)
        else:
            # Auto-generate Smart Auto-Fit INI on first upload
            try:
                rotation = get_effective_rotation(config.master_orientation)
                ini_lines = [
                    "[Player]",
                    f"Rotation = {rotation}",
                    "CabinetAutofitMode = 1",
                    "CabinetAutofitPos = 0.1",
                ]
                target = table_dir / f"{standard_name}.ini"
                with open(target, "w", encoding="utf-8") as f:
                    f.write("\n".join(ini_lines) + "\n")
                results.append({"type": "ini", "status": "auto-generated", "destination": str(target)})
            except Exception as e:
                logger.error(f"Failed to auto-generate INI during import: {e}")

        # 8. NVRAM files (optional) — copy from master repo or save uploaded files to pinmame/nvram/

        nvram_dest = table_dir / "pinmame" / "nvram"

        if nvram_files:
            nv_list = [f.strip() for f in nvram_files.split(",") if f.strip()]
            nvram_repo_dir = Path(config.support_dir) / "nvrams"
            nvram_dest.mkdir(parents=True, exist_ok=True)
            repo_index = (
                {f.name.lower(): f for f in nvram_repo_dir.rglob("*.nv") if f.is_file()}
                if nvram_repo_dir.exists()
                else {}
            )
            for nv in nv_list:
                safe_nv = Path(nv).name
                if not safe_nv or safe_nv != nv:
                    continue
                source = nvram_repo_dir / safe_nv
                if not source.exists():
                    source = repo_index.get(safe_nv.lower())
                if source and source.is_file():
                    target = nvram_dest / safe_nv
                    shutil.copy2(source, target)
                    results.append(
                        {"type": "nvram", "file": safe_nv, "destination": str(target)}
                    )

        for file in uploaded_nvram_files:
            if file and file.filename:
                content = await file.read()
                if content:
                    nvram_dest.mkdir(parents=True, exist_ok=True)
                    target = nvram_dest / file.filename
                    with open(target, "wb") as f:
                        f.write(content)
                    results.append(
                        {"type": "nvram", "file": file.filename, "destination": str(target)}
                    )

        # Extract internal metadata from the saved VPX file
        from backend.services.vpx_parser import VPXParser

        meta = VPXParser.get_metadata(vpx_target)
        vbs_hash = VPXParser.get_vbs_hash(vpx_target)

        # 9. Robustly extract VBS using VPinballX
        from backend.services.vbs_manager import vbs_manager

        # Only auto-extract if a manual VBS wasn't uploaded
        if not vbs_file:
            await vbs_manager.extract_vbs(vpx_target)
        else:
            logger.info(
                f"Skipping VBS extraction, using uploaded override for {new_vpx_filename}"
            )

        # 10. Process VPX table for ROM detection (will read from the new .vbs file)
        VPXParser.process_vpx_table(vpx_target, extract_sidecar=False, vps_id=vps_id)

        # Persist to database
        display_name_to_save = table_name or meta.get("display_name")
        table_id = await db.upsert_table(
            {
                "display_name": display_name_to_save,
                "filename": new_vpx_filename,
                "manufacturer": manufacturer,
                "year": year,
                "vps_id": vps_id,
                "table_type": table_type,
                "vps_version": vps_version,
                "vps_table_url": vps_table_url,
                "ipdb_id": ipdb_id,
                "version": meta["version"] or vps_version,
                "author": meta["author"],
                "folder_path": str(table_dir),
                "has_b2s": 1 if directb2s_file else 0,
                "has_rom": 1 if rom_files else 0,
                "has_pup": 1 if puppack_file else 0,
                "has_altcolor": 1 if altcolor_file else 0,
                "has_altsound": 1 if altsound_file else 0,
                "has_music": 1 if music_file else 0,
                "vbs_hash": vbs_hash,
            }
        )

        # 10. If a PuP Pack was uploaded, ensure VBS and INI are configured for it
        if puppack_file:
            from backend.services.puppack.manager import pup_pack_manager
            await pup_pack_manager.ensure_vbs_and_ini(table_dir, new_vpx_filename)

        # Ensure the physical folder and files are perfectly standardized to the chosen metadata
        from backend.services.table_file_service import TableFileService
        await TableFileService.standardize_names(table_id)

        # Check if a FlexDMD folder was imported, and patch the ini if so
        if flexdmd_file:
            from backend.routers.ini_manager import apply_flexdmd_patch
            ini_path = (table_dir / new_vpx_filename).with_suffix(".ini")
            if ini_path.exists():
                apply_flexdmd_patch(ini_path, table_dir, new_vpx_filename)

        # 11. Optional: Auto-scrape media (blocking if requested)
        scrape_result = None
        if auto_scrape:
            from backend.services.scraper_service import trigger_media_download

            table_updated = await db.get_table(table_id)
            scrape_result = await trigger_media_download(
                table_id=table_id,
                vps_id=vps_id,
                table_name=table_updated["display_name"],
                filename=table_updated["filename"],
                missing_only=True,
            )
        
            # Persist downloaded files into the media table
            if scrape_result.get("success") and scrape_result.get("downloaded"):
                for dl_item in scrape_result["downloaded"]:
                    cat = dl_item.get("type")
                    path = dl_item.get("path")
                    if cat and path:
                        try:
                            await db.upsert_media(table_id, cat, path)
                        except Exception as db_err:
                            logger.error(f"Failed to persist media [{cat}] during import: {db_err}")

        # Spike: if Stern game code (a built set zip or an SD-card image)
        # came in with the ROMs, run the pipeline on the finished folder.
        rom_paths = [
            Path(r["destination"])
            for r in results
            if r.get("type") == "rom" and r.get("destination")
        ]
        if not rom_paths:
            for folder in (table_dir, table_dir / "pinmame" / "roms"):
                if folder.is_dir():
                    rom_paths.extend(
                        p
                        for p in folder.iterdir()
                        if p.is_file() and p.suffix.lower() in (".zip", ".raw")
                    )
        spike_pipeline = await _run_spike_pipeline_if_game_code(
            table_dir, rom_paths, staged_images
        )

        return {
            "success": True,
            "id": table_id,
            "folder": folder_name,
            "path": str(table_dir),
            "results": results,
            "scraped": scrape_result,
            "spike_pipeline": spike_pipeline,
        }
    finally:
        for p in staged_images:
            _cleanup_staged(p)


@router.post("/file-to-table/{table_id}")
async def upload_file_to_table(
    table_id: int,
    request: Request,
    file_type: str = Form(...),
    file: UploadFile = File(...),
):
    """
    Upload a single file to an existing table's folder.
    Handles 'safe replacement' by deleting or wiping existing content first.
    """

    import backend.core.database as db

    table = await db.get_table(table_id)
    if not table:
        return {"success": False, "error": "Table not found"}

    table_dir = Path(table["folder_path"])
    if not table_dir.exists():
        return {"success": False, "error": f"Table folder not found: {table_dir}"}

    filename = file.filename or "unknown"
    ext = Path(filename).suffix.lower()

    # Spike special case: stream ROM uploads directly to a staging file
    # (never loading multi-GB Stern SD-card images into RAM). An SD
    # image is processed from staging and never filed into the library;
    # any other ROM zip is moved into pinmame/roms without buffering in
    # memory.
    if file_type == "rom":
        staged = await _stage_upload(file)
        if staged is None:
            return {"success": False, "error": f"Failed to stage upload {filename}"}
        is_image = False
        try:
            from backend.services import spike_service

            is_image = (
                spike_service.inspect_spike_file(staged)["kind"] == "sd_image"
            )
        except Exception:
            is_image = False
        if is_image:
            spike_pipeline = await _run_spike_pipeline_if_game_code(
                table_dir, [], [staged]
            )
            roms_dir = table_dir / "pinmame" / "roms"
            if roms_dir.is_dir() and any(roms_dir.glob("*.zip")):
                await db.upsert_table(
                    {"filename": table["filename"], "has_rom": 1}
                )
            return {
                "success": True,
                "type": file_type,
                "file": filename,
                "destination": None,
                "spike_pipeline": spike_pipeline,
                "note": (
                    "SD-card image processed from staging; it was "
                    "not saved to the library. Only the built set "
                    "was kept."
                ),
            }
        target = table_dir / "pinmame" / "roms" / Path(filename).name
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if target.exists():
                target.unlink()
            shutil.copyfile(staged, target)
        finally:
            _cleanup_staged(staged)
        await db.upsert_table({"filename": table["filename"], "has_rom": 1})
        response = {
            "success": True,
            "type": file_type,
            "file": filename,
            "destination": str(target),
        }
        spike_pipeline = await _run_spike_pipeline_if_game_code(table_dir, [target])
        if spike_pipeline is not None:
            response["spike_pipeline"] = spike_pipeline
        return response

    content = await file.read()

    # Route based on file_type with replacement logic
    # Use standardized name as base if possible
    base_name = Path(table["filename"]).stem

    # Update-over-conversion: a replacement .vpx for a converted table
    # supersedes the previous converted copy AND its stored original.
    supersede_stored_original = False
    if file_type == "vpx":
        try:
            from backend.services import spike_service

            supersede_stored_original = (
                spike_service._stored_original(table_dir) is not None
            )
        except Exception:
            supersede_stored_original = False

    if file_type == "vpx":
        target = table_dir / f"{base_name}.vpx"
        if target.exists():
            target.unlink()
        # Clean up any legacy (VPMU)-suffixed table copy when replacing.
        for old_vpx in table_dir.glob("*.vpx"):
            if "(vpmu)" in old_vpx.stem.lower():
                try:
                    old_vpx.unlink()
                except Exception:
                    pass
        # Delete any existing .vbs files to ensure clean state if replacing table
        for old_vbs in table_dir.glob("*.vbs"):
            try:
                old_vbs.unlink()
            except Exception:
                pass

    elif file_type == "backglass":
        # Delete ANY existing .directb2s first
        for old in table_dir.glob("*.directb2s"):
            old.unlink()
        target = table_dir / f"{base_name}{ext}"
        await db.upsert_table({"filename": table["filename"], "has_b2s": 1})

    elif file_type == "rom":
        target = table_dir / "pinmame" / "roms" / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        await db.upsert_table({"filename": table["filename"], "has_rom": 1})

    elif file_type == "puppack":
        dest = table_dir / "pupvideos"
        if ext in [".zip", ".rar", ".7z"]:
            res = await _extract_archive_safely(content, filename, dest, "PUP Pack", wipe=True)
            if res.get("success"):
                from backend.services.puppack.manager import pup_pack_manager
                await pup_pack_manager.ensure_vbs_and_ini(table_dir, table["filename"])
            return res
        else:
            from urllib.parse import unquote
            # Reconstruct folder from loose file drops
            rel_path = unquote(request.headers.get("x-webkit-relative-path", "")) or file.filename

            # If the user dropped a folder called "pupvideos", strip it so it doesn't double-nest
            parts = _safe_relative_parts(rel_path or filename)
            if len(parts) > 0 and parts[0].lower() == "pupvideos":
                parts = parts[1:]

            if len(parts) > 0:
                target_dest = dest / Path(*parts)
            else:
                target_dest = dest / Path(filename).name

            target_dest.parent.mkdir(parents=True, exist_ok=True)
            with open(target_dest, "wb") as f:
                f.write(content)

            from backend.services.puppack.manager import pup_pack_manager
            await pup_pack_manager.ensure_vbs_and_ini(table_dir, table["filename"])

            return {
                "success": True,
                "type": file_type,
                "file": filename,
                "destination": str(target_dest),
            }

    elif file_type == "flexdmd":
        dest = table_dir
        if ext in [".zip", ".rar", ".7z"]:
            res = await _extract_archive_safely(content, filename, dest, "FlexDMD", wipe=True)
            if res.get("success"):
                from backend.routers.ini_manager import apply_flexdmd_patch
                ini_path = (table_dir / table["filename"]).with_suffix(".ini")
                if ini_path.exists():
                    apply_flexdmd_patch(ini_path, table_dir, table["filename"])
            return res
        else:
            from urllib.parse import unquote
            rel_path = unquote(request.headers.get("x-webkit-relative-path", "")) or file.filename
            parts = _safe_relative_parts(rel_path or filename)
            if len(parts) > 0 and parts[0] == dest.name:
                parts = parts[1:]

            if len(parts) > 0:
                target_dest = dest / Path(*parts)
            else:
                target_dest = dest / Path(filename).name

            target_dest.parent.mkdir(parents=True, exist_ok=True)
            with open(target_dest, "wb") as f:
                f.write(content)

            from backend.routers.ini_manager import apply_flexdmd_patch
            ini_path = (table_dir / table["filename"]).with_suffix(".ini")
            if ini_path.exists():
                apply_flexdmd_patch(ini_path, table_dir, table["filename"])

            return {
                "success": True,
                "type": file_type,
                "file": filename,
                "destination": str(target_dest),
            }

    elif file_type == "music":
        dest = table_dir / "music"
        if ext == ".zip":
            return await _extract_archive_safely(content, filename, dest, "Music", wipe=True)
        else:
            target = dest / Path(filename).name
            target.parent.mkdir(parents=True, exist_ok=True)

    elif file_type == "altsound":
        dest = table_dir / "pinmame" / "altsound"
        if ext == ".zip":
            return await _extract_archive_safely(content, filename, dest, "AltSound", wipe=True)
        else:
            from urllib.parse import unquote
            rel_path = unquote(request.headers.get("x-webkit-relative-path", "")) or filename
            parts = _safe_relative_parts(rel_path or filename)
            if len(parts) > 0 and parts[0] == dest.name:
                parts = parts[1:]
            
            target = dest / Path(*parts) if len(parts) > 0 else dest / Path(filename).name
            target.parent.mkdir(parents=True, exist_ok=True)

    elif file_type == "altcolor":
        dest = table_dir / "pinmame" / "altcolor"
        if ext == ".zip":
            return await _extract_archive_safely(content, filename, dest, "AltColor", wipe=True)
        else:
            from urllib.parse import unquote
            rel_path = unquote(request.headers.get("x-webkit-relative-path", "")) or filename
            parts = _safe_relative_parts(rel_path or filename)
            
            # If the folder name was included in the path, try to handle it.
            # But for AltColor, we often WANT the folder name (the ROM name).
            if len(parts) > 1:
                # If it's a folder upload, parts might be ['romname', 'file.cRZ']
                target = dest / Path(*parts)
            else:
                # Single file upload via Choose File - wrap in stem folder for Serum compatibility
                safe_name = Path(filename).name
                rom_name = Path(safe_name).stem
                target = dest / rom_name / safe_name
                
            target.parent.mkdir(parents=True, exist_ok=True)

    elif file_type == "vbs":
        target = table_dir / f"{base_name}.vbs"
        if target.exists():
            target.unlink()

    elif file_type == "ini":
        target = table_dir / f"{base_name}.ini"
        if target.exists():
            target.unlink()

    elif file_type == "nvram":
        target = table_dir / "pinmame" / "nvram" / filename
        target.parent.mkdir(parents=True, exist_ok=True)

    elif file_type.startswith("media_"):
        media_name_map = {
            "media_wheel": "wheel",
            "media_backglass": "bg",
            "media_playfield": "table",
            "media_table_video": "table",
            "media_dmd": "dmd",
            "media_audio": "audio",
            "media_cab": "cab",
            "media_flyer": "flyer",
            "media_realdmd": "realdmd",
        }
        media_base = media_name_map.get(file_type, file_type.replace("media_", ""))
        target = table_dir / "medias" / f"{media_base}{ext}"
        target.parent.mkdir(parents=True, exist_ok=True)
        # Delete existing media of same base name and compatible media category
        # (media_playfield and media_table_video share base name "table"!).
        video_exts = {".mp4", ".webm", ".avi", ".mkv", ".mov"}
        audio_exts = {".mp3", ".ogg", ".wav"}
        for old in target.parent.glob(f"{media_base}.*"):
            if not old.is_file():
                continue
            old_ext = old.suffix.lower()
            if file_type == "media_table_video" and old_ext not in video_exts:
                continue
            if file_type == "media_playfield" and old_ext in video_exts:
                continue
            if file_type == "media_audio" and old_ext not in audio_exts:
                continue
            old.unlink()
    else:
        return {"success": False, "error": f"Unknown file type: {file_type}"}

    with open(target, "wb") as f:
        f.write(content)

    if file_type == "vpx":
        from backend.services.vbs_manager import vbs_manager

        await vbs_manager.extract_vbs(target)
        from backend.services.vpx_parser import VPXParser

        VPXParser.process_vpx_table(target, extract_sidecar=False)

    elif file_type == "flexdmd":
        # Automatically apply FlexDMD INI patching when a FlexDMD folder is updated
        from backend.routers.ini_manager import apply_flexdmd_patch
        ini_path = (table_dir / table["filename"]).with_suffix(".ini")
        if ini_path.exists():
            apply_flexdmd_patch(ini_path, table_dir, table["filename"])

    response = {
        "success": True,
        "type": file_type,
        "file": filename,
        "destination": str(target),
    }

    # Spike: a saved set zip / SD image triggers the pipeline. A
    # replacement .vpx for a converted table instead supersedes the
    # stored original and runs the pipeline so the new upload is
    # converted fresh.
    if supersede_stored_original:
        import asyncio

        from backend.services import spike_service

        spike_service.supersede_conversion(table_dir)
        try:
            spike_pipeline = await asyncio.to_thread(
                spike_service.run_spike_pipeline, str(table_dir)
            )
        except Exception as e:
            logger.error(f"Spike pipeline failed after table update: {e}")
            spike_pipeline = {"ran": True, "success": False, "error": str(e)}
        response["spike_pipeline"] = spike_pipeline
        response["superseded_conversion"] = True
    else:
        spike_pipeline = await _run_spike_pipeline_if_game_code(table_dir, [target])
        if spike_pipeline is not None:
            response["spike_pipeline"] = spike_pipeline

    return response


async def _process_slot_media(
    file_input: Union[UploadFile, List[UploadFile]],
    dest: Path,
    label: str,
    wrap_in_subfolder: bool = False,
) -> dict:
    """Helper to process a slot that can be either an archive or a list of loose files."""
    if isinstance(file_input, list):
        if not file_input:
            return {"type": label.lower().replace(" ", "_"), "status": "skipped"}
            
        # If it's exactly one file and it's an archive, extract it instead of saving loose
        if len(file_input) == 1 and file_input[0].filename:
            first_file = file_input[0]
            ext = Path(first_file.filename).suffix.lower()
            if ext in [".zip", ".7z", ".rar"]:
                content = await first_file.read()
                return await _extract_archive_safely(
                    content, first_file.filename, dest, label, wipe=True
                )

        # Multiple loose files
        dest.mkdir(parents=True, exist_ok=True)
        count = 0
        for f in file_input:
            if not f.filename:
                continue
            content = await f.read()

            target_dest = dest
            if wrap_in_subfolder:
                # Use filename stem as subfolder
                target_dest = dest / Path(f.filename).stem
                target_dest.mkdir(parents=True, exist_ok=True)

            with open(target_dest / f.filename, "wb") as out:
                out.write(content)
            count += 1
        return {
            "type": label.lower().replace(" ", "_"),
            "status": f"saved_{count}_files",
            "destination": str(dest),
        }

    # Single item (UploadFile)
    if not file_input.filename:
        return {"type": label.lower().replace(" ", "_"), "status": "skipped"}

    ext = Path(file_input.filename).suffix.lower()
    content = await file_input.read()

    # If it's a common archive, extract it
    if ext in [".zip", ".7z", ".rar"]:
        return await _extract_archive_safely(
            content, file_input.filename, dest, label, wipe=True
        )

    # Otherwise, it's a single loose file
    target_dest = dest
    if wrap_in_subfolder:
        target_dest = dest / Path(file_input.filename).stem

    target_dest.mkdir(parents=True, exist_ok=True)
    target = target_dest / file_input.filename
    with open(target, "wb") as f:
        f.write(content)
    return {
        "type": label.lower().replace(" ", "_"),
        "status": "saved_file",
        "destination": str(target),
    }


async def _extract_archive_safely(
    content: bytes, filename: str, dest: Path, label: str, wipe: bool = False
) -> dict:
    """Extract a zip, 7z, or rar file to the destination, optionally wiping first."""
    suffix = Path(filename).suffix.lower()
    type_key = label.lower().replace(" ", "_")

    # Validate format and archive availability BEFORE any destructive wipe
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
                dest_resolved = dest.resolve()
                for member in zf.infolist():
                    norm_name = member.filename.replace("\\", "/")
                    target = (dest_resolved / norm_name).resolve()
                    if target != dest_resolved and not target.is_relative_to(dest_resolved):
                        return {
                            "success": False,
                            "type": type_key,
                            "status": "error",
                            "error": f"Unsafe archive entry path: {member.filename}",
                        }
        except zipfile.BadZipFile as e:
            return {
                "success": False,
                "type": type_key,
                "status": "error",
                "error": f"{label} extraction failed: {e}",
            }
    elif suffix == ".7z":
        if not py7zr:
            return {
                "success": False,
                "type": type_key,
                "status": "error",
                "error": "7z support not installed (py7zr missing)",
            }
    elif suffix == ".rar":
        if not patoolib:
            return {
                "success": False,
                "type": type_key,
                "status": "error",
                "error": f"RAR support missing (patoolib or unrar binary needed for {label})",
            }
    else:
        return {
            "success": False,
            "type": type_key,
            "status": "error",
            "error": f"Unsupported archive format: {suffix}",
        }

    if wipe and dest.exists():
        # SAFETY: Never wipe the root table directory!
        # Only wipe if it's a recognized subfolder or if it's not the table root itself.
        # We check if the destination is a known sub-directory name to be safe.
        is_subfolder = dest.name.lower() in [
            "music", "pupvideos", "medias", "roms", "altcolor", "altsound", "nvram", "cfg"
        ]
        if is_subfolder:
            shutil.rmtree(dest)
        else:
            logger.warning(f"VPIN-MANAGER: Skipping wipe for {label} at {dest} because it appears to be a root-level directory.")

    dest.mkdir(parents=True, exist_ok=True)

    try:
        if suffix == ".zip":
            with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
                _safe_extract_zip(zf, dest)
        elif suffix == ".7z":
            with py7zr.SevenZipFile(io.BytesIO(content), mode="r") as sz:
                sz.extractall(dest)
        elif suffix == ".rar":
            with tempfile.NamedTemporaryFile(delete=False, suffix=".rar") as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            try:
                patoolib.extract_archive(tmp_path, outdir=str(dest), verbosity=-1)
            finally:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)

        # Cleanup __MACOSX junk if it exists
        macosx_junk = dest / "__MACOSX"
        if macosx_junk.exists() and macosx_junk.is_dir():
            shutil.rmtree(macosx_junk)

        # Ensure root directory structure logic for PuP Packs
        if label == "PUP Pack":
            subdirs = [d for d in dest.iterdir() if d.is_dir() and not d.name.startswith(('.', '__'))]
            files = [f for f in dest.iterdir() if f.is_file() and not f.name.startswith('.')]

            # If the user uploaded an archive that was already wrapped in a "pupvideos" folder,
            # we need to lift its contents out, otherwise we end up with pupvideos/pupvideos/rom
            if len(subdirs) == 1 and len(files) == 0 and subdirs[0].name.lower() == "pupvideos":
                inner_dir = subdirs[0]
                for item in inner_dir.iterdir():
                    shutil.move(str(item), str(dest))
                shutil.rmtree(inner_dir)

        # Apply similar logic for FlexDMD to lift contents out if wrapped
        if label == "FlexDMD":
            subdirs = [d for d in dest.iterdir() if d.is_dir() and not d.name.startswith(('.', '__'))]
            files = [f for f in dest.iterdir() if f.is_file() and not f.name.startswith('.')]
            if len(subdirs) == 1 and len(files) == 0 and subdirs[0].name == dest.name:
                inner_dir = subdirs[0]
                for item in inner_dir.iterdir():
                    shutil.move(str(item), str(dest))
                shutil.rmtree(inner_dir)

        return {
            "success": True,
            "type": type_key,
            "status": "extracted",
            "destination": str(dest),
        }
    except Exception as e:
        logger.error(f"{label} extraction failed: {e}")
        return {
            "success": False,
            "type": type_key,
            "status": "error",
            "error": f"{label} extraction failed: {str(e)}",
        }


@router.post("/reset")
async def reset_session():
    """Legacy endpoint — kept for compatibility."""
    return {"message": "Upload session reset"}
