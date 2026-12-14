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
from their own Stern downloads. Building a ROM set from a Stern SD-card
image is done by the VPMU app (VPMU.app), which verifies the image
against its own CRC database; this project does not build sets.

License note on VPMU's set builder (checked Dec 14, 2026): VPMU's repo
root LICENSE is the PinMAME team's mixed license, but the set-builder
files themselves — `src/vpmu-app/rombuild/sets.cpp`, `sets.h`, and
`sets_data.cpp` — each carry a `// license:BSD-3-Clause` first line,
which under that repo's own licensing note places them under the
3-Clause BSD License. Porting that data/logic into this project would
therefore be permitted with BSD attribution, but it is deliberately
not done in this branch (scope); no VPMU code or CRC data is included
here. Set building remains VPMU.app's job for now.
