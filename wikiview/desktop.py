# -*- coding: utf-8 -*-
"""What the app (app.py) needs of the Windows desktop, through ctypes: to be the only one of its name (only), the icon
beside the clock with its menu (Icon), the windows of the Edge that runs on a profile folder, and a message box."""
import contextlib
import ctypes
import winreg
from ctypes import wintypes as w
from pathlib import Path

from . import icon

NAME = "LLM 위키"
MENU = (("open", "위키 열기"), ("progress", "진행 상황"), ("quit", "종료"))      # (what Icon.wait answers, its label)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
ENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
WM_NULL, WM_CLOSE, WM_CONTEXTMENU, WM_ICON = 0, 0x10, 0x7B, 0x8001      # WM_ICON: this module's own (WM_APP + 1)
NIN_SELECT, NIN_KEYSELECT = 0x400, 0x401
NIM_ADD, NIM_DELETE, NIM_SETVERSION = 0, 2, 4
FOREVER = WAIT_FAILED = 0xFFFFFFFF


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", WNDPROC), ("class_extra", ctypes.c_int), ("window_extra", ctypes.c_int),
                ("instance", w.HINSTANCE), ("icon", w.HICON), ("cursor", w.HANDLE), ("background", w.HBRUSH),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("hwnd", w.HWND), ("id", w.UINT), ("flags", w.UINT), ("message", w.UINT),
                ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD), ("state_mask", w.DWORD),
                ("info", w.WCHAR * 256), ("version", w.UINT), ("info_title", w.WCHAR * 64), ("info_flags", w.DWORD),
                ("guid", ctypes.c_byte * 16), ("balloon", w.HICON)]


def _functions(dll, table):
    """The functions of a DLL with their types: without them ctypes cuts a handle to 32 bits."""
    lib = ctypes.WinDLL(dll, use_last_error=True)
    for name, (result, *args) in table.items():
        f = getattr(lib, name)
        f.restype, f.argtypes = result, args
    return lib


k32 = _functions("kernel32", {
    "CreateEventW": (w.HANDLE, w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR),
    "CreateMutexW": (w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR),
    "SetEvent": (w.BOOL, w.HANDLE), "CloseHandle": (w.BOOL, w.HANDLE),
    "GetModuleHandleW": (w.HMODULE, w.LPCWSTR)})
s32 = _functions("shell32", {"Shell_NotifyIconW": (w.BOOL, w.DWORD, ctypes.POINTER(NOTIFYICONDATA))})
u32 = _functions("user32", {
    "AllowSetForegroundWindow": (w.BOOL, w.DWORD), "SetForegroundWindow": (w.BOOL, w.HWND),
    "RegisterClassW": (w.ATOM, ctypes.POINTER(WNDCLASS)), "UnregisterClassW": (w.BOOL, w.LPCWSTR, w.HINSTANCE),
    "RegisterWindowMessageW": (w.UINT, w.LPCWSTR), "DestroyWindow": (w.BOOL, w.HWND),
    "CreateWindowExW": (w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4, w.HWND, w.HMENU,
                        w.HINSTANCE, w.LPVOID),
    "DefWindowProcW": (LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM),
    "MsgWaitForMultipleObjectsEx": (w.DWORD, w.DWORD, ctypes.POINTER(w.HANDLE), w.DWORD, w.DWORD, w.DWORD),
    "PeekMessageW": (w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT),
    "TranslateMessage": (w.BOOL, ctypes.POINTER(w.MSG)), "DispatchMessageW": (LRESULT, ctypes.POINTER(w.MSG)),
    "PostMessageW": (w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM),
    "CreateIconFromResourceEx": (w.HICON, ctypes.c_char_p, w.DWORD, w.BOOL, w.DWORD, *[ctypes.c_int] * 2, w.UINT),
    "DestroyIcon": (w.BOOL, w.HICON), "GetSystemMetrics": (ctypes.c_int, ctypes.c_int),
    "SetProcessDpiAwarenessContext": (w.BOOL, w.HANDLE),
    "CreatePopupMenu": (w.HMENU,), "DestroyMenu": (w.BOOL, w.HMENU),
    "AppendMenuW": (w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR),
    "SetMenuDefaultItem": (w.BOOL, w.HMENU, w.UINT, w.UINT),
    "TrackPopupMenuEx": (w.BOOL, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, w.HWND, w.LPVOID),
    "FindWindowExW": (w.HWND, w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR), "EnumWindows": (w.BOOL, ENUMPROC, w.LPARAM),
    "GetWindowThreadProcessId": (w.DWORD, w.HWND, ctypes.POINTER(w.DWORD)), "IsWindowVisible": (w.BOOL, w.HWND),
    "GetClassNameW": (ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int), "GetWindow": (w.HWND, w.HWND, w.UINT),
    "SetPropW": (w.BOOL, w.HWND, w.LPCWSTR, w.HANDLE), "GetPropW": (w.HANDLE, w.HWND, w.LPCWSTR),
    "MonitorFromRect": (w.HMONITOR, ctypes.POINTER(w.RECT), w.DWORD),
    "IsIconic": (w.BOOL, w.HWND), "ShowWindowAsync": (w.BOOL, w.HWND, ctypes.c_int),
    "MessageBoxW": (ctypes.c_int, w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT)})


@contextlib.contextmanager
def only(name):
    """The event that a later start of this name sets, for Icon.wait. None: this is the later start, the one that runs
    has been told, and it may come to the front (Windows gives that right to the program the user started last)."""
    event = k32.CreateEventW(None, False, False, name + "-open")   # before the mutex: who meets the mutex meets it too
    ctypes.set_last_error(0)
    mutex = k32.CreateMutexW(None, False, name)
    late = ctypes.get_last_error() == 183       # ERROR_ALREADY_EXISTS
    try:
        if not (event and mutex):
            raise ctypes.WinError(ctypes.get_last_error())
        if late:
            u32.AllowSetForegroundWindow(0xFFFFFFFF)        # any process: the one that runs may have no window yet
            k32.SetEvent(event)
        yield None if late else event
    finally:
        for handle in filter(None, (mutex, event)):
            k32.CloseHandle(handle)


class Icon:
    """The icon beside the clock, on the thread that makes it and waits: `with Icon() as icon: icon.wait(...)`."""

    def __enter__(self):
        u32.SetProcessDpiAwarenessContext(-4)       # per monitor; pythonw.exe does not say it for itself
        self._asked, self._proc = [], WNDPROC(self._message)
        self._restarted = u32.RegisterWindowMessageW("TaskbarCreated")      # Explorer has started again
        self._class = WNDCLASS(proc=self._proc, instance=k32.GetModuleHandleW(None), name="llm-wiki-icon")
        size = u32.GetSystemMetrics(49)             # SM_CXSMICON
        bits = icon.image(size)
        # a window of its own, never shown: a message-only one does not hear of a new taskbar
        self._hwnd = u32.RegisterClassW(self._class) and u32.CreateWindowExW(
            0, self._class.name, NAME, 0, 0, 0, 0, 0, None, None, self._class.instance, None)
        self._picture = u32.CreateIconFromResourceEx(bits, len(bits), True, 0x30000, size, size, 0)
        if not (self._hwnd and self._picture):
            raise ctypes.WinError(ctypes.get_last_error())
        # message, icon, tip, and to show the tip
        self._data = NOTIFYICONDATA(size=ctypes.sizeof(NOTIFYICONDATA), hwnd=self._hwnd, id=1, flags=1 | 2 | 4 | 0x80,
                                    message=WM_ICON, icon=self._picture, tip=NAME, version=4)
        self._show()
        return self

    def __exit__(self, *_error):
        s32.Shell_NotifyIconW(NIM_DELETE, self._data)
        u32.DestroyWindow(self._hwnd)
        u32.UnregisterClassW(self._class.name, self._class.instance)
        u32.DestroyIcon(self._picture)

    def wait(self, event, milliseconds):
        """What was asked for, as words of MENU, once there is something: by the icon, or by `event` ("open"). An empty
        list when the time is over, or for nothing."""
        # any input, also what was seen before and not taken
        got = u32.MsgWaitForMultipleObjectsEx(1, w.HANDLE(event), milliseconds, 0x4FF, 4)
        if got == WAIT_FAILED:
            raise ctypes.WinError(ctypes.get_last_error())
        if got == 0:
            self._asked.append("open")
        message = w.MSG()
        while u32.PeekMessageW(message, None, 0, 0, 1):
            u32.TranslateMessage(message)
            u32.DispatchMessageW(message)
        asked, self._asked = self._asked, []
        return asked

    def _show(self):
        s32.Shell_NotifyIconW(NIM_ADD, self._data)          # it fails while there is no taskbar; its start is told
        s32.Shell_NotifyIconW(NIM_SETVERSION, self._data)

    def _message(self, hwnd, message, wparam, lparam):
        if message == WM_ICON and lparam & 0xFFFF in (NIN_SELECT, NIN_KEYSELECT):
            self._asked.append("open")
        elif message == WM_ICON and lparam & 0xFFFF == WM_CONTEXTMENU:
            self._choose(ctypes.c_short(wparam).value, ctypes.c_short(wparam >> 16).value)
        elif message == self._restarted:
            self._show()
        else:
            return u32.DefWindowProcW(hwnd, message, wparam, lparam)
        return 0

    def _choose(self, x, y):
        menu = u32.CreatePopupMenu()
        for number, (_word, label) in enumerate(MENU, 1):
            u32.AppendMenuW(menu, 0, number, label)
        u32.SetMenuDefaultItem(menu, 1, 0)
        u32.SetForegroundWindow(self._hwnd)         # else a click beside the menu does not close it
        number = u32.TrackPopupMenuEx(menu, 0x100, x, y, self._hwnd, None)      # TPM_RETURNCMD
        u32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        u32.DestroyMenu(menu)
        if number:
            self._asked.append(MENU[number - 1][0])


# ---------- the windows of an Edge

def edge():
    """The path of Edge, or None."""
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with contextlib.suppress(OSError):
            path = winreg.QueryValue(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe")
            if Path(path).is_file():
                return path
    return None


def windows(profile):
    """The windows on the screen of the Edge that runs on the folder `profile`, the front one first. Edge itself finds
    it by the same mark: a hidden window with the folder as its title."""
    pid, owner, out = w.DWORD(), w.DWORD(), []
    hidden = u32.FindWindowExW(-3, None, "Chrome_MessageWindow", str(profile))      # below HWND_MESSAGE
    u32.GetWindowThreadProcessId(hidden, pid)
    name = ctypes.create_unicode_buffer(64)

    @ENUMPROC
    def each(hwnd, _):
        u32.GetWindowThreadProcessId(hwnd, owner)
        if owner.value == pid.value and u32.IsWindowVisible(hwnd) and not u32.GetWindow(hwnd, 4):       # GW_OWNER
            u32.GetClassNameW(hwnd, name, len(name))
            if name.value.startswith("Chrome_WidgetWin"):
                out.append(hwnd)
        return True
    if pid.value:
        u32.EnumWindows(each, 0)
    return out


def mark(hwnd, number):
    """Write a number on a window; it goes away with the window."""
    u32.SetPropW(hwnd, "llm-wiki", number)


def marked(hwnd):
    return u32.GetPropW(hwnd, "llm-wiki")


def front(hwnd, maximize=False):
    if maximize or u32.IsIconic(hwnd):
        u32.ShowWindowAsync(hwnd, 3 if maximize else 9)     # SW_MAXIMIZE, SW_RESTORE
    u32.SetForegroundWindow(hwnd)


def on_a_screen(left, top, right, bottom):
    return bool(u32.MonitorFromRect(w.RECT(left, top, right, bottom), 0))


def close(hwnd):
    """Ask the window to close, as its X does: a page with a text that is not saved asks its reader first."""
    u32.PostMessageW(hwnd, WM_CLOSE, 0, 0)


def say(text):
    """An error in a message box, until it is closed."""
    u32.MessageBoxW(None, text, NAME, 0x10 | 0x10000)       # MB_ICONERROR, MB_SETFOREGROUND
