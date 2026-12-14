"""Reads the switch, coil and lamp lists out of a Spike 2 ROM set's game program.

The layout follows VPMU's `spike2_devices.cpp`. The program is only parsed, never run.
"""
import struct
import zipfile


class RomError(Exception):
    pass


class Devices:
    def __init__(self):
        self.switches = {}      # table row -> (number, name); the row is the map's switch id
        self.coils = {}         # (node, position) -> number
        self.leds = {}          # (node, position) -> (number, name)


class _Elf:
    def __init__(self, data):
        if data[:5] != b"\x7fELF\x01":
            raise RomError("the game program is not a 32-bit ELF file")
        phoff = struct.unpack_from("<I", data, 28)[0]
        size, count = struct.unpack_from("<HH", data, 42)
        self.segments = []      # (address, bytes, writable)
        for i in range(count):
            kind, offset, va, _, filesz, _, flags = struct.unpack_from("<7I", data, phoff + i * size)
            if kind == 1:
                self.segments.append((va, data[offset:offset + filesz], bool(flags & 2)))

    def u32(self, address):
        for va, data, _ in self.segments:
            if va <= address and address - va + 4 <= len(data):
                return struct.unpack_from("<I", data, address - va)[0]
        return None

    def name(self, pointer_list):
        pointer = self.u32(pointer_list) if pointer_list else None
        if pointer is None:
            return ""
        for va, data, _ in self.segments:
            if va <= pointer < va + len(data):
                text = data[pointer - va:pointer - va + 64].split(b"\0", 1)[0]
                if any(c < 0x20 or c > 0x7e for c in text):
                    return ""
                return text.decode("ascii").rstrip()
        return ""


def parse(program):
    elf = _Elf(program)

    # every (pointer, count, entry size) triple that could describe a table
    tables = []
    for va, data, writable in elf.segments:
        if not writable:
            continue
        end = va + len(data)
        words = struct.unpack_from("<%dI" % (len(data) // 4), data)
        for i in range(len(words) - 2):
            pointer, count, size = words[i:i + 3]
            if (va <= pointer < end and 1 <= count <= 4096 and 8 <= size <= 256 and size % 4 == 0
                    and pointer + count * size <= end):
                tables.append((pointer, count, size))

    def at(table, row, offset):
        value = elf.u32(table[0] + row * table[2] + offset)
        return 0 if value is None else value

    # devices: number w2, name w4, board|position w7, type|flags w8 (1 switch, 2 coil, 3 LED)
    device_table = None
    for table in tables:
        _, count, size = table
        if size != 48 or count < 16 or (device_table and count <= device_table[1]):
            continue
        fit = sum(1 for i in range(1, count)
                  if 1 <= at(table, i, 32) & 0xffff < 16 and at(table, i, 28) & 0xffff < 64
                  and elf.name(at(table, i, 16)))
        if fit * 10 >= (count - 1) * 9:
            device_table = table
    if not device_table:
        raise RomError("no device table found in the game program (an unsupported layout)")
    devices = [(elf.name(at(device_table, i, 16)), at(device_table, i, 28) & 0xffff,
                at(device_table, i, 28) >> 16, at(device_table, i, 32) & 0xffff)
               for i in range(device_table[1])]        # name, board, position, type

    boards = next((t for t in tables if t[2] == 16 and 2 <= t[1] <= 32
                   and elf.name(at(t, 0, 8)) == "INVALID"), None)
    if not boards:
        raise RomError("no node board table found in the game program")
    node = [(at(boards, i, 12) >> 16) & 0xff for i in range(boards[1])]

    def best(low, high, kind, index_of):
        found, found_count = None, 0
        for table in tables:
            _, count, size = table
            if not low <= size <= high or count < 2 or table[0] == device_table[0]:
                continue
            named, fit = set(), 0
            for i in range(1, count):
                x = index_of(table, i)
                if x < len(devices) and devices[x][3] == kind:
                    fit += 1
                    named.add(x)
            if len(named) > found_count and fit * 10 >= (count - 1) * 8:
                found, found_count = table, len(named)
        return found

    def rows(table, index_of, kind):
        if not table:
            return
        for i in range(1, table[1]):
            x = index_of(table, i)
            if x < len(devices) and devices[x][3] == kind:
                name, board, position, _ = devices[x]
                yield i, (node[board], position), name

    out = Devices()

    switch_index = lambda t, i: at(t, i, t[2] - 20) >> 16               # noqa: E731
    switches = best(36, 256, 1, switch_index)
    for i, _, name in rows(switches, switch_index, 1):
        out.switches[i] = (at(switches, i, switches[2] - 20) & 0xffff, name)

    plain = lambda t, i: at(t, i, 32)                                   # noqa: E731
    packed = lambda t, i: at(t, i, 28) >> 16                            # noqa: E731
    coils_plain, coils_packed = best(52, 64, 2, plain), best(52, 64, 2, packed)
    count = lambda t, f: sum(1 for _ in rows(t, f, 2))                  # noqa: E731
    if count(coils_packed, packed) > count(coils_plain, plain):
        for i, address, _ in rows(coils_packed, packed, 2):
            out.coils[address] = at(coils_packed, i, 28) & 0xffff
    else:
        for i, address, _ in rows(coils_plain, plain, 2):
            out.coils[address] = (at(coils_plain, i, 48) >> 16) & 0xff

    led_index = lambda t, i: at(t, i, 12) >> 16                         # noqa: E731
    leds = best(24, 24, 3, led_index)
    for i, address, name in rows(leds, led_index, 3):
        out.leds[address] = (at(leds, i, 12) & 0xffff, name)

    if not (out.switches and out.coils and out.leds):
        raise RomError("the game program's switch, coil or lamp table could not be read")
    return out


def read(path):
    """The device lists from a ROM set zip (or an unpacked `game` program)."""
    if not zipfile.is_zipfile(path):
        with open(path, "rb") as f:
            return parse(f.read())
    with zipfile.ZipFile(path) as z:
        games = sorted((i for i in z.infolist() if i.filename.rsplit("/", 1)[-1] == "game"),
                       key=lambda i: len(i.filename))
        if not games:
            raise RomError("%s holds no 'game' program" % path)
        return parse(z.read(games[0]))
