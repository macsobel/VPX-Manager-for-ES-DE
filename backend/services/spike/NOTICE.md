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

- `sets_data.py` — the set database (game folders, file lists, sizes,
  CRC-32 values, kernels) for Spike 2, Spike 1, Chicago Gaming remakes,
  and FunHouse 2.0. It is GENERATED from VPMU's
  `src/vpmu-app/rombuild/sets_data.cpp` by `regen_sets_data.py` (see
  below) and must not be edited by hand.
- `set_builder.py` — the Spike 2 build: identify the game and version
  on a card image, extract the game tree and system files, verify them
  against the database, and write the set zip. The algorithm follows
  VPMU's set builder (`sets.cpp`, same BSD-marked folder) as verified
  against the behavior of the VPMU 1.2.8 release package.
- `diskimg.py` — fresh, original code written for this project: a
  read-only MBR/FAT/ext2-4 disk-image reader the builder extracts
  through. (The release package's `rom-builder/Build-RomSet.ps1` was
  used as a behavioral reference only; none of its code is copied.)

License basis (checked Dec 14, 2026): VPMU's repo root LICENSE is the
PinMAME team's mixed license, but the set-builder files —
`src/vpmu-app/rombuild/sets.cpp`, `sets.h`, and `sets_data.cpp` — each
carry a `// license:BSD-3-Clause` first line, which under that repo's
own licensing note places them under the 3-Clause BSD License. Only
material from those BSD-marked files was adapted (the CRC database,
via the generator below). Nothing else from the VPMU repo is copied;
the rest of the builder is original code in this project. The
generated `sets_data.py` carries the BSD attribution and license
conditions in its header.

### Refreshing the set database

When VPMU adds or updates sets, regenerate the database:

    python3 backend/services/spike/regen_sets_data.py

With no arguments the script downloads the current `sets.cpp`,
`sets.h`, and `sets_data.cpp` from the VPMU GitHub repo, verifies each
file's `// license:BSD-3-Clause` first line (it refuses to run if the
marking is absent), and rewrites `sets_data.py`. To regenerate from
local copies instead, pass `--source-dir <folder>` holding the three
files. Then run the test suite (`tests/test_spike_sets_data.py`,
`tests/test_spike_set_builder.py`) before committing the regenerated
file.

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
