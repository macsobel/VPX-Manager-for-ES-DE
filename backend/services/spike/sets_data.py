"""Compatibility shim — the set database now lives in ``sets_db.json``.

The Spike set database (game folders, file lists, sizes and CRC-32
values for Spike 2, Spike 1, Chicago Gaming remakes and FunHouse 2.0)
is stored as JSON in ``sets_db.json`` next to this module and loaded by
:mod:`backend.services.spike.sets_db`, so it can be refreshed without
an app update (a downloaded copy whose ``db_version`` date is not
older than the bundled copy's, and whose content differs, wins over
the bundled one). See ``sets_db.py`` for the format and
``regen_sets_data.py`` for how the bundled file is regenerated from
VPMU's BSD-3-Clause ``sets_data.cpp``; the BSD attribution text is
carried in the JSON file itself.

This module re-exports the loaded database under the historical names
for backwards compatibility. New code should use the loader directly.
"""

from .sets_db import load_database

_DB = load_database()

SPIKE2_ROOT = _DB.SPIKE2_ROOT
SPIKE2_SETS = _DB.SPIKE2_SETS
SPIKE1_SETS = _DB.SPIKE1_SETS
CGC_ROMS = _DB.CGC_ROMS
FH2_ROMS = _DB.FH2_ROMS

__all__ = ["SPIKE2_ROOT", "SPIKE2_SETS", "SPIKE1_SETS", "CGC_ROMS", "FH2_ROMS"]
