from __future__ import annotations

import re
import struct
from pathlib import Path

import olefile

# A table only needs a PinMAME ROM when its script actually drives
# PinMAME: it calls the standard loader (LoadVPM / LoadVPMALT), creates
# or references the VPinMAME controller, or hands a game name to a
# controller object (.GameName = ...). A bare GameName/cGameName-style
# assignment is NOT enough — original tables (e.g. Futurama) keep such
# variables for their own bookkeeping and run without any ROM.
_PINMAME_USAGE_RE = re.compile(
    r"\bLoadVPM(?:ALT)?\b|\bVPinMAME\b|\.GameName\s*=", re.IGNORECASE
)

# Assignments that name the ROM a PinMAME-driven table needs: a string
# literal, or a variable that is itself assigned a string literal
# elsewhere in the script.
_ROM_ASSIGNMENT_RE = re.compile(
    r'(?i)\b(?:cGameName|GameName|RomName|ROM)\s*=\s*(?:"([^"]+)"|([A-Za-z_][A-Za-z0-9_]*))'
)


class VPXParser:
    """
    Parser for Visual Pinball X (.vpx) files.
    Extracts metadata from the OLE compound file structure.
    """

    @staticmethod
    def get_metadata(vpx_path: str | Path) -> dict:
        """
        Extract metadata from a .vpx file.
        Returns a dict with version, author, and display_name.
        """
        metadata = {
            "version": "",
            "author": "",
            "display_name": "",
        }

        if not olefile.isOleFile(str(vpx_path)):
            return metadata

        try:
            with olefile.OleFileIO(str(vpx_path)) as ole:
                # Extract from TableInfo storage
                if ole.exists("TableInfo/TableVersion"):
                    metadata["version"] = VPXParser._read_stream(
                        ole, "TableInfo/TableVersion"
                    )
                if ole.exists("TableInfo/AuthorName"):
                    metadata["author"] = VPXParser._read_stream(
                        ole, "TableInfo/AuthorName"
                    )
                if ole.exists("TableInfo/TableName"):
                    metadata["display_name"] = VPXParser._read_stream(
                        ole, "TableInfo/TableName"
                    )

                # Fallback: if display_name is empty, use the stem
                if not metadata["display_name"]:
                    metadata["display_name"] = Path(vpx_path).stem
        except Exception as e:
            print(f"Error parsing VPX metadata for {vpx_path}: {e}")

        return metadata

    @staticmethod
    def _extract_script_from_stream(stream, chunk_size=1024 * 1024) -> bytes:
        """
        Safely reads an OLE stream in chunks to extract the VBScript.
        Avoids loading large GameData streams entirely into memory.
        """
        overlap = 8  # Need at least 8 to catch b"CODE" + 4-byte length spanning chunks
        buffer = b""

        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break

            search_data = buffer + chunk
            idx = search_data.find(b"CODE")

            if idx != -1:
                # Check if we have enough bytes for the 4-byte length
                if idx + 8 > len(search_data):
                    # We need more bytes to read the length.
                    next_chunk = stream.read(chunk_size)
                    if not next_chunk:
                        return b""
                    search_data += next_chunk
                    if idx + 8 > len(search_data):
                        return b""

                script_len = struct.unpack("<I", search_data[idx + 4 : idx + 8])[0]

                if idx + 8 + script_len <= len(search_data):
                    # The entire script is already in memory
                    return search_data[idx + 8 : idx + 8 + script_len]
                else:
                    # We have a partial script, read the remainder
                    script_part1 = search_data[idx + 8 :]
                    bytes_to_read = script_len - len(script_part1)
                    script_part2 = stream.read(bytes_to_read)
                    return script_part1 + script_part2

            buffer = chunk[-overlap:] if len(chunk) >= overlap else chunk

        return b""

    @staticmethod
    def get_vbs_hash(vpx_path: str | Path) -> str:
        """
        Extract the VBScript and calculate its SHA256 hash.
        Matches VPinFE logic: decode as UTF-8 (ignore errors), ensure CRLF, then hash.
        """
        if not olefile.isOleFile(str(vpx_path)):
            return ""

        try:
            with olefile.OleFileIO(str(vpx_path)) as ole:
                if not ole.exists("GameData"):
                    return ""

                script_bytes = VPXParser._extract_script_from_stream(
                    ole.openstream("GameData")
                )
                if not script_bytes:
                    return ""

                # VPinFE logic:
                script_text = script_bytes.decode("utf-8", errors="ignore")

                # Ensure CRLF line endings
                if not (
                    "\r\n" in script_text
                    and "\n" not in script_text.replace("\r\n", "")
                ):
                    script_text = script_text.replace("\r\n", "\n").replace(
                        "\n", "\r\n"
                    )

                import hashlib

                return hashlib.sha256(script_text.encode("utf-8")).hexdigest()
        except Exception:
            return ""

    @staticmethod
    def get_script(vpx_path: str | Path) -> str:
        """
        Extract the VBScript code from a .vpx file.
        Prioritizes the robustly extracted sidecar if it exists.
        """
        vpx_path = Path(vpx_path)
        vbs_path = vpx_path.with_suffix(".vbs")

        # 1. Try sidecar first (always most accurate)
        if vbs_path.exists():
            try:
                with open(vbs_path, "r", encoding="utf-8", errors="replace") as f:
                    return f.read()
            except Exception:
                pass

        # 2. Fallback to OLE scanning
        if not olefile.isOleFile(str(vpx_path)):
            return ""

        try:
            with olefile.OleFileIO(str(vpx_path)) as ole:
                if not ole.exists("GameData"):
                    return ""

                script_bytes = VPXParser._extract_script_from_stream(
                    ole.openstream("GameData")
                )
                if not script_bytes:
                    return ""

                # Decode error-tolerant
                for encoding in ["utf-8", "windows-1252", "latin-1"]:
                    try:
                        return script_bytes.decode(encoding)
                    except UnicodeDecodeError:
                        continue
                return script_bytes.decode("utf-8", errors="replace")
        except Exception:
            return ""

    @staticmethod
    def _read_stream(ole, path: str) -> str:
        """Read an OLE stream and decode it safely."""
        try:
            data = ole.openstream(path).read()
            # Decode latin-1 and strip null bytes
            return data.decode("latin-1").replace("\x00", "").strip()
        except Exception:
            return ""

    @staticmethod
    def _strip_vbs_comments(script_text: str) -> str:
        """Strip VBScript single-quote and REM comments while keeping string literals."""
        cleaned_lines = []
        for line in script_text.splitlines():
            in_str = False
            cut = len(line)
            i = 0
            n = len(line)
            while i < n:
                ch = line[i]
                if ch == '"':
                    if in_str and i + 1 < n and line[i + 1] == '"':
                        i += 2
                        continue
                    in_str = not in_str
                elif not in_str and ch == "'":
                    cut = i
                    break
                i += 1
            code = line[:cut]
            stripped = code.lstrip()
            if stripped[:3].lower() == "rem" and (
                len(stripped) == 3 or stripped[3].isspace()
            ):
                code = ""
            cleaned_lines.append(code)
        return "\n".join(cleaned_lines)

    @staticmethod
    def uses_pinmame(script_text: str) -> bool:
        """True when a table script actually drives PinMAME.

        This is the gate for ROM requirement: a script that never loads
        PinMAME needs no ROM, whatever GameName-style variables it sets.
        """
        if not script_text:
            return False
        return bool(_PINMAME_USAGE_RE.search(VPXParser._strip_vbs_comments(script_text)))

    @staticmethod
    def rom_names_from_script(script_text: str) -> list[str]:
        """ROM names a script assigns (cGameName/GameName/RomName/ROM).

        Only meaningful for scripts that drive PinMAME — see
        :meth:`uses_pinmame`. Returns names in script order, deduplicated.
        """
        names = []
        for match in _ROM_ASSIGNMENT_RE.finditer(script_text or ""):
            if match.group(1):  # Matched a string literal
                names.append(match.group(1).strip())
            elif match.group(2):  # Matched a variable
                var_name = match.group(2)
                var_pattern = rf'(?i)\b{re.escape(var_name)}\s*=\s*"([^"]+)"'
                var_match = re.search(var_pattern, script_text)
                if var_match:
                    names.append(var_match.group(1).strip())
        return list(dict.fromkeys(names))

    @staticmethod
    def process_vpx_table(
        vpx_filepath: str | Path, extract_sidecar: bool = True, vps_id: str = None
    ) -> list[str]:
        """
        Extract VBScript from .vpx (OLE container) and detect ROM names.
        Iterates over all streams to find the script, as stream names can vary.

        A ROM is only reported when the table's script actually drives
        PinMAME (see :meth:`uses_pinmame`): tables that never load
        PinMAME — originals and other ROM-free tables — report no ROMs,
        even when a VPS entry lists some for them. When no script could
        be read at all the table cannot be judged, so VPS-listed ROMs
        are still reported as before.
        """
        import logging

        logger = logging.getLogger("vpin_manager")

        vpx_path = Path(vpx_filepath)
        if not olefile.isOleFile(str(vpx_path)):
            logger.warning(f"File is not a valid OLE file: {vpx_path}")
            return []

        # 1. Extract script data for ROM detection
        script_text = ""
        vbs_sidecar = vpx_path.with_suffix(".vbs")

        # Check if sidecar already exists (extracted by robust VPinballX call)
        if vbs_sidecar.exists():
            try:
                # Try UTF-8 then fallback to latin-1
                with open(vbs_sidecar, "r", encoding="utf-8", errors="replace") as f:
                    script_text = f.read()
                logger.info(
                    f"Using robustly extracted sidecar for ROM detection: {vbs_sidecar}"
                )
            except Exception as e:
                logger.warning(f"Failed to read existing sidecar {vbs_sidecar}: {e}")

        # Fallback to OLE scanning only if script_text is still empty
        if not script_text:
            raw_bytes = None
            try:
                with olefile.OleFileIO(str(vpx_path)) as ole:
                    # Try known streams first for speed
                    for candidate in ["GameData/CODE", "GameStg/GameItem"]:
                        if ole.exists(candidate):
                            if candidate != "GameData/CODE":
                                raw_bytes = ole.openstream(candidate).read()
                                logger.info(
                                    f"Found script in standard stream: {candidate}"
                                )
                                break

                    # Special handling for GameData/CODE marker search
                    if not raw_bytes and ole.exists("GameData"):
                        script_bytes = VPXParser._extract_script_from_stream(
                            ole.openstream("GameData")
                        )
                        if script_bytes:
                            raw_bytes = script_bytes
                            logger.info(f"Found script in GameData/CODE marker")

                    # If still not found, iterate all streams
                    if not raw_bytes:
                        logger.info("Scanning all streams for script data...")
                        for stream_parts in ole.listdir():
                            try:
                                if ole.get_type(stream_parts) == olefile.STGTY_STREAM:
                                    content = ole.openstream(stream_parts).read()
                                    if (
                                        b"cGameName" in content
                                        or b"GameName" in content
                                        or b"ROM" in content
                                    ):
                                        raw_bytes = content
                                        break
                            except Exception:
                                continue

                if raw_bytes:
                    # Decode error-tolerant
                    for encoding in ["windows-1252", "latin-1", "utf-8"]:
                        try:
                            script_text = raw_bytes.decode(encoding)
                            break
                        except UnicodeDecodeError:
                            continue
                    if not script_text:
                        script_text = raw_bytes.decode("utf-8", errors="replace")
            except Exception as e:
                logger.error(f"Error reading OLE for ROM detection: {e}")

        # 2. VPS lookup if ID provided. VPS ROMs are only meaningful
        # for a table whose script drives PinMAME, so they are merged
        # after the PinMAME gate below, not before it.
        vps_roms = []
        if vps_id:
            from backend.services.vps_matcher import vps_matcher

            vps_roms = vps_matcher.get_roms_by_vps_id(vps_id)
            if vps_roms:
                logger.info(
                    f"Using VPS-matched ROMs for table (ID: {vps_id}): {vps_roms}"
                )

        if not script_text:
            # No script could be read, so the table's ROM need cannot be
            # judged from the table itself; fall back to the VPS listing.
            logger.info(f"No usable script data found for ROM detection in {vpx_path}")
            fallback = []
            seen = set()
            for r in vps_roms:
                ver = r.get("version") if isinstance(r, dict) else r
                if ver and ver not in seen:
                    fallback.append(r)
                    seen.add(ver)
            return fallback

        if not VPXParser.uses_pinmame(script_text):
            logger.info(
                f"{vpx_path.name}: script does not drive PinMAME — no ROM required"
            )
            return []

        roms_found = list(vps_roms)
        roms_found.extend(VPXParser.rom_names_from_script(script_text))

        # Deduplicate and finalize
        final_roms = []
        seen = set()
        for r in roms_found:
            # Handle both string (from script) and dict (from VPS)
            if isinstance(r, dict):
                ver = r.get("version")
                if ver and ver not in seen:
                    final_roms.append(r)
                    seen.add(ver)
            elif isinstance(r, str):
                if r not in seen:
                    final_roms.append({"version": r, "url": ""})
                    seen.add(r)

        logger.info(f"Final detected ROMs for {vpx_path.name}: {final_roms}")
        return final_roms

    @staticmethod
    def detect_rom(vpx_path: str | Path, vps_id: str = None) -> str:
        """Try to detect the main ROM name from the VBScript. Returns a string version."""
        roms = VPXParser.process_vpx_table(
            vpx_path, extract_sidecar=False, vps_id=vps_id
        )
        if roms and isinstance(roms[0], dict):
            return roms[0].get("version", "")
        return roms[0] if roms else ""
