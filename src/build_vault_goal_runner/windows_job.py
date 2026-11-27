"""Bounded native process tree, adapted from the reviewed Windows job-close probe.

Create suspended, assign kill-on-close job, then resume. No elevation or settings
changes. Closing the owning agent process also closes the non-inherited job handle.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes as w


class Startup(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                *[(n, w.DWORD) for n in ("x", "y", "xs", "ys", "xc", "yc", "fill", "flags")],
                ("show", w.WORD), ("r2", w.WORD), ("p2", ctypes.POINTER(ctypes.c_byte)),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]


class Process(ctypes.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class Basic(ctypes.Structure):
    _fields_ = [("perproc", ctypes.c_longlong), ("perjob", ctypes.c_longlong), ("flags", w.DWORD),
                ("minws", ctypes.c_size_t), ("maxws", ctypes.c_size_t), ("active", w.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class IO(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("ro", "wo", "oo", "rb", "wb", "ob")]


class Extended(ctypes.Structure):
    _fields_ = [("basic", Basic), ("io", IO), *[(n, ctypes.c_size_t) for n in ("pm", "jm", "ppm", "pjm")]]


class MetadataJob:
    """Own a no-model metadata subprocess; attach before sending any RPC."""
    def __init__(self):
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]; self.k.CreateJobObjectW.restype = w.HANDLE
        self.k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]; self.k.SetInformationJobObject.restype = w.BOOL
        self.k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]; self.k.AssignProcessToJobObject.restype = w.BOOL
        self.k.CloseHandle.argtypes = [w.HANDLE]
        self.handle = self.k.CreateJobObjectW(None, None)
        if not self.handle: raise ctypes.WinError(ctypes.get_last_error())
        info = Extended(); info.basic.flags = 0x2000
        if not self.k.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

    def attach(self, process):
        if not self.k.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.k.CloseHandle(self.handle); self.handle = None


def run(command, *, cwd, env, stdin_path, stdout_path, stderr_path, timeout):
    if os.name != "nt":
        raise OSError("Windows job adapter requires Windows")
    import msvcrt
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([w.LPVOID, w.LPCWSTR], w.HANDLE),
        "SetInformationJobObject": ([w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD], w.BOOL),
        "CreateProcessW": ([w.LPCWSTR, w.LPWSTR, w.LPVOID, w.LPVOID, w.BOOL, w.DWORD, w.LPVOID, w.LPCWSTR, ctypes.POINTER(Startup), ctypes.POINTER(Process)], w.BOOL),
        "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
        "ResumeThread": ([w.HANDLE], w.DWORD),
        "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
        "GetExitCodeProcess": ([w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL),
        "CloseHandle": ([w.HANDLE], w.BOOL),
        "TerminateProcess": ([w.HANDLE, w.UINT], w.BOOL),
    }
    for name, (args, result) in signatures.items():
        method = getattr(k, name); method.argtypes = args; method.restype = result
    job = k.CreateJobObjectW(None, None)
    if not job: raise ctypes.WinError(ctypes.get_last_error())
    pi = Process()
    assigned = False
    try:
        info = Extended(); info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        with open(stdin_path, "rb") as source, open(stdout_path, "xb") as output, open(stderr_path, "xb") as error:
            handles = [msvcrt.get_osfhandle(f.fileno()) for f in (source, output, error)]
            for handle in handles: os.set_handle_inheritable(handle, True)
            try:
                si = Startup(); si.cb = ctypes.sizeof(si); si.flags = 0x100
                si.stdin, si.stdout, si.stderr = handles
                cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
                environment = ctypes.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in sorted(env.items(), key=lambda item: item[0].upper())) + "\0\0")
                if not k.CreateProcessW(None, cmd, None, None, True, 0x4 | 0x400, environment, str(cwd), ctypes.byref(si), ctypes.byref(pi)):
                    raise ctypes.WinError(ctypes.get_last_error())
            finally:
                for handle in handles: os.set_handle_inheritable(handle, False)
            if not k.AssignProcessToJobObject(job, pi.process):
                raise ctypes.WinError(ctypes.get_last_error())
            assigned = True
            if k.ResumeThread(pi.thread) == 0xffffffff:
                raise ctypes.WinError(ctypes.get_last_error())
            status = k.WaitForSingleObject(pi.process, int(timeout * 1000))
            if status == 258:
                k.CloseHandle(job); job = None
                if k.WaitForSingleObject(pi.process, 10000) != 0:
                    raise OSError("process termination unconfirmed")
                raise subprocess.TimeoutExpired(command, timeout)
            if status != 0: raise OSError("process wait failed")
            code = w.DWORD()
            if not k.GetExitCodeProcess(pi.process, ctypes.byref(code)):
                raise ctypes.WinError(ctypes.get_last_error())
            return code.value
    finally:
        if pi.process and not assigned:
            k.TerminateProcess(pi.process, 1)
            k.WaitForSingleObject(pi.process, 10000)
        if job: k.CloseHandle(job)
        if pi.thread: k.CloseHandle(pi.thread)
        if pi.process: k.CloseHandle(pi.process)
