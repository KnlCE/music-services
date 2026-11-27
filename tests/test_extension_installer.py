from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from src import extension_installer as ei


def test_extract_exe_from_quoted_command():
    cmd = '"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --single-argument %1'
    assert ei._extract_exe_from_command(cmd) == Path(
        'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'
    )


def test_find_browser_prefers_default_over_running_and_candidates():
    with (
        patch.object(ei, '_default_chromium_browser', return_value='C:/Edge/msedge.exe'),
        patch.object(ei, '_running_chromium_browser', return_value='C:/Chrome/chrome.exe'),
    ):
        assert ei._find_browser() == 'C:/Edge/msedge.exe'


def test_find_browser_falls_back_to_running_browser():
    with (
        patch.object(ei, '_default_chromium_browser', return_value=None),
        patch.object(ei, '_running_chromium_browser', return_value='C:/Yandex/browser.exe'),
    ):
        assert ei._find_browser() == 'C:/Yandex/browser.exe'


def test_install_extension_opens_extensions_without_profile_directory(tmp_path: Path):
    target = tmp_path / 'extension'
    with (
        patch.object(ei, '_target_dir', return_value=target),
        patch.object(ei, '_copy_to_clipboard') as mock_copy,
        patch.object(ei, '_find_browser', return_value='C:/Chrome/chrome.exe'),
        patch.object(ei.sys, 'platform', 'win32'),
        patch.object(ei.subprocess, 'Popen') as mock_popen,
    ):
        result = ei.install_extension()

    assert result == target
    assert (target / 'manifest.json').is_file()
    mock_copy.assert_called_once_with(str(target))
    mock_popen.assert_called_once_with(['C:/Chrome/chrome.exe', 'chrome://extensions'])
