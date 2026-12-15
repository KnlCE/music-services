"""Yandex Music: a Ynison state, as the server sends it, read into a session."""

import asyncio

from yandex_music.ynison.models import ynison_state as ys

from src.services.base import Context
from src.services.yandex import TrackMeta, YandexAdapter


def state(device_type=ys.DeviceType.WEB_DESKTOP, paused=False, playable_type=ys.PlayablePlayableType.TRACK):
    return ys.PutYnisonStateResponse(
        player_state=ys.PlayerState(
            status=ys.PlayingStatus(progress_ms=30_000, duration_ms=180_000, paused=paused, playback_speed=1.0),
            player_queue=ys.PlayerQueue(
                current_playable_index=0,
                playable_list=[
                    ys.Playable(playable_id="111", album_id_optional="222", playable_type=playable_type, title="Песня")
                ],
                options=ys.PlayerStateOptions(repeat_mode=ys.PlayerStateOptionsRepeatMode.ONE),
            ),
        ),
        devices=[
            ys.Device(info=ys.DeviceInfo(device_id="dev1", title="Яндекс Музыка", type=device_type), volume=0.5),
            ys.Device(info=ys.DeviceInfo(device_id="astra", title="Astra", type=ys.DeviceType.WEB)),
        ],
        active_device_id_optional="dev1",
    )


def adapter() -> YandexAdapter:
    ctx = Context(credentials=None, settings=lambda: {}, changed=lambda: None, open_url=lambda _u: None)
    a = YandexAdapter(ctx)
    a._state = state()
    a._tracks["111"] = TrackMeta(
        title="Песня", artist="Исполнитель", album="Альбом", album_id="222",
        cover="https://avatars.yandex.net/get-music-content/x/400x400", duration=180.0,
    )
    return a


def test_the_active_device_is_the_session():
    [session] = adapter().sessions()
    assert session.key == "yandex" and session.service_id == "yandex"
    assert session.device_name == "Яндекс Музыка"
    assert (session.title, session.artist, session.album) == ("Песня", "Исполнитель", "Альбом")
    assert session.status == "playing" and session.repeat == "track" and session.volume == 50
    assert session.track_ref == "yandex:track:111:222"
    assert session.track_url == "https://music.yandex.ru/album/222/track/111"
    # The desktop app could be this computer: the song decides, so the hints are shared.
    assert session.this_device and not session.exclusive_app_hints
    assert "ru.yandex.desktop.music" in session.shared_app_hints
    assert {"like", "unlike", "queue", "play_into"} <= session.controls


def test_likes_are_unknown_until_the_library_has_been_read():
    a = adapter()
    [session] = a.sessions()
    assert session.liked is None
    a._likes, a._likes_revision = {"111"}, 5
    [session] = a.sessions()
    assert session.liked is True


def test_a_phone_is_a_remote_session_and_a_podcast_has_no_like():
    a = adapter()
    a._state = state(device_type=ys.DeviceType.ANDROID, playable_type=ys.PlayablePlayableType.LOCAL_TRACK)
    [session] = a.sessions()
    assert not session.this_device
    assert "like" not in session.controls
    assert session.track_ref == ""


def test_nothing_is_reported_without_an_active_device():
    a = adapter()
    a._state.active_device_id_optional = ""
    assert a.sessions() == []


def test_a_command_with_nothing_playing_is_a_refusal():
    a = adapter()
    a._ynison = object()  # connected, but…
    a._state.active_device_id_optional = ""
    try:
        asyncio.run(a.control("yandex", "pause", ""))
    except Exception as exc:  # noqa: BLE001
        assert getattr(exc, "code", "") == "no_active_device"
    else:
        raise AssertionError("expected a refusal")


def test_a_queue_edit_keeps_the_current_track_where_it_is_now():
    """The last frame's progress is where the track WAS; re-sent with a fresh
    version it would seek back. `_put_queue` sends where it is now."""
    import time as _time

    sent = []

    class Ynison:
        device_id = "astra"

        async def send(self, request):
            sent.append(request)

    a = adapter()
    a._ynison = Ynison()
    status = ys.PlayingStatus(
        progress_ms=30_000,
        duration_ms=180_000,
        paused=False,
        playback_speed=1.0,
        version=ys.UpdateVersion(device_id="dev1", version=1, timestamp_ms=int(_time.time() * 1000) - 10_000),
    )
    asyncio.run(a._put_queue(a._state.player_state.player_queue, status))
    progress = sent[0].update_player_state.player_state.status.progress_ms
    assert 39_000 <= progress <= 42_000, progress


def test_an_unchanged_likes_answer_does_not_empty_the_hearts():
    from yandex_music import TracksList

    class Client:
        def __init__(self, answers):
            self.answers = answers

        async def users_likes_tracks(self, **_kwargs):
            return self.answers.pop(0)

    a = adapter()
    a._client = Client([
        TracksList.de_json({"uid": 1, "revision": 7, "tracks": [{"id": "111", "albumId": "222"}]}, None),
        TracksList.de_json({"uid": 1, "revision": 7}, None),
    ])

    import src.services.yandex as module

    original = module.LIKES_REFRESH
    module.LIKES_REFRESH = 0
    try:
        async def run_loop():
            # Two refreshes: the full list, then "nothing changed since 7".
            task = asyncio.ensure_future(a._likes_loop())
            while a._client.answers:
                await asyncio.sleep(0)
            await asyncio.sleep(0)
            task.cancel()

        asyncio.run(run_loop())
    finally:
        module.LIKES_REFRESH = original
    assert a._likes == {"111"}
    assert a._likes_revision == 7


class _RefusingYnison:
    """Ynison as it answered from a VPN's US exit: the first connect is a 503
    with "go away for an hour"."""

    async def connect(self):
        from yandex_music.exceptions import YnisonServerError

        raise YnisonServerError(
            message="Ynison service is temporary unavailable.",
            grpc_code=14, http_code=503, error_code="500140000", go_away_seconds=3600,
        )


def test_a_refused_remote_control_says_why_until_a_state_arrives(monkeypatch):
    from src.model import MusicError

    a = adapter()
    a._state = None
    a._status = "ready"
    a._ynison = _RefusingYnison()
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        a._ynison = None  # stop the loop after one refusal

    monkeypatch.setattr("src.services.yandex.asyncio.sleep", sleep)
    asyncio.run(a._run_ynison())

    assert slept == [3600.0]
    [service] = a.services()
    assert service.status == "error" and not service.can_play
    assert "VPN" in service.message and len(service.message) <= 200
    a._ynison = object()
    try:
        a._require_player()
    except MusicError as error:
        assert error.code == "unavailable" and "VPN" in str(error)
    else:
        raise AssertionError("a refused remote control must refuse a command")

    a._on_state(state())
    assert a.services()[0].status == "ready"


def test_refresh_at_startup_and_after_rejection(monkeypatch, tmp_path):
    import time

    from yandex_music.exceptions import UnauthorizedError

    from src.credentials import Credentials

    attempts, players, exchanges = [], [], []

    class Client:
        def __init__(self, token):
            self.token = token

        async def init(self):
            attempts.append(self.token)
            if self.token == "rejected":
                raise UnauthorizedError("Unauthorized")
            return self

        async def users_likes_tracks(self):
            if self.token == "runtime":
                raise UnauthorizedError("Unauthorized")
            return None

    class Ynison:
        def __init__(self, token, **kwargs):
            players.append(token)

        def on_state(self, callback):
            pass

        def on_error(self, callback):
            pass

        async def connect(self):
            await asyncio.Event().wait()

        async def disconnect(self):
            pass

    async def exchange(token):
        exchanges.append(token)
        return {"access_token": "new", "refresh_token": "rotated", "expires_in": 3600}

    monkeypatch.setattr("yandex_music.ClientAsync", Client)
    monkeypatch.setattr("yandex_music.ynison.YnisonClientAsync", Ynison)
    monkeypatch.setattr("src.services.yandex._exchange_refresh_token", exchange)

    async def run():
        for token, expiry, expected, expected_players in (
            ("old", -1, ["new"], ["new"]),
            ("rejected", 3600, ["rejected", "new"], ["new"]),
            ("runtime", 3600, ["runtime", "new"], ["runtime", "new"]),
        ):
            attempts.clear()
            players.clear()
            exchanges.clear()
            a = adapter()
            from dataclasses import replace

            a.ctx = replace(a.ctx, credentials=Credentials(tmp_path, use_keyring=False))
            a.ctx.credentials.set("yandex", {
                "access_token": token, "refresh_token": "original", "expires_at": time.time() + expiry,
            })
            try:
                await a.start()
                async with asyncio.timeout(2):
                    while players != expected_players:
                        await asyncio.sleep(0)
                assert a.services()[0].status == "ready"
                assert a._client.token == "new"
                assert attempts == expected and exchanges == ["original"]
                saved = a.ctx.credentials.get("yandex")
                assert saved["access_token"] == "new" and saved["refresh_token"] == "rotated"
                assert saved["expires_at"] > time.time() + 3500
            finally:
                await a.stop()

    asyncio.run(run())


def test_oauth_refresh_uses_the_device_flow_app_identity(monkeypatch):
    import pytest
    from yandex_music._client_async import device_auth

    from src.services.yandex import _exchange_refresh_token, _RefreshRejected

    class Response:
        status = 200

        async def json(self):
            if self.status == 400:
                return {"error": "invalid_grant"}
            return {"access_token": "new", "expires_in": 3600}

    class Request:
        async def __aenter__(self):
            return Response()

        async def __aexit__(self, *args):
            pass

    def request(method, url, *, data, timeout, allow_redirects):
        assert not allow_redirects
        assert method == "POST" and url == device_auth._OAUTH_BASE_URL + "/token"
        assert data == {
            "grant_type": "refresh_token", "refresh_token": "original",
            "client_id": device_auth._DEFAULT_CLIENT_ID, "client_secret": device_auth._DEFAULT_CLIENT_SECRET,
        }
        assert timeout.total > 0
        return Request()

    monkeypatch.setattr("aiohttp.request", request)
    assert asyncio.run(_exchange_refresh_token("original"))["access_token"] == "new"
    Response.status = 400
    with pytest.raises(_RefreshRejected):
        asyncio.run(_exchange_refresh_token("original"))


def test_play_activates_available_device_when_none_is_active(monkeypatch):
    from types import SimpleNamespace

    a = adapter()
    a._state.active_device_id_optional = ""
    sent = []

    a._state.devices.insert(0, ys.Device(info=ys.DeviceInfo(device_id="offline"), is_offline=True))
    a._state.devices.insert(0, ys.Device(
        info=ys.DeviceInfo(device_id="remote-only"),
        capabilities=ys.DeviceCapabilities(can_be_remote_controller=True),
    ))

    async def fake_send(req):
        sent.append(req)
        if req.update_active_device:
            updated = state()
            asyncio.get_running_loop().call_soon(a._on_state, updated)

    class FakeYnison:
        device_id = "astra"

    a._ynison = FakeYnison()
    monkeypatch.setattr(a, "_send", fake_send)

    async def fake_search(query, kind, limit):
        return [SimpleNamespace(ref="yandex:track:111:222")]

    async def fake_resolve(kind, ident):
        track = SimpleNamespace(id="111:222", title="Династия", artists=[], albums=[], duration_ms=180000, cover_uri=None)
        return [track], "111", "TRACK", ""

    monkeypatch.setattr(a, "search", fake_search)
    monkeypatch.setattr(a, "_resolve", fake_resolve)

    item = asyncio.run(a.play("", "Династия Медкид", "track", "now", "yandex"))
    assert item.title == "Династия"
    assert len(sent) == 2
    assert sent[0].update_active_device.device_id_optional == "dev1"
    assert sent[1].update_player_state is not None


def test_activation_retries_with_fresh_devices_after_ynison_rejects_the_first():
    from types import SimpleNamespace

    from yandex_music.exceptions import YnisonConnectionClosedError, YnisonServerError

    a = adapter()
    a._ynison = SimpleNamespace(device_id="astra")
    a._state.active_device_id_optional = None
    activated = []

    async def send(request):
        device_id = request.update_active_device.device_id_optional
        activated.append(device_id)
        fresh = state()
        if device_id == "dev1":
            fresh.active_device_id_optional = None
            fresh.devices.append(ys.Device(info=ys.DeviceInfo(device_id="dev2")))
            a._on_error(YnisonServerError("Can't update active device. Device not found."))
            a._on_error(YnisonConnectionClosedError("closed"))
        else:
            fresh.devices.append(ys.Device(info=ys.DeviceInfo(device_id="dev2")))
            fresh.active_device_id_optional = "dev2"
        asyncio.get_running_loop().call_soon(a._on_state, fresh)

    a._send = send

    assert asyncio.run(a._player_for_play()) is a._state.player_state
    assert activated == ["dev1", "dev2"]


def test_activation_without_confirmation_does_not_search_or_send_a_queue(monkeypatch):
    from types import SimpleNamespace

    import pytest

    from src.model import MusicError

    a = adapter()
    a._ynison = SimpleNamespace(device_id="astra")
    a._state.active_device_id_optional = None
    sent = []

    async def send(request):
        sent.append(request)

    monkeypatch.setattr(a, "_send", send)
    monkeypatch.setattr("src.services.yandex.ACTIVATION_TIMEOUT", 0.01)

    with pytest.raises(MusicError) as exc:
        asyncio.run(a.play("", "Династия", "track", "now", ""))
    assert exc.value.code == "no_active_device"
    assert len(sent) == 1
    assert sent[0].update_active_device.device_id_optional == "dev1"
