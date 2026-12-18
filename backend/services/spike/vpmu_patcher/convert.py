"""Puts a Spike 2 game on VPMU behind a scripted table that has no ROM, using a shadow map.

The matching of table objects to the machine, and the script generator, are Pinball Asset
Decryptor's (see upstream/). That generator targets its own controller, so this module:

  * translates its switch, coil and lamp numbers to the machine's own, read from the ROM;
  * replaces its controller start-up with VPMU's plugin controller (VPMU 1.2.16's way);
  * replaces its lamp handling with a loop over VPMU's per-lamp levels.
"""
import json
import os
import re
import sys

import vpxfile
import vpxshadow
import vpxsounds

from vpmu_patcher import rom

MARKER = "'==== PAD: the Spike 2 emulator drives this table (vpxshadow.py) ===="
# the map's service switch -> the system script's name for it. The CPU board's numbers differ by game
# (109-112 on some, 1009-1012 on others), and the system script knows which.
SERVICE = {9008: "swEnter", 9009: "swUp", 9010: "swDown", 9011: "swCancel"}
# map settings that depend on work the upstream controller does itself
UNSUPPORTED = ("switch_fakes", "switch_rewrite", "raw_lamp_rewrite", "mechs", "encoder_lamps")

NIX = """# {title} LCD, drawn by VPMU

- ScoreView
\tWidth: 1360
\tHeight: 768
\tFit: Contain

\tVisuals:
\t\t- Screen:
\t\t\tSrc: ctrl://VPMU/display?id=0
\t\t\tRect: [0,0,1360,768]
\t\t\tStyle: LCD
\t\t\tSize: [1360, 768]
"""


class ConvertError(Exception):
    pass


# ---------------------------------------------------------------- maps

def map_folder():
    """The `maps` folder beside the program (from source: the repository's)."""
    program = sys.executable if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(program), "maps")


# a map's kind, by its file name -> the keys it must have
KINDS = {".shadow.json": {"switches", "trough"},      # for the shadow map generator
         ".vpxmap.json": {"switch_rewrite"}}          # for a table with a patcher of its own


def load_map(path):
    try:
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        raise ConvertError("cannot read the map %s: %s" % (path, e))
    needs = KINDS[".vpxmap.json" if path.endswith(".vpxmap.json") else ".shadow.json"]
    if not isinstance(m, dict) or not needs <= set(m):
        raise ConvertError("%s is not a table map" % path)
    return m


def find_map(script, folder=None):
    """The map whose `detect` words are all in the script, or None."""
    script = script.lower()
    folder = folder or map_folder()
    if not os.path.isdir(folder):
        return None
    fits = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(tuple(KINDS)):
            continue
        path = os.path.join(folder, name)
        m = load_map(path)
        words = [w.lower() for w in m.get("detect", [])]
        if (words and all(w in script for w in words)
                and not any(w.lower() in script for w in m.get("detect_not", []))):
            fits.append((not m.get("preferred"), name, path))
    return min(fits)[2] if fits else None


def default_set(m):
    """The VPMU set a map names, or None."""
    return (m.get("vpmu") or {}).get("set")


# ---------------------------------------------------------------- numbers

def switch_number(devices, theirs):
    """The map's switch id (a row of the machine's switch table) -> its number."""
    if theirs not in devices.switches:
        raise ConvertError("the map uses switch %d, which this ROM does not have" % theirs)
    return devices.switches[theirs][0]


def check_names(m, devices):
    """Warnings where the map's switch names disagree with the ROM's (a different version)."""
    out = []
    for obj, s in m["switches"].items():
        if obj == "_":
            continue
        theirs = s.get("name", "").split(" (")[0].strip().lower()
        ours = devices.switches.get(s["id"], (0, ""))[1].lower()
        if theirs and ours and theirs != ours:
            out.append("%s: the map says switch '%s', the ROM says '%s'" % (obj, theirs, ours))
    return out


def translate_coils(m, devices):
    """The map's solenoid keys -> the machine's coil numbers."""
    solenoids, missing = {}, []
    for number, s in m.get("solenoids", {}).items():
        if number == "_":
            continue
        if number in ("46", "48", "34", "36"):          # core.vbs's flipper numbers, as VPMU sends them
            solenoids[number] = s
        elif tuple(s["coil"]) in devices.coils:
            solenoids[str(devices.coils[tuple(s["coil"])])] = s
        else:
            missing.append("%s: this ROM has no coil at %s" % (s.get("name", number), s["coil"]))
    m["solenoids"] = solenoids
    return missing


def upper_flippers(tail, m, devices):
    """VPMU reports an upper flipper's coil under its own number only: just the lower pair
    also come as core.vbs's 46 and 48, so sURFlipper (34) and sULFlipper (36) never fire."""
    for number, const in (("34", "sURFlipper"), ("36", "sULFlipper")):
        coil = tuple(m.get("solenoids", {}).get(number, {}).get("coil", ()))
        if coil in devices.coils:
            tail = re.sub(r"^SolCallback\(%s\)" % const, "SolCallback(%d)" % devices.coils[coil],
                          tail, flags=re.M)
    return tail


def renumber(tail, devices):
    """The map's switch numbers (1000 + id) in the generated script -> the machine's."""
    def one(text):
        n = int(text)
        return "0" if n == 0 else str(switch_number(devices, n - 1000))

    tail = re.sub(r"(PulseSw |PulseSwitch |PadPassSw |Controller\.Switch\(|InitSaucer \w+, )(1\d{3})\b",
                  lambda g: g[1] + one(g[2]), tail)
    tail = re.sub(r"(\.InitSw(?:8)? 0,)([\d,]+)",
                  lambda g: g[1] + ",".join(one(n) for n in g[2].split(",")), tail)
    return re.sub(r"\b90(08|09|10|11)\b", lambda g: SERVICE[int(g[0])], tail)


# ---------------------------------------------------------------- script

def replace_once(text, pattern, new, what):
    text, n = re.subn(pattern, lambda _: new, text, count=1, flags=re.S | re.M)
    if n != 1:
        raise ConvertError("could not find %s; this table or map is laid out differently from "
                           "those this tool handles" % what)
    return text


def lamp_script(m, devices):
    """Each table light follows its lamps: a colour for an RGB insert's three, else the
    brightest of them (a GI bulb on a white string and the red, green and blue ones)."""
    def lamp(address):
        if tuple(address) not in devices.leds:
            raise ConvertError("the map uses a lamp at %s, which this ROM does not have" % (address,))
        return devices.leds[tuple(address)]

    groups = {}                                     # (numbers, is colour) -> table lights
    table = dict(m.get("lamps", {}))
    table.update(m.get("retrofit_lights", {}).get("lights", {}))
    for name, v in table.items():
        if name == "_":
            continue
        lamps = [lamp(a) for a in v["leds"]]
        numbers = [n for n, _ in lamps]
        colour = bool(v.get("rgb")) and len(lamps) == 3
        if colour and isinstance(v["rgb"], str):    # the order the map lists them in
            order = v["rgb"].upper()
            numbers = [numbers[order.index(c)] for c in "RGB"]
        groups.setdefault((tuple(numbers), colour), []).append(name)

    calls = []                                      # (number, sub, argument)
    for name, v in m.get("lamp_calls", {}).items():
        if name != "_":
            calls.append((lamp(v["leds"][0])[0], v["call"], v.get("arg", 0)))

    dim = "255" if m.get("full_colour") else "18"
    out = ["", "'---- the machine's lamps: Light Reference numbers, levels 0..255",
           "Dim PadGroups(), PadByLamp, PadLevel(), PadDark, PadNext",
           "Sub PadLampsInit",
           "\tReDim PadGroups(%d) : ReDim PadLevel(1023)" % (len(groups) - 1),
           '\tSet PadByLamp = CreateObject("Scripting.Dictionary")']
    for i, ((numbers, colour), lights) in enumerate(groups.items()):
        out.append("\tPadGroups(%d) = Array(Array(%s), Array(%s), %s)"
                   % (i, ", ".join(map(str, numbers)), ", ".join(lights), colour))
    out += ["\tDim i, n",
            "\tFor i = 0 To UBound(PadGroups)",
            "\t\tFor Each n In PadGroups(i)(0)",
            '\t\t\tIf Not PadByLamp.Exists(n) Then PadByLamp.Add n, CreateObject("Scripting.Dictionary")',
            "\t\t\tPadByLamp(n)(i) = True",
            "\t\tNext",
            "\tNext",
            "\tPadDark = Array(%s)" % ", ".join(m.get("dark", [])),
            "\tPadNext = 0",
            "End Sub",
            "Sub PadUpdateLamps",
            "\tOn Error Resume Next",
            "\tDim o, i, n, chg, dirty",
            "\tchg = Controller.ChangedLamps",
            '\tSet dirty = CreateObject("Scripting.Dictionary")',
            "\tIf IsArray(chg) Then",
            "\t\tFor i = 0 To UBound(chg)",
            "\t\t\tn = CLng(chg(i, 0))"]
    for number, call, arg in calls:
        out.append("\t\t\tIf n = %d Then %s %s, chg(i, 1)" % (number, call, arg))
    out += ["\t\t\tPadLevel(n) = chg(i, 1)",
            "\t\t\tIf PadByLamp.Exists(n) Then",
            "\t\t\t\tFor Each o In PadByLamp(n).Keys : dirty(o) = True : Next",
            "\t\t\tEnd If",
            "\t\tNext",
            "\tEnd If",
            "\tIf GameTime >= PadNext Then   ' the machine's last word again, over the table's own",
            "\t\tPadNext = GameTime + 500",
            "\t\tFor i = 0 To UBound(PadGroups) : dirty(i) = True : Next",
            "\t\tFor Each o In PadDark : o.State = 0 : Next",
            "\tEnd If",
            "\tFor Each i In dirty.Keys : PadShow i : Next",
            "End Sub",
            "Sub PadShow(i)",
            "\tOn Error Resume Next",
            "\tDim o, c, n, r, g, b, top",
            "\tc = PadGroups(i)(0)",
            "\ttop = 0",
            "\tFor Each n In c",
            "\t\tIf CLng(PadLevel(n)) > top Then top = CLng(PadLevel(n))",
            "\tNext",
            "\tFor Each o In PadGroups(i)(1)",
            "\t\tIf PadGroups(i)(2) And top > 0 Then",
            "\t\t\tr = CLng(PadLevel(c(0))) : g = CLng(PadLevel(c(1))) : b = CLng(PadLevel(c(2)))",
            "\t\t\to.ColorFull = RGB(r * 255 \\ top, g * 255 \\ top, b * 255 \\ top)",
            "\t\t\to.Color = RGB(r * %s \\ top, g * %s \\ top, b * %s \\ top)" % (dim, dim, dim),
            "\t\tEnd If",
            "\t\to.State = top / 255",
            "\tNext",
            "End Sub"]
    return "\n".join(out) + "\n"


def edit_table_part(head, set_name):
    """The table's own script: name the set and make VPMU's controller."""
    lines = head.split("\n")
    name = re.compile(r'^\s*(?:Const\s+)?cGameName\s*=\s*"([^"]*)"', re.I)
    at = next((i for i, ln in enumerate(lines) if name.match(ln)), None)
    if at is None:
        raise ConvertError("the table's script has no cGameName")
    lines[at:at + 1] = ['Const cGameName = "%s"' % set_name,
                        'Const B2ScGameName = "%s"   \' the backglass and DOF name' % name.match(lines[at])[1]]

    # the system script loads core.vbs itself, and LoadEM would put B2S.Server in `Controller`
    core_at = None
    for i, line in enumerate(lines):
        if re.match(r'\s*ExecuteGlobal\s+GetTextFile\(\s*"core\.vbs"', line, re.I):
            core_at = i
            lines[i] = "' core.vbs comes with the system script"
            if i + 1 < len(lines) and re.match(r"\s*If\s+Err\b", lines[i + 1], re.I):
                lines[i + 1] = ""
        elif re.match(r"\s*(?:Pad)?LoadEM\b", line, re.I):
            lines[i] = "' LoadEM: VPMU's controller starts B2S beside it"

    # the controller is made after controller.vbs is loaded, and the game must be named first:
    # VPMU adds the system script to the table's script when the game is named
    loads = re.compile(r'^[^\']*GetTextFile\(\s*"controller\.vbs"', re.I)
    at = next((i for i, ln in enumerate(lines) if loads.match(ln)), None)
    call = 'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName'
    if at is None:
        own = _own_loader(lines)
        if own is None or core_at is None:
            raise ConvertError("the table does not load controller.vbs")
        # the table carries controller.vbs's loader subs and loads core.vbs where its global code starts, so
        # making the controller takes that place
        named = lines.index('Const cGameName = "%s"' % set_name)
        if core_at < named:
            raise ConvertError("the table loads core.vbs before it names its game")
        lines[core_at] = "On Error Goto 0\n" + call   # not inside the sub's On Error Resume Next
        return "\n".join(lines)
    sub = None
    for i in range(at, -1, -1):
        if re.match(r"\s*End\s+Sub\b", lines[i], re.I):
            break
        found = re.match(r"\s*(?:Private\s+|Public\s+)?Sub\s+(\w+)", lines[i], re.I)
        if found:
            sub = found[1]
            break
    if sub:
        at = next((i for i, ln in enumerate(lines)
                   if re.match(r"\s*(?:Call\s+)?%s\s*(?:\(\s*\))?\s*(?:'.*)?$" % sub, ln, re.I)), None)
        if at is None:
            raise ConvertError("cannot find where the table calls %s, which loads controller.vbs" % sub)
    else:
        while at + 1 < len(lines) and re.match(r"\s*(If\s+Err\b|On\s+Error\s+Goto\s+0)", lines[at + 1], re.I):
            at += 1
    # the game must be named before the controller is made, so it also goes after the cGameName line
    named = lines.index('Const cGameName = "%s"' % set_name)
    lines.insert(max(at, named) + 1, call)
    return "\n".join(lines)


def _own_loader(lines):
    """True, with the table's own LoadVPinMAME renamed out of the way, when it carries its own loader subs
    (LoadVPMALT, LoadController) instead of loading controller.vbs; None when it does not."""
    if not any(re.match(r"\s*Sub\s+LoadVPMALT\b", ln, re.I) for ln in lines):
        return None
    # the system script defines LoadVPinMAME(VPMver, VBSfile, VBSver), which the table's own would clash with
    for i, ln in enumerate(lines):
        if re.match(r"\s*Sub\s+LoadVPinMAME\s*(?:\(\s*\))?\s*$", ln, re.I):
            lines[i] = ln.replace("LoadVPinMAME", "PadOldLoadVPinMAME")
    for i, ln in enumerate(lines):
        if re.match(r"\s*LoadVPinMAME\s*$", ln, re.I):
            lines[i] = re.sub(r"LoadVPinMAME\s*$",
                              'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName',
                              ln, flags=re.I)
    return True


def tilt_objects(m):
    """The slingshots and pop bumpers: VPX's own, to be on only while the game says."""
    return [obj for obj, s in m["switches"].items()
            if obj != "_" and re.search(r"SLING|BUMPER", s.get("name", "").split(" (")[0], re.I)]


def drop_generated_lamps(tail):
    """A table saved already patched (the Godzilla Pro colour mod) has the generator's lamp loop:
    ours replaces it."""
    return re.sub(r"^'---- the machine's lamps: number 1000.*?^Sub PadDumpLamps\b.*?^End Sub\n", "",
                  tail, flags=re.M | re.S)


def to_vpmu(script, m, devices, set_name):
    head, sep, tail = script.partition(MARKER)
    if not sep:
        raise ConvertError("the generator's output has changed: no bridge marker")
    head = edit_table_part(head, set_name)
    tail = drop_generated_lamps(tail)
    tail = renumber(tail, devices)

    tail = replace_once(tail, r"^Function PadB2SCtl\b.*?^End Function",
                        "Function PadB2SCtl\n\tSet PadB2SCtl = B2SController\nEnd Function", "PadB2SCtl")
    if "Sub PadLoadEM" in tail:
        tail = replace_once(tail, r"^Sub PadLoadEM\b.*?^End Sub", "Sub PadLoadEM\nEnd Sub", "PadLoadEM")
    start = ("\tvpmInit Me\n"
             "\tOn Error Resume Next\n"
             "\tWith Controller\n"
             "\t\t.GameName = cGameName\n"
             "\t\t.SolMask(2) = 2           ' lamps and coils as levels\n"
             "\t\tErr.Clear\n"
             "\t\t.Run GetPlayerHWnd\n"
             '\t\tIf Err Then MsgBox "Can\'t start " & cGameName & ": " & Err.Description\n'
             "\tEnd With\n"
             "\tOn Error Goto 0\n")
    tail = replace_once(tail, r"^\tOn Error Resume Next\n\tIf IsObject\(Controller\) Then.*?^\tOn Error Goto 0\n",
                        start, "the controller start-up")

    objects = tilt_objects(m)
    balls = m["trough"].get("balls", 6)
    trough = [switch_number(devices, n) for n in m["trough"]["switches"][:balls]]
    after = ["\tvpmNudge.TiltSwitch = swTilt",
             "\tvpmNudge.Sensitivity = 1"]
    if objects:
        after += ["\tvpmNudge.TiltObj = Array(%s)" % ", ".join(objects),
                  "\tvpmNudge.SolGameOn False"]
    after += ['\tvpmTimer.AddTimer 2000, "PadTroughAgain \'"',
              "\tPadLampsInit",
              '\tSet LampCallback = GetRef("PadUpdateLamps")']
    after += ["\t%s.StopPlay" % s for s in m.get("_lightseqs", [])]
    tail = replace_once(tail, r"(?=^End Sub\n\nSub Table1_Exit)", "\n".join(after) + "\n",
                        "the end of Table1_Init")
    tail = replace_once(tail, r"^(?:\tController\.PadDOFFinish\n)?\tController\.PadB2SFinish\n(?:\tIf IsObject\(PadB2S\)[^\n]*\n)?",
                        "\tIf B2SOnALT Then B2SController.Stop\n", "the shutdown")
    # the upstream test hook reads key presses from a file in %TEMP%
    tail = replace_once(tail, r"^Sub PadTestTimer_Timer\b.*?^End Sub\n", "", "the test hook")
    # the coin door (End), as the system script's own key handlers work it: the service buttons need it open
    tail = replace_once(tail, r"^Sub Table1_KeyDown\(ByVal KeyCode\)\n",
                        "Sub Table1_KeyDown(ByVal KeyCode)\n"
                        "\tIf KeyCode = keyCoinDoor Then\n"
                        "\t\tIf toggleKeyCoinDoor Then Controller.Switch(swCoinDoor) = Not Controller.Switch(swCoinDoor) "
                        "Else Controller.Switch(swCoinDoor) = inverseKeyCoinDoor\n"
                        "\tEnd If\n", "Table1_KeyDown")
    tail = replace_once(tail, r"^Sub Table1_KeyUp\(ByVal KeyCode\)\n",
                        "Sub Table1_KeyUp(ByVal KeyCode)\n"
                        "\tIf KeyCode = keyCoinDoor Then\n"
                        "\t\tIf toggleKeyCoinDoor = False Then Controller.Switch(swCoinDoor) = Not inverseKeyCoinDoor\n"
                        "\tEnd If\n", "Table1_KeyUp")

    extra = ["", "' the balls' switches again, once the machine runs",
             "Sub PadTroughAgain",
             "\t" + " : ".join("Controller.Switch(%d) = True" % n for n in trough),
             "End Sub",
             'SolCallback(GameOnSolenoid) = "vpmNudge.SolGameOn"']
    tail = upper_flippers(tail, m, devices)
    return head + sep + tail + "\n".join(extra) + "\n" + lamp_script(m, devices)


# ---------------------------------------------------------------- the table

class Conversion:
    """A converted table, ready to write."""

    def __init__(self, source, script_text, map_path, rom_path, set_name=None):
        m = load_map(map_path)
        if (m.get("platform") or "spike2").lower() != "spike2" or m.get("patcher"):
            raise ConvertError("this map is for a table or machine this tool does not convert")
        self.set = (set_name or default_set(m) or "").lower()
        if not self.set:
            raise ConvertError("the map does not name a ROM set: give one with --set")
        self.title = m.get("title", self.set)
        self.warnings = ["the map uses '%s', which only upstream's controller does" % k
                         for k in UNSUPPORTED if m.get(k)]
        devices = rom.read(rom_path)
        self.warnings += check_names(m, devices)
        self.warnings += translate_coils(m, devices)

        # our own lamp loop replaces the generator's
        vpxshadow.lamp_groups = lambda _: {}
        vpxshadow.lamp_calls = lambda _: {}
        m.get("retrofit_timers", {}).pop("PadTestTimer", None)

        table = vpxfile.VpxTable(source)
        try:
            if not table.verify():
                raise ConvertError("the table does not pass VPX's integrity check")
            info = [table.item_info(d) for d in table.items]
            existing = {n.lower() for _, n, _ in info}
            names = set(existing)
            for key in ("retrofit_triggers", "retrofit_items", "retrofit_targets"):
                names |= {n.lower() for n in m.get(key, {})}
            names |= {n.lower() for n in m.get("retrofit_lights", {}).get("lights", {})}
            self.warnings += ["the table has no light named %s" % n
                              for n in vpxshadow.drop_missing_lights(m, names)]
            self.warnings += ["the table has no object named %s" % n
                              for n in list(m["switches"]) + list(vpxshadow.saucers(m))
                              if n != "_" and n.lower() not in names]
            m["_lightseqs"] = sorted(n for k, n, _ in info if k == "LightSeq")
            m["_shapes"] = sorted(n for k, n, _ in info if k in vpxshadow.SHAPELESS)

            self.report = []
            script_text = script_text.replace("\r\n", "\n")
            if MARKER in script_text:
                # a mod saved from an already patched table (the Godzilla Pro colour mod) has the
                # bridge and its objects: patching again would define everything twice
                script = script_text
            else:
                script, self.report = vpxshadow.patch(script_text, m)
            script = to_vpmu(script, m, devices, self.set)
            script, self.streams = vpxsounds.quiet(script, table.ole, self.report, m.get("mute_sounds", ()))
            self.items = [d for d in vpxshadow.retrofit_items(table, m)
                          if table.item_info(d)[1].lower() not in existing]
            self.streams.update(vpxshadow.auto_plunger_item(table, m))
            self.streams.update(vpxshadow.item_fields(table, m))
        except (AssertionError, KeyError, ValueError) as e:
            raise ConvertError("the map does not fit this table: %s" % e)
        finally:
            table.ole.close()
        if re.search(r"Controller\.(GetMech|Lamp\()", script):
            self.warnings.append("the script calls the upstream controller in ways VPMU may not answer")
        self.script = script.replace("\r\n", "\n").replace("\n", "\r\n")
