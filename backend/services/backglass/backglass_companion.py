#!/usr/bin/env python3
import os
import sys
import time
import ctypes
import ctypes.util
import random
import queue
import tempfile
import threading
import platform
import subprocess
from pathlib import Path
from typing import Optional, Tuple, List, Dict

# Completely disable SDL's HID/joystick layer BEFORE importing pygame.
# Without this, importing pygame loads SDL2, which registers IOHIDManager
# callbacks that corrupt shared HID state, causing ES-DE to segfault on its next launch.
os.environ["SDL_JOYSTICK_DISABLED"] = "1"
os.environ["SDL_HINT_JOYSTICK_HIDAPI"] = "0"
os.environ["SDL_HINT_NO_SIGNAL_HANDLERS"] = "1"

# pyrefly: ignore [missing-import]
import pygame
import logging

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("backglass_companion")

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

if platform.system() == "Linux":
    # Modern ES-DE on Linux uses ~/ES-DE (same as macOS).
    # ~/.emulationstation is the legacy EmulationStation path and is kept only
    # as a fallback so we don't break setups that haven't migrated.
    _esde_modern = Path(os.path.expanduser("~/ES-DE"))
    _esde_legacy = Path(os.path.expanduser("~/.emulationstation"))
    ESDE_DIR = _esde_modern if _esde_modern.exists() else _esde_legacy
    # Check if ~/ROMs/vpinball exists, otherwise fallback to <ESDE_DIR>/roms/vpinball
    TABLES_DIR = Path(os.path.expanduser("~/ROMs/vpinball"))
    if not TABLES_DIR.exists():
        TABLES_DIR = ESDE_DIR / "roms" / "vpinball"
else:
    ESDE_DIR = Path(os.path.expanduser("~/ES-DE"))
    TABLES_DIR = Path(os.path.expanduser("~/ROMs/vpinball"))

MEDIA_DIR      = ESDE_DIR / "downloaded_media" / "vpinball"
COVERS_DIR     = MEDIA_DIR / "covers"
FANART_DIR     = MEDIA_DIR / "fanart"
CACHE_DIR      = Path(tempfile.gettempdir()) / "vpx_backglass_companion"
FADE_DURATION  = 0.25   # seconds for crossfade
BG_COLOR       = (0, 0, 0)
POLL_INTERVAL  = 0.05   # 50ms for turbo-polling
EXIT_CODE_DISPLAY_UNAVAILABLE = 2

if getattr(sys, "frozen", False):
    # PyInstaller bundles files in sys._MEIPASS
    BASE_DIR = Path(sys._MEIPASS)
    DEFAULT_BG = BASE_DIR / "backend" / "services" / "backglass" / "default_bg.png"
    GENERIC_BGS_DIR = BASE_DIR / "resources" / "backglass_images"
    ESDE_BG = BASE_DIR / "resources" / "esde_bg.png"
else:
    BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent
    DEFAULT_BG = Path(__file__).parent / "default_bg.png"
    GENERIC_BGS_DIR = BASE_DIR / "resources" / "backglass_images"
    ESDE_BG = BASE_DIR / "resources" / "esde_bg.png"

def get_random_backglass() -> Path:
    """Returns a random PNG from the generic backglass directory."""
    try:
        if GENERIC_BGS_DIR.exists():
            images = list(GENERIC_BGS_DIR.glob("*.png"))
            if images:
                return random.choice(images)
    except Exception as e:
        logger.error(f"Error picking random backglass: {e}")
    
    return DEFAULT_BG

# ─────────────────────────────────────────────────────────────────────────────
# Backglass resolver — finds the best image for a detected game name
# ─────────────────────────────────────────────────────────────────────────────

def find_backglass(game_name: str) -> Path:
    """
    Search for fanart (backglass) for the given game name.
    Falls back to a random generic backglass if not found.
    """
    if FANART_DIR.exists():
        for ext in (".png", ".jpg", ".jpeg", ".webp", ".tiff"):
            # 1. Check root level (standard)
            f = FANART_DIR / f"{game_name}{ext}"
            logger.info(f"Checking fanart path: {f}")
            if f.exists():
                logger.info(f"✅ Found backglass: {f.name}")
                return f
            # 2. Check subfolder (some ES-DE setups)
            f_sub = FANART_DIR / game_name / f"{game_name}{ext}"
            logger.info(f"Checking fanart path: {f_sub}")
            if f_sub.exists():
                logger.info(f"✅ Found backglass: {f_sub.name}")
                return f_sub
    
    logger.info(f"No fanart found for {game_name}, falling back to generic.")

    # Final Default fallback
    return get_random_backglass()

# ─────────────────────────────────────────────────────────────────────────────
# Display resolution helpers (name-first matching + standby when disconnected)
# ─────────────────────────────────────────────────────────────────────────────

def parse_screen_size(size_str: Optional[str]) -> Optional[Tuple[int, int]]:
    """Parse a 'WxH' string like '1920x1080' into (width, height), or None."""
    if not size_str:
        return None
    try:
        parts = size_str.lower().strip().split("x")
        if len(parts) == 2:
            w, h = int(parts[0].strip()), int(parts[1].strip())
            if w > 0 and h > 0:
                return (w, h)
    except (ValueError, TypeError):
        pass
    return None


def _load_sdl2_for_display_names(expected_count: int):
    """
    Locate the already-initialized SDL2 library handle used by pygame so we can
    query SDL_GetDisplayName(i). Verifies SDL_GetNumVideoDisplays() == expected_count
    to ensure we don't accidentally talk to an uninitialized duplicate copy of SDL2.
    """
    candidates = []

    # 1. Global process symbol table (works when SDL2 symbols are globally visible)
    candidates.append(None)

    # 2. Bundled SDL2 inside pygame wheel or PyInstaller _MEIPASS
    search_dirs = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = Path(sys._MEIPASS)
        search_dirs.extend([meipass, meipass / "pygame" / ".dylibs", meipass / "pygame"])
    try:
        pg_dir = Path(pygame.__file__).resolve().parent
        search_dirs.extend([pg_dir / ".dylibs", pg_dir])
    except Exception:
        pass

    if platform.system() == "Darwin":
        patterns = ("libSDL2*.dylib",)
    elif platform.system() == "Windows":
        patterns = ("SDL2.dll", "libSDL2*.dll")
    else:
        patterns = ("libSDL2-2.0.so*", "libSDL2*.so*")

    seen_paths = set()
    for directory in search_dirs:
        if not directory.exists():
            continue
        for pat in patterns:
            for match in sorted(directory.glob(pat)):
                real = str(match.resolve())
                if real not in seen_paths:
                    seen_paths.add(real)
                    candidates.append(real)

    # 3. System library lookup fallback
    sys_sdl = ctypes.util.find_library("SDL2")
    if sys_sdl and sys_sdl not in seen_paths:
        candidates.append(sys_sdl)

    for candidate in candidates:
        try:
            lib = ctypes.CDLL(candidate)
            get_num = getattr(lib, "SDL_GetNumVideoDisplays", None)
            get_name = getattr(lib, "SDL_GetDisplayName", None)
            if not get_num or not get_name:
                continue
            get_num.argtypes = []
            get_num.restype = ctypes.c_int
            get_name.argtypes = [ctypes.c_int]
            get_name.restype = ctypes.c_char_p

            if get_num() == expected_count:
                return lib
        except Exception:
            continue

    return None


def _is_generic_sdl_name(name: Optional[str]) -> bool:
    """Return True if an SDL display name is missing or just a numeric index like '0', '1', '2'."""
    if not name:
        return True
    s = name.strip()
    return (not s) or s.isdigit()


def _get_macos_nsscreen_names(expected_count: int) -> List[Optional[str]]:
    """
    Query macOS NSScreen.screens() for real localized monitor names (e.g.
    'LG ULTRAGEAR', 'FUERAN4K1080', 'HDMI'). SDL2 2.28 on macOS often returns
    only '0', '1', '2' from SDL_GetDisplayName(), whereas NSScreen.localizedName()
    returns the actual monitor names in the same active-display order.
    """
    if platform.system() != "Darwin":
        return []
    try:
        from AppKit import NSScreen  # pyrefly: ignore [missing-import]
        screens = list(NSScreen.screens() or [])
        if len(screens) != expected_count:
            return []
        names: List[Optional[str]] = []
        for s in screens:
            try:
                loc = str(s.localizedName() or "").strip()
                names.append(loc or None)
            except Exception:
                names.append(None)
        return names
    except Exception as e:
        logger.debug(f"NSScreen localizedName lookup unavailable: {e}")
        return []


def get_sdl_display_names(num_displays: int) -> List[Optional[str]]:
    """Return live display names for indices 0..num_displays-1, or None entries if unavailable."""
    if num_displays <= 0:
        return []

    names: List[Optional[str]] = [None] * num_displays
    lib = _load_sdl2_for_display_names(num_displays)
    if lib is not None:
        for i in range(num_displays):
            try:
                raw = lib.SDL_GetDisplayName(i)
                decoded = raw.decode("utf-8", errors="replace").strip() if raw else None
                # Treat numeric-only SDL2 fallback names ('0', '1', '2') as unset
                names[i] = None if _is_generic_sdl_name(decoded) else decoded
            except Exception:
                names[i] = None

    # On macOS, SDL2 2.28 frequently returns '0', '1', '2' instead of real monitor names;
    # fill any missing/generic entries from AppKit NSScreen.localizedName().
    if platform.system() == "Darwin" and any(n is None for n in names):
        ns_names = _get_macos_nsscreen_names(num_displays)
        if len(ns_names) == num_displays:
            for i in range(num_displays):
                if names[i] is None and not _is_generic_sdl_name(ns_names[i]):
                    names[i] = ns_names[i]

    if all(n is None for n in names):
        logger.info("Real display names unavailable from SDL2/AppKit; will match by resolution/index.")
    return names


def resolve_target_display(
    sdl_displays: List[Dict],
    target_name: Optional[str] = None,
    target_size: Optional[Tuple[int, int]] = None,
    fallback_index: int = 1,
) -> Tuple[Optional[int], str]:
    """
    Resolve which live SDL display index should host the Backglass Companion.

    Priority:
      1. If <= 1 display is active, return None (standby — never cover the Playfield).
      2. If target_name is configured and SDL reported display names:
         - Unique name match -> use it (survives index swaps and resolution changes).
         - Duplicate name matches -> tiebreak by target_size, then fallback_index, then first non-primary.
         - No name match -> return None (configured backglass monitor is unplugged/replaced).
      3. If target_name is unset OR SDL couldn't report names:
         - Unique secondary (index != 0) match by target_size -> use it.
         - Valid fallback_index in range -> use it.
         - Out of range -> return None (standby).
    """
    num_displays = len(sdl_displays)
    if num_displays <= 1:
        return None, f"Only {num_displays} display(s) active; entering standby so Playfield is not covered."

    norm_target = (target_name or "").strip()
    has_any_names = any(not _is_generic_sdl_name(d.get("name")) for d in sdl_displays)

    if norm_target and has_any_names:
        target_lower = norm_target.lower()
        matches = [
            d for d in sdl_displays
            if (d.get("name") or "").strip().lower() == target_lower
        ]
        # Handle macOS/SDL duplicate display suffixes like "HDMI (1)"
        if not matches:
            prefix = target_lower + " ("
            matches = [
                d for d in sdl_displays
                if (d.get("name") or "").strip().lower().startswith(prefix)
            ]

        if len(matches) == 1:
            chosen = matches[0]
            return chosen["index"], f"Matched display '{chosen['name']}' by name (index {chosen['index']})"

        if len(matches) > 1:
            if target_size:
                size_matches = [
                    d for d in matches
                    if (d.get("width"), d.get("height")) == target_size
                ]
                if len(size_matches) == 1:
                    chosen = size_matches[0]
                    return (
                        chosen["index"],
                        f"Matched duplicate display '{chosen['name']}' by resolution {target_size[0]}x{target_size[1]} (index {chosen['index']})",
                    )

            idx_match = next((d for d in matches if d["index"] == fallback_index), None)
            if idx_match is not None:
                return (
                    idx_match["index"],
                    f"Matched duplicate display '{idx_match['name']}' by fallback index {fallback_index}",
                )

            non_primary = next((d for d in matches if d["index"] != 0), matches[0])
            return (
                non_primary["index"],
                f"Matched duplicate display '{non_primary['name']}' using first non-primary index {non_primary['index']}",
            )

        # SDL reported real display names, and the configured monitor is not among them.
        return None, f"Configured Backglass display '{norm_target}' is not connected; entering standby."

    # No target_name configured, or SDL could not report display names.
    if target_size:
        secondary_size_matches = [
            d for d in sdl_displays
            if d["index"] != 0 and (d.get("width"), d.get("height")) == target_size
        ]
        if len(secondary_size_matches) == 1:
            chosen = secondary_size_matches[0]
            return (
                chosen["index"],
                f"Matched display by resolution {target_size[0]}x{target_size[1]} (index {chosen['index']})",
            )

    if 0 <= fallback_index < num_displays:
        return fallback_index, f"Using fallback display index {fallback_index}"

    return (
        None,
        f"Fallback display index {fallback_index} out of range ({num_displays} displays); entering standby.",
    )


# ─────────────────────────────────────────────────────────────────────────────
# High-Speed lsof Sniffer
# ─────────────────────────────────────────────────────────────────────────────

class BackglassCompanion:
    def __init__(self, screen_index=1, media_dir=None, screen_name=None, screen_size=None):
        self.screen_index = screen_index
        self.screen_name = (screen_name or "").strip() or None
        self.screen_size = parse_screen_size(screen_size) if isinstance(screen_size, str) else screen_size
        self.last_game = None
        self.display_queue = queue.Queue()
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

        # Resolve the fanart directory.
        # Priority: explicit media_dir argument (passed from monitor_service via config)
        # → module-level default derived from platform detection above.
        if media_dir:
            base = Path(media_dir).expanduser()
            self.fanart_dir = base / "fanart"
            logger.info(f"BackglassCompanion using media_dir from config: {base}")
        else:
            self.fanart_dir = FANART_DIR
            logger.info(f"BackglassCompanion using default fanart_dir: {FANART_DIR}")

    def stdin_reader(self):
        """Read game names from standard input sent by the monitor service."""
        import sys
        logger.info("📡 Companion stdin listener started.")
        while True:
            try:
                line = sys.stdin.readline()
                if not line:
                    logger.info("📴 Parent process stdin closed. Exiting companion...")
                    os._exit(0)
                line = line.strip()
                if line.startswith("GAME:"):
                    game_name = line[5:]
                    if game_name != self.last_game:
                        logger.info(f"🎯 New Selection: {game_name}")
                        bg_path = self._find_backglass(game_name)
                        self.display_queue.put(bg_path)
                        self.last_game = game_name
                elif line == "DISCONNECT":
                    logger.info("📴 ES-DE disconnected.")
                    self.last_game = None
                    self.display_queue.put(ESDE_BG)
            except Exception as e:
                logger.error(f"Stdin read error: {e}")
                time.sleep(1)

    def run(self) -> int:
        # 1. Run display on main thread (required for SDL2/macOS)
        exit_code = 0
        try:
            exit_code = self.run_display()
        except KeyboardInterrupt:
            pass
        finally:
            print("\n👋  Shutting down...")
        return exit_code

    def run_display(self) -> int:
        try:
            logger.info("Initializing Pygame...")
            idx = self.screen_index
            W, H = 800, 600

            # --- LINUX PRE-INIT ---
            # On Linux, only force x11 if the session is actually X11.
            # On Wayland, let SDL2 use its native Wayland backend where display=idx works properly.
            # SDL_VIDEO_WINDOW_POS is ignored on Wayland and unreliable on X11 — use display=idx instead.
            if platform.system() == "Linux":
                session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
                if session_type == "x11":
                    os.environ["SDL_VIDEODRIVER"] = "x11"
                    logger.info("Detected X11 session, forcing SDL_VIDEODRIVER=x11")
                else:
                    logger.info(f"Detected session type '{session_type}', letting SDL2 auto-detect video driver")

            # Only init the subsystems we actually need (display)
            pygame.display.init()
            logger.info("Pygame initialized (display only, HID disabled).")
            
            # --- POST-INIT: Resolve target display by name (then size/index) ---
            try:
                desktop_sizes = pygame.display.get_desktop_sizes()
                num_displays = len(desktop_sizes)
                sdl_names = get_sdl_display_names(num_displays)
                sdl_displays = [
                    {
                        "index": i,
                        "name": sdl_names[i] if i < len(sdl_names) else None,
                        "width": desktop_sizes[i][0],
                        "height": desktop_sizes[i][1],
                    }
                    for i in range(num_displays)
                ]
                logger.info(f"Detected SDL displays: {sdl_displays}")

                resolved_idx, reason = resolve_target_display(
                    sdl_displays,
                    target_name=self.screen_name,
                    target_size=self.screen_size,
                    fallback_index=self.screen_index,
                )
                if resolved_idx is None:
                    logger.warning(f"⏸️  Backglass Companion standby: {reason}")
                    pygame.quit()
                    return EXIT_CODE_DISPLAY_UNAVAILABLE

                idx = resolved_idx
                W, H = desktop_sizes[idx]
                logger.info(f"🎯 {reason} -> live resolution {W}x{H} (of {num_displays} displays)")
            except Exception as e:
                logger.warning(f"Could not resolve target display: {e}")
                pygame.quit()
                return EXIT_CODE_DISPLAY_UNAVAILABLE

            # Try multiple flag combinations for stability
            if platform.system() == "Linux":
                attempt_modes = [
                    # 1. Borderless Window (Highly reliable for targeting correct display on Linux X11/Wayland)
                    (W, H, pygame.NOFRAME),
                    # 2. True Fullscreen fallback
                    (0, 0, pygame.NOFRAME | pygame.FULLSCREEN),
                    # 3. Standard Window fallback
                    (W, H, 0),
                ]
            else:
                attempt_modes = [
                    # 1. True Fullscreen (Required on macOS to cover the system menu bar)
                    (0, 0, pygame.NOFRAME | pygame.FULLSCREEN),
                    # 2. Borderless Window fallback
                    (W, H, pygame.NOFRAME),
                    # 3. Standard Window fallback
                    (W, H, 0),
                ]
            
            screen = None
            for w, h, flags in attempt_modes:
                try:
                    mode_name = "FULLSCREEN" if flags & pygame.FULLSCREEN else "WINDOWED"
                    if flags & pygame.NOFRAME: mode_name = "BORDERLESS"
                    if (flags & pygame.NOFRAME) and (flags & pygame.FULLSCREEN): mode_name = "TRUE FULLSCREEN"
                    if flags & pygame.SCALED: mode_name += " | SCALED"
                    
                    logger.info(f"Attempting {mode_name} at {w if w else W}x{h if h else H} on display {idx}...")
                    
                    # Use display=idx on ALL platforms to target the correct monitor.
                    # This is the SDL2-blessed approach that works on X11, Wayland, and macOS.
                    screen = pygame.display.set_mode((w, h), flags, display=idx)
                    
                    if screen:
                        W, H = screen.get_size()
                        logger.info(f"✅ Backglass display active on screen {idx} ({W}×{H}) using {mode_name}")
                        break
                except Exception as e:
                    logger.warning(f"Mode {mode_name} failed: {e}")

            if not screen:
                logger.error("Failed to initialize any display mode.")
                pygame.quit()
                return 1

            # Mouse visibility changes on macOS secondary monitors can cause segfaults in SDL2.
            # We skip hiding the mouse cursor to ensure stability.
    
            clock = pygame.time.Clock()
            current_surf = pygame.Surface((W, H))
            current_surf.fill(BG_COLOR)
            next_surf = None
            fade_step = 0
            fade_steps = max(1, int(FADE_DURATION * 60))
    
            def load_img(path):
                try:
                    logger.info(f"Loading image for display: {path}")
                    raw = pygame.image.load(str(path))
                    iw, ih = raw.get_size()
                    scale = min(W/iw, H/ih)
                    nw, nh = int(iw*scale), int(ih*scale)
                    scaled = pygame.transform.smoothscale(raw, (nw, nh))
                    surf = pygame.Surface((W, H))
                    surf.fill(BG_COLOR)
                    surf.blit(scaled, ((W-nw)//2, (H-nh)//2))
                    return surf
                except Exception as e:
                    logger.error(f"Failed to load image {path}: {e}")
                    return current_surf
    
            # Start stdin listener
            reader_thread = threading.Thread(target=self.stdin_reader, daemon=True)
            reader_thread.start()

            running = True
            while running:
                for event in pygame.event.get():
                    if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
                        running = False
    
                # Optimization: If there are multiple images in the queue, skip to the latest one
                new_image_path = None
                while not self.display_queue.empty():
                    try:
                        new_image_path = self.display_queue.get_nowait()
                    except queue.Empty:
                        break
                
                if new_image_path:
                    next_surf = load_img(new_image_path)
                    fade_step = 0 # Reset fade when a new image arrives
    
                if next_surf:
                    fade_step += 1
                    alpha = int((fade_step / fade_steps) * 255)
                    next_surf.set_alpha(min(alpha, 255))
                    screen.blit(current_surf, (0, 0))
                    screen.blit(next_surf, (0, 0))
                    if fade_step >= fade_steps:
                        current_surf = next_surf.copy()
                        current_surf.set_alpha(255)
                        next_surf = None
                else:
                    screen.blit(current_surf, (0, 0))
    
                pygame.display.flip()
                clock.tick(60)
            pygame.quit()
            return 0
        except Exception as e:
            logger.error(f"Fatal error in display thread: {e}")
            pygame.quit()
            return 1


    def _find_backglass(self, game_name: str) -> Path:
        """
        Instance-level backglass resolver that uses self.fanart_dir, which
        respects the media_dir passed from the monitor service (i.e. the user's
        configured esde_media_dir). Falls back to the module-level find_backglass
        if the instance directory is unset.
        """
        fanart_dir = self.fanart_dir
        if fanart_dir.exists():
            for ext in (".png", ".jpg", ".jpeg", ".webp", ".tiff"):
                f = fanart_dir / f"{game_name}{ext}"
                logger.info(f"Checking fanart path: {f}")
                if f.exists():
                    logger.info(f"✅ Found backglass: {f.name}")
                    return f
                f_sub = fanart_dir / game_name / f"{game_name}{ext}"
                logger.info(f"Checking fanart path: {f_sub}")
                if f_sub.exists():
                    logger.info(f"✅ Found backglass: {f_sub.name}")
                    return f_sub

        logger.info(f"No fanart found for {game_name} in {fanart_dir}, falling back to generic.")
        return get_random_backglass()


if __name__ == "__main__":
    s_idx = int(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else 1
    media_dir = None
    if "--media-dir" in sys.argv:
        md_idx = sys.argv.index("--media-dir")
        media_dir = sys.argv[md_idx + 1] if len(sys.argv) > md_idx + 1 else None
    screen_name = None
    if "--screen-name" in sys.argv:
        sn_idx = sys.argv.index("--screen-name")
        screen_name = sys.argv[sn_idx + 1] if len(sys.argv) > sn_idx + 1 else None
    screen_size = None
    if "--screen-size" in sys.argv:
        ss_idx = sys.argv.index("--screen-size")
        screen_size = sys.argv[ss_idx + 1] if len(sys.argv) > ss_idx + 1 else None
    companion = BackglassCompanion(
        screen_index=s_idx,
        media_dir=media_dir,
        screen_name=screen_name,
        screen_size=screen_size,
    )
    sys.exit(companion.run())
