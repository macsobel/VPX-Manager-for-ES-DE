# Copied from Pinball Asset Decryptor

`vpxfile.py`, `vpxshadow.py`, `vpxsounds.py`, `patch_godzilla.py` and `../../maps/*.json` are unchanged copies from
<https://github.com/davidvanderburgh/pinball-asset-decryptor> (`tools/spike2_emu/vpx/`),
commit dd32978f673708a61b3ea707d62af398f5b1cbbf. MIT licence, see `LICENSE` here.

Exceptions: keys added here, to keep when replacing these with newer copies:

- `../../maps/deadpool_pro.shadow.json`: `vpmu`
- `../../maps/foo_fighters_pro.shadow.json`: `vpmu`
- `../../maps/godzilla_pro.shadow.json`: `vpmu` (the map ships with the Godzilla Pro Colour and B&W Mod)
- `../../maps/godzilla_le.vpxmap.json`: `vpmu`; `detect` narrowed so Sega's own table is not matched
- `../../maps/john_wick_pro.shadow.json`: `vpmu`
- `../../maps/sword_of_rage_le.shadow.json`: `vpmu`
- `../../maps/jurassic_park_le.shadow.json`: `vpmu`, `mute_sounds`

Do not edit the others: change `../convert.py` instead, so a newer copy can be dropped in.

`../../maps/star_wars_le.shadow.json` is not a copy: it is made from upstream's `star_wars_pro.shadow.json` with the
switch ids renumbered for the LE ROM (see its header). Do not replace it with a newer upstream file.
