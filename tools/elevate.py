# -*- coding: utf-8 -*-
"""Runs one command as administrator: Windows asks once (UAC), the child runs hidden, and its answer comes back.

Windows starts such a child through a service of its own (ShellExecuteExW with the verb runas), so it gets neither
this process's handles nor its environment. The child is told a named pipe and sends one JSON object there: no file is
left behind, and an administrator's process writes to no place this account could have turned into a link."""
import contextlib
import ctypes
import json
import os
import subprocess
import threading
from ctypes import wintypes as w
from multiprocessing.connection import Client, Listener

# fMask: NOCLOSEPROCESS (give the process back), NOASYNC (this thread has no message loop), FLAG_NO_UI (no box on an
# error; the prompt itself is still shown)
MASK = 0x00000040 | 0x00000100 | 0x00000400
APARTMENT = 0x2 | 0x4       # COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE, as ShellExecuteExW's page asks
CANCELLED = 1223            # ERROR_CANCELLED: "No" at the prompt
STILL_RUNNING = 0x102       # WAIT_TIMEOUT


class Info(ctypes.Structure):
    """SHELLEXECUTEINFOW."""
    _fields_ = [("cbSize", w.DWORD), ("fMask", w.ULONG), ("hwnd", w.HWND), ("lpVerb", w.LPCWSTR), ("lpFile", w.LPCWSTR),
                ("lpParameters", w.LPCWSTR), ("lpDirectory", w.LPCWSTR), ("nShow", ctypes.c_int),
                ("hInstApp", w.HINSTANCE), ("lpIDList", w.LPVOID), ("lpClass", w.LPCWSTR), ("hkeyClass", w.HKEY),
                ("dwHotKey", w.DWORD), ("hIcon", w.HANDLE), ("hProcess", w.HANDLE)]


def run(argv, verb="runas"):
    """Start argv (its first item a full path) hidden and wait for its end: "done", "declined", or "failed" when Windows
    did not start it. The window in front owns the prompt: without an owner it only blinks in the taskbar."""
    shell32, ole32 = ctypes.WinDLL("shell32", use_last_error=True), ctypes.WinDLL("ole32")
    kernel32, user32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(Info)]
    user32.GetForegroundWindow.restype = w.HWND
    kernel32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel32.CloseHandle.argtypes = [w.HANDLE]
    info = Info(cbSize=ctypes.sizeof(Info), fMask=MASK, hwnd=user32.GetForegroundWindow(), lpVerb=verb, lpFile=argv[0],
                lpParameters=subprocess.list2cmdline(argv[1:]),
                lpDirectory=os.path.dirname(argv[0]))       # not the current one: an administrator sees no mapped drive
    com = ole32.CoInitializeEx(None, APARTMENT)
    try:
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            return "declined" if ctypes.get_last_error() == CANCELLED else "failed"
    finally:
        if com >= 0:
            ole32.CoUninitialize()
    if not info.hProcess:
        return "failed"
    try:
        while kernel32.WaitForSingleObject(info.hProcess, 500) == STILL_RUNNING:    # in slices, so that Ctrl+C works
            pass
    finally:
        kernel32.CloseHandle(info.hProcess)
    return "done"


def ask(argv, verb="runas"):
    """run(argv --answer <pipe>) -> ("done", what the child sent), or ("declined" | "failed", None); a child that ended
    without an answer has failed."""
    sent = []
    with Listener(family="AF_PIPE") as pipe:
        def listen():
            with contextlib.suppress(OSError, EOFError, ValueError), pipe.accept() as child:
                sent.append(json.loads(child.recv_bytes()))
        reader = threading.Thread(target=listen, daemon=True)
        reader.start()
        how = run([*argv, "--answer", pipe.address], verb)
        with contextlib.suppress(OSError):      # ends the wait for a child that never came; no second one is heard
            Client(pipe.address, "AF_PIPE").close()
        reader.join()
    return (how, sent[0]) if sent else ("failed" if how == "done" else how, None)


def answer(address, obj):
    """In the child: send obj. Nobody listening (the asking process is gone) is no error: the work is done."""
    with contextlib.suppress(OSError), Client(address, "AF_PIPE") as asker:
        asker.send_bytes(json.dumps(obj).encode("utf-8"))
