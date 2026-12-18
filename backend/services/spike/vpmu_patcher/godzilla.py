"""marty02's "Godzilla Limited Edition" 2.6, moved from Sega's 1998 ROM to Stern's Godzilla on VPMU.

Upstream's patch_godzilla.py rewires the table for its own controller. This module runs it
unchanged, then moves the result to VPMU: its plugin controller, the machine's own switch, coil
and lamp numbers, and the things upstream's controller did itself (the shield motor) or that
VPMU leaves to the table (flipper end-of-stroke switches, the building's up and down switches).
"""
import re

import patch_godzilla
import vpxfile
import vpxsounds

from vpmu_patcher import convert, rom

BUILDING_UP = 8100          # the building's stepper, in steps from Building Down


def renumber(text, devices):
    """upstream's switch numbers (1000 + id) -> the machine's."""
    def one(number):
        n = int(number)
        return str(convert.switch_number(devices, n - 1000)) if n >= 1000 else number

    text = re.sub(r"(?i)(PulseSw\s*\(?\s*|Controller\.Switch\s*\(\s*|InitSaucer \w+, )(1\d{3})\b",
                  lambda g: g[1] + one(g[2]), text)
    return re.sub(r"(\.InitSw 0,)([\d,]+)", lambda g: g[1] + ",".join(one(n) for n in g[2].split(",")), text)


def colour_inserts(m, devices):
    """Mark the lights whose three lamps the ROM names -R, -G and -B."""
    for lights in (m["lamps"], m["retrofit_lights"]["lights"]):
        for name, v in lights.items():
            if name != "_" and len(v["leds"]) == 3:
                ends = [devices.leds.get(tuple(a), (0, ""))[1][-2:].upper() for a in v["leds"]]
                if ends == ["-R", "-G", "-B"]:
                    v["rgb"] = True


def to_vpmu(script, m, devices, set_name):
    once = convert.replace_once
    switch = lambda i: convert.switch_number(devices, i)
    holds = m["switch_holds"]
    trough = [switch(i) for i in holds["trough"][:6]]
    shield = m["switch_fakes"]["shield_motor"]

    script = renumber(script.replace("\r\n", "\n"), devices)

    # the header: controller.vbs, VPMU's controller, and the set's name
    script = once(script, r'ExecuteGlobal GetTextFile\("PADSPIKE2\.vbs"\)',
                  'ExecuteGlobal GetTextFile("controller.vbs")', "the controller script")
    script = once(script, r'If Err Then MsgBox "You need PADSPIKE2[^\n]*',
                  'If Err Then MsgBox "Can\'t open controller.vbs"', "its error message")
    backglass = re.search(r'^PadB2SName = "([^"]*)"', script, re.M)
    script = once(script, r'^Const cGameName="godzilla_le"[^\n]*\n(?:PadB2SName = [^\n]*\n)?',
                  'Const cGameName = "%s"\n'
                  'Const B2ScGameName = "%s"   \' the backglass and DOF name\n'
                  'Const UseSolenoids = 1, UseLamps = 0, UseGI = 0, SCoin = "coin"\n'
                  % (set_name, backglass[1] if backglass else "godzilla"), "cGameName")
    script = once(script, r'^LoadVPM "01000000","PADSPIKE2\.vbs",3\.10',
                  'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName',
                  "LoadVPM")

    # the controller's start: lamps as levels, and the building's mech left on
    script = once(script, r"^[ \t]*On Error Resume Next[ \t]*\n[ \t]*With Controller\b.*?"
                          r"^[ \t]*End With[ \t]*\n[ \t]*On Error Goto 0[ \t]*\n",
                  "\tOn Error Resume Next\n"
                  "\tWith Controller\n"
                  "\t\t.GameName = cGameName\n"
                  "\t\t.SolMask(2) = 2           ' lamps and coils as levels\n"
                  "\t\tErr.Clear\n"
                  "\t\t.Run GetPlayerHWnd\n"
                  '\t\tIf Err Then MsgBox "Can\'t start " & cGameName & ": " & Err.Description\n'
                  "\tEnd With\n"
                  "\tOn Error Goto 0\n", "the controller start-up")
    init = re.search(r"^Sub Table1_Init\b.*?(?=^End Sub)", script, re.M | re.S)
    if not init:
        raise convert.ConvertError("the table has no Table1_Init")
    script = (script[:init.end()] +
                  "\tvpmNudge.SolGameOn False\n"
                  "\tPadLampsInit\n"
                  '\tSet LampCallback = GetRef("PadUpdateLamps")\n'
                  '\tvpmTimer.AddTimer 2000, "PadStartSwitches \'"\n' + script[init.end():])
    script = once(script, r"(?i)^sub Table1_Exit[^\n]*",
                  "Sub Table1_Exit\n\tController.Stop\n\tIf B2SOnALT Then B2SController.Stop\nEnd Sub",
                  "Table1_Exit")

    # keys: the system script's handlers do the rest; the lockbar is the Action Button
    for event, state in (("KeyDown", "True"), ("KeyUp", "False")):
        script = once(script, r"^Sub Table1_%s\(ByVal KeyCode\)\n" % event,
                      "Sub Table1_%s(ByVal KeyCode)\n"
                      "\tIf KeyCode = LockBarKey Then Controller.Switch(swLaunch) = %s\n" % (event, state),
                      "Table1_%s" % event)

    # lamps: ours replace the table's; its fast lamp timer now does the table's mechanisms
    script = once(script, r"^Sub LampTimer_Timer\(\).*?^End Sub",
                  "Sub LampTimer_Timer()\n\tPadMechs\nEnd Sub", "LampTimer_Timer")
    script = once(script, r"^Sub UpdateLamps\b.*?^End Sub", "Sub UpdateLamps\nEnd Sub", "UpdateLamps")
    script = once(script, r"^Sub PadTestTimer_Timer\b.*?^End Sub\n", "", "the test hook")

    # the upper left flipper is its coil's number on VPMU
    script = once(script, r"^SolCallback\(sULFlipper\)", "SolCallback(%d)" % devices.coils[(8, 6)],
                  "the upper flipper")

    shield_coil = devices.coils[tuple(shield["coil"])]
    extra = [
        "",
        'SolCallback(GameOnSolenoid) = "vpmNudge.SolGameOn"',
        'SolCallback(%d) = "PadShield"          \' SHIELD MOTOR' % shield_coil,
        "",
        "' the balls' and the shield's switches, once the machine runs",
        "Sub PadStartSwitches",
        "\t" + " : ".join("Controller.Switch(%d) = True" % n for n in trough),
        "\tController.Switch(%d) = True" % switch(shield["closed"]),
        "End Sub",
        "",
        "' the shield has no moving part on this table: its end switches follow the motor",
        "Dim PadShieldOpen, PadShieldMoving",
        "Sub PadShield(Enabled)",
        "\tIf Not Enabled Or PadShieldMoving Then Exit Sub",
        "\tPadShieldMoving = True",
        "\tIf PadShieldOpen Then Controller.Switch(%d) = False Else Controller.Switch(%d) = False"
        % (switch(shield["open"]), switch(shield["closed"])),
        '\tvpmTimer.AddTimer %d, "PadShieldArrive \'"' % shield["travel_ms"],
        "End Sub",
        "Sub PadShieldArrive",
        "\tPadShieldMoving = False",
        "\tPadShieldOpen = Not PadShieldOpen",
        "\tIf PadShieldOpen Then Controller.Switch(%d) = True Else Controller.Switch(%d) = True"
        % (switch(shield["open"]), switch(shield["closed"])),
        "End Sub",
        "",
        "' flipper end-of-stroke switches, and the building's from its stepper",
        "Dim PadSent(4)",
        "Sub PadSet(i, number, state)",
        "\tIf PadSent(i) = state Then Exit Sub",
        "\tController.Switch(number) = state",
        "\tPadSent(i) = state",
        "End Sub",
        "Sub PadMechs",
        "\tOn Error Resume Next",
        "\tPadSet 0, %d, Abs(LeftFlipper.CurrentAngle - LeftFlipper.EndAngle) < 3" % switch(54),
        "\tPadSet 1, %d, Abs(RightFlipper.CurrentAngle - RightFlipper.EndAngle) < 3" % switch(65),
        "\tPadSet 2, %d, Abs(LeftFlipperH.CurrentAngle - LeftFlipperH.EndAngle) < 3" % switch(52),
        "\tDim steps",
        "\tErr.Clear",
        "\tsteps = Controller.GetMech(0)",
        "\tIf Err Then Exit Sub",
        "\tPadSet 3, %d, steps >= %d     ' BUILDING UP" % (switch(92), BUILDING_UP),
        "\tPadSet 4, %d, steps <= 20       ' BUILDING DOWN" % switch(93),
        "End Sub",
    ]
    return script + "\n".join(extra) + "\n" + convert.lamp_script(m, devices)


class Conversion:
    """A converted table, ready to write; the same shape as convert.Conversion."""

    def __init__(self, source, script_text, map_path, rom_path, set_name=None):
        m = convert.load_map(map_path)
        self.set = (set_name or convert.default_set(m) or "").lower()
        if not self.set:
            raise convert.ConvertError("the map does not name a ROM set: give one with --set")
        self.title = m["title"]
        self.warnings, self.report = [], []
        devices = rom.read(rom_path)
        missing = convert.translate_coils(m, devices)
        if missing:
            raise convert.ConvertError("this table needs the Limited Edition ROM: %s" % "; ".join(missing))
        colour_inserts(m, devices)
        m["retrofit_timers"].pop("PadTestTimer", None)

        table = vpxfile.VpxTable(source)
        try:
            if not table.verify():
                raise convert.ConvertError("the table does not pass VPX's integrity check")
            script, _ = patch_godzilla.patch_script(script_text, m)
            script = to_vpmu(script, m, devices, self.set)
            script, self.streams = vpxsounds.quiet(script, table.ole, self.report)
            self.items = patch_godzilla.retrofit_items(table, m)
        except (AssertionError, KeyError, ValueError) as e:
            raise convert.ConvertError("this is not the table version the map was made for: %s" % e)
        finally:
            table.ole.close()
        self.script = script.replace("\r\n", "\n").replace("\n", "\r\n")
