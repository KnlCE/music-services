"""What every service adapter reports and answers, independent of the wire.

The SDK binding (``src/plugin.py``) turns these into the ``music_provider``
messages; the adapters never see a protobuf.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

# --- Session controls: the open vocabulary the daemon reads -------------------
PLAY = "play"
PAUSE = "pause"
NEXT = "next"
PREVIOUS = "previous"
SEEK = "seek"
LIKE = "like"
UNLIKE = "unlike"
SHUFFLE = "shuffle"
REPEAT = "repeat"
VOLUME = "volume"
QUEUE = "queue"
PLAY_INTO = "play_into"

TRANSPORT = frozenset({PLAY, PAUSE, NEXT, PREVIOUS})

# --- Refusals: an ANSWER the daemon acts on, never a crash --------------------
NOT_SUPPORTED = "not_supported"
NOT_FOUND = "not_found"
NO_ACTIVE_DEVICE = "no_active_device"
AUTH = "auth"
PREMIUM_REQUIRED = "premium_required"
RATE_LIMITED = "rate_limited"
UNAVAILABLE = "unavailable"
NOT_CONFIGURED = "not_configured"

# --- Kinds of catalogue items ---------------------------------------------------
TRACK = "track"
ALBUM = "album"
ARTIST = "artist"
PLAYLIST = "playlist"
WAVE = "wave"
KINDS = (TRACK, ALBUM, ARTIST, PLAYLIST, WAVE)

# --- Play modes -------------------------------------------------------------------
NOW = "now"
NEXT_UP = "next"
END = "end"


class MusicError(Exception):
    """A refusal with one of the codes above and a sentence for a person."""

    def __init__(self, code: str, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


@dataclass
class Session:
    """One playback a service reports."""

    key: str
    service_id: str
    this_device: bool = False
    device_name: str = ""
    exclusive_app_hints: list[str] = field(default_factory=list)
    shared_app_hints: list[str] = field(default_factory=list)
    status: str = "stopped"  # playing | paused | stopped | buffering
    title: str = ""
    artist: str = ""
    album: str = ""
    artwork_url: str = ""
    position: float = 0.0
    duration: float = 0.0
    #: `time.monotonic()` when `position` was read, so a snapshot sent later
    #: carries where playback IS rather than where it was.
    position_at: float = field(default_factory=time.monotonic)
    track_ref: str = ""
    track_url: str = ""
    liked: Optional[bool] = None
    shuffle: bool = False
    repeat: str = "off"  # off | track | context
    volume: int = -1
    controls: set[str] = field(default_factory=set)

    def position_now(self) -> float:
        if self.status != "playing":
            return self.position
        elapsed = max(0.0, time.monotonic() - self.position_at)
        now = self.position + elapsed
        return min(now, self.duration) if self.duration > 0 else now


@dataclass
class ServiceState:
    """Whether a service is usable, for the provider list and the settings page."""

    service_id: str
    name: str
    status: str = "signed_out"  # ready | signed_out | error | disabled
    message: str = ""
    can_search: bool = False
    can_play: bool = False


@dataclass
class Item:
    """Something in a catalogue or a queue."""

    ref: str
    kind: str
    title: str
    subtitle: str = ""
    album: str = ""
    artwork_url: str = ""
    duration: float = 0.0
    liked: Optional[bool] = None
    service_id: str = ""


def make_ref(service_id: str, kind: str, ident: str) -> str:
    """An item reference: ``<service>:<kind>:<id>``. Opaque to the daemon."""
    return f"{service_id}:{kind}:{ident}"


def split_ref(ref: str) -> tuple[str, str, str]:
    """``(service, kind, id)``; raises ``MusicError(not_found)`` on a malformed ref."""
    parts = ref.split(":", 2)
    if len(parts) != 3 or not all(parts):
        raise MusicError(NOT_FOUND, f"not a music item reference: {ref!r}")
    return parts[0], parts[1], parts[2]
