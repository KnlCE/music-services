from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from src import extension_installer as ei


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
