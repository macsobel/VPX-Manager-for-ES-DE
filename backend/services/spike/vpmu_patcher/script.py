"""The table script's side of the patch: plain text in, plain text out.

The rules come from the VPMU README ("Making a table") and `src/cgc/CC_Z5.md`.
"""
import re
from dataclasses import dataclass, field

# The Chicago Gaming and Pedretti Gaming sets: VPMU runs them with the Williams numbers.
REMAKE_SETS = ("afmr_100", "ccr_115", "ccr_117", "mmr_300", "mbr_103", "pulpf_102", "fh2_11",
               "totanr_0992", "whirltc_070")

# Williams set prefix -> the VPMU set that replaces it.
REMAKES = (("afm_", "afmr_100"), ("cc_", "ccr_115"), ("mm_", "mmr_300"),
           ("mb_", "mbr_103"), ("fh_", "fh2_11"), ("totan_", "totanr_0992"),
           ("whirl_", "whirltc_070"))

# Cabinet switches spike2.vbs declares itself; a table must not.
SPIKE2_SWITCHES = ("swCoin[1-4]|swStartButton|swTournament|swLaunch|swTilt|swSlamTilt|"
                   "swCoinDoor|swLLFlip|swLRFlip|swULFlip|swURFlip|swDip1|swEnter|swUp|swDown|swCancel")

MARK = "' vpmu-patcher:"


class Refused(Exception):
    """The table cannot be patched; the message says why."""


@dataclass
class Patched:
    script: str
    set: str
    changes: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def rx(pattern):
    return re.compile(pattern, re.I)


def split_comment(line):
    """A line's code and its trailing comment."""
    if line.lstrip()[:4].lower() == "rem ":
        return "", line
    quoted = False
    for i, c in enumerate(line):
        if c == '"':
            quoted = not quoted
        elif c == "'" and not quoted:
            return line[:i], line[i:]
    return line, ""


class Script:
    def __init__(self, text):
        self.eol = "\r\n" if "\r\n" in text else "\n"
        self.lines = [ln[:-1] if ln.endswith("\r") else ln for ln in text.split("\n")]

    def text(self):
        return self.eol.join(self.lines)

    def find(self, pattern):
        """The index of the first line whose code matches, or None."""
        return next((i for i, ln in enumerate(self.lines) if pattern.search(split_comment(ln)[0])), None)

    def has(self, pattern):
        return self.find(rx(pattern)) is not None

    def capture(self, pattern):
        pattern = rx(pattern)
        for line in self.lines:
            found = pattern.search(split_comment(line)[0])
            if found:
                return found[1]
        return None

    def replace(self, pattern, repl):
        """Replace in code only, never in comments. Returns the line numbers changed."""
        changed = []
        for i, line in enumerate(self.lines):
            code, comment = split_comment(line)
            new = pattern.sub(repl, code)
            if new != code:
                self.lines[i] = new + comment
                changed.append(i + 1)
        return changed


def lines_of(numbers):
    return "%s %s" % ("line" if len(numbers) == 1 else "lines", ", ".join(map(str, numbers)))


def patch(text, set_name=None, modsol=False):
    s = Script(text)
    changes, warnings = [], []

    # The system script the table loads decides what has to change.
    load = rx(r'\b(LoadVPM(?:ALT)?)\s*\(?\s*"([^"]*)"\s*,\s*"([^"]+\.vbs)"')
    load_line = s.find(load)
    if load_line is None:
        if s.has(r'CreateObject\s*\(\s*"VPMU\.Controller"\s*\)') and s.has(r"\bController\.GameName\b"):
            raise Refused("this table already runs VPMU 1.2.16's way: it makes VPMU's controller "
                          "itself and loads no PinMAME system script for the patch to replace.")
        raise Refused("this table loads no PinMAME system script (it is an EM or original table, or "
                      "builds its controller some other way). There is no emulated game in it for "
                      "VPMU to run, and a script patch cannot add one.")
    found = load.search(split_comment(s.lines[load_line])[0])
    loader, vbs = found[1], found[3]
    system = {"spike2.vbs": "spike2", "cgc.vbs": "cgc", "wpc.vbs": "wpc",
              "s11.vbs": "s11"}.get(vbs.lower())
    if system is None:
        raise Refused("this table loads %s. VPMU only runs tables built on spike2.vbs, cgc.vbs, "
                      "WPC.VBS or S11.VBS." % vbs)
    if s.has(r"^\s*(Private\s+|Public\s+)?Sub\s+(LoadVPMALT|LoadController)\b"):
        raise Refused("this table carries its own copy of controller.vbs's loader subs, which would "
                      "override the ones VPMU needs. Remove them from the script, then patch it again.")

    # cGameName
    original = s.capture(r'\bcGameName\s*=\s*"([^"]*)"')
    if original is None:
        raise Refused('no cGameName = "..." found in the script.')
    lower = original.lower()
    allowed_remakes = {
        "wpc": tuple(r for r in REMAKE_SETS if r != "whirltc_070"),
        "s11": ("whirltc_070",),
    }.get(system)
    if set_name:
        chosen = set_name.lower()
    elif allowed_remakes is None or lower in allowed_remakes:
        chosen = lower
    else:
        chosen = next((new for prefix, new in REMAKES
                       if new in allowed_remakes and lower.startswith(prefix)), None)
        if chosen is None:
            if system == "s11":
                raise Refused('VPMU has no remake of "%s". VPMU replaces only Whirlwind '
                              "(Whirlwind: Total Chaos) for S11 tables." % original)
            raise Refused('VPMU has no remake of "%s". It replaces only Attack From Mars, Cactus '
                          "Canyon, Medieval Madness, Monster Bash, FunHouse and Tales of the "
                          "Arabian Nights." % original)
    if allowed_remakes is not None and chosen not in allowed_remakes:
        label = "a WPC" if system == "wpc" else "an S11"
        raise Refused('"%s" is not a VPMU set for %s table. Choose one of: %s.'
                      % (chosen, label, ", ".join(allowed_remakes)))
    if chosen != lower:
        at = s.replace(rx(r'(\bcGameName\s*=\s*)"([^"]*)"'), lambda c: '%s"%s"' % (c[1], chosen))
        changes.append('cGameName "%s" -> "%s" (%s)' % (original, chosen, lines_of(at)))

    # VPMU 1.2.16's way, as in convert.py: the plugin supplies the system
    # script itself once the game is named, so the load line is replaced by
    # making VPMU's controller. A script that already makes a controller
    # (either kind) keeps its own creation and the load is simply dropped,
    # so no script ends up making the controller twice.
    switched = loader.lower() == "loadvpm"
    code, comment = split_comment(s.lines[load_line])
    gone = "%s the %s load is gone: VPMU supplies the system script itself" % (MARK, vbs)
    if s.has(r'CreateObject\s*\(\s*"(VPinMAME|VPMU)\.Controller"\s*\)'):
        s.lines[load_line] = gone + comment
        changes.append("drop the %s load: VPMU supplies the system script (line %d)"
                       % (vbs, load_line + 1))
    else:
        call = 'Set Controller = CreateObject("VPMU.Controller") : Controller.GameName = cGameName'
        named = s.find(rx(r"\bcGameName\s*="))
        if named is not None and named > load_line:
            # the game must be named before the controller is made
            s.lines[load_line] = gone + comment
            s.lines.insert(named + 1, call)
            changes.append("make VPMU's controller where the game is named, in place of the "
                           "%s load (line %d)" % (vbs, load_line + 1))
        else:
            s.lines[load_line] = call + comment
            changes.append("make VPMU's controller in place of the %s load (line %d)"
                           % (vbs, load_line + 1))

    before, at_end = [], []       # statements to go in front of the load call, and at the end

    controller = rx(r'GetTextFile\s*\(\s*"controller\.vbs"')
    if not any(controller.search(split_comment(ln)[0]) for ln in s.lines[:load_line]):
        before += ["On Error Resume Next",
                   'ExecuteGlobal GetTextFile("controller.vbs")',
                   'If Err Then MsgBox "You need the controller.vbs in order to run this table"',
                   "On Error Goto 0"]
        changes.append("load controller.vbs before the controller is made")

    if not s.has(r"\bB2ScGameName\s*="):
        before.append('Const B2ScGameName = "%s"' % original)
        changes.append('add B2ScGameName = "%s" so the backglass and DOF keep their name' % original)

    # The plugin makes the controller now; a script that still makes
    # PinMAME's itself (the other system scripts left it to the table) is
    # pointed at VPMU's instead. The LoadVPinMAME override the patch used
    # to install served the system script the load line brought in, and
    # goes with it.
    if system != "spike2":
        created = s.replace(rx(r'CreateObject\s*\(\s*"VPinMAME\.Controller"\s*\)'),
                            lambda c: 'CreateObject("VPMU.Controller")')
        if created:
            changes.append('CreateObject("VPinMAME.Controller") -> VPMU (%s)' % lines_of(created))
    elif s.has(r'CreateObject\s*\(\s*"VPinMAME\.Controller"'):
        warnings.append("the script creates VPinMAME.Controller itself; VPMU should make the controller")

    # The controller is the emulator, which has no B2S methods.
    b2s = s.replace(rx(r"\bController\.(B2S\w+)"), lambda c: "B2SController." + c[1])
    if b2s:
        changes.append("Controller.B2S... -> B2SController (%s)" % lines_of(b2s))
    if s.has(r"\b(SoundFXDOF|DOF)\b\s*[\(\w]") and not s.has(r"\bSub\s+DOF\b"):
        before.append('ExecuteGlobal "Sub DOF(DOFevent, State) : DOFALT DOFevent, State : End Sub"')
        changes.append("send DOF events to B2SController (DOF -> DOFALT)")

    # B2S now runs beside the controller, so the table has to stop it on exit.
    if switched:
        sub_exit = rx(r"^\s*(Private\s+|Public\s+)?Sub\s+\w+_Exit\b")
        end_sub = rx(r"\bEnd\s+Sub\b")
        stop = rx(r"(^|[^\w.])(Controller\.Stop)\b")
        inside, stopped = False, []
        for i, line in enumerate(s.lines):
            code, comment = split_comment(line)
            inside = inside or bool(sub_exit.search(code))
            if not inside:
                continue
            ends = bool(end_sub.search(code))
            if stop.search(code):
                s.lines[i] = stop.sub(r"\1\2 : vpmuStopB2S", code, count=1) + comment
                stopped.append(i + 1)
            inside = not ends
        if stopped:
            at_end += ["Sub vpmuStopB2S", "    If B2SOnALT Then B2SController.Stop", "End Sub"]
            changes.append("stop B2S on exit (%s)" % lines_of(stopped))
        else:
            warnings.append("no Controller.Stop found in the table's _Exit sub: B2S may stay running")

    if before:
        # load_line still points at the load line: no edit above moves it
        # (the moved controller line is inserted after it).
        s.lines[load_line:load_line] = [MARK + " VPMU setup"] + before

    # Cactus Canyon: bulb models would hold the remake's LED levels at 0.
    if chosen.startswith("ccr_"):
        off = s.replace(rx(r"^(\s*)((Controller)?\.SolMask\s*\(\s*1[02]\d\d\s*\)\s*=\s*\w+\s*)$"),
                        lambda c: "%s%s no bulb models: %s" % (c[1], MARK, c[2]))
        if off:
            changes.append("remove bulb models (%s)" % lines_of(off))
        if s.has(r"\.SolMask\s*\(\s*(1[02]\d\d|[a-z_]\w*)\s*\)"):
            warnings.append("the script still sets SolMask for bulb models; remove those for Cactus Canyon")

    if system == "spike2":
        off = s.replace(rx(r"^(\s*)((Const|Dim)\s+(%s)\b(\s*=\s*\d+)?\s*)$" % SPIKE2_SWITCHES),
                        lambda c: "%s%s spike2.vbs declares this: %s" % (c[1], MARK, c[2]))
        if off:
            changes.append("remove cabinet switch declarations (%s)" % lines_of(off))
        if s.has(r"^\s*(Const|Dim)\b.*\b(%s)\b" % SPIKE2_SWITCHES):
            warnings.append("the script declares cabinet switches that spike2.vbs also declares; remove them")

    guard_changed_lamps(s, changes, warnings)

    links = s.replace(rx(r"ctrl://PinMAME/"), lambda c: "ctrl://VPMU/")
    if links:
        changes.append("display links -> VPMU (%s)" % lines_of(links))

    # Lamps and coils as levels.
    if not (s.has(r"\bUseVPMModSol\s*=\s*2\b") or s.has(r"\.SolMask\s*\(\s*2\s*\)\s*=\s*2\b")):
        if modsol:
            if not s.replace(rx(r"(\bUseVPMModSol\s*=\s*)(\w+)"), lambda c: c[1] + "2"):
                s.lines.insert(s.find(rx(r"\bcGameName\s*=")) + 1, "Const UseVPMModSol = 2")
            changes.append("UseVPMModSol = 2")
            if s.has(r"\bSolModCallback\s*\("):
                warnings.append("SolModCallback values are now 0..1 instead of 0..255: check the flashers")
        else:
            warnings.append("UseVPMModSol is not 2, so lamp fades are lost. --modsol sets it, but scripts "
                            "written for 0..255 values then need checking")

    if s.has(r"\.Games\s*\("):
        warnings.append("the script uses Controller.Games(...): check it works with VPMU")

    if at_end:
        if s.lines and s.lines[-1] == "":
            s.lines.pop()
        s.lines += ["", MARK + " VPMU helpers"] + at_end + [""]

    return Patched(s.text(), chosen, changes, warnings)


def guard_changed_lamps(s, changes, warnings):
    """ChangedLamps can be Empty. An empty array makes an unchecked loop run zero times."""
    assign = rx(r"^(\s*)([a-z_]\w*)\s*=\s*(Controller)?\.ChangedLamps\s*$")
    i = 0
    while i < len(s.lines):
        code = split_comment(s.lines[i])[0]
        found = assign.search(code)
        if found:
            indent, var = found[1], found[2]
            check = rx(r"\bIs(Array|Empty)\s*\(\s*%s\s*\)" % var)
            if not any(check.search(split_comment(ln)[0]) for ln in s.lines[i + 1:i + 7]):
                s.lines.insert(i + 1, "%sIf Not IsArray(%s) Then %s = Array()" % (indent, var, var))
                changes.append("check ChangedLamps with IsArray (line %d)" % (i + 1))
                i += 1
        elif rx(r"\bThen\b.*\.ChangedLamps\b").search(code):
            warnings.append("line %d: ChangedLamps is read in a one-line If; check it with IsArray" % (i + 1))
        i += 1
