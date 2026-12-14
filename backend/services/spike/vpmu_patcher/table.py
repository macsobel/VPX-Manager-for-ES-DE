"""The .vpx side. Only the streams that change are rewritten in a copy of the table; everything
else stays byte for byte, and the file's signature is recomputed (upstream's vpxfile)."""
import os
import shutil
import struct

import vpxfile

# The timers core.vbs and vpmTimer run from, with their intervals in ms (-1: every frame).
TIMERS = (("PinMAMETimer", -1), ("PulseTimer", 40))
FLASHER, TIMER = 20, 2
DMD_RENDER_MODE = 1
OLD_LINK = b"ctrl://pinmame/"

# Files VPX finds by the table's name, which a copy needs too.
COMPANIONS = ("directb2s", "ini", "nix", "pov")


def decode_script(data):
    """(text, encoding). Scripts that are not UTF-8 are kept byte for byte."""
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


class Table:
    def __init__(self, path):
        self.path = path
        self.vpx = vpxfile.VpxTable(path)
        self.vpx.ole.close()
        payload = self.vpx.gamedata_field("CODE")
        if payload is None:
            raise ValueError("the table has no script")
        self.script, self.encoding = decode_script(payload[4:])

    def gamedata_with(self, script):
        data = script.encode(self.encoding, "replace")
        return vpxfile.replace_field(self.vpx.gamedata, "CODE", struct.pack("<I", len(data)) + data)


def timer_item(name, interval):
    wide = vpxfile.wide(name)
    records = [("VCEN", struct.pack("<ff", 0, 0)), ("TMON", struct.pack("<i", 1)),
               ("TMIN", struct.pack("<i", interval)), ("NAME", wide),
               ("BGLS", struct.pack("<i", 0)), ("ENDB", b"")]
    return struct.pack("<i", TIMER) + b"".join(vpxfile.biff_record(t, p) for t, p in records)


def _text(value):
    return struct.pack("<I", len(value)) + value


def relink_flasher(data, link_dmd):
    """(new stream or None, name, is an unlinked DMD)."""
    records = [(tag, payload) for tag, payload, _ in vpxfile.item_records(data, 4)]
    name, is_dmd, linked, changed = "", False, False, False
    for i, (tag, payload) in enumerate(records):
        if tag == "NAME":
            name = vpxfile.unwide(payload)
        elif tag == "IDMD":
            is_dmd = is_dmd or any(payload)
        elif tag == "RDMD":
            is_dmd = is_dmd or struct.unpack_from("<I", payload)[0] == DMD_RENDER_MODE
        elif tag in ("LINK", "SLNK"):
            value = payload[4:]
            if value.lower().startswith(OLD_LINK):
                records[i] = (tag, _text(b"ctrl://VPMU/" + value[len(OLD_LINK):]))
                changed = True
            if tag == "LINK" and value:
                linked = True
    unlinked = is_dmd and not linked
    if unlinked and link_dmd:
        link = ("LINK", _text(b"ctrl://VPMU/display?id=0"))
        at = next((i for i, (tag, _) in enumerate(records) if tag == "LINK"), None)
        if at is None:
            records.insert(len(records) - 1, link)      # before the closing ENDB
        else:
            records[at] = link
        changed, unlinked = True, False
    new = data[:4] + b"".join(vpxfile.biff_record(t, p) for t, p in records) if changed else None
    return new, name, unlinked


def plan_items(items, link_dmd=False):
    """Which game items to change and add: (streams, new items, changes, warnings)."""
    streams, new_items, changes, warnings, unlinked = {}, [], [], [], []
    names = set()
    for index, data in enumerate(items):
        names.add(vpxfile.VpxTable.item_info(data)[1].lower())
        if struct.unpack_from("<i", data)[0] != FLASHER:
            continue
        new, name, bare = relink_flasher(data, link_dmd)
        if new is not None:
            streams["GameItem%d" % index] = new
            changes.append("link flasher %s to VPMU's display" % name)
        if bare:
            unlinked.append(name)
    if unlinked:
        warnings.append("DMD flashers with no LINK (%s): if the display stays blank, use --link-dmd"
                        % ", ".join(unlinked))
    for name, interval in TIMERS:
        if name.lower() not in names:
            new_items.append(timer_item(name, interval))
            changes.append("add the timer %s" % name)
    return streams, new_items, changes, warnings


def write(source, output, gamedata=None, new_items=(), script=None, streams=None):
    """Write `output`, a signed copy of `source` with these changes."""
    partial = os.path.abspath(output) + ".partial"
    try:
        vpxfile.write_patched(os.path.abspath(source), partial, gamedata=gamedata,
                              new_items=new_items, script=script, streams=streams)
        written = vpxfile.VpxTable(partial)
        ok = written.verify()
        written.ole.close()
        if not ok:
            raise ValueError("the written table does not pass VPX's integrity check")
        os.replace(partial, output)
    finally:
        if os.path.exists(partial):
            os.remove(partial)


def copy_companions(source, output, extensions=COMPANIONS):
    """Copies the files VPX finds by the table's name. Returns the paths written."""
    written = []
    for extension in extensions:
        old = "%s.%s" % (os.path.splitext(source)[0], extension)
        new = "%s.%s" % (os.path.splitext(output)[0], extension)
        if os.path.isfile(old) and not os.path.exists(new):
            shutil.copyfile(old, new)
            written.append(new)
    return written
