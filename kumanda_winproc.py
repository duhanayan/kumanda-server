"""Cheap process lookups on Windows (standard library ctypes only, no PowerShell).

Finding the League client used to start a PowerShell process every few seconds while the client was closed. These
helpers ask the kernel directly: a Toolhelp32 snapshot lists running processes (name, pid, parent pid) and
QueryFullProcessImageNameW gives one process's executable path. Every function returns None on any failure so the
caller can fall back to the old PowerShell path. Importable on every platform; the Windows calls only run on Windows.
"""

import ctypes
import sys

IS_WINDOWS = sys.platform.startswith("win")

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_PATH = 260
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),  # ULONG_PTR
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * _MAX_PATH),
    ]


_kernel32 = None


def _k32():
    """kernel32 with argument and return types set (once). Raises off Windows."""
    global _kernel32
    if _kernel32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        k.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry32W)]
        k.Process32FirstW.restype = ctypes.c_int
        k.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry32W)]
        k.Process32NextW.restype = ctypes.c_int
        k.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k.OpenProcess.restype = ctypes.c_void_p
        k.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p,
                                                 ctypes.POINTER(ctypes.c_uint32)]
        k.QueryFullProcessImageNameW.restype = ctypes.c_int
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle.restype = ctypes.c_int
        _kernel32 = k
    return _kernel32


def list_processes():
    """[(pid, parent pid, exe name)] of all running processes, or None if the snapshot failed."""
    if not IS_WINDOWS:
        return None
    try:
        k = _k32()
        snap = k.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE:
            return None
        try:
            entry = _ProcessEntry32W()
            entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
            if not k.Process32FirstW(snap, ctypes.byref(entry)):
                return None
            out = []
            while True:
                out.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), entry.szExeFile))
                if not k.Process32NextW(snap, ctypes.byref(entry)):
                    break
            # A live system always has more than a couple of processes; an almost empty list means something is off.
            return out if len(out) > 2 else None
        finally:
            k.CloseHandle(snap)
    except Exception:  # noqa: BLE001
        return None


def image_path(pid):
    """Full executable path of the process, or None (no access, gone, not Windows, any error)."""
    if not IS_WINDOWS:
        return None
    try:
        k = _k32()
        handle = k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
        if not handle:
            return None
        try:
            size = ctypes.c_uint32(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            return buf.value or None
        finally:
            k.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return None
