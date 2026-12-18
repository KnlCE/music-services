"""YouTube Music through Pear Desktop's API Server, against recorded answers."""

import asyncio
import json
from collections.abc import Callable

import httpx
import pytest

from src.model import NOT_SUPPORTED, WAVE, MusicError, Session
from src.services.base import Context
from src.services.ytmusic import YouTubeMusicAdapter, _differs, _Pear, _Ytmd

SONG = {
    "title": "Song",
    "artist": "Band",
    "album": "Record",
    "imageSrc": "https://lh3.googleusercontent.com/cover=w544-h544",
    "isPaused": False,
    "songDuration": 215,
    "elapsedSeconds": 31,
    "url": "https://music.youtube.com/watch?v=abc123",
    "videoId": "abc123",
    "mediaType": "AUDIO",
}

QUEUE = {
    "items": [
        {"playlistPanelVideoRenderer": {
            "title": {"runs": [{"text": "Before"}]},
            "shortBylineText": {"runs": [{"text": "Band"}]},
            "lengthText": {"runs": [{"text": "3:05"}]},
            "videoId": "zzz",
            "selected": False,
        }},
        {"playlistPanelVideoWrapperRenderer": {"primaryRenderer": {"playlistPanelVideoRenderer": {
            "title": {"runs": [{"text": "Song"}]},
            "shortBylineText": {"runs": [{"text": "Band"}]},
            "lengthText": {"runs": [{"text": "3:35"}]},
            "thumbnail": {"thumbnails": [{"url": "https://i.ytimg.com/a.jpg", "width": 60}]},
            "videoId": "abc123",
            "selected": True,
        }}}},
    ]
}


class FakePear:
    """Answers like Pear Desktop's API Server and records what it was told.

    Its queue is real: ``POST /queue`` lands only after ``lag`` more reads of
    ``GET /queue``, as in the app, where the insert is an IPC message and then
    a network fetch that the 204 does not wait for.
    """

    def __init__(self, liked=False, repeat="NONE", shuffle=False, token_required=False, lag=2):
        self.liked = liked
        self.repeat = repeat
        self.shuffle = shuffle
        self.token_required = token_required
        self.lag = lag
        self.queue = ["zzz", "abc123", "after"]
        self.selected = 1
        self.pending: list[list] = []  # [reads left, video id, position]
        self.posts: list[tuple[str, str, dict]] = []

    def _settle(self):
        for job in list(self.pending):
            job[0] -= 1
            if job[0] < 0:
                self.pending.remove(job)
                _, video_id, position = job
                if position == "INSERT_AT_END" or self.selected < 0:
                    self.queue.append(video_id)
                else:
                    self.queue.insert(self.selected + 1, video_id)

    def _queue_body(self):
        items = []
        for i, video_id in enumerate(self.queue):
            renderer = {
                "title": {"runs": [{"text": "Song" if video_id == "abc123" else video_id}]},
                "shortBylineText": {"runs": [{"text": "Band"}]},
                "lengthText": {"runs": [{"text": "3:35"}]},
                "videoId": video_id,
                "selected": i == self.selected,
            }
            if i == 1:
                renderer["thumbnail"] = {"thumbnails": [{"url": "https://i.ytimg.com/a.jpg", "width": 60}]}
                items.append({"playlistPanelVideoWrapperRenderer": {"primaryRenderer": {"playlistPanelVideoRenderer": renderer}}})
            else:
                items.append({"playlistPanelVideoRenderer": renderer})
        return {"items": items}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        if self.token_required and request.headers.get("Authorization") != "Bearer tok":
            return httpx.Response(401)
        if request.method == "GET":
            if path == "/queue":
                self._settle()
                return httpx.Response(200, json=self._queue_body())
            body = {
                "/song": SONG,
                "/like-state": {"state": "LIKE" if self.liked else "INDIFFERENT"},
                "/repeat-mode": {"mode": self.repeat},
                "/shuffle": {"state": self.shuffle},
            }.get(path)
            return httpx.Response(200, json=body) if body is not None else httpx.Response(404)
        payload = json.loads(request.content) if request.content else {}
        self.posts.append((request.method, path, payload))
        if path == "/like":
            self.liked = not self.liked
        elif path == "/queue" and request.method == "POST":
            self.pending.append([self.lag, payload["videoId"], payload["insertPosition"]])
        elif path == "/queue" and request.method == "PATCH":
            self.selected = payload["index"]
        return httpx.Response(204)


def adapter_with(pear: Callable[[httpx.Request], httpx.Response], token: str = "") -> YouTubeMusicAdapter:
    ctx = Context(credentials=None, settings=lambda: {}, changed=lambda: None, open_url=lambda _u: None)
    adapter = YouTubeMusicAdapter(ctx)
    client = httpx.AsyncClient(transport=httpx.MockTransport(pear))
    adapter._pear = _Pear(client, 26538, token)
    return adapter


def run(coro):
    return asyncio.run(coro)


def test_the_playing_song_becomes_a_session():
    adapter = adapter_with(FakePear(liked=True, repeat="ONE", shuffle=True))
    answered, session = run(adapter._read_pear())
    assert answered
    assert session.key == "ytmusic.pear" and session.service_id == "ytmusic"
    assert (session.title, session.artist, session.album) == ("Song", "Band", "Record")
    assert session.status == "playing"
    assert session.volume == -1  # API without GET /volume still publishes a session.
    assert session.liked is True and session.repeat == "track" and session.shuffle
    assert session.track_ref == "ytmusic:track:abc123"
    assert "com.github.th-ch.youtube-music" in session.exclusive_app_hints
    assert {"like", "queue", "play_into"} <= session.controls


def test_a_server_that_wants_a_token_is_noticed_not_mistaken_for_no_app():
    adapter = adapter_with(FakePear(token_required=True))
    answered, session = run(adapter._read_pear())
    assert (answered, session) == (False, None)
    assert adapter._pear.refused


def test_like_presses_the_toggle_only_when_it_must():
    pear = FakePear(liked=True)
    adapter = adapter_with(pear)
    run(adapter.control("ytmusic.pear", "like", ""))
    assert pear.posts == []  # already liked: pressing would UNlike it
    run(adapter.control("ytmusic.pear", "unlike", ""))
    assert pear.posts == [("POST", "/like", {})]
    assert pear.liked is False


def test_repeat_steps_the_cycle_to_the_wanted_mode():
    pear = FakePear(repeat="ALL")
    adapter = adapter_with(pear)
    run(adapter.control("ytmusic.pear", "repeat", "off"))
    # NONE → ALL → ONE → NONE: from ALL to NONE is two presses.
    assert pear.posts == [("POST", "/switch-repeat", {"iteration": 2})]


def test_the_queue_reads_both_renderer_shapes_and_marks_the_current_one():
    adapter = adapter_with(FakePear())
    items, current = run(adapter.queue("ytmusic.pear", 10))
    assert [i.title for i in items] == ["zzz", "Song", "after"]
    assert current == 1
    assert items[1].duration == 215.0
    assert items[1].ref == "ytmusic:queue:1"
    assert items[1].artwork_url == "https://i.ytimg.com/a.jpg"


def test_playing_a_queue_entry_jumps_to_it():
    pear = FakePear()
    adapter = adapter_with(pear)
    run(adapter.play("ytmusic:queue:0", "", "", "now", "ytmusic.pear"))
    assert pear.posts == [("PATCH", "/queue", {"index": 0})]


def test_playing_a_track_now_waits_for_pear_then_jumps_to_it():
    # Pear's 204 comes before the track is in the queue; a /next sent then
    # would play the OLD next track. The adapter waits and jumps to it.
    pear = FakePear(lag=3)
    adapter = adapter_with(pear)
    run(adapter.play("ytmusic:track:new1", "", "", "now", "ytmusic.pear"))
    assert pear.queue[pear.selected] == "new1"
    assert ("POST", "/next", {}) not in pear.posts


def test_an_album_keeps_its_order_whatever_the_mode(monkeypatch):
    async def ids(kind, ident):
        return ["a1", "a2", "a3"], "OLAK5uy_album"

    for mode, expect in (("now", ["a1", "a2", "a3"]), ("next", ["a1", "a2", "a3"]), ("end", ["a1", "a2", "a3"])):
        pear = FakePear(lag=1)
        adapter = adapter_with(pear)
        monkeypatch.setattr(adapter, "_video_ids", ids)

        async def scenario():
            await adapter.play("ytmusic:album:MPREb_x", "", "", mode, "ytmusic.pear")
            while adapter._tasks:
                await asyncio.gather(*list(adapter._tasks))

        run(scenario())
        start = pear.queue.index("a1")
        assert pear.queue[start:start + 3] == expect, (mode, pear.queue)
        if mode == "now":
            assert pear.queue[pear.selected] == "a1"
        elif mode == "next":
            assert start == pear.selected + 1
        else:
            assert pear.queue[-3:] == expect


def test_ytmd_plays_an_album_as_its_playlist(monkeypatch):
    sent = []

    class FakeYtmd:
        token = "t"

        async def command(self, command, data=None):
            sent.append((command, data))

    ctx = Context(credentials=None, settings=lambda: {}, changed=lambda: None, open_url=lambda _u: None)
    adapter = YouTubeMusicAdapter(ctx)
    adapter._ytmd = FakeYtmd()
    adapter._session = Session(key="ytmusic.ytmd", service_id="ytmusic")
    monkeypatch.setattr("src.services.ytmusic._Ytmd", FakeYtmd)

    async def ids(kind, ident):
        return ["a1", "a2"], "OLAK5uy_album"

    monkeypatch.setattr(adapter, "_video_ids", ids)
    run(adapter.play("ytmusic:album:MPREb_x", "", "", "now", "ytmusic.ytmd"))
    assert sent == [("changeVideo", {"videoId": "a1", "playlistId": "OLAK5uy_album"})]


def test_a_moving_position_alone_is_not_a_new_snapshot():
    a = Session(key="k", service_id="s", status="playing", title="t", position=10.0, duration=100)
    b = Session(key="k", service_id="s", status="playing", title="t", position=10.5, duration=100)
    assert not _differs(a, b)
    b.position = 40.0  # a seek
    assert _differs(a, b)
    b.position = 10.5
    b.liked = True
    assert _differs(a, b)
    assert _differs(None, b) and not _differs(None, None)


def test_pear_reports_volume_and_keeps_the_write_contract():
    pear = FakePear()

    def respond(request):
        if request.method == "GET" and request.url.path == "/api/v1/volume":
            return httpx.Response(200, json={"state": 37, "isMuted": False})
        return pear(request)

    adapter = adapter_with(respond)
    _, session = run(adapter._read_pear())
    assert session is not None and session.volume == 37
    run(adapter.control("ytmusic.pear", "volume", "105"))
    assert pear.posts == [("POST", "/volume", {"volume": 100})]


def test_pear_play_now_with_no_selection_jumps_to_the_appended_track():
    pear = FakePear(lag=0)
    pear.selected = -1
    adapter = adapter_with(pear)
    run(adapter.play("ytmusic:track:new1", "", "", "now", "ytmusic.pear"))
    assert pear.queue[pear.selected] == "new1"


def test_small_queue_window_includes_the_current_track():
    adapter = adapter_with(FakePear())
    items, current = run(adapter.queue("ytmusic.pear", 1))
    assert [item.title for item in items] == ["Song"]
    assert current == 0


def test_ytmd_lists_automix_with_playable_indices_and_clears_an_idle_queue():
    state = {"video": {"id": "abc123"}, "player": {"queue": {
        "items": [{"title": "Song", "selected": True}],
        "automixItems": [{"title": "Autoplay"}],
    }}}
    sent = []

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json=state)
        sent.append(json.loads(request.content))
        return httpx.Response(204)

    async def scenario():
        adapter = adapter_with(FakePear())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            adapter._ytmd = _Ytmd(client, 9863, "token")
            await adapter._read_ytmd()
            items, current = await adapter.queue("ytmusic.ytmd", 10)
            assert [item.title for item in items] == ["Song", "Autoplay"]
            assert current == 0
            await adapter.play(items[1].ref, "", "", "now", "ytmusic.ytmd")
            assert sent == [{"command": "playQueueIndex", "data": 1}]
            state.clear()
            assert await adapter._read_ytmd() == (True, None)
            assert await adapter.queue("ytmusic.ytmd", 10) == ([], -1)

    run(scenario())


class Catalogue:
    """YouTube Music's public catalogue: one artist with a radio, one song."""

    def __init__(self):
        self.watched = []

    def search(self, query, filter_, scope, limit):
        if filter_ == "artists":
            return [{"resultType": "artist", "artist": "Oasis", "radioId": "RDEMoasis0radio", "thumbnails": []}]
        return [{"resultType": "song", "videoId": "6hzrDeceEKc", "title": "Wonderwall",
                 "artists": [{"name": "Oasis"}], "thumbnails": []}]

    def get_watch_playlist(self, video_id=None, playlist_id=None, limit=25, radio=False):
        self.watched.append((video_id, playlist_id, radio))
        return {"tracks": [{"videoId": video_id or "first000000"}, {"videoId": "second00000"}]}


def radio_adapter():
    adapter = YouTubeMusicAdapter(Context(credentials=None, settings=lambda: {}, changed=lambda: None,
                                          open_url=lambda _u: None))
    catalogue = Catalogue()
    adapter._searcher = lambda: catalogue
    return adapter, catalogue


def test_a_radio_for_an_artist_is_the_artists_own():
    adapter, _ = radio_adapter()
    for query in ("Oasis", "oasis radio"):
        item = run(adapter._radio(query))
        assert (item.ref, item.kind, item.title) == ("ytmusic:wave:RDEMoasis0radio", WAVE, "Oasis")


def test_a_song_that_only_finds_some_artist_gets_the_songs_radio():
    adapter, _ = radio_adapter()
    assert run(adapter._radio("Wonderwall")).ref == "ytmusic:wave:RDAMVM6hzrDeceEKc"


def test_a_radio_plays_its_watch_list_and_a_songs_starts_with_the_song():
    adapter, catalogue = radio_adapter()
    assert run(adapter._video_ids(WAVE, "RDAMVM6hzrDeceEKc")) == (["6hzrDeceEKc", "second00000"], "RDAMVM6hzrDeceEKc")
    assert run(adapter._video_ids(WAVE, "RDEMoasis0radio")) == (["first000000", "second00000"], "RDEMoasis0radio")
    assert catalogue.watched == [("6hzrDeceEKc", None, True), (None, "RDEMoasis0radio", False)]


def test_a_radio_needs_something_to_start_from():
    adapter, _ = radio_adapter()
    with pytest.raises(MusicError) as refused:
        run(adapter._radio("  "))
    assert refused.value.code == NOT_SUPPORTED


def test_ytmd_plays_a_radio_as_its_playlist(monkeypatch):
    sent = []

    class FakeYtmd:
        token = "t"

        async def command(self, command, data=None):
            sent.append((command, data))

    adapter, _ = radio_adapter()
    adapter._ytmd = FakeYtmd()
    adapter._session = Session(key="ytmusic.ytmd", service_id="ytmusic")
    monkeypatch.setattr("src.services.ytmusic._Ytmd", FakeYtmd)
    item = run(adapter.play("", "Oasis", WAVE, "now", "ytmusic.ytmd"))
    assert item.kind == WAVE
    assert sent == [("changeVideo", {"videoId": "first000000", "playlistId": "RDEMoasis0radio"})]

