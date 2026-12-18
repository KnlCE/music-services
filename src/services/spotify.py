"""Spotify through its official Web API.

Spotify Connect is the API's model: whatever device the account plays on —
the desktop app, the web player, a phone, a speaker — is driven the same way,
so this adapter is a remote control for the account, not for one app.

Two facts shape everything here (Spotify's rules since February 2026):

- **Each person brings their own client ID.** A Development-mode app serves at
  most five allow-listed users and only while its owner has Premium; a shipped
  shared ID could serve nobody. The settings page walks a person through
  creating one, with the redirect address below.
- **Playback control needs Premium.** Spotify answers 403 PREMIUM_REQUIRED; that
  becomes the ``premium_required`` refusal. Liking works on any plan.

Sign-in is Authorization Code with PKCE (no client secret), redirected to a
loopback address, ``http://127.0.0.1:<port>/callback`` — Spotify no longer
accepts ``localhost``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets as _secrets
import socket
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import replace
from typing import Any, Optional

import httpx

from ..model import (
    ALBUM,
    ARTIST,
    AUTH,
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
    PREMIUM_REQUIRED,
    PREVIOUS,
    QUEUE,
    RATE_LIMITED,
    REPEAT,
    SEEK,
    SHUFFLE,
    TRACK,
    UNAVAILABLE,
    UNLIKE,
    VOLUME,
    Item,
    MusicError,
    ServiceState,
    Session,
    split_ref,
)
from .base import Adapter, Context
from .common import BROWSER_HINTS

log = logging.getLogger(__name__)

SERVICE = "spotify"
API = "https://api.spotify.com/v1"
AUTHORIZE = "https://accounts.spotify.com/authorize"
TOKEN = "https://accounts.spotify.com/api/token"
DEFAULT_PORT = 43821
SCOPES = " ".join(
    [
        "user-read-playback-state",
        "user-modify-playback-state",
        "user-read-currently-playing",
        "user-library-read",
        "user-library-modify",
        "playlist-read-private",
    ]
)

#: The Spotify desktop app as the OS names its session (classic installer,
#: Microsoft Store package, MPRIS). EXCLUSIVE — it plays nothing else — but
#: only claimed for the device whose name is this computer's.
APP_HINTS = ["spotify", "spotify.exe", "spotifyab.spotifymusic_zpdnekdrzrea0!spotify"]

POLL_PLAYING = 1.5
POLL_PAUSED = 4.0
POLL_IDLE = 10.0
POSITION_DRIFT = 1.0
LIKED_TTL = 30.0
LIKED_CACHE_SIZE = 256
#: How often a refused sign-in is tried again (a lapsed Premium comes back).
AUTH_RETRY = 60.0
LOGIN_TIMEOUT = 300.0
HTTP_TIMEOUT = 10.0
SEARCH_LIMIT = 10  # Spotify's own maximum since February 2026


def _is_auth_refusal(message: str) -> bool:
    """A 403 about the sign-in itself, as opposed to a player restriction."""
    lowered = message.lower()
    return any(
        marker in lowered
        for marker in ("oauth", "scope", "user not registered", "not registered in the developer dashboard", "token")
    )


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}/callback"


#: What the settings page and Astra say while nobody is signed in.
NOT_SIGNED_IN = "Not signed in. Press Connect and allow Astra on Spotify's page."


_TRACK_URI = re.compile(r"spotify:track:[A-Za-z0-9]{22}")


class SpotifyAdapter(Adapter):
    adapter_id = SERVICE
    name = "Spotify"

    def __init__(self, ctx: Context):
        super().__init__(ctx)
        self._http: Optional[httpx.AsyncClient] = None
        self._tokens: dict[str, Any] = {}
        self._tasks: set[asyncio.Task] = set()
        self._player: Optional[dict] = None
        self._player_at = time.monotonic()
        self._liked: OrderedDict[str, tuple[bool, float]] = OrderedDict()
        self._reported_session: Optional[Session] = None
        self._status = "signed_out"
        self._message = ""
        self._login: dict[str, Any] = {}
        self._hold_until = 0.0
        self._wake = asyncio.Event()
        #: One refresh at a time: the poll and a command may both find the
        #: access token expired, and a refresh token may be single-use.
        self._refreshing = asyncio.Lock()

    # --- settings ----------------------------------------------------------------
    def _client_id(self) -> str:
        return str(self.ctx.settings().get("spotify_client_id", "") or "").strip()

    def _port(self) -> int:
        try:
            return int(self.ctx.settings().get("spotify_redirect_port", DEFAULT_PORT))
        except (TypeError, ValueError):
            return DEFAULT_PORT

    # --- lifecycle -----------------------------------------------------------------
    async def start(self) -> None:
        self._http = httpx.AsyncClient(timeout=HTTP_TIMEOUT)
        self._tokens = self.ctx.credentials.get(SERVICE)
        if not self._client_id():
            self._set_status("signed_out", "Add your Spotify client ID first.")
            return
        if not self._tokens.get("refresh_token"):
            self._set_status("signed_out", NOT_SIGNED_IN)
            return
        self._set_status("ready", "")
        self._spawn(self._poll_loop())

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        if self._http is not None:
            await self._http.aclose()
        self._http = None
        self._player = None
        self._reported_session = None
        self._liked = OrderedDict()
        self._login = {}
        self.ctx.changed()

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _set_status(self, status: str, message: str) -> None:
        if (status, message) != (self._status, self._message):
            self._status = status
            self._message = message
            self.ctx.changed()

    # --- HTTP ------------------------------------------------------------------------
    async def _token(self) -> str:
        if not self._tokens.get("refresh_token"):
            raise MusicError(NOT_CONFIGURED, "Spotify is not connected")
        async with self._refreshing:
            if self._tokens.get("expires_at", 0) - 60 > time.time() and self._tokens.get("access_token"):
                return self._tokens["access_token"]
            try:
                response = await self._http.post(
                    TOKEN,
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": self._tokens["refresh_token"],
                        "client_id": self._tokens.get("client_id") or self._client_id(),
                    },
                )
            except httpx.HTTPError as exc:
                raise MusicError(UNAVAILABLE, f"Spotify is unreachable: {exc}") from exc
            if response.status_code in (400, 401):
                self._set_status("error", "Spotify sign-in expired. Connect again.")
                raise MusicError(AUTH, "Spotify sign-in expired")
            if response.status_code != 200:
                raise MusicError(UNAVAILABLE, f"Spotify could not renew the sign-in ({response.status_code})")
            try:
                self._store(response.json())
            except (ValueError, KeyError) as exc:
                raise MusicError(UNAVAILABLE, "Spotify answered the sign-in renewal with nonsense") from exc
            return self._tokens["access_token"]

    def _store(self, body: dict) -> None:
        self._tokens = {
            "access_token": body["access_token"],
            # A refresh may or may not rotate the refresh token.
            "refresh_token": body.get("refresh_token") or self._tokens.get("refresh_token", ""),
            "expires_at": time.time() + int(body.get("expires_in", 3600)),
            "client_id": self._tokens.get("client_id") or self._client_id(),
        }
        self.ctx.credentials.set(SERVICE, self._tokens)

    async def _api(self, method: str, path: str, *, params=None, json=None) -> Any:
        if self._http is None:
            raise MusicError(NOT_CONFIGURED, "Spotify is turned off")
        if time.monotonic() < self._hold_until:
            raise MusicError(RATE_LIMITED, "Spotify asked to wait", self._hold_until - time.monotonic())
        for attempt in range(2):
            token = await self._token()
            try:
                response = await self._http.request(
                    method,
                    API + path,
                    params=params,
                    json=json,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.HTTPError as exc:
                raise MusicError(UNAVAILABLE, f"Spotify is unreachable: {exc}") from exc
            if response.status_code == 401 and attempt == 0:
                self._tokens["expires_at"] = 0  # force a refresh, once
                continue
            return self._read(response)
        raise MusicError(AUTH, "Spotify refused the sign-in")

    def _read(self, response: httpx.Response) -> Any:
        code = response.status_code
        if code == 204 or not response.content:
            if code < 300:
                return None
        if code < 300:
            try:
                return response.json()
            except ValueError:
                return None
        reason = ""
        message = ""
        try:
            error = response.json().get("error", {})
            reason = str(error.get("reason", ""))
            message = str(error.get("message", ""))
        except (ValueError, AttributeError):
            pass
        if code == 429:
            wait = float(response.headers.get("Retry-After", "5") or 5)
            self._hold_until = time.monotonic() + wait
            raise MusicError(RATE_LIMITED, "Spotify asked to wait", wait)
        if code == 403 and reason == "PREMIUM_REQUIRED":
            raise MusicError(PREMIUM_REQUIRED, "Controlling Spotify playback needs Spotify Premium")
        if code == 404 and (reason == "NO_ACTIVE_DEVICE" or "device" in message.lower()):
            raise MusicError(NO_ACTIVE_DEVICE, "Nothing is playing Spotify. Open Spotify on any device first.")
        if code == 401:
            raise MusicError(AUTH, "Spotify refused the sign-in")
        if code == 403 and _is_auth_refusal(message):
            raise MusicError(AUTH, f"Spotify refused the sign-in: {message}")
        if code == 403:
            # "Player command failed: Restriction violated", ALREADY_PAUSED,
            # NO_NEXT_TRACK, a track the device may not skip: the player said
            # no to THIS command; the sign-in is fine.
            raise MusicError(NOT_SUPPORTED, f"Spotify did not allow that here: {message or reason or code}")
        if code == 404:
            raise MusicError(NOT_FOUND, message or "Spotify could not find that")
        raise MusicError(UNAVAILABLE, f"Spotify answered {code}: {message or reason}")

    # --- polling -------------------------------------------------------------------
    async def _poll_loop(self) -> None:
        while True:
            delay = POLL_IDLE
            try:
                player = await self._api("GET", "/me/player", params={"additional_types": "track,episode"})
                read_at = time.monotonic()
                if player and player.get("item"):
                    delay = POLL_PLAYING if player.get("is_playing") else POLL_PAUSED
                    await self._check_liked(player["item"])
                self._player = player
                self._player_at = read_at
                if self._status != "ready":
                    self._reported_session = next(iter(self.sessions()), None)
                    self._set_status("ready", "")
                else:
                    self._publish_session_change()
            except MusicError as exc:
                if exc.code == AUTH:
                    # A dead sign-in must not leave its last track "playing".
                    self._player = None
                    if self._status != "error":
                        self._reported_session = None
                        self._set_status("error", exc.message)
                    else:
                        self._publish_session_change()
                    delay = AUTH_RETRY
                else:
                    delay = max(POLL_IDLE, exc.retry_after)
                log.info("spotify poll: %s", exc.message)
            except Exception:  # noqa: BLE001
                log.exception("spotify poll failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), delay)
            except asyncio.TimeoutError:
                pass

    def _poke(self) -> None:
        """Re-read soon: a command changed something Spotify will report."""
        async def later():
            await asyncio.sleep(0.4)
            self._wake.set()

        self._spawn(later())

    def _remember_liked(self, uri: str, liked: bool) -> None:
        self._liked[uri] = (liked, time.monotonic() + LIKED_TTL)
        self._liked.move_to_end(uri)
        if len(self._liked) > LIKED_CACHE_SIZE:
            self._liked.popitem(last=False)

    def _cached_liked(self, uri: str) -> Optional[bool]:
        entry = self._liked.get(uri)
        return entry[0] if entry and time.monotonic() < entry[1] else None

    async def _check_liked(self, item: dict) -> None:
        uri = item.get("uri", "")
        if not uri.startswith("spotify:track:"):
            return
        cache = self._liked
        entry = cache.get(uri)
        if entry and time.monotonic() < entry[1]:
            cache.move_to_end(uri)
            return
        try:
            answer = await self._api("GET", "/me/library/contains", params={"uris": uri})
            # A successful like/unlike or a new sign-in supersedes this read.
            if cache is self._liked and cache.get(uri) is entry:
                if isinstance(answer, list) and answer and isinstance(answer[0], bool):
                    self._remember_liked(uri, answer[0])
        except MusicError as exc:
            log.info("spotify liked check: %s", exc.message)

    def _publish_session_change(self) -> None:
        old = self._reported_session
        new = next(iter(self.sessions()), None)
        if old is not None and new is not None:
            if replace(old, position=new.position, position_at=new.position_at) == new:
                expected = old.position
                if old.status == "playing":
                    expected += max(0.0, new.position_at - old.position_at)
                    if old.duration > 0:
                        expected = min(expected, old.duration)
                if abs(expected - new.position) <= POSITION_DRIFT:
                    return
        elif old is new:
            return
        self._reported_session = new
        self.ctx.changed()

    # --- reporting -----------------------------------------------------------------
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
        player = self._player
        if not player or not player.get("item"):
            return []
        item = player["item"]
        device = player.get("device") or {}
        name = str(device.get("name", ""))
        local = name.casefold() == socket.gethostname().casefold()
        web = name.casefold().startswith("web player")
        this_device = (device.get("type") == "Computer" and local) or web
        uri = item.get("uri", "")
        is_track = uri.startswith("spotify:track:")
        album = item.get("album") or item.get("show") or {}
        images = album.get("images") or item.get("images") or []
        controls = {PLAY, PAUSE, NEXT, PREVIOUS, SEEK, SHUFFLE, REPEAT, QUEUE, PLAY_INTO}
        if device.get("supports_volume", True):
            controls.add(VOLUME)
        if is_track:
            controls |= {LIKE, UNLIKE}
        progress = (player.get("progress_ms") or 0) / 1000.0
        return [
            Session(
                key=SERVICE,
                service_id=SERVICE,
                this_device=this_device,
                device_name=name,
                exclusive_app_hints=APP_HINTS if (this_device and not web) else [],
                shared_app_hints=BROWSER_HINTS if web else [],
                status="playing" if player.get("is_playing") else "paused",
                title=item.get("name", ""),
                artist=", ".join(a.get("name", "") for a in item.get("artists") or []) or album.get("publisher", ""),
                album=album.get("name", ""),
                artwork_url=images[0]["url"] if images else "",
                position=progress,
                duration=(item.get("duration_ms") or 0) / 1000.0,
                position_at=self._player_at,
                track_ref=uri if is_track else "",
                track_url=(item.get("external_urls") or {}).get("spotify", ""),
                liked=self._cached_liked(uri) if is_track else None,
                shuffle=bool(player.get("shuffle_state")),
                repeat={"track": "track", "context": "context"}.get(player.get("repeat_state"), "off"),
                volume=int(device.get("volume_percent", -1) if device.get("volume_percent") is not None else -1),
                controls=controls,
            )
        ]

    # --- answering -----------------------------------------------------------------
    async def control(self, session_key: str, action: str, value: str) -> None:
        if action in (LIKE, UNLIKE):
            item = (self._player or {}).get("item") or {}
            uri = item.get("uri", "")
            if not uri.startswith("spotify:track:"):
                raise MusicError(NOT_SUPPORTED, "Only a track can be liked")
            cache = self._liked
            await self._api("PUT" if action == LIKE else "DELETE", "/me/library", params={"uris": uri})
            if cache is self._liked:
                self._remember_liked(uri, action == LIKE)
                self._publish_session_change()
            return
        try:
            if action == PLAY:
                await self._api("PUT", "/me/player/play")
            elif action == PAUSE:
                await self._api("PUT", "/me/player/pause")
            elif action == NEXT:
                await self._api("POST", "/me/player/next")
            elif action == PREVIOUS:
                await self._api("POST", "/me/player/previous")
            elif action == SEEK:
                await self._api("PUT", "/me/player/seek", params={"position_ms": max(0, int(float(value) * 1000))})
            elif action == VOLUME:
                await self._api(
                    "PUT", "/me/player/volume", params={"volume_percent": max(0, min(100, int(float(value))))}
                )
            elif action == SHUFFLE:
                await self._api("PUT", "/me/player/shuffle", params={"state": "true" if value == "on" else "false"})
            elif action == REPEAT:
                state = value if value in ("track", "context") else "off"
                await self._api("PUT", "/me/player/repeat", params={"state": state})
            else:
                raise MusicError(NOT_SUPPORTED, f"Spotify cannot do '{action}'")
        except ValueError as exc:
            raise MusicError(NOT_SUPPORTED, f"bad value for '{action}': {value!r}") from exc
        self._poke()

    async def queue(self, session_key: str, limit: int) -> tuple[list[Item], int]:
        answer = await self._api("GET", "/me/player/queue") or {}
        current = answer.get("currently_playing")
        upcoming = answer.get("queue") or []
        items = [self._item(t) for t in ([current] if current else []) + upcoming]
        items = [i for i in items if i is not None][: max(1, limit)]
        return items, 0 if current else -1

    async def search(self, query: str, kind: str, limit: int) -> list[Item]:
        types = {TRACK: "track", ALBUM: "album", ARTIST: "artist", PLAYLIST: "playlist"}
        type_ = types.get(kind, "track,album,artist,playlist")
        answer = await self._api(
            "GET", "/search", params={"q": query, "type": type_, "limit": min(SEARCH_LIMIT, max(1, limit))}
        ) or {}
        items: list[Item] = []
        for group in ("tracks", "albums", "artists", "playlists"):
            for obj in (answer.get(group) or {}).get("items") or []:
                item = self._item(obj)
                if item is not None:
                    items.append(item)
        return items[:limit]

    def _item(self, obj: Optional[dict]) -> Optional[Item]:
        if not obj:
            return None
        uri = obj.get("uri", "")
        kind = uri.split(":")[1] if uri.count(":") >= 2 else ""
        images = obj.get("images") or (obj.get("album") or {}).get("images") or []
        artists = ", ".join(a.get("name", "") for a in obj.get("artists") or [])
        if kind == "track":
            subtitle = artists
        elif kind == "album":
            subtitle = artists
        elif kind == "playlist":
            subtitle = (obj.get("owner") or {}).get("display_name", "")
        elif kind == "artist":
            subtitle = ""
        else:
            return None
        return Item(
            ref=uri,
            kind=kind,
            title=obj.get("name", ""),
            subtitle=subtitle,
            album=(obj.get("album") or {}).get("name", ""),
            artwork_url=images[0]["url"] if images else "",
            duration=(obj.get("duration_ms") or 0) / 1000.0,
            liked=self._cached_liked(uri),
            service_id=SERVICE,
        )

    async def play(self, ref: str, query: str, kind: str, mode: str, session_key: str) -> Item:
        if not ref:
            found = await self.search(query, kind or TRACK, 1)
            if not found:
                raise MusicError(NOT_FOUND, f"Nothing on Spotify matches '{query}'")
            item = found[0]
        else:
            split_ref(ref)
            item = Item(ref=ref, kind=ref.split(":")[1], title="", service_id=SERVICE)
        if item.kind not in (TRACK, ALBUM, ARTIST, PLAYLIST):
            raise MusicError(NOT_SUPPORTED, "Spotify can play a track, an album, an artist or a playlist")
        try:
            device_id = await self._target_device()
            params = {"device_id": device_id} if device_id else None
            if mode in (NEXT_UP, END):
                if item.kind != TRACK:
                    raise MusicError(NOT_SUPPORTED, "Spotify can only queue single tracks")
                await self._api("POST", "/me/player/queue", params={"uri": item.ref, **(params or {})})
            elif item.kind == TRACK:
                await self._api("PUT", "/me/player/play", params=params, json={"uris": [item.ref]})
            else:
                await self._api("PUT", "/me/player/play", params=params, json={"context_uri": item.ref})
        except MusicError as exc:
            # No Spotify open, or an account Spotify Connect will not take orders
            # from: this computer's app, started on the track, plays it.
            if exc.code not in (NO_ACTIVE_DEVICE, PREMIUM_REQUIRED) or mode in (NEXT_UP, END) or session_key:
                raise
            await self._play_in_app(item, exc)
        self._poke()
        return item

    async def _play_in_app(self, item: Item, refused: MusicError) -> None:
        """Start Spotify's desktop app on the track. A running Spotify takes a
        track link as a page to show, so it is restarted: started with one, it
        plays it."""
        app = self.desktop_app(SERVICE)
        if app is None or item.kind != TRACK or not _TRACK_URI.fullmatch(item.ref):
            raise refused
        try:
            await app.start_with([f"--uri={item.ref}"])
        except OSError as exc:
            raise MusicError(UNAVAILABLE, f"Spotify did not start: {exc}") from exc

    async def _target_device(self) -> str:
        """The device to play on: the active one, else this computer, else any."""
        if (self._player or {}).get("device", {}).get("is_active"):
            return ""
        answer = await self._api("GET", "/me/player/devices") or {}
        devices = [d for d in answer.get("devices") or [] if not d.get("is_restricted")]
        if not devices:
            raise MusicError(NO_ACTIVE_DEVICE, "No Spotify app is open. Open Spotify on any device first.")
        host = socket.gethostname().casefold()
        devices.sort(key=lambda d: (not d.get("is_active"), str(d.get("name", "")).casefold() != host))
        return devices[0].get("id", "")

    # --- sign-in -----------------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        out = super().describe()
        out["redirect_uri"] = redirect_uri(self._port())
        out["client_id_set"] = bool(self._client_id())
        if self._login:
            out["login"] = {"url": self._login["url"]}
        return out

    async def connect(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._login:
            # The listener of the sign-in in progress still holds the port.
            self.ctx.open_url(self._login["url"])
            return self.describe()
        client_id = self._client_id()
        if not client_id:
            raise MusicError(NOT_CONFIGURED, "Add your Spotify client ID in the settings first")
        verifier = _secrets.token_urlsafe(64)[:96]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = _secrets.token_urlsafe(24)
        port = self._port()
        url = AUTHORIZE + "?" + urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri(port),
                "code_challenge_method": "S256",
                "code_challenge": challenge,
                "state": state,
                "scope": SCOPES,
            }
        )
        loop = asyncio.get_running_loop()
        arrived: asyncio.Future = loop.create_future()

        async def on_request(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                line = (await asyncio.wait_for(reader.readline(), 5)).decode("latin-1")
                target = line.split(" ")[1] if line.count(" ") >= 2 else ""
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(target).query)
                good = query.get("state", [""])[0] == state and "code" in query
                body = (
                    "Astra is connected to Spotify. You can close this tab."
                    if good
                    else "Spotify did not connect. Go back to Astra and try again."
                )
                writer.write(
                    (
                        "HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                        f"Content-Length: {len(body.encode())}\r\nConnection: close\r\n\r\n{body}"
                    ).encode()
                )
                await writer.drain()
                # Only Spotify's redirect, with the state we sent, decides the
                # sign-in: any other request to /callback (a page the user has
                # open can make one) is answered and ignored.
                if (
                    urllib.parse.urlsplit(target).path == "/callback"
                    and query.get("state", [""])[0] == state
                    and not arrived.done()
                ):
                    arrived.set_result(query if good else {"error": query.get("error", ["denied"])})
            except Exception:  # noqa: BLE001
                pass
            finally:
                writer.close()

        try:
            server = await asyncio.start_server(on_request, "127.0.0.1", port)
        except OSError as exc:
            raise MusicError(UNAVAILABLE, f"Port {port} is busy; choose another redirect port") from exc
        self._login = {"url": url}
        self.ctx.open_url(url)
        self.ctx.changed()
        self._spawn(self._await_login(server, arrived, verifier, client_id, port))
        return self.describe()

    async def _await_login(self, server, arrived, verifier: str, client_id: str, port: int) -> None:
        try:
            query = await asyncio.wait_for(arrived, LOGIN_TIMEOUT)
            if "code" not in query:
                self._set_status("error", "Spotify sign-in was cancelled")
                return
            response = await self._http.post(
                TOKEN,
                data={
                    "grant_type": "authorization_code",
                    "code": query["code"][0],
                    "redirect_uri": redirect_uri(port),
                    "client_id": client_id,
                    "code_verifier": verifier,
                },
            )
            if response.status_code != 200:
                self._set_status("error", f"Spotify refused the sign-in ({response.status_code})")
                return
            self._tokens = {"client_id": client_id}
            self._store(response.json())
            self._liked = OrderedDict()
            self._set_status("ready", "")
            self._tasks.discard(asyncio.current_task())
            if not any(not t.done() for t in self._tasks):
                self._spawn(self._poll_loop())
        except asyncio.TimeoutError:
            self._set_status("signed_out", "The Spotify sign-in timed out. Try again.")
        finally:
            self._login = {}
            server.close()
            self.ctx.changed()

    async def disconnect(self) -> None:
        self.ctx.credentials.delete(SERVICE)
        self._tokens = {}
        await self.stop()
        self._set_status("signed_out", NOT_SIGNED_IN)
