"""
Spike 2 Patch Manager

Applies community DIF files (JojoDiff binary patches) to VPX table files so
they can be wired to the Stern Spike 2 runtime. Modeled on
backend/services/puppack/manager.py.

Important: the vendored patcher (jpatch.py) is a generic byte patcher. It
has NO table awareness and performs NO source-file verification (it only
errors on unexpected EOF). All matching intelligence and all safety checks
therefore live here:

- DIFs are matched to library tables by filename tokens against the game's
  ROM name and the table name / author / release version (DIFs are
  published per game and per specific table release).
- Before patching, the source file's SHA-256 and size are recorded.
- Patching ALWAYS writes a new file, "<stem> [Spike2].vpx", beside the
  original. The original is only ever opened read-only.
- After patching, the output is validated as a VPX file (OLE container,
  the same check VPXParser uses). A failed validation deletes the output,
  marks the run as an error, and leaves the original untouched.
- Idempotent: re-running with the recorded checksums is a no-op that
  reports "already_patched". An existing output that does not match the
  recorded checksums is a conflict — it is never overwritten.
- Every run returns a log (inputs, checksums, result) for the UI to show.
"""

import hashlib
import json
import logging
import re
import sys
from pathlib import Path

import olefile

# The vendored JojoDiff port lives beside this module.
sys.path.insert(0, str(Path(__file__).parent))
import jpatch  # noqa: E402  (vendored, see NOTICE.md)

logger = logging.getLogger(__name__)

PATCHED_SUFFIX = " [Spike2]"
DIF_EXTENSIONS = {".dif", ".jdf"}


def sha256_file(path: Path) -> str:
    """Streaming SHA-256 of a file (tables can be hundreds of MB)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize(name: str) -> str:
    """Lowercase alphanumeric-only key."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _tokens(name: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", name.lower()))


def _version_tokens(name: str) -> set[str]:
    """Release markers like v7 / v102 in a filename."""
    return set(re.findall(r"v\d+", name.lower()))


def is_valid_vpx(path: Path) -> bool:
    """VPX files are OLE containers; mirror VPXParser's validity check."""
    try:
        if not olefile.isOleFile(str(path)):
            return False
        with olefile.OleFileIO(str(path)) as ole:
            return any(
                ole.get_type(parts) == olefile.STGTY_STREAM
                for parts in ole.listdir()
            )
    except Exception:
        return False


class SpikePatchManager:
    # ── DIF discovery ───────────────────────────────────────────────

    def list_dif_files(self, dif_dir: str | Path) -> list[dict]:
        """All DIF files in a folder (non-recursive), sorted by name."""
        folder = Path(dif_dir).expanduser() if dif_dir else None
        if not folder or not folder.is_dir():
            return []
        files = [
            {"name": f.name, "path": str(f)}
            for f in folder.iterdir()
            if f.is_file() and f.suffix.lower() in DIF_EXTENSIONS
        ]
        return sorted(files, key=lambda d: d["name"].lower())

    # ── Matching ────────────────────────────────────────────────────

    def _score_match(self, table: dict, dif_name: str) -> tuple[int, list[str]]:
        """
        Score how well a DIF belongs to a table. Returns (score, reasons);
        score 0 means no match.

        Signals, strongest first: the game's ROM name appearing in the DIF
        name; the DIF's name tokens all appearing in the table's name
        tokens; exact/contained filename stems. A release-version marker
        (v7, v102…) present in both but different vetoes the match, since
        DIFs are made for one specific table release.
        """
        dif_stem = Path(dif_name).stem
        dif_norm = _normalize(dif_stem)
        dif_tokens = _tokens(dif_stem)

        table_name_blob = " ".join(
            [
                table.get("filename", ""),
                table.get("display_name", ""),
                table.get("author", ""),
                table.get("version", ""),
            ]
        )
        table_tokens = _tokens(table_name_blob)
        rom_norm = _normalize(table.get("rom_name", ""))

        dif_versions = _version_tokens(dif_stem)
        table_versions = _version_tokens(table_name_blob)
        if dif_versions and table_versions and dif_versions.isdisjoint(
            table_versions
        ):
            return 0, ["version mismatch"]

        score = 0
        reasons: list[str] = []
        if rom_norm and len(rom_norm) >= 3 and rom_norm in dif_norm:
            score += 100
            reasons.append(f"ROM {table.get('rom_name')}")
        if dif_tokens and dif_tokens <= (table_tokens | {rom_norm}):
            score += 60
            reasons.append("name tokens")
        stem_norm = _normalize(Path(table.get("filename", "")).stem)
        if stem_norm and (dif_norm == stem_norm or dif_norm in stem_norm):
            score += 50
            reasons.append("filename")
        overlap = dif_tokens & table_tokens
        if overlap:
            score += 5 * len(overlap)
        if dif_versions and table_versions and not dif_versions.isdisjoint(
            table_versions
        ):
            score += 15
            reasons.append("version " + "/".join(sorted(dif_versions)))
        author_tokens = _tokens(table.get("author", ""))
        if author_tokens and author_tokens & dif_tokens:
            score += 10
            reasons.append("author")
        return score, reasons

    def match_difs(
        self, tables: list[dict], dif_files: list[dict]
    ) -> tuple[dict[int, dict], list[dict]]:
        """
        One-to-one matching of DIFs to tables.

        tables: dicts with filename, display_name, rom_name, version, author.
        Returns ({table_index: dif_file + match_score + match_reasons},
        [unmatched dif_files]). Each DIF goes to its single best table.
        """
        scored: list[tuple[int, int, int, list[str]]] = []
        for ti, table in enumerate(tables):
            for di, dif in enumerate(dif_files):
                score, reasons = self._score_match(table, dif["name"])
                if score >= 50:
                    scored.append((score, ti, di, reasons))
        scored.sort(key=lambda s: -s[0])

        matches: dict[int, dict] = {}
        used_difs: set[int] = set()
        for score, ti, di, reasons in scored:
            if ti in matches or di in used_difs:
                continue
            matches[ti] = {
                **dif_files[di],
                "match_score": score,
                "match_reasons": reasons,
            }
            used_difs.add(di)
        unmatched = [d for i, d in enumerate(dif_files) if i not in used_difs]
        return matches, unmatched

    def find_dif_for_table(
        self, filename: str, display_name: str, dif_files: list[dict]
    ) -> dict | None:
        """Single-table convenience wrapper over match_difs."""
        matches, _ = self.match_difs(
            [{"filename": filename, "display_name": display_name}], dif_files
        )
        return matches.get(0)

    # ── Patching ────────────────────────────────────────────────────

    def patched_path_for(self, vpx_path: str | Path) -> Path:
        vpx = Path(vpx_path)
        return vpx.with_name(f"{vpx.stem}{PATCHED_SUFFIX}{vpx.suffix}")

    def apply_dif(self, source: Path, dif: Path, output: Path) -> None:
        """
        Apply a JojoDiff patch: source + dif -> output.

        Writes to a temp file in the output's folder and renames it into
        place, so a failed patch never leaves a partial output behind.
        The source is opened read-only.
        """
        tmp = output.with_name(output.name + ".tmp")
        try:
            with (
                open(source, "rb") as orig,
                open(dif, "rb") as patch,
                open(tmp, "wb") as out,
            ):
                jpatch.apply_patch(orig, patch, out)
            tmp.replace(output)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def patch_table(
        self,
        vpx_path: str | Path,
        dif_path: str | Path,
        known_source_sha256: str = "",
        known_patched_sha256: str = "",
    ) -> dict:
        """
        Patch one table file with one DIF file.

        Returns a result dict: success, status, patched_path,
        source_sha256, source_size, patched_sha256, dif_path, error,
        log (list of lines).

        Statuses: "patched", "already_patched", "conflict", "error".
        """
        log: list[str] = []
        source = Path(vpx_path).expanduser()
        dif = Path(dif_path).expanduser()
        output = self.patched_path_for(source)
        result = {
            "success": False,
            "status": "error",
            "source_path": str(source),
            "dif_path": str(dif),
            "patched_path": str(output),
            "source_sha256": "",
            "source_size": 0,
            "patched_sha256": "",
            "error": "",
            "log": log,
        }

        if not source.is_file():
            result["error"] = f"Table file not found: {source}"
            log.append(f"ERROR: {result['error']}")
            return result
        if not dif.is_file():
            result["error"] = f"DIF file not found: {dif}"
            log.append(f"ERROR: {result['error']}")
            return result
        if not is_valid_vpx(source):
            result["error"] = f"Source is not a valid VPX file: {source.name}"
            log.append(f"ERROR: {result['error']}")
            return result

        # Record the source identity BEFORE patching — the patcher itself
        # performs no verification, so this record is the audit trail.
        source_sha = sha256_file(source)
        source_size = source.stat().st_size
        result["source_sha256"] = source_sha
        result["source_size"] = source_size
        log.append(
            f"Source: {source.name} ({source_size} bytes, "
            f"sha256 {source_sha[:16]}…)"
        )
        log.append(f"DIF: {dif.name}")
        log.append(f"Output: {output.name}")

        if output.exists():
            existing_sha = sha256_file(output)
            if (
                known_source_sha256 == source_sha
                and known_patched_sha256 == existing_sha
            ):
                result.update(
                    success=True,
                    status="already_patched",
                    patched_sha256=existing_sha,
                )
                log.append("Already patched (recorded checksums match); skipped.")
                return result
            result["status"] = "conflict"
            result["error"] = (
                f"{output.name} already exists and does not match the recorded "
                "patch. Clear this table's Spike prep first; the existing file "
                "was not touched."
            )
            log.append(f"CONFLICT: {result['error']}")
            return result

        try:
            self.apply_dif(source, dif, output)
        except Exception as e:
            result["error"] = f"Patch failed: {e}"
            log.append(f"ERROR: {result['error']}")
            logger.error(f"Spike patch failed for {source}: {e}")
            return result

        if not output.is_file() or output.stat().st_size == 0:
            result["error"] = "Patch produced no output file."
            log.append(f"ERROR: {result['error']}")
            return result

        # The patcher cannot tell us if it patched the right file, so the
        # output must prove itself: it has to be a valid VPX container.
        if not is_valid_vpx(output):
            output.unlink(missing_ok=True)
            result["error"] = (
                "Patched output is not a valid VPX file — the DIF probably "
                "does not belong to this exact table release. The bad output "
                "was deleted; the original is untouched."
            )
            log.append(f"ERROR: {result['error']}")
            return result

        patched_sha = sha256_file(output)
        result.update(
            success=True, status="patched", patched_sha256=patched_sha
        )
        log.append(
            f"Patched OK: {output.name} "
            f"({output.stat().st_size} bytes, sha256 {patched_sha[:16]}…)"
        )
        return result

    def clear_patched(self, patched_path: str | Path) -> bool:
        """Delete a patched output file. Returns True if a file was removed."""
        p = Path(patched_path).expanduser()
        if p.is_file():
            p.unlink()
            return True
        return False

    # ── Spike game images ───────────────────────────────────────────
    # A Spike "ROM" is a full SD card image (zip or raw, often several
    # GB) holding the whole game code. It is NOT a PinMAME ROM and must
    # never be placed in pinmame/roms/. Images live in their own managed
    # directory; the service only tracks filename -> game assignments.

    # Filename tokens that carry no game identity in Stern image names
    # (edition, system, media, and packaging words).
    _IMAGE_NOISE_TOKENS = {
        "spike", "spike2", "spike3", "release", "sdcard", "raw", "img",
        "8g", "16g", "32g", "64g", "le", "pro", "premium", "stern",
    }

    def identify_image_game(
        self, image_filename: str, tables: list[dict]
    ) -> dict | None:
        """
        Best guess at which library game a Spike SD image belongs to,
        from its filename (e.g. "godzilla_le-1_16_0_spike2.Release.8G.
        sdcard.raw.zip" -> the Godzilla table). Noise tokens (edition,
        Spike generation, version numbers, media words) are stripped,
        then the remaining distinctive tokens are compared with each
        table's name tokens; a ROM-name hit is decisive. Returns
        {rom_name, display_name, score} or None. The user confirms or
        corrects this in the UI.
        """
        stem = image_filename
        for suffix in (".zip", ".raw", ".img"):
            if stem.lower().endswith(suffix):
                stem = stem[: -len(suffix)]
        image_norm = _normalize(stem)
        distinctive = {
            t
            for t in _tokens(stem)
            if t not in self._IMAGE_NOISE_TOKENS and not t.isdigit()
        }

        best = None
        for table in tables:
            rom_norm = _normalize(table.get("rom_name", ""))
            if rom_norm and len(rom_norm) >= 3 and rom_norm in image_norm:
                score = 100
            elif distinctive:
                table_tokens = _tokens(
                    " ".join(
                        [
                            table.get("display_name", ""),
                            table.get("filename", ""),
                            table.get("rom_name", ""),
                        ]
                    )
                )
                overlap = distinctive & table_tokens
                if not overlap or len(overlap) < 0.5 * len(distinctive):
                    continue
                score = int(80 * len(overlap) / len(distinctive))
            else:
                continue
            if best is None or score > best["score"]:
                best = {
                    "rom_name": table.get("rom_name", ""),
                    "display_name": table.get("display_name", ""),
                    "score": score,
                }
        return best


def read_image_assignments(store_path: str | Path) -> dict:
    """Load the image filename -> {rom_name, display_name} mapping."""
    try:
        data = json.loads(Path(store_path).read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_image_assignments(store_path: str | Path, mapping: dict) -> None:
    p = Path(store_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(mapping, indent=2, sort_keys=True))


spike_patch_manager = SpikePatchManager()
