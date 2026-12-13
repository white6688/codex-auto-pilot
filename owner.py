"""Resolve Codex writer ownership with Windows Restart Manager, without modifying locks."""

import ctypes as c
from ctypes import wintypes as w

import psutil


class UniqueProcess(c.Structure):
    _fields_ = [("pid", w.DWORD), ("started", w.FILETIME)]


class Info(c.Structure):
    _fields_ = [
        ("process", UniqueProcess),
        ("name", w.WCHAR * 256),
        ("service", w.WCHAR * 64),
        ("kind", w.DWORD),
        ("status", w.DWORD),
        ("session", w.DWORD),
        ("restartable", w.BOOL),
    ]


def writer_present(path):
    if not path.exists():
        return False
    rm = c.WinDLL("rstrtmgr.dll", winmode=0x800)
    handle = w.DWORD()
    key = c.create_unicode_buffer(33)
    if rm.RmStartSession(c.byref(handle), 0, key):
        raise OSError("Restart Manager unavailable")
    try:
        files = (w.LPCWSTR * 1)(str(path))
        if rm.RmRegisterResources(handle, 1, files, 0, None, 0, None):
            raise OSError("Cannot inspect lock")
        needed = w.UINT()
        count = w.UINT(32)
        reason = w.DWORD()
        entries = (Info * count.value)()
        if rm.RmGetList(
            handle, c.byref(needed), c.byref(count), entries, c.byref(reason)
        ):
            raise OSError("Cannot inspect lock owner")
        for row in entries[: count.value]:
            try:
                process = psutil.Process(row.process.pid)
                if (
                    process.name().lower() == "codex.exe"
                    and "app-server" in process.cmdline()
                ):
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False
    finally:
        rm.RmEndSession(handle)
