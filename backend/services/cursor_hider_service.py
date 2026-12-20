"""
Cursor hider service — backs the "Hide cursor while playing" toggle.

On macOS neither ES-DE nor VPX hides the mouse cursor, so it sits on the
playfield. When the setting (AppConfig.hide_cursor_enabled) is on, a
lightweight watcher thread in this process (the same resident process
that owns the macOS menu bar item) hides the cursor system-wide while
ES-DE or VPX is running:

  * The pointer location is polled every ~0.25s. Polling is deliberate:
    it needs no event tap, so macOS never asks for the Accessibility or
    Input Monitoring permission.
  * If the pointer has not moved for IDLE_TIMEOUT_SECONDS (15s, fixed),
    the cursor is hidden on every active display (CGDisplayHideCursor).
  * The next pointer movement shows it again (CGDisplayShowCursor).
    Hide/show calls are balanced: each display is hidden at most once
    per hide and shown exactly once afterwards.
  * When neither ES-DE nor VPX is running, the cursor is never hidden;
    if it is hidden by us when the last of them quits (or the setting
    is turned off, or the manager exits), it is shown again.

The CoreGraphics calls go through ctypes, loaded lazily and only on
Darwin; on other platforms the backend reports itself unavailable and
the watcher is inert. The state machine is platform-independent and
fully unit-tested with a fake backend, clock, and process list.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import platform
import subprocess
import threading
import time

from backend.core.config import config

logger = logging.getLogger(__name__)

# Fixed by design in this version — the Settings copy states 15 seconds.
IDLE_TIMEOUT_SECONDS = 15.0
POLL_INTERVAL_SECONDS = 0.25

# Process names (executable basenames) that count as "playing".
ESDE_PROCESS_NAMES = frozenset({"ES-DE", "es-de", "EmulationStation"})
VPX_PROCESS_PREFIX = "VPinballX"  # VPinballX_BGFX on macOS


# ── Process detection ─────────────────────────────────────────────────


def any_target_app_running(process_names) -> bool:
    """
    True when ES-DE or VPX appears in an iterable of process names.

    Names may be bare executable names or full paths; only the basename
    is compared, so a manager installed under a folder named "ES-DE"
    cannot false-positive on its own path.
    """
    for name in process_names or ():
        if not name:
            continue
        base = str(name).replace("\\", "/").rsplit("/", 1)[-1]
        if base in ESDE_PROCESS_NAMES or base.startswith(VPX_PROCESS_PREFIX):
            return True
    return False


def _running_process_names() -> list[str]:
    """Executable paths of all processes, via `ps` (macOS and Linux)."""
    try:
        result = subprocess.run(
            ["ps", "-A", "-o", "comm="],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            return []
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]
    except Exception as e:
        logger.debug(f"Process list lookup failed: {e}")
        return []


def _default_apps_running() -> bool:
    return any_target_app_running(_running_process_names())


# ── CoreGraphics backend (Darwin only, ctypes) ────────────────────────


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CoreGraphicsCursor:
    """
    Minimal ctypes wrapper over the CoreGraphics cursor functions.

    Everything loads lazily on first use and only on Darwin; on any
    other platform (or if loading fails) `available` stays False and
    every operation is a safe no-op returning None / [].
    """

    def __init__(self, os_name: str | None = None):
        self._os_name = os_name if os_name is not None else platform.system()
        self._cg = None
        self._cf = None
        self._load_attempted = False

    @property
    def available(self) -> bool:
        return self._load()

    def _load(self) -> bool:
        if self._load_attempted:
            return self._cg is not None
        self._load_attempted = True
        if self._os_name != "Darwin":
            return False
        try:
            cg = ctypes.CDLL(
                "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
            )
            cf = ctypes.CDLL(
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
            )
            cg.CGEventCreate.restype = ctypes.c_void_p
            cg.CGEventCreate.argtypes = [ctypes.c_void_p]
            cg.CGEventGetLocation.restype = _CGPoint
            cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
            cg.CGGetActiveDisplayList.restype = ctypes.c_int32
            cg.CGGetActiveDisplayList.argtypes = [
                ctypes.c_uint32,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint32),
            ]
            cg.CGDisplayHideCursor.restype = ctypes.c_int32
            cg.CGDisplayHideCursor.argtypes = [ctypes.c_uint32]
            cg.CGDisplayShowCursor.restype = ctypes.c_int32
            cg.CGDisplayShowCursor.argtypes = [ctypes.c_uint32]
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            cf.CFRelease.restype = None

            # Allow CGDisplayHideCursor/CGDisplayShowCursor to take effect
            # while VPX Manager is in the background (ES-DE or VPX frontmost).
            try:
                cg.CGSMainConnectionID.argtypes = []
                cg.CGSMainConnectionID.restype = ctypes.c_uint32
                cg.CGSSetConnectionProperty.argtypes = [
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                ]
                cg.CGSSetConnectionProperty.restype = ctypes.c_int32
                cf.CFStringCreateWithCString.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_char_p,
                    ctypes.c_uint32,
                ]
                cf.CFStringCreateWithCString.restype = ctypes.c_void_p
                cf_true = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
                key = cf.CFStringCreateWithCString(
                    None, b"SetsCursorInBackground", 0x08000100
                )
                if key:
                    try:
                        cid = cg.CGSMainConnectionID()
                        rc = cg.CGSSetConnectionProperty(cid, cid, key, cf_true)
                        logger.debug(f"SetsCursorInBackground property rc={rc}")
                    finally:
                        cf.CFRelease(key)
            except Exception as e:
                logger.debug(f"Could not set SetsCursorInBackground: {e}")

            self._cg = cg
            self._cf = cf
            return True
        except Exception as e:
            logger.debug(f"CoreGraphics unavailable: {e}")
            self._cg = None
            self._cf = None
            return False

    def pointer_location(self) -> tuple[float, float] | None:
        """Current pointer location, or None when it cannot be read."""
        if not self._load():
            return None
        event = None
        try:
            event = self._cg.CGEventCreate(None)
            if not event:
                return None
            point = self._cg.CGEventGetLocation(event)
            return (float(point.x), float(point.y))
        except Exception as e:
            logger.debug(f"Pointer location lookup failed: {e}")
            return None
        finally:
            if event:
                try:
                    self._cf.CFRelease(event)
                except Exception:
                    pass

    def active_display_ids(self) -> list[int]:
        if not self._load():
            return []
        try:
            count = ctypes.c_uint32(0)
            self._cg.CGGetActiveDisplayList(0, None, ctypes.byref(count))
            if count.value == 0:
                return []
            buffer = (ctypes.c_uint32 * count.value)()
            actual = ctypes.c_uint32(0)
            err = self._cg.CGGetActiveDisplayList(
                count.value, buffer, ctypes.byref(actual)
            )
            if err != 0:
                return []
            return [int(buffer[i]) for i in range(actual.value)]
        except Exception as e:
            logger.debug(f"Active display lookup failed: {e}")
            return []

    def hide_cursor(self, display_id: int) -> None:
        if self._load():
            try:
                self._cg.CGDisplayHideCursor(ctypes.c_uint32(display_id))
            except Exception as e:
                logger.debug(f"CGDisplayHideCursor failed: {e}")

    def show_cursor(self, display_id: int) -> None:
        if self._load():
            try:
                self._cg.CGDisplayShowCursor(ctypes.c_uint32(display_id))
            except Exception as e:
                logger.debug(f"CGDisplayShowCursor failed: {e}")


# ── Watcher ───────────────────────────────────────────────────────────


class CursorHiderWatcher:
    """
    Polls the pointer while ES-DE or VPX runs and hides an idle cursor.

    State machine (driven one step per _poll_once call):
      * Setting off, or neither app running: never hide; if we hid the
        cursor, show it and forget the pointer position.
      * Pointer moved since the last poll: show the cursor if hidden
        and restart the idle timer.
      * Pointer still for IDLE_TIMEOUT_SECONDS: hide on all displays.

    apps_running_provider / backend / clock are injectable for testing.
    """

    def __init__(
        self,
        apps_running_provider=None,
        backend=None,
        clock=None,
        idle_timeout: float = IDLE_TIMEOUT_SECONDS,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        os_name: str | None = None,
    ):
        self._apps_running_provider = apps_running_provider or _default_apps_running
        self._backend = backend if backend is not None else CoreGraphicsCursor()
        self._clock = clock or time.monotonic
        self._idle_timeout = float(idle_timeout)
        self._poll_interval = float(poll_interval)
        # The feature only exists on macOS (CoreGraphics); the watcher
        # is fully inert elsewhere and start() will not even spawn.
        self._os_name = os_name if os_name is not None else platform.system()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._is_watching = False
        self._last_position: tuple[float, float] | None = None
        self._idle_since: float | None = None
        self._hidden = False
        self._hidden_displays: list[int] = []

    @property
    def cursor_hidden(self) -> bool:
        return self._hidden

    # -- hide/show primitives (balanced) --

    def _hide_cursor(self) -> None:
        if self._hidden:
            return
        displays = list(self._backend.active_display_ids())
        for display_id in displays:
            self._backend.hide_cursor(display_id)
        self._hidden_displays = displays
        self._hidden = True
        logger.info(
            f"Hid cursor on {len(displays)} display(s) after {self._idle_timeout:.0f}s idle."
        )

    def _show_cursor(self) -> None:
        if not self._hidden:
            return
        count = len(self._hidden_displays)
        for display_id in self._hidden_displays:
            self._backend.show_cursor(display_id)
        self._hidden_displays = []
        self._hidden = False
        logger.info(f"Restored cursor on {count} display(s).")

    # -- state machine --

    def _poll_once(self) -> None:
        """One detection pass."""
        # Gate on the setting BEFORE the process lookup: the provider
        # forks `ps`, and polling for a feature that is off (the
        # default) or can never activate off macOS is pure waste.
        if self._os_name != "Darwin" or not config.hide_cursor_enabled:
            self._show_cursor()
            self._last_position = None
            self._idle_since = None
            return

        try:
            apps_running = bool(self._apps_running_provider())
        except Exception as e:
            logger.debug(f"Target app lookup failed: {e}")
            apps_running = False

        if not apps_running:
            # Never hide outside a game; restore a cursor we hid when
            # the last app quit or the setting was turned off.
            self._show_cursor()
            self._last_position = None
            self._idle_since = None
            return

        position = self._backend.pointer_location()
        if position is None:
            return  # Location unknown this tick; leave state untouched.

        now = self._clock()
        if position != self._last_position:
            self._show_cursor()
            self._last_position = position
            self._idle_since = now
            return

        if self._idle_since is None:
            self._idle_since = now
            return

        if not self._hidden and (now - self._idle_since) >= self._idle_timeout:
            self._hide_cursor()

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            self._poll_once()
            # Sleep in small increments so stop() is responsive.
            for _ in range(max(1, int(self._poll_interval * 10))):
                if self._stop_event.is_set():
                    break
                time.sleep(0.1)

    def start(self) -> None:
        if self._is_watching:
            return
        if self._os_name != "Darwin":
            # macOS-only feature: never spawn the polling thread on
            # other platforms (it could only ever fork `ps` in vain).
            logger.debug("Cursor hider watcher not started: not macOS.")
            return
        self._stop_event.clear()
        self._last_position = None
        self._idle_since = None
        self._thread = threading.Thread(
            target=self._watch_loop, daemon=True, name="cursor-hider-watcher"
        )
        self._thread.start()
        self._is_watching = True
        logger.info("Cursor hider watcher started.")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=1)
        # Never leave the cursor hidden because the manager went away.
        self._show_cursor()
        self._is_watching = False


# Global singleton (mirrors esde_focus_watcher)
cursor_hider_watcher = CursorHiderWatcher()
