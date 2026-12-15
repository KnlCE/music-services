"""WebNowPlaying: the rev-3 wire, and the adapter over a real local socket."""

import asyncio
import time

import pytest
import websockets
from websockets.asyncio.client import connect

from astra_plugin_sdk.testing import Harness

from conftest import ALL_OFF
from src.model import NO_ACTIVE_DEVICE, MusicError
from src.plugin import MusicServices
from src.services.yandex import YandexAdapter
from src.settings import SettingsStore
from src.services.wnp import FIELDS, Player, _Connection, one_per_playback, parse_fields, readable_players

SEP = "|"


def player_data(**fields) -> str:
    """A rev-3 ``<data>`` blob the way the extension builds it (``makePlayerData``)."""
    out = []
    for name in FIELDS:
        value = fields.get(name)
        if value is None:
            out.append("")
        elif isinstance(value, bool):
            out.append("1" if value else "0")
        elif isinstance(value, str):
            out.append("\x01" if value == "" else value.replace("|", "\\|"))
        else:
            out.append(str(value))
    return SEP.join(out) + SEP


SOUNDCLOUD = dict(
    id=7,
    name="SoundCloud",
    title="Night | Drive",
    artist="Someone",
    album="",
    cover="https://i1.sndcdn.com/artworks-x-t500x500.jpg",
    state=0,
    position=42,
    duration=200,
    volume=80,
    rating=5,
    repeat=1,
    shuffle=False,
    rating_system=1,
    available_repeat=7,
    can_set_state=True,
    can_skip_previous=True,
    can_skip_next=True,
    can_set_position=True,
    can_set_volume=True,
    can_set_rating=True,
    can_set_repeat=True,
    can_set_shuffle=True,
    created_at=1,
    updated_at=2,
    active_at=3,
)


# --- the wire -------------------------------------------------------------------


def test_fields_unescape_bars_and_read_u0001_as_empty():
    fields = parse_fields(player_data(**SOUNDCLOUD))
    assert fields["title"] == "Night | Drive"
    assert fields["album"] == ""
    assert fields["state"] == 0
    assert fields["can_set_rating"] == 1


def test_an_update_carries_only_what_changed():
    fields = parse_fields(player_data(position=50, state=1))
    assert fields == {"position": 50, "state": 1}


def test_a_soundcloud_tab_becomes_a_soundcloud_session():
    session = Player("wnp.1-7", parse_fields(player_data(**SOUNDCLOUD))).session()
    assert session is not None
    assert session.service_id == "soundcloud"
    assert session.status == "playing"
    assert session.title == "Night | Drive"
    assert session.liked is True
    assert session.repeat == "off"
    assert session.this_device and session.shared_app_hints and not session.exclusive_app_hints
    assert session.artwork_url.startswith("https://")
    assert {"like", "unlike", "seek", "next", "shuffle"} <= session.controls


def test_an_infinite_number_is_no_number_and_does_not_hide_the_tab():
    live = dict(SOUNDCLOUD, duration=float("inf"), volume=float("nan"))
    data = player_data(**live).replace("inf", "Infinity").replace("nan", "NaN")
    fields = parse_fields(data)
    assert "duration" not in fields and "volume" not in fields
    session = Player("wnp.1-7", fields).session()
    assert session is not None and session.duration == 0 and session.volume == -1


def test_repeat_is_offered_only_where_the_extension_will_do_it():
    no_rating = dict(SOUNDCLOUD, can_set_rating=False)
    assert "repeat" not in Player("k", parse_fields(player_data(**no_rating))).controls()
    assert "repeat" in Player("k", parse_fields(player_data(**SOUNDCLOUD))).controls()


def test_a_youtube_video_is_its_own_session_other_video_sites_are_not():
    # The browser's one media session follows whichever tab plays: a video
    # without a session of its own vanished while music played.
    youtube = dict(SOUNDCLOUD, name="YouTube")
    session = Player("wnp.1-7", parse_fields(player_data(**youtube))).session()
    assert session is not None and session.service_id == "youtube"
    twitch = dict(SOUNDCLOUD, name="Twitch")
    assert Player("wnp.1-8", parse_fields(player_data(**twitch))).session() is None


def test_one_tab_reported_by_two_extensions_is_one_session():
    video = dict(SOUNDCLOUD, name="YouTube", title="A video", artist="A channel")
    bare_controls = dict(video, can_skip_next=False, can_set_shuffle=False, can_set_repeat=False)
    official = Player("wnp.1-7", parse_fields(player_data(**bare_controls))).session()
    bridge = Player("wnp.2-40", parse_fields(player_data(**video))).session()
    music = Player("wnp.2-41", parse_fields(player_data(**SOUNDCLOUD))).session()
    kept = one_per_playback([official, music, bridge])
    assert [s.key for s in kept] == ["wnp.2-40", "wnp.2-41"]
    # The two report a press a moment apart: the one kept never flips, or Astra
    # sees the player go and another come.
    for statuses in [("playing", "paused"), ("paused", "playing"), ("paused", "paused")]:
        official.status, bridge.status = statuses
        assert [s.key for s in one_per_playback([official, bridge])] == ["wnp.2-40"]
    # The same video in two tabs of one extension is two playbacks.
    second_tab = Player("wnp.2-42", parse_fields(player_data(**video))).session()
    assert [s.key for s in one_per_playback([bridge, second_tab])] == ["wnp.2-40", "wnp.2-42"]


def _browser(number: int, *, bridge: bool, user_agent: str, tabs: list[tuple[str, str, str]]) -> _Connection:
    conn = _Connection(number, None)
    conn.bridge = bridge
    conn.user_agent = user_agent
    for player_id, site, title in tabs:
        player = Player(conn.key(player_id))
        player.fields.update(name=site, title=title, state=0)
        conn.players[player_id] = player
    return conn


def test_where_the_bridge_reads_a_browser_the_official_extension_there_is_not_heard():
    """The owner's Chrome runs both extensions: only the bridge's tabs count there.
    The official extension in ANOTHER browser is still heard, but never for a
    YouTube video (it counts hover previews as playing)."""
    chrome, firefox = "Mozilla/5.0 Chrome/131", "Mozilla/5.0 Firefox/133"
    bridge = _browser(1, bridge=True, user_agent=chrome, tabs=[("7", "YouTube Music", "Song"), ("8", "YouTube", "A video")])
    official = _browser(2, bridge=False, user_agent=chrome, tabs=[("a1", "YouTube Music", "Song"), ("b2", "YouTube", "Preview")])
    elsewhere = _browser(3, bridge=False, user_agent=firefox, tabs=[("c3", "SoundCloud", "Track"), ("d4", "YouTube", "Clip")])
    keys = [player.key for player in readable_players([bridge, official, elsewhere])]
    assert keys == ["wnp.1-7", "wnp.1-8", "wnp.3-c3"]

    alone = _browser(4, bridge=False, user_agent=chrome, tabs=[("e5", "YouTube Music", "Song")])
    assert [p.key for p in readable_players([alone])] == ["wnp.4-e5"], "no bridge: heard as before"


def test_a_site_without_ratings_offers_no_like():
    vk = dict(SOUNDCLOUD, name="VK", rating=0, rating_system=0, can_set_rating=False)
    session = Player("wnp.1-8", parse_fields(player_data(**vk))).session()
    assert session.service_id == "vk"
    assert session.liked is None
    assert "like" not in session.controls


# --- the adapter over a socket ------------------------------------------------------


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out")


def _started(credentials, port, tmp_path, *, yandex=False):
    config = {**ALL_OFF, "web_players_enabled": True, "wnp_port": port, "yandex_enabled": yandex}
    plugin = MusicServices(credentials, SettingsStore(tmp_path / "music-settings.json"))
    return Harness(plugin).with_config(config).start()


def test_a_browser_tab_reaches_astra_and_takes_a_like(credentials, free_port, tmp_path):
    h = _started(credentials, free_port, tmp_path)
    try:

        async def browser():
            async with connect(
                f"ws://127.0.0.1:{free_port}", origin="chrome-extension://abcdefghijklmnop"
            ) as ws:
                hello = await ws.recv()
                assert hello.startswith("ADAPTER_VERSION ") and hello.endswith(";WNPLIB_REVISION 3")
                await ws.send(f"0 7 {player_data(**dict(SOUNDCLOUD, rating=0))}")

                snapshot = await asyncio.to_thread(
                    _wait_for, lambda: [s for s in h.music_snapshot().sessions if s.service_id == "soundcloud"]
                )
                [session] = snapshot
                assert session.title == "Night | Drive"
                assert not session.liked

                # Astra presses like; the extension runs it in the tab and answers.
                pressed = asyncio.create_task(asyncio.to_thread(h.music_control, session.session_key, "like"))
                event = await asyncio.wait_for(ws.recv(), 3)
                player_id, event_id, kind, data = event.split(" ")
                assert (player_id, kind, data) == ("7", "5", "5")
                await ws.send(f"3 {event_id} 1")
                answer = await pressed
                assert answer.error_code == ""

                # A failed event is a refusal Astra can say, not a hang.
                pressed = asyncio.create_task(asyncio.to_thread(h.music_control, session.session_key, "pause"))
                event = await asyncio.wait_for(ws.recv(), 3)
                await ws.send(f"3 {event.split(' ')[1]} 2")
                assert (await pressed).error_code == "unavailable"

                await ws.send("2 7")
                await asyncio.to_thread(
                    _wait_for, lambda: not [s for s in h.music_snapshot().sessions if s.service_id == "soundcloud"]
                )

        asyncio.run(browser())
    finally:
        h.stop()


def test_a_web_page_may_not_connect(credentials, free_port, tmp_path):
    h = _started(credentials, free_port, tmp_path)
    try:

        async def page():
            with pytest.raises(websockets.exceptions.InvalidStatus) as refused:
                async with connect(f"ws://127.0.0.1:{free_port}", origin="https://evil.example"):
                    pass
            assert refused.value.response.status_code == 403

        asyncio.run(page())
    finally:
        h.stop()


def test_a_taken_port_is_said_not_raised(credentials, free_port, tmp_path):
    import socket

    with socket.socket() as squatter:
        squatter.bind(("127.0.0.1", free_port))
        squatter.listen()
        h = _started(credentials, free_port, tmp_path)
        try:
            [wnp] = [s for s in h.ui_call("services_status").json["services"] if s["id"] == "wnp"]
            assert wnp["status"] == "error"
            assert str(free_port) in wnp["message"]
        finally:
            h.stop()


def test_play_actions_for_services_playlists_liked_and_search(credentials, free_port, tmp_path):
    import json

    h = _started(credentials, free_port, tmp_path)
    try:

        async def browser():
            async with connect(
                f"ws://127.0.0.1:{free_port}", origin="chrome-extension://abcdefghijklmnop"
            ) as ws:
                await ws.recv()
                await ws.send("PLAY_CONFIRMATION")

                async def confirm(payload, title="Current track"):
                    result = json.dumps({"title": title, "artist": "Current artist"})
                    await ws.send(f'PLAY_RESULT {payload["reqId"]} {result}')

                await asyncio.to_thread(
                    _wait_for, lambda: any(s.service_id == "wnp" and s.status == "ready" for s in h.music_snapshot().services)
                )

                # 1. Play liked songs on Yandex Music via service_id
                task = asyncio.create_task(
                    asyncio.to_thread(h.music_play, query="лайкнутые песни", service_id="yandex")
                )
                msg = str(await asyncio.wait_for(ws.recv(), 3))
                assert msg.startswith("PLAY_ACTION ")
                payload = json.loads(msg[len("PLAY_ACTION "):])
                assert payload["service"] == "yandex"
                assert payload["action"] == "liked"
                assert payload["url"] == "https://music.yandex.ru/collection"
                await confirm(payload)
                assert (await task).error_code == ""

                # 2. Play a specific playlist on Spotify mentioned in query
                task = asyncio.create_task(
                    asyncio.to_thread(h.music_play, query="плейлист Фонк в Спотифае", kind="playlist")
                )
                msg = str(await asyncio.wait_for(ws.recv(), 3))
                payload = json.loads(msg[len("PLAY_ACTION "):])
                assert payload["service"] == "spotify"
                assert payload["action"] == "playlist"
                assert payload["query"] == "Фонк"
                assert payload["url"] == "https://open.spotify.com/collection/playlists"
                await confirm(payload)
                assert (await task).error_code == ""

                # 3. Play a track on YouTube Music by service_id
                task = asyncio.create_task(
                    asyncio.to_thread(h.music_play, query="Daft Punk Instant Crush", service_id="ytmusic")
                )
                msg = str(await asyncio.wait_for(ws.recv(), 3))
                payload = json.loads(msg[len("PLAY_ACTION "):])
                assert payload["service"] == "ytmusic"
                assert payload["action"] == "search"
                assert payload["query"] == "Daft Punk Instant Crush"
                assert "music.youtube.com/search?q=" in payload["url"]
                await ws.send('PLAY_RESULT 999 {"title":"Wrong request"}')
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), 0.05)
                await confirm(payload, "Instant Crush")
                reply = await task
                assert reply.error_code == ""
                assert reply.played.title == "Instant Crush"

                # 4. Play SoundCloud by service name in query
                task = asyncio.create_task(
                    asyncio.to_thread(h.music_play, query="включи саундклауд")
                )
                msg = str(await asyncio.wait_for(ws.recv(), 3))
                payload = json.loads(msg[len("PLAY_ACTION "):])
                assert payload["service"] == "soundcloud"
                await confirm(payload)
                assert (await task).error_code == ""

                # 5. Play VK Mix (wave)
                task = asyncio.create_task(
                    asyncio.to_thread(h.music_play, query="VK Микс", service_id="vk")
                )
                msg = str(await asyncio.wait_for(ws.recv(), 3))
                payload = json.loads(msg[len("PLAY_ACTION "):])
                assert payload["service"] == "vk"
                assert payload["action"] == "wave"
                await confirm(payload)
                assert (await task).error_code == ""

                # 6. Scan page items via search() and play selected ref
                search_task = asyncio.create_task(
                    asyncio.to_thread(h.music_search, query="Плейлист дня 1", kind="playlist")
                )
                scan_msg = str(await asyncio.wait_for(ws.recv(), 3))
                assert scan_msg.startswith("SCAN_PAGE ")
                scan_req = json.loads(scan_msg[len("SCAN_PAGE "):])
                await ws.send(
                    f'SCAN_RESULT {scan_req["reqId"]} '
                    + json.dumps(
                        [{"title": "Плейлист дня 1", "subtitle": "VK Music", "kind": "playlist"}],
                        ensure_ascii=False,
                    )
                )
                search_res = await search_task
                assert search_res.error_code == ""
                assert len(search_res.items) == 1
                assert search_res.items[0].title == "Плейлист дня 1"

                play_ref_task = asyncio.create_task(
                    asyncio.to_thread(h.music_play, item_ref=search_res.items[0].item_ref)
                )
                msg = str(await asyncio.wait_for(ws.recv(), 3))
                payload = json.loads(msg[len("PLAY_ACTION "):])
                assert payload["service"] == "vk"
                assert payload["action"] == "playlist"
                assert payload["query"] == "Плейлист дня 1"
                await confirm(payload)
                assert (await play_ref_task).error_code == ""

                failed = asyncio.create_task(asyncio.to_thread(h.music_play, query="Нет такого трека", service_id="yandex"))
                msg = str(await asyncio.wait_for(ws.recv(), 3))
                payload = json.loads(msg[len("PLAY_ACTION "):])
                await ws.send(f'PLAY_RESULT {payload["reqId"]} {{}}')
                assert (await failed).error_code == "unavailable"

                # Empty query while already playing refuses with guidance instead of faking success.
                await ws.send(f"0 9 {player_data(**dict(SOUNDCLOUD, name='VK', state=0, title='PlayingNow'))}")
                await asyncio.to_thread(
                    _wait_for, lambda: [s for s in h.music_snapshot().sessions if s.service_id == "vk"]
                )
                empty_playing = await asyncio.to_thread(h.music_play, query="")
                assert empty_playing.error_code == "unavailable"
                assert "query" in empty_playing.error_message

                # Empty query while paused still resumes playback normally.
                await ws.send(f"0 9 {player_data(**dict(SOUNDCLOUD, name='VK', state=1, title='PausedNow'))}")
                await asyncio.to_thread(
                    _wait_for, lambda: [s for s in h.music_snapshot().sessions if s.status == "paused"]
                )
                resume_task = asyncio.create_task(asyncio.to_thread(h.music_play, query=""))
                event = str(await asyncio.wait_for(ws.recv(), 3))
                player_id, event_id, kind, data = event.split(" ")
                assert (player_id, kind, data) == ("9", "0", "0")
                await ws.send(f"3 {event_id} 1")
                assert (await resume_task).error_code == ""

        asyncio.run(browser())
    finally:
        h.stop()


def test_yandex_play_reports_the_app_error_when_a_browser_is_connected(credentials, free_port, tmp_path, monkeypatch):
    async def start(adapter):
        adapter._set_status("ready", "")

    async def play(*args):
        raise MusicError(NO_ACTIVE_DEVICE, "No available Yandex Music player.")

    monkeypatch.setattr(YandexAdapter, "start", start)
    monkeypatch.setattr(YandexAdapter, "play", play)
    h = _started(credentials, free_port, tmp_path, yandex=True)
    try:
        async def browser():
            async with connect(
                f"ws://127.0.0.1:{free_port}", origin="chrome-extension://abcdefghijklmnop"
            ) as ws:
                await ws.recv()
                await ws.send("PLAY_CONFIRMATION")
                reply = await asyncio.to_thread(h.music_play, query="Династия", service_id="yandex")
                assert reply.error_code == NO_ACTIVE_DEVICE
                assert reply.error_message == "No available Yandex Music player."
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(ws.recv(), 0.05)

        asyncio.run(browser())
    finally:
        h.stop()
