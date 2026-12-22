"""An encrypted way in from the internet, without an account or a change to the router: Cloudflare's ``cloudflared`` program, run as a *quick tunnel*.

``cloudflared`` connects outwards to Cloudflare and gets a random ``https://….trycloudflare.com`` address; what arrives there is handed to one port of this computer's
loopback interface, where ``lan.RelayServer`` listens. The program is started when the host asks for it and ended with the last room. Chronos never downloads it.

Which program runs: the one named by ``tunnel_program``, or ``tools/cloudflared`` in the Chronos data folder; its SHA-256 must be one of ``tunnel_sha256``. Otherwise the
``cloudflared`` on the PATH, which somebody installed on this computer as a program of its own.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

ADDRESS = re.compile(r"https://((?!api\.)[a-z0-9]+(?:-[a-z0-9]+)*\.trycloudflare\.com)\b")
CONNECTED = "Registered tunnel connection"
START_S = 45.0
NAME = "cloudflared.exe" if sys.platform == "win32" else "cloudflared"


class TunnelProblem(Exception):
    """Why there is no tunnel, in words for the host."""


def find_program(setting: str, folder: Path, trusted: tuple[str, ...]) -> Path:
    named = Path(setting) if setting else folder / "tools" / NAME
    if named.is_file():
        with named.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if digest not in {t.lower() for t in trusted}:
            raise TunnelProblem(f"{named.name} is not the version Chronos was set up for. Its SHA-256 is {digest}. If it comes from Cloudflare, add that to tunnel_sha256 in configs/config.yaml.")
        return named
    if setting:
        raise TunnelProblem("The program set as tunnel_program does not exist.")
    found = shutil.which("cloudflared")
    if found is None:
        raise TunnelProblem("Cloudflare's program cloudflared is not on this computer. docs/MULTIPLAYER.md says how to get it.")
    return Path(found)


def _end_with_us(process: "subprocess.Popen[str]") -> Any:
    """Windows: put the program in a job that ends when Chronos ends, however it ends, so no tunnel is left pointing at a port somebody else may use later.
    The returned handle must stay open. Elsewhere the program is ended by ``Tunnel.close`` only."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.LimitFlags = 0x2000                                    # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) or not kernel.AssignProcessToJobObject(job, int(process._handle)):      # type: ignore[attr-defined]
        if job:
            kernel.CloseHandle(job)
        raise TunnelProblem("Windows did not let Chronos supervise cloudflared, so it was not started.")
    return lambda: kernel.CloseHandle(job)


class Tunnel:
    """One run of the program. ``changed`` is called (without any lock held) whenever ``state`` changes: starting -> open -> failed, or starting -> failed."""

    def __init__(self, command: list[str], folder: Path, port: int, changed: Callable[["Tunnel"], None], *, start_s: float = START_S) -> None:
        self.state = "starting"
        self.reason: str | None = None
        self.hostname: str | None = None
        self.changed = changed
        self.lock = threading.Lock()
        self.closed = False
        folder.mkdir(parents=True, exist_ok=True)
        config = folder / "cloudflared-quick.yml"                    # an empty one: a configuration the person has for tunnels of their own must not be mixed in
        config.write_text("", encoding="utf-8")
        environment = {k: v for k, v in os.environ.items() if not k.upper().startswith("TUNNEL_")}
        try:
            self.process = subprocess.Popen([*command, "tunnel", "--no-autoupdate", "--config", str(config), "--url", f"http://127.0.0.1:{port}"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise TunnelProblem(f"cloudflared could not be started ({exc.strerror or type(exc).__name__}).") from exc
        try:
            self.release = _end_with_us(self.process)
        except TunnelProblem:
            self.process.kill()
            raise
        self.timer = threading.Timer(start_s, self._too_late)
        self.timer.daemon = True
        self.timer.start()
        threading.Thread(target=self._read, name="chronos-tunnel", daemon=True).start()

    def _set(self, state: str, reason: str | None = None) -> None:
        with self.lock:
            if self.closed or self.state == "failed" or self.state == state:
                return
            self.state, self.reason = state, reason
        self.changed(self)

    def _read(self) -> None:
        last = ""
        assert self.process.stdout is not None
        for line in self.process.stdout:
            found = ADDRESS.search(line)
            if found and self.hostname is None:
                self.hostname = found.group(1)
            if CONNECTED in line and self.hostname is not None:
                self.timer.cancel()
                self._set("open")
            if " ERR " in line:
                last = line.split(" ERR ", 1)[1].strip()[:200]
        self.timer.cancel()
        self._set("failed", f"cloudflared stopped. {last}".strip())

    def _too_late(self) -> None:
        self._set("failed", "Cloudflare did not answer in time. Check this computer's internet connection, or whether a firewall blocks cloudflared.")
        self._stop()

    def _stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
        with self.lock:
            release, self.release = self.release, None
        if release is not None:
            release()

    def close(self) -> None:
        with self.lock:
            self.closed = True
        self.timer.cancel()
        self._stop()
