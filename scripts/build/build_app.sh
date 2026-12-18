#!/bin/bash
set -e

APP_NAME="VPX_Manager"
# Script is located in scripts/build/
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# Project root is two levels up
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"

DIST_DIR="${ROOT_DIR}/dist"
VENV_DIR="${ROOT_DIR}/.venv"

echo "=== Building VPX Manager for ES-DE (Self-Contained) ==="
echo "Project Root: ${ROOT_DIR}"

# 1. Detect Operating System
OS_TYPE="$(uname -s)"
case "${OS_TYPE}" in
    Darwin*)    PLATFORM="macOS";;
    Linux*)     PLATFORM="Linux";;
    *)          PLATFORM="Unknown";;
esac

# 2. Detect Architecture
ARCH_RAW="$(uname -m)"
case "${ARCH_RAW}" in
    x86_64)   ARCH="x86_64";;
    aarch64)  ARCH="aarch64";;
    arm64)    ARCH="aarch64";;
    *)        ARCH="x86_64";;
esac
export ARCH="${ARCH}"
echo "Detected Platform: ${PLATFORM} (${ARCH})"
echo "Architecture Raw: ${ARCH_RAW}"

# 2. Ensure Dependencies and Virtual Env
if [ ! -d "${VENV_DIR}" ]; then
    echo "Creating virtual environment..."
    if ! python3 -m venv "${VENV_DIR}" --system-site-packages; then
        echo "Standard venv creation failed. Trying --without-pip..."
        python3 -m venv "${VENV_DIR}" --without-pip --system-site-packages
        echo "Installing pip manually..."
        curl -sS https://bootstrap.pypa.io/get-pip.py | "${VENV_DIR}/bin/python3"
    fi
fi

source "${VENV_DIR}/bin/activate"
echo "Updating dependencies..."
pip install --upgrade pip -q
pip install -r "${ROOT_DIR}/requirements.txt" -q
pip install pyinstaller -q

# 3. Load Local Environment Variables (Optional)
if [ -f "${ROOT_DIR}/.env" ]; then
    echo "Loading local .env file..."
    export $(grep -v '^#' "${ROOT_DIR}/.env" | xargs)
fi

# 4. Handle Credentials (Optional)
# If secrets are passed as env vars, generate the scrambled config.dat
if [[ -n "${SS_DEV_ID}" && -n "${SS_DEVPASS}" ]]; then
    echo "Secrets detected. Generating scrambled config..."
    # Run from ROOT_DIR so config.dat is created at the root
    cd "${ROOT_DIR}"
    python3 "${SCRIPT_DIR}/build_utils.py"
fi

# 5. Clean previous build files
echo "Cleaning old build files..."
rm -rf "${ROOT_DIR}/build"
# Clean the specific platform's dist folder to avoid cross-arch pollution
rm -rf "${DIST_DIR}/VPX_Manager"
rm -rf "${DIST_DIR}/VPX_Manager.AppDir"

# 5b. Stage Sparkle distribution (macOS only)
if [ "${PLATFORM}" == "macOS" ]; then
    SPARKLE_VERSION="2.11.0"
    SPARKLE_SHA256="34940e60a4f8a0b1c3bcbb8a6ecc15a0708b55d0b667e9a3bfc732df354bb89e"
    SPARKLE_DIST_DIR="${SPARKLE_DIST_DIR:-${ROOT_DIR}/build_staging/Sparkle-${SPARKLE_VERSION}}"
    export SPARKLE_DIST_DIR

    if [ ! -d "${SPARKLE_DIST_DIR}/Sparkle.framework" ]; then
        echo "Downloading Sparkle ${SPARKLE_VERSION}..."
        mkdir -p "${ROOT_DIR}/build_staging" "${SPARKLE_DIST_DIR}"
        SPARKLE_TARBALL="${ROOT_DIR}/build_staging/Sparkle-${SPARKLE_VERSION}.tar.xz"
        curl -fSL \
            "https://github.com/sparkle-project/Sparkle/releases/download/${SPARKLE_VERSION}/Sparkle-${SPARKLE_VERSION}.tar.xz" \
            -o "${SPARKLE_TARBALL}"
        echo "${SPARKLE_SHA256}  ${SPARKLE_TARBALL}" | shasum -a 256 -c -
        tar -xJf "${SPARKLE_TARBALL}" -C "${SPARKLE_DIST_DIR}"
        if [ ! -d "${SPARKLE_DIST_DIR}/Sparkle.framework" ]; then
            echo "ERROR: Sparkle.framework missing after extraction into ${SPARKLE_DIST_DIR}" >&2
            exit 1
        fi
    fi
fi

# 6. Build with PyInstaller
echo "Running PyInstaller..."
cd "${ROOT_DIR}"
pyinstaller --clean --noconfirm "${SCRIPT_DIR}/VPX_Manager.spec"

# 7. Post-Build Actions
if [ "${PLATFORM}" == "macOS" ]; then
    APP_BUNDLE="${DIST_DIR}/VPX Manager for ES-DE.app"
    echo "Signing and clearing quarantine (macOS specific)..."
    xattr -rc "${APP_BUNDLE}"

    # 7a. Install a pristine Sparkle.framework with ditto. The spec does not
    # let PyInstaller copy the framework: its copy drops real files into the
    # framework root, which codesign rejects as unsealed contents. Always
    # replace whatever is in the bundle with the untouched distribution copy.
    FW="${APP_BUNDLE}/Contents/Frameworks/Sparkle.framework"
    echo "Copying pristine Sparkle.framework with ditto..."
    rm -rf "${FW}"
    mkdir -p "${APP_BUNDLE}/Contents/Frameworks"
    ditto "${SPARKLE_DIST_DIR}/Sparkle.framework" "${FW}"
    if [ ! -d "${FW}" ] || [ ! -L "${FW}/Versions/Current" ]; then
        echo "ERROR: Sparkle.framework missing or invalid symlink layout at ${FW}" >&2
        exit 1
    fi

    # 7b. Inside-out ad-hoc signing for Sparkle nested code
    codesign --force --sign - "${FW}/Versions/B/XPCServices/Downloader.xpc"
    codesign --force --sign - "${FW}/Versions/B/XPCServices/Installer.xpc"
    codesign --force --sign - "${FW}/Versions/B/Updater.app"
    codesign --force --sign - "${FW}/Versions/B/Autoupdate"
    codesign --force --sign - "${FW}"

    # 7c. Sign remaining nested code (deepest paths first, skipping symlinks)
    while IFS= read -r item; do
        [ -n "${item}" ] || continue
        [ -L "${item}" ] && continue
        codesign --force --sign - "${item}"
    done < <(
        find "${APP_BUNDLE}/Contents" \
            -path "${FW}" -prune -o \
            \( -name "*.framework" -o -name "*.app" -o -name "*.xpc" -o -name "*.dylib" -o -name "*.so" \) \
            -print \
        | awk '{ n = gsub(/\//, "/"); printf "%06d %s\n", n, $0 }' \
        | sort -rn \
        | cut -d' ' -f2-
    )
    codesign --force --sign - "${APP_BUNDLE}/Contents/MacOS/VPX_Manager"

    # 7d. Sign the app bundle itself (no --deep) and verify strictly
    codesign --force --sign - "${APP_BUNDLE}"
    codesign --verify --strict --verbose=2 "${APP_BUNDLE}"
    codesign --verify --strict "${FW}"
    
    echo ""
    echo "=== Build Complete ==="
    echo "App bundle: ${APP_BUNDLE}"
    echo "Total Size: $(du -sh "${APP_BUNDLE}" | awk '{print $1}')"
    echo ""
    echo "To launch:  open \"${APP_BUNDLE}\""
else
    # For Linux builds
    echo "Creating AppImage (Linux specific)..."

    # Setup AppDir
    APPDIR="${DIST_DIR}/VPX_Manager.AppDir"
    rm -rf "${APPDIR}"
    mkdir -p "${APPDIR}/usr/bin"

    # Copy PyInstaller output
    cp -r "${DIST_DIR}/VPX_Manager/"* "${APPDIR}/usr/bin/"

    # Bundle GObject Introspection typelibs and shared libraries for tray icon
    echo "Bundling GIR typelibs and shared libraries..."
    TYPELIB_SRC=""
    for candidate in "/usr/lib/${ARCH_RAW}-linux-gnu/girepository-1.0" "/usr/lib/girepository-1.0"; do
        if [ -d "$candidate" ]; then
            TYPELIB_SRC="$candidate"
            break
        fi
    done
    if [ -n "$TYPELIB_SRC" ]; then
        mkdir -p "${APPDIR}/usr/lib/girepository-1.0"
        for typelib in AyatanaAppIndicator3-0.1 AppIndicator3-0.1 Gtk-3.0 Gdk-3.0 \
                       GdkPixbuf-2.0 Pango-1.0 PangoCairo-1.0 cairo-1.0 \
                       GObject-2.0 GLib-2.0 Gio-2.0 Atk-1.0 \
                       Dbusmenu-0.4 DbusmenuGtk3-0.4 GModule-2.0 \
                       HarfBuzz-0.0 freetype2-2.0 xlib-2.0; do
            if [ -f "${TYPELIB_SRC}/${typelib}.typelib" ]; then
                cp "${TYPELIB_SRC}/${typelib}.typelib" "${APPDIR}/usr/lib/girepository-1.0/"
                echo "  Bundled ${typelib}.typelib"
            fi
        done
    else
        echo "WARNING: Could not find girepository-1.0 directory"
    fi

    # Bundle key shared libraries for AppIndicator
    mkdir -p "${APPDIR}/usr/lib/extra"
    for lib in libayatana-appindicator3 libayatana-indicator3 libayatana-ido3 \
               libdbusmenu-glib libdbusmenu-gtk3 libgtk-3 libgdk-3 \
               libgobject-2.0 libgio-2.0 libglib-2.0; do
        for so in /usr/lib/${ARCH_RAW}-linux-gnu/${lib}.so* /usr/lib/${ARCH_RAW}-linux-gnu/${lib}-*.so*; do
            if [ -f "$so" ]; then
                cp -n "$so" "${APPDIR}/usr/lib/extra/" 2>/dev/null || true
            fi
        done
    done
    echo "Bundled shared libraries for tray support."

    # Create .desktop file
    cat > "${APPDIR}/vpx-manager.desktop" <<EOF
[Desktop Entry]
Name=VPX Manager for ES-DE
Exec=VPX_Manager
Icon=vpx-manager
Type=Application
Categories=Utility;
EOF

    # Add icon
    cp "${ROOT_DIR}/resources/logo.png" "${APPDIR}/vpx-manager.png"
    cp "${ROOT_DIR}/resources/logo.png" "${APPDIR}/.DirIcon"

    # Create AppRun script with GI_TYPELIB_PATH for tray icon support
    cat > "${APPDIR}/AppRun" <<'EOF'
#!/bin/bash
HERE="$(dirname "$(readlink -f "${0}")")"

# Save original environment before we modify it
# get_clean_env() in Python uses these to restore for system binaries
export LD_LIBRARY_PATH_ORIG="${LD_LIBRARY_PATH}"
export GI_TYPELIB_PATH_ORIG="${GI_TYPELIB_PATH}"
export PATH_ORIG="${PATH}"

export PATH="${HERE}/usr/bin:${PATH}"

# Make bundled GIR typelibs discoverable
if [ -d "${HERE}/usr/lib/girepository-1.0" ]; then
    export GI_TYPELIB_PATH="${HERE}/usr/lib/girepository-1.0${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"
fi

# Make bundled shared libraries discoverable
if [ -d "${HERE}/usr/lib/extra" ]; then
    export LD_LIBRARY_PATH="${HERE}/usr/lib/extra${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

exec "${HERE}/usr/bin/VPX_Manager" "$@"

EOF
    chmod +x "${APPDIR}/AppRun"


    # Download architecture-appropriate appimagetool if not present
    # NOTE: Using the NEW appimagetool repo (AppImage/appimagetool) instead of
    # the legacy AppImageKit repo, which had buggy aarch64 architecture detection.
    APPIMAGETOOL="${DIST_DIR}/appimagetool-${ARCH}.AppImage"
    if [ ! -f "${APPIMAGETOOL}" ]; then
        echo "Downloading appimagetool for ${ARCH}..."
        curl -L "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-${ARCH}.AppImage" -o "${APPIMAGETOOL}"
        chmod +x "${APPIMAGETOOL}"
    fi

    # Diagnostic: Check for mixed architectures
    echo "Architecture Check (All ELF files in AppDir):"
    find "${APPDIR}" -type f -exec file {} + | grep "ELF" || true
    echo "------------------------------------------"

    # Generate AppImage
    # Extract appimagetool and run the extracted binary directly to ensure
    # the ARCH environment variable is reliably inherited (avoids issues with
    # --appimage-extract-and-run losing env vars in some versions).
    echo "Generating AppImage for ${ARCH}..."
    APPIMAGETOOL_EXTRACT_DIR="${DIST_DIR}/appimagetool_extracted"
    rm -rf "${APPIMAGETOOL_EXTRACT_DIR}"
    cd "${DIST_DIR}"
    "${APPIMAGETOOL}" --appimage-extract > /dev/null 2>&1
    mv squashfs-root "${APPIMAGETOOL_EXTRACT_DIR}"
    cd "${ROOT_DIR}"

    env ARCH="${ARCH}" "${APPIMAGETOOL_EXTRACT_DIR}/AppRun" "${APPDIR}" "${DIST_DIR}/VPX_Manager-${ARCH}.AppImage"

    # Cleanup extracted appimagetool
    rm -rf "${APPIMAGETOOL_EXTRACT_DIR}"

    APPIMAGE_BUNDLE="${DIST_DIR}/VPX_Manager-${ARCH}.AppImage"

    echo ""
    echo "=== Build Complete ==="
    echo "AppImage: ${APPIMAGE_BUNDLE}"
    echo "Total Size: $(du -sh "${APPIMAGE_BUNDLE}" | awk '{print $1}')"
    echo ""
    echo "To launch:  ./${APPIMAGE_BUNDLE}"
fi

echo "Server URL: http://localhost:8746"
