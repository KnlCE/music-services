"""YouTube Music through the desktop app the user runs.

YouTube Music has no remote-control API, but the two community desktop apps
expose one on this computer, and the plugin drives whichever is running:

- **Pear Desktop** (formerly th-ch/youtube-music), with its *API Server* plugin
  turned on: like, the queue (read, insert after the current track), seek,
  shuffle, repeat, volume. Connecting asks the user to Allow Astra in a dialog
  inside the app.
- **YouTube Music Desktop App** (ytmdesktop), with *Companion Server* turned on:
  like, the queue (read, jump), seek, volume, play a track. Connecting shows a
  short code in both apps; the user approves it in ytmdesktop.

Catalogue search goes through `ytmusicapi` without signing in — searching
needs no account; liking happens in the app, which is signed in.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, Optional

import httpx

from ..model import (
    ALBUM,
    ARTIST,
    END,
    LIKE,
    NEXT,
    NEXT_UP,
    NO_ACTIVE_DEVICE,
    NOT_CONFIGURED,
    NOT_FOUND,
    NOT_SUPPORTED,
    PAUSE,
    PLAY,
    PLAY_INTO,
    PLAYLIST,
    PREVIOUS,
    QUEUE,
    REPEAT,
    SEEK,
    SHUFFLE,
    TRACK,
    UNAVAILABLE,
    UNLIKE,
    VOLUME,
    WAVE,
    Item,
    MusicError,
    ServiceState,
    Session,
    make_ref,
    split_ref,
)
from ..apps import App, Opened, Page, drive, until
from .base import Adapter, Context

log = logging.getLogger(__name__)

SERVICE = "ytmusic"
PEAR_PORT = 26538
YTMD_PORT = 9863
CLIENT_ID = "astramusicservices"
APP_NAME = "Astra"
APP_VERSION = "0.1.0"
POLL_PLAYING = 1.0
POLL_IDLE = 4.0
HTTP_TIMEOUT = 5.0
LIKE_RECHECK = 5.0
POSITION_DRIFT = 2.0
#: How long Pear gets to place an inserted track before the insert is given up.
PEAR_INSERT_WAIT = 3.0
#: The most tracks one play request puts in the queue.
PLAY_MAX_TRACKS = 100

_NOT_RUNNING = (
    "No app answers. In Pear Desktop (the app named YouTube Music) turn on the API Server "
    "plugin in its Plugins menu, or in YouTube Music Desktop App turn on Companion Server "
    "(Settings, Integrations); then press Connect."
)

#: The two apps as the OS names their media sessions (AUMID, executable, MPRIS).
PEAR_HINTS = [
    "com.github.th-ch.youtube-music",
    "com.github.pear-devs.pear-desktop",
    "youtube-music",
    "youtube music",
    "pear-desktop",
    "pear desktop",
]
YTMD_HINTS = [
    "ytmdesktop",
    "app.ytmd",
    "youtube music desktop app",
    "youtube-music-desktop-app",
]


def _thumb(thumbnails: Any) -> str:
    if isinstance(thumbnails, list) and thumbnails:
        best = max(thumbnails, key=lambda t: (t.get("width") or 0) if isinstance(t, dict) else 0)
        url = best.get("url", "") if isinstance(best, dict) else ""
        return url if url.startswith("https://") else ""
    return ""


def _seconds(text: str) -> float:
    try:
        parts = [int(p) for p in str(text).split(":")]
    except ValueError:
        return 0.0
    total = 0
    for p in parts:
        total = total * 60 + p
    return float(total)


def _renderer(entry: Any) -> dict:
    """A Pear queue entry's video renderer, plain or wrapped."""
    if not isinstance(entry, dict):
        return {}
    return entry.get("playlistPanelVideoRenderer") or (
        (entry.get("playlistPanelVideoWrapperRenderer") or {})
        .get("primaryRenderer", {})
        .get("playlistPanelVideoRenderer", {})
    )


def _runs(value: Any) -> str:
    if isinstance(value, dict):
        runs = value.get("runs") or []
        return "".join(r.get("text", "") for r in runs if isinstance(r, dict))
    return str(value or "")


def _differs(old: Optional[Session], new: Optional[Session]) -> bool:
    """Whether a fresh read is worth a snapshot.

    Position moves every poll; Astra extrapolates it from the last snapshot, so
    a new one is only needed when the two disagree by more than a moment.
    """
    if old is None or new is None:
        return old is not new
    for name in Session.__dataclass_fields__:
        if name in ("position", "position_at"):
            continue
        if getattr(old, name) != getattr(new, name):
            return True
    return abs(old.position_now() - new.position) > POSITION_DRIFT


class _Pear:
    """Pear Desktop's API Server."""

    def __init__(self, http: httpx.AsyncClient, port: int, token: str):
        self.http = http
        self.base = f"http://127.0.0.1:{port}"
        self.token = token
        #: The API Server is running but wants a token we do not have.
        self.refused = False

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def get(self, path: str) -> Any:
        r = await self.http.get(self.base + "/api/v1" + path, headers=self._headers())
        self.refused = r.status_code in (401, 403)
        if self.refused:
            raise MusicError(NOT_CONFIGURED, "Pear Desktop has not allowed Astra yet. Connect it in the settings.")
        if r.status_code == 204:
            return None
        r.raise_for_status()
        return r.json()

    async def post(self, path: str, body: Optional[dict] = None, method: str = "POST") -> None:
        r = await self.http.request(method, self.base + "/api/v1" + path, json=body, headers=self._headers())
        if r.status_code in (401, 403):
            raise MusicError(NOT_CONFIGURED, "Pear Desktop has not allowed Astra yet. Connect it in the settings.")
        r.raise_for_status()

    async def authorize(self) -> str:
        r = await self.http.post(f"{self.base}/auth/{CLIENT_ID}", timeout=90)
        if r.status_code == 403:
            raise MusicError(NOT_CONFIGURED, "The request was denied in Pear Desktop.")
        r.raise_for_status()
        token = r.json()["accessToken"]
        self.token, self.refused = token, False
        return token


class _Ytmd:
    """YouTube Music Desktop App's Companion Server."""

    def __init__(self, http: httpx.AsyncClient, port: int, token: str):
        self.http = http
        self.base = f"http://127.0.0.1:{port}/api/v1"
        self.token = token

    async def state(self) -> dict:
        r = await self.http.get(self.base + "/state", headers={"Authorization": self.token})
        if r.status_code in (401, 403):
            raise MusicError(NOT_CONFIGURED, "YouTube Music Desktop App has not approved Astra yet.")
        r.raise_for_status()
        return r.json()

    async def command(self, command: str, data: Any = None) -> None:
        body: dict[str, Any] = {"command": command}
        if data is not None:
            body["data"] = data
        r = await self.http.post(self.base + "/command", json=body, headers={"Authorization": self.token})
        if r.status_code == 429:
            raise MusicError("rate_limited", "YouTube Music Desktop App asked to wait", 2)
        if r.status_code in (401, 403):
            raise MusicError(NOT_CONFIGURED, "YouTube Music Desktop App has not approved Astra yet.")
        r.raise_for_status()

    async def request_code(self) -> str:
        r = await self.http.post(
            self.base + "/auth/requestcode",
            json={"appId": CLIENT_ID, "appName": APP_NAME, "appVersion": APP_VERSION},
        )
        r.raise_for_status()
        return r.json()["code"]

    async def request_token(self, code: str) -> str:
        r = await self.http.post(self.base + "/auth/request", json={"appId": CLIENT_ID, "code": code}, timeout=40)
        if r.status_code >= 400:
            raise MusicError(NOT_CONFIGURED, "The code was not approved in YouTube Music Desktop App.")
        return r.json()["token"]


#: How long the app's player may take to start the page it was sent to.
APP_PLAY_WAIT = 30.0
#: A page still not on the track this long after it was sent there is sent again,
#: at most ``APP_SENDS`` times: a freshly started app reloads its own last track a
#: moment after its page is up, over the one it was sent to.
APP_RESEND = 4.0
APP_SENDS = 3
#: The track loaded but did not start (autoplay held back) for this long: press play.
APP_NUDGE = 3.0
APP_POLL = 0.4
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_LIST_ID = re.compile(r"[A-Za-z0-9_-]{2,64}")


#: The radio YouTube Music's "Start radio" makes from one song.
SONG_RADIO = "RDAMVM"


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def _names(query: str, name: str) -> bool:
    """True when ``query`` names the artist ``name``: its words, maybe among
    others ("Oasis radio"). A song title that only finds some artist does not."""
    q, n = _words(query), _words(name)
    if not n:
        return False
    return any(q[i:i + len(n)] == n for i in range(len(q) - len(n) + 1)) and (q == n or len("".join(n)) >= 3)


def _watch_url(video_id: str, playlist_id: Optional[str]) -> str:
    if not _VIDEO_ID.fullmatch(video_id):
        raise MusicError(NOT_FOUND, f"not a YouTube Music track: {video_id!r}")
    url = f"https://music.youtube.com/watch?v={video_id}"
    if playlist_id and _LIST_ID.fullmatch(playlist_id):
        url += f"&list={playlist_id}"
    return url


def _app_steps(url: str, video_id: str, clock=time.monotonic):
    """Send the app's page to ``url`` (YouTube Music starts a watch page by
    itself) and wait until its player plays that track."""
    send = f"(() => {{ location.href = {json.dumps(url)}; return true; }})()"
    state = (
        "(() => { const v = document.querySelector('video');"
        f" return JSON.stringify({{own: location.href.includes({json.dumps(video_id)}),"
        " playing: !!v && !v.paused && v.currentTime > 0,"
        " held: !!v && v.paused && document.readyState === 'complete'}); })()"
    )
    press = "(() => { const v = document.querySelector('video'); return !!v && v.play().then(() => true, () => false); })()"

    async def run(page: Page, script: str) -> Any:
        try:
            return await page.evaluate(script)
        except (RuntimeError, asyncio.TimeoutError):  # mid-navigation
            return None

    async def steps(page: Page, _opened: Opened) -> bool:
        end = clock() + APP_PLAY_WAIT
        sent_at, sends, held_since = 0.0, 0, None
        while clock() < end:
            now = clock()
            seen = json.loads(await run(page, state) or "{}")
            if seen.get("own") and seen.get("playing"):
                return True
            if not seen.get("own"):
                held_since = None
                if sends < APP_SENDS and (sends == 0 or now - sent_at >= APP_RESEND):
                    await run(page, send)
                    sent_at, sends = now, sends + 1
            elif seen.get("held"):
                held_since = held_since if held_since is not None else now
                if now - held_since >= APP_NUDGE:
                    await run(page, press)
                    held_since = None
            await asyncio.sleep(APP_POLL)
        return False

    return steps


class YouTubeMusicAdapter(Adapter):
    adapter_id = SERVICE
    name = "YouTube Music"

    def __init__(self, ctx: Context):
        super().__init__(ctx)
        self._http: Optional[httpx.AsyncClient] = None
        self._tasks: set[asyncio.Task] = set()
        self._pear: Optional[_Pear] = None
        self._ytmd: Optional[_Ytmd] = None
        self._session: Optional[Session] = None
        self._queue_cache: list[dict] = []
        self._status = "signed_out"
        self._message = ""
        self._login: dict[str, Any] = {}
        #: Pear's like / shuffle / repeat, read less often than the song itself.
        self._pear_extras: dict[str, Any] = {}
        self._extras_read = 0.0
        self._search = None  # ytmusicapi.YTMusic, created on first search

    # --- settings ------------------------------------------------------------------
    def _port(self, key: str, default: int) -> int:
        try:
            return int(self.ctx.settings().get(key, default))
        except (TypeError, ValueError):
            return default

    # --- lifecycle -------------------------------------------------------------------
    async def start(self) -> None:
        self._http = httpx.AsyncClient(timeout=HTTP_TIMEOUT)
        saved = self.ctx.credentials.get(SERVICE)
        self._pear = _Pear(self._http, self._port("pear_port", PEAR_PORT), saved.get("pear_token", ""))
        self._ytmd = _Ytmd(self._http, self._port("ytmd_port", YTMD_PORT), saved.get("ytmd_token", ""))
        self._spawn(self._poll_loop())

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        if self._http is not None:
            await self._http.aclose()
        self._http = None
        self._session = None
        self._login = {}
        self.ctx.changed()

    def _set_status(self, status: str, message: str) -> None:
        if (status, message) != (self._status, self._message):
            self._status, self._message = status, message
            self.ctx.changed()

    # --- polling ---------------------------------------------------------------------
    async def _poll_loop(self) -> None:
        while True:
            delay = POLL_IDLE
            try:
                pear_answered, pear_session = await self._read_pear()
                ytmd_answered, ytmd_session = (False, None)
                if pear_session is None:
                    ytmd_answered, ytmd_session = await self._read_ytmd()
                session = pear_session or ytmd_session
                if pear_answered or ytmd_answered:
                    self._set_status("ready", "")
                elif self._pear is not None and self._pear.refused:
                    self._set_status("signed_out", "Pear Desktop answers. Press Connect, then Allow in the app.")
                else:
                    self._set_status(
                        "signed_out",
                        _NOT_RUNNING,
                    )
                if session is not None and session.status == "playing":
                    delay = POLL_PLAYING if pear_session is not None else POLL_PLAYING * 2
                if _differs(self._session, session):
                    self._session = session
                    self.ctx.changed()
            except Exception:  # noqa: BLE001
                log.exception("youtube music poll failed")
            await asyncio.sleep(delay)

    async def _read_pear(self) -> tuple[bool, Optional[Session]]:
        """``(answered, session)``: whether Pear's API Server let us in, and what it plays."""
        if self._pear is None:
            return False, None
        try:
            song = await self._pear.get("/song")
        except httpx.HTTPError:
            self._pear.refused = False
            return False, None
        except MusicError:
            return False, None
        if not song:
            return True, None
        video_id = song.get("videoId", "")
        extras = self._pear_extras
        if extras.get("video_id") != video_id or time.monotonic() - self._extras_read > LIKE_RECHECK:
            extras = {"video_id": video_id}
            try:
                extras["liked"] = (await self._pear.get("/like-state") or {}).get("state") == "LIKE"
                mode = (await self._pear.get("/repeat-mode") or {}).get("mode")
                extras["repeat"] = {"ONE": "track", "ALL": "context"}.get(mode, "off")
                extras["shuffle"] = bool((await self._pear.get("/shuffle") or {}).get("state"))
            except (httpx.HTTPError, MusicError):
                pass
            self._pear_extras = extras
            self._extras_read = time.monotonic()
        volume = -1
        try:
            state = await self._pear.get("/volume")
            level = state.get("state") if isinstance(state, dict) else None
            if type(level) in (int, float) and 0 <= level <= 100:
                volume = int(level)
        except (httpx.HTTPError, MusicError, ValueError):
            # Older API servers may not expose volume; still publish the song.
            pass
        liked = extras.get("liked")
        image = song.get("imageSrc") or ""
        return True, Session(
            key=f"{SERVICE}.pear",
            service_id=SERVICE,
            this_device=True,
            device_name="Pear Desktop",
            exclusive_app_hints=PEAR_HINTS,
            status="paused" if song.get("isPaused") else "playing",
            title=song.get("title", ""),
            artist=song.get("artist", ""),
            album=song.get("album") or "",
            artwork_url=image if image.startswith("https://") else "",
            position=float(song.get("elapsedSeconds") or 0),
            duration=float(song.get("songDuration") or 0),
            track_ref=make_ref(SERVICE, TRACK, video_id) if video_id else "",
            track_url=f"https://music.youtube.com/watch?v={video_id}" if video_id else "",
            liked=liked,
            shuffle=bool(extras.get("shuffle")),
            volume=volume,
            repeat=extras.get("repeat", "off"),
            controls={PLAY, PAUSE, NEXT, PREVIOUS, SEEK, LIKE, UNLIKE, SHUFFLE, REPEAT, VOLUME, QUEUE, PLAY_INTO},
        )

    async def _read_ytmd(self) -> tuple[bool, Optional[Session]]:
        """``(answered, session)`` from YouTube Music Desktop App's Companion Server."""
        if self._ytmd is None or not self._ytmd.token:
            self._queue_cache = []
            return False, None
        try:
            state = await self._ytmd.state()
        except (httpx.HTTPError, MusicError):
            self._queue_cache = []
            return False, None
        video = state.get("video") or {}
        player = state.get("player") or {}
        if not video.get("id"):
            self._queue_cache = []
            return True, None
        queue = player.get("queue") or {}
        # playQueueIndex addresses the normal queue followed by autoplay items.
        self._queue_cache = [*(queue.get("items") or []), *(queue.get("automixItems") or [])]
        track_state = player.get("trackState")
        return True, Session(
            key=f"{SERVICE}.ytmd",
            service_id=SERVICE,
            this_device=True,
            device_name="YouTube Music Desktop",
            exclusive_app_hints=YTMD_HINTS,
            status={1: "playing", 0: "paused", 2: "buffering"}.get(track_state, "stopped"),
            title=video.get("title", ""),
            artist=video.get("author", ""),
            album=video.get("album") or "",
            artwork_url=_thumb(video.get("thumbnails")),
            position=float(player.get("videoProgress") or 0),
            duration=float(video.get("durationSeconds") or 0),
            track_ref=make_ref(SERVICE, TRACK, video["id"]),
            track_url=f"https://music.youtube.com/watch?v={video['id']}",
            liked=video.get("likeStatus") == 2 if video.get("likeStatus") is not None else None,
            repeat={1: "context", 2: "track"}.get(queue.get("repeatMode"), "off"),
            volume=int(player.get("volume", -1)) if player.get("volume") is not None else -1,
            controls={PLAY, PAUSE, NEXT, PREVIOUS, SEEK, LIKE, UNLIKE, REPEAT, VOLUME, QUEUE, PLAY_INTO},
        )

    # --- reporting -----------------------------------------------------------------------
    def services(self) -> list[ServiceState]:
        ready = self._status == "ready"
        # Not connected to an app's API, but an app is installed: this plugin
        # starts it and plays there (``_play_in_app``).
        starts_app = not ready and self.desktop_app(SERVICE) is not None
        return [
            ServiceState(
                service_id=SERVICE,
                name=self.name,
                status="ready" if starts_app else self._status,
                message="" if starts_app else self._message,
                can_search=True,
                can_play=ready or starts_app,
            )
        ]

    def sessions(self) -> list[Session]:
        return [self._session] if self._session else []

    # --- answering -------------------------------------------------------------------------
    def _backend(self, session_key: str):
        if session_key.endswith(".pear") and self._pear is not None:
            return self._pear
        if session_key.endswith(".ytmd") and self._ytmd is not None:
            return self._ytmd
        if self._session is not None:
            return self._backend(self._session.key)
        raise MusicError(NO_ACTIVE_DEVICE, "Open a YouTube Music desktop app first.")

    async def control(self, session_key: str, action: str, value: str) -> None:
        backend = self._backend(session_key)
        session = self._session
        try:
            if isinstance(backend, _Pear):
                await self._control_pear(backend, action, value, session)
            else:
                await self._control_ytmd(backend, action, value, session)
        except httpx.HTTPError as exc:
            raise MusicError(UNAVAILABLE, f"YouTube Music did not take the command: {exc}") from exc
        except ValueError as exc:
            raise MusicError(NOT_SUPPORTED, f"bad value for '{action}': {value!r}") from exc
        if session is not None and action in (LIKE, UNLIKE):
            # Shown at once; the next poll confirms it from the app.
            session.liked = action == LIKE
            if self._pear_extras.get("video_id") and session.track_ref.endswith(self._pear_extras["video_id"]):
                self._pear_extras["liked"] = session.liked
                self._extras_read = time.monotonic()
            self.ctx.changed()

    async def _control_pear(self, pear: _Pear, action: str, value: str, session: Optional[Session]) -> None:
        if action == PLAY:
            await pear.post("/play")
        elif action == PAUSE:
            await pear.post("/pause")
        elif action == NEXT:
            await pear.post("/next")
        elif action == PREVIOUS:
            await pear.post("/previous")
        elif action == SEEK:
            await pear.post("/seek-to", {"seconds": float(value)})
        elif action == VOLUME:
            await pear.post("/volume", {"volume": max(0, min(100, int(float(value))))})
        elif action in (LIKE, UNLIKE):
            # The app's like button toggles; press it only when it is not
            # already where it should be.
            state = (await pear.get("/like-state") or {}).get("state")
            if (state == "LIKE") != (action == LIKE):
                await pear.post("/like")
        elif action == SHUFFLE:
            current = bool((await pear.get("/shuffle") or {}).get("state"))
            if current != (value == "on"):
                await pear.post("/shuffle")
        elif action == REPEAT:
            order = ["NONE", "ALL", "ONE"]
            now = (await pear.get("/repeat-mode") or {}).get("mode") or "NONE"
            want = {"track": "ONE", "context": "ALL"}.get(value, "NONE")
            steps = (order.index(want) - order.index(now)) % 3 if now in order else 0
            if steps:
                await pear.post("/switch-repeat", {"iteration": steps})
        else:
            raise MusicError(NOT_SUPPORTED, f"YouTube Music cannot do '{action}'")

    async def _control_ytmd(self, ytmd: _Ytmd, action: str, value: str, session: Optional[Session]) -> None:
        if action == PLAY:
            await ytmd.command("play")
        elif action == PAUSE:
            await ytmd.command("pause")
        elif action == NEXT:
            await ytmd.command("next")
        elif action == PREVIOUS:
            await ytmd.command("previous")
        elif action == SEEK:
            await ytmd.command("seekTo", float(value))
        elif action == VOLUME:
            await ytmd.command("setVolume", max(0, min(100, int(float(value)))))
        elif action in (LIKE, UNLIKE):
            liked = bool(session and session.liked)
            if liked != (action == LIKE):
                await ytmd.command("toggleLike")
        elif action == REPEAT:
            await ytmd.command("repeatMode", {"track": 2, "context": 1}.get(value, 0))
        else:
            raise MusicError(NOT_SUPPORTED, f"YouTube Music Desktop App cannot do '{action}'")

    async def queue(self, session_key: str, limit: int) -> tuple[list[Item], int]:
        backend = self._backend(session_key)
        if isinstance(backend, _Ytmd):
            rows = self._queue_cache
            items = [
                Item(
                    ref=make_ref(SERVICE, QUEUE, str(i)),
                    kind=TRACK,
                    title=row.get("title", ""),
                    subtitle=row.get("author", ""),
                    artwork_url=_thumb(row.get("thumbnails")),
                    duration=_seconds(row.get("duration", "")),
                    service_id=SERVICE,
                )
                for i, row in enumerate(rows)
            ]
            current = next((i for i, row in enumerate(rows) if row.get("selected")), -1)
            return self._window(items, current, limit)
        try:
            raw = await backend.get("/queue") or {}
        except httpx.HTTPError as exc:
            raise MusicError(UNAVAILABLE, f"YouTube Music did not answer: {exc}") from exc
        items, current = [], -1
        for i, entry in enumerate(raw.get("items") or []):
            renderer = _renderer(entry)
            if not renderer:
                continue
            if renderer.get("selected"):
                current = len(items)
            items.append(
                Item(
                    ref=make_ref(SERVICE, QUEUE, str(i)),
                    kind=TRACK,
                    title=_runs(renderer.get("title")),
                    subtitle=_runs(renderer.get("shortBylineText")),
                    artwork_url=_thumb((renderer.get("thumbnail") or {}).get("thumbnails")),
                    duration=_seconds(_runs(renderer.get("lengthText"))),
                    service_id=SERVICE,
                )
            )
        return self._window(items, current, limit)

    @staticmethod
    def _window(items: list[Item], current: int, limit: int) -> tuple[list[Item], int]:
        size = max(1, limit)
        start = max(0, current - min(2, size - 1))
        window = items[start : start + size]
        return window, (current - start) if current >= 0 else -1

    def _searcher(self):
        if self._search is None:
            from ytmusicapi import YTMusic  # noqa: PLC0415 — only when searching

            self._search = YTMusic()
        return self._search

    async def search(self, query: str, kind: str, limit: int) -> list[Item]:
        filter_ = {TRACK: "songs", ALBUM: "albums", ARTIST: "artists", PLAYLIST: "playlists"}.get(kind, "songs")
        try:
            rows = await asyncio.to_thread(self._searcher().search, query, filter_, None, limit)
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"YouTube Music search failed: {exc}") from exc
        items: list[Item] = []
        for row in rows or []:
            item = self._item(row)
            if item is not None:
                items.append(item)
        return items[:limit]

    @staticmethod
    def _item(row: dict) -> Optional[Item]:
        kind = row.get("resultType")
        artists = ", ".join(a.get("name", "") for a in row.get("artists") or [] if isinstance(a, dict))
        art = _thumb(row.get("thumbnails"))
        if kind in ("song", "video") and row.get("videoId"):
            return Item(
                ref=make_ref(SERVICE, TRACK, row["videoId"]),
                kind=TRACK,
                title=row.get("title", ""),
                subtitle=artists,
                album=(row.get("album") or {}).get("name", "") if isinstance(row.get("album"), dict) else "",
                artwork_url=art,
                duration=float(row.get("duration_seconds") or 0),
                service_id=SERVICE,
            )
        if kind == "album" and row.get("browseId"):
            return Item(ref=make_ref(SERVICE, ALBUM, row["browseId"]), kind=ALBUM, title=row.get("title", ""),
                        subtitle=artists, artwork_url=art, service_id=SERVICE)
        if kind == "playlist" and row.get("browseId"):
            return Item(ref=make_ref(SERVICE, PLAYLIST, row["browseId"]), kind=PLAYLIST, title=row.get("title", ""),
                        subtitle=row.get("author", "") or "", artwork_url=art, service_id=SERVICE)
        if kind == "artist" and row.get("browseId"):
            return Item(ref=make_ref(SERVICE, ARTIST, row["browseId"]), kind=ARTIST,
                        title=row.get("artist", "") or row.get("title", ""), artwork_url=art, service_id=SERVICE)
        return None

    async def _video_ids(self, kind: str, ident: str) -> tuple[list[str], Optional[str]]:
        """The tracks behind a reference, as video ids, and the YouTube Music
        playlist that holds them in order (``None`` for a single track)."""
        if kind == TRACK:
            return [ident], None
        api = self._searcher()
        try:
            if kind == WAVE:
                if not _LIST_ID.fullmatch(ident):
                    raise MusicError(NOT_FOUND, f"not a YouTube Music radio: {ident!r}")
                seed = ident.removeprefix(SONG_RADIO) if ident.startswith(SONG_RADIO) else ""
                if _VIDEO_ID.fullmatch(seed):  # a song's radio starts with the song
                    watch = await asyncio.to_thread(api.get_watch_playlist, seed, None, PLAY_MAX_TRACKS, True)
                else:
                    watch = await asyncio.to_thread(api.get_watch_playlist, None, ident, PLAY_MAX_TRACKS)
                return [t["videoId"] for t in watch.get("tracks") or [] if t.get("videoId")], ident
            if kind == ALBUM:
                album = await asyncio.to_thread(api.get_album, ident)
                ids = [t["videoId"] for t in album.get("tracks") or [] if t.get("videoId")]
                return ids, album.get("audioPlaylistId") or None
            if kind == PLAYLIST:
                playlist_id = ident.removeprefix("VL")
                playlist = await asyncio.to_thread(api.get_playlist, playlist_id, 100)
                return [t["videoId"] for t in playlist.get("tracks") or [] if t.get("videoId")], playlist_id
            if kind == ARTIST:
                artist = await asyncio.to_thread(api.get_artist, ident)
                songs = artist.get("songs") or {}
                ids = [s["videoId"] for s in songs.get("results") or [] if s.get("videoId")]
                return ids, (songs.get("browseId") or "").removeprefix("VL") or None
        except MusicError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"YouTube Music did not answer: {exc}") from exc
        raise MusicError(NOT_SUPPORTED, f"YouTube Music cannot play a '{kind}' yet")

    async def _radio(self, query: str) -> Item:
        """YouTube Music's own radio for ``query``, as its "Start radio" makes
        one: the artist's when the query names an artist, else the radio of
        the song it finds."""
        if not query.strip():
            raise MusicError(NOT_SUPPORTED, "YouTube Music starts a radio from an artist or a song: name one")
        try:
            rows = await asyncio.to_thread(self._searcher().search, query, "artists", None, 1)
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"YouTube Music search failed: {exc}") from exc
        for row in rows or []:
            name = row.get("artist", "") or row.get("title", "")
            radio = row.get("radioId") or ""
            if row.get("resultType") == "artist" and _LIST_ID.fullmatch(radio) and _names(query, name):
                return Item(ref=make_ref(SERVICE, WAVE, radio), kind=WAVE, title=name, subtitle="Radio",
                            artwork_url=_thumb(row.get("thumbnails")), service_id=SERVICE)
        found = await self.search(query, TRACK, 1)
        if not found:
            raise MusicError(NOT_FOUND, f"Nothing on YouTube Music matches '{query}'")
        song = found[0]
        _, _, video_id = split_ref(song.ref)
        return Item(ref=make_ref(SERVICE, WAVE, SONG_RADIO + video_id), kind=WAVE, title=song.title,
                    subtitle=f"Radio · {song.subtitle}" if song.subtitle else "Radio",
                    artwork_url=song.artwork_url, service_id=SERVICE)

    # --- Pear's queue ---------------------------------------------------------------
    @staticmethod
    async def _pear_queue(pear: _Pear) -> tuple[list[str], int]:
        """``(video id per queue position, selected position)``. Positions are
        Pear's own, so a position here is one ``PATCH /queue`` understands."""
        raw = await pear.get("/queue") or {}
        ids: list[str] = []
        current = -1
        for entry in raw.get("items") or []:
            renderer = _renderer(entry)
            if renderer.get("selected"):
                current = len(ids)
            ids.append(renderer.get("videoId", "") if renderer else "")
        return ids, current

    async def _pear_insert(self, pear: _Pear, video_id: str, at_end: bool) -> int:
        """Insert one track and wait until Pear has really placed it.

        ``POST /queue`` answers before the app has fetched the track and put it
        in the queue (it is an IPC message, then a network fetch), so the next
        command would act on the queue as it was. Returns the new position.
        """
        before, _ = await self._pear_queue(pear)
        await pear.post(
            "/queue",
            {"videoId": video_id, "insertPosition": "INSERT_AT_END" if at_end else "INSERT_AFTER_CURRENT_VIDEO"},
        )
        deadline = time.monotonic() + PEAR_INSERT_WAIT
        while time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            ids, current = await self._pear_queue(pear)
            if len(ids) <= len(before):
                continue
            # Pear appends even for INSERT_AFTER_CURRENT_VIDEO if none is selected.
            want = len(ids) - 1 if at_end or current < 0 else current + 1
            if 0 <= want < len(ids) and ids[want] == video_id:
                return want
        raise MusicError(UNAVAILABLE, "Pear Desktop did not add the track in time")

    async def _pear_insert_rest(self, pear: _Pear, ids: list[str], at_end: bool) -> None:
        """The rest of an album or a playlist, one confirmed insert at a time,
        so they keep their order (inserted after the current track in reverse)."""
        order = ids if at_end else list(reversed(ids))
        for video_id in order:
            try:
                await self._pear_insert(pear, video_id, at_end)
            except (MusicError, httpx.HTTPError) as exc:
                log.info("youtube music: queueing stopped: %s", exc)
                return

    async def play(self, ref: str, query: str, kind: str, mode: str, session_key: str) -> Item:
        try:
            backend = self._backend(session_key)
        except MusicError as exc:
            # No app's API answers: start the app and play in its own page.
            app = self.desktop_app(SERVICE)
            if exc.code != NO_ACTIVE_DEVICE or app is None or mode in (NEXT_UP, END) or session_key:
                raise
            return await self._play_in_app(app, ref, query, kind)
        if not ref and kind == WAVE:
            first = await self._radio(query)
        elif not ref:
            found = await self.search(query, kind or TRACK, 1)
            if not found:
                raise MusicError(NOT_FOUND, f"Nothing on YouTube Music matches '{query}'")
            first = found[0]
        else:
            _, ref_kind, ident = split_ref(ref)
            if ref_kind == QUEUE:
                try:
                    index = int(ident)
                except ValueError as exc:
                    raise MusicError(NOT_FOUND, f"not a queue position: {ident!r}") from exc
                try:
                    if isinstance(backend, _Pear):
                        await backend.post("/queue", {"index": index}, method="PATCH")
                    else:
                        await backend.command("playQueueIndex", index)
                except httpx.HTTPError as exc:
                    raise MusicError(UNAVAILABLE, f"YouTube Music did not take the command: {exc}") from exc
                return Item(ref=ref, kind=TRACK, title="", service_id=SERVICE)
            first = Item(ref=ref, kind=ref_kind, title="", service_id=SERVICE)
        _, item_kind, ident = split_ref(first.ref)
        ids, playlist_id = await self._video_ids(item_kind, ident)
        if not ids:
            raise MusicError(NOT_FOUND, "There is nothing to play there")
        ids = ids[:PLAY_MAX_TRACKS]
        try:
            if isinstance(backend, _Pear):
                if mode == END:
                    await self._pear_insert(backend, ids[0], at_end=True)
                    self._spawn(self._pear_insert_rest(backend, ids[1:], at_end=True))
                elif mode == NEXT_UP:
                    # Reverse after the current track: the last goes in first.
                    await self._pear_insert(backend, ids[-1], at_end=False)
                    self._spawn(self._pear_insert_rest(backend, ids[:-1], at_end=False))
                else:
                    index = await self._pear_insert(backend, ids[0], at_end=False)
                    await backend.post("/queue", {"index": index}, method="PATCH")
                    self._spawn(self._pear_insert_rest(backend, ids[1:], at_end=False))
            else:
                if mode in (NEXT_UP, END):
                    raise MusicError(NOT_SUPPORTED, "YouTube Music Desktop App cannot add to its queue")
                # With the playlist the app plays the whole album / list in
                # order; with none it would make up a radio after one song.
                await backend.command("changeVideo", {"videoId": ids[0], "playlistId": playlist_id})
        except httpx.HTTPError as exc:
            raise MusicError(UNAVAILABLE, f"YouTube Music did not take the command: {exc}") from exc
        return first

    async def _play_in_app(self, app: App, ref: str, query: str, kind: str) -> Item:
        if ref:
            _, item_kind, ident = split_ref(ref)
            if item_kind == QUEUE:
                raise MusicError(NO_ACTIVE_DEVICE, "Open a YouTube Music desktop app first.")
            item = Item(ref=ref, kind=item_kind, title="", service_id=SERVICE)
        elif kind == WAVE:
            item = await self._radio(query)
            _, item_kind, ident = split_ref(item.ref)
        else:
            found = await self.search(query, kind or TRACK, 1)
            if not found:
                raise MusicError(NOT_FOUND, f"Nothing on YouTube Music matches '{query}'")
            item = found[0]
            _, item_kind, ident = split_ref(item.ref)
        ids, playlist_id = await self._video_ids(item_kind, ident)
        if not ids:
            raise MusicError(NOT_FOUND, "There is nothing to play there")
        url = _watch_url(ids[0], playlist_id)
        try:
            played = await drive(app, [], _app_steps(url, ids[0]), self._spawn)
        except OSError as exc:
            raise MusicError(UNAVAILABLE, f"The YouTube Music app did not start: {exc}") from exc
        if played is False:
            raise MusicError(UNAVAILABLE, "The YouTube Music app did not start playing")
        return item

    # --- connecting ------------------------------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        out = super().describe()
        # The settings page is about connecting an app's API, whatever ``services``
        # says about starting one.
        out["status"], out["message"] = self._status, self._message
        out["app"] = "pear" if self._session and self._session.key.endswith(".pear") else (
            "ytmd" if self._session else ""
        )
        if self._login:
            out["login"] = dict(self._login)
        return out

    async def connect(self, params: dict[str, Any]) -> dict[str, Any]:
        """Ask the app to let Astra in; the user approves inside the app.

        Returns at once with what the settings page should show (the ytmdesktop
        code to compare); the approval lands in the background.
        """
        app = str(params.get("app", "pear"))
        if self._http is None or self._pear is None or self._ytmd is None:
            raise MusicError(NOT_CONFIGURED, "YouTube Music is turned off")
        if self._login:
            return self.describe()
        try:
            if app == "ytmd":
                code = await self._ytmd.request_code()
                self._login = {"app": "ytmd", "code": code}
                self._spawn(self._await_ytmd(code))
            else:
                self._login = {"app": "pear"}
                self._spawn(self._await_pear())
        except httpx.HTTPError as exc:
            raise MusicError(UNAVAILABLE, _NOT_RUNNING) from exc
        self.ctx.changed()
        return self.describe()

    async def _await_pear(self) -> None:
        try:
            token = await self._pear.authorize()
            self._save_token("pear_token", token)
        except (httpx.HTTPError, MusicError, KeyError) as exc:
            message = exc.message if isinstance(exc, MusicError) else _NOT_RUNNING
            self._set_status("signed_out", message)
        finally:
            self._login = {}
            self.ctx.changed()

    async def _await_ytmd(self, code: str) -> None:
        try:
            token = await self._ytmd.request_token(code)
            self._ytmd.token = token
            self._save_token("ytmd_token", token)
        except (httpx.HTTPError, MusicError, KeyError) as exc:
            message = exc.message if isinstance(exc, MusicError) else _NOT_RUNNING
            self._set_status("signed_out", message)
        finally:
            self._login = {}
            self.ctx.changed()

    def _save_token(self, key: str, token: str) -> None:
        saved = self.ctx.credentials.get(SERVICE)
        saved[key] = token
        self.ctx.credentials.set(SERVICE, saved)

    async def disconnect(self) -> None:
        self.ctx.credentials.delete(SERVICE)
        if self._pear is not None:
            self._pear.token = ""
        if self._ytmd is not None:
            self._ytmd.token = ""
        self._session = None
        self._set_status("signed_out", "")
