"""The plugin as Astra drives it: through its own gRPC servicer, no daemon.

Every test starts with every service OFF (``ALL_OFF``) and turns on only what
it is about, so nothing here polls the user's real players, reads their
keyring or binds a port they use.
"""

from astra_plugin_sdk.testing import Harness, fuzz_configs

from conftest import ALL_OFF
from src.model import Session
from src.plugin import UI_KEYS, MusicServices


def test_the_plugin_starts_and_answers_a_health_check(credentials):
    with Harness(MusicServices(credentials)).with_config(ALL_OFF) as h:
        healthy, _status = h.health()
        assert healthy


def test_no_config_the_daemon_can_deliver_crashes_this_plugin(credentials):
    # The daemon delivers config it did not author: the user's typing, and an
    # older version of this plugin's own schema. None of it may throw. The
    # switches stay off so a fuzzed payload cannot start a real poll.
    with Harness(MusicServices(credentials)).with_config(ALL_OFF) as h:
        for payload in fuzz_configs():
            if isinstance(payload, dict):
                payload = {**payload, **ALL_OFF}
            h.set_config(payload)
        healthy, _ = h.health()
        assert healthy


def test_it_declares_its_settings_block(credentials):
    with Harness(MusicServices(credentials)).with_config(ALL_OFF) as h:
        [panel] = h.ui_contributions()
        assert panel.slot == "settings.custom"
        assert panel.url == "settings.html"
        assert panel.label == "$settings.title"
        # A section of Settings: Astra sizes the frame to the page (0) and marks
        # the section rail with this icon.
        assert panel.height == 0
        assert panel.transparent
        assert panel.icon_svg.startswith("<svg")


def test_with_everything_off_it_reports_nothing_and_refuses_politely(credentials):
    with Harness(MusicServices(credentials)).with_config(ALL_OFF) as h:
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


def test_a_malformed_item_reference_is_a_refusal_not_a_crash(credentials):
    with Harness(MusicServices(credentials)).with_config(ALL_OFF) as h:
        assert h.music_play(item_ref="not-a-reference").error_code == "not_found"


def test_the_settings_page_is_handed_every_string_in_astras_language(credentials):
    with Harness(MusicServices(credentials)).with_config(ALL_OFF).with_language("ru") as h:
        status = h.ui_call("services_status").json
        assert set(status["strings"]) == set(UI_KEYS)
        # Every key resolves: a missing one comes back as the key itself.
        assert all(text != key for key, text in status["strings"].items())
        assert status["strings"]["ui.connect"] == "Подключить"
        ids = [s["id"] for s in status["services"]]
        assert ids == ["yandex", "spotify", "ytmusic", "wnp"]
        assert all(s["status"] == "disabled" and not s["enabled"] for s in status["services"])


def test_a_service_that_is_off_cannot_be_connected(credentials):
    with Harness(MusicServices(credentials)).with_config(ALL_OFF) as h:
        # `{"ok": False, "error": …}` reaches the page as a failed call, whose
        # message the page shows.
        answer = h.ui_call("service_connect", service="yandex")
        assert not answer.success
        assert "turned off" in answer.error


def test_the_settings_page_opens_only_named_pages(credentials, monkeypatch):
    opened = []
    plugin = MusicServices(credentials)
    monkeypatch.setattr(plugin, "_open_url", opened.append)
    with Harness(plugin).with_config(ALL_OFF) as h:
        assert h.ui_call("open_link", target="https://evil.example").json == {"ok": False}
        assert h.ui_call("open_link", target="spotify_dashboard").json == {"ok": True}
        # No sign-in is waiting, so there is nothing to reopen.
        assert h.ui_call("open_login", service="yandex").json == {"ok": False}
    assert opened == ["https://developer.spotify.com/dashboard"]


def test_play_names_a_session_astra_knows_or_none(credentials):
    """The daemon turns the answer's session key into a session id; a key no
    snapshot carried would name a session that does not exist."""
    plugin = MusicServices(credentials)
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


def test_a_settings_change_restarts_only_the_adapter_that_reads_it(credentials):
    plugin = MusicServices(credentials)
    starts: list[str] = []
    for adapter in plugin.registry.adapters():
        async def start(adapter_id=adapter.adapter_id):
            starts.append(adapter_id)

        async def stop():
            pass

        adapter.start, adapter.stop = start, stop
    config = {"yandex_enabled": True, "spotify_enabled": True, "ytmusic_enabled": True, "web_players_enabled": True}
    with Harness(plugin).with_config(config) as h:
        assert sorted(starts) == ["spotify", "wnp", "yandex", "ytmusic"]
        starts.clear()
        h.set_config({**config, "preferred_service": "spotify"})
        assert starts == []  # read per request, nothing to restart
        h.set_config({**config, "preferred_service": "spotify", "wnp_port": 7000})
        assert starts == ["wnp"]
        starts.clear()
        h.set_config({**config, "preferred_service": "spotify", "wnp_port": 7000, "ytmusic_enabled": False})
        assert starts == []
        assert not plugin.registry.is_enabled("ytmusic")
