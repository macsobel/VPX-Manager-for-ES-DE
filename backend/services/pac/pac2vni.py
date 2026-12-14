#!/usr/bin/env python3
# ─────────────────────────────────────────────────────────────────────────────
# Vendored copy of pac2vni by KrakenByte — https://github.com/KrakenByteKraken/pac2vni
# GPL-3.0 (see LICENSE in this folder). Reproduced with attribution for use by
# the Pac2VNI Converter tool; called as a subprocess, otherwise unmodified.
# The PAC decryption key is supplied by the user at runtime (--key) and is
# never stored in this project.
# ─────────────────────────────────────────────────────────────────────────────
r"""pac2vni - Decrypt Pin2DMD PAC colorization files into PAL + VNI/FSQ files.

Faithful reimplementation of freezy/dmd-extensions' PAC loader
(LibDmd/Converter/Vni/VniLoader.cs):

  * header "PAC " + version byte (v1 and v2 supported)
  * chunks: int16 BE type (1 = PAL, 2 = animation), int32 BE length, data
  * PAC v2: every 32-bit word is bit-reversed (its own inverse)
  * AES-128-CBC with key = IV (as in dmdext: aes.Key = aes.IV = vni.key)
  * chunk payload is gzip-compressed after decryption
  * animation chunk: "VPIN" header -> VNI ; otherwise FSQ when the palette
    is v1 or the chunk starts with "FSQ " (same rule as dmdext LoadPacFsq)

The extracted bytes are exactly what dmdext feeds to its PAL/VNI parsers,
i.e. identical to standalone .pal / .vni / .fsq files.

Usage:
    python3 pac2vni.py mygame.pac                  # key from pac2vni.ini
    python3 pac2vni.py mygame.pac --key ***        # or env VNI_KEY
    python3 pac2vni.py mygame.pac -o salida
    python3 pac2vni.py "D:\Pinball Virtual\VPinMAME\altcolor"   # batch mode
    python3 pac2vni.py mygame.pac --lang en          # english output
    python3 pac2vni.py --selftest

On Windows you can also use pac2vni.bat (same folder): it finds a usable
Python 3.8+ (py -3 / python / python3, skipping the Microsoft Store stub)
and, if none is found, shows install instructions instead of failing.

Batch mode: when the argument is a directory, it is scanned recursively for
*.pac files (any 'pac-bak' folder is skipped). Each folder holding exactly
one PAC is converted in place (pin2dmd.pal / pin2dmd.vni) and the original
PAC is moved into a 'pac-bak' subfolder, so running the tool twice is safe.
Folders with 2 or more PACs are skipped entirely and reported as anomalies
in the final summary; conversion errors are recorded and the scan continues.

Key resolution order: --key flag, then VNI_KEY environment variable, then a
config file (same idea as dmdext's DmdDevice.ini). The config file is looked
for at pac2vni.ini next to this script, then pac2vni.ini in the current
folder (or an explicit path with --config). Format:

    vni.key = *** hex chars>
    lang = es                ; output language: es, en or auto (default: es)

Keep the config file private: it stores the key in plain text, so never
commit or share it.

Output language: set 'lang' in the config file or use --lang (es/en/auto).
'auto' tries the system locale; anything unrecognized falls back to Spanish.
The flag --lang overrides the config file.

Output names default to pin2dmd.pal / pin2dmd.vni (the Pin2DMD spec names
that VPX's VNI plugin expects); override with --name if ever needed.

Decryption keys are distributed by the community; see the README for sources.
No third-party dependencies: pure Python 3.8+.
"""

import argparse
import configparser
import os
import re
import sys
import zlib

# --------------------------------------------------------------------------
# Output language (i18n): Spanish / English, selectable via --lang or the
# 'lang' key in the config file. Default: Spanish.
# --------------------------------------------------------------------------

STRINGS = {
    # parse warnings
    "warn_multiple_pal": {
        "es": "aviso: varios chunks PAL, se conserva el último",
        "en": "warning: multiple PAL chunks, keeping the last one"},
    "warn_multiple_anim": {
        "es": "aviso: varios chunks de animación, se conserva el último",
        "en": "warning: multiple animation chunks, keeping the last one"},
    "warn_unknown_chunk": {
        "es": "aviso: tipo de chunk desconocido {ctype}, se omite",
        "en": "warning: unknown chunk type {ctype}, skipped"},
    "err_gunzip": {
        "es": "el chunk no es gzip válido tras descifrar - ¿vni.key incorrecta?",
        "en": "chunk is not valid gzip after decryption - wrong vni.key?"},
    "err_pac_header": {
        "es": "no es un PAC válido (falta la cabecera 'PAC ')",
        "en": "not a valid PAC file (missing 'PAC ' header)"},
    "err_pac_version": {
        "es": "no se admite PAC v{version} (máximo v2)",
        "en": "PAC v{version} is not supported (max v2)"},
    "err_trunc_header": {
        "es": "cabecera de chunk PAC truncada",
        "en": "truncated PAC chunk header"},
    "err_trunc_data": {
        "es": "datos de chunk PAC truncados",
        "en": "truncated PAC chunk data"},
    "err_v2_len": {
        "es": "la longitud del chunk cifrado PAC v2 debe ser múltiplo de 4",
        "en": "PAC v2 encrypted chunk length must be a multiple of 4"},
    "err_no_chunks": {
        "es": "el PAC no contiene chunks utilizables",
        "en": "PAC contains no usable chunks"},
    "err_cbc_len": {
        "es": "la longitud de entrada CBC debe ser múltiplo de 16 bytes",
        "en": "CBC input length must be a multiple of 16 bytes"},
    # batch mode
    "err_not_dir": {
        "es": "error: no es un directorio: {path}",
        "en": "error: not a directory: {path}"},
    "summary_header": {
        "es": "==== Resumen ====",
        "en": "==== Summary ===="},
    "sum_folders": {
        "es": "Carpetas con PACs:       {n}",
        "en": "Folders with PACs:      {n}"},
    "sum_converted": {
        "es": "Convertidas y movidas:   {n}",
        "en": "Converted and moved:    {n}"},
    "sum_anomalies": {
        "es": "Anomalías (varios PACs): {n}",
        "en": "Anomalies (multi-PAC):  {n}"},
    "sum_errors": {
        "es": "Errores:                 {n}",
        "en": "Errors:                 {n}"},
    "sum_overwrites": {
        "es": "Ficheros sobrescritos:   {n}",
        "en": "Files overwritten:      {n}"},
    "line_anomaly": {
        "es": "  ANOMALÍA {folder} -> {count} PACs, sin tocar: {names}",
        "en": "  ANOMALY {folder} -> {count} PACs, untouched: {names}"},
    "line_error": {
        "es": "  ERROR {path} -> {msg}",
        "en": "  ERROR {path} -> {msg}"},
    "line_overwrite": {
        "es": "  AVISO fichero sobrescrito: {path}",
        "en": "  WARNING file overwritten: {path}"},
    "scan_started": {
        "es": "Analizando {root} (las conversiones pueden tardar unos segundos cada una)...",
        "en": "Scanning {root} (each conversion may take a few seconds)..."},
    "no_altcolor": {
        "es": "no se ha encontrado la carpeta 'altcolor'. Buscada en:\n"
              "  {paths}\n"
              "Pásala como argumento: python pac2vni.py <ruta>\\altcolor",
        "en": "the 'altcolor' folder was not found. Looked in:\n"
              "  {paths}\n"
              "Pass it as an argument: python pac2vni.py <path>\\altcolor"},
    "processing": {
        "es": "  [{n}] {path} -> {pac}",
        "en": "  [{n}] {path} -> {pac}"},
    "batch_done1": {
        "es": "Listo. Los .pal/.vni quedan junto a cada tabla y los .pac originales",
        "en": "Done. The .pal/.vni files stay next to each table and the original .pac files"},
    "batch_done2": {
        "es": "se han guardado en subcarpetas '{bak}' (puedes borrarlas si todo va bien).",
        "en": "have been saved into '{bak}' subfolders (delete them if all is well)."},
    # config / key handling
    "key_loaded": {
        "es": "clave cargada desde la configuración: {path}",
        "en": "key loaded from config: {path}"},
    "err_odd_hex": {
        "es": "error: la clave no puede tener un número impar de dígitos hex",
        "en": "error: the key cannot have an odd number of hex digits"},
    "err_bad_hex": {
        "es": "error: la clave no es hex válida",
        "en": "error: key is not valid hex"},
    "err_key_len": {
        "es": "error: vni.key debe ser de 16 bytes (32 chars hex), hay {n}",
        "en": "error: vni.key must be 16 bytes (32 hex chars), got {n}"},
    # single-file mode
    "single_ok": {
        "es": "PAC v{version} leído OK",
        "en": "PAC v{version} read OK"},
    "note_overwrite": {
        "es": "nota: sobrescribiendo fichero existente: {path}",
        "en": "note: overwriting existing file: {path}"},
    "wrote": {
        "es": "escrito: {path} ({size} bytes)",
        "en": "wrote: {path} ({size} bytes)"},
    "note_fsq": {
        "es": "nota: esto es una animación FSQ (estilo PAL v1). El plugin VNI de VPX "
              "espera PAL+VNI; si no la carga, coméntamelo y lo miramos.",
        "en": "note: this is an FSQ animation (PAL v1 style). VPX's VNI plugin "
              "expects PAL+VNI; if it does not load, tell me and we'll look closer."},
    "note_no_anim": {
        "es": "nota: el PAC no tiene chunk de animación (solo paleta)",
        "en": "note: PAC has no animation chunk (palette only)"},
    "single_done1": {
        "es": "Listo. Coloca los ficheros donde los busca el plugin VNI de VPX 10.9:",
        "en": "Done. Put the files where VPX 10.9's VNI plugin looks for them:"},
    "single_done2": {
        "es": "  <carpeta de la tabla>\\vni\\{base}.pal + {base}.vni   (nuevo esquema por tabla)",
        "en": "  <table folder>\\vni\\{base}.pal + {base}.vni   (new per-table layout)"},
    "single_done3": {
        "es": "o la carpeta configurada en 'VNI Folder' del plugin.",
        "en": "or the folder set in the plugin's 'VNI Folder' setting."},
    "single_done4": {
        "es": "Los nombres siguen la especificación Pin2DMD (pin2dmd.pal/pin2dmd.vni).",
        "en": "Names follow the Pin2DMD spec (pin2dmd.pal/pin2dmd.vni)."},
}

_LANG = "es"


def _check_python():
    """Abort with a friendly bilingual message on Python < 3.8."""
    if sys.version_info >= (3, 8):
        return
    name = ""
    try:
        import locale
        name = locale.getlocale()[0] or ""
    except Exception:
        name = ""
    if not name:
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            name = os.environ.get(var, "")
            if name:
                break
    ver = "%d.%d" % sys.version_info[:2]
    if name.lower().startswith("en"):
        print("ERROR: pac2vni needs Python 3.8 or newer (you have %s). "
              "Install a newer Python from https://www.python.org/downloads/ "
              "and tick 'Add python.exe to PATH'." % ver, file=sys.stderr)
    else:
        print("ERROR: pac2vni requiere Python 3.8 o posterior (tienes %s). "
              "Instala uno nuevo desde https://www.python.org/downloads/ "
              "y marca 'Add python.exe to PATH'." % ver, file=sys.stderr)
    sys.exit(2)


def _detect_lang():
    """Best-effort system language detection; anything not English -> Spanish."""
    name = ""
    try:
        import locale
        name = locale.getlocale()[0] or ""
    except Exception:
        name = ""
    if not name:
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            name = os.environ.get(var, "")
            if name:
                break
    return "en" if name.lower().startswith("en") else "es"


def set_lang(value=None):
    """Set the output language. Accepts 'es', 'en', 'auto' (None/'' -> auto)."""
    global _LANG
    v = (value or "").strip().lower()
    if v in ("en", "english", "ingles", "inglés"):
        _LANG = "en"
    elif v in ("es", "spa", "spanish", "espanol", "español", "castellano"):
        _LANG = "es"
    elif v in ("", "auto", "system", "sistema", "detect"):
        _LANG = _detect_lang()
    else:
        detected = _detect_lang()
        print("warning: unrecognized language '%s' -> using '%s'" % (value, detected))
        _LANG = detected
    return _LANG


def t(key, **kw):
    """Translate a message key to the active language."""
    entry = STRINGS.get(key, key)
    text = entry[_LANG] if isinstance(entry, dict) else entry
    return text.format(**kw) if kw else text


# --------------------------------------------------------------------------
# GF(2^8) arithmetic and AES S-box (generated, not hardcoded)
# --------------------------------------------------------------------------

def _gmul(x, y):
    r = 0
    while y:
        if y & 1:
            r ^= x
        hi = x & 0x80
        x = (x << 1) & 0xFF
        if hi:
            x ^= 0x1B
        y >>= 1
    return r


def _build_tables():
    # log/exp tables with generator 3
    log = [0] * 256
    exp = [0] * 512
    p = 1
    for i in range(255):
        exp[i] = p
        log[p] = i
        p = _gmul(p, 3)
    for i in range(255, 512):
        exp[i] = exp[i - 255]

    def ginv(x):
        return 0 if x == 0 else exp[255 - log[x]]

    def rotl8(v, n):
        return ((v << n) | (v >> (8 - n))) & 0xFF

    sbox = [0] * 256
    for x in range(256):
        b = ginv(x)
        sbox[x] = b ^ rotl8(b, 1) ^ rotl8(b, 2) ^ rotl8(b, 3) ^ rotl8(b, 4) ^ 0x63

    inv_sbox = [0] * 256
    for x in range(256):
        inv_sbox[sbox[x]] = x

    rcon = [0] * 11
    r = 1
    for i in range(1, 11):
        rcon[i] = r
        r = _gmul(r, 2)

    t2 = [_gmul(x, 2) for x in range(256)]
    t3 = [_gmul(x, 3) for x in range(256)]
    t9 = [_gmul(x, 9) for x in range(256)]
    t11 = [_gmul(x, 11) for x in range(256)]
    t13 = [_gmul(x, 13) for x in range(256)]
    t14 = [_gmul(x, 14) for x in range(256)]

    rbit = [int(format(i, "08b")[::-1], 2) for i in range(256)]
    return sbox, inv_sbox, rcon, t2, t3, t9, t11, t13, t14, rbit


SBOX, INV_SBOX, RCON, T2, T3, T9, T11, T13, T14, RBIT = _build_tables()

# --------------------------------------------------------------------------
# AES-128 (encrypt + decrypt, needed for round-trip self-tests)
# --------------------------------------------------------------------------

def _expand_key(key):
    assert len(key) == 16, "AES-128 key must be 16 bytes"
    w = [int.from_bytes(key[4 * i:4 * i + 4], "big") for i in range(4)]
    rcon_i = 1
    for i in range(4, 44):
        t = w[i - 1]
        if i % 4 == 0:
            t = ((t << 8) | (t >> 24)) & 0xFFFFFFFF  # RotWord
            t = (SBOX[(t >> 24) & 0xFF] << 24) | (SBOX[(t >> 16) & 0xFF] << 16) \
                | (SBOX[(t >> 8) & 0xFF] << 8) | SBOX[t & 0xFF]
            t ^= RCON[rcon_i] << 24
            rcon_i += 1
        w.append(w[i - 4] ^ t)
    return w


def _add_round_key(s, w, rnd):
    for c in range(4):
        word = w[4 * rnd + c]
        s[0 + 4 * c] ^= (word >> 24) & 0xFF
        s[1 + 4 * c] ^= (word >> 16) & 0xFF
        s[2 + 4 * c] ^= (word >> 8) & 0xFF
        s[3 + 4 * c] ^= word & 0xFF


def _encrypt_block(s, w):
    _add_round_key(s, w, 0)
    for rnd in range(1, 10):
        for i in range(16):
            s[i] = SBOX[s[i]]
        # ShiftRows
        s = bytearray([s[0], s[5], s[10], s[15],
                       s[4], s[9], s[14], s[3],
                       s[8], s[13], s[2], s[7],
                       s[12], s[1], s[6], s[11]])
        # MixColumns
        for c in range(4):
            a0, a1, a2, a3 = s[4 * c], s[4 * c + 1], s[4 * c + 2], s[4 * c + 3]
            s[4 * c] = T2[a0] ^ T3[a1] ^ a2 ^ a3
            s[4 * c + 1] = a0 ^ T2[a1] ^ T3[a2] ^ a3
            s[4 * c + 2] = a0 ^ a1 ^ T2[a2] ^ T3[a3]
            s[4 * c + 3] = T3[a0] ^ a1 ^ a2 ^ T2[a3]
        _add_round_key(s, w, rnd)
    for i in range(16):
        s[i] = SBOX[s[i]]
    s = bytearray([s[0], s[5], s[10], s[15],
                   s[4], s[9], s[14], s[3],
                   s[8], s[13], s[2], s[7],
                   s[12], s[1], s[6], s[11]])
    _add_round_key(s, w, 10)
    return s


def _decrypt_block(s, w):
    _add_round_key(s, w, 10)
    for rnd in range(9, 0, -1):
        # InvShiftRows
        s = bytearray([s[0], s[13], s[10], s[7],
                       s[4], s[1], s[14], s[11],
                       s[8], s[5], s[2], s[15],
                       s[12], s[9], s[6], s[3]])
        for i in range(16):
            s[i] = INV_SBOX[s[i]]
        _add_round_key(s, w, rnd)
        # InvMixColumns
        for c in range(4):
            a0, a1, a2, a3 = s[4 * c], s[4 * c + 1], s[4 * c + 2], s[4 * c + 3]
            s[4 * c] = T14[a0] ^ T11[a1] ^ T13[a2] ^ T9[a3]
            s[4 * c + 1] = T9[a0] ^ T14[a1] ^ T11[a2] ^ T13[a3]
            s[4 * c + 2] = T13[a0] ^ T9[a1] ^ T14[a2] ^ T11[a3]
            s[4 * c + 3] = T11[a0] ^ T13[a1] ^ T9[a2] ^ T14[a3]
    # InvShiftRows
    s = bytearray([s[0], s[13], s[10], s[7],
                   s[4], s[1], s[14], s[11],
                   s[8], s[5], s[2], s[15],
                   s[12], s[9], s[6], s[3]])
    for i in range(16):
        s[i] = INV_SBOX[s[i]]
    _add_round_key(s, w, 0)
    return s


def _xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def cbc_decrypt(data, key, iv):
    if len(data) % 16 != 0:
        raise ValueError(t("err_cbc_len"))
    w = _expand_key(key)
    out = bytearray()
    cprev = iv
    for i in range(0, len(data), 16):
        block = _decrypt_block(bytearray(data[i:i + 16]), w)
        out += _xor(block, cprev)
        cprev = data[i:i + 16]
    return bytes(out)


def cbc_encrypt(data, key, iv):
    """Only used by the self-test packer (inverse of cbc_decrypt)."""
    if len(data) % 16 != 0:
        raise ValueError(t("err_cbc_len"))
    w = _expand_key(key)
    out = bytearray()
    pprev = iv
    for i in range(0, len(data), 16):
        x = _encrypt_block(bytearray(_xor(data[i:i + 16], pprev)), w)
        out += x
        pprev = x
    return bytes(out)


# --------------------------------------------------------------------------
# PAC parsing (mirrors VniLoader.cs)
# --------------------------------------------------------------------------

def _pac_v2_decode(data):
    """PAC v2 reverses all 32 bits in every four-byte word (self-inverse)."""
    if len(data) % 4 != 0:
        raise ValueError(t("err_v2_len"))
    out = bytearray(len(data))
    for i in range(0, len(data), 4):
        out[i] = RBIT[data[i + 3]]
        out[i + 1] = RBIT[data[i + 2]]
        out[i + 2] = RBIT[data[i + 1]]
        out[i + 3] = RBIT[data[i]]
    return bytes(out)


def _gunzip(data):
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        return d.decompress(data) + d.flush()
    except zlib.error as e:
        raise ValueError(t("err_gunzip")) from e


def parse_pac(data, key):
    """Returns (version, pal_bytes_or_None, anim_bytes_or_None)."""
    if data[:4] != b"PAC ":
        raise ValueError(t("err_pac_header"))
    version = data[4]
    if version > 2:
        raise ValueError(t("err_pac_version", version=version))
    pos = 5
    pal = None
    anim = None
    while pos < len(data):
        if pos + 6 > len(data):
            raise ValueError(t("err_trunc_header"))
        ctype = int.from_bytes(data[pos:pos + 2], "big")
        clen = int.from_bytes(data[pos + 2:pos + 6], "big")
        pos += 6
        if pos + clen > len(data):
            raise ValueError(t("err_trunc_data"))
        cdata = data[pos:pos + clen]
        pos += clen
        if version == 2:
            cdata = _pac_v2_decode(cdata)
        plain = _gunzip(cbc_decrypt(cdata, key, key))
        if ctype == 1:  # Pal
            if pal is not None:
                print(t("warn_multiple_pal"))
            pal = plain
        elif ctype == 2:  # Vni/FSQ
            if anim is not None:
                print(t("warn_multiple_anim"))
            anim = plain
        else:
            print(t("warn_unknown_chunk", ctype=ctype))
    return version, pal, anim


def default_base_name(filename):
    # Pin2DMD spec: the VNI plugin looks for fixed names pin2dmd.pal/pin2dmd.vni
    return "pin2dmd"


BAK_DIRNAME = "pac-bak"


def _convert_pac(data, key, folder, base="pin2dmd"):
    """Parse PAC bytes and write pal + vni (or fsq) into folder.

    Returns (version, [(path, existed_before), ...]).
    Raises ValueError if the PAC is unusable or the key is wrong.
    """
    version, pal, anim = parse_pac(data, key)
    if pal is None and anim is None:
        raise ValueError(t("err_no_chunks"))
    pal_ver = pal[0] if pal else None
    written = []
    if pal is not None:
        path = os.path.join(folder, base + ".pal")
        existed = os.path.exists(path)
        with open(path, "wb") as f:
            f.write(pal)
        written.append((path, existed))
    if anim is not None:
        # same rule as dmdext LoadPacFsq: FSQ only when a palette exists and
        # the chunk says "FSQ " or the palette is v1
        if pal is not None and (anim.startswith(b"FSQ ") or pal_ver == 1):
            ext = "fsq"
        else:
            ext = "vni"
        path = os.path.join(folder, base + "." + ext)
        existed = os.path.exists(path)
        with open(path, "wb") as f:
            f.write(anim)
        written.append((path, existed))
    return version, written


def _move_to_backup(folder, pac_name):
    """Move the original PAC into <folder>/pac-bak, creating it if needed."""
    bak = os.path.join(folder, BAK_DIRNAME)
    os.makedirs(bak, exist_ok=True)
    dest = os.path.join(bak, pac_name)
    if os.path.exists(dest):
        os.remove(dest)  # same-name backup already there: replace the old one
    os.replace(os.path.join(folder, pac_name), dest)
    return dest


def batch_mode(root, key, lang=None):
    """Convert every .pac found under root (recursively), folder by folder.

    Rules:
      * folders named 'pac-bak' are never scanned (they hold backups);
      * a folder with exactly one .pac -> convert in place + move the .pac
        into a 'pac-bak' subfolder of that same folder;
      * a folder with 2+ .pac -> skip it entirely and report it as an
        anomaly (VPinMAME would not work well there anyway);
      * errors are recorded and the scan continues.

    Returns a stats dict (also used by the self-tests).
    """
    if lang:
        set_lang(lang)
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        sys.exit(t("err_not_dir", path=root))

    converted = []    # (folder, version)
    anomalies = []    # (folder, [pac names])
    errors = []       # (pac path, message)
    overwrites = []   # output files that already existed
    moved = 0
    scanned = 0

    print(t("scan_started", root=root), flush=True)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() != BAK_DIRNAME)
        pacs = sorted(f for f in filenames if f.lower().endswith(".pac"))
        if not pacs:
            continue
        scanned += 1
        if len(pacs) > 1:
            anomalies.append((os.path.abspath(dirpath), pacs))
            continue
        pac_path = os.path.join(dirpath, pacs[0])
        print(t("processing", n=scanned, path=os.path.abspath(dirpath), pac=pacs[0]),
              flush=True)
        try:
            with open(pac_path, "rb") as f:
                data = f.read()
            version, written = _convert_pac(data, key, dirpath)
            converted.append((os.path.abspath(dirpath), version))
            for path, existed in written:
                if existed:
                    overwrites.append(path)
            _move_to_backup(dirpath, pacs[0])
            moved += 1
        except Exception as e:
            errors.append((pac_path, str(e)))

    print("\n" + t("summary_header"))
    print(t("sum_folders", n=scanned))
    print(t("sum_converted", n=moved))
    print(t("sum_anomalies", n=len(anomalies)))
    print(t("sum_errors", n=len(errors)))
    print(t("sum_overwrites", n=len(overwrites)))
    for folder, pacs in anomalies:
        print(t("line_anomaly", folder=folder, count=len(pacs), names=", ".join(pacs)))
    for path, msg in errors:
        print(t("line_error", path=path, msg=msg))
    for path in overwrites:
        print(t("line_overwrite", path=path))
    if moved:
        print("\n" + t("batch_done1"))
        print(t("batch_done2", bak=BAK_DIRNAME))
    return {
        "scanned": scanned,
        "converted": len(converted),
        "moved": moved,
        "anomalies": anomalies,
        "errors": errors,
        "overwrites": overwrites,
    }


# --------------------------------------------------------------------------
# Config file (DmdDevice.ini-style: a plain 'vni.key = <hex>' line)
# --------------------------------------------------------------------------

def find_config(explicit=None):
    """Return the path of the config file to use, or None."""
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    candidates = (
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "pac2vni.ini"),
        os.path.join(os.getcwd(), "pac2vni.ini"),
    )
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _parse_config(path):
    """Parse a DmdDevice.ini-style config file into a ConfigParser."""
    cp = configparser.ConfigParser(interpolation=None)
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    if not text.lstrip().startswith("["):
        text = "[vni]\n" + text  # allow a flat file without a section header
    cp.read_string(text)
    return cp


def read_key_from_config(path):
    """Read vni.key (or key) from a DmdDevice.ini-style config. Returns str|None."""
    cp = _parse_config(path)
    for section in cp.sections():
        for opt in ("vni.key", "key"):
            if cp.has_option(section, opt):
                value = cp.get(section, opt).strip()
                if value:
                    return value
    return None


def read_lang_from_config(path):
    """Read lang/language/idioma from the config file. Returns str|None."""
    cp = _parse_config(path)
    for section in cp.sections():
        for opt in ("lang", "language", "idioma"):
            if cp.has_option(section, opt):
                value = cp.get(section, opt).strip()
                if value:
                    return value
    return None


def main():
    _check_python()
    ap = argparse.ArgumentParser(
        description="Decrypt a Pin2DMD PAC colorization into .pal + .vni/.fsq files.")
    ap.add_argument("pac", nargs="?",
                    help="path to the .pac file or to a folder tree; when omitted, "
                         "the 'altcolor' folder next to this script (or in the current "
                         "directory) is used automatically")
    ap.add_argument("--key", help="vni.key in hex (32 chars); overrides VNI_KEY and the config file")
    ap.add_argument("--config", help="path to a config file holding 'vni.key = <hex>' "
                                     "(default: pac2vni.ini next to this script)")
    ap.add_argument("-o", "--outdir", help="output directory (default: next to the PAC)")
    ap.add_argument("--name", help="base name for the outputs (default: pin2dmd, per Pin2DMD spec)")
    ap.add_argument("--lang", help="output language: es, en or auto (default: es; "
                                   "can also be set via 'lang' in the config file)")
    ap.add_argument("--selftest", action="store_true", help="run built-in tests and exit")
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    if not args.pac:
        # No argument: look for 'altcolor' next to the script, then in the cwd.
        script_dir = os.path.dirname(os.path.abspath(__file__))
        candidates = [os.path.join(script_dir, "altcolor"),
                      os.path.join(os.getcwd(), "altcolor")]
        found = next((p for p in candidates if os.path.isdir(p)), None)
        if not found:
            ap.error(t("no_altcolor", paths="\n  ".join(candidates)))
        args.pac = found

    cfg_key = None
    cfg_lang = None
    cfg_path = find_config(args.config)
    if args.config and not cfg_path:
        ap.error("config file not found: %s" % args.config)
    if cfg_path:
        try:
            cfg_key = read_key_from_config(cfg_path)
            cfg_lang = read_lang_from_config(cfg_path)
        except (OSError, configparser.Error) as e:
            sys.exit("error: could not read config %s: %s" % (cfg_path, e))
    set_lang(args.lang or cfg_lang or "es")
    if cfg_key:
        print(t("key_loaded", path=cfg_path))

    key_hex = (args.key or os.environ.get("VNI_KEY") or cfg_key or "").strip()
    if not key_hex:
        ap.error("no key: pass --key <hex>, set env VNI_KEY, or put "
                 "'vni.key = <hex>' in pac2vni.ini (next to the script)")
    if len(key_hex) % 2 != 0:
        sys.exit(t("err_odd_hex"))
    try:
        key = bytes.fromhex(key_hex)
    except ValueError:
        sys.exit(t("err_bad_hex"))
    if len(key) != 16:
        sys.exit(t("err_key_len", n=len(key)))

    if os.path.isdir(args.pac):
        batch_mode(args.pac, key)
        return 0

    with open(args.pac, "rb") as f:
        data = f.read()

    folder = os.path.abspath(args.outdir) if args.outdir \
        else os.path.dirname(os.path.abspath(args.pac))
    os.makedirs(folder, exist_ok=True)
    base = args.name or default_base_name(args.pac)

    try:
        version, written = _convert_pac(data, key, folder, base)
    except ValueError as e:
        sys.exit("error: %s" % e)
    print(t("single_ok", version=version))
    for path, existed in written:
        if existed:
            print(t("note_overwrite", path=path))
        print(t("wrote", path=path, size=os.path.getsize(path)))
        if path.lower().endswith(".fsq"):
            print(t("note_fsq"))
    if not any(p.lower().endswith((".vni", ".fsq")) for p, _ in written):
        print(t("note_no_anim"))

    print("\n" + t("single_done1"))
    print(t("single_done2", base=base))
    print(t("single_done3"))
    print(t("single_done4"))
    return 0


# --------------------------------------------------------------------------
# Self-tests
# --------------------------------------------------------------------------

def _make_test_pac(version, key, pal, anim):
    """Build a synthetic (encrypted) PAC for testing: gzip + AES-CBC + v2 shuffle."""
    chunks = b""
    for ctype, raw in ((1, pal), (2, anim)):
        # gzip format container
        co = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
        comp = co.compress(raw) + co.flush()
        if len(comp) % 16:
            comp += b"\x00" * (16 - len(comp) % 16)  # zero padding
        enc = cbc_encrypt(comp, key, key)
        if version == 2:
            enc = _pac_v2_decode(enc)  # self-inverse
        chunks += ctype.to_bytes(2, "big") + len(enc).to_bytes(4, "big") + enc
    return b"PAC " + bytes([version]) + chunks


def selftest():
    import random

    ok = True

    def check(name, cond):
        nonlocal ok
        print(("PASS" if cond else "FAIL") + "  " + name)
        ok = ok and cond

    # 1. S-box sanity (known AES values)
    check("sbox[0x00] == 0x63", SBOX[0x00] == 0x63)
    check("sbox[0x53] == 0xed", SBOX[0x53] == 0xed)
    check("inv_sbox inverts sbox", all(INV_SBOX[SBOX[x]] == x for x in range(256)))

    # 2. AES-128 ECB vector (verified against OpenSSL enc -aes-128-ecb)
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    ct = bytes.fromhex("3925841d02dc09fbdc118597196a0b32")
    pt_expected = bytes.fromhex("3243f6a8885a308d313198a2e0370734")
    w = _expand_key(key)
    check("AES-128-ECB block (OpenSSL-verified)", bytes(_decrypt_block(bytearray(ct), w)) == pt_expected)

    # 3. SP 800-38A F.2.1 CBC-AES128 vector (first block)
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    ct_cbc = bytes.fromhex("7649abac8119b246cee98e9b12e9197d")
    pt_cbc = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a")
    check("SP800-38A AES-128-CBC block", cbc_decrypt(ct_cbc, key, iv) == pt_cbc)

    # 4. Round-trip: pack a synthetic PAC (v1 and v2) and parse it back
    rng = random.Random(42)
    test_key = bytes.fromhex("00112233445566778899aabbccddeeff")  # dummy test key
    fake_pal = bytes([2]) + bytes(rng.randrange(256) for _ in range(300))
    fake_vni = b"VPIN" + bytes(rng.randrange(256) for _ in range(500))

    def pack(version):
        return _make_test_pac(version, test_key, fake_pal, fake_vni)

    for version in (1, 2):
        pac = pack(version)
        v, pal, anim = parse_pac(pac, test_key)
        check("round-trip PAC v%d version" % version, v == version)
        check("round-trip PAC v%d PAL" % version, pal == fake_pal)
        check("round-trip PAC v%d VNI" % version, anim == fake_vni)

    # 5. wrong key must fail loudly, not silently
    try:
        parse_pac(pack(1), bytes(16))
        check("wrong key raises", False)
    except (ValueError, zlib.error):
        check("wrong key raises", True)

    # 6. config file parsing (DmdDevice.ini style)
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "cfg.ini")
        with open(p, "w") as f:
            f.write("# comment line\nvni.key = abcdef0123456789abcdef0123456789\n")
        check("config: vni.key parsed", read_key_from_config(p) == "abcdef0123456789abcdef0123456789")
        p2 = os.path.join(td, "flat.cfg")
        with open(p2, "w") as f:
            f.write("vni.key = 00112233445566778899aabbccddeeff\n")
        check("config: flat file without section", read_key_from_config(p2) == "00112233445566778899aabbccddeeff")
        p3 = os.path.join(td, "other.cfg")
        with open(p3, "w") as f:
            f.write("[VNI]\nkey = ffffffffffffffffffffffffffffffff\n")
        check("config: [VNI] key= form", read_key_from_config(p3) == "ffffffffffffffffffffffffffffffff")
        p4 = os.path.join(td, "empty.cfg")
        with open(p4, "w") as f:
            f.write("[vni]\nnothing = 1\n")
        check("config: missing key returns None", read_key_from_config(p4) is None)
        p5 = os.path.join(td, "lang.cfg")
        with open(p5, "w") as f:
            f.write("[vni]\nvni.key = abcdef0123456789abcdef0123456789\nlang = en\n")
        check("config: lang parsed", read_lang_from_config(p5) == "en")
        check("config: missing lang returns None", read_lang_from_config(p4) is None)

    # 7. batch mode over a synthetic folder tree
    with tempfile.TemporaryDirectory() as td:
        good = _make_test_pac(2, test_key, fake_pal, fake_vni)

        def w(path, blob):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(blob)

        w(os.path.join(td, "Juego1", "one.pac"), good)
        w(os.path.join(td, "Juego2", "two.pac"), good)
        w(os.path.join(td, "Juego2", "three.pac"), good)
        # backup folder: must be skipped entirely
        w(os.path.join(td, "Juego3", BAK_DIRNAME, "old.pac"), good)
        # corrupt pac: recorded as error, left in place
        w(os.path.join(td, "Juego4", "bad.pac"), b"not a pac at all")

        stats = batch_mode(td, test_key)
        check("batch: 3 folders scanned", stats["scanned"] == 3)
        check("batch: 1 converted", stats["converted"] == 1)
        check("batch: 1 moved", stats["moved"] == 1)
        check("batch: 1 anomaly", len(stats["anomalies"]) == 1)
        check("batch: 1 error", len(stats["errors"]) == 1)
        check("batch: Juego1 outputs",
              os.path.isfile(os.path.join(td, "Juego1", "pin2dmd.pal"))
              and os.path.isfile(os.path.join(td, "Juego1", "pin2dmd.vni")))
        check("batch: Juego1 pac moved to pac-bak",
              os.path.isfile(os.path.join(td, "Juego1", BAK_DIRNAME, "one.pac")))
        check("batch: Juego2 untouched (anomaly)",
              not os.path.exists(os.path.join(td, "Juego2", "pin2dmd.pal"))
              and os.path.isfile(os.path.join(td, "Juego2", "two.pac")))
        check("batch: pac-bak folder skipped",
              os.path.isfile(os.path.join(td, "Juego3", BAK_DIRNAME, "old.pac"))
              and not os.path.exists(os.path.join(td, "Juego3", "pin2dmd.pal")))
        check("batch: error file left in place",
              os.path.isfile(os.path.join(td, "Juego4", "bad.pac")))

        # running twice must be a no-op (pacs already moved to pac-bak)
        stats2 = batch_mode(td, test_key)
        check("batch: second run is a no-op",
              stats2["converted"] == 0 and stats2["moved"] == 0)

        # batch summary in english
        import contextlib
        import io
        w(os.path.join(td, "Juego5", "five.pac"), good)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            batch_mode(td, test_key, lang="en")
        out = buf.getvalue()
        check("batch: english summary",
              "==== Summary ====" in out and "Converted and moved:    1" in out)

    # 8. language handling
    set_lang("es")
    check("lang: default strings in spanish", t("summary_header") == "==== Resumen ====")
    check("lang: set_lang('EN')", set_lang("EN") == "en")
    check("lang: english strings", t("summary_header") == "==== Summary ====")
    check("lang: set_lang('español')", set_lang("español") == "es")
    check("lang: set_lang('auto')", set_lang("auto") in ("es", "en"))
    check("lang: set_lang(None) -> auto", set_lang(None) in ("es", "en"))
    set_lang("es")
    check("lang: back to spanish", t("summary_header") == "==== Resumen ====")

    print("\n" + ("ALL TESTS PASSED" if ok else "TESTS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
