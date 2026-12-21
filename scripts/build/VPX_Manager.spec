# -*- mode: python ; coding: utf-8 -*-
import sys

block_cipher = None

import os
import platform

# Helper to read VERSION without importing the whole module
def get_version():
    v_file = os.path.join('backend', 'core', 'version.txt')
    if os.path.exists(v_file):
        with open(v_file, 'r') as f:
            return f.read().strip()
    
    cfg_file = os.path.join('backend', 'core', 'config.py')
    if os.path.exists(cfg_file):
        with open(cfg_file, 'r') as f:
            for line in f:
                if 'VERSION = ' in line:
                    val = line.split('=')[1].strip().replace('"', '').replace("'", "")
                    if '(' not in val:
                        return val
    return "Dev Build"

VERSION = get_version()

# SPARKLE: production EdDSA public key for Sparkle update verification.
# The matching private key lives ONLY in the GitHub Actions secret
# SPARKLE_ED_PRIVATE_KEY (and the maintainer's password-manager backup).
# Never commit a private key.
SPARKLE_PUBLIC_ED_KEY = "mEWgGQJxoVS/6kmTKRdUgh3BTd6/HFlGeMZ/y6VHo5I="
SPARKLE_VERSION = "2.11.0"


def sparkle_feed_url():
    arch = platform.machine().strip().lower()
    if arch in ("arm64", "aarch64"):
        return "https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE/main/appcast/appcast-arm64.xml"
    if arch == "x86_64":
        return "https://raw.githubusercontent.com/macsobel/VPX-Manager-for-ES-DE/main/appcast/appcast-x86_64.xml"
    return None

# Define absolute path to project root relative to this spec file
spec_dir = os.path.dirname(os.path.abspath(SPEC))
root_dir = os.path.abspath(os.path.join(spec_dir, '../..'))

# PyInstaller is invoked from the project ROOT, but we use absolute paths for robustness
datas = [
    (os.path.join(root_dir, 'frontend'), 'frontend'),
    (os.path.join(root_dir, 'resources'), 'resources'),
    (os.path.join(root_dir, 'backend'), 'backend'),
]

# config.dat is generated at the project root by build_utils.py
config_dat = os.path.join(root_dir, 'config.dat')
if os.path.exists(config_dat):
    print(f"[SPEC] Found config.dat at {config_dat} — bundling credentials.")
    datas.append((config_dat, '.'))
else:
    print(f"[SPEC] WARNING: config.dat not found at {config_dat} — dev credentials will NOT be bundled!")

version_txt = os.path.join(root_dir, 'backend/core/version.txt')
if os.path.exists(version_txt):
    datas.append((version_txt, 'backend/core'))

from PyInstaller.utils.hooks import collect_all, collect_data_files

_crypto_datas, _crypto_binaries, _crypto_hidden = collect_all('Crypto')
datas.extend(_crypto_datas)
datas.extend(collect_data_files('certifi'))

binaries = list(_crypto_binaries)
if sys.platform == 'darwin':
    sparkle_dist_dir = os.environ.get(
        'SPARKLE_DIST_DIR',
        os.path.join(root_dir, 'build_staging', f'Sparkle-{SPARKLE_VERSION}'),
    )
    sparkle_framework = os.path.join(sparkle_dist_dir, 'Sparkle.framework')
    if os.path.isdir(sparkle_framework):
        # Deliberately NOT added to binaries: PyInstaller's copy drops real
        # files into the framework root, and codesign then refuses to seal it
        # ("unsealed contents present in the root directory of an embedded
        # framework", seen in CI on Dec 18, 2026). build_app.sh ditto-copies
        # the pristine framework into the bundle after PyInstaller runs.
        print(f"[SPEC] Found Sparkle.framework at {sparkle_framework} "
              "-- build_app.sh copies it into the bundle post-build.")
    else:
        print(
            f"[SPEC] WARNING: Sparkle.framework not found at {sparkle_framework} "
            "-- Sparkle will not be bundled by PyInstaller."
        )

a = Analysis(
    [os.path.join(root_dir, 'main.py')],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=['uvicorn', 'fastapi', 'aiosqlite', 'pydantic', 'httpx', 'certifi', 'olefile', 'Crypto', 'Crypto.Hash', 'Crypto.Hash.MD2', 'PIL', 'setproctitle', 'rumps', 'pystray', 'pygame', 'gi', 'gi._gi', 'gi.repository.Gtk', 'gi.repository.Gdk', 'gi.repository.GLib', 'gi.repository.GObject', 'gi.repository.Gio', 'gi.repository.GdkPixbuf', 'gi.repository.Pango', 'gi.repository.AyatanaAppIndicator3', 'jaraco', 'platformdirs'] + _crypto_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='VPX_Manager',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(root_dir, 'resources/icon.png') if sys.platform != 'darwin' else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=['Sparkle', 'Autoupdate', 'Updater', 'Downloader', 'Installer'],
    name='VPX_Manager',
)

info_plist = {
    'CFBundleShortVersionString': VERSION,
    'CFBundleVersion': VERSION,
    'NSHumanReadableCopyright': 'Aaron Sobel, 2026',
    'LSUIElement': True,
    'LSMinimumSystemVersion': '12.0',
    'SUPublicEDKey': SPARKLE_PUBLIC_ED_KEY,
}
_sparkle_feed = sparkle_feed_url()
if _sparkle_feed:
    info_plist['SUFeedURL'] = _sparkle_feed

app = BUNDLE(
    coll,
    name='VPX Manager for ES-DE.app',
    icon=os.path.join(root_dir, 'resources/icon.icns') if sys.platform == 'darwin' else os.path.join(root_dir, 'resources/icon.png'),
    bundle_identifier='com.macsobel.vpxmanager',
    info_plist=info_plist,
)
