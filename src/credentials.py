"""Where sign-in tokens live: the OS keyring, else a private file.

Not with the plugin's settings (``settings.json``, plain JSON a person can
open), and never in Astra's: a token is neither something a person types nor
something they should see. Not in the plugin folder either: a sideloaded
plugin's folder is its source tree, and an update replaces an installed one.

The keyring is Windows Credential Manager or the freedesktop Secret Service.
A Linux desktop without one (a bare window manager) falls back to a file only
this user can read, in the user's data directory.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

KEYRING_SERVICE = "astra-music-services"


def _data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        root = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return root / "astra-music-services"


class Credentials:
    """A small JSON document per service, e.g. ``{"access_token": …}``."""

    def __init__(self, directory: Optional[Path] = None, use_keyring: bool = True):
        self._dir = directory or _data_dir()
        self._keyring = None
        if use_keyring:
            try:
                import keyring  # noqa: PLC0415 — optional backend

                backend = keyring.get_keyring()
                # The "fail" backend raises on every call; treat it as absent.
                if "fail" not in type(backend).__module__:
                    self._keyring = keyring
            except Exception as exc:  # noqa: BLE001 — any import/backend failure
                log.info("keyring unavailable, using a private file: %s", exc)

    def get(self, service_id: str) -> dict:
        # The file first: it exists only when the keyring could not take the
        # latest write (a successful keyring write removes it), so when both
        # exist the file is the newer copy.
        raw = None
        path = self._file(service_id)
        if path.exists():
            raw = path.read_text(encoding="utf-8")
        if raw is None and self._keyring is not None:
            try:
                raw = self._keyring.get_password(KEYRING_SERVICE, service_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("keyring read failed for %s: %s", service_id, exc)
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def set(self, service_id: str, value: dict) -> None:
        raw = json.dumps(value, separators=(",", ":"))
        if self._keyring is not None:
            try:
                self._keyring.set_password(KEYRING_SERVICE, service_id, raw)
                # A stale fallback copy must not outlive a newer keyring entry.
                self._file(service_id).unlink(missing_ok=True)
                return
            except Exception as exc:  # noqa: BLE001
                log.warning("keyring write failed for %s, using a file: %s", service_id, exc)
        self._write_private(self._file(service_id), raw)

    def delete(self, service_id: str) -> None:
        if self._keyring is not None:
            try:
                self._keyring.delete_password(KEYRING_SERVICE, service_id)
            except Exception:  # noqa: BLE001 — absent is fine
                pass
        self._file(service_id).unlink(missing_ok=True)

    def _file(self, service_id: str) -> Path:
        safe = "".join(c for c in service_id if c.isalnum() or c in "-_")
        return self._dir / f"{safe}.json"

    @staticmethod
    def _write_private(path: Path, raw: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
        os.replace(tmp, path)
