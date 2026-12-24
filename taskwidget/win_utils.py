"""Windows 11 DWM styling, DPI awareness, Startup folder, single-instance, and tray helpers."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import math
import os
import shutil
import struct
import subprocess
import sys
import threading
import zlib
from pathlib import Path
from typing import Callable

if sys.platform == "win32":
    import winreg
else:
    winreg = None  # type: ignore[assignment]

from .config import APP_NAME, DATA_DIR, ENTRY_PYW, PROJECT_DIR

IS_WINDOWS = sys.platform == "win32"

# Win32 constants
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2

GWL_EXSTYLE = -20
GWLP_HWNDPARENT = -8
GWLP_WNDPROC = -4
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
HWND_BOTTOM = 1
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2

WM_WINDOWPOSCHANGING = 0x0046
WM_SYSCOMMAND = 0x0112
SC_MINIMIZE = 0xF020
GW_OWNER = 4

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SPI_GETWORKAREA = 0x0030

ERROR_ALREADY_EXISTS = 183
STARTUP_SHORTCUT_NAME = f"{APP_NAME}.lnk"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = APP_NAME
ICON_PATH = DATA_DIR / "daypulse.ico"


def _hex_to_colorref(hex_color: str) -> int:
    """Convert '#RRGGBB' to Win32 COLORREF (0x00BBGGRR)."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return 0x0040302A
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return (b << 16) | (g << 8) | r


def enable_dpi_awareness() -> None:
    """Enable sharp per-monitor DPI rendering on Windows 11."""
    if not IS_WINDOWS:
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def get_hwnd(tk_window) -> int:
    """Return the native top-level Win32 HWND for a Tk/Toplevel window."""
    if not IS_WINDOWS:
        return 0
    tk_window.update_idletasks()
    user32 = ctypes.windll.user32
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    wid = wintypes.HWND(tk_window.winfo_id())
    parent = user32.GetParent(wid)
    return int(parent or wid.value or 0)


def apply_win11_window_style(
    tk_window,
    *,
    toolwindow: bool = False,
    rounded: bool = True,
    dark_titlebar: bool = True,
    border_hex: str | None = None,
) -> None:
    """Apply native Windows 11 rounded corners, dark chrome, border color, and toolwindow style."""
    if not IS_WINDOWS:
        return
    try:
        hwnd = get_hwnd(tk_window)
        if not hwnd:
            return
        dwm = ctypes.windll.dwmapi
        user32 = ctypes.windll.user32
        dwm.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        hwnd_arg = wintypes.HWND(hwnd)

        if dark_titlebar:
            val = wintypes.DWORD(1)
            dwm.DwmSetWindowAttribute(
                hwnd_arg, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(val), ctypes.sizeof(val)
            )
        if rounded:
            pref = wintypes.DWORD(DWMWCP_ROUND)
            dwm.DwmSetWindowAttribute(
                hwnd_arg, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
            )
        if border_hex:
            color = wintypes.DWORD(_hex_to_colorref(border_hex))
            dwm.DwmSetWindowAttribute(
                hwnd_arg, DWMWA_BORDER_COLOR, ctypes.byref(color), ctypes.sizeof(color)
            )

        if toolwindow:
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_long.argtypes = [wintypes.HWND, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t

            style = get_long(hwnd_arg, GWL_EXSTYLE)
            new_style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
            if new_style != style:
                set_long(hwnd_arg, GWL_EXSTYLE, new_style)
                user32.SetWindowPos(
                    hwnd_arg, None, 0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED,
                )
    except Exception:
        pass


def get_work_area() -> tuple[int, int, int, int]:
    """Return primary monitor work area (left, top, right, bottom) excluding taskbar."""
    if not IS_WINDOWS:
        return (0, 0, 1280, 720)
    try:
        rect = wintypes.RECT()
        ok = ctypes.windll.user32.SystemParametersInfoW(
            SPI_GETWORKAREA, 0, ctypes.byref(rect), 0
        )
        if ok:
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
    except Exception:
        pass
    return (0, 0, 1280, 720)


def get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return combined multi-monitor bounds (left, top, right, bottom)."""
    if not IS_WINDOWS:
        return (0, 0, 1280, 720)
    try:
        user32 = ctypes.windll.user32
        x = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
        y = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
        w = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        h = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        if w > 0 and h > 0:
            return (x, y, x + w, y + h)
    except Exception:
        pass
    return get_work_area()


def clamp_to_virtual_screen(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """Ensure the widget stays reachable on the visible desktop across monitor changes."""
    left, top, right, bottom = get_virtual_screen_bounds()
    margin = 48
    min_x = left - width + margin
    max_x = right - margin
    min_y = top
    max_y = bottom - margin
    cx = max(min_x, min(x, max_x))
    cy = max(min_y, min(y, max_y))
    return (int(cx), int(cy))


def acquire_single_instance(mutex_name: str):
    """Acquire a Windows named mutex to prevent duplicate widget instances.

    Returns the mutex handle (keep alive until exit), or None if another instance is running.
    """
    if not IS_WINDOWS:
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, mutex_name)
        if not handle:
            return True
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None
        return handle
    except Exception:
        return True


def play_subtle_sound() -> None:
    """Play a gentle Windows notification sound without blocking."""
    if not IS_WINDOWS:
        return
    try:
        import winsound

        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        pass


def open_folder(path: Path | str) -> None:
    """Open a folder in Windows Explorer."""
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    if IS_WINDOWS:
        os.startfile(str(target))  # type: ignore[attr-defined]


# ---- Desktop-Layer Pinning (stays ONLY on desktop behind Chrome/other apps) ----

def get_shell_desktop_hwnd() -> int:
    """Return the Progman / Shell desktop window HWND used as owner for desktop widgets."""
    if not IS_WINDOWS:
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.GetShellWindow.argtypes = []
        user32.GetShellWindow.restype = wintypes.HWND
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        hwnd = user32.GetShellWindow()
        if hwnd:
            return int(hwnd)
        hwnd = user32.FindWindowW("Progman", None)
        return int(hwnd or 0)
    except Exception:
        return 0


class DesktopWindowPinner:
    """Pins a Tk top-level widget strictly to the Windows 11 desktop layer.

    Uses GWLP_HWNDPARENT = Progman (NOT SetParent) plus a WM_WINDOWPOSCHANGING subclass
    forcing HWND_BOTTOM when Desktop mode is active:
      - Keeps mouse clicks and widget coordinates 100% functional
      - Stays strictly behind Chrome and all other applications
      - Survives Win+D (Show Desktop) because Windows keeps Progman-owned windows visible
      - Automatically re-attaches if explorer.exe restarts
    """

    def __init__(self, tk_window) -> None:
        self._tk_window = tk_window
        self._hwnd: int = 0
        self._owner_hwnd: int = 0
        self._desktop_only: bool = True
        self._old_wndproc: int = 0
        self._new_wndproc_ref = None

    def apply(self, *, desktop_only: bool) -> bool:
        """Apply Desktop-only pinning or release to Always-on-Top mode."""
        self._desktop_only = desktop_only
        if not IS_WINDOWS:
            return False
        try:
            hwnd = get_hwnd(self._tk_window)
            if not hwnd:
                return False
            self._hwnd = hwnd
            user32 = ctypes.windll.user32

            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t
            get_long.argtypes = [wintypes.HWND, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            user32.SetWindowPos.argtypes = [
                wintypes.HWND, wintypes.HWND,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            user32.SetWindowPos.restype = wintypes.BOOL

            self._install_subclass()

            hwnd_arg = wintypes.HWND(hwnd)
            if desktop_only:
                shell_hwnd = get_shell_desktop_hwnd()
                self._owner_hwnd = shell_hwnd
                if shell_hwnd:
                    set_long(hwnd_arg, GWLP_HWNDPARENT, shell_hwnd)
                # Ensure toolwindow style (hidden from taskbar & Alt+Tab)
                ex_style = get_long(hwnd_arg, GWL_EXSTYLE)
                new_ex = (ex_style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
                if new_ex != ex_style:
                    set_long(hwnd_arg, GWL_EXSTYLE, new_ex)
                user32.SetWindowPos(
                    hwnd_arg,
                    wintypes.HWND(HWND_BOTTOM),
                    0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                )
            else:
                self._owner_hwnd = 0
                set_long(hwnd_arg, GWLP_HWNDPARENT, 0)
                user32.SetWindowPos(
                    hwnd_arg,
                    wintypes.HWND(HWND_TOPMOST),
                    0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                )
            return True
        except Exception:
            return False

    def ensure_attached(self) -> None:
        """Re-apply bottom desktop layer if explorer.exe restarted or z-order drifted."""
        if not IS_WINDOWS or not self._desktop_only or not self._hwnd:
            return
        try:
            user32 = ctypes.windll.user32
            user32.IsWindow.argtypes = [wintypes.HWND]
            user32.IsWindow.restype = wintypes.BOOL
            shell_hwnd = get_shell_desktop_hwnd()
            if (not self._owner_hwnd) or (not user32.IsWindow(wintypes.HWND(self._owner_hwnd))) or (
                shell_hwnd and shell_hwnd != self._owner_hwnd
            ):
                self.apply(desktop_only=True)
            else:
                user32.SetWindowPos.argtypes = [
                    wintypes.HWND, wintypes.HWND,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
                ]
                user32.SetWindowPos.restype = wintypes.BOOL
                user32.SetWindowPos(
                    wintypes.HWND(self._hwnd),
                    wintypes.HWND(HWND_BOTTOM),
                    0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
        except Exception:
            pass

    def _install_subclass(self) -> None:
        if self._old_wndproc or not self._hwnd:
            return
        user32 = ctypes.windll.user32
        LRESULT = ctypes.c_ssize_t
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

        class WINDOWPOS(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("hwndInsertAfter", wintypes.HWND),
                ("x", ctypes.c_int),
                ("y", ctypes.c_int),
                ("cx", ctypes.c_int),
                ("cy", ctypes.c_int),
                ("flags", wintypes.UINT),
            ]

        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
        user32.CallWindowProcW.argtypes = [
            ctypes.c_void_p, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM
        ]
        user32.CallWindowProcW.restype = LRESULT

        pinner = self

        def _proc(hwnd, msg, wparam, lparam):
            if pinner._desktop_only:
                if msg == WM_WINDOWPOSCHANGING and lparam:
                    wp = WINDOWPOS.from_address(lparam)
                    # Force window strictly to the bottom desktop layer (above Progman).
                    wp.hwndInsertAfter = wintypes.HWND(HWND_BOTTOM)
                    wp.flags &= ~SWP_NOZORDER
                elif msg == WM_SYSCOMMAND and (wparam & 0xFFF0) == SC_MINIMIZE:
                    # Refuse minimization so Win+D keeps the widget on the desktop.
                    return 0
            return user32.CallWindowProcW(
                ctypes.c_void_p(pinner._old_wndproc), hwnd, msg, wparam, lparam
            )

        self._new_wndproc_ref = WNDPROC(_proc)
        new_addr = ctypes.cast(self._new_wndproc_ref, ctypes.c_void_p).value
        old_addr = set_long(wintypes.HWND(self._hwnd), GWLP_WNDPROC, new_addr)
        if old_addr:
            self._old_wndproc = int(old_addr)

    def uninstall(self) -> None:
        if not IS_WINDOWS or not self._hwnd or not self._old_wndproc:
            return
        try:
            user32 = ctypes.windll.user32
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t
            set_long(wintypes.HWND(self._hwnd), GWLP_WNDPROC, self._old_wndproc)
        except Exception:
            pass
        self._old_wndproc = 0
        self._new_wndproc_ref = None


def detach_standalone_window(tk_window) -> None:
    """Ensure Manage & Stats / dialogs behave as normal app windows above Chrome even when widget is desktop-pinned."""
    if not IS_WINDOWS:
        return
    try:
        hwnd = get_hwnd(tk_window)
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        hwnd_arg = wintypes.HWND(hwnd)
        # Clear ownership from desktop-pinned root so this window can float freely above Chrome.
        set_long(hwnd_arg, GWLP_HWNDPARENT, 0)
        ex_style = get_long(hwnd_arg, GWL_EXSTYLE)
        new_ex = (ex_style | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW
        if new_ex != ex_style:
            set_long(hwnd_arg, GWL_EXSTYLE, new_ex)
        user32.SetWindowPos(
            hwnd_arg,
            wintypes.HWND(HWND_NOTOPMOST),
            0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_FRAMECHANGED,
        )
    except Exception:
        pass


# ---- App Icon Generator (pure stdlib, PNG-in-ICO) ----

def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def ensure_app_icon(path: Path = ICON_PATH) -> Path:
    """Generate a crisp 32x32 indigo rounded-square DayPulse icon if missing."""
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    size = 32
    raw_rows = bytearray()
    for y in range(size):
        raw_rows.append(0)  # PNG filter type 0
        for x in range(size):
            # Rounded square SDF
            cx = abs(x - (size - 1) / 2.0) - 9.0
            cy = abs(y - (size - 1) / 2.0) - 9.0
            ox = max(cx, 0.0)
            oy = max(cy, 0.0)
            dist = math.hypot(ox, oy) + min(max(cx, cy), 0.0) - 5.5
            alpha = max(0.0, min(1.0, 0.8 - dist))
            if alpha <= 0.0:
                raw_rows.extend((0, 0, 0, 0))
                continue

            # Subtle gradient indigo -> violet
            t = (x + y) / (2.0 * size)
            r = int(88 + 45 * t)
            g = int(95 + 20 * t)
            b = int(241 - 15 * t)

            # Checkmark stroke in white/emerald
            px, py = x + 0.5, y + 0.5
            # Segment 1: (9.5, 16.5) -> (14.2, 21.2)
            # Segment 2: (14.2, 21.2) -> (23.0, 11.2)
            def seg_dist(ax, ay, bx, by):
                vx, vy = bx - ax, by - ay
                wx, wy = px - ax, py - ay
                proj = max(0.0, min(1.0, (wx * vx + wy * vy) / (vx * vx + vy * vy)))
                return math.hypot(px - (ax + proj * vx), py - (ay + proj * vy))

            d_check = min(seg_dist(9.5, 16.5, 14.2, 21.2), seg_dist(14.2, 21.2, 23.0, 11.2))
            if d_check < 2.2:
                mix = max(0.0, min(1.0, 2.2 - d_check))
                r = int(r * (1 - mix) + 241 * mix)
                g = int(g * (1 - mix) + 248 * mix)
                b = int(b * (1 - mix) + 255 * mix)

            raw_rows.extend((r, g, b, int(alpha * 255)))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), 9)
    png_data = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )
    # Single-image ICO wrapping PNG
    ico_header = struct.pack("<HHH", 0, 1, 1)
    ico_entry = struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(png_data), 22)
    path.write_bytes(ico_header + ico_entry + png_data)
    return path


# ---- Windows Startup (shell:startup) ----

def get_startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def get_startup_shortcut_path() -> Path:
    return get_startup_dir() / STARTUP_SHORTCUT_NAME


def resolve_pythonw_path() -> Path:
    """Find the real pythonw.exe executable, avoiding the WindowsApps Store stub when possible."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and "windowsapps" not in str(exe).lower():
        return exe
    sibling = exe.with_name("pythonw.exe")
    if sibling.exists() and "windowsapps" not in str(sibling).lower():
        return sibling
    local_bin = Path.home() / "AppData" / "Local" / "Python" / "bin" / "pythonw.exe"
    if local_bin.exists():
        return local_bin
    found = shutil.which("pythonw")
    if found:
        return Path(found)
    return sibling if sibling.exists() else exe


def _is_run_key_enabled() -> bool:
    if not IS_WINDOWS or winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(val)
    except OSError:
        return False


def is_startup_enabled() -> bool:
    if _is_run_key_enabled():
        return True
    lnk = get_startup_shortcut_path()
    vbs = get_startup_dir() / f"{APP_NAME}.vbs"
    try:
        return lnk.exists() or vbs.exists()
    except OSError:
        return False


def enable_startup() -> tuple[bool, str]:
    """Register fast silent Windows auto-start via HKCU\\...\\Run (no 60-90s Startup-folder delay).

    Also removes any older shell:startup shortcut so DayPulse only launches once.
    """
    if not IS_WINDOWS or winreg is None:
        return False, "Windows Startup is only supported on Windows."
    pythonw = resolve_pythonw_path()
    target_script = ENTRY_PYW
    cmd = f'"{pythonw}" "{target_script}"'
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
    except OSError as exc:
        return False, f"Failed to register startup entry: {exc}"

    # Remove older shell:startup copies so we don't wait for the delayed Startup folder.
    for candidate in (get_startup_shortcut_path(), get_startup_dir() / f"{APP_NAME}.vbs"):
        try:
            if candidate.exists():
                candidate.unlink()
        except OSError:
            pass
    return True, "Startup enabled (launches fast at sign-in via Windows Run key)."


def disable_startup() -> tuple[bool, str]:
    """Remove DayPulse from both HKCU\\...\\Run and shell:startup."""
    removed = False
    if IS_WINDOWS and winreg is not None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, RUN_REG_NAME)
                removed = True
        except FileNotFoundError:
            pass
        except OSError as exc:
            return False, str(exc)

    for candidate in (get_startup_shortcut_path(), get_startup_dir() / f"{APP_NAME}.vbs"):
        try:
            if candidate.exists():
                candidate.unlink()
                removed = True
        except OSError as exc:
            return False, str(exc)
    if removed:
        return True, "Startup disabled."
    return True, "Startup was already disabled."


# ---- Pure-ctypes System Tray Icon ----

class TrayIcon:
    """Lightweight Windows notification-area icon with zero third-party dependencies."""

    WM_TRAY = 0x8000 + 42
    WM_COMMAND = 0x0111
    WM_DESTROY = 0x0002
    WM_RBUTTONUP = 0x0205
    WM_LBUTTONDBLCLK = 0x0203
    WM_LBUTTONUP = 0x0202

    NIM_ADD = 0x00000000
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    TPM_RIGHTBUTTON = 0x0002
    TPM_NONOTIFY = 0x0080
    TPM_RETURNCMD = 0x0100

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x00000010
    IDI_APPLICATION = 32512

    CMD_SHOW = 1001
    CMD_MANAGE = 1002
    CMD_ADD = 1003
    CMD_EXIT = 1004

    def __init__(
        self,
        tooltip: str,
        on_toggle_widget: Callable[[], None],
        on_open_manage: Callable[[], None],
        on_add_task: Callable[[], None],
        on_exit: Callable[[], None],
    ) -> None:
        self.tooltip = tooltip
        self.on_toggle_widget = on_toggle_widget
        self.on_open_manage = on_open_manage
        self.on_add_task = on_add_task
        self.on_exit = on_exit
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._hicon: int = 0
        self._wndproc_ref = None
        self._started = False

    def start(self) -> None:
        if not IS_WINDOWS or self._started:
            return
        self._started = True
        self._thread = threading.Thread(target=self._run, name="DayPulseTray", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if not IS_WINDOWS or not self._hwnd:
            return
        try:
            user32 = ctypes.windll.user32
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostMessageW(wintypes.HWND(self._hwnd), self.WM_DESTROY, 0, 0)
        except Exception:
            pass

    def _run(self) -> None:
        try:
            user32 = ctypes.windll.user32
            shell32 = ctypes.windll.shell32
            kernel32 = ctypes.windll.kernel32

            LRESULT = ctypes.c_ssize_t
            WPARAM = ctypes.c_size_t
            LPARAM = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            class NOTIFYICONDATAW(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT),
                    ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128),
                    ("dwState", wintypes.DWORD),
                    ("dwStateMask", wintypes.DWORD),
                    ("szInfo", wintypes.WCHAR * 256),
                    ("uVersion", wintypes.UINT),
                    ("szInfoTitle", wintypes.WCHAR * 64),
                    ("dwInfoFlags", wintypes.DWORD),
                    ("guidItem", ctypes.c_byte * 16),
                    ("hBalloonIcon", wintypes.HICON),
                ]

            user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
            user32.DefWindowProcW.restype = LRESULT
            user32.LoadImageW.argtypes = [
                wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
            user32.LoadIconW.restype = wintypes.HICON
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            ]
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
            user32.RegisterClassW.restype = wintypes.ATOM
            user32.CreatePopupMenu.argtypes = []
            user32.CreatePopupMenu.restype = wintypes.HMENU
            user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
            user32.AppendMenuW.restype = wintypes.BOOL
            user32.DestroyMenu.argtypes = [wintypes.HMENU]
            user32.DestroyMenu.restype = wintypes.BOOL
            user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            user32.GetCursorPos.restype = wintypes.BOOL
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.restype = wintypes.BOOL
            user32.DestroyWindow.argtypes = [wintypes.HWND]
            user32.DestroyWindow.restype = wintypes.BOOL
            user32.TrackPopupMenu.argtypes = [
                wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
            ]
            user32.TrackPopupMenu.restype = wintypes.BOOL
            user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            user32.GetMessageW.restype = wintypes.BOOL
            user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.TranslateMessage.restype = wintypes.BOOL
            user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            user32.DispatchMessageW.restype = LRESULT
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
            shell32.Shell_NotifyIconW.restype = wintypes.BOOL

            nid_ref: list[NOTIFYICONDATAW] = []

            def _show_menu(hwnd: int) -> None:
                menu = user32.CreatePopupMenu()
                user32.AppendMenuW(menu, self.MF_STRING, self.CMD_SHOW, "Show / Hide Widget")
                user32.AppendMenuW(menu, self.MF_STRING, self.CMD_ADD, "New Task...")
                user32.AppendMenuW(menu, self.MF_STRING, self.CMD_MANAGE, "Manage && Stats...")
                user32.AppendMenuW(menu, self.MF_SEPARATOR, 0, None)
                user32.AppendMenuW(menu, self.MF_STRING, self.CMD_EXIT, "Exit DayPulse")

                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                cmd = user32.TrackPopupMenu(
                    menu,
                    self.TPM_RIGHTBUTTON | self.TPM_RETURNCMD | self.TPM_NONOTIFY,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
                user32.DestroyMenu(menu)
                if cmd == self.CMD_SHOW:
                    self.on_toggle_widget()
                elif cmd == self.CMD_ADD:
                    self.on_add_task()
                elif cmd == self.CMD_MANAGE:
                    self.on_open_manage()
                elif cmd == self.CMD_EXIT:
                    self.on_exit()

            def _wndproc(hwnd, msg, wparam, lparam):
                if msg == self.WM_TRAY:
                    event = lparam & 0xFFFF
                    if event == self.WM_RBUTTONUP:
                        _show_menu(hwnd)
                        return 0
                    if event in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                        self.on_toggle_widget()
                        return 0
                elif msg == self.WM_DESTROY:
                    if nid_ref:
                        shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(nid_ref[0]))
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = WNDPROC(_wndproc)
            hinst = kernel32.GetModuleHandleW(None)
            class_name = "DayPulseTrayMsgWindow"

            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            user32.RegisterClassW(ctypes.byref(wc))

            hwnd = user32.CreateWindowExW(
                0, class_name, APP_NAME, 0, 0, 0, 0, 0, 0, 0, hinst, None
            )
            if not hwnd:
                return
            self._hwnd = int(hwnd)

            icon_path = ensure_app_icon()
            hicon = user32.LoadImageW(
                0, str(icon_path), self.IMAGE_ICON, 16, 16, self.LR_LOADFROMFILE
            )
            if not hicon:
                hicon = user32.LoadIconW(0, ctypes.c_void_p(self.IDI_APPLICATION))
            self._hicon = int(hicon or 0)

            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
            nid.uCallbackMessage = self.WM_TRAY
            nid.hIcon = hicon
            nid.szTip = self.tooltip[:127]
            nid_ref.append(nid)
            shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid))

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass
