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
import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from ..model import (
    LIKE,
    NEXT,
    NOT_CONFIGURED,
    NOT_FOUND,
    NOT_SUPPORTED,
    PAUSE,
    PLAY,
    PREVIOUS,
    REPEAT,
    SEEK,
    SHUFFLE,
    UNAVAILABLE,
    UNLIKE,
    VOLUME,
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

#: The music sites worth a session, by the extension's site name. Video sites
#: (YouTube, Twitch, Netflix) stay with the browser's own media session.
SITES = {
    "SoundCloud": ("soundcloud", "SoundCloud"),
    "VK": ("vk", "VK Music"),
    "Yandex Music": ("yandex", "Yandex Music"),
    "Spotify": ("spotify", "Spotify"),
    "YouTube Music": ("ytmusic", "YouTube Music"),
    "Deezer": ("deezer", "Deezer"),
    "Apple Music": ("applemusic", "Apple Music"),
    "Tidal": ("tidal", "TIDAL"),
    "Bandcamp": ("bandcamp", "Bandcamp"),
    "Pandora": ("pandora", "Pandora"),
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
        return SITES.get(self.get("name", ""))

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


class _Connection:
    """One browser's extension, connected to us."""

    def __init__(self, number: int, socket):
        self.number = number
        self.socket = socket
        self.players: dict[str, Player] = {}
        self.waiting: dict[str, asyncio.Future] = {}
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
            if not self._connections and self._server is not None:
                self._status, self._message = "signed_out", NO_BROWSER
            self.ctx.changed()

    def _on_message(self, conn: _Connection, message: str) -> None:
        kind, _, rest = message.partition(" ")
        if kind in (PLAYER_ADDED, PLAYER_UPDATED):
            player_id, _, data = rest.partition(" ")
            player = conn.players.get(player_id)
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
            self.ctx.changed()
        elif kind == PLAYER_REMOVED:
            if conn.players.pop(rest.strip(), None) is not None:
                self.ctx.changed()
        elif kind == EVENT_RESULT:
            event_id, _, result = rest.partition(" ")
            waiter = conn.waiting.pop(event_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(result.strip() == "1")

    # --- reporting -------------------------------------------------------------
    def services(self) -> list[ServiceState]:
        return [
            ServiceState(
                service_id=SERVICE,
                name=self.name,
                status=self._status,
                message=self._message,
            )
        ]

    def sessions(self) -> list[Session]:
        out: list[Session] = []
        for conn in self._connections.values():
            for player in conn.players.values():
                session = player.session()
                if session is None or self.ctx.covered(session.service_id):
                    continue
                out.append(session)
        return out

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
