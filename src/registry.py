"""All adapters, one snapshot, one router.

Adapters report on their own schedule (a websocket push, a poll); the
registry coalesces their ``changed()`` calls into one publish, so a burst of
updates from three services costs Astra one snapshot.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, Iterable, Optional

from .model import (
    NOT_CONFIGURED,
    NOT_FOUND,
    MusicError,
    ServiceState,
    Session,
    split_ref,
)
from .services.base import Adapter

log = logging.getLogger(__name__)

#: How long a burst of changes is gathered into one publish.
PUBLISH_DEBOUNCE = 0.15

Publish = Callable[[list[ServiceState], list[Session]], None]


class Registry:
    def __init__(self, publish: Publish):
        self._publish = publish
        self._adapters: dict[str, Adapter] = {}
        self._enabled: dict[str, bool] = {}
        self._pending: Optional[asyncio.TimerHandle] = None
        self._lock = asyncio.Lock()

    def add(self, adapter: Adapter) -> None:
        self._adapters[adapter.adapter_id] = adapter
        self._enabled[adapter.adapter_id] = False

    def adapters(self) -> Iterable[Adapter]:
        return self._adapters.values()

    def adapter(self, adapter_id: str) -> Adapter:
        try:
            return self._adapters[adapter_id]
        except KeyError:
            raise MusicError(NOT_FOUND, f"no music service '{adapter_id}'") from None

    async def apply(self, enabled: dict[str, bool]) -> None:
        """Start the adapters that are now on, stop the ones now off."""
        async with self._lock:
            for adapter_id, adapter in self._adapters.items():
                want = enabled.get(adapter_id, True)
                if want == self._enabled[adapter_id]:
                    continue
                self._enabled[adapter_id] = want
                try:
                    if want:
                        await adapter.start()
                    else:
                        await adapter.stop()
                except Exception:  # noqa: BLE001 — one service must not stop the others
                    log.exception("could not %s %s", "start" if want else "stop", adapter_id)
        self.changed()

    async def restart(self, adapter_id: str) -> None:
        """Stop and start one running adapter, so it reads its settings again."""
        async with self._lock:
            adapter = self._adapters.get(adapter_id)
            if adapter is None or not self._enabled[adapter_id]:
                return
            try:
                await adapter.stop()
                await adapter.start()
            except Exception:  # noqa: BLE001 — one service must not stop the others
                log.exception("could not restart %s", adapter_id)
        self.changed()

    async def stop_all(self) -> None:
        await self.apply({adapter_id: False for adapter_id in self._adapters})

    def is_enabled(self, adapter_id: str) -> bool:
        return self._enabled.get(adapter_id, False)

    # --- reporting -------------------------------------------------------------
    def snapshot(self) -> tuple[list[ServiceState], list[Session]]:
        services: list[ServiceState] = []
        sessions: list[Session] = []
        for adapter_id, adapter in self._adapters.items():
            if not self._enabled[adapter_id]:
                continue
            try:
                services.extend(adapter.services())
                sessions.extend(adapter.sessions())
            except Exception:  # noqa: BLE001
                log.exception("%s failed to report", adapter_id)
        return services, sessions

    def changed(self) -> None:
        """Publish soon; many calls inside the debounce window are one publish."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._pending is not None:
            return
        self._pending = loop.call_later(PUBLISH_DEBOUNCE, self._flush)

    def _flush(self) -> None:
        self._pending = None
        services, sessions = self.snapshot()
        try:
            self._publish(services, sessions)
        except Exception:  # noqa: BLE001
            log.exception("publishing the music snapshot failed")

    # --- routing ---------------------------------------------------------------
    def for_session(self, session_key: str) -> Adapter:
        adapter_id = session_key.split(".", 1)[0]
        adapter = self.adapter(adapter_id)
        if not self._enabled[adapter_id]:
            raise MusicError(NOT_CONFIGURED, f"{adapter.name} is turned off")
        return adapter

    def for_ref(self, ref: str) -> Adapter:
        adapter_id, _, _ = split_ref(ref)
        return self.for_session(adapter_id)

    def for_play(self, service_id: str, session_key: str, preferred: str) -> Adapter:
        """Who starts playback when the request does not say.

        An explicit service wins; then the service of the session the request
        names; then the one already playing; then the user's preference; then
        the first service that can play at all.
        """
        if service_id:
            for adapter in self._live():
                if any(s.service_id == service_id and s.status == "ready" for s in adapter.services()):
                    return adapter
            for adapter in self._live():
                supports = getattr(adapter, "supports_service", None)
                if callable(supports) and supports(service_id):
                    return adapter
            for adapter in self._live():
                if any(s.service_id == service_id for s in adapter.services()):
                    return adapter
            raise MusicError(NOT_CONFIGURED, f"'{service_id}' is not connected")
        if session_key:
            return self.for_session(session_key)
        candidates = [a for a in self._live() if any(s.can_play and s.status == "ready" for s in a.services())]
        for adapter in candidates:
            if any(s.status == "playing" for s in adapter.sessions()):
                return adapter
        for adapter in candidates:
            if adapter.adapter_id == preferred:
                return adapter
        if candidates:
            return candidates[0]
        raise MusicError(NOT_CONFIGURED, "no connected music service can start playback")

    def searchers(self, service_id: str) -> list[Adapter]:
        found = [
            a
            for a in self._live()
            if any(s.can_search and s.status == "ready" and (not service_id or s.service_id == service_id) for s in a.services())
        ]
        if not found:
            raise MusicError(NOT_CONFIGURED, "no connected music service can search")
        return found

    def _live(self) -> list[Adapter]:
        return [a for adapter_id, a in self._adapters.items() if self._enabled[adapter_id]]
