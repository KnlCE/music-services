"""Shared fixtures: a plugin that touches no real keyring, port or service."""

import socket
import sys
from pathlib import Path

import pytest

# The daemon puts the bundle root on `sys.path` before importing `src.plugin`;
# do the same so `pytest` from the project root finds it.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.credentials import Credentials  # noqa: E402

#: Every service off: a test turns on only the one it is about, so nothing
#: polls the user's real desktop apps or binds a port they use.
ALL_OFF = {
    "yandex_enabled": False,
    "spotify_enabled": False,
    "ytmusic_enabled": False,
    "web_players_enabled": False,
}


@pytest.fixture
def credentials(tmp_path) -> Credentials:
    return Credentials(directory=tmp_path / "credentials", use_keyring=False)


@pytest.fixture
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
