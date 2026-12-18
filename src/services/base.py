"""The contract every service adapter implements.

An adapter owns one way of reaching music: a service's API (Spotify, Yandex),
or a desktop player's local API (YouTube Music apps). It keeps its sessions current and calls ``ctx.changed()`` whenever
what it would report changes; the registry turns that into one snapshot for
Astra.

Every session key and item reference an adapter mints starts with its own
``adapter_id`` (``spotify``, ``spotify:track:…``), which is how the registry
routes a request back to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from ..credentials import Credentials
from ..model import NOT_SUPPORTED, Item, MusicError, ServiceState, Session

if TYPE_CHECKING:
    from ..apps import App, Apps


@dataclass
class Context:
    credentials: Credentials
    #: The plugin's current settings (the `[config]` document).
    settings: Callable[[], dict]
    #: Something an adapter reports has changed; publish soon.
    changed: Callable[[], None]
    #: Open a page in the user's browser (sign-in pages).
    open_url: Callable[[str], None]
    #: The services' desktop apps on this computer (``src/apps.py``); ``None`` in tests that start none.
    apps: Optional["Apps"] = None


class Adapter:
    adapter_id: str = ""
    #: Shown in the service list and on the settings page.
    name: str = ""

    def __init__(self, ctx: Context):
        self.ctx = ctx

    def desktop_app(self, key: str) -> Optional["App"]:
        """The service's desktop app this plugin may start and play in, or ``None``:
        none installed, or the person keeps playback to Astra's browser tab."""
        apps = self.ctx.apps
        if apps is None or not self.ctx.settings().get("play_in_apps", True):
            return None
        app = getattr(apps, key, None)
        return app if app is not None and app.installed() else None

    # --- lifecycle -----------------------------------------------------------
    async def start(self) -> None:
        """Begin reporting. Must not raise for a signed-out service."""

    async def stop(self) -> None:
        """Stop every task and connection this adapter started."""

    # --- what it reports -----------------------------------------------------
    def services(self) -> list[ServiceState]:
        return []

    def sessions(self) -> list[Session]:
        return []

    # --- what it answers -----------------------------------------------------
    async def control(self, session_key: str, action: str, value: str) -> None:
        raise MusicError(NOT_SUPPORTED, f"{self.name} cannot do '{action}'")

    async def queue(self, session_key: str, limit: int) -> tuple[list[Item], int]:
        raise MusicError(NOT_SUPPORTED, f"{self.name} does not expose its queue")

    async def search(self, query: str, kind: str, limit: int) -> list[Item]:
        raise MusicError(NOT_SUPPORTED, f"{self.name} cannot search")

    async def play(
        self,
        ref: str,
        query: str,
        kind: str,
        mode: str,
        session_key: str,
    ) -> Item:
        raise MusicError(NOT_SUPPORTED, f"{self.name} cannot start playback")

    # --- sign-in, for the settings page --------------------------------------
    def describe(self) -> dict[str, Any]:
        """What the settings page shows for this adapter."""
        states = self.services()
        state: Optional[ServiceState] = states[0] if states else None
        return {
            "id": self.adapter_id,
            "name": self.name,
            "status": state.status if state else "disabled",
            "message": state.message if state else "",
        }

    async def connect(self, params: dict[str, Any]) -> dict[str, Any]:
        raise MusicError(NOT_SUPPORTED, f"{self.name} has nothing to connect")

    async def disconnect(self) -> None:
        """Forget this adapter's sign-in."""
