"""Web players through the WebNowPlaying browser extension.

SoundCloud, VK Music, Deezer and the web versions of the big services have no
API a desktop app may use — but the open-source WebNowPlaying extension
(Chrome, Edge, Firefox) reads every supported music site in the browser and
connects, as a WebSocket CLIENT, to "adapters" listening on this computer. This
adapter is one: the user adds a custom adapter with our port in the
extension's settings, once.

What it gives: what the tab plays, play/pause, skip, seek, volume, shuffle,
repeat and — on sites that have it — the like button, pressed in the site
itself. What it cannot give: a queue or a catalogue search; a web page exposes
neither.

The wire is WebNowPlaying's communication revision 3 (keifufu/WebNowPlaying,
``src/extension/sw/socket.ts``):

- adapter → extension, once on connect:
  ``ADAPTER_VERSION <version>;WNPLIB_REVISION 3``
- extension → adapter: ``0 <id> <data>`` (player added), ``1 <id> <data>``
  (updated: only the changed fields are non-empty), ``2 <id>`` (removed),
  ``3 <event id> <1|2>`` (an event succeeded / failed), ``4 <0|1>`` (a
  setting), and binary cover images, which we do not need.
- adapter → extension: ``<id> <event id> <event> <data>``.

``<data>`` is 26 fields joined by ``|`` (a ``|`` inside a value is ``\\|``),
where an empty field means "unchanged" and U+0001 means "the empty string".
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import quote

from websockets.exceptions import ConnectionClosed

from ..model import (
    LIKE,
    NEXT,
    NOT_CONFIGURED,
    NOT_FOUND,
    NOT_SUPPORTED,
    PAUSE,
    PLAY,
    PLAYLIST,
    PREVIOUS,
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
)
from .base import Adapter, Context
from .common import BROWSER_HINTS, https

log = logging.getLogger(__name__)

SERVICE = "wnp"
DEFAULT_PORT = 6420
ADAPTER_VERSION = "0.1.0"
REVISION = "3"
EVENT_TIMEOUT = 3.0
PLAY_TIMEOUT = 45.0
#: Tabs one browser may report; more is not a browser.
MAX_PLAYERS = 64

# Message types the extension sends (rev 3).
PLAYER_ADDED = "0"
PLAYER_UPDATED = "1"
PLAYER_REMOVED = "2"
EVENT_RESULT = "3"

# Events the adapter sends.
TRY_SET_STATE = 0
TRY_SKIP_PREVIOUS = 1
TRY_SKIP_NEXT = 2
TRY_SET_POSITION = 3
TRY_SET_VOLUME = 4
TRY_SET_RATING = 5
TRY_SET_REPEAT = 6
TRY_SET_SHUFFLE = 7

# The extension's enums.
STATE_PLAYING, STATE_PAUSED = 0, 1
RATING_NONE, RATING_LIKE, RATING_LIKE_DISLIKE, RATING_SCALE = 0, 1, 2, 3
REPEAT_NONE, REPEAT_ALL, REPEAT_ONE = 1, 2, 4

FIELDS = (
    "id",
    "name",
    "title",
    "artist",
    "album",
    "cover",
    "state",
    "position",
    "duration",
    "volume",
    "rating",
    "repeat",
    "shuffle",
    "rating_system",
    "available_repeat",
    "can_set_state",
    "can_skip_previous",
    "can_skip_next",
    "can_set_position",
    "can_set_volume",
    "can_set_rating",
    "can_set_repeat",
    "can_set_shuffle",
    "created_at",
    "updated_at",
    "active_at",
)
TEXT_FIELDS = {"name", "title", "artist", "album", "cover"}

WEB_SERVICES: dict[str, dict[str, str]] = {
    "vk": {
        "title": "VK Music",
        "home": "https://vk.ru/music",
        "liked": "https://vk.ru/music",
        "playlists": "https://vk.ru/music",
        "search": "https://vk.ru/audios?q={q}",
    },
    "yandex": {
        "title": "Yandex Music",
        "home": "https://music.yandex.ru/home",
        "liked": "https://music.yandex.ru/collection",
        "playlists": "https://music.yandex.ru/collection",
        "search": "https://music.yandex.ru/search?text={q}",
    },
    "ytmusic": {
        "title": "YouTube Music",
        "home": "https://music.youtube.com/",
        "liked": "https://music.youtube.com/playlist?list=LM",
        "playlists": "https://music.youtube.com/library/playlists",
        "search": "https://music.youtube.com/search?q={q}",
    },
    "spotify": {
        "title": "Spotify",
        "home": "https://open.spotify.com/",
        "liked": "https://open.spotify.com/collection/tracks",
        "playlists": "https://open.spotify.com/collection/playlists",
        "search": "https://open.spotify.com/search/{q}",
    },
    "soundcloud": {
        "title": "SoundCloud",
        "home": "https://soundcloud.com/discover",
        "liked": "https://soundcloud.com/you/likes",
        "playlists": "https://soundcloud.com/you/sets",
        "search": "https://soundcloud.com/search?q={q}",
    },
}

_SERVICE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("yandex", re.compile(r"\b(?:яндекс(?:\s+музык[аеуи])?|yandex(?:\s+music)?)\b", re.IGNORECASE)),
    ("ytmusic", re.compile(r"\b(?:ютуб(?:\s+музык[аеуи])?|ютюб(?:\s+музык[аеуи])?|youtube\s+music|yt\s*music|ytmusic)\b", re.IGNORECASE)),
    ("spotify", re.compile(r"\b(?:спотифа[йеяю]|spotify)\b", re.IGNORECASE)),
    ("soundcloud", re.compile(r"\b(?:саундклауд[аеу]?|soundcloud)\b", re.IGNORECASE)),
    ("vk", re.compile(r"\b(?:вк(?:\s+музык[аеуи])?|вконтакте|vk(?:\s+music)?)\b", re.IGNORECASE)),
)

_LIKED_PATTERN = re.compile(
    r"(?:лайкнут\w*|любим\w*|мне\s+нравит\w*|мо[яи]\s+(?:музык\w*|трек\w*|песн\w*|аудио\w*)|избранн\w*|liked\s+(?:songs|tracks|music)|favou?rites?|my\s+(?:music|tracks|songs))",
    re.IGNORECASE,
)

_WAVE_PATTERN = re.compile(
    r"(?:мо[яю]\s+волн\w*|вк\s+микс\w*|vk\s+mix|микс\s+дня|my\s+vibe|\bволн[ауы]\b|\bмикс\b)",
    re.IGNORECASE,
)

_PLAYLIST_PREFIX = re.compile(
    r"^(?:плейлист|плей\s*лист|playlist)\s*[:\-]?\s*",
    re.IGNORECASE,
)


def _extract_service_from_query(query: str) -> tuple[Optional[str], str]:
    text = (query or "").strip()
    if not text:
        return None, ""
    for service_id, pattern in _SERVICE_PATTERNS:
        if pattern.search(text):
            cleaned = re.sub(r"\b(?:в|на|из|через|in|on|from)\s+" + pattern.pattern, " ", text, flags=re.IGNORECASE)
            cleaned = pattern.sub(" ", cleaned)
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-—:")
            return service_id, cleaned
    return None, text


def _is_liked_query(query: str) -> bool:
    return bool(query and _LIKED_PATTERN.search(query))


def _is_wave_query(query: str, kind: str) -> bool:
    return kind == WAVE or bool(query and _WAVE_PATTERN.search(query))


def _strip_playlist_prefix(query: str) -> str:
    stripped = (query or "").strip().strip("\"'«»")
    if re.fullmatch(r"(?:мой\s+|мои\s+|my\s+)?(?:плейлист|плейлисты|playlist|playlists)", stripped, flags=re.IGNORECASE):
        return ""
    if re.match(r"^плейлист\s+дня\b", stripped, flags=re.IGNORECASE):
        return stripped
    return _PLAYLIST_PREFIX.sub("", stripped).strip(" \"'«»")


#: The sites worth a session, by the extension's site name. YouTube is one: the
#: browser has ONE media session for all its tabs, so a video left without a
#: session of its own vanished whenever music took that one over (the owner,
#: 2026-12-07). Other video sites (Twitch, Netflix) stay with the browser's.
SITES = {
    "SoundCloud": ("soundcloud", "SoundCloud"),
    "VK": ("vk", "VK Music"),
    "VK Music": ("vk", "VK Music"),
    "VKontakte": ("vk", "VK Music"),
    "vk.com": ("vk", "VK Music"),
    "vk.ru": ("vk", "VK Music"),
    "Generic": ("web", "Web Player"),
    "Yandex Music": ("yandex", "Yandex Music"),
    "Spotify": ("spotify", "Spotify"),
    "YouTube Music": ("ytmusic", "YouTube Music"),
    "Deezer": ("deezer", "Deezer"),
    "Apple Music": ("applemusic", "Apple Music"),
    "Tidal": ("tidal", "TIDAL"),
    "Bandcamp": ("bandcamp", "Bandcamp"),
    "Pandora": ("pandora", "Pandora"),
    "YouTube": ("youtube", "YouTube"),
}

#: An extension page connects with its own scheme as the Origin; a web page
#: sends its site, and is refused. (A local program can send any Origin it
#: likes; it is no less trusted than this plugin is.)
EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://", "safari-web-extension://", "extension://")

_UNESCAPED_BAR = re.compile(r"(?<!\\)\|")


def parse_fields(data: str) -> dict[str, Any]:
    """One ``<data>`` blob → the fields it carries (absent = unchanged)."""
    parts = _UNESCAPED_BAR.split(data)
    out: dict[str, Any] = {}
    for name, raw in zip(FIELDS, parts):
        if raw == "":
            continue
        raw = raw.replace("\\|", "|")
        if name in TEXT_FIELDS:
            out[name] = "" if raw == "\x01" else raw
            continue
        try:
            number = float(raw)
        except ValueError:
            continue
        if not math.isfinite(number):
            continue  # a live stream's "Infinity" duration is no duration
        out[name] = int(number) if number.is_integer() else number
    return out


@dataclass
class Player:
    """One browser tab's player, as the extension last described it."""

    key: str
    fields: dict[str, Any] = field(default_factory=dict)

    def get(self, name: str, default: Any = None) -> Any:
        return self.fields.get(name, default)

    @property
    def site(self) -> Optional[tuple[str, str]]:
        name = self.get("name", "")
        if not name:
            return None
        found = SITES.get(name)
        if found is not None:
            return found
        low = name.lower()
        for key, value in SITES.items():
            if key.lower() == low:
                return value
        return None

    def liked(self) -> Optional[bool]:
        system = self.get("rating_system", RATING_NONE)
        if system == RATING_NONE:
            return None
        rating = self.get("rating", 0)
        return rating >= 4 if system == RATING_SCALE else rating == 5

    def controls(self) -> set[str]:
        controls: set[str] = set()
        if self.get("can_set_state"):
            controls |= {PLAY, PAUSE}
        if self.get("can_skip_next"):
            controls.add(NEXT)
        if self.get("can_skip_previous"):
            controls.add(PREVIOUS)
        if self.get("can_set_position"):
            controls.add(SEEK)
        if self.get("can_set_volume"):
            controls.add(VOLUME)
        if self.get("can_set_rating") and self.get("rating_system", RATING_NONE) != RATING_NONE:
            controls |= {LIKE, UNLIKE}
        # The extension's own repeat handler also checks `canSetRating` (a bug
        # of its own) and that the site offers the mode, so offer it only then.
        if self.get("can_set_repeat") and self.get("can_set_rating") and int(self.get("available_repeat", 0)) & (REPEAT_ALL | REPEAT_ONE):
            controls.add(REPEAT)
        if self.get("can_set_shuffle"):
            controls.add(SHUFFLE)
        return controls

    def session(self) -> Optional[Session]:
        site = self.site
        if site is None or not self.get("title"):
            return None
        service_id, name = site
        state = self.get("state", 2)
        repeat = self.get("repeat", REPEAT_NONE)
        return Session(
            key=self.key,
            service_id=service_id,
            this_device=True,
            device_name=f"{name} (browser)",
            shared_app_hints=list(BROWSER_HINTS),
            status="playing" if state == STATE_PLAYING else "paused" if state == STATE_PAUSED else "stopped",
            title=self.get("title", ""),
            artist=self.get("artist", ""),
            album=self.get("album", ""),
            artwork_url=https(self.get("cover", "")) if self.get("cover", "").startswith(("https://", "//")) else "",
            position=float(self.get("position", 0)),
            duration=float(self.get("duration", 0)),
            liked=self.liked(),
            shuffle=bool(self.get("shuffle", 0)),
            repeat="track" if repeat == REPEAT_ONE else "context" if repeat == REPEAT_ALL else "off",
            volume=int(self.get("volume", -1)),
            controls=self.controls(),
        )


def one_per_playback(sessions: list[Session]) -> list[Session]:
    """One session per tab that two extensions both report.

    Astra's own bridge and the official WebNowPlaying extension may both be
    connected and read the same tab: the same site, title and artist, from two
    browsers' connections. The one kept is the one with more controls, then the
    first; never the one that plays: the two report a play or a pause a moment
    apart, and the kept one flipped between them on every press, so Astra saw
    the player go and another come (the owner's island lost its player). Two
    tabs of ONE extension are two playbacks, the same video in both included.
    """
    kept: list[Session] = []
    for session in sessions:
        twin = next(
            (
                i
                for i, other in enumerate(kept)
                if _playback(other) == _playback(session) and _browser(other) != _browser(session)
            ),
            None,
        )
        if twin is None:
            kept.append(session)
        elif len(session.controls) > len(kept[twin].controls):
            kept[twin] = session
    return kept


def readable_players(connections: Iterable["_Connection"]) -> list[Player]:
    """The tabs to report, from every connected extension.

    Where Astra's own bridge is connected from a browser, it alone reads that
    browser's tabs: one stable session per tab (Chrome's tab id), pressed in
    that tab. The official WebNowPlaying extension in the same browser is not
    heard: it counts a YouTube preview under the pointer as playing and renews
    its ids on every page load, so its copy of the same tabs made a video
    another tab had paused look like a second player that plays (the owner,
    2026-12-07). Without the bridge, the official extension is heard as
    before, except for YouTube videos, which only the bridge reads.
    """
    connections = list(connections)
    bridged = {conn.user_agent for conn in connections if conn.bridge}
    out: list[Player] = []
    for conn in connections:
        if not conn.bridge and conn.user_agent in bridged:
            continue
        for player in conn.players.values():
            site = player.site
            if not conn.bridge and site is not None and site[0] == "youtube":
                continue
            out.append(player)
    return out


def _user_agent(socket) -> str:
    """The browser an extension connects from (the handshake's User-Agent)."""
    request = getattr(socket, "request", None)
    return request.headers.get("User-Agent", "") if request is not None else ""


def _playback(session: Session) -> tuple[str, str, str]:
    return (session.service_id, session.title.strip().casefold(), session.artist.strip().casefold())


def _browser(session: Session) -> str:
    """The connection that reported it: ``wnp.<n>`` of ``_Connection.key``."""
    return session.key.partition("-")[0]


class _Connection:
    """One browser's extension, connected to us."""

    def __init__(self, number: int, socket):
        self.number = number
        self.socket = socket
        self.players: dict[str, Player] = {}
        #: Astra Music Bridge said hello (``ASTRA_BRIDGE <version>``).
        self.bridge = False
        self.user_agent = _user_agent(socket)
        self.waiting: dict[str, asyncio.Future] = {}
        self.scan_waiting: dict[str, asyncio.Future] = {}
        self.play_waiting: dict[str, asyncio.Future] = {}
        self.confirms_playback = False
        self.events = itertools.count(1)

    def key(self, player_id: str) -> str:
        return f"{SERVICE}.{self.number}-{player_id}"


#: What the settings page and Astra say while no browser is connected.
NO_BROWSER = "No browser is connected. Install the WebNowPlaying extension and open a music site."


class WebNowPlayingAdapter(Adapter):
    adapter_id = SERVICE
    name = "Web players"

    def __init__(self, ctx: Context):
        super().__init__(ctx)
        self._server = None
        self._connections: dict[int, _Connection] = {}
        self._numbers = itertools.count(1)
        self._status = "disabled"
        self._message = ""
        self._port = DEFAULT_PORT
        self._last_service = "vk"

    # --- lifecycle -------------------------------------------------------------
    async def start(self) -> None:
        try:
            self._port = int(self.ctx.settings().get("wnp_port", DEFAULT_PORT))
        except (TypeError, ValueError):
            self._port = DEFAULT_PORT
        from websockets.asyncio.server import serve  # noqa: PLC0415

        try:
            self._server = await serve(
                self._serve,
                "127.0.0.1",
                self._port,
                process_request=self._check_origin,
                # The extension sends every tab's cover as a PNG frame before
                # the player; 1 MiB (the default) closes the socket on a big
                # one, and the extension reconnects and resends it forever.
                max_size=2**24,
                ping_interval=None,
                ping_timeout=None,
            )
        except OSError as exc:
            self._set_status("error", f"Port {self._port} is taken by another program: {exc.strerror or exc}")
            return
        self._set_status("signed_out", NO_BROWSER)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2)
            except asyncio.TimeoutError:
                pass
        self._server = None
        self._connections.clear()
        self._status = "disabled"
        self.ctx.changed()

    def _set_status(self, status: str, message: str) -> None:
        self._status, self._message = status, message
        self.ctx.changed()

    @staticmethod
    def _check_origin(connection, request):
        origin = request.headers.get("Origin", "")
        if origin and not origin.startswith(EXTENSION_ORIGINS):
            return connection.respond(403, "Only the WebNowPlaying extension may connect.\n")
        return None

    # --- the socket ------------------------------------------------------------
    async def _serve(self, socket) -> None:
        conn = _Connection(next(self._numbers), socket)
        self._connections[conn.number] = conn
        self._set_status("ready", "")
        try:
            await socket.send(f"ADAPTER_VERSION {ADAPTER_VERSION};WNPLIB_REVISION {REVISION}")
            async for message in socket:
                if isinstance(message, str):
                    self._on_message(conn, message)
        except Exception as exc:  # noqa: BLE001 — a closed tab is not an error
            log.debug("wnp connection %s closed: %s", conn.number, exc)
        finally:
            self._connections.pop(conn.number, None)
            for waiter in conn.waiting.values():
                if not waiter.done():
                    waiter.set_result(False)
            for waiter in conn.scan_waiting.values():
                if not waiter.done():
                    waiter.set_result([])
            for waiter in conn.play_waiting.values():
                if not waiter.done():
                    waiter.set_result(None)
            if not self._connections and self._server is not None:
                self._status, self._message = "signed_out", NO_BROWSER
            self.ctx.changed()

    def _on_message(self, conn: _Connection, message: str) -> None:
        kind, _, rest = message.partition(" ")
        if kind in (PLAYER_ADDED, PLAYER_UPDATED):
            player_id, _, data = rest.partition(" ")
            player = conn.players.get(player_id)
            previous = player.session() if player is not None else None
            if player is None or kind == PLAYER_ADDED:
                if player is None and len(conn.players) >= MAX_PLAYERS:
                    return
                player = conn.players[player_id] = Player(conn.key(player_id))
            known = bool(player.get("name"))
            player.fields.update(parse_fields(data))
            if not known and player.get("name"):
                # Once per tab: which sites the extension reads, and whether
                # this plugin will show them, is what a "nothing happens" needs.
                log.info(
                    "wnp: browser %s reports a %r tab (%s)",
                    conn.number,
                    player.get("name"),
                    "a music site" if player.site else "not a music site, ignored",
                )
            current = player.session()
            if current is not None and current.service_id in WEB_SERVICES:
                self._last_service = current.service_id
            if previous != current and any(
                session is not None and not self.ctx.covered(session.service_id)
                for session in (previous, current)
            ):
                self.ctx.changed()
        elif kind == PLAYER_REMOVED:
            removed = conn.players.pop(rest.strip(), None)
            session = removed.session() if removed is not None else None
            if session is not None and not self.ctx.covered(session.service_id):
                self.ctx.changed()
        elif kind == "ASTRA_BRIDGE":
            if not conn.bridge:
                conn.bridge = True
                log.info("wnp: browser %s is Astra Music Bridge %s", conn.number, rest.strip())
                self.ctx.changed()
        elif kind == EVENT_RESULT:
            event_id, _, result = rest.partition(" ")
            waiter = conn.waiting.pop(event_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(result.strip() == "1")
        elif kind == "PLAY_CONFIRMATION":
            conn.confirms_playback = True
        elif kind == "PLAY_RESULT":
            req_id, _, payload_text = rest.partition(" ")
            waiter = conn.play_waiting.pop(req_id, None)
            if waiter is not None and not waiter.done():
                try:
                    result = json.loads(payload_text)
                except json.JSONDecodeError:
                    result = None
                waiter.set_result(result if isinstance(result, dict) else {})
        elif kind == "SCAN_RESULT":
            req_id, _, payload_text = rest.partition(" ")
            waiter = conn.scan_waiting.pop(req_id, None)
            if waiter is not None and not waiter.done():
                try:
                    waiter.set_result(json.loads(payload_text))
                except json.JSONDecodeError:
                    waiter.set_result([])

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
        out: list[Session] = []
        for player in readable_players(self._connections.values()):
            session = player.session()
            if session is None or self.ctx.covered(session.service_id):
                continue
            out.append(session)
        return one_per_playback(out)

    def describe(self) -> dict[str, Any]:
        out = super().describe()
        out["port"] = self._port
        out["browsers"] = len(self._connections)
        return out

    # --- answering ---------------------------------------------------------------
    def _find(self, session_key: str) -> tuple[_Connection, str, Player]:
        for conn in self._connections.values():
            for player_id, player in conn.players.items():
                if player.key == session_key:
                    return conn, player_id, player
        raise MusicError(NOT_FOUND, "That browser tab is no longer playing")

    def supports_service(self, service_id: str) -> bool:
        return self._status == "ready" and service_id in WEB_SERVICES

    def _resolve_target_service(
        self,
        explicit_service: str,
        query_service: Optional[str],
        session_key: str,
        sessions: list[Session],
    ) -> str:
        if explicit_service in WEB_SERVICES:
            return explicit_service
        if query_service is not None and query_service in WEB_SERVICES:
            return query_service
        if session_key:
            matched = next((s for s in sessions if s.key == session_key), None)
            if matched and matched.service_id in WEB_SERVICES:
                return matched.service_id
        if sessions and sessions[0].service_id in WEB_SERVICES:
            return sessions[0].service_id
        preferred = str(self.ctx.settings().get("preferred_service") or "")
        if preferred in WEB_SERVICES:
            return preferred
        return self._last_service if self._last_service in WEB_SERVICES else "vk"

    def _find_tab_for_service(
        self, service_id: str, *, confirms_playback: bool = False
    ) -> tuple[Optional[_Connection], Optional[int]]:
        connections = [c for c in self._connections.values() if not confirms_playback or c.confirms_playback]
        for conn in connections:
            for player_id, player in conn.players.items():
                session = player.session()
                if session is not None and session.service_id == service_id:
                    try:
                        return conn, int(player_id)
                    except ValueError:
                        return conn, None
        return next(iter(connections), None), None

    async def search(self, query: str, kind: str, limit: int) -> list[Item]:
        if self._status != "ready":
            return []
        sessions = self.sessions()
        query_service, clean_query = _extract_service_from_query(query)
        target_service = self._resolve_target_service("", query_service, "", sessions)
        cfg = WEB_SERVICES[target_service]
        resolved_kind = kind or PLAYLIST
        conn, tab_id = self._find_tab_for_service(target_service)
        items: list[Item] = []

        if conn is not None:
            req_id = str(next(conn.events))
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[list[dict[str, Any]]] = loop.create_future()
            conn.scan_waiting[req_id] = waiter
            try:
                scan_payload = {
                    "reqId": req_id,
                    "service": target_service,
                    "query": clean_query,
                    "kind": resolved_kind,
                    "limit": max(1, limit),
                    "tabId": tab_id,
                }
                await conn.socket.send(f"SCAN_PAGE {json.dumps(scan_payload, ensure_ascii=False)}")
                raw_items = await asyncio.wait_for(waiter, timeout=2.5)
            except (asyncio.TimeoutError, Exception):
                conn.scan_waiting.pop(req_id, None)
                raw_items = []

            for entry in raw_items[: max(1, limit)]:
                title = str(entry.get("title") or "").strip()
                if not title:
                    continue
                entry_kind = str(entry.get("kind") or resolved_kind)
                subtitle = str(entry.get("subtitle") or cfg["title"])
                items.append(
                    Item(
                        ref=f"wnp:page:{target_service}:{entry_kind}:{title}",
                        kind=entry_kind,
                        title=title,
                        subtitle=subtitle,
                        service_id=target_service,
                    )
                )

        if not items and (clean_query or query):
            title = clean_query or query
            items.append(
                Item(
                    ref=f"wnp:page:{target_service}:{resolved_kind}:{title}",
                    kind=resolved_kind,
                    title=title,
                    subtitle=cfg["title"],
                    service_id=target_service,
                )
            )
        return items[: max(1, limit)]

    async def play(
        self,
        ref: str,
        query: str,
        kind: str,
        mode: str,
        session_key: str,
        service_id: str = "",
    ) -> Item:
        if ref and ref.startswith("wnp:page:") and not query:
            parts = ref.split(":", 4)
            if len(parts) == 5:
                _, _, ref_service, ref_kind, ref_title = parts
                service_id = service_id or ref_service
                kind = ref_kind or kind
                query = ref_title

        sessions = self.sessions()
        query_service, clean_query = _extract_service_from_query(query)
        target_service = self._resolve_target_service(service_id, query_service, session_key, sessions)
        self._last_service = target_service

        if not ref and not clean_query:
            if any(s.status == "playing" for s in sessions):
                raise MusicError(
                    UNAVAILABLE,
                    "Playback is already active and no query was received. "
                    "Retry using parameter 'query' (NOT 'track' or 'value'), "
                    "or call plugin tool web_music_play(query='...').",
                )
            matching = [s for s in sessions if s.service_id == target_service] if (service_id or query_service or not session_key) else []
            if session_key:
                target = next((s for s in sessions if s.key == session_key), None)
            else:
                target = None
            if target is None:
                pool = matching or sessions
                target = next(
                    (s for s in pool if s.title and s.title.lower() not in {"главная", "vk", "vk music", "music", "яндекс музыка", "youtube music", "spotify", "soundcloud"}),
                    pool[0] if pool else None,
                )
            if target is not None:
                await self.control(target.key, PLAY, "")
                return Item(
                    ref=target.track_ref or target.key,
                    kind=TRACK,
                    title=target.title,
                    subtitle=target.artist,
                    service_id=target.service_id,
                )

        conn, existing_tab_id = self._find_tab_for_service(target_service, confirms_playback=True)
        if conn is None:
            if self._connections:
                raise MusicError(UNAVAILABLE, "Reload the Astra Music Bridge extension to confirm browser playback.")
            raise MusicError(NOT_FOUND, "No open browser player tab found.")

        cfg = WEB_SERVICES[target_service]
        effective_kind = kind or TRACK
        if _is_liked_query(clean_query):
            action = "liked"
            url = cfg["liked"]
            action_query = ""
            item_kind = PLAYLIST
            item_title = f"Liked songs ({cfg['title']})"
        elif _is_wave_query(clean_query, effective_kind):
            action = "wave"
            url = cfg["home"]
            action_query = clean_query
            item_kind = WAVE
            item_title = clean_query or f"Wave ({cfg['title']})"
        elif effective_kind == PLAYLIST or _PLAYLIST_PREFIX.match(clean_query or ""):
            action = "playlist"
            action_query = _strip_playlist_prefix(clean_query)
            url = cfg["playlists"]
            item_kind = PLAYLIST
            item_title = action_query or f"Playlists ({cfg['title']})"
        elif clean_query:
            action = "search"
            action_query = clean_query
            url = cfg["search"].format(q=quote(clean_query, safe=""))
            item_kind = effective_kind
            item_title = clean_query
        else:
            action = "open"
            action_query = ""
            url = cfg["home"]
            item_kind = TRACK
            item_title = cfg["title"]

        req_id = str(next(conn.events))
        payload = {
            "reqId": req_id,
            "service": target_service,
            "action": action,
            "query": action_query,
            "kind": item_kind,
            "url": url,
            "tabId": existing_tab_id,
        }
        log.info(
            "wnp: play_action service=%s action=%s query_chars=%d tab=%s",
            target_service,
            action,
            len(action_query or ""),
            existing_tab_id,
        )
        waiter = asyncio.get_running_loop().create_future()
        conn.play_waiting[req_id] = waiter
        try:
            await conn.socket.send(f"PLAY_ACTION {json.dumps(payload, ensure_ascii=False)}")
            result = await asyncio.wait_for(waiter, PLAY_TIMEOUT)
        except asyncio.TimeoutError as error:
            raise MusicError(UNAVAILABLE, f"The browser did not confirm playback on {cfg['title']}.") from error
        except ConnectionClosed as error:
            raise MusicError(UNAVAILABLE, "The browser disconnected during playback.") from error
        finally:
            conn.play_waiting.pop(req_id, None)

        if result is None:
            raise MusicError(UNAVAILABLE, "The browser disconnected during playback.")
        title = result.get("title")
        if not isinstance(title, str) or not title.strip():
            raise MusicError(UNAVAILABLE, f"The browser could not start playback on {cfg['title']}.")
        artist = result.get("artist")
        return Item(
            ref=f"wnp:{action}:{target_service}",
            kind=item_kind,
            title=title if item_kind == TRACK else item_title,
            subtitle=artist if item_kind == TRACK and isinstance(artist, str) and artist else cfg["title"],
            service_id=target_service,
        )

    async def control(self, session_key: str, action: str, value: str) -> None:
        if self._server is None:
            raise MusicError(NOT_CONFIGURED, "Web players are turned off")
        conn, player_id, player = self._find(session_key)
        if action not in player.controls():
            log.info(
                "wnp: %r offers no '%s' (rating system %s, can rate %s)",
                player.get("name"), action, player.get("rating_system"), player.get("can_set_rating"),
            )
            raise MusicError(NOT_SUPPORTED, f"{player.get('name') or 'This site'} does not let Astra '{action}'")
        try:
            event, data = self._event(action, value)
        except ValueError as exc:
            raise MusicError(NOT_SUPPORTED, f"bad value for '{action}': {value!r}") from exc
        event_id = str(next(conn.events))
        waiter = asyncio.get_running_loop().create_future()
        conn.waiting[event_id] = waiter
        try:
            await conn.socket.send(f"{player_id} {event_id} {event} {data}".rstrip())
            ok = await asyncio.wait_for(waiter, EVENT_TIMEOUT)
        except asyncio.TimeoutError:
            ok = False
        except Exception as exc:  # noqa: BLE001 — the tab or browser went away
            raise MusicError(UNAVAILABLE, f"The browser did not take the command: {exc}") from exc
        finally:
            conn.waiting.pop(event_id, None)
        log.info("wnp: '%s' on %r: %s", action, player.get("name"), "done" if ok else "the site refused or did not answer")
        if not ok:
            raise MusicError(UNAVAILABLE, "The site did not take the command")

    @staticmethod
    def _event(action: str, value: str) -> tuple[int, str]:
        if action == PLAY:
            return TRY_SET_STATE, str(STATE_PLAYING)
        if action == PAUSE:
            return TRY_SET_STATE, str(STATE_PAUSED)
        if action == NEXT:
            return TRY_SKIP_NEXT, ""
        if action == PREVIOUS:
            return TRY_SKIP_PREVIOUS, ""
        if action == SEEK:
            return TRY_SET_POSITION, str(int(float(value)))
        if action == VOLUME:
            return TRY_SET_VOLUME, str(max(0, min(100, int(float(value)))))
        if action == LIKE:
            return TRY_SET_RATING, "5"
        if action == UNLIKE:
            return TRY_SET_RATING, "0"
        if action == SHUFFLE:
            return TRY_SET_SHUFFLE, "1" if value == "on" else "0"
        if action == REPEAT:
            return TRY_SET_REPEAT, {"track": "ONE", "context": "ALL"}.get(value, "NONE")
        raise MusicError(NOT_SUPPORTED, f"Web players cannot do '{action}'")
