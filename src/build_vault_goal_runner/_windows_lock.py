"""Windows-specific fail-closed lock-file opening; imported only on Windows."""
from __future__ import annotations

import ctypes
import msvcrt
import os
from ctypes import wintypes
from pathlib import Path


class LockOpenError(OSError):
    """The lock file cannot be opened without traversing a reparse point."""


class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", wintypes.LPWSTR)]


class OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                ("ObjectName", ctypes.POINTER(UNICODE_STRING)), ("Attributes", wintypes.ULONG),
                ("SecurityDescriptor", wintypes.LPVOID), ("SecurityQualityOfService", wintypes.LPVOID)]


class IO_STATUS_BLOCK(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


class FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
    _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]


def open_lock_no_reparse(path: Path) -> int:
    """Open a regular lock file without traversing reparse points; returns an owned fd.

    This uses an NT object-manager flag as defense in depth. It is not an access
    control boundary against a process that already has equivalent filesystem rights.
    """
    absolute = os.path.abspath(os.fspath(path))
    if absolute.startswith("\\\\") or not os.path.splitdrive(absolute)[0]:
        raise LockOpenError("only local drive paths are supported")
    ntpath = "\\??\\" + absolute
    buf = ctypes.create_unicode_buffer(ntpath)
    length = len(ntpath.encode("utf-16-le"))
    if length > 65532:
        raise LockOpenError("path is too long")
    name = UNICODE_STRING(length, length + 2, ctypes.cast(buf, wintypes.LPWSTR))
    # OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE, covering path components.
    attrs = OBJECT_ATTRIBUTES(ctypes.sizeof(OBJECT_ATTRIBUTES), None, ctypes.pointer(name), 0x40 | 0x1000, None, None)
    iosb = IO_STATUS_BLOCK()
    handle = wintypes.HANDLE()
    nt = ctypes.WinDLL("ntdll", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = nt.NtCreateFile
    create.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG, ctypes.POINTER(OBJECT_ATTRIBUTES),
                       ctypes.POINTER(IO_STATUS_BLOCK), ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG,
                       wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG]
    create.restype = ctypes.c_long
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    # Read/write/synchronize; share read/write but not delete. FILE_OPEN_IF;
    # FILE_NON_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT.
    status = create(ctypes.byref(handle), 0xC0100000, ctypes.byref(attrs), ctypes.byref(iosb),
                    None, 0x80, 0x3, 0x3, 0x40 | 0x20 | 0x00200000, None, 0)
    if status < 0:
        raise LockOpenError(f"lock open rejected (NTSTATUS 0x{status & 0xffffffff:08x})")
    try:
        info = FILE_ATTRIBUTE_TAG_INFO()
        if not kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise LockOpenError("cannot verify lock-file attributes")
        if info.FileAttributes & (0x400 | 0x10):
            raise LockOpenError("reparse point or directory is not a lock file")
        fd = msvcrt.open_osfhandle(handle.value, os.O_RDWR | getattr(os, "O_BINARY", 0))
        handle = None  # ownership transferred to the CRT descriptor
        return fd
    finally:
        if handle:
            kernel.CloseHandle(handle)