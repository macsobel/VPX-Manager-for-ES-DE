"""Build recipes for the non-Stern VPMU families.

The sets database (sets_db.py) carries each set's ROM lists (names,
sizes, CRC-32s) and per-set metadata. What it does not carry is how a
set is taken out of its input: which file inside a Chicago Gaming card
image is the machine's eMMC image, which folder of it holds the data
files, which members of a Pedretti .code package land where, and the
maker files a P-ROC game's Python is assembled from. Those recipes
live here, transcribed from VPMU's rombuild sources (sets.cpp and
sets_data.cpp in src/vpmu-app/rombuild of VPMUnleashed/vpmu, BSD-3-Clause;
see the attribution in sets_db.py). Values are data, not code: the
builders in family_builder.py interpret them, and tests may substitute
smaller tables of the same shape.

No em dashes are used in this file, per the project's copy rules.
"""

# ── Chicago Gaming ─────────────────────────────────────────────────
#
# One build attempt: a group of code versions that share one card
# layout (Pulp Fiction's two codes), or a single code whose layout is
# its own (Cactus Canyon's two codes differ, so each is an attempt of
# its own and the builder tries them in order). Fields:
#   sets        set names this attempt can produce, in try order
#   emmc        where the machine's eMMC image sits: a plain file name
#               is looked for in the root of each of the card's
#               partitions; a path starting with "/" is resolved in
#               each partition's file system
#   program     the machine program's path inside the eMMC root file
#               system; the file system holding it is the machine's
#   data_dir    folder whose files join the set (see data_suffix,
#               recursive, skip, skip_suffix)
#   data_suffix only files with this suffix are taken ("" = all)
#   data_what   what the data files are called in messages
#   recursive   take subfolders of data_dir too
#   skip        file names never taken (case-insensitive)
#   skip_suffix file name suffixes never taken (case-insensitive)
#   more_data   more folders taken whole, with the same skip rules
CGC_ATTEMPTS = [
    {
        "sets": ["pulpf_102", "pulpf_104"],
        "emmc": "emmc.img",
        "program": "/home/ubuntu/pin/pin",
        "data_dir": "/home/ubuntu/pin/data",
        "data_suffix": ".bnk",
        "data_what": "sound banks",
        "recursive": False,
        "skip": [],
        "skip_suffix": [],
        "more_data": [],
    },
    {
        "sets": ["ccr_115"],
        "emmc": "emmc.img",
        "program": "/home/debian/pin/pin",
        "data_dir": "/home/debian/pin/ccdata",
        "data_suffix": "",
        "data_what": "data files",
        "recursive": True,
        "skip": ["desktop.ini"],
        "skip_suffix": [],
        "more_data": [],
    },
    {
        "sets": ["ccr_117"],
        "emmc": "/opt/pinstall/emmc.img",
        "program": "/opt/pin/pin",
        "data_dir": "/opt/pin/ccdata",
        "data_suffix": "",
        "data_what": "data files",
        "recursive": True,
        "skip": ["desktop.ini"],
        "skip_suffix": [],
        "more_data": [],
    },
    {
        "sets": ["mmr_300", "afmr_100", "mbr_103"],
        "emmc": "emmc.img",
        "program": "/home/debian/emumm/emumm",
        "data_dir": "/home/debian/emumm",
        "data_suffix": "",
        "data_what": "game files",
        "recursive": True,
        "skip": ["desktop.ini", "xMB_G11.rom", "xxMB_G11.rom", "sam_fram.bin"],
        "skip_suffix": [".sh", ".txt", ".rom~"],
        "more_data": ["/home/data"],
    },
]

# The WPC remake attempt above serves three sets that share one card
# layout; the set produced is the one whose ROMs the image holds.
# (VPMU tries the three games one at a time against the same layout.)

# ── Pedretti kits ──────────────────────────────────────────────────
#
# Fields:
#   set           the set this kit builds (also the database key)
#   card          the kit's published SD card image name
#   packages      the published .code package names, full one first
#   package_start name prefix identifying the kit from a package name
#                 ("" for FunHouse: its packages are matched by their
#                 published names instead)
#   sounds        package members (or member folders, trailing "/")
#                 that are the game's sounds
#   firmware      the emulation board firmware member
#   classic_at    offset of the 1990 game's ROM inside the firmware's
#                 Intel HEX image; classic_size and classic_crc say
#                 what must be there for both games to play (a note
#                 only when absent, never a build failure)
#   classic       message when the classic ROM is in the firmware
#   no_classic    message when it is not
PEDRETTI_KITS = {
    "fh2_11": {
        "card": "sdcard10.zip",
        "packages": ["pinball-fh2-10.code", "pinball-fh2-1010_1.code"],
        "package_start": "",
        "sounds": ["update/Funhouse_20.pspack", "update/Funhouse_Original.pspack"],
        "firmware": "update/fast/fh_e112_f201.hex",
        "classic_at": 0x2F2C8,
        "classic_size": 0x40000,
        "classic_crc": 0xC8F90FF8,
        "classic": "The 1990 game's ROM (FunHouse L-9) is in the WPC emulation board's firmware: both games will play.",
        "no_classic": "The packages hold no WPC emulation board firmware with the 1990 game's ROM in it: the set will play Rudy's Nightmare only.",
    },
    "whirltc_070": {
        "card": "sdcard11.zip",
        "packages": ["pinball-ww-070.code"],
        "package_start": "pinball-ww",
        "sounds": ["update/audio/Whirlwind_20/", "update/Whirlwind_Original.pspack"],
        "firmware": "update/_fast/ww_e125_f215_test.hex",
        "classic_at": 0x5910C,
        "classic_size": 0x10000,
        "classic_crc": 0xBBDA0865,
        "classic": "The 1990 game's ROMs (Whirlwind L-3) are in the System 11B emulation board's firmware: both games will play.",
        "no_classic": "The package holds no System 11B emulation board firmware with the 1990 game's ROMs in it: the set will play Total Chaos only.",
    },
}

# The card root file system's files the Pedretti games read, each
# required, each stored in the set under root/ at its own path, links
# followed so a library is stored under the name the game opens.
PEDRETTI_ROOT_FILES = [
    "/lib/ld-linux-armhf.so.3",
    "/lib/libatomic.so.1", "/lib/libc.so.6", "/lib/libgcc_s.so.1", "/lib/libm.so.6",
    "/usr/lib/libSDL2-2.0.so.0", "/usr/lib/libSDL2_gfx-1.0.so.0", "/usr/lib/libSDL2_image-2.0.so.0",
    "/usr/lib/libSDL2_mixer-2.0.so.0", "/usr/lib/libSDL2_ttf-2.0.so.0",
    "/usr/lib/libavcodec.so.58", "/usr/lib/libavformat.so.58", "/usr/lib/libavutil.so.56",
    "/usr/lib/libswresample.so.3", "/usr/lib/libswscale.so.5",
    "/usr/lib/libboost_atomic.so.1.79.0", "/usr/lib/libboost_chrono.so.1.79.0",
    "/usr/lib/libboost_filesystem.so.1.79.0", "/usr/lib/libboost_system.so.1.79.0",
    "/usr/lib/libboost_thread.so.1.79.0",
    "/usr/lib/libbcm_host.so", "/usr/lib/libmmal_core.so", "/usr/lib/libmmal_util.so",
    "/usr/lib/libmmal_vc_client.so", "/usr/lib/libvchiq_arm.so", "/usr/lib/libvchostif.so",
    "/usr/lib/libvcos.so", "/usr/lib/libvcsm.so",
    "/usr/lib/libbz2.so.1.0", "/usr/lib/libcrypto.so.1.1", "/usr/lib/libssl.so.1.1",
    "/usr/lib/libdrm.so.2", "/usr/lib/libfreetype.so.6", "/usr/lib/libftdi1.so.2",
    "/usr/lib/libusb-1.0.so.0", "/usr/lib/libogg.so.0", "/usr/lib/libpng16.so.16",
    "/usr/lib/libstdc++.so.6", "/usr/lib/libtheoradec.so.1", "/usr/lib/libtheoraenc.so.1",
    "/usr/lib/libvorbis.so.0", "/usr/lib/libvorbisenc.so.2", "/usr/lib/libz.so.1",
    "/opt/os.txt",
]


def pedretti_guest_of(kit, member):
    """Where a .code package member lands on the machine, or "".

    The program and its assets at /opt as the machine's run.sh
    installs them, the sounds at /mnt (the machine's USB stick), and
    the firmware at its package path; everything else is ignored.
    """
    if member.startswith("update/pinball/"):
        return "/opt/" + member[len("update/pinball/"):]
    for sound in kit["sounds"]:
        if sound.endswith("/") and member.startswith(sound):
            return "/mnt/" + member[len("update/"):]
        if not sound.endswith("/") and member == sound:
            return "/mnt/" + member[len("update/"):]
    if member == kit["firmware"]:
        return "/" + member
    return ""


# ── P-ROC Python kit parts ─────────────────────────────────────────
#
# Each part: the file's name, its maker, where it is fetched from, its
# byte size, and the SHA-256 it is accepted only at. kind says how the
# Python is taken out of it (see family_builder's kit assembly):
#   python_msi  the Windows installer (its files, minus test suites)
#   python_zip  VPMU's own Linux Python build: its folder as it is
#   wheel       a wheel: everything but its .data, in site-packages
#   sdist       a source tarball: the "take" folder or file, and its
#               "licence" file, in site-packages
#   sdl         a libsdl-org zip: its DLLs under sdl2/, its licence
#               text files under sdl2/licences/
#   sdl_wheel   pysdl2-dll's wheel: its libraries under sdl2/, named
#               by their ELF SONAME the way PySDL2 loads them
def _part(file, maker, url, size, sha256, kind, take=None, licence=None):
    part = {
        "file": file, "maker": maker, "url": url, "size": size,
        "sha256": sha256, "kind": kind,
    }
    if take is not None:
        part["take"] = take
    if licence is not None:
        part["licence"] = licence
    return part


_PYPI = "https://files.pythonhosted.org/packages/"

PYTHON27_KIT_WINDOWS = [
    _part("python-2.7.18.amd64.msi", "python.org",
          "https://www.python.org/ftp/python/2.7.18/python-2.7.18.amd64.msi",
          20598784, "b74a3afa1e0bf2a6fc566a7b70d15c9bfabba3756fb077797d16fffa27800c05",
          "python_msi"),
    _part("pygame-1.9.6-cp27-cp27m-win_amd64.whl", "PyPI",
          _PYPI + "9b/f8/98f03e7390378c3f9627bf43e84957cb7ab6621196922821398985657cef/pygame-1.9.6-cp27-cp27m-win_amd64.whl",
          4179999, "9ce22fb72298ea33dbb3a1c6c60a4a4e19d9698df6f3f5782eba4dada7b7736d", "wheel"),
    _part("Pillow-6.2.2-cp27-cp27m-win_amd64.whl", "PyPI",
          _PYPI + "5e/b6/8960697526a79bd1cb4520293078be3a10d725f23f20abbee298ebdeaabd/Pillow-6.2.2-cp27-cp27m-win_amd64.whl",
          1861441, "cbd5647097dc55e501f459dbac7f1d0402225636deeb9e0a98a8d2df649fc19d", "wheel"),
    _part("PyYAML-5.4.1-cp27-cp27m-win_amd64.whl", "PyPI",
          _PYPI + "c5/5b/b961f4add16d941585f318051dd5410a01596d98132acab8cf8e9e18e20c/PyYAML-5.4.1-cp27-cp27m-win_amd64.whl",
          204279, "4465124ef1b18d9ace298060f4eccc64b0850899ac4ac53294547536533800c8", "wheel"),
    _part("pyserial-3.4-py2.py3-none-any.whl", "PyPI",
          _PYPI + "0d/e4/2a744dd9e3be04a0c0907414e2a01a7c88bb3915cbe3c8cc06e209f59c30/pyserial-3.4-py2.py3-none-any.whl",
          193717, "e0770fadba80c31013896c7e6ef703f72e7834965954a78e71a3049488d4d7d8", "wheel"),
    _part("PySDL2-0.9.5.tar.gz", "PyPI",
          _PYPI + "1d/eb/3cc8e6037b704501736a5f7636f5acefa3416ae1b0cb9411afd3e25da10c/PySDL2-0.9.5.tar.gz",
          1054624, "500eeef667a12ab2790b9fbf25f24b2e1de3bdc9d0b07fd94112ad486149e276",
          "sdist", take="sdl2", licence="doc/copying.rst"),
    _part("pyOSC-0.3.5b-5294.tar.gz", "PyPI",
          _PYPI + "7c/e4/6abb118cf110813a7922119ed0d53e5fe51c570296785ec2a39f37606d85/pyOSC-0.3.5b-5294.tar.gz",
          33567, "53b21752e99cd5f35e266d45d560ccdf36f5c8856ba699674f9a8386cd3b5933",
          "sdist", take="OSC.py", licence="lesser.txt"),
    _part("SDL2-2.28.4-win32-x64.zip", "GitHub (libsdl-org)",
          "https://github.com/libsdl-org/SDL/releases/download/release-2.28.4/SDL2-2.28.4-win32-x64.zip",
          822803, "c247328b6e310a26188770948b9d48cc6a3b6bfe899a1e4e358baede6976984e", "sdl"),
    _part("SDL2_image-2.8.12-win32-x64.zip", "GitHub (libsdl-org)",
          "https://github.com/libsdl-org/SDL_image/releases/download/release-2.8.12/SDL2_image-2.8.12-win32-x64.zip",
          1572805, "a85aa359f0d7cf0c7e0586deee464982e4433e63fba407911dd802459f967f5f", "sdl"),
    _part("SDL2_ttf-2.20.1-win32-x64.zip", "GitHub (libsdl-org)",
          "https://github.com/libsdl-org/SDL_ttf/releases/download/release-2.20.1/SDL2_ttf-2.20.1-win32-x64.zip",
          775202, "b6044accbbbe12cb42cd5dfd81d37707cbbaacaeb8b262e9eca53021d2f6112c", "sdl"),
]

# Linux: VPMU's own build of Python 2.7.18 (python.org publishes none
# for Linux), the same packages' Linux files, and SDL2 from
# pysdl2-dll. pyserial, PySDL2 and pyOSC are the same files as the
# Windows kit's, so those entries are shared.
PYTHON27_KIT_LINUX = [
    _part("vpmu-python-2.7.18-linux-x86_64.zip", "VPMU",
          "https://github.com/VPMUnleashed/vpmu/releases/download/python-2.7.18-linux-1/vpmu-python-2.7.18-linux-x86_64.zip",
          5720592, "647a0e43165beebd522de190d73d7e2a2262c543b2e42503075f381a6d14e4cb",
          "python_zip"),
    _part("pygame-1.9.6-cp27-cp27mu-manylinux1_x86_64.whl", "PyPI",
          _PYPI + "d6/07/115e632437dc28cc624e92da6e1c69e7b3232cfe2f3d7e0aa3c8353cdf18/pygame-1.9.6-cp27-cp27mu-manylinux1_x86_64.whl",
          11327616, "0480fe82cd41a43e3eea497fa2c059c72ac54cb5d003d5aa2ed06a04541c384e", "wheel"),
    _part("Pillow-6.2.2-cp27-cp27mu-manylinux1_x86_64.whl", "PyPI",
          _PYPI + "12/ad/61f8dfba88c4e56196bf6d056cdbba64dc9c5dfdfbc97d02e6472feed913/Pillow-6.2.2-cp27-cp27mu-manylinux1_x86_64.whl",
          2094490, "e3a797a079ce289e59dbd7eac9ca3bf682d52687f718686857281475b7ca8e6a", "wheel"),
    _part("PyYAML-5.4.1-cp27-cp27mu-manylinux1_x86_64.whl", "PyPI",
          _PYPI + "ba/d4/3cf562876e0cda0405e65d351b835077ab13990e5b92912ef2bf1a2280e0/PyYAML-5.4.1-cp27-cp27mu-manylinux1_x86_64.whl",
          574693, "bb4191dfc9306777bc594117aee052446b3fa88737cd13b7188d0e7aa8162185", "wheel"),
    PYTHON27_KIT_WINDOWS[4],  # pyserial: the same file
    PYTHON27_KIT_WINDOWS[5],  # PySDL2: the same file
    PYTHON27_KIT_WINDOWS[6],  # pyOSC: the same file
    _part("pysdl2_dll-2.28.4-py2.py3-none-manylinux2014_x86_64.whl", "PyPI",
          _PYPI + "8e/19/c7bd736204ed2b08f0e3fc993d1d83d84a77bf69c740314498cf9a03e700/pysdl2_dll-2.28.4-py2.py3-none-manylinux2014_x86_64.whl",
          3202509, "d77f13a0f411abb3abd6d49f8b41c1373f72b86b1973236023dc37d563c2d0db",
          "sdl_wheel"),
]

# What American Pinball's games import besides the kit: SDL2_mixer,
# under sdl2 (their procgame's sound plays the game's sounds through
# PySDL2's sdlmixer). Windows only in VPMU's tables.
AP_PYTHON27_MORE = [
    _part("SDL2_mixer-2.6.2-win32-x64.zip", "GitHub (libsdl-org)",
          "https://github.com/libsdl-org/SDL_mixer/releases/download/release-2.6.2/SDL2_mixer-2.6.2-win32-x64.zip",
          538761, "20dbb4f2fcff1887acd7a20a92e6425dd78e23465f6fdfe5bd3aa9e194d78cba", "sdl"),
]

# What Dutch Pinball's games import besides the kit: numpy 1.16.6
# (Windows wheel in VPMU's dp_python27_more table).
DP_PYTHON27_MORE = [
    _part("numpy-1.16.6-cp27-cp27m-win_amd64.whl", "PyPI",
          _PYPI + "14/ef/9f2eeb4ff0c733ad9149f17266e388c308e171fdb8c2415dbb472e2bbc0f/numpy-1.16.6-cp27-cp27m-win_amd64.whl",
          11864111, "7a5a1f49a643aa1ab3e0579da0a48b8a48ea4369eb63c5065459d0a37f430237", "wheel"),
]

# Extra kit parts by C++ span name and by maker. Spooky's games take
# the plain kit; American Pinball's take AP_PYTHON27_MORE; Dutch
# Pinball's take DP_PYTHON27_MORE (Windows only in VPMU's tables).
PROC_MORE_KITS = {
    "ap_python27_more": AP_PYTHON27_MORE,
    "dp_python27_more": DP_PYTHON27_MORE,
}
PROC_MORE_KIT_BY_MAKER = {
    "American Pinball": AP_PYTHON27_MORE,
    "Dutch Pinball": DP_PYTHON27_MORE,
}
PROC_KIT_MAKERS = set(PROC_MORE_KIT_BY_MAKER)


def python_kit_for(set_entry, platform):
    """The kit part rows a P-ROC set's Python is made from.

    ``platform`` is "windows", "linux" or "macos". macOS has no kit
    (VPMU builds no Python for it), so this returns []. The caller
    decides whether the kit gates the build; see family_builder.
    """
    if platform == "windows":
        parts = list(PYTHON27_KIT_WINDOWS)
        more_name = set_entry.get("more_kit")
        if more_name and more_name in PROC_MORE_KITS:
            parts += PROC_MORE_KITS[more_name]
        elif set_entry.get("maker") in PROC_MORE_KIT_BY_MAKER:
            parts += PROC_MORE_KIT_BY_MAKER[set_entry["maker"]]
        return parts
    if platform == "linux":
        return list(PYTHON27_KIT_LINUX)
    return []


# ── Unity player ───────────────────────────────────────────────────
#
# Unity's own Windows editor installer for a game's Unity version;
# VPMU reads only the byte ranges it needs out of it over HTTPS and
# takes the non-development Mono Windows player plus the base class
# library files whose names match the game's own. The Manager does
# not fetch this part (the extraction is VPMU's Windows host
# machinery); the URL is recorded so a parts report can name the
# source, and the part gates a build on no platform the Manager runs
# on. See family_builder's parts notes.
UNITY_INSTALLER_URL = (
    "https://download.unity3d.com/download_unity/{changeset}"
    "/Windows64EditorInstaller/UnitySetup64-{version}.exe"
)
