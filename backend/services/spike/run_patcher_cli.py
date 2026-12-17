"""Subprocess entry point for running vendored ``vpmu_patcher`` cross-platform.

Injects the bundled ``maps/`` path and (on non-Windows platforms) the
pure-Python MS-CFB v3 writer (``cfb_writer.write_patched``) without
modifying a single byte of the vendored ``vpmu_patcher`` files.
"""

import os
import sys


def run(argv=None) -> int:
    spike_dir = os.path.dirname(os.path.abspath(__file__))
    if spike_dir not in sys.path:
        sys.path.insert(0, spike_dir)

    from vpmu_patcher import cli, convert
    # pyrefly: ignore[missing-import]
    import vpxfile

    convert.map_folder = lambda: os.path.join(spike_dir, "maps")
    if sys.platform != "win32":
        from backend.services.spike import cfb_writer

        vpxfile.write_patched = cfb_writer.write_patched

    if argv is not None:
        sys.argv = ["vpmu-patcher"] + list(argv)
    return cli.program()


if __name__ == "__main__":
    raise SystemExit(run())
