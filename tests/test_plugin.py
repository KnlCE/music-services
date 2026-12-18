"""The plugin as Astra drives it: through its own gRPC servicer, no daemon.

Every test starts with every service OFF (``ALL_OFF``) and turns on only what
it is about, so nothing here polls the user's real players, reads their
keyring or binds a port they use.
"""

import asyncio
import json

from astra_plugin_sdk.testing import Harness, fuzz_configs

import pytest

from conftest import ALL_OFF
from src.model import Session
from src.plugin import UI_KEYS, MusicServices
from src.settings import SettingsStore


@pytest.fixture
def settings_store(tmp_path):
    return SettingsStore(tmp_path / "settings.json")


def test_the_plugin_starts_and_answers_a_health_check(credentials, settings_store):
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        healthy, _status = h.health()
        assert healthy


def test_no_config_the_daemon_can_deliver_crashes_this_plugin(credentials, settings_store):
    # The daemon delivers config it did not author: the user's typing, and an
    # older version of this plugin's own schema. None of it may throw. The
    # switches stay off so a fuzzed payload cannot start a real poll.
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        for payload in fuzz_configs():
            if isinstance(payload, dict):
                payload = {**payload, **ALL_OFF}
            h.set_config(payload)
        healthy, _ = h.health()
        assert healthy


def test_it_declares_its_settings_block(credentials, settings_store):
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        [panel] = h.ui_contributions()
        assert panel.slot == "settings.custom"
        assert panel.id == "settings"
        assert panel.url == "settings.html"
        assert panel.label == "$settings.title"
        assert panel.height == 0
        assert panel.transparent
        assert panel.icon_svg.startswith("<svg")


def test_with_everything_off_it_reports_nothing_and_refuses_politely(credentials, settings_store):
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        snapshot = h.music_snapshot()
        assert list(snapshot.sessions) == []

        # A key no snapshot carried: the SDK answers before the plugin does.
        answer = h.music_control("yandex.device", "pause")
        assert answer.error_code == "not_found"

        answer = h.music_control("nosuch.session", "pause")
        assert answer.error_code == "not_found"

        answer = h.music_search("anything")
        assert answer.error_code == "not_configured"

        answer = h.music_play(query="anything")
        assert answer.error_code == "not_configured"


def test_a_malformed_item_reference_is_a_refusal_not_a_crash(credentials, settings_store):
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        assert h.music_play(item_ref="not-a-reference").error_code == "not_found"


def test_the_settings_page_is_handed_every_string_in_astras_language(credentials, settings_store):
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF).with_language("ru") as h:
        status = h.ui_call("services_status").json
        assert set(status["strings"]) == set(UI_KEYS)
        # Every key resolves: a missing one comes back as the key itself.
        assert all(text != key for key, text in status["strings"].items())
        assert status["strings"]["ui.connect"] == "Подключить"
        ids = [s["id"] for s in status["services"]]
        assert ids == ["yandex", "spotify", "ytmusic"]
        assert all(s["status"] == "disabled" and not s["enabled"] for s in status["services"])


def test_the_settings_page_reads_settings_while_services_restart(credentials, settings_store):
    # A service restart holds the settings lock; the page's read must not wait
    # for it (the page gives up after 10 s and shows nothing but an error).
    plugin = MusicServices(credentials, settings_store)

    async def read_while_locked():
        async with plugin._settings_lock:
            return await asyncio.wait_for(plugin.settings_get(), 1)

    assert "settings" in asyncio.run(read_while_locked())


def test_a_service_that_is_off_cannot_be_connected(credentials, settings_store):
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        # `{"ok": False, "error": …}` reaches the page as a failed call, whose
        # message the page shows.
        answer = h.ui_call("service_connect", service="yandex")
        assert not answer.success
        assert "turned off" in answer.error


def test_the_settings_page_opens_only_named_pages(credentials, settings_store, monkeypatch):
    opened = []
    plugin = MusicServices(credentials, settings_store)
    monkeypatch.setattr(plugin, "_open_url", opened.append)
    with Harness(plugin).with_config(ALL_OFF) as h:
        assert h.ui_call("open_link", target="https://evil.example").json == {"ok": False}
        assert h.ui_call("open_link", target="spotify_dashboard").json == {"ok": True}
        # No sign-in is waiting, so there is nothing to reopen.
        assert h.ui_call("open_login", service="yandex").json == {"ok": False}
    assert opened == ["https://developer.spotify.com/dashboard"]


def test_play_names_a_session_astra_knows_or_none(credentials, settings_store):
    """The daemon turns the answer's session key into a session id; a key no
    snapshot carried would name a session that does not exist."""
    plugin = MusicServices(credentials, settings_store)
    adapter = plugin.registry.adapter("ytmusic")

    async def play(ref, query, kind, mode, session_key):
        from src.model import Item

        return Item(ref="ytmusic:track:abc", kind="track", title="Song", service_id="ytmusic")

    adapter.play = play
    adapter.sessions = lambda: [Session(key="ytmusic.pear", service_id="ytmusic", status="playing")]
    with Harness(plugin).with_config(ALL_OFF) as h:
        plugin.registry._enabled["ytmusic"] = True  # on, without starting a real poll
        answer = h.music_play(item_ref="ytmusic:track:abc")
        assert answer.error_code == ""
        assert answer.session_key == "ytmusic.pear"

        adapter.sessions = lambda: []
        assert h.music_play(item_ref="ytmusic:track:abc").session_key == ""


def test_a_settings_change_restarts_only_the_adapter_that_reads_it(credentials, settings_store):
    plugin = MusicServices(credentials, settings_store)
    starts: list[str] = []
    for adapter in plugin.registry.adapters():
        async def start(adapter_id=adapter.adapter_id):
            starts.append(adapter_id)

        async def stop():
            pass

        adapter.start, adapter.stop = start, stop
    config = {"yandex_enabled": True, "spotify_enabled": True, "ytmusic_enabled": True}
    with Harness(plugin).with_config(config) as h:
        assert sorted(starts) == ["spotify", "yandex", "ytmusic"]
        starts.clear()
        h.set_config({**config, "preferred_service": "spotify"})
        assert starts == []  # read per request, nothing to restart
        h.set_config({**config, "preferred_service": "spotify", "pear_port": 27000})
        assert starts == ["ytmusic"]
        starts.clear()
        h.set_config({**config, "preferred_service": "spotify", "pear_port": 27000, "ytmusic_enabled": False})
        assert starts == []
        assert not plugin.registry.is_enabled("ytmusic")


def test_settings_fall_back_to_valid_astra_config_until_saved(credentials, settings_store):
    legacy = {**ALL_OFF, "spotify_client_id": "  app-id  ", "preferred_service": "spotify", "pear_port": True}
    with Harness(MusicServices(credentials, settings_store)).with_config(legacy) as h:
        initial = h.ui_call("settings.get").json
        assert initial["settings"]["spotify_client_id"] == "app-id"
        assert initial["settings"]["pear_port"] == 26538
        assert initial["strings"]["config.preferred_service.title"] != "config.preferred_service.title"
        assert not settings_store.path.exists()
        saved = h.ui_call("settings.save", settings={"preferred_service": "yandex"}).json["settings"]
        assert saved == {**initial["settings"], "preferred_service": "yandex"}
        h.set_config({**legacy, "preferred_service": "auto"})
        assert h.ui_call("settings.get").json["settings"] == saved

    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        assert h.ui_call("settings.get").json["settings"] == saved


@pytest.mark.parametrize(("patch", "errors"), [
    ([], {"_form": "invalidPayload"}),
    ({"access_token": "secret"}, {"_form": "unknownField"}),
    ({"pear_port": 1000, "ytmd_port": True, "spotify_redirect_port": 65536},
     {"pear_port": "invalidPort", "ytmd_port": "invalidPort", "spotify_redirect_port": "invalidPort"}),
    # The browser bridge's settings went with it (Astra serves the extension since 0.2.9).
    ({"wnp_port": 7000}, {"_form": "unknownField"}),
    ({"spotify_enabled": 1, "preferred_service": "wnp", "spotify_client_id": None},
     {"spotify_enabled": "invalidBoolean", "preferred_service": "invalidService", "spotify_client_id": "invalidClientId"}),
])
def test_invalid_settings_are_not_saved_or_applied(credentials, settings_store, patch, errors):
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        before = h.ui_call("settings.get").json["settings"]
        answer = h.ui_call("settings.save", settings=patch).json
        assert answer == {"errors": {field: f"ui.settings.{key}" for field, key in errors.items()}}
        assert not settings_store.path.exists()
        assert h.ui_call("settings.get").json["settings"] == before


def test_settings_storage_failure_leaves_effective_settings_unchanged(credentials, settings_store):
    settings_store.path.mkdir()
    with Harness(MusicServices(credentials, settings_store)).with_config(ALL_OFF) as h:
        before = h.ui_call("settings.get").json["settings"]
        assert h.ui_call("settings.save", settings={"pear_port": 27000}).json == {
            "errors": {"_form": "ui.settings.saveFailed"},
        }
        assert h.ui_call("settings.get").json["settings"] == before


def test_settings_save_applies_only_affected_adapters(credentials, settings_store):
    plugin = MusicServices(credentials, settings_store)
    events = []
    for adapter in plugin.registry.adapters():
        async def start(adapter=adapter):
            events.append(("start", adapter.adapter_id, adapter.ctx.settings()["pear_port"]))

        async def stop(adapter=adapter):
            events.append(("stop", adapter.adapter_id))

        adapter.start, adapter.stop = start, stop

    with Harness(plugin).with_config({**ALL_OFF, "ytmusic_enabled": True, "spotify_enabled": True}) as h:
        events.clear()
        h.ui_call("settings.save", settings={"preferred_service": "spotify"})
        assert events == []
        h.ui_call("settings.save", settings={"pear_port": 27000})
        assert events == [("stop", "ytmusic"), ("start", "ytmusic", 27000)]
        events.clear()
        h.ui_call("settings.save", settings={"pear_port": 28000, "ytmusic_enabled": False})
        assert events == [("stop", "ytmusic")]
        events.clear()
        h.ui_call("settings.save", settings={"ytmusic_enabled": True})
        assert events == [("start", "ytmusic", 28000)]


def test_settings_saved_by_an_older_version_still_load(settings_store):
    """The browser bridge's switch and port, saved before Astra took the extension
    over, are dropped; the rest of the file still applies."""
    settings_store.path.parent.mkdir(parents=True, exist_ok=True)
    settings_store.path.write_text(
        json.dumps({"web_players_enabled": True, "wnp_port": 7000, "pear_port": 27000}), encoding="utf-8"
    )
    assert settings_store.load() == {"pear_port": 27000}
