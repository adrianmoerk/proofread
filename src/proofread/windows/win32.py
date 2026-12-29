"""Win32 ctypes helpers: active window, clipboard with secret detection, SendInput, hotkeys, tray."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import os
from pathlib import Path
import struct
import sys
import time
from typing import Callable

from ..desktop.windows import _SECRET_APPS, _TERMINALS

# Password managers register these clipboard formats so clipboard tools skip secrets.
SECRET_FORMATS = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "Clipboard Viewer Ignore",
    "CanIncludeInClipboardHistory",
)

_WIN_TERMINALS = _TERMINALS | {
    "cmd",
    "cmd.exe",
    "conhost",
    "conhost.exe",
    "mintty",
    "mintty.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "wezterm-gui",
    "wezterm-gui.exe",
    "windowsterminal",
    "windowsterminal.exe",
    "alacritty.exe",
    "kitty.exe",
    "hyper.exe",
    "tabby.exe",
}

# Win32 constants
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_HOTKEY = 0x0312
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_RBUTTONUP = 0x0205
WM_LBUTTONDBLCLK = 0x0203

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_LWIN = 0x5B
VK_RWIN = 0x5C

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIIF_INFO = 0x00000001
NIIF_WARNING = 0x00000002

TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RIGHTBUTTON = 0x0002
MF_STRING = 0x0000
MF_GRAYED = 0x0001
MF_CHECKED = 0x0008
MF_SEPARATOR = 0x0800


@dataclass(frozen=True)
class WinWindow:
    hwnd: int = 0
    exe_name: str = ""
    title: str = ""

    @property
    def is_terminal(self) -> bool:
        name = self.exe_name.lower()
        stem = name[:-4] if name.endswith(".exe") else name
        return name in _WIN_TERMINALS or stem in _WIN_TERMINALS or "terminal" in stem

    def is_secret(self, also: tuple[str, ...] = ()) -> bool:
        haystack = f"{self.exe_name} {self.title}".lower()
        return bool(haystack.strip()) and any(
            token and token in haystack for token in (*_SECRET_APPS, *also)
        )


def enable_dpi_awareness() -> None:
    """Ask Windows for crisp Per-Monitor V2 DPI scaling before creating any Tk window."""
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def is_windows_dark_mode() -> bool:
    """Return True if Windows apps are configured to use Dark Mode."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return int(value) == 0
    except OSError:
        return False


def create_single_instance_mutex(name: str = "Local\\ProofreadWindowsSingleInstance") -> int | None:
    """Acquire a named Win32 mutex. Returns handle, or None if another instance is running."""
    if sys.platform != "win32":
        return 1
    ERROR_ALREADY_EXISTS = 183
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return None
    return int(handle)


def get_foreground_window() -> WinWindow:
    """Return metadata for the currently focused Windows window."""
    if sys.platform != "win32":
        return WinWindow()
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return WinWindow()

    length = user32.GetWindowTextLengthW(hwnd)
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value

    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe_name = ""
    if pid.value:
        proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if proc:
            try:
                size = wt.DWORD(1024)
                path_buf = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(proc, 0, path_buf, ctypes.byref(size)):
                    exe_name = Path(path_buf.value).name
            finally:
                kernel32.CloseHandle(proc)
    return WinWindow(hwnd=hwnd, exe_name=exe_name, title=title)


def focus_window(hwnd: int, timeout_s: float = 0.4) -> bool:
    """Bring `hwnd` back to the foreground and wait briefly for focus to settle."""
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if int(user32.GetForegroundWindow() or 0) == hwnd:
            return True
        time.sleep(0.015)
    return int(user32.GetForegroundWindow() or 0) == hwnd


class WindowsClipboard:
    """Thread-safe Win32 clipboard wrapper with password-manager secret detection."""

    def __init__(self) -> None:
        self._user32 = ctypes.windll.user32 if sys.platform == "win32" else None
        self._kernel32 = ctypes.windll.kernel32 if sys.platform == "win32" else None
        self._secret_formats: list[int] = []
        if self._user32 is not None:
            self._kernel32.GlobalAlloc.restype = ctypes.c_void_p
            self._kernel32.GlobalLock.restype = ctypes.c_void_p
            self._kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            self._kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            self._user32.GetClipboardData.restype = ctypes.c_void_p
            self._user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
            self._user32.SetClipboardData.restype = ctypes.c_void_p
            self._secret_formats = [
                int(self._user32.RegisterClipboardFormatW(name)) for name in SECRET_FORMATS
            ]

    def _open(self, retries: int = 12) -> bool:
        assert self._user32 is not None
        for _ in range(retries):
            if self._user32.OpenClipboard(None):
                return True
            time.sleep(0.012)
        return False

    def sequence_number(self) -> int:
        if self._user32 is None:
            return 0
        return int(self._user32.GetClipboardSequenceNumber())

    def is_secret(self) -> bool:
        """True if a password manager marked the current clipboard entry as concealed."""
        if self._user32 is None:
            return False
        # ExcludeClipboardContentFromMonitorProcessing & Clipboard Viewer Ignore: presence means secret.
        # CanIncludeInClipboardHistory: DWORD == 0 means secret.
        for idx, fmt in enumerate(self._secret_formats):
            if not fmt or not self._user32.IsClipboardFormatAvailable(fmt):
                continue
            if idx < 2:
                return True
            # Check CanIncludeInClipboardHistory value == 0
            if self._open(retries=4):
                try:
                    handle = self._user32.GetClipboardData(fmt)
                    if handle:
                        ptr = self._kernel32.GlobalLock(handle)
                        if ptr:
                            try:
                                val = ctypes.c_uint32.from_address(ptr).value
                                if val == 0:
                                    return True
                            finally:
                                self._kernel32.GlobalUnlock(handle)
                finally:
                    self._user32.CloseClipboard()
        return False

    def get_text(self) -> str | None:
        """Return clipboard Unicode text, or None if unavailable/non-text."""
        if self._user32 is None or self._kernel32 is None:
            return None
        if not self._user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        if not self._open():
            return None
        try:
            handle = self._user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            ptr = self._kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                self._kernel32.GlobalUnlock(handle)
        finally:
            self._user32.CloseClipboard()

    def set_text(self, text: str) -> bool:
        """Write Unicode text to the clipboard."""
        if self._user32 is None or self._kernel32 is None:
            return False
        encoded = (text + "\0").encode("utf-16-le")
        if not self._open():
            return False
        try:
            self._user32.EmptyClipboard()
            hmem = self._kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not hmem:
                return False
            ptr = self._kernel32.GlobalLock(hmem)
            if not ptr:
                self._kernel32.GlobalFree(ctypes.c_void_p(hmem))
                return False
            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                self._kernel32.GlobalUnlock(hmem)
            if not self._user32.SetClipboardData(CF_UNICODETEXT, hmem):
                self._kernel32.GlobalFree(ctypes.c_void_p(hmem))
                return False
            return True
        finally:
            self._user32.CloseClipboard()


def _build_key_input(vk: int, *, keyup: bool = False):
    import ctypes.wintypes as wt

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("_pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]

    flags = KEYEVENTF_KEYUP if keyup else 0
    return INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=flags)))


def send_ctrl_key(char: str) -> None:
    """Release any currently held modifiers and send Ctrl+<char> via Win32 SendInput."""
    if sys.platform != "win32":
        return
    vk = ord(char.upper())
    user32 = ctypes.windll.user32
    # Release Alt/Shift/Win/Ctrl first so a still-held hotkey modifier doesn't interfere.
    events = [
        _build_key_input(mod, keyup=True)
        for mod in (VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN, VK_CONTROL)
    ]
    events.extend(
        [
            _build_key_input(VK_CONTROL, keyup=False),
            _build_key_input(vk, keyup=False),
            _build_key_input(vk, keyup=True),
            _build_key_input(VK_CONTROL, keyup=True),
        ]
    )
    arr = (type(events[0]) * len(events))(*events)
    user32.SendInput(len(events), ctypes.byref(arr), ctypes.sizeof(events[0]))


def wait_modifiers_released(timeout_s: float = 0.6) -> None:
    """Wait until the user lets go of Ctrl/Alt/Shift/Win after pressing a global shortcut."""
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        held = any(
            user32.GetAsyncKeyState(vk) & 0x8000
            for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN)
        )
        if not held:
            return
        time.sleep(0.015)


def make_default_ico_bytes() -> bytes:
    """Generate a clean 32x32 green checkmark-badge ICO in memory (zero external assets needed)."""
    w, h = 32, 32
    pixels = bytearray(w * h * 4)

    def set_px(x: int, y: int, r: int, g: int, b: int, a: int = 255) -> None:
        if 0 <= x < w and 0 <= y < h:
            # BMP inside ICO is stored bottom-to-top in BGRA order
            row = h - 1 - y
            idx = (row * w + x) * 4
            pixels[idx : idx + 4] = bytes((b, g, r, a))

    # Rounded dark-green circle with a crisp white checkmark
    cx, cy = 15.5, 15.5
    for y in range(h):
        for x in range(w):
            dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            if dist <= 14.2:
                set_px(x, y, 20, 108, 46, 255)
            elif dist <= 15.0:
                alpha = max(0, min(255, int((15.0 - dist) * 255)))
                set_px(x, y, 20, 108, 46, alpha)

    # Checkmark stroke: (8, 16) -> (13, 21) -> (23, 11)
    def draw_thick_line(x0: float, y0: float, x1: float, y1: float, radius: float = 1.65) -> None:
        steps = 40
        for i in range(steps + 1):
            t = i / steps
            px = x0 + (x1 - x0) * t
            py = y0 + (y1 - y0) * t
            for yy in range(int(py - radius - 1), int(py + radius + 2)):
                for xx in range(int(px - radius - 1), int(px + radius + 2)):
                    if (xx - px) ** 2 + (yy - py) ** 2 <= radius**2:
                        set_px(xx, yy, 255, 255, 255, 255)

    draw_thick_line(8.5, 16.5, 13.5, 21.5)
    draw_thick_line(13.5, 21.5, 23.5, 10.5)

    # BITMAPINFOHEADER (40 bytes) + XOR pixels + AND mask (all zeros, 32*4 = 128 bytes)
    and_mask = bytes(((w + 31) // 32) * 4 * h)
    bih = struct.pack(
        "<IiiHHIIiiII",
        40,  # biSize
        w,
        h * 2,  # height includes AND mask
        1,  # planes
        32,  # bpp
        0,  # BI_RGB
        len(pixels) + len(and_mask),
        0,
        0,
        0,
        0,
    )
    image_data = bih + bytes(pixels) + and_mask
    ico_header = struct.pack("<HHH", 0, 1, 1)
    ico_entry = struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(image_data), 6 + 16)
    return ico_header + ico_entry + image_data


def assign_process_to_kill_on_close_job(pid: int) -> int | None:
    """Attach a child process to a Win32 Job Object so it dies automatically if we crash."""
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ("r", "w", "o", "rt", "wt", "ot")]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    JobObjectExtendedLimitInformation = 9
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    kernel32.SetInformationJobObject(
        ctypes.c_void_p(job),
        JobObjectExtendedLimitInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_TERMINATE = 0x0001
    proc = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
    if proc:
        kernel32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(proc))
        kernel32.CloseHandle(ctypes.c_void_p(proc))
    return int(job)


@dataclass(frozen=True)
class TrayMenuItem:
    id: int
    label: str
    enabled: bool = True
    checked: bool = False
    separator: bool = False


class Win32TrayAndHotkeys:
    """Hidden Win32 message window owning global hotkeys and the system tray icon."""

    def __init__(
        self,
        *,
        tooltip: str,
        icon_path: Path,
        on_hotkey: Callable[[int], None],
        build_menu: Callable[[], list[TrayMenuItem]],
        on_menu: Callable[[int], None],
    ) -> None:
        self._tooltip = tooltip
        self._icon_path = icon_path
        self._on_hotkey = on_hotkey
        self._build_menu = build_menu
        self._on_menu = on_menu
        self._hwnd: int = 0
        self._hicon: int = 0
        self._hotkeys: list[int] = []
        self._wndproc_ref = None

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        if sys.platform != "win32" or not self._hwnd:
            return False
        ok = bool(ctypes.windll.user32.RegisterHotKey(self._hwnd, hotkey_id, modifiers, vk))
        if ok:
            self._hotkeys.append(hotkey_id)
        return ok

    def show_balloon(self, title: str, text: str, *, warning: bool = False) -> None:
        if sys.platform != "win32" or not self._hwnd:
            return
        nid = self._make_nid(NIF_INFO)
        nid.szInfoTitle = title[:63]
        nid.szInfo = text[:255]
        nid.dwInfoFlags = NIIF_WARNING if warning else NIIF_INFO
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def set_tooltip(self, tooltip: str) -> None:
        self._tooltip = tooltip
        if sys.platform != "win32" or not self._hwnd:
            return
        nid = self._make_nid(NIF_TIP)
        nid.szTip = tooltip[:127]
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def stop(self) -> None:
        if sys.platform != "win32" or not self._hwnd:
            return
        ctypes.windll.user32.PostMessageW(self._hwnd, WM_DESTROY, 0, 0)

    def _make_nid(self, flags: int):
        import ctypes.wintypes as wt

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD),
                ("hWnd", wt.HWND),
                ("uID", wt.UINT),
                ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT),
                ("hIcon", wt.HICON),
                ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD),
                ("dwStateMask", wt.DWORD),
                ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT),
                ("szInfoTitle", wt.WCHAR * 64),
                ("dwInfoFlags", wt.DWORD),
            ]

        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = self._tooltip[:127]
        return nid

    def _show_context_menu(self) -> None:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            for item in self._build_menu():
                if item.separator:
                    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                else:
                    flags = MF_STRING
                    if not item.enabled:
                        flags |= MF_GRAYED
                    if item.checked:
                        flags |= MF_CHECKED
                    user32.AppendMenuW(menu, flags, item.id, item.label)
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self._hwnd)
            cmd = user32.TrackPopupMenu(
                menu,
                TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | 0x0100,  # TPM_RETURNCMD
                pt.x,
                pt.y,
                0,
                self._hwnd,
                None,
            )
            if cmd:
                self._on_menu(int(cmd))
        finally:
            user32.DestroyMenu(menu)

    def create(self) -> None:
        """Create the hidden message window and add the tray icon."""
        if sys.platform != "win32":
            return
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

        def wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_HOTKEY:
                self._on_hotkey(int(wparam))
                return 0
            if msg == WM_TRAY:
                if lparam == WM_RBUTTONUP:
                    self._show_context_menu()
                    return 0
                if lparam == WM_LBUTTONDBLCLK:
                    self._on_menu(100)  # default double-click action
                    return 0
            if msg == WM_DESTROY:
                for hk_id in self._hotkeys:
                    user32.UnregisterHotKey(hwnd, hk_id)
                self._hotkeys.clear()
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._make_nid(0)))
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        self._wndproc_ref = WNDPROC(wndproc)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wt.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON),
                ("hCursor", wt.HICON),
                ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR),
            ]

        hinstance = kernel32.GetModuleHandleW(None)
        class_name = f"ProofreadTrayWindow_{os.getpid()}"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        user32.CreateWindowExW.restype = wt.HWND
        self._hwnd = int(
            user32.CreateWindowExW(
                0, class_name, "proofread", 0, 0, 0, 0, 0, None, None, hinstance, None
            )
        )

        # Load our ICO file
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        LR_DEFAULTSIZE = 0x0040
        user32.LoadImageW.restype = wt.HICON
        self._hicon = int(
            user32.LoadImageW(
                None, str(self._icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
            or 0
        )

        nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def run_loop(self) -> None:
        """Pump Win32 messages until stop() is called."""
        if sys.platform != "win32":
            return
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
