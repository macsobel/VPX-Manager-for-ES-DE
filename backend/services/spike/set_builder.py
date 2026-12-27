"""Build PinMAME ROM sets for Stern Spike games from SD-card images.

This is a port of VPMU's ROM-set builders (``BuildSpike2`` and
``BuildSpike1``): it scans a raw Stern SD-card image (MBR partitions;
a FAT boot partition, an ext root partition and an ext games partition),
identifies which known set the image contains by matching file sizes
against the CRC database in ``sets_db.json`` (loaded by
:mod:`backend.services.spike.sets_db`), and writes the
set as a STORED (uncompressed) zip, verifying the CRC-32 of every ROM
file as it streams through.

Spike 1 sources are SD-card images (flat game folder, no kernel or
root files) and Stern ``.spk`` update packages (see
:mod:`backend.services.spike.spk`).  The system is dispatched
structurally — a ``.spk`` container, or a card whose game folder has
no ``conagent`` and no Spike 2 kernel/root markers, is Spike 1 —
never by which database list happened to match.  A Spike 1 set is a
flat zip of exactly the set's files under their bare names, written
without forced ZIP64 extras (PinMAME's unzip is older than VPMU's
reader).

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

from . import diskimg, spk

__all__ = [
    "BuildError",
    "identify_image",
    "identify_source",
    "build_set",
    "expected_image",
    "set_entry",
    "sets_index",
    "spike1_sets",
    "spike1_set_names",
    "pinmame_only_spike1",
    "PINMAME_SPIKE1_EXTRA",
]

_NO_SET_ERROR = "no set for this code version"
_ZIMAGE_11 = b"ZIMAGE     "  # raw 8.3 name of the boot kernel
_VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+)\b")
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


# ── Spike 1 set data ────────────────────────────────────────────────

# Sets PinMAME defines for Spike 1 that the extraction database (built
# from VPMU's data) does not carry — Ghostbusters 1.12 and 1.13 exist
# in PinMAME as clones of the 1.17 parent.  They are recognized (so a
# table asking for one is understood and a card of that version gets
# the right explanation) but cannot be built until the database
# carries their file lists.
PINMAME_SPIKE1_EXTRA = {
    "gbust_112h": ("ghostbusters_le", "1.12.0"),
    "gbust_112": ("ghostbusters_pro", "1.12.0"),
    "gbust_113h": ("ghostbusters_le", "1.13.0"),
    "gbust_113": ("ghostbusters_pro", "1.13.0"),
}


def spike1_sets(db=None):
    """The database's Spike 1 set entries (set, folder, title,
    video_key, files as ``(name, size, crc)`` tuples)."""
    db = _load_db(db)
    return list(getattr(db, "SPIKE1_SETS", []) or [])


def pinmame_only_spike1():
    """``{set name: (folder, version)}`` PinMAME defines but the
    builder database lacks."""
    return dict(PINMAME_SPIKE1_EXTRA)


def spike1_set_names(db=None):
    """Every known Spike 1 set name (database + PinMAME-only).

    The PinMAME-only sets are static knowledge about PinMAME, layered
    over the real database; when a caller injects its own database
    object, only that database's sets are reported."""
    names = {s.get("set") for s in spike1_sets(db) if s.get("set")}
    if db is None:
        names.update(PINMAME_SPIKE1_EXTRA)
    return names


_VERSION_RE_LOOSE = re.compile(r"(\d+\.\d+(?:\.\d+)?)\s*$")


def _spike1_version(entry):
    """The set's version, parsed from its title (``1.17.0``; a few
    sets carry a two-part version like ``1.01``)."""
    m = _VERSION_RE_LOOSE.search((entry.get("title") or "").strip())
    return m.group(1) if m else None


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
                  if _folder_eq(s.get("folder"), scan.game_folder)]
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


# ── Spike 1 scanning ────────────────────────────────────────────────


class _S1Collection:
    """One Spike 1 game folder's files, flattened to bare names."""

    __slots__ = ("folder", "files", "notes", "duplicates", "compressed",
                 "elg")

    def __init__(self, folder, elg=False):
        self.folder = folder
        self.files = {}        # bare name -> FoundFile
        self.notes = []
        self.duplicates = []   # bare names offered more than once
        self.compressed = set()  # bare names stored compressed (.spk)
        self.elg = elg

    def put(self, name, found, compressed=False):
        if name in self.files:
            if name not in self.duplicates:
                self.duplicates.append(name)
            return
        self.files[name] = found
        if compressed:
            self.compressed.add(name)


def _collect_spike1_folder(vol, dir_inode, folder, flatten):
    """Top-level files of a game folder plus one flattened subfolder
    (``video/`` on cards, ``sounds/`` for ELG sets)."""
    coll = _S1Collection(folder, elg=folder.endswith("-elg"))
    for entry in vol.list_dir(dir_inode):
        inode = vol.read_inode(entry.inode)
        if inode.is_reg:
            coll.put(entry.name, vol._found(entry.name, inode))
        elif inode.is_dir and entry.name in flatten:
            for sub in vol.list_dir(entry.inode):
                sinode = vol.read_inode(sub.inode)
                if sinode.is_reg:
                    coll.put(sub.name, vol._found(sub.name, sinode))
                elif sinode.is_symlink:
                    coll.notes.append(
                        f"skipped symlink: {folder}/{entry.name}/{sub.name}")
        elif inode.is_symlink:
            coll.notes.append(f"skipped symlink: {folder}/{entry.name}")
    return coll


def _folder_eq(a, b):
    """Folder-name equality, case-insensitive.

    Database folders are mixed-case (``WN``, ``GOT_LE``) while card
    folders, .spk group names and download names are not reliably
    cased the same way; spike_service's folder matching has always
    compared case-insensitively, and the builder now matches it.
    """
    return (a or "").lower() == (b or "").lower()


def _scan_spike1_image(image, db):
    """Collect Spike 1 game folders from every ext partition."""
    collections = []
    known_folders = {(s.get("folder") or "").lower()
                     for s in spike1_sets(db)}
    parts = sorted(diskimg.partitions(image), key=lambda p: p.start_sector)
    for part in parts:
        try:
            vol = diskimg.ExtVolume(image, part)
            root_listing = vol.list_root()
        except Exception:
            continue
        root_names = {e.name for e in root_listing}
        # ELG: the games live inside the root filesystem, under
        # /usr/local/games/<name>-elg.
        if {"lib", "etc", "usr"} <= root_names:
            try:
                games = vol.resolve("/usr/local/games")
            except Exception:
                games = None
            if games is not None and games.kind == "dir" and games.inode:
                try:
                    game_dirs = vol.list_dir(games.inode)
                except Exception:
                    game_dirs = []
                for entry in game_dirs:
                    try:
                        inode = vol.read_inode(entry.inode)
                    except Exception:
                        continue
                    if not inode.is_dir:
                        continue
                    if entry.name.lower() in known_folders or \
                            entry.name.endswith("-elg"):
                        collections.append(_collect_spike1_folder(
                            vol, entry.inode, entry.name, ("sounds",)))
        # Flat game folders at the partition root.
        for entry in root_listing:
            try:
                inode = vol.read_inode(entry.inode)
            except Exception:
                continue
            if not inode.is_dir:
                continue
            try:
                sub_names = {e.name for e in vol.list_dir(entry.inode)}
            except Exception:
                continue
            if ({"game", "image.bin"} <= sub_names
                    or "gamer" in sub_names
                    or entry.name.lower() in known_folders):
                collections.append(_collect_spike1_folder(
                    vol, entry.inode, entry.name, ("video",)))
    return collections


def _spk_collections(pkg):
    """One collection per .spk group, names flattened like a card's."""
    collections = []
    for group in pkg.groups:
        coll = _S1Collection(group.folder,
                             elg=group.folder.endswith("-elg"))
        prefix = group.folder + "/"
        for entry in group.entries:
            name = entry.name.replace("\\", "/").lstrip("/")
            rel = name[len(prefix):] if name.startswith(prefix) else name
            if "/" not in rel:
                coll.put(rel, pkg.found_file(group, entry),
                         compressed=entry.compressed)
            elif rel.startswith("video/") and "/" not in rel[6:]:
                coll.put(rel[6:], pkg.found_file(group, entry),
                         compressed=entry.compressed)
        collections.append(coll)
    return collections


def _dispatch_system(scan, collections):
    """Structural Spike 1 vs Spike 2 dispatch — decided by the source's
    structure (an ELG root filesystem, or a game folder without the
    Spike 2 ``conagent``/kernel/root markers), never by which database
    list matched."""
    if any(c.elg for c in collections):
        return "spike1"
    if scan.game_folder is not None:
        top = {tf.relpath for tf in scan.game_tree if "/" not in tf.relpath}
        if ("conagent" in top or scan.kernel is not None
                or scan.root_partition_found):
            return "spike2"
        return "spike1"
    if collections:
        return "spike1"
    return None


def _crc_of(found):
    crc = 0
    for chunk in found.chunks():
        if chunk:
            crc = zlib.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


def _disambiguate_spike1(coll, entries):
    """Pick among same-folder sets whose files all match by size:
    CRC the smallest file whose expected CRC differs."""
    by_name = {}
    for entry in entries:
        for name, size, crc in entry.get("files", []):
            by_name.setdefault(name, set()).add((size, crc))
    differing = [n for n, vals in by_name.items()
                 if len(vals) > 1 and n in coll.files]
    if not differing:
        return None
    name = min(differing, key=lambda n: coll.files[n].size)
    crc = _crc_of(coll.files[name])
    winners = []
    for entry in entries:
        for n, _s, c in entry.get("files", []):
            if n == name:
                if c == crc:
                    winners.append(entry)
                break
    return winners[0] if len(winners) == 1 else None


def _identify_spike1(collections, db):
    """(collection, candidate entries, matched entry or None).

    Size-match first (the Phase 1 rule); CRC only breaks a tie, and
    never ``image.bin`` — it differs per card by design."""
    best = None  # (collection, candidates) with candidates but no match
    for coll in collections:
        candidates = [s for s in spike1_sets(db)
                      if _folder_eq(s.get("folder"), coll.folder)]
        size_matches = []
        for entry in candidates:
            ok = True
            for name, size, _crc in entry.get("files", []):
                found = coll.files.get(name)
                if found is None or found.size != size:
                    ok = False
                    break
            if ok:
                size_matches.append(entry)
        if len(size_matches) == 1:
            return coll, candidates, size_matches[0]
        if len(size_matches) > 1:
            matched = _disambiguate_spike1(coll, size_matches)
            if matched is not None:
                return coll, candidates, matched
        if candidates and best is None:
            best = (coll, candidates)
    if best is not None:
        return best[0], best[1], None
    if collections:
        return collections[0], [], None
    return None, [], None


def _delta_collection(collections, db):
    """The game group of a .spk delta (update-only) package: it has
    ``game`` but no ``image.bin``, while every database set for its
    folder needs one.  Returns the collection or None."""
    for coll in collections:
        if "game" not in coll.files or "image.bin" in coll.files:
            continue
        sets = [s for s in spike1_sets(db)
                if _folder_eq(s.get("folder"), coll.folder)]
        if sets and all(
                any(n == "image.bin" for n, _s, _c in s.get("files", []))
                for s in sets):
            return coll
    return None


def _spike1_no_match_error(coll, candidates, expected_set):
    """Plain-language explanation when a Spike 1 source matches no
    buildable set — distinguishing a version PinMAME doesn't support
    from one the builder database hasn't caught up with."""
    if expected_set and expected_set in PINMAME_SPIKE1_EXTRA:
        folder, version = PINMAME_SPIKE1_EXTRA[expected_set]
        return (
            f"PinMAME supports {expected_set} ({folder} {version}), but "
            "this builder's database doesn't carry its file list yet, "
            "so the set can't be built.")
    folder = coll.folder if coll is not None else None
    if candidates:
        versions = ", ".join(sorted(
            {_spike1_version(c) or "?" for c in candidates}))
        return (
            f"the game code in {folder} doesn't match any Spike 1 set "
            f"this builder knows for that game (known versions: "
            f"{versions}). It may be a version PinMAME doesn't support, "
            "or one the builder database hasn't caught up with yet.")
    if folder:
        return (
            f"no Spike 1 set in the builder database uses the game "
            f"folder {folder!r} — this version isn't in the builder "
            "database yet.")
    return _NO_SET_ERROR


# ── Public API ──────────────────────────────────────────────────────


def _is_gzip_file(path) -> bool:
    """True when path begins with the gzip magic bytes (0x1f 0x8b)."""
    try:
        with open(path, "rb") as f:
            return f.read(2) == b"\x1f\x8b"
    except OSError:
        return False


def identify_source(source_path, db=None, key=None):
    """Identify the game/set in a Stern or family source (SD-card image,
    .spk, .ed, .scooby, .beetlejuice, .looney, .fun, .pkg, .iso, or .code).

    The system is dispatched structurally (see :func:`_dispatch_system`).
    Returns {"system", "source", "game_folder", "matched_set",
    "candidate_sets", "kernel_found", "root_partition_found",
    "game_file_count"}; Spike 1 results also carry "delta_update".
    """
    db = _load_db(db)
    lower_name = Path(source_path).name.lower()
    if lower_name.endswith((".ed", ".scooby", ".beetlejuice")):
        from . import family_builder
        info = family_builder.identify_spooky_ed(source_path, db)
        ext = Path(source_path).suffix.lower().lstrip(".")
        return {
            "system": "spooky",
            "source": ext,
            "game_folder": None,
            "matched_set": info["matched_set"],
            "candidate_sets": info["candidate_sets"],
            "kernel_found": False,
            "root_partition_found": False,
            "game_file_count": info["file_count"],
        }
    if lower_name.endswith((".looney", ".fun")):
        ext = Path(source_path).suffix.lower().lstrip(".")
        fast_sets = [
            e for e in (getattr(db, "FAST_SETS", None) or [])
            if e.get("input_kind") == ext
        ]
        matched = None
        system = "spooky" if ext == "looney" else "barrels_of_fun"
        stem = lower_name[: -(len(ext) + 1)]
        for entry in fast_sets:
            pkg_prefix = (entry.get("package") or "").lower()
            if pkg_prefix and (stem == pkg_prefix or stem.startswith(pkg_prefix)):
                matched = entry["set"]
                system = entry.get("family") or system
                break
        if matched is None and len(fast_sets) == 1:
            matched = fast_sets[0]["set"]
            system = fast_sets[0].get("family") or system
        return {
            "system": system,
            "source": ext,
            "game_folder": None,
            "matched_set": matched,
            "candidate_sets": [e["set"] for e in fast_sets],
            "kernel_found": False,
            "root_partition_found": False,
            "game_file_count": 0,
        }
    if lower_name.endswith(".iso"):
        pb_sets = list(getattr(db, "PB_SETS", None) or [])
        for entry in pb_sets:
            img_name = (entry.get("image") or "").lower()
            if img_name and img_name == lower_name:
                return {
                    "system": entry.get("family") or "pinball_brothers",
                    "source": "iso",
                    "game_folder": None,
                    "matched_set": entry["set"],
                    "candidate_sets": [e["set"] for e in pb_sets],
                    "kernel_found": False,
                    "root_partition_found": False,
                    "game_file_count": 0,
                }
    if lower_name.endswith(".pkg"):
        from . import family_builder, pkg
        if pkg.openpgp_is_passphrase_file(source_path) or _is_gzip_file(source_path):
            info = family_builder.identify_spooky_ed(source_path, db, key=key)
            return {
                "system": "spooky",
                "source": "pkg",
                "game_folder": None,
                "matched_set": info["matched_set"],
                "candidate_sets": info["candidate_sets"],
                "kernel_found": False,
                "root_partition_found": False,
                "game_file_count": info["file_count"],
            }
        info = family_builder.identify_proc_package(source_path, db, key=key)
        matched_set = info["matched_set"]
        system = "spooky"
        if matched_set is not None:
            for entry in (getattr(db, "PROC_SETS", None) or []):
                if entry.get("set") == matched_set:
                    system = entry.get("family") or "spooky"
                    break
        return {
            "system": system,
            "source": "pkg",
            "game_folder": None,
            "matched_set": matched_set,
            "candidate_sets": info["candidate_sets"],
            "kernel_found": False,
            "root_partition_found": False,
            "game_file_count": info["file_count"],
        }
    if lower_name.endswith(".zip"):
        from . import family_builder
        info = family_builder.identify_proc_package(source_path, db, key=key)
        if info["matched_set"] is not None:
            matched_set = info["matched_set"]
            system = "spooky"
            for entry in (getattr(db, "PROC_SETS", None) or []):
                if entry.get("set") == matched_set:
                    system = entry.get("family") or "spooky"
                    break
            return {
                "system": system,
                "source": "zip",
                "game_folder": None,
                "matched_set": matched_set,
                "candidate_sets": info["candidate_sets"],
                "kernel_found": False,
                "root_partition_found": False,
                "game_file_count": info["file_count"],
            }
    if lower_name.endswith(".code"):
        from . import family_recipes
        pedretti_sets = list(getattr(db, "PEDRETTI_SETS", None) or [])
        candidates = [
            e for e in pedretti_sets if e.get("input_kind") == "code_package"
        ]
        kits = family_recipes.PEDRETTI_KITS
        matched_set = None
        for cand in candidates:
            k = kits.get(cand["set"])
            if k is None:
                continue
            pub_lower = {p.lower() for p in k.get("packages", [])}
            pstart = (k.get("package_start") or "").lower()
            if lower_name in pub_lower or (
                pstart and lower_name.startswith(pstart)
            ):
                matched_set = cand["set"]
                break
        return {
            "system": "pedretti",
            "source": "code",
            "game_folder": None,
            "matched_set": matched_set,
            "candidate_sets": [c["set"] for c in candidates],
            "kernel_found": False,
            "root_partition_found": False,
            "game_file_count": 0,
        }
    if spk.is_spk(source_path):
        with spk.SpkPackage(source_path) as pkg:
            collections = _spk_collections(pkg)
            coll, candidates, matched = _identify_spike1(collections, db)
            delta = _delta_collection(collections, db) is not None
        return {
            "system": "spike1",
            "source": "spk",
            "game_folder": coll.folder if coll else None,
            "matched_set": matched["set"] if matched else None,
            "candidate_sets": [s["set"] for s in candidates],
            "kernel_found": False,
            "root_partition_found": False,
            "game_file_count": len(coll.files) if coll else 0,
            "delta_update": delta,
        }
    with diskimg.open_image(source_path) as image:
        scan = _scan_image(image, db)
        collections = _scan_spike1_image(image, db)
        system = _dispatch_system(scan, collections)
        if system == "spike1":
            coll, candidates, matched = _identify_spike1(collections, db)
            return {
                "system": "spike1",
                "source": "image",
                "game_folder": coll.folder if coll else scan.game_folder,
                "matched_set": matched["set"] if matched else None,
                "candidate_sets": [s["set"] for s in candidates],
                "kernel_found": scan.kernel is not None,
                "root_partition_found": scan.root_partition_found,
                "game_file_count": len(coll.files) if coll else 0,
                "delta_update": False,
            }
        candidates, matched = _identify(scan, db)
        stern_result = {
            "system": "spike2" if scan.game_folder is not None else None,
            "source": "image",
            "game_folder": scan.game_folder,
            "matched_set": matched["set"] if matched else None,
            "candidate_sets": [s["set"] for s in candidates],
            "kernel_found": scan.kernel is not None,
            "root_partition_found": scan.root_partition_found,
            "game_file_count": len(scan.game_tree),
        }
    if stern_result["matched_set"] is None and stern_result["game_folder"] is None:
        from . import family_builder
        cgc_info = family_builder.identify_cgc_image(source_path, db)
        if cgc_info["matched_set"] is not None or cgc_info["candidate_sets"]:
            return {
                "system": "cgc",
                "source": "image",
                "game_folder": None,
                "matched_set": cgc_info["matched_set"],
                "candidate_sets": cgc_info["candidate_sets"],
                "kernel_found": False,
                "root_partition_found": False,
                "game_file_count": cgc_info["file_count"],
            }
        totan_info = family_builder.identify_totan_image(source_path, db)
        if totan_info["matched_set"] is not None or totan_info["candidate_sets"]:
            return {
                "system": "pedretti",
                "source": "image",
                "game_folder": None,
                "matched_set": totan_info["matched_set"],
                "candidate_sets": totan_info["candidate_sets"],
                "kernel_found": False,
                "root_partition_found": False,
                "game_file_count": totan_info["file_count"],
            }
    return stern_result


def identify_image(image_path, db=None):
    """Identify the game/set on a Stern SD-card image.

    Returns {"game_folder", "matched_set", "candidate_sets",
    "kernel_found", "root_partition_found", "game_file_count"}.
    Kept for compatibility; :func:`identify_source` also accepts
    .spk packages and reports the system.
    """
    return identify_source(image_path, db)


def _version_of(entry):
    title = (entry.get("title") or "").strip()
    m = _VERSION_RE.search(title)
    return m.group(1) if m else None


def expected_image(set_name, db=None):
    """Expected SD-image download name pattern for a set, or None."""
    injected = db is not None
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
                "system": "spike2",
                "image_display": (
                    f"{folder}-{version.replace('.', '_')}"
                    ".Release.*G.sdcard.raw.zip"
                ),
            }
    for entry in spike1_sets(db):
        if entry.get("set") == set_name:
            version = _spike1_version(entry)
            folder = entry.get("folder")
            if version is None or folder is None:
                return None
            return {
                "set": entry["set"],
                "folder": folder,
                "version": version,
                "system": "spike1",
                "image_display": (
                    f"{folder}-{version.replace('.', '_')}.iso.zip"
                ),
            }
    if not injected and set_name in PINMAME_SPIKE1_EXTRA:
        folder, version = PINMAME_SPIKE1_EXTRA[set_name]
        return {
            "set": set_name,
            "folder": folder,
            "version": version,
            "system": "spike1",
            "image_display": (
                f"{folder}-{version.replace('.', '_')}.iso.zip"
            ),
        }
    return None


def set_entry(set_name, db=None):
    """Metadata dict for a known set across all families, or None."""
    if not set_name:
        return None
    db = _load_db(db)
    lists = (
        ("SPIKE2_SETS", "spike2"),
        ("SPIKE1_SETS", "spike1"),
        ("CGC_SETS", None),
        ("PEDRETTI_SETS", None),
        ("SPOOKY_SETS", None),
        ("PROC_SETS", None),
        ("FAST_SETS", None),
        ("PB_SETS", None),
    )
    default_playable = {"windows": True, "macos": True, "linux": True}
    for attr, fallback_family in lists:
        for entry in getattr(db, attr, None) or []:
            if entry.get("set") == set_name:
                playable = entry.get("playable")
                return {
                    "set": entry["set"],
                    "family": entry.get("family") or fallback_family,
                    "key_required": bool(entry.get("key_required", False)),
                    "input_kind": entry.get("input_kind"),
                    "package": entry.get("package"),
                    "cabinet_assets": bool(entry.get("cabinet_assets", False)),
                    "shared_assets": bool(entry.get("shared_assets", True)),
                    "full_version": entry.get("full_version"),
                    "playable": (
                        dict(playable)
                        if isinstance(playable, dict)
                        else dict(default_playable)
                    ),
                    "display_layout": [
                        dict(d) for d in entry.get("display_layout") or []
                    ],
                    "title": entry.get("title"),
                }
    return None


def sets_index(db=None):
    """[{"set", "folder", "version", "system"}] for every known set.

    Spike 1 rows also carry "buildable" — False for the sets PinMAME
    defines that the builder database doesn't carry yet (those rows
    appear only for the real database, not an injected one).
    """
    injected = db is not None
    db = _load_db(db)
    rows = [
        {
            "set": entry["set"],
            "folder": entry.get("folder"),
            "version": _version_of(entry),
            "system": "spike2",
        }
        for entry in _set_entries(db)
    ]
    rows += [
        {
            "set": entry["set"],
            "folder": entry.get("folder"),
            "version": _spike1_version(entry),
            "system": "spike1",
            "buildable": True,
        }
        for entry in spike1_sets(db)
    ]
    if not injected:
        rows += [
            {
                "set": name,
                "folder": folder,
                "version": version,
                "system": "spike1",
                "buildable": False,
            }
            for name, (folder, version) in PINMAME_SPIKE1_EXTRA.items()
        ]
    return rows


# ── Building ────────────────────────────────────────────────────────


def _result():
    return {
        "success": False,
        "set": None,
        "title": None,
        "system": None,
        "path": None,
        "file_count": 0,
        "total_bytes": 0,
        "notes": [],
        "error": None,
        "already_present": False,
    }


_SPIKE3_NAME_RE = re.compile(r"spike\s*3", re.IGNORECASE)


def _family_image_result(image_path, out_dir, expected_set, db, progress,
                         parts_consent=False, parts_root=None, fetcher=None,
                         cabinet_assets_path=None):
    """Try the Chicago Gaming and Pedretti TOTAN image builders for
    an image no Stern set matched. Returns a family result when one
    of them handled the image, else None. A result counts as
    handled when it succeeded, was already present, or identified
    its set (result["set"] is not None); a plain zip that is a
    decrypted P-ROC update is tried first through
    build_proc_package and counts the same way. When expected_set
    names a set in the Chicago Gaming or TOTAN database entries,
    that builder's result is returned unconditionally."""
    from . import family_builder

    cgc_sets = list(getattr(db, "CGC_SETS", None) or [])
    pedretti_sets = list(getattr(db, "PEDRETTI_SETS", None) or [])
    totan_entry = next(
        (e for e in pedretti_sets if e.get("input_kind") == "card_image"),
        None,
    )

    if expected_set is not None:
        if any(e.get("set") == expected_set for e in cgc_sets):
            try:
                return family_builder.build_cgc_image(
                    image_path, out_dir, expected_set=expected_set,
                    db=db, progress=progress)
            except Exception:
                return None
        if totan_entry is not None and totan_entry.get("set") == expected_set:
            try:
                return family_builder.build_totan_image(
                    image_path, out_dir, expected_set=expected_set,
                    db=db, progress=progress)
            except Exception:
                return None

    def _handled(res):
        return (
            isinstance(res, dict)
            and (
                res.get("success")
                or res.get("already_present")
                or res.get("set") is not None
            )
        )

    if Path(image_path).name.lower().endswith(".zip"):
        try:
            res = family_builder.build_proc_package(
                image_path, out_dir, expected_set=expected_set, db=db,
                parts_consent=parts_consent, parts_root=parts_root,
                fetcher=fetcher, progress=progress,
                cabinet_assets_path=cabinet_assets_path)
            if _handled(res):
                return res
        except Exception:
            pass

    try:
        res = family_builder.build_cgc_image(
            image_path, out_dir, expected_set=expected_set,
            db=db, progress=progress)
        if _handled(res):
            return res
    except Exception:
        pass

    try:
        res = family_builder.build_totan_image(
            image_path, out_dir, expected_set=expected_set,
            db=db, progress=progress)
        if _handled(res):
            return res
    except Exception:
        pass

    return None


def build_set(image_path, out_dir, expected_set=None, db=None,
              progress=None, key=None, parts_consent=False,
              parts_root=None, fetcher=None, cabinet_assets_path=None):
    """Build the set zip for a Stern or family source.

    The source may be a Stern SD image or .spk, a Spooky .ed, a P-ROC
    .pkg or decrypted .zip, a Pedretti .code package or kit card image,
    or a Chicago Gaming / Pedretti card image.

    Returns a result dict (see :func:`_result`); failures are reported
    in the dict, not raised.
    """
    db = _load_db(db)
    if _SPIKE3_NAME_RE.search(Path(image_path).name):
        result = _result()
        result["system"] = "spike3"
        result["error"] = (
            "Spike 3 isn't supported — PinMAME doesn't emulate Spike 3, "
            "so no set can be built for it.")
        return result
    lower_name = Path(image_path).name.lower()
    if lower_name.endswith((".ed", ".scooby", ".beetlejuice")):
        from . import family_builder
        return family_builder.build_spooky_ed(
            image_path, out_dir, expected_set=expected_set,
            db=db, progress=progress)
    if lower_name.endswith(".pkg"):
        from . import family_builder, pkg
        if pkg.openpgp_is_passphrase_file(image_path) or _is_gzip_file(image_path):
            return family_builder.build_spooky_ed(
                image_path, out_dir, expected_set=expected_set,
                db=db, key=key, progress=progress)
        return family_builder.build_proc_package(
            image_path, out_dir, expected_set=expected_set, db=db,
            key=key, parts_consent=parts_consent,
            parts_root=parts_root, fetcher=fetcher, progress=progress,
            cabinet_assets_path=cabinet_assets_path)
    if lower_name.endswith(".zip"):
        from . import family_builder
        ident = family_builder.identify_proc_package(image_path, db, key=key)
        if ident["matched_set"] is not None:
            return family_builder.build_proc_package(
                image_path, out_dir, expected_set=expected_set, db=db,
                key=key, parts_consent=parts_consent,
                parts_root=parts_root, fetcher=fetcher, progress=progress,
                cabinet_assets_path=cabinet_assets_path)
    if lower_name.endswith(".code"):
        from . import family_builder
        return family_builder.build_pedretti_set(
            None, [image_path], out_dir, expected_set=expected_set,
            db=db, progress=progress)
    if expected_set is not None and any(
        e.get("set") == expected_set
        and e.get("input_kind") == "code_package"
        for e in (getattr(db, "PEDRETTI_SETS", None) or [])
    ):
        from . import family_builder
        return family_builder.build_pedretti_set(
            image_path, [], out_dir, expected_set=expected_set,
            db=db, progress=progress)
    if spk.is_spk(image_path):
        try:
            # The collections stream payloads from the open package,
            # so the build runs inside its lifetime.
            with spk.SpkPackage(image_path) as pkg:
                collections = _spk_collections(pkg)
                return _build_set_spike1(collections, out_dir,
                                         expected_set, db, progress,
                                         "spk")
        except Exception as e:
            result = _result()
            result["system"] = "spike1"
            result["error"] = f"{type(e).__name__}: {e}"
            return result
    try:
        with diskimg.open_image(image_path) as image:
            scan = _scan_image(image, db)
            collections = _scan_spike1_image(image, db)
            system = _dispatch_system(scan, collections)
            if system == "spike1":
                # The collections stream from the open image, so the
                # build runs inside its lifetime.
                return _build_set_spike1(collections, out_dir,
                                         expected_set, db, progress,
                                         "image")
    except Exception:
        # Unreadable source: the Spike 2 path reports the read error.
        pass
    return _build_set_spike2(image_path, out_dir, expected_set, db,
                             progress, parts_consent=parts_consent,
                             parts_root=parts_root, fetcher=fetcher,
                             cabinet_assets_path=cabinet_assets_path)


def _build_set_spike1(collections, out_dir, expected_set, db, progress,
                      source_kind):
    """Build a Spike 1 set: a flat STORED zip of exactly the set's
    files under their bare names, CRC-verified as they stream, with
    no forced ZIP64 extras."""
    result = _result()
    result["system"] = "spike1"

    def stage(text):
        if progress is not None:
            progress(text)

    out_dir = Path(out_dir)
    partial_path = None
    try:
        stage("reading package" if source_kind == "spk"
              else "scanning image")
        coll, candidates, matched = _identify_spike1(collections, db)
        for c in collections:
            result["notes"].extend(c.notes)
        if matched is None:
            delta = _delta_collection(collections, db)
            if delta is not None:
                result["error"] = (
                    f"this .spk is an update-only (delta) package for "
                    f"{delta.folder}: it has no image.bin, so it can't "
                    "make a complete ROM set on its own — use the full "
                    "game-code download or the SD-card image instead.")
                return result
            result["error"] = _spike1_no_match_error(
                coll, candidates, expected_set)
            return result
        set_name = matched["set"]
        result["set"] = set_name
        result["title"] = matched.get("title")
        if expected_set is not None and expected_set != set_name:
            result["error"] = (
                f"expected set {expected_set} but the source "
                f"contains set {set_name}")
            return result
        if not _SAFE_SET_RE.fullmatch(set_name) or ".." in set_name:
            raise BuildError(f"unsafe set name in database: {set_name!r}")
        final_path = out_dir / f"{set_name}.zip"
        if final_path.parent != out_dir:
            raise BuildError(f"unsafe set name in database: {set_name!r}")
        result["path"] = str(final_path)
        if final_path.exists():
            result["already_present"] = True
            result["error"] = f"{set_name}.zip already exists in {out_dir}"
            return result

        plan = list(matched.get("files", []))
        plan_names = [name for name, _s, _c in plan]
        dup = [n for n in coll.duplicates if n in plan_names]
        if dup:
            raise BuildError(
                "the set's files flatten to the same name more than "
                "once, so the set is ambiguous: "
                + ", ".join(sorted(dup)))
        compressed = [n for n in plan_names if n in coll.compressed]
        if compressed:
            raise BuildError(
                "these files are stored compressed in the .spk "
                "package, which this builder can't unpack yet: "
                + ", ".join(sorted(compressed)))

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
            for name, size, exp_crc in plan:
                found = coll.files[name]
                crc = 0
                count = 0
                zinfo = zipfile.ZipInfo(
                    name, date_time=(1980, 1, 1, 0, 0, 0))
                zinfo.compress_type = zipfile.ZIP_STORED
                zinfo.external_attr = 0o644 << 16
                # No force_zip64: preset the size so entries stay
                # plain (PinMAME's unzip predates VPMU's reader).
                zinfo.file_size = size
                with zf.open(zinfo, mode="w") as sink:
                    for chunk in found.chunks():
                        if not chunk:
                            continue
                        sink.write(chunk)
                        crc = zlib.crc32(chunk, crc)
                        count += len(chunk)
                crc &= 0xFFFFFFFF
                if count != size or crc != exp_crc:
                    hint = (
                        " The image may be corrupt, or the card was "
                        "written from an uncleanly unmounted SD card."
                        if source_kind == "image" else "")
                    raise BuildError(
                        f"CRC/size mismatch for {name}: size {count} "
                        f"vs {size}, CRC {crc:08x} vs {exp_crc:08x}."
                        + hint)
                file_count += 1
                total_bytes += count
        stage("finalizing")
        try:
            os.link(partial_path, final_path)
        except FileExistsError:
            result["already_present"] = True
            result["error"] = f"{set_name}.zip already exists in {out_dir}"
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
        if matched.get("video_key"):
            result["notes"].append(
                f"this set needs its video key file: {set_name}.txt "
                f"goes beside {set_name}.zip in pinmame/roms (it is "
                "not inside the zip).")
        result["success"] = True
        result["file_count"] = file_count
        result["total_bytes"] = total_bytes
        result["error"] = None
        return result
    except BuildError as e:
        result["error"] = str(e)
    except Exception as e:  # unreadable source, I/O errors, ...
        result["error"] = f"{type(e).__name__}: {e}"
    finally:
        if partial_path is not None:
            try:
                Path(partial_path).unlink()
            except OSError:
                pass
    return result


def _build_set_spike2(image_path, out_dir, expected_set=None, db=None,
                      progress=None, parts_consent=False, parts_root=None,
                      fetcher=None, cabinet_assets_path=None):
    """Build a Spike 2 set zip from a Stern SD-card image."""
    db = _load_db(db)
    result = _result()
    result["system"] = "spike2"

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
                family = _family_image_result(
                    image_path, out_dir, expected_set, db, progress,
                    parts_consent=parts_consent, parts_root=parts_root,
                    fetcher=fetcher,
                    cabinet_assets_path=cabinet_assets_path)
                if family is not None:
                    return family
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
