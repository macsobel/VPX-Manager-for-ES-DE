# Third-party code in this folder

`serum_concentrate.cpp` is this project's own thin command-line
wrapper around **libserum** by the PPUC project:

- Source: https://github.com/PPUC/libserum (pinned at tag **v2.8.2**)
- License: GPL — see the LICENSE.md file in the libserum repository.
  VPX Manager for ES-DE is GPL-3.0.

## Why a helper binary

VPX 10.9's Serum plugin uses libserum 3.x, which loads only `.cROMc`
"concentrate" files and no longer reads `.cRZ` colorizations at all.
libserum v2.8.2 is the last release line that loads `.cRZ`, and the
concentrates it writes (format version 9) are precisely the ones
libserum 3.x accepts — libserum 3.0.0's `serum-version.h` defines
`SERUM_CONCENTRATE_VERSION_STABLE` as 9, "the newest cROMc version
libserum 2.8.2 writes", and reads files of that version or older.

The wrapper stages the input into the `<altcolor>/<rom>/<rom>.cRZ`
layout `Serum_Load` expects, loads it, and copies the generated
`<rom>.cROMc` to the requested output path:

```
serum-concentrate <input.crz> <output.cROMc>
```

## Distribution

The compiled helper is **not** committed to this repository and is
not bundled with the app. It is built by the
`.github/workflows/serum-concentrate.yml` workflow from the pinned
libserum tag (macOS arm64, macOS x64, Linux x64) and published as
release assets with a `SHA256SUMS.txt` under the
`serum-concentrate-v1` release tag of this repository. At runtime,
`backend/services/serum_service.py` downloads the asset for the
current platform on first use, verifies its SHA-256, and keeps it in
the plugin's data folder in the app support directory.

Serum conversion by libserum © PPUC (GPL) —
https://github.com/PPUC/libserum
