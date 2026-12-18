"""The services' own desktop apps on this computer.

A service's remote (Ynison, Spotify Connect, a YouTube Music app's local API)
drives a player that is already open. When none is, the plugin starts the
service's desktop app itself and plays there:

- Yandex Music and YouTube Music through their page's DevTools port. The app is
  started with ``--remote-debugging-port``, which Chromium binds to 127.0.0.1;
  an app the person opened without it is restarted with it.
- Spotify by the track link it starts on (``--uri=spotify:track:…`` plays that
  track as the app starts; a running Spotify only shows the page), so a running
  one is restarted too.

An app is started outside the plugin's job object: Astra ends that job when it
stops the plugin, and the person's music app must not end with it.

Only Windows has install places here; elsewhere nothing is found, the adapter
answers that nothing can play, and Astra plays the request in a browser tab.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import httpx
import websockets
from websockets.exceptions import WebSocketException

log = logging.getLogger(__name__)

#: How long a play request waits for its app: Astra gives a music call 20 s.
FOREGROUND_WAIT = 13.0
#: How long the rest of a slow start may take after the request has answered
#: (a portable app unpacks itself first).
BACKGROUND_WAIT = 60.0
POLL = 0.4
#: How long a running app has to show it took a link handed to a second start.
HANDOFF_WAIT = 6.0
#: How long a stopped app may take to let go of its files and its port.
STOP_WAIT = 5.0


@dataclass(frozen=True)
class AppSpec:
    key: str
    name: str
    #: Our DevTools port for the app; 0 = the app is driven by its start link only.
    port: int
    #: The start of the app page's URL (``music-application://desktop``).
    page: str
    #: Where the app may be installed, most likely first.
    places: Callable[[], list[Path]]


def _env_path(var: str, *parts: str) -> Optional[Path]:
    base = os.environ.get(var)
    return Path(base, *parts) if base else None


def _yandex_places() -> list[Path]:
    folder = _env_path("LOCALAPPDATA", "Programs", "YandexMusic")
    if folder is None or not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.exe") if not p.name.lower().startswith("uninstall"))


def _protocol_exe(scheme: str) -> Optional[Path]:
    """The program a URL scheme opens, from the user's registry."""
    if sys.platform != "win32":
        return None
    import winreg  # noqa: PLC0415

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{scheme}\shell\open\command") as key:
            command, _ = winreg.QueryValueEx(key, "")
    except OSError:
        return None
    command = str(command).strip()
    if command.startswith('"'):
        exe = command[1:].split('"', 1)[0]
    else:
        exe = command.split(" ", 1)[0]
    return Path(exe) if exe.lower().endswith(".exe") else None


def _ytmusic_places() -> list[Path]:
    # th-ch's YouTube Music (Pear Desktop before the rename) registers its scheme
    # on every start, so the registry names a portable copy too.
    out = [_protocol_exe("youtubemusic")]
    out.append(_env_path("LOCALAPPDATA", "Programs", "youtube-music", "YouTube Music.exe"))
    out.append(_env_path("LOCALAPPDATA", "Programs", "pear-desktop", "Pear Desktop.exe"))
    return [p for p in out if p is not None]


def _spotify_places() -> list[Path]:
    out = [
        _env_path("APPDATA", "Spotify", "Spotify.exe"),
        _env_path("LOCALAPPDATA", "Microsoft", "WindowsApps", "Spotify.exe"),
    ]
    return [p for p in out if p is not None]


YANDEX = AppSpec("yandex", "Yandex Music", 39241, "music-application://desktop", _yandex_places)
YTMUSIC = AppSpec("ytmusic", "YouTube Music", 39242, "https://music.youtube.com", _ytmusic_places)
SPOTIFY = AppSpec("spotify", "Spotify", 0, "", _spotify_places)


# --- processes ------------------------------------------------------------------------
class Processes:
    """This computer's processes, as far as starting and stopping an app needs."""

    def list(self) -> list[tuple[int, str]]:
        """``(pid, executable path)`` of every process this user may query."""
        if sys.platform != "win32":
            return []
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        psapi = ctypes.WinDLL("psapi")
        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        )
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        pids = (wintypes.DWORD * 8192)()
        used = wintypes.DWORD()
        if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
            return []
        out = []
        buf = ctypes.create_unicode_buffer(32768)
        for pid in pids[: used.value // ctypes.sizeof(wintypes.DWORD)]:
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                continue
            try:
                size = wintypes.DWORD(len(buf))
                if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    out.append((int(pid), buf.value))
            finally:
                k32.CloseHandle(handle)
        return out

    def stop(self, pids: list[int]) -> None:
        if sys.platform != "win32":
            return
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        k32 = ctypes.WinDLL("kernel32")
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        for pid in pids:
            handle = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
            if handle:
                k32.TerminateProcess(handle, 0)
                k32.CloseHandle(handle)

    def start(self, exe: Path, args: list[str]) -> None:
        """Start ``exe`` so that it outlives this plugin."""
        if sys.platform != "win32":
            raise OSError("starting a desktop app is Windows-only here")
        if not _in_job():
            subprocess.Popen(  # noqa: S603 — an installed app's own path and fixed arguments
                [str(exe), *args],
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=str(exe.parent),
            )
            return
        # A child of a job dies with it, and asking to break away is not enough:
        # under Astra the venv's launcher nests its own job in Astra's, and a
        # CREATE_BREAKAWAY_FROM_JOB child stayed in a job and died when the
        # plugin restarted (measured 2026-12-19). WMI's own host creates the
        # process, outside every job of this plugin.
        _start_through_wmi(exe, args)


def _in_job() -> bool:
    """True when this process belongs to a job object (Astra runs plugins in one)."""
    import ctypes  # noqa: PLC0415

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    inside = ctypes.c_int(0)
    ok = kernel32.IsProcessInJob(ctypes.c_void_p(kernel32.GetCurrentProcess()), None, ctypes.byref(inside))
    return bool(ok) and bool(inside.value)


def _start_through_wmi(exe: Path, args: list[str]) -> None:
    """Have WMI's own host start ``exe``: a process outside every job of this one."""
    command = subprocess.list2cmdline([str(exe), *args])
    script = (
        "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{ CommandLine = $env:ASTRA_APP_COMMAND; CurrentDirectory = $env:ASTRA_APP_DIR }; "
        "exit $r.ReturnValue"
    )
    try:
        done = subprocess.run(  # noqa: S603
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "ASTRA_APP_COMMAND": command, "ASTRA_APP_DIR": str(exe.parent)},
            creationflags=0x08000000,  # CREATE_NO_WINDOW
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError("WMI did not answer") from exc
    if done.returncode != 0:
        raise OSError(f"WMI did not start the app ({done.returncode})")


# --- DevTools ---------------------------------------------------------------------------
class Page:
    """One app page over the Chrome DevTools Protocol."""

    def __init__(self, ws: Any):
        self._ws = ws
        self._next = 0

    async def evaluate(self, expression: str) -> Any:
        self._next += 1
        ident = self._next
        try:
            await self._send(ident, expression)
        except (WebSocketException, OSError) as exc:
            raise RuntimeError("the page closed") from exc
        while True:
            try:
                message = json.loads(await asyncio.wait_for(self._ws.recv(), 5.0))
            except (WebSocketException, OSError) as exc:
                raise RuntimeError("the page closed") from exc
            if message.get("id") != ident:
                continue  # an event
            result = message.get("result") or {}
            if "exceptionDetails" in result:
                raise RuntimeError("the page threw")
            return (result.get("result") or {}).get("value")

    async def _send(self, ident: int, expression: str) -> None:
        await self._ws.send(
            json.dumps(
                {
                    "id": ident,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": expression,
                        "returnByValue": True,
                        "awaitPromise": True,
                        "userGesture": True,
                    },
                }
            )
        )

    async def close(self) -> None:
        try:
            await self._ws.close()
        except Exception:  # noqa: BLE001 — closing a page the app already closed
            pass


class DevTools:
    """Finding an app's page on a DevTools port and opening it."""

    async def page(self, port: int, prefix: str) -> Optional[Page]:
        try:
            async with httpx.AsyncClient(timeout=1.0, trust_env=False) as http:
                listed = (await http.get(f"http://127.0.0.1:{port}/json/list")).json()
        except (httpx.HTTPError, ValueError):
            return None
        target = next(
            (p for p in listed if p.get("type") == "page" and str(p.get("url", "")).startswith(prefix)),
            None,
        )
        address = (target or {}).get("webSocketDebuggerUrl", "")
        if not address.startswith(f"ws://127.0.0.1:{port}/"):
            return None

        try:
            ws = await websockets.connect(address, max_size=None, open_timeout=3)
        except Exception:  # noqa: BLE001 — the page went away between the two steps
            return None
        return Page(ws)


# --- one app ------------------------------------------------------------------------------
@dataclass
class Opened:
    page: Optional[Page]
    #: The page's address before the deep link went in; ``None`` for an app that
    #: was just started (its first page is the link's).
    before: Optional[str]


class App:
    def __init__(self, spec: AppSpec, processes: Processes, devtools: DevTools,
                 clock: Callable[[], float] = time.monotonic):
        self.spec = spec
        self._processes = processes
        self._devtools = devtools
        self._clock = clock
        self._starting = asyncio.Lock()

    def exe(self) -> Optional[Path]:
        return next((p for p in self.spec.places() if p.is_file()), None)

    def installed(self) -> bool:
        return self.exe() is not None

    def _pids(self, exe: Path) -> list[int]:
        same = os.path.normcase(str(exe))
        return [pid for pid, path in self._processes.list() if os.path.normcase(path) == same]

    async def _stop(self, exe: Path) -> None:
        pids = self._pids(exe)
        if not pids:
            return
        log.info("apps: restarting %s", self.spec.name)
        self._processes.stop(pids)
        until = self._clock() + STOP_WAIT
        while self._pids(exe) and self._clock() < until:
            await asyncio.sleep(POLL)

    async def start_with(self, args: list[str]) -> None:
        """Start the app with ``args`` (a start link), ending a running copy first:
        a running app takes the link as a page to show, not as something to play."""
        exe = self.exe()
        if exe is None:
            raise FileNotFoundError(self.spec.name)
        async with self._starting:
            await self._stop(exe)
            await asyncio.to_thread(self._processes.start, exe, args)

    async def open(self, args: list[str], wait: float, mark: str = "location.href") -> Opened:
        """The app's page, handing ``args`` (a deep link) to the app.

        A running app with our port gets ``args`` as a second start, which hands
        them to it; any other running copy is restarted with the port. The page
        is ``None`` if it is not up within ``wait``.
        """
        exe = self.exe()
        if exe is None:
            raise FileNotFoundError(self.spec.name)
        port = f"--remote-debugging-port={self.spec.port}"
        async with self._starting:
            page = await self._devtools.page(self.spec.port, self.spec.page)
            if page is not None and self._pids(exe):
                try:
                    before = str(await page.evaluate(mark) or "")
                except (RuntimeError, asyncio.TimeoutError):
                    before = ""
                if args:
                    await asyncio.to_thread(self._processes.start, exe, args)
                    if not await self._followed(page, mark, before):
                        # The app came forward but its page never moved: a running
                        # copy whose navigation is stuck drops every link (seen with
                        # Yandex Music after the plugin restarted). A fresh start
                        # with the link plays it.
                        log.info("apps: %s ignored the link; restarting it", self.spec.name)
                        await page.close()
                        await self._stop(exe)
                        await asyncio.to_thread(self._processes.start, exe, [port, *args])
                        return Opened(await self.wait_page(wait), None)
                return Opened(page, before)
            if page is not None:
                await page.close()  # someone else's DevTools on our port: not ours to drive
                raise OSError(f"port {self.spec.port} is taken")
            await self._stop(exe)
            await asyncio.to_thread(self._processes.start, exe, [port, *args])
        return Opened(await self.wait_page(wait), None)

    async def _followed(self, page: Page, mark: str, before: str) -> bool:
        """Whether a running app's page moved off ``before`` after a link was handed to it."""
        end = self._clock() + HANDOFF_WAIT
        while True:
            try:
                now = str(await page.evaluate(mark) or "")
            except (RuntimeError, asyncio.TimeoutError):
                now = before
            if now != before:
                return True
            if self._clock() >= end:
                return False
            await asyncio.sleep(POLL)

    async def attach(self) -> Optional[Page]:
        """The app's page when it already runs with our port; never starts or
        restarts anything (reading what the app plays must not)."""
        exe = self.exe()
        if exe is None or not self.spec.port:
            return None
        page = await self._devtools.page(self.spec.port, self.spec.page)
        if page is not None and not self._pids(exe):
            await page.close()  # someone else's DevTools on our port
            return None
        return page

    async def wait_page(self, wait: float) -> Optional[Page]:
        until = self._clock() + wait
        while True:
            page = await self._devtools.page(self.spec.port, self.spec.page)
            if page is not None or self._clock() >= until:
                return page
            await asyncio.sleep(POLL)


async def until(page: Page, expression: str, wait: float, clock: Callable[[], float] = time.monotonic) -> Any:
    """The first truthy value of ``expression`` within ``wait`` seconds, else ``None``."""
    end = clock() + wait
    while True:
        try:
            value = await page.evaluate(expression)
        except (RuntimeError, asyncio.TimeoutError):
            value = None
        if value or clock() >= end:
            return value or None
        await asyncio.sleep(POLL)


Steps = Callable[[Page, Opened], Awaitable[bool]]


async def drive(
    app: App, args: list[str], steps: Steps, spawn: Callable[[Any], None], mark: str = "location.href"
) -> Optional[bool]:
    """Open ``app`` with ``args`` and run ``steps`` on its page, once.

    ``True``: it played. ``False``: it did not. ``None``: the app is still
    starting; the same run finishes in the background (a play request has only
    so long) and its outcome goes to the log.
    """

    async def run() -> bool:
        opened = await app.open(args, BACKGROUND_WAIT, mark)
        if opened.page is None:
            return False
        try:
            return await steps(opened.page, opened)
        except RuntimeError:  # the page threw, or the app closed it
            return False
        finally:
            await opened.page.close()

    task = asyncio.ensure_future(run())
    try:
        return await asyncio.wait_for(asyncio.shield(task), FOREGROUND_WAIT)
    except asyncio.TimeoutError:
        spawn(_outcome(app.spec.name, task))
        return None


async def _outcome(name: str, task: asyncio.Future) -> None:
    try:
        played = await task
    except Exception as exc:  # noqa: BLE001 — the request has answered; the log is all that is left
        log.info("apps: %s did not play (%s)", name, type(exc).__name__)
        return
    log.info("apps: %s %s", name, "played" if played else "did not play")


class Apps:
    """The desktop apps the adapters may start."""

    def __init__(self, processes: Optional[Processes] = None, devtools: Optional[DevTools] = None):
        processes = processes or Processes()
        devtools = devtools or DevTools()
        self.yandex = App(YANDEX, processes, devtools)
        self.ytmusic = App(YTMUSIC, processes, devtools)
        self.spotify = App(SPOTIFY, processes, devtools)
