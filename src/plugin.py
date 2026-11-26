"""Music Services — Yandex Music, Spotify, YouTube Music and web players for Astra.

The plugin is a `music_provider`: it reports what each connected service plays
(`self.music.publish`) and answers Astra's media hub — like a track IN the
service, read the queue, search the catalogue, start playback. Astra's own music
widget, the Dynamic Island and the assistant's media tools do the rest.

Each service is an adapter under `src/services/`; the registry merges what they
report into one snapshot and routes every request back to the adapter whose
session key or item reference it names.
"""

from __future__ import annotations

import logging
import webbrowser

from astra_plugin_sdk import (
    MusicItem as WireItem,
    MusicPlayed,
    MusicQueue,
    MusicRefusal,
    MusicService,
    MusicSession,
    Plugin,
    UiContribution,
    ui_call,
)

from .credentials import Credentials
from .model import (
    NOT_FOUND,
    TRACK,
    Item,
    MusicError,
    ServiceState,
    Session,
)
from .registry import Registry
from .services.base import Context
from .services.spotify import SpotifyAdapter
from .services.wnp import WebNowPlayingAdapter
from .services.yandex import YandexAdapter
from .services.ytmusic import YouTubeMusicAdapter

log = logging.getLogger(__name__)
# httpx logs every request at INFO; the Pear poll alone is six lines every eight seconds.
logging.getLogger("httpx").setLevel(logging.WARNING)

#: The pages the settings page may open, by name.
LINKS = {
    "spotify_dashboard": "https://developer.spotify.com/dashboard",
    "pear": "https://github.com/pear-devs/pear-desktop",
    "ytmd": "https://ytmdesktop.app",
    "wnp": "https://wnp.keifufu.dev/extension/getting-started",
}

#: Every string `ui/settings.js` shows; resolved here, in Astra's language.

# The section's mark in Settings' rail and heading: a note, in Astra's own icon
# style (Solar Linear, stroke 1.5, painted with the surrounding text colour).
SETTINGS_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><g fill="none" stroke="currentColor" '
    'stroke-linecap="round" stroke-width="1.5"><path d="M13 18V10V2"/><circle cx="9" cy="18" r="4"/>'
    '<path d="M19 8C15.6863 8 13 5.31371 13 2"/></g></svg>'
)

UI_KEYS = (
    "ui.intro",
    "ui.status.ready",
    "ui.status.signed_out",
    "ui.status.error",
    "ui.status.disabled",
    "ui.connect",
    "ui.disconnect",
    "ui.howTo",
    "ui.turnedOff",
    "ui.failed",
    "ui.yandex.help",
    "ui.yandex.code",
    "ui.yandex.openAgain",
    "ui.spotify.help",
    "ui.spotify.step1",
    "ui.spotify.step2",
    "ui.spotify.step3",
    "ui.spotify.step4",
    "ui.spotify.premium",
    "ui.spotify.dashboard",
    "ui.spotify.noClientId",
    "ui.spotify.waiting",
    "ui.ytmusic.help",
    "ui.ytmusic.pear",
    "ui.ytmusic.ytmd",
    "ui.ytmusic.connectPear",
    "ui.ytmusic.connectYtmd",
    "ui.ytmusic.pearWaiting",
    "ui.ytmusic.ytmdCode",
    "ui.ytmusic.browser",
    "ui.ytmusic.getPear",
    "ui.ytmusic.getYtmd",
    "ui.wnp.help",
    "ui.wnp.step1",
    "ui.wnp.step2",
    "ui.wnp.browsers",
    "ui.wnp.limits",
    "ui.wnp.get",
)

#: `[config]` switch per adapter.
ENABLE_KEYS = {
    "yandex": "yandex_enabled",
    "spotify": "spotify_enabled",
    "ytmusic": "ytmusic_enabled",
    "wnp": "web_players_enabled",
}

#: The settings each adapter reads when it starts; a change restarts it, and
#: only it, so editing a port does not drop the Yandex connection.
RESTART_KEYS = {
    "yandex": (),
    "spotify": ("spotify_client_id", "spotify_redirect_port"),
    "ytmusic": ("pear_port", "ytmd_port"),
    "wnp": ("wnp_port",),
}


def _refusal(error: MusicError) -> MusicRefusal:
    return MusicRefusal(error.code, error.message, int(error.retry_after))


def _wire_item(item: Item) -> WireItem:
    return WireItem(
        item_ref=item.ref,
        kind=item.kind,
        title=item.title,
        subtitle=item.subtitle,
        album=item.album,
        artwork_url=item.artwork_url,
        duration_seconds=item.duration,
        liked=bool(item.liked),
        service_id=item.service_id,
    )


def _wire_service(state: ServiceState) -> MusicService:
    return MusicService(
        service_id=state.service_id,
        name=state.name,
        status=state.status,
        status_message=state.message,
        can_search=state.can_search,
        can_play=state.can_play,
    )


def _wire_session(session: Session) -> MusicSession:
    return MusicSession(
        session_key=session.key,
        service_id=session.service_id,
        this_device=session.this_device,
        device_name=session.device_name,
        exclusive_app_hints=list(session.exclusive_app_hints),
        shared_app_hints=list(session.shared_app_hints),
        status=session.status,
        title=session.title,
        artist=session.artist,
        album=session.album,
        artwork_url=session.artwork_url,
        position_seconds=session.position_now(),
        duration_seconds=session.duration,
        track_ref=session.track_ref,
        track_url=session.track_url,
        liked=bool(session.liked),
        shuffle=session.shuffle,
        repeat=session.repeat,
        volume_percent=session.volume,
        controls=sorted(session.controls),
    )


class MusicServices(Plugin):
    def __init__(self, credentials: Credentials | None = None):
        super().__init__()
        # Tests pass a store in a temporary directory; the real one is the keyring.
        self.credentials = credentials or Credentials()
        self.registry = Registry(self._publish)
        ctx = Context(
            credentials=self.credentials,
            settings=lambda: self.config,
            changed=self.registry.changed,
            open_url=self._open_url,
            covered=self._covered,
        )
        for adapter in (YandexAdapter(ctx), SpotifyAdapter(ctx), YouTubeMusicAdapter(ctx), WebNowPlayingAdapter(ctx)):
            self.registry.add(adapter)
        self._started = False
        self._applied: dict[str, tuple] = {}

    # ── lifecycle ──────────────────────────────────────────────────────────────
    async def on_start(self):
        self._started = True
        self._applied = self._startup_settings()
        await self.registry.apply(self._enabled())

    async def on_config_changed(self, config):
        if not self._started:
            return
        settings = self._startup_settings()
        changed = [a for a, values in settings.items() if values != self._applied.get(a)]
        self._applied = settings
        for adapter_id in changed:
            await self.registry.restart(adapter_id)
        await self.registry.apply(self._enabled())

    def _startup_settings(self) -> dict[str, tuple]:
        return {a: tuple(self.config.get(k) for k in keys) for a, keys in RESTART_KEYS.items()}

    async def on_shutdown(self):
        await self.registry.stop_all()

    def _enabled(self) -> dict[str, bool]:
        return {adapter_id: bool(self.config.get(key, True)) for adapter_id, key in ENABLE_KEYS.items()}

    def _publish(self, services: list[ServiceState], sessions: list[Session]) -> None:
        self.music.publish([_wire_service(s) for s in services], [_wire_session(s) for s in sessions])

    def _covered(self, service_id: str) -> bool:
        return any(
            adapter.covers_web
            and self.registry.is_enabled(adapter.adapter_id)
            and any(s.service_id == service_id and s.status == "ready" for s in adapter.services())
            for adapter in self.registry.adapters()
        )

    @staticmethod
    def _open_url(url: str) -> None:
        # On Windows this is ShellExecute of the string: only a web page.
        if not url.startswith("https://"):
            log.warning("not opening a non-https address: %r", url[:80])
            return
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001 — a missing browser is not fatal
            log.warning("could not open %s: %s", url, exc)

    # ── music_provider ─────────────────────────────────────────────────────────
    async def music_control(self, request):
        try:
            adapter = self.registry.for_session(request.session_key)
            await adapter.control(request.session_key, request.action, request.value)
        except MusicError as error:
            raise _refusal(error) from error

    async def music_get_queue(self, request):
        try:
            adapter = self.registry.for_session(request.session_key)
            items, current = await adapter.queue(request.session_key, request.limit)
        except MusicError as error:
            raise _refusal(error) from error
        return MusicQueue(items=[_wire_item(i) for i in items], current_index=current)

    async def music_search(self, request):
        try:
            searchers = self.registry.searchers(request.service_id)
            found: list[Item] = []
            failure: MusicError | None = None
            for adapter in searchers:
                try:
                    found.extend(await adapter.search(request.query, request.kind, request.limit))
                except MusicError as error:
                    failure = failure or error
                    log.info("%s search failed: %s", adapter.adapter_id, error.message)
                except Exception as error:  # noqa: BLE001 — one service must not sink the others
                    failure = failure or MusicError("unavailable", f"{adapter.name} search failed")
                    log.exception("%s search failed", adapter.adapter_id)
            if not found and failure is not None:
                raise failure
        except MusicError as error:
            raise _refusal(error) from error
        return [_wire_item(i) for i in found[: request.limit]]

    async def music_play(self, request):
        try:
            if request.item_ref:
                adapter = self.registry.for_ref(request.item_ref)
            else:
                preferred = str(self.config.get("preferred_service", "auto") or "auto")
                adapter = self.registry.for_play(request.service_id, request.session_key, preferred)
            item = await adapter.play(
                request.item_ref, request.query, request.kind or TRACK, request.mode or "now", request.session_key
            )
        except MusicError as error:
            raise _refusal(error) from error
        # A session key Astra already knows, or none: the daemon turns it into a
        # session id, and a made-up key would name a session nobody reported.
        sessions = adapter.sessions()
        known = {s.key for s in sessions}
        key = request.session_key if request.session_key in known else next(
            (s.key for s in sessions if s.status == "playing"), sessions[0].key if sessions else ""
        )
        return MusicPlayed(item=_wire_item(item), session_key=key)

    # ── the settings panel ─────────────────────────────────────────────────────
    async def get_ui_contributions(self) -> list[UiContribution]:
        # A section of Settings: Astra draws the frame, the heading (`label`) and
        # the rail entry (`icon_svg`); `height=0` lets the frame follow the page,
        # which grows and shrinks as services are connected and their steps open.
        return [
            UiContribution(
                id="music-services-settings",
                slot="settings.custom",
                url="settings.html",
                label="$settings.title",
                icon_svg=SETTINGS_ICON,
                width=0,
                height=0,
                transparent=True,
                pointer_events=True,
            )
        ]

    @ui_call
    async def services_status(self, **_params):
        services = []
        for adapter in self.registry.adapters():
            described = adapter.describe()
            described["enabled"] = self.registry.is_enabled(adapter.adapter_id)
            if not described["enabled"]:
                described["status"] = "disabled"
            services.append(described)
        # The page has no locale of its own: it is handed its strings, in the
        # language Astra is set to now, with every poll.
        strings = {key: self.i18n.t(key) for key in UI_KEYS}
        return {"language": self.language, "strings": strings, "services": services}

    @ui_call
    async def service_connect(self, service: str = "", **params):
        try:
            adapter = self.registry.adapter(service)
            if not self.registry.is_enabled(service):
                raise MusicError(NOT_FOUND, f"{adapter.name} is turned off in the settings")
            return {"ok": True, "service": await adapter.connect(params)}
        except MusicError as error:
            return {"ok": False, "code": error.code, "error": error.message}

    @ui_call
    async def service_disconnect(self, service: str = "", **_params):
        try:
            await self.registry.adapter(service).disconnect()
            return {"ok": True}
        except MusicError as error:
            return {"ok": False, "code": error.code, "error": error.message}

    @ui_call
    async def open_login(self, service: str = "", **_params):
        """Open the sign-in page a service is waiting on, again."""
        try:
            login = self.registry.adapter(service).describe().get("login") or {}
        except MusicError:
            return {"ok": False}
        url = str(login.get("url") or "")
        if not url.startswith("https://"):
            return {"ok": False}
        self._open_url(url)
        return {"ok": True}

    @ui_call
    async def open_link(self, target: str = "", **_params):
        """Open one of the pages the settings page points at — by name, never a URL it sends."""
        url = LINKS.get(target)
        if url is None:
            return {"ok": False}
        self._open_url(url)
        return {"ok": True}


if __name__ == "__main__":
    MusicServices().run()
