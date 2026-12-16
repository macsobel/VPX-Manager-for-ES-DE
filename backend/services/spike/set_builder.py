"""Build PinMAME ROM sets for Stern Spike 2 games from SD-card images.

This is a port of VPMU's Spike 2 ROM-set builder (``BuildSpike2``):
it scans a raw Stern SD-card image (MBR partitions; a FAT boot
partition, an ext root partition and an ext games partition), identifies
which known set the image contains by matching file sizes against the
CRC database in ``sets_db.json`` (loaded by
:mod:`backend.services.spike.sets_db`), and writes the
set as a STORED (uncompressed) zip, verifying the CRC-32 of every ROM
file as it streams through.

Attribution: the algorithm and the CRC database are adapted from
**VPMUnleashed/vpmu** (https://github.com/VPMUnleashed/vpmu), whose
set-builder files (``src/vpmu-app/rombuild/sets.cpp``, ``sets.h`` and
``sets_data.cpp``) are licensed under the BSD 3-Clause License
(``// license:BSD-3-Clause``); see ``backend/services/spike/NOTICE.md``
and the ``attribution`` field of ``sets_db.json``.  No VPMU code is copied verbatim;
this is an independent Python reimplementation of the same behaviour.

Safety rules (mirroring the reference):

- A set zip that already exists in the output directory is never
  overwritten; the build reports ``already_present`` instead.
- The zip is written to ``<set>.zip.partial`` first and only renamed
  on success; any failure deletes the partial file.
- A ROM file whose CRC does not match the database fails the build.
  The kernel is the one exception: a kernel CRC (or size) mismatch is
  reported as a note and the build still succeeds, and a missing
  kernel is likewise only a note.  A missing root file for an
  identified set, however, is a hard error.
"""

import os
import re
import tempfile
import zipfile
import zlib
from pathlib import Path

from . import diskimg

__all__ = [
    "BuildError",
    "identify_image",
    "build_set",
    "expected_image",
    "sets_index",
]

_NO_SET_ERROR = "no set for this code version"
_ZIMAGE_11 = b"ZIMAGE     "  # raw 8.3 name of the boot kernel
_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)\s*$")
_SAFE_SET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class BuildError(Exception):
    """The image could not be turned into a set."""


# ── Database access ─────────────────────────────────────────────────


def _load_db(db):
    if db is not None:
        return db
    try:
        from . import sets_db
        return sets_db.load_database()
    except ImportError:  # pragma: no cover - sets_db ships with the app
        class _Empty:
            SPIKE2_ROOT = []
            SPIKE2_SETS = []
        return _Empty()


def _root_entries(db):
    return list(getattr(db, "SPIKE2_ROOT", []) or [])


def _set_entries(db):
    return list(getattr(db, "SPIKE2_SETS", []) or [])


# ── Image scanning ──────────────────────────────────────────────────


class _TreeFile:
    __slots__ = ("relpath", "found")

    def __init__(self, relpath, found):
        self.relpath = relpath
        self.found = found


class _Scan:
    def __init__(self):
        self.kernel = None            # FoundFile or None
        self.root_partition_found = False
        self.root_files = {}          # "root/..." name -> FoundFile
        self.game_folder = None       # str or None
        self.game_tree = []           # [_TreeFile]
        self.notes = []               # [str]


def _walk_game_tree(vol, dir_inode, folder, prefix_parts, out, notes,
                    visited=None):
    """Collect regular files under a game folder, noting symlinks."""
    if visited is None:
        visited = set()
    if dir_inode in visited:
        return
    visited.add(dir_inode)
    for entry in vol.list_dir(dir_inode):
        inode = vol.read_inode(entry.inode)
        parts = prefix_parts + [entry.name]
        relpath = "/".join(parts)
        if inode.is_dir:
            _walk_game_tree(vol, entry.inode, folder, parts, out, notes,
                            visited)
        elif inode.is_reg:
            out.append(_TreeFile(relpath, vol._found(entry.name, inode)))
        elif inode.is_symlink:
            notes.append(
                f"skipped symlink: games/{folder}/{relpath}")
        else:
            notes.append(
                f"skipped non-regular file: games/{folder}/{relpath}")


def _scan_image(image, db):
    scan = _Scan()
    root_names = [name for name, _size, _crc in _root_entries(db)]
    parts = diskimg.partitions(image)
    # Scan in partition-start order (the order partitions appear on
    # the card); game candidates remember this order for tie-breaking.
    ordered = sorted(parts, key=lambda p: p.start_sector)
    game_candidates = []  # (start_sector, seq, folder, tree, notes)
    seq = 0
    for part in ordered:
        # FAT: the first ZIMAGE found wins.
        if scan.kernel is None:
            try:
                fat = diskimg.FatVolume(image, part)
                found = fat.find_root_file(_ZIMAGE_11)
                if found is not None:
                    scan.kernel = found
            except Exception:
                pass
        # ext volumes.
        try:
            vol = diskimg.ExtVolume(image, part)
            root_listing = vol.list_root()
        except Exception:
            continue
        root_names_in_listing = {e.name for e in root_listing}
        if (not scan.root_partition_found
                and {"lib", "etc", "usr"} <= root_names_in_listing):
            scan.root_partition_found = True
            for full_name in root_names:
                if not full_name.startswith("root/"):
                    continue
                path = "/" + full_name[len("root/"):]
                try:
                    found = vol.resolve(path)
                except Exception:
                    found = None
                if found is not None and found.kind == "file":
                    scan.root_files[full_name] = found
        # Game folders: any subdirectory of the partition root whose
        # listing contains both "game" and "image.bin".
        for entry in root_listing:
            try:
                inode = vol.read_inode(entry.inode)
            except Exception:
                continue
            if not inode.is_dir:
                continue
            try:
                sub_listing = vol.list_dir(entry.inode)
            except Exception:
                continue
            sub_names = {e.name for e in sub_listing}
            if {"game", "image.bin"} <= sub_names:
                tree = []
                notes = []
                _walk_game_tree(vol, entry.inode, entry.name, [],
                                tree, notes)
                game_candidates.append(
                    (part.start_sector, seq, entry.name, tree, notes))
                seq += 1
    if game_candidates:
        game_candidates.sort(key=lambda c: (c[0], c[1]))
        _start, _seq, folder, tree, notes = game_candidates[0]
        scan.game_folder = folder
        scan.game_tree = tree
        scan.notes.extend(notes)
    if scan.kernel is None:
        scan.notes.append("kernel (boot/zImage) not found on the image")
    return scan


def _identify(scan, db):
    """(candidate_sets, matched_set_entry or None) for a scan."""
    if scan.game_folder is None:
        return [], None
    candidates = [s for s in _set_entries(db)
                  if s.get("folder") == scan.game_folder]
    top_level = {}
    for tree_file in scan.game_tree:
        if "/" not in tree_file.relpath:
            top_level[tree_file.relpath] = tree_file.found
    root_sizes = {name: f.size for name, f in scan.root_files.items()}
    for entry in candidates:
        ok = True
        for name, size, _crc in entry.get("own", []):
            found = top_level.get(name)
            if found is None or found.size != size:
                ok = False
                break
        if not ok:
            continue
        # Root files: every resolved root file must match by size.
        # A root file that could not be resolved does not disqualify
        # the set here; it becomes a hard error when the set is built.
        for name, size, _crc in _root_entries(db):
            if name in root_sizes and root_sizes[name] != size:
                ok = False
                break
        if ok:
            return candidates, entry
    return candidates, None


def _scan_and_identify(image_path, db):
    with diskimg.open_image(image_path) as image:
        scan = _scan_image(image, db)
        candidates, matched = _identify(scan, db)
        return scan, candidates, matched


# ── Public API ──────────────────────────────────────────────────────


def identify_image(image_path, db=None):
    """Identify the game/set on a Stern SD-card image.

    Returns {"game_folder", "matched_set", "candidate_sets",
    "kernel_found", "root_partition_found", "game_file_count"}.
    """
    db = _load_db(db)
    scan, candidates, matched = _scan_and_identify(image_path, db)
    return {
        "game_folder": scan.game_folder,
        "matched_set": matched["set"] if matched else None,
        "candidate_sets": [s["set"] for s in candidates],
        "kernel_found": scan.kernel is not None,
        "root_partition_found": scan.root_partition_found,
        "game_file_count": len(scan.game_tree),
    }


def _version_of(entry):
    title = (entry.get("title") or "").strip()
    m = _VERSION_RE.search(title)
    return m.group(1) if m else None


def expected_image(set_name, db=None):
    """Expected SD-image download name pattern for a set, or None."""
    db = _load_db(db)
    for entry in _set_entries(db):
        if entry.get("set") == set_name:
            version = _version_of(entry)
            if version is None:
                return None
            folder = entry.get("folder")
            return {
                "set": entry["set"],
                "folder": folder,
                "version": version,
                "image_display": (
                    f"{folder}-{version.replace('.', '_')}"
                    ".Release.*G.sdcard.raw.zip"
                ),
            }
    return None


def sets_index(db=None):
    """[{"set", "folder", "version"}] for every known set."""
    db = _load_db(db)
    return [
        {
            "set": entry["set"],
            "folder": entry.get("folder"),
            "version": _version_of(entry),
        }
        for entry in _set_entries(db)
    ]


# ── Building ────────────────────────────────────────────────────────


def _result():
    return {
        "success": False,
        "set": None,
        "title": None,
        "path": None,
        "file_count": 0,
        "total_bytes": 0,
        "notes": [],
        "error": None,
        "already_present": False,
    }


def build_set(image_path, out_dir, expected_set=None, db=None,
              progress=None):
    """Build the set zip for a Stern SD-card image.

    Returns a result dict (see module docstring / _result()); failures
    are reported in the dict, not raised.
    """
    db = _load_db(db)
    result = _result()

    def stage(text):
        if progress is not None:
            progress(text)

    out_dir = Path(out_dir)
    partial_path = None
    try:
        stage("scanning image")
        with diskimg.open_image(image_path) as image:
            scan = _scan_image(image, db)
            candidates, matched = _identify(scan, db)
            result["notes"] = list(scan.notes)
            if matched is None:
                result["error"] = _NO_SET_ERROR
                return result
            set_name = matched["set"]
            result["set"] = set_name
            result["title"] = matched.get("title")
            if expected_set is not None and expected_set != set_name:
                result["error"] = (
                    f"expected set {expected_set} but the image "
                    f"contains set {set_name}"
                )
                return result

            if not _SAFE_SET_RE.fullmatch(set_name) or ".." in set_name:
                raise BuildError(f"unsafe set name in database: {set_name!r}")
            final_path = out_dir / f"{set_name}.zip"
            if final_path.parent != out_dir:
                raise BuildError(f"unsafe set name in database: {set_name!r}")
            result["path"] = str(final_path)
            if final_path.exists():
                result["already_present"] = True
                result["error"] = (
                    f"{set_name}.zip already exists in {out_dir}")
                return result

            # Root files for the set: every SPIKE2_ROOT file, in
            # database order; a missing one is a hard error.
            stage("checking root files")
            root_plan = []  # (entry_name, FoundFile, (size, crc))
            root_db = {name: (size, crc)
                       for name, size, crc in _root_entries(db)}
            for name, size, crc in _root_entries(db):
                found = scan.root_files.get(name)
                if found is None:
                    raise BuildError(
                        f"missing root file for set {set_name}: {name}")
                root_plan.append((name, found, (size, crc)))

            own_db = {name: (size, crc)
                      for name, size, crc in matched.get("own", [])}

            # Plan the zip entries in order: game tree, root files,
            # kernel. Entry names mirror VPMU's layout exactly: the
            # game folder's files at their paths relative to the game
            # folder ("game", "image.bin", "assets/..."), the root
            # partition's files under "root/...", the kernel as
            # "boot/zImage". VPMU's set reader (spike2_set.cpp) maps
            # any other entry to /games/<folder>/<name>, so a
            # "games/<folder>/" prefix here would put every game file
            # where the guest never looks.
            plan = []  # (entry_name, FoundFile, expected or None, kind)
            tree_sorted = sorted(
                scan.game_tree,
                key=lambda tf: tuple(tf.relpath.split("/")))
            for tree_file in tree_sorted:
                expected = None
                if "/" not in tree_file.relpath:
                    expected = own_db.get(tree_file.relpath)
                plan.append((
                    tree_file.relpath,
                    tree_file.found, expected, "game"))
            for entry_name, found, expected in root_plan:
                plan.append((entry_name, found, expected, "root"))
            kernel_expected = None
            if matched.get("kernel"):
                _kname, ksize, kcrc = matched["kernel"]
                kernel_expected = (ksize, kcrc)
            if scan.kernel is not None:
                plan.append(("boot/zImage", scan.kernel,
                             kernel_expected, "kernel"))

            seen_lower = {}
            for entry_name, _f, _e, _k in plan:
                key = entry_name.lower()
                if key in seen_lower:
                    raise BuildError(
                        "duplicate zip entry (case-insensitive): "
                        f"{entry_name} vs {seen_lower[key]}")
                seen_lower[key] = entry_name

            stage("writing set zip")
            out_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(out_dir),
                prefix=f".{set_name}.",
                suffix=".zip.partial",
            )
            os.close(fd)
            partial_path = Path(tmp_name)
            file_count = 0
            total_bytes = 0
            with zipfile.ZipFile(partial_path, "w",
                                 compression=zipfile.ZIP_STORED,
                                 allowZip64=True) as zf:
                for entry_name, found, expected, kind in plan:
                    crc = 0
                    count = 0
                    zinfo = zipfile.ZipInfo(
                        entry_name, date_time=(1980, 1, 1, 0, 0, 0))
                    zinfo.compress_type = zipfile.ZIP_STORED
                    zinfo.external_attr = 0o644 << 16
                    with zf.open(zinfo, mode="w",
                                 force_zip64=True) as sink:
                        for chunk in found.chunks():
                            if not chunk:
                                continue
                            sink.write(chunk)
                            crc = zlib.crc32(chunk, crc)
                            count += len(chunk)
                    crc &= 0xFFFFFFFF
                    if expected is not None:
                        exp_size, exp_crc = expected
                        if count != exp_size or crc != exp_crc:
                            if kind == "kernel":
                                result["notes"].append(
                                    "kernel (boot/zImage) does not match "
                                    f"the database for set {set_name} "
                                    f"(size {count} vs {exp_size}, CRC "
                                    f"{crc:08x} vs {exp_crc:08x}); "
                                    "keeping it anyway")
                            else:
                                raise BuildError(
                                    f"CRC/size mismatch for {entry_name}: "
                                    f"size {count} vs {exp_size}, CRC "
                                    f"{crc:08x} vs {exp_crc:08x}")
                    file_count += 1
                    total_bytes += count
            stage("finalizing")
            try:
                os.link(partial_path, final_path)
            except FileExistsError:
                result["already_present"] = True
                result["error"] = (
                    f"{set_name}.zip already exists in {out_dir}")
                return result
            except OSError:
                # Filesystems without hardlink support (e.g. FAT/exFAT):
                # re-check before replacing.
                if final_path.exists():
                    result["already_present"] = True
                    result["error"] = (
                        f"{set_name}.zip already exists in {out_dir}")
                    return result
                os.replace(partial_path, final_path)
                partial_path = None
            else:
                try:
                    partial_path.unlink()
                except OSError:
                    pass
                partial_path = None
            result["success"] = True
            result["file_count"] = file_count
            result["total_bytes"] = total_bytes
            result["error"] = None
            return result
    except BuildError as e:
        result["error"] = str(e)
    except Exception as e:  # unreadable image, I/O errors, ...
        result["error"] = f"{type(e).__name__}: {e}"
    finally:
        if partial_path is not None:
            try:
                Path(partial_path).unlink()
            except OSError:
                pass
    return result
