"""Spotify's Web API, against recorded answers."""

import asyncio
import time

import httpx
import pytest

from src.model import MusicError
from src.services.base import Context
from src.services.spotify import SpotifyAdapter

PLAYER = {
    "device": {"id": "d1", "name": "Web Player (Chrome)", "type": "Computer", "volume_percent": 60,
               "supports_volume": True, "is_active": True},
    "shuffle_state": False,
    "repeat_state": "context",
    "progress_ms": 61000,
    "is_playing": True,
    "item": {
        "uri": "spotify:track:t1",
        "name": "Song",
        "duration_ms": 200000,
        "artists": [{"name": "A"}, {"name": "B"}],
        "album": {"name": "Record", "images": [{"url": "https://i.scdn.co/image/x"}]},
        "external_urls": {"spotify": "https://open.spotify.com/track/t1"},
    },
}


class FakeSpotify:
    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path.removeprefix("/v1"))
        self.calls.append((request.method, key[1], dict(request.url.params)))
        answer = self.routes.get(key)
        if answer is None:
            return httpx.Response(204)
        return answer() if callable(answer) else answer


def adapter_with(fake: FakeSpotify) -> SpotifyAdapter:
    ctx = Context(credentials=None, settings=lambda: {"spotify_client_id": "cid"}, changed=lambda: None,
                  open_url=lambda _u: None)
    adapter = SpotifyAdapter(ctx)
    adapter._http = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    adapter._tokens = {"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 3600}
    return adapter


def run(coro):
    return asyncio.run(coro)


def test_the_web_player_is_a_browser_session_on_this_computer():
    adapter = adapter_with(FakeSpotify())
    adapter._player = PLAYER
    adapter._liked["spotify:track:t1"] = True
    [session] = adapter.sessions()
    assert session.this_device and session.shared_app_hints and not session.exclusive_app_hints
    assert (session.title, session.artist, session.album) == ("Song", "A, B", "Record")
    assert session.liked is True and session.repeat == "context" and session.volume == 60
    assert session.track_ref == "spotify:track:t1"


def test_like_saves_to_the_library():
    fake = FakeSpotify()
    adapter = adapter_with(fake)
    adapter._player = PLAYER
    run(adapter.control("spotify", "like", ""))
    assert fake.calls == [("PUT", "/me/library", {"uris": "spotify:track:t1"})]
    assert adapter._liked["spotify:track:t1"] is True


def test_premium_and_no_device_are_refusals_astra_can_say():
    fake = FakeSpotify({
        ("PUT", "/me/player/pause"): httpx.Response(403, json={"error": {"status": 403, "reason": "PREMIUM_REQUIRED"}}),
        ("POST", "/me/player/next"): httpx.Response(404, json={"error": {"status": 404, "reason": "NO_ACTIVE_DEVICE"}}),
    })
    adapter = adapter_with(fake)
    with pytest.raises(MusicError) as premium:
        run(adapter.control("spotify", "pause", ""))
    assert premium.value.code == "premium_required"
    with pytest.raises(MusicError) as device:
        run(adapter.control("spotify", "next", ""))
    assert device.value.code == "no_active_device"


def test_a_player_restriction_is_not_a_lost_sign_in():
    fake = FakeSpotify({
        ("PUT", "/me/player/pause"): httpx.Response(
            403, json={"error": {"status": 403, "message": "Player command failed: Restriction violated", "reason": "UNKNOWN"}}
        ),
        ("POST", "/me/player/next"): httpx.Response(
            403, json={"error": {"status": 403, "message": "Insufficient client scope"}}
        ),
    })
    adapter = adapter_with(fake)
    with pytest.raises(MusicError) as restricted:
        run(adapter.control("spotify", "pause", ""))
    assert restricted.value.code == "not_supported"
    with pytest.raises(MusicError) as scope:
        run(adapter.control("spotify", "next", ""))
    assert scope.value.code == "auth"


def test_a_failed_token_renewal_is_a_refusal_not_a_crash():
    fake = FakeSpotify()

    def handler(request):
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(503)
        return fake(request)

    adapter = adapter_with(fake)
    adapter._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter._tokens["expires_at"] = 0
    with pytest.raises(MusicError) as renewal:
        run(adapter.search("x", "track", 5))
    assert renewal.value.code == "unavailable"


def test_rate_limiting_holds_further_calls_for_retry_after():
    fake = FakeSpotify({("GET", "/search"): httpx.Response(429, headers={"Retry-After": "7"})})
    adapter = adapter_with(fake)
    with pytest.raises(MusicError) as first:
        run(adapter.search("x", "track", 5))
    assert first.value.code == "rate_limited" and first.value.retry_after == 7
    calls = len(fake.calls)
    with pytest.raises(MusicError):
        run(adapter.search("x", "track", 5))
    assert len(fake.calls) == calls  # held locally, Spotify not asked again


def test_search_asks_for_at_most_ten_and_maps_every_kind():
    fake = FakeSpotify({("GET", "/search"): httpx.Response(200, json={
        "tracks": {"items": [PLAYER["item"]]},
        "albums": {"items": [{"uri": "spotify:album:al", "name": "Record", "artists": [{"name": "A"}]}]},
        "artists": {"items": [{"uri": "spotify:artist:ar", "name": "A"}]},
        "playlists": {"items": [None, {"uri": "spotify:playlist:p", "name": "Mix", "owner": {"display_name": "me"}}]},
    })})
    adapter = adapter_with(fake)
    items = run(adapter.search("song", "", 20))
    assert [i.kind for i in items] == ["track", "album", "artist", "playlist"]
    assert fake.calls[0][2]["limit"] == "10"


def test_playing_an_album_uses_its_context_on_the_active_device():
    fake = FakeSpotify()
    adapter = adapter_with(fake)
    adapter._player = PLAYER
    item = run(adapter.play("spotify:album:al", "", "", "now", ""))
    assert item.kind == "album"
    assert ("PUT", "/me/player/play", {}) in fake.calls
