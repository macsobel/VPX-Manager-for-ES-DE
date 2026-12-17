# Third-party code in this folder

`vpmu_patcher/` and `maps/` are a vendored copy of **vpmu-patcher**
v0.2.11 by stenou and contributors, unmodified:

- Source: https://github.com/stenou/vpmu-patcher
- License: MIT — see `LICENSE` in this folder.
  Copyright (c) 2026 vpmu-patcher contributors.
- `vpmu_patcher/upstream/` carries its own attribution — see
  `vpmu_patcher/upstream/UPSTREAM.md` and `vpmu_patcher/upstream/LICENSE`.

vpmu-patcher converts a Visual Pinball X table so it runs the real Stern
game code on the **VPMU** plugin, and writes the converted table as a new
file (`<Table> (VPMU).vpx`); the original table is never modified.

**VPMU** itself — the VPX plugin that runs Stern Spike 2 and CGC game
code — is a separate project, credited here because this feature exists
to work with it:

- Source: https://github.com/VPMUnleashed/vpmu

`spike_service.py` (in `backend/services/`) uses the vendored patcher to
recognize Stern Spike files in a table's folders, check whether a table
is wired for VPMU, and run conversions.

No ROM sets, Stern SD-card images, or table files are included in this
folder or anywhere in this project. Game code is supplied by the user
from their own Stern downloads.

## Set builder (added on feature/spike-set-builder)

This project can also build a PinMAME ROM set from a user's own Stern
SD-card image, replicating what VPMU.app's "Add a game" produces. The
builder lives in this folder:

- `sets_db.json` — the set database (game folders, file lists, sizes,
  CRC-32 values, kernels) for Spike 2, Spike 1, Chicago Gaming remakes,
  and FunHouse 2.0, as a JSON data file with a companion
  `sets_db.manifest.json` (the data file's SHA-256, size, and entry
  counts, for integrity checking). It is GENERATED from VPMU's
  `src/vpmu-app/rombuild/sets_data.cpp` by `regen_sets_data.py` (see
  below) and must not be edited by hand. The database version is the
  upstream snapshot date, carried in the file's `db_version` field
  (`YYYY-MM-DD`); the BSD attribution text is carried in the file's
  `attribution` field.
- `sets_db.py` — the loader for `sets_db.json`: it strictly validates
  the file and can adopt a newer downloaded copy placed in the app
  support directory (adopted only when it validates, its `db_version`
  date is not older than the bundled copy's, and its content differs).
  `sets_data.py` is a thin compatibility shim that re-exports the
  loaded database under the historical Python names.
- `set_builder.py` — the set build: for Spike 2, identify the game
  and version on a card image, extract the game tree and system files,
  verify them against the database, and write the set zip; for
  Spike 1, collect the flat game folder from a card image or a `.spk`
  package and write the flat set zip the same way. The algorithm
  follows VPMU's set builder (`sets.cpp`, same BSD-marked folder) as
  verified against the behavior of the VPMU 1.2.8 release package.
- `spk.py` — a read-only reader for Stern `.spk` game-code packages
  (the Spike 1 download format). Its parsing follows VPMU's
  `read_spk` (`engine.cpp`, same BSD-marked folder); it is an
  independent Python reimplementation, not a copy.
- `diskimg.py` — fresh, original code written for this project: a
  read-only MBR/FAT/ext2-4 disk-image reader the builder extracts
  through. (The release package's `rom-builder/Build-RomSet.ps1` was
  used as a behavioral reference only; none of its code is copied.)

License basis (checked Dec 14, 2026): VPMU's repo root LICENSE is the
PinMAME team's mixed license, but the set-builder files —
`src/vpmu-app/rombuild/sets.cpp`, `sets.h`, `sets_data.cpp`, and
`engine.cpp` / `engine.h` — each
carry a `// license:BSD-3-Clause` first line, which under that repo's
own licensing note places them under the 3-Clause BSD License. Only
material from those BSD-marked files was adapted (the CRC database,
via the generator below). Nothing else from the VPMU repo is copied;
the rest of the builder is original code in this project. The
generated `sets_db.json` carries the BSD attribution and license
conditions in its `attribution` field.

### Refreshing the set database

When VPMU adds or updates sets, regenerate the database:

    python3 backend/services/spike/regen_sets_data.py

With no arguments the script downloads the current `sets.cpp`,
`sets.h`, and `sets_data.cpp` from the VPMU GitHub repo, verifies each
file's `// license:BSD-3-Clause` first line (it refuses to run if the
marking is absent), and rewrites `sets_db.json` and
`sets_db.manifest.json`, stamping `db_version` with the current date
(UTC) and recording the latest upstream commit touching
`sets_data.cpp` when GitHub provides one. If the parsed data is
identical to the existing file's, it prints "unchanged" and writes
nothing. To regenerate from local copies instead, pass
`--source-dir <folder>` holding the three files. Then run the test
suite (`tests/test_spike_sets_data.py`,
`tests/test_spike_set_builder.py`, `tests/test_spike_db_loader.py`)
before committing the regenerated files.

## Live database updates

The canonical set database is now a data file, not Python code:

- `sets_db.json` — the canonical database (game folders, file lists,
  sizes, CRC-32 values, kernels for Spike 2, Spike 1, Chicago Gaming
  remakes, and FunHouse 2.0), regenerated from the same BSD-marked
  VPMU sources described above.
- `sets_db.manifest.json` — its companion manifest: format version,
  `db_version`, the data file name, the data file's SHA-256 and
  size, per-section set counts, and the upstream commit the data was
  generated from.

The database version is simply a date: `db_version` is the
`YYYY-MM-DD` date of the upstream VPMU snapshot the database was
generated from, carried in both the data file and the manifest.
There is no separate version counter — user-facing, the version is
just the date.

The two files are published in this repository on the `main` branch,
and the app fetches them from these raw URLs:

- https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE/main/backend/services/spike/sets_db.json
- https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE/main/backend/services/spike/sets_db.manifest.json

Those URLs and the repo paths they serve are a matched pair: the
files must stay at `backend/services/spike/sets_db.json` and
`backend/services/spike/sets_db.manifest.json` on `main`, or live
updates silently break for every installed app.

On the app side, the update check is conservative:

- throttled to at most once every 24 hours;
- HTTPS only, to the pinned repository URLs above;
- the downloaded data file's SHA-256 must match the companion
  manifest, and the data must pass strict schema validation;
- the candidate's `db_version` date must not be older than the one
  already in use — the monotonic comparison is a plain ISO date
  comparison, so an older snapshot is never adopted. (The same date
  can legitimately be republished if the data changed again that
  day; the manifest hash, below, is what distinguishes those
  internally.);
- adoption is atomic: a candidate database replaces the current one
  only whole and only after every check passes;
- on any failure the check fails silently and the app keeps using
  its current database — and every app release also bundles a
  known-good copy of the database as the fallback, so a machine that
  is offline (or a broken update) still builds sets.

A weekly GitHub Actions workflow (`.github/workflows/update-sets-db.yml`,
Mondays 06:00 UTC, also runnable on demand) keeps the published copy
current: it regenerates the database and manifest from VPMU, runs the
license gate and the database test subset, and — only if the data
actually changed and all gates pass — commits and pushes the two
files directly to `main`. When nothing changed upstream it is a
quiet no-op: no commit, no notification.

## Security model

What flows through the live-update channel is pure data: file names,
sizes, and CRC-32 values describing ROM sets. It is never executable
code, and the app never executes database content — it only compares
names, sizes, and CRCs against files extracted from the user's own
SD-card image.

What is verified, end to end:

- Transport: TLS (HTTPS) to the pinned repository URLs above.
- Integrity: the data file's SHA-256 must match the companion
  manifest before the data is even parsed as a database.
- Shape: strict schema validation and size caps on the downloaded
  data before adoption.
- Freshness: `db_version` (the upstream snapshot date) never goes
  backwards — adoption compares ISO dates and rejects an older
  snapshot, so a replayed or stale database cannot roll the app back
  to older data. Same-day republication is possible and is told
  apart internally by the manifest SHA-256, not by the date.
- Before any publish: the regeneration refuses to run unless every
  VPMU source file carries the `// license:BSD-3-Clause` first line,
  and the database test subset must pass; a failed gate fails the
  workflow and nothing is committed.

The residual risk, stated plainly: publishing is fully automated
direct-commit with no human review (a deliberate project-owner
decision). If the repo owner's GitHub account were compromised — or
VPMU upstream were compromised within its BSD-marked files — a
malicious database could be published through this channel without
anyone reviewing it first. The blast radius is limited: the app
never executes database content, so a bad database can at worst
misidentify sets or cause set builds to fail. The bundled copy in
each app release remains a known-good baseline. Signing the data
file offline is a documented non-goal for now; it remains possible
future hardening.

If that trade-off ever stops being acceptable, the workflow can be
switched to a PR-based flow: grant it `pull-requests: write`, push
regenerated data to a dedicated update branch, and open a pull
request for human review instead of pushing directly to `main`.
Everything upstream of the publish step — schedule, regeneration,
gates, diff check — is unchanged by that switch.

### VPMU readiness and install

`backend/services/vpmu_setup.py` checks whether the user's VPX
installation has the VPMU plugin, the `spike2.vbs`/`cgc.vbs` controller
scripts, and `[Plugin.VPMU] Enable = 1`, and can install VPMU from the
official release package (.tar.gz) that the user downloads and drops
into the manager. Placement mirrors the package's own `install.sh`
behavior (folder discovery, plugin/script locations, ini handling);
the implementation is original code in this project, written from the
installer's documented behavior. No VPMU binaries are bundled with or
redistributed by this project — the user supplies the package from
https://github.com/VPMUnleashed/vpmu/releases.

`backend/services/vpmu_update.py` adds release updates on top of that
installer: when the user opens the Tools page, it compares the
installed VPMU version (the manager's install record, else the
`version` field of the installed `plugin.cfg`) against the latest
stable release on the official GitHub repo — on-visit only, cached
for a few hours, silent on failure. Nothing downloads until the user
presses "Download and install"; the manager then fetches the
platform's package from the official release, verifies it against
the release's published `SHA256SUMS.txt`, backs up the current
plugin for rollback, and installs through `vpmu_setup.py`. The
download happens on the user's behalf after their explicit press —
still no VPMU binaries are bundled with or redistributed by this
project.

### Head Tracking readiness, install, and updates

**Head Tracking** — the VPX plugin that gives Visual Pinball X a
head-tracked 3D point of view from a webcam or a Kinect — is a
separate project by Sylvain Gargasson (Le-Syl21), GPL-3.0:

- Source: https://github.com/Le-Syl21/headtracking

`backend/services/headtracking_setup.py` checks whether the user's
VPX installation has the plugin and can install it from the official
release package. Placement follows upstream's `docs/INSTALL.md`:
exactly two files (`plugin.cfg` + the platform library) in the
per-user `plugins/headtracking` folder, plus any missing
`[Plugin.HeadTracking]` defaults in `VPinballX.ini` (existing values
are never overwritten). The implementation is original code in this
project. No Head Tracking binaries are bundled with or redistributed
by this project — packages come from
https://github.com/Le-Syl21/headtracking/releases.

`backend/services/headtracking_update.py` adds release updates on
top of that installer, mirroring the VPMU flow: on-visit only,
cached for a few hours, silent on failure, and nothing downloads
until the user presses "Download and install". The downloaded
package is verified against the SHA-256 digest the GitHub API
publishes for the release asset (upstream ships no checksum file),
the current plugin is backed up for rollback, and the install goes
through `headtracking_setup.py`. One upstream quirk: the `version`
field in the shipped `plugin.cfg` is stale (it reads `0.0.40` in
recent packages), so the installed version is taken from the
manager's own install record, never from the cfg.
