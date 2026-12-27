"""Set builders for Spooky Pinball (.ed) and P-ROC (.pkg / .zip) updates.

This module replicates VPMU's rombuild packaging for Spooky Pinball and
American Pinball games (VPMUnleashed/vpmu, src/vpmu-app/rombuild,
BSD-3-Clause) in Python.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import os
import re
import struct
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import NamedTuple

import httpx

from . import diskimg, family_recipes, pkg, pyinstaller, set_builder, sets_db
from .set_builder import BuildError

__all__ = [
    "BuildError",
    "identify_spooky_ed",
    "identify_proc_package",
    "identify_cgc_image",
    "identify_totan_image",
    "build_spooky_ed",
    "build_proc_package",
    "build_cgc_image",
    "build_totan_image",
    "build_pedretti_set",
]

_SAFE_SET_RE = re.compile(r"[a-z0-9_]+")
_CHUNK_SIZE = 65536
_TAR_BLOCK = 512


class _AlreadyPresent(Exception):
    """Raised when the destination set zip already exists at finalization."""


class _TarEntry(NamedTuple):
    name: str
    size: int
    offset: int  # offset of the data in the uncompressed tar stream


def _load_db(db):
    if db is not None:
        return db
    return sets_db.load_database()


def _resolve_platform(platform):
    if platform is not None:
        return platform
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _family_result():
    result = set_builder._result()
    result["parts_needed"] = None
    result["parts_info"] = []
    return result


def _validate_set_name(set_name):
    if not isinstance(set_name, str) or not _SAFE_SET_RE.fullmatch(set_name):
        raise BuildError(f"unsafe set name in database: {set_name!r}")


# -- Shared zip writer ------------------------------------------------------


def _write_set_zip(out_dir, set_name, entries, crc_expect=None):
    """Write a STORED zip in out_dir for set_name.

    entries: list of (arcname, size, chunk_factory) in write order;
    chunk_factory() returns an iterator of bytes chunks.
    Computes each file's CRC-32 while streaming and checks declared size
    and any expected CRC in crc_expect.
    Returns (file_count, total_bytes, {arcname: crc}).
    """
    _validate_set_name(set_name)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    final_path = out_dir / f"{set_name}.zip"
    if final_path.parent != out_dir:
        raise BuildError(f"unsafe set name in database: {set_name!r}")

    fd, tmp_name = tempfile.mkstemp(
        dir=str(out_dir),
        prefix=f".{set_name}.",
        suffix=".zip.partial",
    )
    os.close(fd)
    partial_path = Path(tmp_name)
    file_count = 0
    total_bytes = 0
    crcs = {}

    try:
        with zipfile.ZipFile(
            partial_path,
            "w",
            compression=zipfile.ZIP_STORED,
            allowZip64=True,
        ) as zf:
            for arcname, size, chunk_factory in entries:
                zinfo = zipfile.ZipInfo(
                    arcname, date_time=(1980, 1, 1, 0, 0, 0)
                )
                zinfo.compress_type = zipfile.ZIP_STORED
                zinfo.external_attr = 0o644 << 16
                zinfo.file_size = size
                crc = 0
                count = 0
                with zf.open(zinfo, mode="w") as sink:
                    for chunk in chunk_factory():
                        if not chunk:
                            continue
                        sink.write(chunk)
                        crc = zlib.crc32(chunk, crc)
                        count += len(chunk)
                crc &= 0xFFFFFFFF
                if count != size:
                    raise BuildError(
                        f"size mismatch for {arcname}: {count} vs {size}."
                    )
                if crc_expect is not None and arcname in crc_expect:
                    expected = crc_expect[arcname] & 0xFFFFFFFF
                    if crc != expected:
                        raise BuildError(
                            f"CRC mismatch for {arcname}: "
                            f"CRC {crc:08x} vs {expected:08x}."
                        )
                crcs[arcname] = crc
                file_count += 1
                total_bytes += count

        try:
            os.link(partial_path, final_path)
        except FileExistsError as exc:
            raise _AlreadyPresent(
                f"{set_name}.zip already exists in {out_dir}"
            ) from exc
        except OSError as exc:
            if final_path.exists():
                raise _AlreadyPresent(
                    f"{set_name}.zip already exists in {out_dir}"
                ) from exc
            os.replace(partial_path, final_path)
            partial_path = None
        else:
            try:
                partial_path.unlink()
            except OSError:
                pass
            partial_path = None

        return file_count, total_bytes, crcs
    finally:
        if partial_path is not None:
            try:
                partial_path.unlink()
            except OSError:
                pass


# -- Tar listing and streaming ---------------------------------------------


def _read_exact_stream(stream, n):
    """Read exactly n bytes from stream, or fewer only at EOF."""
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _skip_exact_stream(stream, n):
    """Skip exactly n bytes from stream. Return True if all n bytes existed."""
    remaining = n
    while remaining > 0:
        chunk = stream.read(min(_CHUNK_SIZE, remaining))
        if not chunk:
            return False
        remaining -= len(chunk)
    return True


def _parse_tar_octal(field):
    text = field.rstrip(b"\x00 ").lstrip(b" ")
    if not text:
        return 0
    try:
        val = int(text, 8)
    except ValueError as exc:
        raise BuildError("not a gzipped tar") from exc
    if val < 0:
        raise BuildError("not a gzipped tar")
    return val


def _parse_tar_size(field):
    if not field:
        raise BuildError("not a gzipped tar")
    if field[0] & 0x80:
        if field[0] & 0x40:
            raise BuildError("not a gzipped tar")
        val = field[0] & 0x7F
        for b in field[1:]:
            val = (val << 8) | b
        return val
    return _parse_tar_octal(field)


def _verify_tar_checksum(hdr):
    stored = _parse_tar_octal(hdr[148:156])
    unsigned_sum = sum(hdr[:148]) + 8 * 32 + sum(hdr[156:])
    if stored == unsigned_sum:
        return
    signed_sum = (
        sum(b if b < 128 else b - 256 for b in hdr[:148])
        + 8 * 32
        + sum(b if b < 128 else b - 256 for b in hdr[156:])
    )
    if stored != signed_sum:
        raise BuildError("not a gzipped tar")


def _parse_pax_records(data):
    """Parse PAX extended header records for path and size overrides."""
    pax_path = None
    pax_size = None
    pos = 0
    end = len(data)
    while pos < end:
        sp = data.find(b" ", pos)
        if sp < 0:
            break
        try:
            rec_len = int(data[pos:sp])
        except ValueError:
            break
        if rec_len <= 0 or pos + rec_len > end:
            break
        rec = data[sp + 1 : pos + rec_len]
        if rec.endswith(b"\n"):
            rec = rec[:-1]
        if b"=" in rec:
            key, val = rec.split(b"=", 1)
            if key == b"path":
                pax_path = val.decode("utf-8", "replace")
            elif key == b"size":
                try:
                    parsed = int(val)
                except ValueError:
                    pass
                else:
                    if parsed >= 0:
                        pax_size = parsed
        pos += rec_len
    return pax_path, pax_size


def _list_tar_stream(stream):
    """Parse a tar stream and return a list of _TarEntry for regular files."""
    entries = []
    offset = 0
    zero_blocks = 0
    gnu_longname = None
    pax_path = None
    pax_size = None

    while True:
        hdr = _read_exact_stream(stream, _TAR_BLOCK)
        if not hdr:
            break
        if len(hdr) < _TAR_BLOCK:
            raise BuildError("not a gzipped tar")
        offset += _TAR_BLOCK

        if hdr == b"\x00" * _TAR_BLOCK:
            zero_blocks += 1
            if zero_blocks >= 2:
                break
            continue
        zero_blocks = 0

        _verify_tar_checksum(hdr)

        raw_name = hdr[0:100].split(b"\x00", 1)[0].decode("utf-8", "replace")
        if hdr[257:262] == b"ustar":
            prefix = hdr[345:500].split(b"\x00", 1)[0].decode("utf-8", "replace")
            if prefix:
                raw_name = prefix + "/" + raw_name

        size = _parse_tar_size(hdr[124:136])
        typeflag = hdr[156:157]
        padded_size = ((size + _TAR_BLOCK - 1) // _TAR_BLOCK) * _TAR_BLOCK

        if typeflag == b"L":
            data = _read_exact_stream(stream, size)
            if len(data) < size:
                raise BuildError("not a gzipped tar")
            pad = padded_size - size
            if pad and not _skip_exact_stream(stream, pad):
                raise BuildError("not a gzipped tar")
            offset += padded_size
            gnu_longname = data.rstrip(b"\x00").decode("utf-8", "replace")
            continue

        if typeflag == b"x":
            data = _read_exact_stream(stream, size)
            if len(data) < size:
                raise BuildError("not a gzipped tar")
            pad = padded_size - size
            if pad and not _skip_exact_stream(stream, pad):
                raise BuildError("not a gzipped tar")
            offset += padded_size
            p_path, p_size = _parse_pax_records(data)
            if p_path is not None:
                pax_path = p_path
            if p_size is not None:
                pax_size = p_size
            continue

        final_name = raw_name
        final_size = size
        if gnu_longname is not None:
            final_name = gnu_longname
            gnu_longname = None
        if pax_path is not None:
            final_name = pax_path
            pax_path = None
        if pax_size is not None:
            final_size = pax_size
            pax_size = None

        final_padded = (
            (final_size + _TAR_BLOCK - 1) // _TAR_BLOCK
        ) * _TAR_BLOCK
        data_offset = offset

        if typeflag in (b"0", b"\x00", b"7"):
            entries.append(
                _TarEntry(name=final_name, size=final_size, offset=data_offset)
            )

        if final_padded > 0:
            if not _skip_exact_stream(stream, final_padded):
                raise BuildError("not a gzipped tar")
            offset += final_padded

    return entries


def _list_tar_bytes(data: bytes):
    """List regular files in an uncompressed tar buffer."""
    return _list_tar_stream(io.BytesIO(data))


@contextlib.contextmanager
def _open_gz_stream(path, open_raw=None):
    if open_raw is None:
        with gzip.open(os.fspath(path), "rb") as gz:
            yield gz
        return
    raw = open_raw()
    try:
        with gzip.GzipFile(fileobj=raw, mode="rb") as gz:
            yield gz
    finally:
        raw.close()


def _list_tar_gz(path, open_raw=None):
    """Stream the gzipped tar at path once and return its regular files."""
    try:
        with _open_gz_stream(path, open_raw=open_raw) as gz:
            return _list_tar_stream(gz)
    except (BuildError, pkg.PkgError):
        raise
    except (OSError, EOFError, gzip.BadGzipFile, zlib.error) as exc:
        raise BuildError("not a gzipped tar") from exc


def _tar_member_chunks(path, entry, open_raw=None):
    """Stream the gzipped tar again, skip to entry.offset, yield entry.size bytes."""
    try:
        with _open_gz_stream(path, open_raw=open_raw) as gz:
            if entry.offset > 0 and not _skip_exact_stream(gz, entry.offset):
                raise BuildError("not a gzipped tar")
            remaining = entry.size
            while remaining > 0:
                chunk = gz.read(min(_CHUNK_SIZE, remaining))
                if not chunk:
                    raise BuildError("not a gzipped tar")
                remaining -= len(chunk)
                yield chunk
    except (BuildError, pkg.PkgError):
        raise
    except (OSError, EOFError, gzip.BadGzipFile, zlib.error) as exc:
        raise BuildError("not a gzipped tar") from exc


# -- Spooky .ed builder ----------------------------------------------------


def _match_spooky_ed(code_map, basename, db):
    """Match a Spooky .ed code map against db.SPOOKY_SETS.

    Returns (candidates, chosen_entry_or_None).
    """
    spooky_sets = list(getattr(db, "SPOOKY_SETS", None) or [])
    lower_name = basename.lower()
    candidates = [
        e
        for e in spooky_sets
        if e.get("input_kind")
        and lower_name.endswith("." + e["input_kind"].lower())
    ]

    chosen = None
    for cand in candidates:
        files = cand.get("files", [])
        if not files:
            continue
        folder = cand.get("folder") or ""
        prefix = "game/code/" + (f"{folder}/" if folder else "")
        ok = True
        for name, size, _crc in files:
            if not name.startswith(prefix):
                ok = False
                break
            rel = name[len(prefix) :]
            tar_entry = code_map.get(rel)
            if tar_entry is None or tar_entry.size != size:
                ok = False
                break
        if ok:
            code = (cand.get("code") or "").lower()
            if chosen is None or (code and lower_name.startswith(code)):
                chosen = cand
    return candidates, chosen


def identify_spooky_ed(package_path, db=None, key=None):
    """{"matched_set": <set name or None>, "candidate_sets": [...],
    "file_count": <members in the code map, 0 when unreadable>} for
    a Spooky .ed / .scooby / OpenPGP .pkg package: list the tar, build
    the code map, and run the same identification build_spooky_ed uses
    (ROM sizes, code prefix tie-break). For an encrypted OpenPGP .pkg
    without a key, match by the database's recorded package prefix.
    Never raises, and never stores the key anywhere."""
    try:
        db = _load_db(db)
        package_path = Path(package_path)
        basename = package_path.name
        spooky_sets = list(getattr(db, "SPOOKY_SETS", None) or [])
        lower_name = basename.lower()
        candidates = [
            e
            for e in spooky_sets
            if e.get("input_kind")
            and lower_name.endswith("." + e["input_kind"].lower())
        ]
        candidate_sets = [c["set"] for c in candidates]
        is_openpgp = lower_name.endswith(".pkg") and pkg.openpgp_is_passphrase_file(
            package_path
        )
        open_raw = None
        if is_openpgp:
            if key is None:
                matched = None
                for cand in candidates:
                    pkg_prefix = (cand.get("package") or "").lower()
                    if pkg_prefix and lower_name.startswith(pkg_prefix):
                        matched = cand["set"]
                        break
                return {
                    "matched_set": matched,
                    "candidate_sets": candidate_sets,
                    "file_count": 0,
                }
            passphrase = key.rstrip("\r\n")
            if not passphrase:
                return {
                    "matched_set": None,
                    "candidate_sets": candidate_sets,
                    "file_count": 0,
                }
            open_raw = lambda p=package_path, pw=passphrase: pkg.open_openpgp(p, pw)
        try:
            tar_entries = _list_tar_gz(package_path, open_raw=open_raw)
        except Exception:
            return {
                "matched_set": None,
                "candidate_sets": candidate_sets,
                "file_count": 0,
            }
        code_map = {}
        for entry in tar_entries:
            rel = pkg.package_path(entry.name)
            if rel == "":
                return {
                    "matched_set": None,
                    "candidate_sets": candidate_sets,
                    "file_count": 0,
                }
            code_map[rel] = entry
        if not code_map:
            return {
                "matched_set": None,
                "candidate_sets": candidate_sets,
                "file_count": 0,
            }
        candidates, chosen = _match_spooky_ed(code_map, basename, db)
        return {
            "matched_set": chosen["set"] if chosen is not None else None,
            "candidate_sets": [c["set"] for c in candidates],
            "file_count": len(code_map),
        }
    except Exception:
        return {
            "matched_set": None,
            "candidate_sets": [],
            "file_count": 0,
        }


def build_spooky_ed(
    package_path,
    out_dir,
    expected_set=None,
    db=None,
    key=None,
    platform=None,
    progress=None,
):
    """Build a PinMAME ROM set from a Spooky Pinball .ed / .scooby / .pkg package."""
    db = _load_db(db)
    platform = _resolve_platform(platform)
    result = _family_result()
    result["system"] = "spooky"

    def stage(text):
        if progress is not None:
            progress(text)

    package_path = Path(package_path)
    basename = package_path.name
    out_dir = Path(out_dir)

    try:
        open_raw = None
        if basename.lower().endswith(".pkg") and pkg.openpgp_is_passphrase_file(
            package_path
        ):
            stage("opening package")
            why = pkg.openpgp_unreadable(package_path)
            if why:
                result["error"] = why
                return result
            if key is None:
                result["error"] = (
                    f"{basename} is encrypted with a passphrase VPMU does not "
                    "have: build the set in VPMU's window, which asks for it, "
                    "or with VPMU --build, which reads it."
                )
                return result
            passphrase = key.rstrip("\r\n")
            if not passphrase:
                result["error"] = (
                    "No passphrase was given: the set is not built."
                )
                return result
            # Validate passphrase up front (raises WrongKeyError on mismatch).
            with pkg.open_openpgp(package_path, passphrase):
                pass
            open_raw = lambda p=package_path, pw=passphrase: pkg.open_openpgp(p, pw)

        stage("reading package")
        try:
            tar_entries = _list_tar_gz(package_path, open_raw=open_raw)
        except pkg.PkgError as exc:
            result["error"] = str(exc)
            return result
        except BuildError:
            result["error"] = (
                f"{basename} is not a Spooky Pinball game's package "
                "(a gzipped tar)."
            )
            return result

        code_map = {}
        last_index = {}
        norm_entries = []
        for idx, entry in enumerate(tar_entries):
            rel = pkg.package_path(entry.name)
            if rel == "":
                raise BuildError(
                    f"{basename} holds {entry.name}, a file outside the "
                    "package's folder: it is not a game package VPMU takes."
                )
            code_map[rel] = entry
            last_index[rel] = idx
            norm_entries.append((idx, rel, entry))

        if not code_map:
            raise BuildError(f"{basename} holds no files.")

        stage("identifying game")
        candidates, chosen = _match_spooky_ed(code_map, basename, db)

        if chosen is None:
            listing = ", ".join(
                f"{c['set']} ({c['code']})" for c in candidates
            )
            result["error"] = (
                "The package's files are not those of a version PinMAME has "
                f"a set for (PinMAME's: {listing})."
            )
            return result

        set_name = chosen["set"]
        result["set"] = set_name
        result["title"] = chosen.get("title")
        result["parts_info"] = [
            {
                "kind": p["kind"],
                "detail": p["detail"],
                "approx_mb": p["approx_mb"],
            }
            for p in chosen.get("parts", [])
        ]

        if expected_set is not None and expected_set != set_name:
            result["error"] = (
                f"expected set {expected_set} but the source contains "
                f"set {set_name}"
            )
            return result

        _validate_set_name(set_name)
        final_path = out_dir / f"{set_name}.zip"
        result["path"] = str(final_path)
        if final_path.exists():
            result["already_present"] = True
            result["error"] = f"{set_name}.zip already exists in {out_dir}"
            return result

        folder = chosen.get("folder") or ""
        folder_prefix = f"{folder}/" if folder else ""
        write_prefix = "game/code/" + folder_prefix

        if platform == "linux":
            placed_names = {folder_prefix + rel for rel in code_map}
            player = None
            for name, _size, _crc in chosen.get("files", []):
                if name.startswith("game/code/") and name.endswith("/main.x86_64"):
                    rel = name[len("game/code/") :]
                    player = rel[: -len("/main.x86_64")]
                    break
            if player is not None and f"{player}/main.x86_64" not in placed_names:
                raise BuildError(
                    f"The package has no Linux player for the game "
                    f"({player}/main.x86_64): the set for Linux runs the "
                    "game's own."
                )

        stage("writing set zip")
        write_entries = [
            (
                write_prefix + rel,
                entry.size,
                (lambda e=entry, r=open_raw: _tar_member_chunks(package_path, e, open_raw=r)),
            )
            for idx, rel, entry in norm_entries
            if last_index[rel] == idx
        ]
        crc_expect = {
            name: crc for name, _size, crc in chosen.get("files", [])
        }
        try:
            file_count, total_bytes, _crcs = _write_set_zip(
                out_dir, set_name, write_entries, crc_expect=crc_expect
            )
        except _AlreadyPresent as exc:
            result["already_present"] = True
            result["error"] = str(exc)
            return result
        except BuildError as exc:
            msg = str(exc)
            if msg.startswith("CRC mismatch"):
                result["error"] = (
                    "The files do not match the set. "
                    f"PinMAME's {set_name} is {chosen['code']}."
                )
            else:
                result["error"] = msg
            return result

        result["success"] = True
        result["file_count"] = file_count
        result["total_bytes"] = total_bytes
        result["error"] = None
        return result
    except (BuildError, pkg.PkgError) as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


# -- Parts: fetched-parts contract -----------------------------------------


def _sha256_of(path):
    """Streamed SHA-256 hex digest of the file at path."""
    h = hashlib.sha256()
    with open(os.fspath(path), "rb") as f:
        while True:
            chunk = f.read(_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _part_present(part, roots):
    """Return path when part['file'] sits in one of roots with matching
    size and SHA-256, else None."""
    target_size = part["size"]
    target_sha = part["sha256"].lower()
    for root in roots:
        candidate = Path(root) / part["file"]
        try:
            if not candidate.is_file():
                continue
            if candidate.stat().st_size != target_size:
                continue
            if _sha256_of(candidate).lower() == target_sha:
                return candidate
        except OSError:
            continue
    return None


def _default_fetcher(url, dest_path, size):
    """Stream url to dest_path with httpx, refusing to write more than size bytes."""
    dest_path = Path(dest_path)
    written = 0
    with httpx.Client(follow_redirects=True, timeout=120.0) as client:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            with open(dest_path, "wb") as out:
                for chunk in resp.iter_bytes(chunk_size=_CHUNK_SIZE):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > size:
                        raise BuildError(
                            f"Download from {url} exceeded {size} bytes."
                        )
                    out.write(chunk)


def _fetch_parts(missing, parts_root, fetcher):
    """Fetch each missing part into parts_root / 'artifacts' / part['file'],
    verify size and SHA-256, and return {part file name: artifact path}."""
    if fetcher is None:
        fetcher = _default_fetcher
    artifacts_dir = Path(parts_root) / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    fetched = {}

    for part in missing:
        file_name = part["file"]
        expected_size = part["size"]
        expected_sha = part["sha256"]
        url = part["url"]

        fd, tmp_name = tempfile.mkstemp(
            dir=str(artifacts_dir),
            prefix=f".{file_name}.",
            suffix=".partial",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            fetcher(url, tmp_path, expected_size)
            actual_size = tmp_path.stat().st_size
            if actual_size != expected_size:
                raise BuildError(
                    f"{file_name} is not the file VPMU knows: that one is "
                    f"{expected_size} bytes ({url})."
                )
            actual_sha = _sha256_of(tmp_path)
            if actual_sha.lower() != expected_sha.lower():
                raise BuildError(
                    f"{file_name} is not the file VPMU knows: its SHA-256 is "
                    f"not {expected_sha} ({url})."
                )
            dest = artifacts_dir / file_name
            os.replace(tmp_path, dest)
            tmp_path = None
            fetched[file_name] = dest
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    return fetched


def _gating_kit(set_entry, platform):
    """The kit parts a build consumes on this platform, or []."""
    if (
        platform == "linux"
        and set_entry.get("family") == "spooky"
        and set_entry.get("input_kind") == "pkg"
        and set_entry.get("unity") is not None
    ):
        return family_recipes.python_kit_for(set_entry, "linux")
    return []


# -- Kit assembly (Linux, into the set) ------------------------------------


def _elf_soname(data: bytes) -> str:
    """Return the DT_SONAME of an ELF32 or ELF64 little-endian shared object,
    or '' on any malformed input."""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 52:
        return ""
    if data[:4] != b"\x7fELF":
        return ""
    ei_class = data[4]
    ei_data = data[5]
    if ei_data != 1:  # little-endian only
        return ""

    if ei_class == 1:
        e_shoff = struct.unpack_from("<I", data, 32)[0]
        e_shentsize, e_shnum = struct.unpack_from("<HH", data, 46)
        min_sh_size = 40
        dyn_ent_size = 8
    elif ei_class == 2:
        if len(data) < 64:
            return ""
        e_shoff = struct.unpack_from("<Q", data, 40)[0]
        e_shentsize, e_shnum = struct.unpack_from("<HH", data, 58)
        min_sh_size = 64
        dyn_ent_size = 16
    else:
        return ""

    if (
        e_shoff == 0
        or e_shnum == 0
        or e_shentsize < min_sh_size
        or e_shoff + e_shentsize * e_shnum > len(data)
    ):
        return ""

    def _read_sh(idx):
        off = e_shoff + idx * e_shentsize
        if ei_class == 1:
            return struct.unpack_from("<10I", data, off)
        return struct.unpack_from("<IIQQQQIIQQ", data, off)

    for idx in range(e_shnum):
        (
            _sh_name,
            sh_type,
            _sh_flags,
            _sh_addr,
            sh_offset,
            sh_size,
            sh_link,
            _sh_info,
            _sh_addralign,
            sh_entsize,
        ) = _read_sh(idx)
        if sh_type != 6:  # SHT_DYNAMIC
            continue
        if sh_offset + sh_size > len(data):
            return ""
        if sh_link >= e_shnum:
            return ""
        (
            _sn,
            _st,
            _sf,
            _sa,
            str_offset,
            str_size,
            _sl,
            _si,
            _sal,
            _se,
        ) = _read_sh(sh_link)
        if str_offset + str_size > len(data):
            return ""

        step = sh_entsize if sh_entsize >= dyn_ent_size else dyn_ent_size
        pos = sh_offset
        end = sh_offset + sh_size
        soname_off = None
        while pos + dyn_ent_size <= end:
            if ei_class == 1:
                d_tag, d_val = struct.unpack_from("<iI", data, pos)
            else:
                d_tag, d_val = struct.unpack_from("<qQ", data, pos)
            if d_tag == 0:  # DT_NULL
                break
            if d_tag == 14:  # DT_SONAME
                soname_off = d_val
            pos += step

        if soname_off is None or soname_off >= str_size:
            return ""
        nul = data.find(b"\x00", str_offset + soname_off, str_offset + str_size)
        if nul < 0:
            nul = str_offset + str_size
        return bytes(data[str_offset + soname_off : nul]).decode(
            "utf-8", "replace"
        )

    return ""


def _assemble_python_kit(kit, part_paths):
    """Assemble the Linux Python 2.7 kit into (path_below_python_root, bytes)
    pairs, sorted by path."""
    files = {}

    def add_file(dest_path, content):
        if dest_path in files:
            raise BuildError(
                f"{dest_path} comes from two of the files Python is made of."
            )
        files[dest_path] = content

    try:
        for part in kit:
            part_file = part["file"]
            kind = part["kind"]
            path = part_paths[part_file]

            if kind == "python_zip":
                seen = set()
                for m in pkg.list_plain_zip(path):
                    if m.name.endswith("/"):
                        continue
                    rel = pkg.package_path(m.name)
                    if rel == "":
                        raise BuildError(
                            f"{part_file} holds {m.name}, a file outside its "
                            "folder: it is not the file VPMU knows."
                        )
                    content = b"".join(pkg.read_plain_member(path, m))
                    add_file(rel, content)
                    seen.add(rel)
                for needed in (
                    "bin/python2.7",
                    "lib/python2.7/os.py",
                    "lib/python2.7/site.py",
                    "LICENSE.txt",
                ):
                    if needed not in seen:
                        raise BuildError(
                            f"{part_file} holds no {needed}: it is not the "
                            "file VPMU knows."
                        )

            elif kind == "wheel":
                for m in pkg.list_plain_zip(path):
                    if m.name.endswith("/"):
                        continue
                    rel = pkg.package_path(m.name)
                    if rel == "":
                        raise BuildError(
                            f"{part_file} holds {m.name}, a file outside its "
                            "folder: it is not the file VPMU knows."
                        )
                    first = rel.split("/", 1)[0]
                    if first.lower().endswith(".data"):
                        continue
                    content = b"".join(pkg.read_plain_member(path, m))
                    add_file("lib/python2.7/site-packages/" + rel, content)

            elif kind == "sdl":
                project = part_file.split("-", 1)[0]
                for m in pkg.list_plain_zip(path):
                    if m.name.endswith("/"):
                        continue
                    rel = pkg.package_path(m.name)
                    if rel == "":
                        raise BuildError(
                            f"{part_file} holds {m.name}, a file outside its "
                            "folder: it is not the file VPMU knows."
                        )
                    if "/" in rel:
                        continue
                    if rel.lower().endswith(".dll"):
                        content = b"".join(pkg.read_plain_member(path, m))
                        add_file("sdl2/" + rel, content)
                    elif rel.lower().endswith(".txt"):
                        content = b"".join(pkg.read_plain_member(path, m))
                        add_file(f"sdl2/licences/{project}-{rel}", content)

            elif kind == "sdl_wheel":
                project = part_file.split("-", 1)[0]
                found_sdl2 = False
                for m in pkg.list_plain_zip(path):
                    if m.name.endswith("/"):
                        continue
                    rel = pkg.package_path(m.name)
                    if rel == "":
                        raise BuildError(
                            f"{part_file} holds {m.name}, a file outside its "
                            "folder: it is not the file VPMU knows."
                        )
                    if "/" not in rel:
                        continue
                    dir_part, fname = rel.rsplit("/", 1)
                    dir_lower = dir_part.lower()
                    if (
                        dir_lower.endswith("/dll") or dir_lower == "dll"
                    ) and ".so" in fname:
                        content = b"".join(pkg.read_plain_member(path, m))
                        soname = _elf_soname(content)
                        if not soname:
                            raise BuildError(
                                f"{part_file}'s {m.name} is no library "
                                "VPMU knows."
                            )
                        if (
                            soname.lower().startswith("libsdl2")
                            and ".so." in soname
                        ):
                            soname = soname[: soname.index(".so.") + 3]
                        if soname == "libSDL2-2.0.so":
                            found_sdl2 = True
                        add_file("sdl2/" + soname, content)
                    elif dir_lower.endswith(".dist-info") and fname.startswith(
                        "LICENSE"
                    ):
                        content = b"".join(pkg.read_plain_member(path, m))
                        add_file(f"sdl2/licences/{project}-{fname}", content)
                if not found_sdl2:
                    raise BuildError(
                        f"{part_file} holds no SDL2 library: it is not the "
                        "file VPMU knows."
                    )

            elif kind == "sdist":
                try:
                    raw_tar = gzip.decompress(Path(path).read_bytes())
                except (OSError, EOFError, gzip.BadGzipFile, zlib.error) as exc:
                    raise BuildError(
                        f"{part_file} is not a gzipped tar."
                    ) from exc
                tar_entries = _list_tar_bytes(raw_tar)
                take = part["take"]
                licence = part.get("licence")
                site = "lib/python2.7/site-packages/"
                taken_any = False
                for entry in tar_entries:
                    norm = pkg.package_path(entry.name)
                    if norm == "":
                        raise BuildError(
                            f"{part_file} holds {entry.name}, a file outside "
                            "its folder: it is not the file VPMU knows."
                        )
                    if "/" not in norm:
                        continue
                    top, rel = norm.split("/", 1)
                    rel_parts = rel.split("/")
                    if (
                        rel == take or rel.startswith(take + "/")
                    ) and not any(p in ("test", "tests") for p in rel_parts):
                        content = raw_tar[
                            entry.offset : entry.offset + entry.size
                        ]
                        add_file(site + rel, content)
                        taken_any = True
                    elif licence and rel == licence:
                        content = raw_tar[
                            entry.offset : entry.offset + entry.size
                        ]
                        base = rel.rsplit("/", 1)[-1]
                        proj = top.split("-", 1)[0]
                        add_file(f"{site}licences/{proj}-{base}", content)
                if not taken_any:
                    raise BuildError(
                        f"{part_file} holds no {take}: it is not the file "
                        "VPMU knows."
                    )
            else:
                raise BuildError(f"Unsupported kit part kind: {kind!r}")
    except pkg.PkgError as exc:
        raise BuildError(str(exc)) from exc

    return sorted(files.items(), key=lambda kv: kv[0])


# -- P-ROC (.pkg / decrypted .zip) builder ---------------------------------


def _proc_rom_of_program(entry, name: str) -> bool:
    """True when *name* is a .py/.pyc ROM extracted from entry['program']."""
    return bool(entry.get("program")) and (
        name.endswith(".py") or name.endswith(".pyc")
    )


def _match_proc_code_map(code_map, proc_sets):
    """Match a P-ROC code map against proc_sets by ROM sizes and CRCs.

    Returns (chosen_entry_or_None, chosen_folder_or_None).
    """
    for entry in proc_sets:
        entry_files = entry.get("files", [])
        if not entry_files:
            continue
        explicit_folder = entry.get("folder")
        if explicit_folder == "":
            folder = ""
            prefix = "game/"
        else:
            first_parts = entry_files[0][0].split("/")
            if len(first_parts) < 3 or first_parts[0] != "game":
                continue
            folder = first_parts[1]
            prefix = f"game/{folder}/"
        update_folder = entry.get("update_folder")
        in_zip = f"{update_folder}/" if update_folder else ""
        program = entry.get("program")
        ok = True
        for name, size, crc in entry_files:
            if not name.startswith(prefix):
                ok = False
                break
            if _proc_rom_of_program(entry, name):
                continue
            rel = in_zip + name[len(prefix) :]
            m = code_map.get(rel)
            if (
                m is None
                or m.size != size
                or (m.crc & 0xFFFFFFFF) != (crc & 0xFFFFFFFF)
            ):
                ok = False
                break
        if ok and program and (in_zip + program) not in code_map:
            ok = False
        if ok:
            return entry, folder
    return None, None


def _assets_at(path: str) -> int:
    """Index of the first 'assets/' path segment, or -1."""
    start = 0
    while True:
        at = path.find("assets/", start)
        if at == -1:
            return -1
        if at == 0 or path[at - 1] == "/":
            return at
        start = at + 1


def _proc_cabinet_assets(
    program: str,
    members,
    cabinet_path: Path,
    cabinet_file: str,
    shared_assets: bool = True,
):
    """Select assets from a cabinet /game zip, mirroring VPMU's proc_cabinet_assets.

    Returns ``(assets, version_folder)`` where ``assets`` is a list of
    ``(rel_below_assets, ZipMember)`` ordered with the newest version
    folder's assets first, then shared /game/assets. When
    ``shared_assets`` is False, no shared /game/assets layer is required.
    """
    by_path = {}
    for m in members:
        if m.name.endswith("/"):
            continue
        p = pkg.package_path(m.name)
        if p and not p.endswith("/"):
            by_path.setdefault(p, m)

    versions = {}
    for p in by_path:
        at = _assets_at(p)
        if at < 0:
            continue
        parent = p[:at]
        if parent not in versions and (parent + program) in by_path:
            delta_m = by_path.get(parent + "delta")
            if delta_m is None:
                versions[parent] = 0
            else:
                delta_bytes = b"".join(pkg.read_plain_member(cabinet_path, delta_m))
                versions[parent] = len(delta_bytes)

    if not versions:
        raise BuildError(
            f"{cabinet_file} holds no folder of the game's (its program "
            f"{program} and assets/): it is not a copy of a cabinet's /game."
        )
    version_folder = max(versions.items(), key=lambda kv: kv[1])[0]

    version_assets = []
    shared_assets_list = []
    for p, m in by_path.items():
        at = _assets_at(p)
        if at < 0:
            continue
        parent = p[:at]
        rel = p[at + len("assets/") :]
        if parent == version_folder:
            version_assets.append((rel, m))
        elif parent not in versions:
            shared_assets_list.append((rel, m))

    if not shared_assets_list and shared_assets:
        raise BuildError(
            f"{cabinet_file} holds no shared assets (the cabinet's "
            "/game/assets): the game's set needs them too."
        )
    return version_assets + shared_assets_list, version_folder


def identify_proc_package(package_path, db=None, key=None):
    """{"matched_set": <set name or None>, "candidate_sets": [...],
    "file_count": <members in the code map, 0 when unknown>}.
    For an encrypted .pkg without a key: match by the database's recorded
    package file name (PROC_SETS entries' "package", case-insensitive).
    For a plain .zip (such as Dutch Pinball's TBL-v1.15.zip) or when a
    key is given: open the package like build_proc_package does and
    identify by ROM sizes and CRCs. Never raises, and never stores the
    key anywhere."""
    try:
        db = _load_db(db)
        package_path = Path(package_path)
        basename = package_path.name
        proc_sets = list(getattr(db, "PROC_SETS", None) or [])
        candidate_sets = [e["set"] for e in proc_sets]
        is_plain_zip = basename.lower().endswith(".zip") and pkg.pkg_zip_length(
            package_path
        ) is None

        if key is None and not is_plain_zip:
            lower_name = basename.lower()
            matched = None
            for entry in proc_sets:
                pkg_name = entry.get("package") or ""
                if pkg_name and pkg_name.lower() == lower_name:
                    matched = entry["set"]
                    break
            return {
                "matched_set": matched,
                "candidate_sets": candidate_sets,
                "file_count": 0,
            }

        if key == "" and not is_plain_zip:
            return {
                "matched_set": None,
                "candidate_sets": candidate_sets,
                "file_count": 0,
            }

        try:
            zip_len = pkg.pkg_zip_length(package_path)
            if zip_len is not None:
                key_bytes = pkg.pkg_key(key)
                with pkg.PkgReader(package_path, key_bytes) as reader:
                    members = reader.list_members()
            elif basename.lower().endswith(".zip"):
                members = pkg.list_plain_zip(package_path)
            else:
                return {
                    "matched_set": None,
                    "candidate_sets": candidate_sets,
                    "file_count": 0,
                }
        except Exception:
            return {
                "matched_set": None,
                "candidate_sets": candidate_sets,
                "file_count": 0,
            }

        code_map = {}
        for m in members:
            if m.name.endswith("/"):
                continue
            rel = pkg.package_path(m.name)
            if rel == "":
                return {
                    "matched_set": None,
                    "candidate_sets": candidate_sets,
                    "file_count": 0,
                }
            if rel in code_map:
                prev = code_map[rel]
                if prev.size == m.size and prev.crc == m.crc:
                    continue
                return {
                    "matched_set": None,
                    "candidate_sets": candidate_sets,
                    "file_count": 0,
                }
            code_map[rel] = m

        chosen, _folder = _match_proc_code_map(code_map, proc_sets)
        return {
            "matched_set": chosen["set"] if chosen is not None else None,
            "candidate_sets": candidate_sets,
            "file_count": len(code_map),
        }
    except Exception:
        return {
            "matched_set": None,
            "candidate_sets": [],
            "file_count": 0,
        }


def build_proc_package(
    package_path,
    out_dir,
    expected_set=None,
    db=None,
    key=None,
    parts_consent=False,
    parts_root=None,
    fetcher=None,
    platform=None,
    progress=None,
    cabinet_assets_path=None,
):
    """Build a PinMAME ROM set from a P-ROC .pkg or decrypted .zip update."""
    db = _load_db(db)
    platform = _resolve_platform(platform)
    result = _family_result()
    result["system"] = "spooky"

    def stage(text):
        if progress is not None:
            progress(text)

    package_path = Path(package_path)
    basename = package_path.name
    out_dir = Path(out_dir)

    try:
        stage("opening update")
        zip_len = pkg.pkg_zip_length(package_path)
        if zip_len is not None:
            route = "encrypted"
        elif basename.lower().endswith(".zip"):
            route = "plain"
        elif basename.lower().endswith(".pkg"):
            result["error"] = (
                f"{basename} is not a P-ROC game's update (a Spooky Pinball "
                "or American Pinball .pkg): its length does not agree with "
                "its header."
            )
            return result
        else:
            result["error"] = f"{basename} is not a P-ROC game's update."
            return result

        with contextlib.ExitStack() as stack:
            if route == "encrypted":
                if key is None:
                    result["error"] = (
                        f"{basename} is encrypted with a key VPMU does not "
                        "have: build the set in VPMU's window, which asks "
                        "for the key, or with VPMU --build, which reads it."
                    )
                    return result
                if key == "":
                    result["error"] = (
                        "No key was given: the set is not built."
                    )
                    return result
                key_bytes = pkg.pkg_key(key)
                reader = stack.enter_context(
                    pkg.PkgReader(package_path, key_bytes)
                )
                members = reader.list_members()

                def read_member(m, r=reader):
                    return r.read_member(m)

            else:
                members = pkg.list_plain_zip(package_path)

                def read_member(m, p=package_path):
                    return pkg.read_plain_member(p, m)

            code_map = {}
            ordered_members = []
            for m in members:
                if m.name.endswith("/"):
                    continue
                rel = pkg.package_path(m.name)
                if rel == "":
                    raise BuildError(
                        f"{basename} holds {m.name}, a file outside the "
                        "update's folder: it is not an update VPMU takes."
                    )
                if rel in code_map:
                    prev = code_map[rel]
                    if prev.size == m.size and prev.crc == m.crc:
                        continue
                    raise BuildError(
                        f"{basename} holds {m.name} twice, different each "
                        "time: VPMU does not choose one."
                    )
                code_map[rel] = m
                ordered_members.append((rel, m))

            stage("identifying game")
            proc_sets = list(getattr(db, "PROC_SETS", None) or [])
            chosen, chosen_folder = _match_proc_code_map(code_map, proc_sets)

            if chosen is None:
                listing = ", ".join(
                    f"{e['set']} ({e['code']})" for e in proc_sets
                )
                result["error"] = (
                    "The update's files are not those of a version PinMAME "
                    f"has a set for (PinMAME's: {listing})."
                )
                return result

            set_name = chosen["set"]
            result["system"] = chosen.get("family") or "spooky"
            result["set"] = set_name
            result["title"] = chosen.get("title")

            if expected_set is not None and expected_set != set_name:
                result["error"] = (
                    f"expected set {expected_set} but the source contains "
                    f"set {set_name}"
                )
                return result

            _validate_set_name(set_name)
            final_path = out_dir / f"{set_name}.zip"
            result["path"] = str(final_path)
            if final_path.exists():
                result["already_present"] = True
                result["error"] = f"{set_name}.zip already exists in {out_dir}"
                return result

            prefix = f"game/{chosen_folder}/" if chosen_folder else "game/"
            update_folder = chosen.get("update_folder")
            in_zip = f"{update_folder}/" if update_folder else ""
            needs_cabinet = bool(chosen.get("cabinet_assets"))
            shared_assets = bool(chosen.get("shared_assets", True))
            full_version = chosen.get("full_version")
            game_name = (chosen.get("title") or set_name).split(" (")[0]

            if cabinet_assets_path is not None and not needs_cabinet:
                raise BuildError(
                    f"{Path(cabinet_assets_path).name} is not part of "
                    f"{game_name}'s set."
                )
            if cabinet_assets_path is None and needs_cabinet:
                full_ver_clause = (
                    f", or the full version {full_version}'s update"
                    if full_version
                    else ""
                )
                raise BuildError(
                    f"{game_name}'s updates hold only the files that changed: "
                    "choose a copy of a cabinet's /game too (a zip of it, "
                    f"with its version folder and assets/){full_ver_clause}, "
                    "which the set takes the rest of the game's assets from."
                )

            if platform == "linux" and chosen.get("unity") is not None:
                player = None
                for name, _size, _crc in chosen.get("files", []):
                    if name.startswith(prefix) and name.endswith(
                        "/main.x86_64"
                    ):
                        rel = name[len(prefix) :]
                        player = rel[: -len("/main.x86_64")]
                        break
                if (
                    player is not None
                    and f"{player}/main.x86_64" not in code_map
                ):
                    raise BuildError(
                        "The update has no Linux player for the game's "
                        f"display ({player}/main.x86_64)."
                    )

            playable = chosen.get("playable") or {}
            if playable.get(platform) is False:
                result["notes"].append(
                    f"{set_name} builds now; playing it on {platform} waits "
                    "for VPMU support."
                )

            kit = _gating_kit(chosen, platform)
            if kit:
                result["parts_info"] = [
                    {
                        "kind": p["kind"],
                        "detail": p["detail"],
                        "approx_mb": p["approx_mb"],
                    }
                    for p in chosen.get("parts", [])
                    if p.get("kind") != "python_kit"
                ]
            else:
                result["parts_info"] = [
                    {
                        "kind": p["kind"],
                        "detail": p["detail"],
                        "approx_mb": p["approx_mb"],
                    }
                    for p in chosen.get("parts", [])
                ]

            python_files = []
            if kit:
                stage("checking parts")
                effective_parts_root = (
                    Path(parts_root)
                    if parts_root is not None
                    else (out_dir.parent / "vpmu-parts")
                )
                roots = [
                    effective_parts_root / "artifacts",
                    package_path.parent,
                ]
                part_paths = {}
                missing = []
                for part in kit:
                    found = _part_present(part, roots)
                    if found is not None:
                        part_paths[part["file"]] = found
                    else:
                        missing.append(part)

                if missing and not parts_consent:
                    game_name = (chosen.get("title") or set_name).split(" (")[0]
                    needed_files = [
                        {
                            "file": p["file"],
                            "maker": p["maker"],
                            "url": p["url"],
                            "size": p["size"],
                            "sha256": p["sha256"],
                        }
                        for p in missing
                    ]
                    result["parts_needed"] = [
                        {
                            "kind": "python_kit",
                            "files": needed_files,
                            "total_bytes": sum(p["size"] for p in missing),
                        }
                    ]
                    file_list = ", ".join(
                        f"{p['file']} ({p['maker']})" for p in missing
                    )
                    result["error"] = (
                        f"{game_name} runs on Python 2.7 and the packages it "
                        f"imports, which VPMU does not ship: {file_list}. "
                        "Agree to fetch them from their makers when the "
                        "builder asks, or download them yourself and put "
                        "them beside the update."
                    )
                    return result

                if missing and parts_consent:
                    stage("fetching parts")
                    fetched = _fetch_parts(
                        missing, effective_parts_root, fetcher
                    )
                    part_paths.update(fetched)

                stage("assembling python kit")
                python_files = _assemble_python_kit(kit, part_paths)

            stage("writing set zip")
            write_entries = []
            taken_lower = set()
            for rel, m in ordered_members:
                if in_zip:
                    if not rel.startswith(in_zip):
                        raise BuildError(
                            f"{basename} holds {m.name}, a file outside its "
                            f"folder {in_zip}: it is not an update VPMU takes."
                        )
                    dest_rel = rel[len(in_zip) :]
                else:
                    dest_rel = rel
                dest_name = prefix + dest_rel
                taken_lower.add(dest_name.lower())
                write_entries.append(
                    (
                        dest_name,
                        m.size,
                        (lambda mem=m: read_member(mem)),
                    )
                )

            for py_rel, py_bytes in python_files:
                dest_name = "player/linux/python/" + py_rel
                taken_lower.add(dest_name.lower())
                write_entries.append(
                    (
                        dest_name,
                        len(py_bytes),
                        (lambda data=py_bytes: iter((data,))),
                    )
                )

            program_name = chosen.get("program")
            if program_name:
                stage("extracting game python")
                prog_member = code_map[in_zip + program_name]
                prog_bytes = b"".join(read_member(prog_member))
                tops = set(chosen.get("modules") or ())
                extracted = pyinstaller.extract_python(
                    prog_bytes, tops=tops, what=f"{basename}'s {program_name}"
                )
                for py_rel, py_bytes in extracted:
                    dest_name = prefix + py_rel
                    taken_lower.add(dest_name.lower())
                    write_entries.append(
                        (
                            dest_name,
                            len(py_bytes),
                            (lambda data=py_bytes: iter((data,))),
                        )
                    )

            if needs_cabinet:
                stage("reading cabinet assets")
                cab_path = Path(cabinet_assets_path)
                cab_name = cab_path.name
                cab_members = pkg.list_plain_zip(cab_path)
                full_prefix = f"{full_version}/" if full_version else ""
                full_ver_entries = []
                if full_prefix:
                    for m in cab_members:
                        if m.name.endswith("/"):
                            continue
                        p = pkg.package_path(m.name)
                        if p.startswith(full_prefix) and len(p) > len(full_prefix):
                            full_ver_entries.append((p[len(full_prefix) :], m))
                if full_ver_entries:
                    for rel, m in full_ver_entries:
                        dest_name = prefix + rel
                        key_lower = dest_name.lower()
                        if key_lower in taken_lower:
                            continue
                        taken_lower.add(key_lower)
                        write_entries.append(
                            (
                                dest_name,
                                m.size,
                                (lambda mem=m, p=cab_path: pkg.read_plain_member(p, mem)),
                            )
                        )
                else:
                    assets, _version_folder = _proc_cabinet_assets(
                        program_name or "start",
                        cab_members,
                        cab_path,
                        cab_name,
                        shared_assets=shared_assets,
                    )
                    for rel, m in assets:
                        dest_name = prefix + "assets/" + rel
                        key_lower = dest_name.lower()
                        if key_lower in taken_lower:
                            continue
                        taken_lower.add(key_lower)
                        write_entries.append(
                            (
                                dest_name,
                                m.size,
                                (lambda mem=m, p=cab_path: pkg.read_plain_member(p, mem)),
                            )
                        )

            crc_expect = {
                name: crc for name, _size, crc in chosen.get("files", [])
            }
            try:
                file_count, total_bytes, _crcs = _write_set_zip(
                    out_dir, set_name, write_entries, crc_expect=crc_expect
                )
            except _AlreadyPresent as exc:
                result["already_present"] = True
                result["error"] = str(exc)
                return result
            except BuildError as exc:
                msg = str(exc)
                if msg.startswith("CRC mismatch"):
                    result["error"] = (
                        "The files do not match the set. "
                        f"PinMAME's {set_name} is {chosen['code']}."
                    )
                else:
                    result["error"] = msg
                return result

            result["success"] = True
            result["file_count"] = file_count
            result["total_bytes"] = total_bytes
            result["error"] = None
            return result
    except (BuildError, pkg.PkgError, pyinstaller.PyInstallerError) as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


# -- Nested disk image view and filesystem enumeration ---------------------

_MAX_HEX_IMAGE = 64 * 1024 * 1024  # 64 MiB cap for Intel HEX images


class _NestedView:
    """A read_at view over a file stored inside an ExtVolume, so
    diskimg.partitions and ExtVolume can read a disk image nested in
    a file (Chicago Gaming's eMMC image inside a card image) where it
    lies, without spooling it to a temp file.
    Constructed from the parent view, the ExtVolume, and the file's
    Inode: the block list comes from vol._block_numbers(inode).
    Attributes: size. read_at(offset, length) mirrors
    diskimg._ImageView: negative offset/length raises ValueError;
    reads clamp to size; holes (physical block 0) and short reads
    zero-pad. close() is a no-op; support the context manager
    protocol."""

    def __init__(self, view, vol, inode):
        self._view = view
        self._vol = vol
        self._block_size = vol.block_size
        self._base = vol.base
        self.size = inode.size
        self._blocks = list(vol._block_numbers(inode))

    def read_at(self, offset, length):
        if offset < 0 or length < 0:
            raise ValueError("negative offset/length")
        if length == 0 or offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        bs = self._block_size
        out = bytearray()
        pos = offset
        remaining = length
        while remaining > 0:
            blk_idx = pos // bs
            in_blk = pos % bs
            take = min(remaining, bs - in_blk)
            phys = self._blocks[blk_idx] if blk_idx < len(self._blocks) else 0
            if phys == 0:
                out.extend(b"\x00" * take)
            else:
                chunk = self._view.read_at(
                    self._base + phys * bs + in_blk, take
                )
                if len(chunk) < take:
                    chunk = chunk + b"\x00" * (take - len(chunk))
                out.extend(chunk)
            pos += take
            remaining -= take
        return bytes(out)

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _image_filesystems(view):
    """Yield ExtVolumes of an image view in order: for each MBR
    partition in table order, the partition's own ext volume (when
    it parses as ext). Only the first level; nesting is the
    caller's job (see _cgc_machine_fs)."""
    for part in diskimg.partitions(view):
        try:
            vol = diskimg.ExtVolume(view, part)
        except diskimg.DiskImageError:
            continue
        yield vol


def _nested_filesystems(view, vol, found):
    """The ExtVolumes inside the nested image that `found` (a
    FoundFile in `vol`) holds: build a _NestedView from found's
    inode (vol.read_inode(found.inode)) and yield its partitions'
    ext volumes in order. Yield nothing when the file is not a
    regular file or has no readable partition table."""
    if found is None or found.kind != "file" or found.inode is None:
        return
    try:
        inode = vol.read_inode(found.inode)
        if not inode.is_reg:
            return
        nested = _NestedView(view, vol, inode)
    except diskimg.DiskImageError:
        return
    with nested:
        yield from _image_filesystems(nested)


# -- Chicago Gaming card / eMMC builder ------------------------------------


def _cgc_machine_fs(view, attempt):
    """The ExtVolume holding attempt["program"], or None.
    Enumerate candidate file systems in order: for each
    partition of the image (in order): the partition's own ext
    volume, then the ext volumes of the nested eMMC image that
    partition holds (when it holds one). The eMMC sits: when
    attempt["emmc"] starts with "/", at that path resolved in
    the partition's volume; otherwise as a file named
    attempt["emmc"] in the partition volume's root directory
    (match list_root() entry names exactly). The first
    candidate where resolve(attempt["program"]) returns a
    FoundFile with kind "file" is the machine's."""
    program = attempt["program"]
    emmc_spec = attempt.get("emmc") or ""
    for vol in _image_filesystems(view):
        try:
            prog = vol.resolve(program)
        except diskimg.DiskImageError:
            prog = None
        if prog is not None and prog.kind == "file":
            return vol
        if emmc_spec:
            emmc_found = None
            try:
                if emmc_spec.startswith("/"):
                    emmc_found = vol.resolve(emmc_spec)
                else:
                    for entry in vol.list_root():
                        if entry.name == emmc_spec:
                            emmc_found = vol.resolve("/" + entry.name)
                            break
            except diskimg.DiskImageError:
                emmc_found = None
            if emmc_found is not None and emmc_found.kind == "file":
                for nested_vol in _nested_filesystems(view, vol, emmc_found):
                    try:
                        prog = nested_vol.resolve(program)
                    except diskimg.DiskImageError:
                        prog = None
                    if prog is not None and prog.kind == "file":
                        return nested_vol
    return None


def _cgc_pick_set(attempt, attempt_sets, entries_by_set, taken):
    """Choose a CGC set from attempt_sets: all ROMs matching by size,
    else program file matching by size, else None."""
    for s in attempt_sets:
        _entry, roms = entries_by_set[s]
        if all(
            p in taken and taken[p].size == sz
            for p, sz, _crc in roms
        ):
            return s
    program = attempt["program"]
    for s in attempt_sets:
        _entry, roms = entries_by_set[s]
        if any(
            p == program and p in taken and taken[p].size == sz
            for p, sz, _crc in roms
        ):
            return s
    return None


def identify_cgc_image(image_path, db=None):
    """Identify a Chicago Gaming card or eMMC image.

    Returns {"matched_set": str|None, "candidate_sets": [names],
    "file_count": int}. Never raises.
    """
    try:
        db = _load_db(db)
        cgc_sets = list(getattr(db, "CGC_SETS", None) or [])
        cgc_by_set = {e["set"]: e for e in cgc_sets}
        cgc_roms_map = getattr(db, "CGC_ROMS", None) or {}
        attempts = list(family_recipes.CGC_ATTEMPTS)

        seen_sets = set()
        matched_set = None
        file_count = 0

        with diskimg.open_image(image_path) as view:
            for attempt in attempts:
                vol = _cgc_machine_fs(view, attempt)
                if vol is None:
                    continue
                attempt_sets = [
                    s for s in attempt["sets"] if s in cgc_by_set
                ]
                if not attempt_sets:
                    continue
                seen_sets.update(attempt_sets)
                entries_by_set = {
                    s: (
                        cgc_by_set[s],
                        list(cgc_roms_map.get(cgc_by_set[s]["roms"]) or []),
                    )
                    for s in attempt_sets
                }
                all_rom_paths = set()
                for s in attempt_sets:
                    for path, _sz, _crc in entries_by_set[s][1]:
                        all_rom_paths.add(path)
                taken = {}
                for path in sorted(all_rom_paths):
                    try:
                        found = vol.resolve(path)
                    except diskimg.DiskImageError:
                        found = None
                    if found is not None and found.kind == "file":
                        taken[path] = found
                if matched_set is None:
                    chosen = _cgc_pick_set(
                        attempt, attempt_sets, entries_by_set, taken
                    )
                    if chosen is not None:
                        matched_set = chosen
                        file_count = len(taken)
                    elif file_count == 0:
                        file_count = len(taken)

        candidate_sets = [
            e["set"] for e in cgc_sets if e["set"] in seen_sets
        ]
        return {
            "matched_set": matched_set,
            "candidate_sets": candidate_sets,
            "file_count": file_count,
        }
    except Exception:
        return {
            "matched_set": None,
            "candidate_sets": [],
            "file_count": 0,
        }


def build_cgc_image(
    image_path,
    out_dir,
    expected_set=None,
    db=None,
    platform=None,
    progress=None,
):
    """Build a PinMAME ROM set from a Chicago Gaming card or eMMC image."""
    db = _load_db(db)
    _resolve_platform(platform)
    result = _family_result()
    result["system"] = "cgc"

    def stage(text):
        if progress is not None:
            progress(text)

    out_dir = Path(out_dir)

    try:
        attempts = list(family_recipes.CGC_ATTEMPTS)
        if expected_set is not None:
            attempts = [a for a in attempts if expected_set in a["sets"]]
            if not attempts:
                result["error"] = (
                    f"expected set {expected_set} but no Chicago Gaming "
                    "recipe builds it"
                )
                return result

        cgc_sets = list(getattr(db, "CGC_SETS", None) or [])
        cgc_by_set = {e["set"]: e for e in cgc_sets}
        cgc_roms_map = getattr(db, "CGC_ROMS", None) or {}

        stage("scanning image")
        with diskimg.open_image(image_path) as view:
            machine_fs = None
            matched_attempt = None
            for attempt in attempts:
                vol = _cgc_machine_fs(view, attempt)
                if vol is not None:
                    machine_fs = vol
                    matched_attempt = attempt
                    break

            if machine_fs is None:
                if expected_set is not None and expected_set in cgc_by_set:
                    title = cgc_by_set[expected_set]["title"]
                    result["error"] = (
                        f"No {title} found in the image. Choose {title}'s "
                        "software for your machine, the card image in it, "
                        "or a dump of the machine's eMMC."
                    )
                else:
                    result["error"] = (
                        "No Chicago Gaming game found in the image. Choose "
                        "the game's software for your machine, the card "
                        "image in it, or a dump of the machine's eMMC."
                    )
                return result

            stage("identifying game")
            attempt_sets = [
                s for s in matched_attempt["sets"] if s in cgc_by_set
            ]
            entries_by_set = {
                s: (cgc_by_set[s], list(cgc_roms_map[cgc_by_set[s]["roms"]]))
                for s in attempt_sets
            }

            all_rom_paths = set()
            for s in attempt_sets:
                for path, _sz, _crc in entries_by_set[s][1]:
                    all_rom_paths.add(path)

            taken = {}
            for path in sorted(all_rom_paths):
                found = machine_fs.resolve(path)
                if found is not None and found.kind == "file":
                    taken[path] = found

            skip_names = {
                s.lower() for s in (matched_attempt.get("skip") or [])
            }
            skip_suffixes = tuple(
                s.lower() for s in (matched_attempt.get("skip_suffix") or [])
            )
            data_suffix = matched_attempt.get("data_suffix") or ""

            def _accept_data_name(name):
                lower = name.lower()
                if lower in skip_names:
                    return False
                if skip_suffixes and lower.endswith(skip_suffixes):
                    return False
                if data_suffix and not name.endswith(data_suffix):
                    return False
                return True

            data_dirs = [matched_attempt["data_dir"]] + list(
                matched_attempt.get("more_data") or []
            )
            for data_dir in data_dirs:
                dir_found = machine_fs.resolve(data_dir)
                if dir_found is None or dir_found.kind != "dir":
                    continue
                dir_prefix = data_dir.rstrip("/")
                if matched_attempt.get("recursive"):
                    for relpath, found in machine_fs.walk(dir_found.inode):
                        entry_name = relpath.rsplit("/", 1)[-1]
                        if not _accept_data_name(entry_name):
                            continue
                        guest = dir_prefix + "/" + relpath
                        if guest not in taken:
                            taken[guest] = found
                else:
                    for entry in machine_fs.list_dir(dir_found.inode):
                        if not _accept_data_name(entry.name):
                            continue
                        guest = dir_prefix + "/" + entry.name
                        if guest in taken:
                            continue
                        found = machine_fs.resolve(guest)
                        if found is None or found.kind != "file":
                            continue
                        taken[guest] = found

            chosen_set = _cgc_pick_set(
                matched_attempt, attempt_sets, entries_by_set, taken
            )

            if chosen_set is None:
                chosen_set = attempt_sets[-1]

            chosen_entry, chosen_roms = entries_by_set[chosen_set]
            code_str = chosen_entry["code"]
            result["set"] = chosen_set
            result["title"] = chosen_entry.get("title")
            result["parts_info"] = [
                {
                    "kind": p["kind"],
                    "detail": p["detail"],
                    "approx_mb": p["approx_mb"],
                }
                for p in chosen_entry.get("parts", [])
            ]

            for path, expected_size, _crc in chosen_roms:
                found = taken.get(path)
                if found is None:
                    result["error"] = (
                        f"The machine's root file system has no {path}. "
                        f"PinMAME's {chosen_set} is {code_str}."
                    )
                    return result
                if found.size != expected_size:
                    result["error"] = (
                        f"{path} is {found.size} bytes here and "
                        f"{expected_size} in the set. "
                        f"PinMAME's {chosen_set} is {code_str}."
                    )
                    return result

            if expected_set is not None and expected_set != chosen_set:
                result["error"] = (
                    f"expected set {expected_set} but the source contains "
                    f"set {chosen_set}"
                )
                return result

            chosen_rom_paths = {p for p, _sz, _crc in chosen_roms}
            other_rom_paths = all_rom_paths - chosen_rom_paths
            data_prefixes = tuple(d.rstrip("/") + "/" for d in data_dirs)

            selected = []
            has_data = False
            for guest in sorted(taken):
                in_data = guest.startswith(data_prefixes)
                if not in_data and guest in other_rom_paths:
                    continue
                if in_data:
                    has_data = True
                selected.append((guest, taken[guest]))

            _validate_set_name(chosen_set)
            final_path = out_dir / f"{chosen_set}.zip"
            result["path"] = str(final_path)
            if final_path.exists():
                result["already_present"] = True
                result["error"] = f"{chosen_set}.zip already exists in {out_dir}"
                return result

            stage("writing set zip")
            write_entries = [
                (
                    "root" + guest,
                    found.size,
                    (lambda f=found: f.chunks()),
                )
                for guest, found in selected
            ]
            crc_expect = {
                "root" + p: crc for p, _sz, crc in chosen_roms
            }
            try:
                file_count, total_bytes, _crcs = _write_set_zip(
                    out_dir, chosen_set, write_entries, crc_expect=crc_expect
                )
            except _AlreadyPresent as exc:
                result["already_present"] = True
                result["error"] = str(exc)
                return result
            except BuildError as exc:
                msg = str(exc)
                if msg.startswith("CRC mismatch"):
                    result["error"] = (
                        "The files do not match the set. "
                        f"PinMAME's {chosen_set} is {code_str}."
                    )
                else:
                    result["error"] = msg
                return result

            if not has_data:
                suffix_pat = "*" + data_suffix if data_suffix else "*"
                result["notes"].append(
                    f"No {matched_attempt['data_what']} "
                    f"({matched_attempt['data_dir']}/{suffix_pat}): "
                    "the game will not have them."
                )

            result["success"] = True
            result["file_count"] = file_count
            result["total_bytes"] = total_bytes
            result["error"] = None
            return result
    except (BuildError, diskimg.DiskImageError) as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


# -- Pedretti TOTAN card image builder -------------------------------------


def _totan_machine_fs(view, program_path):
    """The ExtVolume holding the TOTAN home directory and program file, or None."""
    for vol in _image_filesystems(view):
        try:
            has_home = any(e.name == "home" for e in vol.list_root())
            if not has_home:
                continue
            prog = vol.resolve(program_path)
        except diskimg.DiskImageError:
            continue
        if prog is not None and prog.kind == "file":
            return vol
    return None


def identify_totan_image(image_path, db=None):
    """Identify a Pedretti TOTAN card image.

    Returns {"matched_set": str|None, "candidate_sets": [names],
    "file_count": int}. Never raises.
    """
    try:
        db = _load_db(db)
        pedretti_sets = list(getattr(db, "PEDRETTI_SETS", None) or [])
        entry = next(
            (e for e in pedretti_sets if e.get("input_kind") == "card_image"),
            None,
        )
        if entry is None:
            return {
                "matched_set": None,
                "candidate_sets": [],
                "file_count": 0,
            }
        set_name = entry["set"]
        totan_files = list(getattr(db, "TOTAN_FILES", None) or [])
        if not totan_files:
            return {
                "matched_set": None,
                "candidate_sets": [],
                "file_count": 0,
            }
        program_path = totan_files[0][0]
        with diskimg.open_image(image_path) as view:
            machine_fs = _totan_machine_fs(view, program_path)
            if machine_fs is None:
                return {
                    "matched_set": None,
                    "candidate_sets": [],
                    "file_count": 0,
                }
            file_count = 0
            all_match = True
            for path, expected_size, _crc in totan_files:
                try:
                    found = machine_fs.resolve(path)
                except diskimg.DiskImageError:
                    found = None
                if found is not None and found.kind == "file":
                    file_count += 1
                    if found.size != expected_size:
                        all_match = False
                else:
                    all_match = False
            return {
                "matched_set": set_name if all_match else None,
                "candidate_sets": [set_name],
                "file_count": file_count,
            }
    except Exception:
        return {
            "matched_set": None,
            "candidate_sets": [],
            "file_count": 0,
        }


def build_totan_image(
    image_path,
    out_dir,
    expected_set=None,
    db=None,
    platform=None,
    progress=None,
):
    """Build the Pedretti Tales of the Arabian Nights set from a card image."""
    db = _load_db(db)
    _resolve_platform(platform)
    result = _family_result()
    result["system"] = "pedretti"

    def stage(text):
        if progress is not None:
            progress(text)

    out_dir = Path(out_dir)

    try:
        pedretti_sets = list(getattr(db, "PEDRETTI_SETS", None) or [])
        entry = next(
            (e for e in pedretti_sets if e.get("input_kind") == "card_image"),
            None,
        )
        if entry is None:
            result["error"] = "No TOTAN card-image set in database."
            return result

        set_name = entry["set"]
        version_text = (
            f"PinMAME's {set_name} is the game's version {entry['code']}."
        )
        totan_files = list(getattr(db, "TOTAN_FILES", None) or [])
        if not totan_files:
            result["error"] = "No TOTAN file list in database."
            return result
        program_path = totan_files[0][0]

        stage("scanning image")
        with diskimg.open_image(image_path) as view:
            machine_fs = _totan_machine_fs(view, program_path)

            if machine_fs is None:
                result["error"] = (
                    f"No Tales of the Arabian Nights program ({program_path}) "
                    "on the card."
                )
                return result

            result["set"] = set_name
            result["title"] = entry.get("title")
            result["parts_info"] = [
                {
                    "kind": p["kind"],
                    "detail": p["detail"],
                    "approx_mb": p["approx_mb"],
                }
                for p in entry.get("parts", [])
            ]

            if expected_set is not None and expected_set != set_name:
                result["error"] = (
                    f"expected set {expected_set} but the source contains "
                    f"set {set_name}"
                )
                return result

            stage("checking files")
            found_files = {}
            for path, expected_size, _crc in totan_files:
                found = machine_fs.resolve(path)
                if found is None or found.kind != "file":
                    result["error"] = (
                        f"The card has no {path}. {version_text}"
                    )
                    return result
                if found.size != expected_size:
                    result["error"] = (
                        f"{path} is {found.size} bytes here and "
                        f"{expected_size} in the set. {version_text}"
                    )
                    return result
                found_files[path] = found

            _validate_set_name(set_name)
            final_path = out_dir / f"{set_name}.zip"
            result["path"] = str(final_path)
            if final_path.exists():
                result["already_present"] = True
                result["error"] = f"{set_name}.zip already exists in {out_dir}"
                return result

            stage("writing set zip")
            write_entries = [
                (
                    "root" + path,
                    found_files[path].size,
                    (lambda f=found_files[path]: f.chunks()),
                )
                for path in sorted(found_files, key=lambda p: "root" + p)
            ]
            crc_expect = {
                "root" + path: crc for path, _sz, crc in totan_files
            }
            try:
                file_count, total_bytes, _crcs = _write_set_zip(
                    out_dir, set_name, write_entries, crc_expect=crc_expect
                )
            except _AlreadyPresent as exc:
                result["already_present"] = True
                result["error"] = str(exc)
                return result
            except BuildError as exc:
                msg = str(exc)
                if msg.startswith("CRC mismatch"):
                    result["error"] = (
                        f"The files do not match the set. {version_text}"
                    )
                else:
                    result["error"] = msg
                return result

            result["success"] = True
            result["file_count"] = file_count
            result["total_bytes"] = total_bytes
            result["error"] = None
            return result
    except (BuildError, diskimg.DiskImageError) as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


# -- Pedretti kit (.code + SD card) builder --------------------------------


def _hex_image(text_bytes):
    """The bytes an Intel HEX text loads, from its first data
    record's address on, gaps filled with 0xFF; None when the
    text is not Intel HEX. Records: type 0 data, type 2 (upper
    = value << 4), type 4 (upper = value << 16), type 1 ends
    the file. Lines that are not records are skipped; a line
    starting with ":" that does not parse makes the whole text
    not HEX (return None). Cap the image at 64 MiB."""
    if not isinstance(text_bytes, (bytes, bytearray)):
        return None
    upper = 0
    base_addr = None
    max_end = 0
    segments = []

    for raw_line in text_bytes.splitlines():
        line = raw_line.strip()
        if not line.startswith(b":"):
            continue
        hex_part = line[1:]
        if len(hex_part) < 10 or len(hex_part) % 2 != 0:
            return None
        try:
            rec = bytes.fromhex(hex_part.decode("ascii"))
        except (UnicodeDecodeError, ValueError):
            return None
        count = rec[0]
        if len(rec) != 5 + count:
            return None
        if (sum(rec) & 0xFF) != 0:
            return None
        addr = (rec[1] << 8) | rec[2]
        rec_type = rec[3]
        data = rec[4 : 4 + count]

        if rec_type == 0:
            full_addr = upper + addr
            if base_addr is None:
                base_addr = full_addr
            rel_off = full_addr - base_addr
            if rel_off < 0 or rel_off + count > _MAX_HEX_IMAGE:
                return None
            segments.append((rel_off, data))
            if rel_off + count > max_end:
                max_end = rel_off + count
        elif rec_type == 1:
            if count != 0:
                return None
            break
        elif rec_type == 2:
            if count != 2:
                return None
            upper = ((data[0] << 8) | data[1]) << 4
        elif rec_type == 4:
            if count != 2:
                return None
            upper = ((data[0] << 8) | data[1]) << 16

    if base_addr is None:
        return None
    out = bytearray(b"\xff") * max_end
    for rel_off, data in segments:
        out[rel_off : rel_off + len(data)] = data
    return bytes(out)


def _find_sibling_ci(folder, target_name):
    target_lower = target_name.lower()
    try:
        for child in Path(folder).iterdir():
            if child.name.lower() == target_lower and child.is_file():
                return child
    except OSError:
        return None
    return None


def build_pedretti_set(
    card_path,
    package_paths,
    out_dir,
    expected_set=None,
    db=None,
    platform=None,
    progress=None,
):
    """Build a PinMAME ROM set from a Pedretti kit (SD card + .code packages)."""
    db = _load_db(db)
    _resolve_platform(platform)
    result = _family_result()
    result["system"] = "pedretti"

    def stage(text):
        if progress is not None:
            progress(text)

    out_dir = Path(out_dir)
    pkg_list = [Path(p) for p in (package_paths or [])]
    card = Path(card_path) if card_path is not None else None

    try:
        pedretti_sets = list(getattr(db, "PEDRETTI_SETS", None) or [])
        candidates = [
            e for e in pedretti_sets if e.get("input_kind") == "code_package"
        ]
        kits = family_recipes.PEDRETTI_KITS

        chosen = None
        kit = None
        if expected_set is not None:
            for cand in candidates:
                if cand["set"] == expected_set and expected_set in kits:
                    chosen = cand
                    kit = kits[expected_set]
                    break
            if chosen is None:
                result["error"] = (
                    f"expected set {expected_set} but no Pedretti kit builds it"
                )
                return result
        else:
            if not pkg_list:
                result["error"] = (
                    "None of the packages is a Pedretti kit VPMU knows."
                )
                return result
            for cand in candidates:
                k = kits.get(cand["set"])
                if k is None:
                    continue
                pub_lower = {p.lower() for p in k.get("packages", [])}
                pstart = (k.get("package_start") or "").lower()
                for p in pkg_list:
                    bn = p.name.lower()
                    if bn in pub_lower or (pstart and bn.startswith(pstart)):
                        chosen = cand
                        kit = k
                        break
                if chosen is not None:
                    break
            if chosen is None:
                result["error"] = (
                    "None of the packages is a Pedretti kit VPMU knows."
                )
                return result

        set_name = chosen["set"]
        code_str = chosen["code"]
        result["set"] = set_name
        result["title"] = chosen.get("title")
        result["parts_info"] = [
            {
                "kind": p["kind"],
                "detail": p["detail"],
                "approx_mb": p["approx_mb"],
            }
            for p in chosen.get("parts", [])
        ]

        if card is None:
            for p in pkg_list:
                found_card = _find_sibling_ci(p.parent, kit["card"])
                if found_card is not None:
                    card = found_card
                    break
        if card is None:
            result["error"] = (
                f"{set_name} also needs the kit's SD card image, "
                f"{kit['card']}: choose it too, or put it beside the package."
            )
            return result

        have_lower = {p.name.lower() for p in pkg_list}
        search_dirs = []
        for d in [card.parent] + [p.parent for p in pkg_list]:
            if d not in search_dirs:
                search_dirs.append(d)
        for pub_name in kit.get("packages", []):
            if pub_name.lower() in have_lower:
                continue
            for d in search_dirs:
                found_pkg = _find_sibling_ci(d, pub_name)
                if found_pkg is not None:
                    pkg_list.append(found_pkg)
                    have_lower.add(found_pkg.name.lower())
                    break

        if not pkg_list:
            result["error"] = (
                f"{set_name} also needs the game's packages, "
                f"{' and '.join(kit['packages'])}: choose them too, "
                "or put them beside the card image."
            )
            return result

        stage("reading card image")
        with diskimg.open_image(card) as view:
            machine_fs = None
            for vol in _image_filesystems(view):
                try:
                    if any(e.name == "opt" for e in vol.list_root()):
                        machine_fs = vol
                        break
                except diskimg.DiskImageError:
                    continue

            if machine_fs is None:
                result["error"] = (
                    "The card image has no root file system of the kit's. "
                    f"Is this the kit's SD card image, {kit['card']}?"
                )
                return result

            card_files = {}
            for path in family_recipes.PEDRETTI_ROOT_FILES:
                found = machine_fs.resolve(path)
                if found is None or found.kind != "file":
                    result["error"] = (
                        f"The card image has no {path}. "
                        f"Is this the kit's SD card image, {kit['card']}?"
                    )
                    return result
                card_files[path] = found

            stage("reading packages")
            pkg_listings = []
            for pkg_path in pkg_list:
                try:
                    members = _list_tar_gz(pkg_path)
                except BuildError:
                    result["error"] = (
                        f"{pkg_path.name} is not a game package (.code)."
                    )
                    return result
                pkg_listings.append((pkg_path, members))

            first_sound = kit["sounds"][0] if kit.get("sounds") else ""

            def _matches_sound(members, sound):
                if not sound:
                    return False
                if sound.endswith("/"):
                    return any(m.name.startswith(sound) for m in members)
                return any(m.name == sound for m in members)

            pkg_listings.sort(
                key=lambda item: (
                    0 if _matches_sound(item[1], first_sound) else 1,
                    item[0].name,
                )
            )

            pkg_files = {}
            for pkg_path, members in pkg_listings:
                for member in members:
                    guest = family_recipes.pedretti_guest_of(kit, member.name)
                    if guest:
                        pkg_files[guest] = (pkg_path, member)

            wanted = {
                path: ("card", found) for path, found in card_files.items()
            }
            for guest, (pkg_path, member) in pkg_files.items():
                wanted[guest] = ("pkg", pkg_path, member)

            roms_attr = chosen["roms"].upper()
            rom_list = list(getattr(db, roms_attr, None) or [])

            for guest, expected_size, _crc in rom_list:
                src = wanted.get(guest)
                if src is None:
                    result["error"] = (
                        f"The set's files do not include {guest}. "
                        f"PinMAME's {set_name} is {code_str}."
                    )
                    return result
                actual_size = src[1].size if src[0] == "card" else src[2].size
                if actual_size != expected_size:
                    result["error"] = (
                        f"{guest} is {actual_size} bytes here and "
                        f"{expected_size} in the set. "
                        f"PinMAME's {set_name} is {code_str}."
                    )
                    return result

            fw_guest = "/" + kit["firmware"]
            classic_ok = False
            if fw_guest in wanted:
                fw_src = wanted[fw_guest]
                if fw_src[0] == "card":
                    fw_bytes = b"".join(fw_src[1].chunks())
                else:
                    fw_bytes = b"".join(
                        _tar_member_chunks(fw_src[1], fw_src[2])
                    )
                image = _hex_image(fw_bytes)
                classic_at = kit["classic_at"]
                classic_size = kit["classic_size"]
                classic_crc = kit["classic_crc"] & 0xFFFFFFFF
                if (
                    image is not None
                    and len(image) >= classic_at + classic_size
                    and (
                        zlib.crc32(
                            image[classic_at : classic_at + classic_size]
                        )
                        & 0xFFFFFFFF
                    )
                    == classic_crc
                ):
                    classic_ok = True
            result["notes"].append(
                kit["classic"] if classic_ok else kit["no_classic"]
            )

            for sound in kit.get("sounds", []):
                target = "/mnt/" + sound[len("update/") :]
                if target.endswith("/"):
                    present = any(g.startswith(target) for g in wanted)
                else:
                    present = target in wanted
                if not present:
                    result["notes"].append(
                        f"The packages hold no {sound}: "
                        "that game will have no sound."
                    )

            _validate_set_name(set_name)
            final_path = out_dir / f"{set_name}.zip"
            result["path"] = str(final_path)
            if final_path.exists():
                result["already_present"] = True
                result["error"] = f"{set_name}.zip already exists in {out_dir}"
                return result

            stage("writing set zip")
            write_entries = []
            for guest in sorted(wanted):
                src = wanted[guest]
                arcname = "root" + guest
                if src[0] == "card":
                    found = src[1]
                    write_entries.append(
                        (arcname, found.size, (lambda f=found: f.chunks()))
                    )
                else:
                    pkg_path, member = src[1], src[2]
                    write_entries.append(
                        (
                            arcname,
                            member.size,
                            (
                                lambda p=pkg_path, m=member: _tar_member_chunks(
                                    p, m
                                )
                            ),
                        )
                    )

            crc_expect = {
                "root" + guest: crc for guest, _sz, crc in rom_list
            }
            try:
                file_count, total_bytes, _crcs = _write_set_zip(
                    out_dir, set_name, write_entries, crc_expect=crc_expect
                )
            except _AlreadyPresent as exc:
                result["already_present"] = True
                result["error"] = str(exc)
                return result
            except BuildError as exc:
                msg = str(exc)
                if msg.startswith("CRC mismatch"):
                    result["error"] = (
                        "The files do not match the set. "
                        f"PinMAME's {set_name} is {code_str}."
                    )
                else:
                    result["error"] = msg
                return result

            result["success"] = True
            result["file_count"] = file_count
            result["total_bytes"] = total_bytes
            result["error"] = None
            return result
    except (BuildError, diskimg.DiskImageError) as exc:
        result["error"] = str(exc)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result
