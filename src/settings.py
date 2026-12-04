"""Validated, non-secret music preferences, separate from Astra config and credentials."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from .credentials import Credentials, _data_dir

log = logging.getLogger(__name__)

DEFAULTS = {
    "yandex_enabled": True,
    "spotify_enabled": True,
    "spotify_client_id": "",
    "ytmusic_enabled": True,
    "web_players_enabled": True,
    "preferred_service": "auto",
    "spotify_redirect_port": 43821,
    "pear_port": 26538,
    "ytmd_port": 9863,
    "wnp_port": 6420,
}
PREFERRED_SERVICES = ("auto", "yandex", "spotify", "ytmusic")
ERROR_KEYS = tuple(f"ui.settings.{key}" for key in (
    "invalidPayload", "unknownField", "invalidBoolean", "invalidClientId",
    "invalidService", "invalidPort", "saveFailed",
))


def validate_settings(payload: object) -> tuple[dict, dict[str, str]]:
    if not isinstance(payload, dict):
        return {}, {"_form": "ui.settings.invalidPayload"}
    valid, errors = {}, {}
    for key, value in payload.items():
        if key not in DEFAULTS:
            errors["_form"] = "ui.settings.unknownField"
            continue
        default = DEFAULTS[key]
        if isinstance(default, bool):
            error = None if isinstance(value, bool) else "invalidBoolean"
        elif isinstance(default, int):
            error = None if type(value) is int and 1024 <= value <= 65535 else "invalidPort"
        elif key == "preferred_service":
            error = None if isinstance(value, str) and value in PREFERRED_SERVICES else "invalidService"
        else:
            error = None if isinstance(value, str) else "invalidClientId"
            if error is None:
                value = value.strip()
        if error:
            errors[key] = f"ui.settings.{error}"
        else:
            valid[key] = value
    return valid, errors


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else _data_dir() / "settings.json"

    def load(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("could not read music settings: %s", exc)
            return {}
        valid, _ = validate_settings(raw)
        return valid

    def save(self, settings: dict) -> None:
        Credentials._write_private(self.path, json.dumps(settings, ensure_ascii=True))
