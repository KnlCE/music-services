"""Desktop apps: starting one with its DevTools port, and each adapter's choice to play there."""

import asyncio
import json
from pathlib import Path

import pytest
from yandex_music.ynison.models import ynison_state as ys

from src import apps
from src.apps import App, AppSpec, Opened, drive
from src.model import NEXT_UP, NO_ACTIVE_DEVICE, PREMIUM_REQUIRED, Item, MusicError
from src.services.base import Context
from src.services.spotify import SpotifyAdapter
from src.services.yandex import YandexAdapter, _app_link
from src.services import ytmusic
from src.services.ytmusic import YouTubeMusicAdapter, _app_steps, _watch_url

EXE = Path("C:/Apps/Music/Music.exe")


class FakeProcesses:
    def __init__(self, running=()):
        self.running = list(running)
        self.started: list[list[str]] = []
        self.stopped: list[int] = []

    def list(self):
        return [(pid, str(EXE)) for pid in self.running]

    def stop(self, pids):
        self.stopped += pids
        self.running = [p for p in self.running if p not in pids]

    def start(self, exe, args):
        self.started.append(list(args))
        if not self.running:
            self.running = [100]


class FakePage:
    def __init__(self, href="music-application://desktop/main"):
        self.href = href
        self.closed = False

    async def evaluate(self, expression):
        return self.href if expression == "location.href" else None

    async def close(self):
        self.closed = True


class FakeDevTools:
    """A page appears once the app was started with the port (or is given up front)."""

    def __init__(self, procs, page=None):
        self.procs = procs
        self.fixed = page

    async def page(self, port, prefix):
        if self.fixed is not None:
            return self.fixed
        if any(f"--remote-debugging-port={port}" in a for a in self.procs.started):
            return FakePage()
        return None


def app(procs, devtools):
    spec = AppSpec("music", "Music", 39999, "music-application://desktop", lambda: [EXE])
    a = App(spec, procs, devtools)
    a.exe = lambda: EXE  # the fake path exists for the test
    return a


def run(coro):
    return asyncio.run(coro)


def test_a_closed_app_starts_with_the_port_and_the_link():
    procs = FakeProcesses()
    opened = run(app(procs, FakeDevTools(procs)).open(["yandexmusic://album/1"], 1.0))
    assert procs.started == [["--remote-debugging-port=39999", "yandexmusic://album/1"]]
    assert opened.page is not None and opened.before is None
    assert procs.stopped == []


def test_an_app_opened_without_the_port_is_restarted_with_it():
    procs = FakeProcesses(running=[7, 8])
    opened = run(app(procs, FakeDevTools(procs)).open(["link"], 1.0))
    assert procs.stopped == [7, 8]
    assert procs.started == [["--remote-debugging-port=39999", "link"]]
    assert opened.page is not None


def test_an_app_with_our_port_gets_the_link_as_a_second_start():
    procs = FakeProcesses(running=[7])
    page = FakePage(href="music-application://desktop/album/5")
    opened = run(app(procs, FakeDevTools(procs, page)).open(["link"], 1.0))
    assert procs.started == [["link"]] and procs.stopped == []
    assert opened.page is page and opened.before == "music-application://desktop/album/5"


def test_someone_elses_devtools_on_our_port_is_not_driven():
    procs = FakeProcesses()
    page = FakePage()
    with pytest.raises(OSError):
        run(app(procs, FakeDevTools(procs, page)).open(["link"], 1.0))
    assert page.closed and procs.started == []


def test_a_start_link_ends_a_running_copy_first():
    procs = FakeProcesses(running=[3])
    run(app(procs, FakeDevTools(procs)).start_with(["--uri=spotify:track:x"]))
    assert procs.stopped == [3] and procs.started == [["--uri=spotify:track:x"]]


def test_a_slow_start_answers_now_and_plays_once_in_the_background(monkeypatch):
    monkeypatch.setattr(apps, "FOREGROUND_WAIT", 0.05)
    procs = FakeProcesses()
    pressed = []
    background = []

    async def steps(page, opened):
        await asyncio.sleep(0.2)
        pressed.append(opened.page)
        return True

    async def scenario():
        result = await drive(app(procs, FakeDevTools(procs)), ["link"], steps, background.append)
        assert result is None and len(background) == 1
        await background[0]
        return result

    run(scenario())
    assert len(pressed) == 1, "the press happens once, not again from the background"


def test_a_quick_play_answers_with_its_outcome():
    procs = FakeProcesses()

    async def played(page, opened):
        return True

    async def not_played(page, opened):
        return False

    assert run(drive(app(procs, FakeDevTools(procs)), [], played, lambda _c: None)) is True
    assert run(drive(app(procs, FakeDevTools(procs)), [], not_played, lambda _c: None)) is False


def test_a_page_the_app_closes_is_a_failed_play_not_a_crash():
    from websockets.exceptions import ConnectionClosedError

    from src.apps import Page

    class ClosedSocket:
        async def send(self, _data):
            raise ConnectionClosedError(None, None)

        async def close(self):
            pass

    with pytest.raises(RuntimeError):
        run(Page(ClosedSocket()).evaluate("1"))

    procs = FakeProcesses()

    async def steps(page, opened):
        raise RuntimeError("the page closed")

    assert run(drive(app(procs, FakeDevTools(procs)), [], steps, lambda _c: None)) is False


# --- Yandex ---------------------------------------------------------------------------------
def test_a_yandex_deep_link_carries_only_ids():
    assert _app_link("track", "111:222") == ("yandexmusic://album/222/track/111", "111")
    assert _app_link("playlist", "5:1003") == ("yandexmusic://users/5/playlists/1003", "1003")
    assert _app_link("wave", "user:onyourwave")[0] == "yandexmusic://play-vibe?seeds=user%3Aonyourwave"
    for kind, ident in (("track", "111"), ("album", "1/../x"), ("artist", "1?x=2"), ("wave", "a b")):
        with pytest.raises(MusicError):
            _app_link(kind, ident)


class FakeApp:
    def __init__(self):
        self.installed_ = True

    def installed(self):
        return self.installed_


class FakeApps:
    def __init__(self):
        self.yandex = FakeApp()
        self.ytmusic = FakeApp()
        self.spotify = FakeApp()


def ctx(apps_=None, **settings):
    return Context(credentials=None, settings=lambda: settings, changed=lambda: None,
                   open_url=lambda _u: None, apps=apps_)


def yandex_state(active: bool, offline_phone: bool):
    return ys.PutYnisonStateResponse(
        player_state=ys.PlayerState(
            status=ys.PlayingStatus(paused=not active),
            player_queue=ys.PlayerQueue(current_playable_index=-1, playable_list=[]),
        ),
        devices=[ys.Device(info=ys.DeviceInfo(device_id="phone", title="Phone"), is_offline=offline_phone)],
        active_device_id_optional="phone" if active else "",
    )


def test_yandex_plays_in_this_computers_app_when_nothing_plays_anywhere(monkeypatch):
    a = YandexAdapter(ctx(FakeApps()))
    a._state = yandex_state(active=False, offline_phone=True)
    seen = []

    async def in_app(app, ref, query, kind):
        seen.append((ref, query, kind))
        return Item(ref="yandex:track:1:2", kind="track", title="Песня", service_id="yandex")

    monkeypatch.setattr(a, "_play_in_app", in_app)
    item = run(a.play("", "Кино", "track", "now", ""))
    assert seen == [("", "Кино", "track")] and item.title == "Песня"


def test_yandex_keeps_a_playing_device_and_skips_offline_ones():
    a = YandexAdapter(ctx(FakeApps()))
    a._ynison = type("Y", (), {"device_id": "astra"})()
    a._state = yandex_state(active=True, offline_phone=False)
    assert a._active_device() is not None
    # An account's old connections are listed but play nothing.
    a._state = yandex_state(active=False, offline_phone=True)
    assert a._available_device() is None


def test_yandex_without_the_app_or_with_it_turned_off_refuses_for_the_tab():
    for apps_, settings in ((None, {}), (FakeApps(), {"play_in_apps": False})):
        a = YandexAdapter(ctx(apps_, **settings))
        a._ynison = type("Y", (), {"device_id": "astra"})()
        a._state = yandex_state(active=False, offline_phone=True)
        with pytest.raises(MusicError) as refused:
            run(a.play("", "Кино", "track", "now", ""))
        assert refused.value.code == NO_ACTIVE_DEVICE


# --- YouTube Music ----------------------------------------------------------------------------
def test_youtube_music_is_ready_to_play_when_its_app_is_installed():
    a = YouTubeMusicAdapter(ctx(FakeApps()))
    [state] = a.services()
    assert state.can_play and state.status == "ready"
    # The settings page still shows the API connection as it is.
    assert a.describe()["status"] == "signed_out"
    [state] = YouTubeMusicAdapter(ctx(None)).services()
    assert not state.can_play


def test_youtube_music_plays_in_its_app_when_no_api_answers(monkeypatch):
    a = YouTubeMusicAdapter(ctx(FakeApps()))
    seen = []

    async def in_app(app, ref, query, kind):
        seen.append(query)
        return Item(ref="ytmusic:track:dQw4w9WgXcQ", kind="track", title="t", service_id="ytmusic")

    monkeypatch.setattr(a, "_play_in_app", in_app)
    run(a.play("", "never gonna", "track", "now", ""))
    assert seen == ["never gonna"]
    with pytest.raises(MusicError):
        run(a.play("", "x", "track", NEXT_UP, ""))  # an app's page cannot queue


def test_a_youtube_music_watch_address_carries_only_ids():
    assert _watch_url("dQw4w9WgXcQ", "PL123") == "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123"
    assert _watch_url("dQw4w9WgXcQ", "x&y=1") == "https://music.youtube.com/watch?v=dQw4w9WgXcQ"
    with pytest.raises(MusicError):
        _watch_url("abc&list=1", None)


class YouTubeMusicPage:
    """A YouTube Music app page: ``resumes`` sends are overridden by the app's own
    last track; a loaded track starts only if ``autoplay``, else on a press."""

    def __init__(self, resumes=0, autoplay=True):
        self.resumes = resumes
        self.autoplay = autoplay
        self.own = False
        self.playing = False
        self.sends = 0
        self.presses = 0

    async def evaluate(self, script):
        if "location.href =" in script:
            self.sends += 1
            if self.resumes:
                self.resumes -= 1  # the app's resume lands over this send
            else:
                self.own, self.playing = True, self.autoplay
            return True
        if ".play()" in script:
            self.presses += 1
            self.playing = self.own
            return True
        return json.dumps({"own": self.own, "playing": self.playing, "held": self.own and not self.playing})


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0  # each look at the clock is a second later
        return self.now


@pytest.fixture
def quick(monkeypatch):
    async def no_wait(_s):
        return None

    monkeypatch.setattr(ytmusic.asyncio, "sleep", no_wait)


def test_youtube_music_sends_the_page_again_over_the_apps_own_resume(quick):
    page = YouTubeMusicPage(resumes=1)
    steps = _app_steps("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ", Clock())
    assert run(steps(page, Opened(page, None))) is True
    assert page.sends == 2 and page.presses == 0


def test_youtube_music_presses_play_when_autoplay_holds_the_track(quick):
    page = YouTubeMusicPage(autoplay=False)
    steps = _app_steps("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ", Clock())
    assert run(steps(page, Opened(page, None))) is True
    assert page.sends == 1 and page.presses == 1


def test_youtube_music_gives_up_on_an_app_that_never_takes_the_page(quick):
    page = YouTubeMusicPage(resumes=99)
    steps = _app_steps("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ", Clock())
    assert run(steps(page, Opened(page, None))) is False
    assert page.sends == ytmusic.APP_SENDS


# --- Spotify ------------------------------------------------------------------------------------
class StartingApp(FakeApp):
    def __init__(self):
        super().__init__()
        self.links = []

    async def start_with(self, args):
        self.links.append(args)


def test_spotify_without_premium_restarts_its_app_on_the_track(monkeypatch):
    fake = FakeApps()
    fake.spotify = StartingApp()
    a = SpotifyAdapter(ctx(fake, spotify_client_id="cid"))
    track = Item(ref="spotify:track:4cOdK2wGLETKBW3PvgPWqT", kind="track", title="t", service_id="spotify")
    album = Item(ref="spotify:album:4cOdK2wGLETKBW3PvgPWqT", kind="album", title="a", service_id="spotify")

    async def target():
        return "desk"

    async def refuse(*_a, **_k):
        raise MusicError(PREMIUM_REQUIRED, "Premium")

    monkeypatch.setattr(a, "_target_device", target)
    monkeypatch.setattr(a, "_api", refuse)
    monkeypatch.setattr(a, "_poke", lambda: None)
    assert run(a.play(track.ref, "", "track", "now", "")) is not None
    assert fake.spotify.links == [["--uri=spotify:track:4cOdK2wGLETKBW3PvgPWqT"]]
    with pytest.raises(MusicError) as refused:
        run(a.play(album.ref, "", "album", "now", ""))
    assert refused.value.code == PREMIUM_REQUIRED, "an album is the browser tab's"
