"""Yandex Music: the REST API for the library, Ynison for the player.

Yandex has no public API. Both halves here are the ones the official apps use,
reached through the open-source ``yandex-music`` library:

- **REST** (``api.music.yandex.net``): likes, search, track/album/playlist
  details.
- **Ynison** (``ynison.music.yandex.ru``): the websocket every Yandex Music
  app keeps open so that one device can drive another. Astra joins it as a
  REMOTE (``can_be_player=False``), so it sees and drives whatever is playing
  on the desktop app, the web player, the phone or a Station — and plays
  nothing itself.

Sign-in is OAuth Device Flow: the person opens ya.ru/device, types a short
code, and the token arrives here; nobody copies a token by hand.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import random
import re
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Optional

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
from .common import BROWSER_HINTS, https

log = logging.getLogger(__name__)

SERVICE = "yandex"

#: The Yandex Music apps as the OS names their media sessions. SHARED, not
#: exclusive: one account's Ynison state is the ACTIVE device's, which may be
#: another computer while this one's app sits paused on another song — so the
#: song must agree before Astra pairs them.
APP_HINTS = [
    "ru.yandex.desktop.music",
    "a025c540.yandex.music_vfvw9svesycw6!app",
    "yandex music",
    "yandexmusic",
    "яндекс музыка",
]


LIKES_REFRESH = 60.0
TRACK_CACHE = 512
REST_TIMEOUT = 10.0
DEVICE_TITLE = "Astra"
#: How long to wait before joining Ynison again after it ended for good.
YNISON_RETRY = 30.0
#: The status while Ynison refuses this connection outright (503 with a
#: "go away for N seconds"). Measured 2026-10-13: Yandex answers that to the
#: very first connection from a US exit (a VPN) while its ordinary API, sign-in
#: and likes included, works. Under 200 characters: the hub cuts there.
YNISON_REFUSED = (
    "Yandex refused remote control (Ynison); next try at {time}. It does this to connections "
    "from outside its regions, e.g. through a VPN: turn it off for Yandex, then press Connect."
)


EXPIRED_SIGN_IN = "Sign-in expired. Connect Yandex Music again."


class _RefreshRejected(Exception):
    """The stored credentials cannot be renewed."""


async def _exchange_refresh_token(refresh_token: str) -> dict[str, Any]:
    import aiohttp  # noqa: PLC0415
    from yandex_music._client_async.device_auth import (  # noqa: PLC0415
        _DEFAULT_CLIENT_ID,
        _DEFAULT_CLIENT_SECRET,
        _OAUTH_BASE_URL,
    )

    # The SDK doesn't refresh tokens. OAuth requires the same app identity
    # that issued the device-flow token; reuse the SDK's device-flow defaults.
    async with aiohttp.request(
        "POST",
        f"{_OAUTH_BASE_URL}/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": _DEFAULT_CLIENT_ID,
            "client_secret": _DEFAULT_CLIENT_SECRET,
        },
        timeout=aiohttp.ClientTimeout(total=REST_TIMEOUT),
        allow_redirects=False,
    ) as response:
        body = await response.json()
        if not isinstance(body, dict):
            raise RuntimeError("Yandex OAuth returned an unexpected response")
        if response.status in (400, 401) and body.get("error") == "invalid_grant":
            raise _RefreshRejected
        if response.status != 200 or not isinstance(body.get("access_token"), str) or not body["access_token"]:
            # Never surface the response body or submitted credentials.
            raise RuntimeError("Yandex OAuth did not return an access token")
        return body


def _token_expiry(expires_in: Any) -> float:
    return time.time() + expires_in if isinstance(expires_in, (int, float)) and expires_in > 0 else 0


@dataclass
class TrackMeta:
    title: str
    artist: str
    album: str
    album_id: str
    cover: str
    duration: float


def _artist_line(artists: Any) -> str:
    return ", ".join(a.name for a in (artists or []) if getattr(a, "name", None))


def _cover(uri: Optional[str], size: str = "400x400") -> str:
    return https(uri.replace("%%", size)) if uri else ""


def _track_meta(track: Any) -> TrackMeta:
    albums = getattr(track, "albums", None) or []
    album = albums[0] if albums else None
    return TrackMeta(
        title=track.title or "",
        artist=_artist_line(track.artists),
        album=(album.title or "") if album else "",
        album_id=str(album.id) if album and album.id is not None else "",
        cover=_cover(track.cover_uri or (album.cover_uri if album else None)),
        duration=(track.duration_ms or 0) / 1000.0,
    )


def _track_item(track: Any, likes: set[str]) -> Item:
    meta = _track_meta(track)
    track_id = str(track.id).split(":")[0]
    ident = f"{track_id}:{meta.album_id}" if meta.album_id else track_id
    return Item(
        ref=make_ref(SERVICE, TRACK, ident),
        kind=TRACK,
        title=meta.title,
        subtitle=meta.artist,
        album=meta.album,
        artwork_url=meta.cover,
        duration=meta.duration,
        liked=track_id in likes,
        service_id=SERVICE,
    )


def _version(device_id: str):
    from yandex_music.ynison.models import ynison_state  # noqa: PLC0415

    return ynison_state.UpdateVersion(
        device_id=device_id,
        version=random.randint(1, 10**18),  # noqa: S311 — a change id, not a secret
        timestamp_ms=int(time.time() * 1000),
    )


def _wrap(request):
    from yandex_music.ynison.models import ynison_state  # noqa: PLC0415

    request.rid = __import__("uuid").uuid4().hex
    request.player_action_timestamp_ms = int(time.time() * 1000)
    request.activity_interception_type = (
        ynison_state.PutYnisonStateRequestActivityInterceptionType.DO_NOT_INTERCEPT_BY_DEFAULT
    )
    return request


#: What the settings page and Astra say while nobody is signed in.
NOT_SIGNED_IN = "Not signed in. Press Connect and enter the code on Yandex's page."


#: The app's own words for its play and pause buttons, in each of its languages
#: (its ``player-actions.play`` / ``player-actions.pause`` strings).
APP_PLAY_LABELS = ("Воспроизведение", "Playback", "Ойнату", "Ijro")
APP_PAUSE_LABELS = ("Пауза", "Pause", "Pauza", "Үзіліс")
#: Where the play button of what a deep link shows sits: a track opens over its
#: album's page in a card of its own; anything else is the page itself.
APP_TRACK_CONTROLS = '[class*="TrackModalControls_controlsContainer"]'
APP_PAGE_CONTROLS = '[class*="PageHeaderBase_controls"]'
APP_PLAYER_BAR = '[class*="PlayerBar"]'
#: What the app on this computer plays, read from its player bar. Ynison does
#: not list the desktop app among the account's devices (measured 2026-12-08),
#: so without this a song the app plays has no like. The bar's parts carry the
#: app's own test ids; the heart says whether it is on in ``aria-pressed``.
APP_SESSION = "yandex.app"  # "<adapter>.<…>": the registry routes a session by its first part
APP_BAR = '[data-test-id="PLAYERBAR_DESKTOP"]'
APP_BAR_TRACK = 'a[data-test-id="TRACK_TITLE"]'
APP_BAR_LIKE = '[data-test-id="LIKE_BUTTON"]'
#: How often the player bar is read while the app runs with our port.
APP_WATCH = 2.0
#: How long the heart may take to change once it is pressed.
APP_LIKE_WAIT = 3.0
_APP_TRACK_HREF = re.compile(r"/album/([0-9]+)/track/([0-9]+)")
#: How long the app may take to start playing once its button is pressed.
APP_PLAY_WAIT = 6.0
#: How long a running app's page may take to follow a deep link, and to settle.
APP_NAVIGATE_WAIT = 10.0
APP_SETTLE = 0.8
_DIGITS = re.compile(r"[0-9]+")
_STATION = re.compile(r"[a-z]+:[A-Za-z0-9_.-]+")


def _app_link(kind: str, ident: str) -> tuple[str, str]:
    """The app's deep link for a reference, and the part of the page's address
    that shows the link has opened. A track's ``ident`` must carry its album."""
    if kind == TRACK:
        track_id, _, album_id = ident.partition(":")
        if _DIGITS.fullmatch(track_id) and _DIGITS.fullmatch(album_id):
            return f"yandexmusic://album/{album_id}/track/{track_id}", track_id
    elif kind in (ALBUM, ARTIST):
        if _DIGITS.fullmatch(ident):
            return f"yandexmusic://{kind}/{ident}", ident
    elif kind == PLAYLIST:
        uid, _, playlist_kind = ident.partition(":")
        if _DIGITS.fullmatch(uid) and _DIGITS.fullmatch(playlist_kind):
            return f"yandexmusic://users/{uid}/playlists/{playlist_kind}", playlist_kind
    elif kind == WAVE:
        if _STATION.fullmatch(ident):
            return "yandexmusic://play-vibe?" + urllib.parse.urlencode({"seeds": ident}), ""
    else:
        raise MusicError(NOT_SUPPORTED, f"Yandex Music's app cannot open a '{kind}'")
    raise MusicError(NOT_FOUND, f"not a Yandex Music {kind}: {ident!r}")


def _navigated_script(part: str, before: str) -> str:
    """True once a running app's page has followed the deep link."""
    return (
        f"(() => {{ const href = location.href, part = {json.dumps(part)};"
        f" return href !== {json.dumps(before)} || (part !== '' && href.includes(part)); }})()"
    )


def _press_script(scope: str) -> str:
    """Press the play button in ``scope``; ``'pressed'`` once it has."""
    return (
        f"(() => {{ const box = document.querySelector({json.dumps(scope)}); if (!box) return '';"
        f" const labels = {json.dumps(list(APP_PLAY_LABELS), ensure_ascii=False)};"
        " const b = [...box.querySelectorAll('button[aria-label]')]"
        ".find(x => labels.includes(x.getAttribute('aria-label')));"
        " if (!b) return ''; b.click(); return 'pressed'; })()"
    )


def _playing_script(title: str) -> str:
    """True while the app's player bar plays (it offers Pause), showing ``title`` if one is given."""
    return (
        f"(() => {{ const bar = document.querySelector({json.dumps(APP_PLAYER_BAR)}); if (!bar) return false;"
        f" const labels = {json.dumps(list(APP_PAUSE_LABELS), ensure_ascii=False)};"
        " const on = [...bar.querySelectorAll('button[aria-label]')]"
        ".some(x => labels.includes(x.getAttribute('aria-label')));"
        f" const title = {json.dumps(title, ensure_ascii=False)};"
        " return on && (title === '' || bar.textContent.includes(title)); })()"
    )


@dataclass(frozen=True)
class AppView:
    """What the app's player bar shows."""

    track_id: str
    album_id: str
    title: str
    artist: str
    playing: bool
    #: The heart in the bar; ``None`` when the bar has none.
    liked: Optional[bool]


def _bar_script() -> str:
    """What the app's player bar shows, for :func:`_app_view`."""
    return (
        f"(() => {{ const bar = document.querySelector({json.dumps(APP_BAR)}); if (!bar) return null;"
        f" const a = bar.querySelector({json.dumps(APP_BAR_TRACK)}), like = bar.querySelector({json.dumps(APP_BAR_LIKE)});"
        f" const labels = {json.dumps(list(APP_PAUSE_LABELS), ensure_ascii=False)};"
        " const m = navigator.mediaSession && navigator.mediaSession.metadata;"
        " return {href: a ? (a.getAttribute('href') || '') : '',"
        " liked: like ? like.getAttribute('aria-pressed') : null,"
        " playing: [...bar.querySelectorAll('button[aria-label]')].some(x => labels.includes(x.getAttribute('aria-label'))),"
        " title: m ? (m.title || '') : (a ? a.textContent || '' : ''), artist: m ? (m.artist || '') : ''}; })()"
    )


def _app_track(href: str) -> Optional[tuple[str, str]]:
    """``(album id, track id)`` of a track link in the app: the app writes
    ``/album/track?albumId=…&trackId=…``, the site ``/album/…/track/…``."""
    found = _APP_TRACK_HREF.search(href)
    if found is not None:
        return found.group(1), found.group(2)
    parts = urllib.parse.urlsplit(href)
    if not parts.path.rstrip("/").endswith("/album/track"):
        return None
    query = urllib.parse.parse_qs(parts.query)
    album, track = (query.get("albumId") or [""])[0], (query.get("trackId") or [""])[0]
    return (album, track) if _DIGITS.fullmatch(album) and _DIGITS.fullmatch(track) else None


def _app_view(raw: Any) -> Optional[AppView]:
    if not isinstance(raw, dict):
        return None
    found = _app_track(str(raw.get("href") or ""))
    if found is None:
        return None
    liked = raw.get("liked")
    return AppView(
        track_id=found[1],
        album_id=found[0],
        title=str(raw.get("title") or ""),
        artist=str(raw.get("artist") or ""),
        playing=bool(raw.get("playing")),
        liked=None if liked not in ("true", "false") else liked == "true",
    )


def _press_heart_script(track_id: str, liked: bool) -> str:
    """Press the bar's heart unless it already shows ``liked``, and only while the
    bar still shows ``track_id``: ``'moved'`` if it shows another song."""
    return (
        f"(() => {{ const bar = document.querySelector({json.dumps(APP_BAR)}); if (!bar) return '';"
        f" const a = bar.querySelector({json.dumps(APP_BAR_TRACK)}), like = bar.querySelector({json.dumps(APP_BAR_LIKE)});"
        f" const id = {json.dumps(track_id)}, h = a ? (a.getAttribute('href') || '') : '';"
        " const shown = h.endsWith('/track/' + id) || new URLSearchParams(h.split('?')[1] || '').get('trackId') === id;"
        " if (!like || !shown) return 'moved';"
        f" if (like.getAttribute('aria-pressed') !== {json.dumps(str(liked).lower())}) like.click(); return 'pressed'; }})()"
    )


def _heart_script(liked: bool) -> str:
    """True once the bar's heart shows ``liked``."""
    return (
        f"(() => {{ const like = document.querySelector({json.dumps(APP_BAR + ' ' + APP_BAR_LIKE)});"
        f" return !!like && like.getAttribute('aria-pressed') === {json.dumps(str(liked).lower())}; }})()"
    )


def _bar_track_script() -> str:
    """The link of the song the app's player bar shows (``''`` for none)."""
    return (
        f"(() => {{ const a = document.querySelector({json.dumps(APP_BAR + ' ' + APP_BAR_TRACK)});"
        " return a ? (a.getAttribute('href') || '') : ''; })()"
    )


def _wave_steps():
    """What to do once a wave's link went in. The app starts a wave by itself
    and its page stays where it was, so the sign is the bar: another song,
    playing (``Opened.before`` is the bar's song when the link went in)."""

    async def steps(page: Page, opened: Opened) -> bool:
        script = (
            f"(() => {{ const bar = document.querySelector({json.dumps(APP_BAR)}); if (!bar) return false;"
            f" const a = bar.querySelector({json.dumps(APP_BAR_TRACK)}), h = a ? (a.getAttribute('href') || '') : '';"
            f" const labels = {json.dumps(list(APP_PAUSE_LABELS), ensure_ascii=False)};"
            " const on = [...bar.querySelectorAll('button[aria-label]')].some(x => labels.includes(x.getAttribute('aria-label')));"
            f" return on && h !== '' && h !== {json.dumps(opened.before or '')}; }})()"
        )
        return bool(await until(page, script, APP_NAVIGATE_WAIT + APP_PLAY_WAIT))

    return steps


def _app_steps(scope: str, part: str, title: str, press: bool):
    """What to do on the app's page once a deep link went in."""

    async def steps(page: Page, opened: Opened) -> bool:
        if opened.before is not None:
            if not await until(page, _navigated_script(part, opened.before), APP_NAVIGATE_WAIT):
                return False
            await asyncio.sleep(APP_SETTLE)  # the old page's buttons may linger a moment
        if press and not await until(page, _press_script(scope), APP_NAVIGATE_WAIT * 3):
            return False
        return bool(await until(page, _playing_script(title), APP_PLAY_WAIT))

    return steps


class YandexAdapter(Adapter):
    adapter_id = SERVICE
    name = "Yandex Music"

    def __init__(self, ctx: Context):
        super().__init__(ctx)
        self._client = None  # yandex_music.ClientAsync
        self._ynison = None  # yandex_music.ynison.YnisonClientAsync
        self._tasks: set[asyncio.Task] = set()
        self._state = None  # latest PutYnisonStateResponse
        self._tracks: OrderedDict[str, TrackMeta] = OrderedDict()
        self._fetching: set[str] = set()
        self._likes: set[str] = set()
        self._likes_revision = 0
        self._status = "signed_out"
        self._message = ""
        self._login: dict[str, Any] = {}
        # Ynison refused this connection: the status says so until a state arrives.
        self._ynison_refused = False
        self._generation = 0
        self._app_view: Optional[AppView] = None

    # --- lifecycle -------------------------------------------------------------
    async def start(self) -> None:
        credentials = self.ctx.credentials.get(SERVICE)
        if not (credentials.get("access_token") or credentials.get("refresh_token")):
            self._set_status("signed_out", NOT_SIGNED_IN)
            return
        await self._open()

    async def stop(self) -> None:
        self._generation += 1
        tasks = self._tasks - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        self._tasks.clear()
        if self._ynison is not None:
            try:
                await self._ynison.disconnect()
            except Exception:  # noqa: BLE001
                pass
        self._ynison = None
        self._client = None
        self._state = None
        self._login = {}
        self._ynison_refused = False
        self._app_view = None
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._fetching.clear()
        self.ctx.changed()

    async def _renew(self, credentials: dict, generation: int) -> str:
        refresh_token = credentials.get("refresh_token")
        if not refresh_token:
            raise _RefreshRejected
        body = await _exchange_refresh_token(refresh_token)
        if generation != self._generation:
            raise asyncio.CancelledError
        token = body["access_token"]
        self.ctx.credentials.set(SERVICE, {
            **credentials,
            "access_token": token,
            "refresh_token": body.get("refresh_token") or refresh_token,
            "expires_at": _token_expiry(body.get("expires_in")),
        })
        return token

    async def _open(self, force_refresh: bool = False) -> None:
        from yandex_music import ClientAsync  # noqa: PLC0415
        from yandex_music.exceptions import UnauthorizedError  # noqa: PLC0415
        from yandex_music.ynison import YnisonClientAsync  # noqa: PLC0415

        generation = self._generation
        credentials = self.ctx.credentials.get(SERVICE)
        token = credentials.get("access_token") or ""
        expires = credentials.get("expires_at") or 0
        refreshed = force_refresh or not token or (
            bool(credentials.get("refresh_token")) and isinstance(expires, (int, float)) and 0 < expires <= time.time()
        )
        try:
            if refreshed:
                token = await self._renew(credentials, generation)
                force_refresh = False
            try:
                client = await asyncio.wait_for(ClientAsync(token).init(), REST_TIMEOUT)
            except UnauthorizedError:
                if refreshed:
                    raise
                token = await self._renew(credentials, generation)
                force_refresh = False  # A rotated token was persisted; retry init, not the exchange.
                client = await asyncio.wait_for(ClientAsync(token).init(), REST_TIMEOUT)
        except (_RefreshRejected, UnauthorizedError):
            if generation == self._generation:
                self._set_status("error", EXPIRED_SIGN_IN)
            return
        except Exception as exc:  # noqa: BLE001 — offline at startup is not fatal
            if generation == self._generation:
                log.info("yandex: startup failed (%s)", type(exc).__name__)
                self._set_status("error", "Yandex Music is unreachable. Retrying shortly.")
                self._spawn(self._retry_open(force_refresh))
            return
        if generation != self._generation:
            return

        self._client = client
        self._ynison = YnisonClientAsync(token, device_title=DEVICE_TITLE)
        ynison = self._ynison
        ynison.on_state(lambda state: self._on_state(state) if self._ynison is ynison else None)
        self._ynison.on_error(self._on_error)
        self._spawn(self._run_ynison())
        self._spawn(self._likes_loop())
        self._spawn(self._watch_app())
        self._set_status("ready", "")

    async def _run_ynison(self) -> None:
        """Keep Ynison connected. ``connect()`` reconnects on its own, but a
        TERMINAL error (sign-in expired, another client took this device id,
        the server's go-away) ends it — and nothing else would ever notice: the
        last frame would go on reporting a track playing forever."""
        from yandex_music.exceptions import YnisonUnauthorizedError  # noqa: PLC0415

        while self._ynison is not None:
            try:
                await self._ynison.connect()
                return  # disconnect() was called: the adapter is stopping
            except asyncio.CancelledError:
                raise
            except YnisonUnauthorizedError:
                await self._restart_auth()
                return
            except Exception as exc:  # noqa: BLE001 — displaced, go-away, too many retries
                go_away = getattr(exc, "go_away_seconds", None)
                log.info("ynison ended: %r (come back in %s s)", exc, go_away)
                self._state = None
                wait = max(1.0, float(go_away or YNISON_RETRY))
                if go_away:
                    # Without this the status stays "ready" and every command
                    # says "not connected" for an hour, with no reason given.
                    self._ynison_refused = True
                    next_try = time.strftime("%H:%M", time.localtime(time.time() + wait))
                    self._set_status("error", YNISON_REFUSED.format(time=next_try))
                else:
                    self.ctx.changed()
                await asyncio.sleep(wait)

    async def _restart_auth(self) -> None:
        # Detach the current worker before stopping its peers. Keep it tracked
        # while reopening so disconnect can still cancel the exchange.
        task = asyncio.current_task()
        generation = self._generation + 1
        await self.stop()
        if generation != self._generation:
            return
        if task is not None:
            self._tasks.add(task)
        self._set_status("connecting", "Renewing Yandex sign-in…")
        await self._open(force_refresh=True)

    async def _retry_open(self, force_refresh: bool) -> None:
        await asyncio.sleep(30)
        if self._client is None:
            await self._open(force_refresh)

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _set_status(self, status: str, message: str) -> None:
        self._status = status
        self._message = message
        self.ctx.changed()

    # --- Ynison ----------------------------------------------------------------
    def _on_state(self, state) -> None:
        self._state = state
        if self._ynison_refused:
            self._ynison_refused = False
            self._set_status("ready", "")
        playable = self._current_playable()
        if playable is not None:
            self._want_tracks([playable.playable_id])
        self.ctx.changed()

    def _on_error(self, error) -> None:
        # Only reconnectable errors arrive here; terminal ones end connect()
        # and are handled in `_run_ynison`.
        log.info("ynison: %r", error)

    def _current_playable(self):
        if self._state is None:
            return None
        from yandex_music.ynison import utils  # noqa: PLC0415

        return utils.get_current_playable(self._state)

    def _active_device(self):
        if self._state is None:
            return None
        from yandex_music.ynison import utils  # noqa: PLC0415

        device = utils.get_active_device(self._state)
        # Ynison keeps naming a device that has gone ("Device not found" when it
        # is sent a queue): an offline one plays nothing.
        return None if device is None or device.is_offline else device

    def _available_device(self):
        device = self._active_device()
        if device is not None:
            return device
        if self._state is None:
            return None
        own_id = self._ynison.device_id if self._ynison is not None else ""
        for d in self._state.devices or ():
            # Ynison keeps an account's old connections; an offline one plays nothing.
            if d.info and d.info.device_id and d.info.device_id != own_id and not d.is_offline:
                return d
        return None

    def _require_player(self, *, allow_inactive_device: bool = False):
        if self._ynison is None:
            raise MusicError(NOT_CONFIGURED, "Yandex Music is not connected")
        if self._state is None:
            raise MusicError(
                UNAVAILABLE,
                self._message
                if self._ynison_refused
                else "Yandex Music's remote control is still connecting. Try again in a few seconds.",
            )
        device = self._available_device() if allow_inactive_device else self._active_device()
        if device is None:
            raise MusicError(NO_ACTIVE_DEVICE, "Nothing is playing Yandex Music. Open it on any device first.")
        return self._state.player_state

    async def _send(self, request) -> None:
        from yandex_music.exceptions import YnisonError  # noqa: PLC0415

        try:
            await self._ynison.send(_wrap(request))
        except YnisonError as exc:
            raise MusicError(UNAVAILABLE, f"Yandex Music did not take the command: {exc}") from exc

    # --- REST caches -----------------------------------------------------------
    def _want_tracks(self, ids: list[str]) -> None:
        missing = [i for i in ids if i and i not in self._tracks and i not in self._fetching]
        if missing and self._client is not None:
            self._fetching.update(missing)
            self._spawn(self._fetch_tracks(missing))

    async def _fetch_tracks(self, ids: list[str]) -> None:
        try:
            tracks = await asyncio.wait_for(self._client.tracks(ids), REST_TIMEOUT)
            for track in tracks or []:
                self._remember(str(track.id).split(":")[0], _track_meta(track))
        except Exception as exc:  # noqa: BLE001
            log.info("yandex: track details failed: %s", exc)
        finally:
            self._fetching.difference_update(ids)
        self.ctx.changed()

    def _remember(self, track_id: str, meta: TrackMeta) -> None:
        self._tracks[track_id] = meta
        self._tracks.move_to_end(track_id)
        while len(self._tracks) > TRACK_CACHE:
            self._tracks.popitem(last=False)

    async def _watch_app(self) -> None:
        """Keep :attr:`_app_view` to what the app on this computer plays, while it
        runs with our port (started by this plugin). Never starts the app."""
        page: Optional[Page] = None
        try:
            while True:
                app = self.desktop_app(SERVICE)
                view = None
                if app is None and page is not None:
                    await page.close()
                    page = None
                elif app is not None:
                    page = page or await app.attach()
                    if page is not None:
                        try:
                            view = _app_view(await page.evaluate(_bar_script()))
                        except (RuntimeError, asyncio.TimeoutError):
                            await page.close()  # the app closed: attach again next time
                            page = None
                if view != self._app_view:
                    self._app_view = view
                    if view is not None:
                        self._want_tracks([view.track_id])
                    self.ctx.changed()
                await asyncio.sleep(APP_WATCH)
        finally:
            if page is not None:
                await page.close()

    async def _likes_loop(self) -> None:
        from yandex_music.exceptions import UnauthorizedError  # noqa: PLC0415

        while True:
            try:
                # The whole list each time: an "unchanged since revision N"
                # answer parses as an EMPTY list, which would read as "you
                # like nothing" and empty every heart.
                liked = await asyncio.wait_for(self._client.users_likes_tracks(), REST_TIMEOUT)
                revision = (liked.revision if liked is not None else 0) or 0
                if liked is not None and liked.tracks is not None and (
                    not self._likes_revision or revision != self._likes_revision
                ):
                    self._likes = {str(t.id).split(":")[0] for t in liked.tracks}
                    self._likes_revision = revision or self._likes_revision or 1
                    self.ctx.changed()
            except UnauthorizedError:
                await self._restart_auth()
                return
            except Exception as exc:  # noqa: BLE001
                log.info("yandex: likes refresh failed: %s", exc)
            await asyncio.sleep(LIKES_REFRESH)

    # --- reporting -------------------------------------------------------------
    def services(self) -> list[ServiceState]:
        ready = self._status == "ready"
        return [
            ServiceState(
                service_id=SERVICE,
                name=self.name,
                status=self._status,
                message=self._message,
                can_search=ready,
                can_play=ready,
            )
        ]

    def sessions(self) -> list[Session]:
        app = self._app_session()
        ynison = self._ynison_sessions()
        if app is None:
            return ynison
        # The day Ynison lists the app, its session for the same song is the
        # app's playback twice: this computer's own reading wins.
        return [app] + [s for s in ynison if s.track_ref.split(":")[2:3] != [self._app_view.track_id]]

    def _app_session(self) -> Optional[Session]:
        view = self._app_view
        if view is None:
            return None
        meta = self._tracks.get(view.track_id)
        liked = view.liked
        if liked is None and self._likes_revision:
            liked = view.track_id in self._likes
        return Session(
            key=APP_SESSION,
            service_id=SERVICE,
            this_device=True,
            device_name="",
            # The app plays only Yandex Music: it is enough to pair with its OS session.
            exclusive_app_hints=list(APP_HINTS),
            status="playing" if view.playing else "paused",
            title=(meta.title if meta else "") or view.title,
            artist=(meta.artist if meta else "") or view.artist,
            album=meta.album if meta else "",
            artwork_url=meta.cover if meta else "",
            duration=meta.duration if meta else 0.0,
            track_ref=make_ref(SERVICE, TRACK, f"{view.track_id}:{view.album_id}"),
            track_url=f"https://music.yandex.ru/album/{view.album_id}/track/{view.track_id}",
            liked=liked,
            # Play, pause and seek go to the app's OS session; Astra sends only these here.
            controls={LIKE, UNLIKE},
        )

    def _ynison_sessions(self) -> list[Session]:
        from yandex_music.ynison import utils  # noqa: PLC0415
        from yandex_music.ynison.models import ynison_state  # noqa: PLC0415

        device = self._active_device()
        playable = self._current_playable()
        if self._state is None or device is None or playable is None:
            return []
        player = self._state.player_state
        status = player.status
        track_id = playable.playable_id
        meta = self._tracks.get(track_id)
        album_id = (playable.album_id_optional or "") or (meta.album_id if meta else "")
        position = utils.get_current_progress_ms(status) / 1000.0
        duration = (status.duration_ms or 0) / 1000.0 or (meta.duration if meta else 0.0)
        repeat = {
            ynison_state.PlayerStateOptionsRepeatMode.ONE: "track",
            ynison_state.PlayerStateOptionsRepeatMode.ALL: "context",
        }.get(player.player_queue.options.repeat_mode, "off")
        is_track = playable.playable_type == ynison_state.PlayablePlayableType.TRACK
        controls = {PLAY, PAUSE, NEXT, PREVIOUS, SEEK, VOLUME, QUEUE, PLAY_INTO, REPEAT}
        if is_track:
            controls |= {LIKE, UNLIKE}
        info = device.info
        return [
            Session(
                key=SERVICE,
                service_id=SERVICE,
                # A desktop app or a web player COULD be this computer; the
                # pairing rules (the song must agree) decide whether it is.
                this_device=info.type in (ynison_state.DeviceType.WEB, ynison_state.DeviceType.WEB_DESKTOP),
                device_name=info.title or "",
                shared_app_hints=APP_HINTS + BROWSER_HINTS,
                status="paused" if status.paused else "playing",
                title=(meta.title if meta else "") or playable.title or "",
                artist=meta.artist if meta else "",
                album=meta.album if meta else "",
                artwork_url=(meta.cover if meta else "") or _cover(playable.cover_url_optional),
                position=position,
                duration=duration,
                track_ref=make_ref(SERVICE, TRACK, f"{track_id}:{album_id}" if album_id else track_id)
                if is_track
                else "",
                track_url=(
                    f"https://music.yandex.ru/album/{album_id}/track/{track_id}"
                    if album_id
                    else f"https://music.yandex.ru/track/{track_id}"
                )
                if is_track
                else "",
                liked=(track_id in self._likes) if is_track and self._likes_revision else None,
                repeat=repeat,
                volume=int(round(((device.volume_info.volume if device.volume_info else 0.0) or device.volume) * 100)),
                controls=controls,
            )
        ]

    # --- answering -------------------------------------------------------------
    async def control(self, session_key: str, action: str, value: str) -> None:
        from yandex_music.exceptions import (  # noqa: PLC0415
            YnisonError,
            YnisonNoActiveDeviceError,
            YnisonQueueBoundaryError,
        )
        from yandex_music.ynison.models import ynison_state  # noqa: PLC0415

        if session_key == APP_SESSION:
            if action not in (LIKE, UNLIKE):
                raise MusicError(NOT_SUPPORTED, "Astra controls Yandex Music's app through Windows")
            await self._set_app_liked(action == LIKE)
            return
        if action in (LIKE, UNLIKE):
            await self._set_liked(action == LIKE)
            return
        player = self._require_player()
        try:
            if action == PLAY:
                await self._ynison.resume()
            elif action == PAUSE:
                await self._ynison.pause()
            elif action == NEXT:
                await self._ynison.next_track()
            elif action == PREVIOUS:
                await self._ynison.previous_track()
            elif action == VOLUME:
                await self._ynison.set_volume(max(0.0, min(1.0, float(value) / 100.0)))
            elif action == SEEK:
                status = player.status
                await self._send(
                    ynison_state.PutYnisonStateRequest(
                        update_playing_status=ynison_state.UpdatePlayingStatus(
                            playing_status=ynison_state.PlayingStatus(
                                progress_ms=max(0, int(float(value) * 1000)),
                                duration_ms=status.duration_ms,
                                paused=status.paused,
                                playback_speed=status.playback_speed or 1.0,
                                version=_version(self._ynison.device_id),
                            )
                        )
                    )
                )
            elif action == REPEAT:
                mode = {
                    "track": ynison_state.PlayerStateOptionsRepeatMode.ONE,
                    "context": ynison_state.PlayerStateOptionsRepeatMode.ALL,
                }.get(value, ynison_state.PlayerStateOptionsRepeatMode.NONE)
                queue = player.player_queue
                options = dataclasses.replace(queue.options, repeat_mode=mode)
                await self._put_queue(dataclasses.replace(queue, options=options), player.status)
            else:
                raise MusicError(NOT_SUPPORTED, f"Yandex Music cannot do '{action}'")
        except YnisonQueueBoundaryError as exc:
            raise MusicError(NOT_FOUND, "There is no track there in the queue") from exc
        except YnisonNoActiveDeviceError as exc:
            raise MusicError(NO_ACTIVE_DEVICE, "Nothing is playing Yandex Music. Open it on any device first.") from exc
        except YnisonError as exc:
            # Reconnecting (after sleep, a network change): say so, do not crash.
            raise MusicError(UNAVAILABLE, f"Yandex Music did not take the command: {exc}") from exc
        except ValueError as exc:
            raise MusicError(NOT_SUPPORTED, f"bad value for '{action}': {value!r}") from exc

    async def _set_liked(self, liked: bool) -> None:
        if self._client is None:
            raise MusicError(NOT_CONFIGURED, "Yandex Music is not connected")
        playable = self._current_playable()
        if playable is None:
            raise MusicError(NO_ACTIVE_DEVICE, "Nothing is playing on Yandex Music")
        await self._like_track(playable.playable_id, liked)

    async def _set_app_liked(self, liked: bool) -> None:
        """Like what the app plays with the app's own heart, so the app shows it
        at once; through the API when the heart cannot be pressed."""
        view = self._app_view
        if view is None:
            raise MusicError(NO_ACTIVE_DEVICE, "Yandex Music's app plays nothing")
        app = self.desktop_app(SERVICE)
        page = await app.attach() if app is not None else None
        if page is not None:
            try:
                pressed = await page.evaluate(_press_heart_script(view.track_id, liked)) == "pressed"
                shown = pressed and bool(await until(page, _heart_script(liked), APP_LIKE_WAIT))
            except (RuntimeError, asyncio.TimeoutError):
                shown = False
            finally:
                await page.close()
            if shown:
                (self._likes.add if liked else self._likes.discard)(view.track_id)
                self._app_view = dataclasses.replace(view, liked=liked)
                self.ctx.changed()
                return
        await self._like_track(view.track_id, liked)
        if self._app_view is not None and self._app_view.track_id == view.track_id:
            self._app_view = dataclasses.replace(self._app_view, liked=liked)
            self.ctx.changed()

    async def _like_track(self, track_id: str, liked: bool) -> None:
        if self._client is None:
            raise MusicError(NOT_CONFIGURED, "Yandex Music is not connected")
        call = self._client.users_likes_tracks_add if liked else self._client.users_likes_tracks_remove
        try:
            ok = await asyncio.wait_for(call(track_id), REST_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"Yandex Music did not save the like: {exc}") from exc
        if not ok:
            raise MusicError(UNAVAILABLE, "Yandex Music did not save the like")
        (self._likes.add if liked else self._likes.discard)(track_id)
        self._likes_revision = self._likes_revision or 1
        self.ctx.changed()

    async def _put_queue(self, queue, status) -> None:
        from yandex_music.ynison import utils  # noqa: PLC0415
        from yandex_music.ynison.models import ynison_state  # noqa: PLC0415

        # The last frame's progress is where playback WAS; re-sent with a
        # fresh version it would seek the track back there. Where it is now:
        status = dataclasses.replace(status, progress_ms=utils.get_current_progress_ms(status))
        await self._send(
            ynison_state.PutYnisonStateRequest(
                update_player_state=ynison_state.UpdatePlayerState(
                    player_state=ynison_state.PlayerState(
                        player_queue=dataclasses.replace(queue, version=_version(self._ynison.device_id)),
                        status=dataclasses.replace(status, version=_version(self._ynison.device_id)),
                    )
                )
            )
        )

    async def queue(self, session_key: str, limit: int) -> tuple[list[Item], int]:
        from yandex_music.ynison import utils  # noqa: PLC0415

        player = self._require_player()
        queue = player.player_queue
        order = utils.get_playback_order(queue)
        if not order:
            return [], -1
        try:
            here = order.index(queue.current_playable_index)
        except ValueError:
            here = 0
        start = max(0, here - 2)
        window = order[start : start + max(1, limit)]
        playables = [queue.playable_list[i] for i in window]
        self._want_tracks([p.playable_id for p in playables])
        # Give a cold cache one bounded chance to fill before answering.
        for _ in range(20):
            if not self._fetching:
                break
            await asyncio.sleep(0.1)
        items = []
        for index, playable in zip(window, playables):
            meta = self._tracks.get(playable.playable_id)
            items.append(
                Item(
                    ref=make_ref(SERVICE, QUEUE, str(index)),
                    kind=TRACK,
                    title=(meta.title if meta else "") or playable.title or "",
                    subtitle=meta.artist if meta else "",
                    album=meta.album if meta else "",
                    artwork_url=(meta.cover if meta else "") or _cover(playable.cover_url_optional),
                    duration=meta.duration if meta else 0.0,
                    liked=playable.playable_id in self._likes,
                    service_id=SERVICE,
                )
            )
        return items, here - start

    async def search(self, query: str, kind: str, limit: int) -> list[Item]:
        if self._client is None:
            raise MusicError(NOT_CONFIGURED, "Yandex Music is not connected")
        type_ = {TRACK: "track", ALBUM: "album", ARTIST: "artist", PLAYLIST: "playlist"}.get(kind, "all")
        try:
            found = await asyncio.wait_for(self._client.search(query, type_=type_), REST_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"Yandex Music search failed: {exc}") from exc
        if found is None:
            return []
        items: list[Item] = []
        if type_ == "all" and found.best is not None and found.best.result is not None:
            best = self._item(found.best.type, found.best.result)
            if best is not None:
                items.append(best)
        for group, item_kind in (
            (found.tracks, "track"),
            (found.albums, "album"),
            (found.artists, "artist"),
            (found.playlists, "playlist"),
        ):
            if group is None or (type_ != "all" and type_ != item_kind):
                continue
            for result in group.results or []:
                item = self._item(item_kind, result)
                if item is not None and all(item.ref != seen.ref for seen in items):
                    items.append(item)
        return items[:limit]

    def _item(self, kind: str, obj: Any) -> Optional[Item]:
        if kind == "track":
            return _track_item(obj, self._likes)
        if kind == "album":
            return Item(
                ref=make_ref(SERVICE, ALBUM, str(obj.id)),
                kind=ALBUM,
                title=obj.title or "",
                subtitle=_artist_line(obj.artists),
                artwork_url=_cover(obj.cover_uri),
                service_id=SERVICE,
            )
        if kind == "artist":
            cover = getattr(getattr(obj, "cover", None), "uri", None) or getattr(obj, "og_image", None)
            return Item(
                ref=make_ref(SERVICE, ARTIST, str(obj.id)),
                kind=ARTIST,
                title=obj.name or "",
                artwork_url=_cover(cover),
                service_id=SERVICE,
            )
        if kind == "playlist":
            owner = getattr(obj, "owner", None)
            cover = getattr(getattr(obj, "cover", None), "uri", None) or getattr(obj, "og_image", None)
            return Item(
                ref=make_ref(SERVICE, PLAYLIST, f"{obj.uid}:{obj.kind}"),
                kind=PLAYLIST,
                title=obj.title or "",
                subtitle=(getattr(owner, "name", None) or getattr(owner, "login", "") or ""),
                artwork_url=_cover(cover),
                service_id=SERVICE,
            )
        return None

    async def play(self, ref: str, query: str, kind: str, mode: str, session_key: str) -> Item:
        from yandex_music.ynison.models import ynison_state  # noqa: PLC0415

        # Nothing of this account plays anywhere: this computer's app plays it.
        # Ynison never lists the desktop app or a browser tab, so it cannot be
        # asked to; something already playing (a phone, a speaker) is.
        app = self.desktop_app(SERVICE)
        if (
            app is not None
            and self._active_device() is None
            and mode not in (NEXT_UP, END)
            and not session_key
            and not ref.startswith(f"{SERVICE}:{QUEUE}:")
        ):
            return await self._play_in_app(app, ref, query, kind)
        player = self._require_player(allow_inactive_device=True)
        if self._active_device() is None:
            device = self._available_device()
            if device is not None:
                await self._send(
                    ynison_state.PutYnisonStateRequest(
                        update_active_device=ynison_state.UpdateActiveDevice(
                            device_id_optional=device.info.device_id
                        )
                    )
                )
        if not ref:
            if kind == WAVE:
                ref = make_ref(SERVICE, WAVE, "user:onyourwave")
            else:
                found = await self.search(query, kind or TRACK, 1)
                if not found:
                    raise MusicError(NOT_FOUND, f"Nothing on Yandex Music matches '{query}'")
                ref = found[0].ref
        _, ref_kind, ident = split_ref(ref)

        queue = player.player_queue
        if ref_kind == WAVE:
            return await self._start_wave(ident)
        if ref_kind == QUEUE:
            index = int(ident)
            if not 0 <= index < len(queue.playable_list):
                raise MusicError(NOT_FOUND, "That track is no longer in the queue")
            status = ynison_state.PlayingStatus(progress_ms=0, duration_ms=0, paused=False, playback_speed=1.0)
            await self._put_queue(dataclasses.replace(queue, current_playable_index=index), status)
            return self._queue_item(queue.playable_list[index], index)

        tracks, entity_id, entity_type, label = await self._resolve(ref_kind, ident)
        if not tracks:
            raise MusicError(NOT_FOUND, "There is nothing to play there")
        playables = [
            ynison_state.Playable(
                playable_id=str(t.id).split(":")[0],
                album_id_optional=_track_meta(t).album_id or None,
                playable_type=ynison_state.PlayablePlayableType.TRACK,
                from_="astra",
                title=t.title or "",
            )
            for t in tracks
        ]
        for t in tracks:
            self._remember(str(t.id).split(":")[0], _track_meta(t))

        if mode in (NEXT_UP, END) and queue.playable_list:
            listed = list(queue.playable_list)
            at = len(listed) if mode == END else queue.current_playable_index + 1
            listed[at:at] = playables
            shuffle = queue.shuffle_optional
            if shuffle is not None and shuffle.playable_indices:
                # Indices after the insertion point move; the new ones play next / last.
                moved = [i + len(playables) if i >= at else i for i in shuffle.playable_indices]
                new = list(range(at, at + len(playables)))
                current = queue.current_playable_index
                pos = moved.index(current) + 1 if mode == NEXT_UP and current in moved else len(moved)
                moved[pos:pos] = new
                shuffle = dataclasses.replace(shuffle, playable_indices=moved)
            await self._put_queue(
                dataclasses.replace(queue, playable_list=listed, shuffle_optional=shuffle),
                player.status,
            )
        else:
            new_queue = ynison_state.PlayerQueue(
                entity_id=entity_id,
                entity_type=entity_type,
                current_playable_index=0,
                playable_list=playables,
                options=ynison_state.PlayerStateOptions(
                    repeat_mode=ynison_state.PlayerStateOptionsRepeatMode.NONE
                ),
                entity_context=ynison_state.PlayerQueueEntityContext.BASED_ON_ENTITY_BY_DEFAULT,
                from_optional="astra",
            )
            status = ynison_state.PlayingStatus(progress_ms=0, duration_ms=0, paused=False, playback_speed=1.0)
            await self._put_queue(new_queue, status)
        first = _track_item(tracks[0], self._likes)
        if label and ref_kind != TRACK:
            first.subtitle = f"{label} · {first.subtitle}" if first.subtitle else label
        return first

    async def _play_in_app(self, app: App, ref: str, query: str, kind: str) -> Item:
        """Play in Yandex Music's desktop app: its deep link opens the page, and
        its play button is pressed there (a deep link alone only shows it)."""
        if self._client is None:
            raise MusicError(NOT_CONFIGURED, "Yandex Music is not connected")
        if ref:
            _, ref_kind, ident = split_ref(ref)
            item = Item(ref=ref, kind=ref_kind, title="", service_id=SERVICE)
        elif kind == WAVE:
            ref_kind, ident = WAVE, "user:onyourwave"
            item = Item(ref=make_ref(SERVICE, WAVE, ident), kind=WAVE, title="My Wave", service_id=SERVICE)
        else:
            found = await self.search(query, kind or TRACK, 1)
            if not found:
                raise MusicError(NOT_FOUND, f"Nothing on Yandex Music matches '{query}'")
            item = found[0]
            _, ref_kind, ident = split_ref(item.ref)
        if ref_kind == TRACK and (":" not in ident or not item.title):
            # A track opens on its album's page: the reference may lack the album.
            tracks, _, _, _ = await self._resolve(TRACK, ident.split(":")[0])
            if not tracks:
                raise MusicError(NOT_FOUND, "There is no such track on Yandex Music")
            item = _track_item(tracks[0], self._likes)
            _, _, ident = split_ref(item.ref)
        link, part = _app_link(ref_kind, ident)
        if ref_kind == WAVE:
            steps, mark = _wave_steps(), _bar_track_script()
        else:
            steps = _app_steps(
                APP_TRACK_CONTROLS if ref_kind == TRACK else APP_PAGE_CONTROLS,
                part,
                item.title if ref_kind == TRACK else "",
                press=True,
            )
            mark = "location.href"
        try:
            played = await drive(app, [link], steps, self._spawn, mark)
        except OSError as exc:
            raise MusicError(UNAVAILABLE, f"Yandex Music's app did not start: {exc}") from exc
        if played is False:
            raise MusicError(UNAVAILABLE, "Yandex Music's app did not start playing")
        return item

    async def _start_wave(self, station: str) -> Item:
        """Start a wave ("My Wave" is ``user:onyourwave``) as the official apps
        do: a RADIO queue that names its rotor session, which the service then
        extends by itself. A plain list of the first batch would stop when
        the batch ran out."""
        from yandex_music.ynison.models import ynison_state as ys  # noqa: PLC0415

        try:
            session = await asyncio.wait_for(
                self._client.rotor_session_new(station, include_tracks_in_response=True), REST_TIMEOUT
            )
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"Yandex Music did not start the wave: {exc}") from exc
        tracks = [s.track for s in (session.sequence or []) if s.track is not None] if session else []
        if not tracks or not session.radio_session_id:
            raise MusicError(NOT_FOUND, "Yandex Music has nothing for this wave right now")
        for t in tracks:
            self._remember(str(t.id).split(":")[0], _track_meta(t))
        playables = [
            ys.Playable(
                playable_id=str(t.id).split(":")[0],
                album_id_optional=_track_meta(t).album_id or None,
                playable_type=ys.PlayablePlayableType.TRACK,
                from_="astra",
                title=t.title or "",
                track_info=ys.TrackInfo(track_source_key=0, batch_id_optional=session.batch_id or None),
            )
            for t in tracks
        ]
        wave = ys.PlayerQueueQueueWaveQueue(
            live_playable_index=0,
            entity_options=ys.PlayerQueueQueueWaveQueueEntityOptions(
                wave_entity_optional=ys.PlayerQueueQueueWaveQueueEntityOptionsWaveSession(
                    session_id=session.radio_session_id
                ),
                track_sources=[
                    ys.PlayerQueueQueueWaveQueueEntityOptionsTrackSourceWithKey(
                        key=0, wave_source=ys.PlayerQueueQueueWaveQueueEntityOptionsWaveSource()
                    )
                ],
            ),
        )
        new_queue = ys.PlayerQueue(
            entity_id=station,
            entity_type=ys.PlayerQueueEntityType.RADIO,
            queue=ys.PlayerQueueQueue(wave_queue=wave),
            current_playable_index=0,
            playable_list=playables,
            options=ys.PlayerStateOptions(repeat_mode=ys.PlayerStateOptionsRepeatMode.NONE),
            entity_context=ys.PlayerQueueEntityContext.BASED_ON_ENTITY_BY_DEFAULT,
            from_optional="astra",
        )
        status = ys.PlayingStatus(progress_ms=0, duration_ms=0, paused=False, playback_speed=1.0)
        await self._put_queue(new_queue, status)
        first = _track_item(tracks[0], self._likes)
        first.subtitle = f"My Wave · {first.subtitle}" if first.subtitle else "My Wave"
        return first

    def _queue_item(self, playable, index: int) -> Item:
        meta = self._tracks.get(playable.playable_id)
        return Item(
            ref=make_ref(SERVICE, QUEUE, str(index)),
            kind=TRACK,
            title=(meta.title if meta else "") or playable.title or "",
            subtitle=meta.artist if meta else "",
            service_id=SERVICE,
        )

    async def _resolve(self, kind: str, ident: str):
        """``(tracks, entity_id, entity_type, label)`` for a reference."""
        from yandex_music.ynison.models import ynison_state  # noqa: PLC0415

        types = ynison_state.PlayerQueueEntityType
        client = self._client
        try:
            if kind == TRACK:
                tracks = await asyncio.wait_for(client.tracks([ident]), REST_TIMEOUT)
                return list(tracks or []), "", types.VARIOUS, ""
            if kind == ALBUM:
                album = await asyncio.wait_for(client.albums_with_tracks(ident), REST_TIMEOUT)
                tracks = [t for volume in (album.volumes or []) for t in volume] if album else []
                return tracks, ident, types.ALBUM, album.title if album else ""
            if kind == ARTIST:
                result = await asyncio.wait_for(client.artists_tracks(ident, page_size=50), REST_TIMEOUT)
                tracks = list(result.tracks or []) if result else []
                return tracks, ident, types.ARTIST, ""
            if kind == PLAYLIST:
                uid, playlist_kind = ident.split(":", 1)
                playlist = await asyncio.wait_for(client.users_playlists(playlist_kind, uid), REST_TIMEOUT)
                shorts = (playlist.tracks or []) if playlist else []
                tracks = [s.track for s in shorts if getattr(s, "track", None) is not None]
                if not tracks and shorts:
                    tracks = await asyncio.wait_for(client.tracks([s.track_id for s in shorts][:200]), REST_TIMEOUT)
                return list(tracks or []), ident, types.PLAYLIST, playlist.title if playlist else ""
        except MusicError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"Yandex Music did not answer: {exc}") from exc
        raise MusicError(NOT_FOUND, f"Yandex Music cannot play a '{kind}'")

    # --- sign-in -----------------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        out = super().describe()
        if self._login:
            out["login"] = {
                "url": self._login["url"],
                "code": self._login["code"],
                "expires_in": max(0, int(self._login["expires_at"] - time.monotonic())),
            }
        return out

    async def connect(self, params: dict[str, Any]) -> dict[str, Any]:
        from yandex_music import ClientAsync  # noqa: PLC0415

        if self._ynison_refused and self.ctx.credentials.get(SERVICE).get("access_token"):
            # Signed in already, only the remote control was refused: Connect
            # retries it now (after a VPN was turned off) instead of signing in again.
            await self.stop()
            await self.start()
            return self.describe()
        client = ClientAsync()
        try:
            code = await asyncio.wait_for(client.request_device_code(device_name=DEVICE_TITLE), REST_TIMEOUT)
        except Exception as exc:  # noqa: BLE001
            raise MusicError(UNAVAILABLE, f"Yandex did not start the sign-in: {exc}") from exc
        self._login = {
            "url": code.verification_url,
            "code": code.user_code,
            "expires_at": time.monotonic() + code.expires_in,
        }
        self.ctx.open_url(code.verification_url)
        self._spawn(self._await_login(client, code))
        self.ctx.changed()
        return self.describe()

    async def _await_login(self, client, code) -> None:
        from yandex_music.exceptions import NetworkError  # noqa: PLC0415

        deadline = time.monotonic() + code.expires_in
        interval = max(1, code.interval or 5)
        try:
            while time.monotonic() < deadline:
                await asyncio.sleep(interval)
                try:
                    token = await asyncio.wait_for(client.poll_device_token(code.device_code), REST_TIMEOUT)
                except (NetworkError, asyncio.TimeoutError) as exc:
                    log.info("yandex: sign-in poll failed, retrying: %s", exc)
                    continue
                except Exception as exc:  # noqa: BLE001 — denied or expired
                    self._login = {}
                    self._set_status("error", f"Sign-in was not completed: {exc}")
                    return
                if token is None:
                    continue
                self.ctx.credentials.set(
                    SERVICE,
                    {
                        "access_token": token.access_token,
                        "refresh_token": token.refresh_token or "",
                        "expires_at": _token_expiry(token.expires_in),
                    },
                )
                self._login = {}
                generation = self._generation + 1
                await self.stop()
                if generation == self._generation:
                    task = asyncio.current_task()
                    if task is not None:
                        self._tasks.add(task)
                    self._likes.clear()
                    self._likes_revision = 0
                    self._tracks.clear()
                    await self.start()
                return
            self._login = {}
            self._set_status("signed_out", "The sign-in code expired. Try again.")
        except asyncio.CancelledError:
            raise
    async def disconnect(self) -> None:
        self.ctx.credentials.delete(SERVICE)
        await self.stop()
        self._tracks.clear()
        self._likes.clear()
        self._likes_revision = 0
        self._set_status("signed_out", NOT_SIGNED_IN)
