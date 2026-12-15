from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from src import extension_installer as ei


def test_background_generated_evaluators_compile_cleanly():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = """
const fs = require('fs');
const src = fs.readFileSync('browser-extension/background.js', 'utf8');
const start = src.indexOf('function buildFindMainPlayExpr');
const end = src.indexOf('async function waitForContentElement');
const fnBlock = src.slice(start, end);
const services = ['vk', 'yandex', 'ytmusic', 'spotify', 'soundcloud'];
const actions = ['open', 'wave', 'liked', 'playlist', 'search'];
for (const svc of services) {
  for (const act of actions) {
    const expr = eval('(function(){ ' + fnBlock + '; return buildActionPlayExpr(' + JSON.stringify(svc) + ', ' + JSON.stringify(act) + '); })()');
    new Function('return (' + expr + ')()');
  }
}
new Function('return (' + eval('(function(){ ' + fnBlock + '; return buildFindMainPlayExpr(false); })()') + ')()');
new Function('return (' + eval('(function(){ ' + fnBlock + '; return buildFindMainPlayExpr(true); })()') + ')()');
"""
    res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize(
    "host",
    ["music.youtube.com", "vk.com", "music.yandex.ru", "open.spotify.com", "soundcloud.com", "www.youtube.com"],
)
def test_content_script_reports_the_playing_track(host: str):
    # The tab's own state is what makes a browser session name its track; when
    # the content script cannot answer, the bridge sends the tab's bare title.
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = """
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync('browser-extension/content.js', 'utf8');
const none = () => null;
const g = {
  location: { hostname: process.argv[1], pathname: '/audio' },
  document: { querySelector: none, querySelectorAll: () => [], addEventListener() {}, removeEventListener() {} },
  navigator: { mediaSession: { playbackState: 'playing', metadata: {
    title: 'Династия', artist: 'MADK1D', album: '', artwork: [{ src: 'https://example.com/cover.jpg' }],
  } } },
  setInterval: () => 0, clearInterval() {}, setTimeout: () => 0,
};
g.window = g;
let listener = null;
g.chrome = { runtime: {
  sendMessage: () => Promise.resolve(),
  onMessage: { addListener: (f) => { listener = f; }, removeListener() {} },
} };
new Function(...Object.keys(g), src)(...Object.values(g));
let reply = null;
listener({ type: 'REQUEST_STATE' }, {}, (r) => { reply = r; });
assert.equal(reply.stateData.title, 'Династия');
assert.equal(reply.stateData.artist, 'MADK1D');
assert.equal(reply.stateData.cover, 'https://example.com/cover.jpg');
assert.equal(reply.stateData.state, 0);
"""
    res = subprocess.run([node, "-e", script, host], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_youtube_home_page_is_no_player_but_a_video_page_is():
    # The home page plays silent previews; only a video's page is a player.
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    script = """
const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync('browser-extension/content.js', 'utf8');
function state(pathname, search) {
  const g = {
    location: { hostname: 'www.youtube.com', pathname, search },
    document: { querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, removeEventListener() {} },
    navigator: { mediaSession: { playbackState: 'none', metadata: null } },
    setInterval: () => 0, clearInterval() {}, setTimeout: () => 0,
  };
  g.window = g;
  let listener = null;
  g.chrome = { runtime: {
    sendMessage: () => Promise.resolve(),
    onMessage: { addListener: (f) => { listener = f; }, removeListener() {} },
  } };
  new Function(...Object.keys(g), src)(...Object.values(g));
  let reply = null;
  listener({ type: 'REQUEST_STATE' }, {}, (r) => { reply = r; });
  return reply.stateData;
}
assert.equal(state('/', ''), null);
assert.equal(state('/watch', '?v=abc123').cover, 'https://i.ytimg.com/vi/abc123/hqdefault.jpg');
"""
    res = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr


def test_install_extension_opens_local_install_page_in_default_browser(tmp_path: Path):
    target = tmp_path / 'extension'
    with (
        patch.object(ei, '_target_dir', return_value=target),
        patch.object(ei, '_copy_to_clipboard') as mock_copy,
        patch.object(ei.webbrowser, 'open') as mock_open,
    ):
        result = ei.install_extension()

    install_page = tmp_path / 'install.html'
    assert result == target
    assert (target / 'manifest.json').is_file()
    assert install_page.is_file()
    assert str(target) in install_page.read_text(encoding='utf-8')
    mock_copy.assert_called_once_with(str(target))
    mock_open.assert_called_once_with(install_page.as_uri())
