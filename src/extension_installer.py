from __future__ import annotations

import html
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path


def _source_dir() -> Path:
    return Path(__file__).resolve().parent.parent / 'browser-extension'


def _target_dir() -> Path:
    base = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local' / 'share'))
    return base / 'AstraMusicBridge' / 'extension'


def _copy_to_clipboard(text: str) -> None:
    if sys.platform == 'win32':
        subprocess.run(['clip'], input=text.encode('utf-16-le'), check=False)


def _write_install_page(target: Path) -> Path:
    page = target.parent / 'install.html'
    escaped_path = html.escape(str(target))
    js_path = str(target).replace('\\', '\\\\').replace("'", "\\'")
    content = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Установка Astra Music Bridge</title>
  <style>
    :root {{
      --bg: #111213;
      --surface: #181a1c;
      --surface-elevated: #202326;
      --border: rgba(255, 255, 255, 0.09);
      --border-strong: rgba(255, 255, 255, 0.16);
      --text: #eef1f3;
      --text-muted: #9aa3ab;
      --accent: #a6d6c7;
      --accent-soft: rgba(166, 214, 199, 0.12);
      --accent-border: rgba(166, 214, 199, 0.34);
      --on-accent: #102c26;
      --radius-lg: 18px;
      --radius-md: 12px;
      --radius-sm: 8px;
      --font-sans: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, sans-serif;
      --font-mono: "Cascadia Code", "JetBrains Mono", Consolas, ui-monospace, monospace;
    }}

    * {{ box-sizing: border-box; }}

    body {{
      margin: 0;
      min-height: 100dvh;
      display: grid;
      place-items: center;
      padding: 28px 20px;
      background:
        radial-gradient(900px 420px at 50% -120px, rgba(166, 214, 199, 0.08), transparent 70%),
        var(--bg);
      color: var(--text);
      font-family: var(--font-sans);
      -webkit-font-smoothing: antialiased;
    }}

    .shell {{
      width: 100%;
      max-width: 640px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      padding: 32px;
      box-shadow: 0 24px 64px rgba(0, 0, 0, 0.45);
    }}

    .header {{
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 24px;
    }}

    .brand {{
      display: flex;
      align-items: center;
      gap: 14px;
      min-width: 0;
    }}

    .brand-icon {{
      flex: 0 0 44px;
      width: 44px;
      height: 44px;
      border-radius: 12px;
      background: var(--accent-soft);
      border: 1px solid var(--accent-border);
      display: grid;
      place-items: center;
      color: var(--accent);
    }}

    h1 {{
      margin: 0;
      font-size: 21px;
      font-weight: 650;
      letter-spacing: -0.02em;
      line-height: 1.25;
      text-wrap: balance;
    }}

    .subtitle {{
      margin: 4px 0 0;
      font-size: 13.5px;
      color: var(--text-muted);
    }}

    .badge {{
      flex: 0 0 auto;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 10px;
      border-radius: 999px;
      background: var(--accent-soft);
      border: 1px solid var(--accent-border);
      color: var(--accent);
      font-size: 12px;
      font-weight: 600;
      white-space: nowrap;
    }}

    .badge-dot {{
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: var(--accent);
    }}

    .path-box {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 14px;
      border-radius: var(--radius-md);
      background: var(--surface-elevated);
      border: 1px solid var(--border);
      margin-bottom: 24px;
    }}

    .path-meta {{
      min-width: 0;
      flex: 1 1 auto;
    }}

    .path-label {{
      font-size: 11.5px;
      color: var(--text-muted);
      margin-bottom: 4px;
    }}

    .path-value {{
      font-family: var(--font-mono);
      font-size: 12.5px;
      color: var(--accent);
      overflow-wrap: anywhere;
      user-select: all;
    }}

    .steps {{
      list-style: none;
      margin: 0 0 26px;
      padding: 0;
      display: grid;
      gap: 12px;
    }}

    .step {{
      display: grid;
      grid-template-columns: 28px minmax(0, 1fr);
      gap: 14px;
      align-items: start;
      padding: 14px 16px;
      border-radius: var(--radius-md);
      background: rgba(255, 255, 255, 0.02);
      border: 1px solid var(--border);
    }}

    .step-num {{
      width: 28px;
      height: 28px;
      border-radius: 8px;
      background: var(--surface-elevated);
      border: 1px solid var(--border-strong);
      color: var(--text);
      font-size: 13px;
      font-weight: 650;
      display: grid;
      place-items: center;
    }}

    .step-text {{
      font-size: 14px;
      line-height: 1.55;
      color: #d6dce0;
      padding-top: 2px;
    }}

    .step-text strong {{
      color: var(--text);
      font-weight: 600;
    }}

    code.inline {{
      padding: 2px 7px;
      border-radius: 6px;
      background: var(--surface-elevated);
      border: 1px solid var(--border);
      color: var(--accent);
      font-family: var(--font-mono);
      font-size: 12.5px;
    }}

    kbd {{
      display: inline-block;
      padding: 1px 6px;
      border-radius: 5px;
      background: var(--surface-elevated);
      border: 1px solid var(--border-strong);
      border-bottom-width: 2px;
      font-family: var(--font-mono);
      font-size: 12px;
      color: var(--text);
    }}

    .actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
    }}

    button {{
      appearance: none;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      min-height: 42px;
      padding: 0 16px;
      border-radius: 10px;
      border: 1px solid var(--border-strong);
      background: var(--surface-elevated);
      color: var(--text);
      font: 600 14px/1 var(--font-sans);
      cursor: pointer;
      transition: background-color 140ms ease, border-color 140ms ease, transform 90ms ease;
    }}

    button:hover {{
      border-color: var(--accent-border);
      background: #272b2f;
    }}

    button:active {{
      transform: translateY(1px);
    }}

    button:focus-visible {{
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }}

    button.primary {{
      background: var(--accent);
      border-color: var(--accent);
      color: var(--on-accent);
    }}

    button.primary:hover {{
      background: #b7e0d3;
      border-color: #b7e0d3;
    }}

    button.icon-btn {{
      flex: 0 0 auto;
      min-height: 34px;
      padding: 0 12px;
      font-size: 12.5px;
    }}

    .footer {{
      margin-top: 18px;
      padding-top: 16px;
      border-top: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      font-size: 12.5px;
      color: var(--text-muted);
    }}

    .status {{
      color: var(--accent);
      font-weight: 500;
      min-height: 18px;
    }}

    @media (max-width: 560px) {{
      .shell {{ padding: 22px; }}
      .header {{ flex-direction: column; }}
      .path-box {{ flex-direction: column; align-items: stretch; }}
      .actions button {{ flex: 1 1 100%; }}
      .footer {{ flex-direction: column; align-items: flex-start; }}
    }}

    @media (prefers-reduced-motion: reduce) {{
      button {{ transition: none; }}
      button:active {{ transform: none; }}
    }}
  </style>
</head>
<body>
  <main class="shell">
    <header class="header">
      <div class="brand">
        <div class="brand-icon" aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M9 18V5l12-2v13"/>
            <circle cx="6" cy="18" r="3"/>
            <circle cx="18" cy="16" r="3"/>
          </svg>
        </div>
        <div>
          <h1>Astra Music Bridge</h1>
          <p class="subtitle">Установка расширения для управления музыкой в браузере</p>
        </div>
      </div>
      <span class="badge"><span class="badge-dot"></span>Порт 6420</span>
    </header>

    <section class="path-box" aria-label="Путь к папке расширения">
      <div class="path-meta">
        <div class="path-label">Папка расширения (уже в буфере обмена)</div>
        <div class="path-value">{escaped_path}</div>
      </div>
      <button type="button" class="icon-btn" id="copy-path-inline" onclick="copyText('{js_path}', this, 'Путь к папке скопирован')">
        Копировать
      </button>
    </section>

    <ol class="steps">
      <li class="step">
        <span class="step-num">1</span>
        <div class="step-text">
          Нажми кнопку ниже, чтобы скопировать <code class="inline">chrome://extensions</code>, вставь адрес в строку браузера и нажми <kbd>Enter</kbd>.
        </div>
      </li>
      <li class="step">
        <span class="step-num">2</span>
        <div class="step-text">
          В правом верхнем углу включи <strong>Режим разработчика</strong> и нажми <strong>Загрузить распакованное расширение</strong>.
        </div>
      </li>
      <li class="step">
        <span class="step-num">3</span>
        <div class="step-text">
          В окне выбора папки нажми <kbd>Ctrl</kbd> + <kbd>V</kbd> и подтверди — расширение подключится к Astra автоматически.
        </div>
      </li>
    </ol>

    <div class="actions">
      <button type="button" class="primary" onclick="copyText('chrome://extensions', this, 'Адрес chrome://extensions скопирован')">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="9" y="9" width="13" height="13" rx="2"/>
          <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
        </svg>
        Скопировать chrome://extensions
      </button>
      <button type="button" onclick="copyText('{js_path}', this, 'Путь к папке скопирован')">
        Скопировать путь к папке
      </button>
    </div>

    <footer class="footer">
      <span>VK Музыка, Яндекс Музыка, YouTube Music, Spotify, SoundCloud</span>
      <span class="status" id="status" role="status" aria-live="polite"></span>
    </footer>
  </main>
  <script>
    let statusTimer = null;
    function copyText(text, button, message) {{
      navigator.clipboard.writeText(text).then(() => {{
        const status = document.getElementById('status');
        status.textContent = message;
        clearTimeout(statusTimer);
        statusTimer = setTimeout(() => {{ status.textContent = ''; }}, 3000);
        if (button) {{
          const original = button.dataset.original || button.textContent.trim();
          button.dataset.original = original;
          button.textContent = 'Скопировано ✓';
          clearTimeout(button._timer);
          button._timer = setTimeout(() => {{ button.textContent = original; }}, 1800);
        }}
      }});
    }}
  </script>
</body>
</html>
"""
    page.write_text(content, encoding='utf-8')
    return page


def sync_extension_files(target: Path) -> None:
    source = _source_dir()
    # The extension has folders (_locales, icons): Chrome refuses one whose
    # manifest names a default locale it cannot find.
    shutil.copytree(source, target, dirs_exist_ok=True)


def install_extension() -> Path:
    target = _target_dir()
    sync_extension_files(target)
    _copy_to_clipboard(str(target))
    install_page = _write_install_page(target)
    webbrowser.open(install_page.as_uri())
    return target
