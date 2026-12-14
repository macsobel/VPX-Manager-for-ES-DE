# Third-party code in this folder

`pac2vni.py` is a vendored copy of **pac2vni** by KrakenByte, with an
attribution header added at the top; the conversion code is otherwise
unmodified:

- Source: https://github.com/KrakenByteKraken/pac2vni (v2.0)
- License: GPL-3.0 — see `LICENSE` in this folder. VPX Manager for ES-DE
  is also GPL-3.0.
- pac2vni reimplements freezy's public PAC loader from dmd-extensions.

`pac_service.py` runs it as a subprocess to decrypt Pin2DMD `.pac`
colorization files into the `pin2dmd.pal` + `pin2dmd.vni` pairs that
VPX's VNI plugin loads.

No PAC files and no decryption key are included in this folder or
anywhere in this project. The key is supplied by the user in the
Pac2VNI Converter tool and stored only in the app's local config.
