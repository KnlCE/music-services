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
