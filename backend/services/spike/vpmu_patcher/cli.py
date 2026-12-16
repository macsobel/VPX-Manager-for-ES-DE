"""vpmu-patcher: patch or convert a Visual Pinball X table to run on the VPMU plugin."""
import argparse
import os
import sys

from vpmu_patcher import __version__, convert, godzilla, rom, script, table


class Failed(Exception):
    pass


def arguments(argv):
    p = argparse.ArgumentParser(
        prog="vpmu-patcher",
        description="Patch a Visual Pinball X table to run on the VPMU plugin. Writes a copy named "
                    "'<table> (VPMU).vpx'; the original is not changed.")
    p.add_argument("table", help="the table to patch")
    p.add_argument("-o", "--output", help="where to write the new table")
    p.add_argument("--set", help="the VPMU ROM set (e.g. ccr_117); default: from the table or map")
    p.add_argument("--map", help="convert a table with no ROM using this shadow map")
    p.add_argument("--rom", help="the ROM set zip, for a conversion (default: pinmame\\roms beside the table)")
    p.add_argument("--modsol", action="store_true", help="set UseVPMModSol = 2 for lamp fades")
    p.add_argument("--link-dmd", action="store_true", help="link DMD flashers that have no LINK to VPMU")
    p.add_argument("-n", "--dry-run", action="store_true", help="report the changes, write nothing")
    p.add_argument("--script-out", help="also save the new script, to review it")
    p.add_argument("-f", "--force", action="store_true", help="overwrite an existing output file")
    p.add_argument("--version", action="version", version="vpmu-patcher " + __version__)
    return p.parse_args(argv)


def check_output(source, output, force):
    if os.path.exists(output):
        if os.path.samefile(source, output):
            raise Failed("the output is the input table; choose another name.")
        if not force:
            raise Failed("%s exists; use --force to replace it." % output)
    stale = os.path.splitext(output)[0] + ".vbs"
    if os.path.isfile(stale):
        raise Failed("%s exists and VPX would run it instead of the new script; move it first." % stale)


def find_rom(args, source, output, set_name):
    if args.rom:
        if not os.path.isfile(args.rom):
            raise Failed("no ROM at %s" % args.rom)
        return args.rom
    for folder in (os.path.dirname(os.path.abspath(output)), os.path.dirname(os.path.abspath(source))):
        path = os.path.join(folder, "pinmame", "roms", set_name + ".zip")
        if os.path.isfile(path):
            return path
    raise Failed("converting this table needs %s.zip: put it in pinmame\\roms beside the table, "
                 "or give --rom" % set_name)


def save_script(path, text, encoding):
    with open(path, "w", encoding=encoding, errors="replace", newline="") as f:
        f.write(text)
    print("Script written to %s" % path)


def run_patch(args, source_table, source_script, output):
    patched = script.patch(source_script, args.set, args.modsol)
    streams, items, changes, warnings = table.plan_items(source_table.vpx.items, args.link_dmd)
    changes = patched.changes + changes

    print("%s -> set %s" % (args.table, patched.set))
    if not changes:
        print("Nothing to change: the table is already set up for VPMU.")
    for change in changes:
        print("  * " + change)
    for warning in patched.warnings + warnings:
        print("  ! " + warning)
    if args.script_out:
        save_script(args.script_out, patched.script, source_table.encoding)
    if args.dry_run or not changes:
        return

    check_output(args.table, output, args.force)
    table.write(args.table, output, gamedata=source_table.gamedata_with(patched.script),
                new_items=items, streams=streams)
    print("Wrote " + output)
    for path in table.copy_companions(args.table, output):
        print("Copied " + path)
    print("Still needed: the VPMU plugin enabled in VPX, and %s.zip in PinMAME's roms folder." % patched.set)


def run_convert(args, source_table, source_script, output, map_path):
    # a .vpxmap.json is for a table with a patcher of its own
    engine = godzilla if map_path.endswith(".vpxmap.json") else convert
    set_name = (args.set or convert.default_set(convert.load_map(map_path)) or "").lower()
    if not set_name:
        raise Failed("the map does not name a ROM set: give one with --set")
    rom_path = find_rom(args, args.table, output, set_name)
    print("%s -> converting with %s and %s (experimental)"
          % (args.table, os.path.basename(map_path), os.path.basename(rom_path)))
    done = engine.Conversion(args.table, source_script, map_path, rom_path, set_name)
    print("  * the machine runs the game: the table's own rules, music and DMD are off")
    print("  * %d objects added" % len(done.items))
    for warning in done.warnings:
        print("  ! " + warning)
    if args.script_out:
        save_script(args.script_out, done.script, "utf-8")
    if args.dry_run:
        return

    check_output(args.table, output, args.force)
    table.write(args.table, output, script=done.script, new_items=done.items, streams=done.streams)
    print("Wrote " + output)
    for path in table.copy_companions(args.table, output, ("directb2s", "ini", "pov")):
        print("Copied " + path)
    nix = os.path.splitext(output)[0] + ".nix"
    if args.force or not os.path.exists(nix):
        with open(nix, "w", encoding="utf-8", newline="\n") as f:
            f.write(convert.NIX.format(title=done.title))
        print("Wrote " + nix)
    beside = os.path.join(os.path.dirname(os.path.abspath(output)), "pinmame", "roms", set_name + ".zip")
    if not os.path.isfile(beside):
        print("  ! to play, VPMU needs %s.zip in %s" % (set_name, os.path.dirname(beside)))
    print("Still needed: the VPMU plugin enabled in VPX.")


def run(args):
    if not os.path.isfile(args.table):
        raise Failed("no table at %s" % args.table)
    try:
        source_table = table.Table(args.table)
    except (OSError, ValueError, KeyError) as e:
        raise Failed("cannot read %s: %s" % (args.table, e))

    # VPX runs a .vbs with the table's name instead of the script inside the table.
    source_script = source_table.script
    sidecar = os.path.splitext(args.table)[0] + ".vbs"
    if os.path.isfile(sidecar):
        print("Using the script in " + sidecar)
        with open(sidecar, "rb") as f:
            source_script, source_table.encoding = table.decode_script(f.read())
        source_script = source_script.lstrip("﻿")

    output = args.output or os.path.splitext(args.table)[0] + " (VPMU).vpx"
    if args.map:
        run_convert(args, source_table, source_script, output, args.map)
        return
    try:
        run_patch(args, source_table, source_script, output)
    except script.Refused:
        # no ROM game to point at VPMU: perhaps a table there is a map for
        map_path = convert.find_map(source_script)
        if not map_path:
            raise
        run_convert(args, source_table, source_script, output, map_path)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = arguments(argv)
    try:
        run(args)
    except (Failed, script.Refused, convert.ConvertError, rom.RomError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    except OSError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    return 0


def own_window():
    """Whether Windows opened a console just for us: a double-click, or a table dropped on the exe."""
    if sys.platform != "win32" or not sys.stdin or not sys.stdin.isatty():
        return False
    import ctypes
    processes = (ctypes.c_uint * 2)()
    return ctypes.windll.kernel32.GetConsoleProcessList(processes, 2) == 1


def program():
    """The exe's entry point: main(), then keep a window of our own open to be read."""
    try:
        if own_window() and len(sys.argv) == 1:
            print("Drag a table (.vpx) onto vpmu-patcher.exe, or run it from a terminal.")
            return 0
        return main()
    finally:
        if own_window():
            try:
                print()
                input("Press Enter to close.")
            except (EOFError, KeyboardInterrupt):
                pass
