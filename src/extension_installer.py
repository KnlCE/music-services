from __future__ import annotations

import html
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

EXTENSION_FILES: dict[str, str] = {'background.js': 'const PORT = 6420;\nconst WS_URL = `ws://127.0.0.1:${PORT}`;\nconst KEEPALIVE_ALARM = "astra-music-keepalive";\n\nconst FIELDS = [\n  "id",\n  "name",\n  "title",\n  "artist",\n  "album",\n  "cover",\n  "state",\n  "positionSeconds",\n  "durationSeconds",\n  "volume",\n  "rating",\n  "repeat",\n  "shuffle",\n  "ratingSystem",\n  "availableRepeat",\n  "canSetState",\n  "canSkipPrevious",\n  "canSkipNext",\n  "canSetPosition",\n  "canSetVolume",\n  "canSetRating",\n  "canSetRepeat",\n  "canSetShuffle",\n  "createdAt",\n  "updatedAt",\n  "activeAt",\n  "isWebBrowser",\n  "platform",\n];\n\nlet socket = null;\nlet connected = false;\nlet reconnectTimer = null;\nconst players = new Map();\n\nfunction encodeField(value) {\n  if (value === undefined || value === null) return "";\n  const str = String(value);\n  if (str === "") return "\\u0001";\n  return str.replace(/\\\\/g, "\\\\\\\\").replace(/;/g, "\\\\;").replace(/\\n/g, "\\\\n");\n}\n\nfunction encodePlayer(player) {\n  return FIELDS.map((key) => encodeField(player[key])).join(";");\n}\n\nfunction sendFrame(text) {\n  if (socket && socket.readyState === WebSocket.OPEN) {\n    socket.send(text);\n  }\n}\n\nfunction pushAllPlayers() {\n  for (const player of players.values()) {\n    sendFrame(`0 ${encodePlayer(player)}`);\n  }\n}\n\nfunction scheduleReconnect() {\n  if (reconnectTimer) return;\n  reconnectTimer = setTimeout(() => {\n    reconnectTimer = null;\n    connect();\n  }, 2000);\n}\n\nfunction connect() {\n  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {\n    return;\n  }\n  try {\n    socket = new WebSocket(WS_URL);\n  } catch {\n    connected = false;\n    scheduleReconnect();\n    return;\n  }\n\n  socket.onopen = () => {\n    connected = true;\n    pushAllPlayers();\n  };\n\n  socket.onclose = () => {\n    connected = false;\n    socket = null;\n    scheduleReconnect();\n  };\n\n  socket.onerror = () => {\n    connected = false;\n  };\n\n  socket.onmessage = (event) => {\n    handleServerMessage(String(event.data || ""));\n  };\n}\n\nfunction handleServerMessage(raw) {\n  if (!raw || raw.startsWith("ADAPTER_VERSION")) return;\n\n  if (raw.startsWith("OPEN_URL ")) {\n    const url = raw.slice("OPEN_URL ".length).trim();\n    if (url) {\n      chrome.tabs.create({ url, active: true });\n    }\n    return;\n  }\n\n  const parts = raw.split(" ");\n  if (parts.length < 3) return;\n  const [playerId, eventId, command, ...rest] = parts;\n  const tabId = Number(playerId);\n  const arg = rest.join(" ");\n\n  if (!Number.isFinite(tabId) || !players.has(tabId)) {\n    sendFrame(`3 ${eventId} 2`);\n    return;\n  }\n\n  chrome.tabs.sendMessage(tabId, { type: "COMMAND", command, arg }, (response) => {\n    if (chrome.runtime.lastError || !response || !response.ok) {\n      sendFrame(`3 ${eventId} 2`);\n      return;\n    }\n    sendFrame(`3 ${eventId} 0`);\n  });\n}\n\nchrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {\n  if (msg.type === "GET_STATUS") {\n    sendResponse({\n      connected,\n      players: Array.from(players.values()).map((p) => ({\n        id: p.id,\n        name: p.name,\n        title: p.title,\n        artist: p.artist,\n        state: p.state,\n      })),\n    });\n    return true;\n  }\n\n  if (msg.type === "RECONNECT") {\n    if (socket) {\n      try {\n        socket.close();\n      } catch {}\n      socket = null;\n    }\n    connect();\n    sendResponse({ ok: true });\n    return true;\n  }\n\n  if (msg.type === "PLAYER_STATE" && sender.tab && sender.tab.id != null) {\n    const tabId = sender.tab.id;\n    const isNew = !players.has(tabId);\n    const now = Date.now();\n    const prev = players.get(tabId);\n    const player = {\n      id: String(tabId),\n      name: msg.site,\n      title: msg.title || "",\n      artist: msg.artist || "",\n      album: msg.album || "",\n      cover: msg.cover || "",\n      state: msg.state ?? 2,\n      positionSeconds: msg.position ?? 0,\n      durationSeconds: msg.duration ?? 0,\n      volume: msg.volume ?? 100,\n      rating: msg.rating ?? 0,\n      repeat: 0,\n      shuffle: 0,\n      ratingSystem: 1,\n      availableRepeat: 0,\n      canSetState: 1,\n      canSkipPrevious: 1,\n      canSkipNext: 1,\n      canSetPosition: 1,\n      canSetVolume: 1,\n      canSetRating: 0,\n      canSetRepeat: 0,\n      canSetShuffle: 0,\n      createdAt: prev ? prev.createdAt : now,\n      updatedAt: now,\n      activeAt: msg.state === 0 ? now : (prev ? prev.activeAt : now),\n      isWebBrowser: 1,\n      platform: 1,\n    };\n    players.set(tabId, player);\n    sendFrame(`${isNew ? "0" : "1"} ${encodePlayer(player)}`);\n  }\n});\n\nchrome.tabs.onRemoved.addListener((tabId) => {\n  if (players.delete(tabId)) {\n    sendFrame(`2 ${tabId}`);\n  }\n});\n\nchrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.4 });\nchrome.alarms.onAlarm.addListener((alarm) => {\n  if (alarm.name === KEEPALIVE_ALARM) {\n    connect();\n  }\n});\n\nchrome.runtime.onInstalled.addListener(() => connect());\nchrome.runtime.onStartup.addListener(() => connect());\nconnect();\n', 'content.js': 'function detectSite() {\n  const host = location.hostname.toLowerCase();\n  if (host === "vk.com" || host === "vk.ru" || host.endsWith(".vk.com") || host.endsWith(".vk.ru")) {\n    return "VK";\n  }\n  if (host === "music.yandex.ru") return "Yandex Music";\n  if (host === "music.youtube.com") return "YouTube Music";\n  if (host === "open.spotify.com") return "Spotify";\n  if (host === "soundcloud.com") return "SoundCloud";\n  return null;\n}\n\nconst SITE = detectSite();\n\nif (SITE) {\n  function findAudio() {\n    const media = Array.from(document.querySelectorAll("audio, video"));\n    return media.find((el) => !el.paused) || media[0] || null;\n  }\n\n  function clickFirst(selectors) {\n    for (const sel of selectors) {\n      const el = document.querySelector(sel);\n      if (el) {\n        el.click();\n        return true;\n      }\n    }\n    return false;\n  }\n\n  function readState() {\n    const meta = navigator.mediaSession && navigator.mediaSession.metadata;\n    const audio = findAudio();\n\n    let title = (meta && meta.title) || "";\n    let artist = (meta && meta.artist) || "";\n    let album = (meta && meta.album) || "";\n    let cover = (meta && meta.artwork && meta.artwork[0] && meta.artwork[0].src) || "";\n\n    if (!title && SITE === "VK") {\n      const t = document.querySelector(".audio_page_player_title_song, .top_audio_player_title");\n      if (t) title = t.textContent.trim();\n    }\n    if (!artist && SITE === "VK") {\n      const a = document.querySelector(".audio_page_player_title_performer");\n      if (a) artist = a.textContent.trim();\n    }\n\n    let state = 2;\n    if (navigator.mediaSession && navigator.mediaSession.playbackState === "playing") {\n      state = 0;\n    } else if (navigator.mediaSession && navigator.mediaSession.playbackState === "paused") {\n      state = 1;\n    } else if (audio) {\n      state = audio.paused ? 1 : 0;\n    } else if (title) {\n      state = 1;\n    }\n\n    const position = audio && Number.isFinite(audio.currentTime) ? Math.floor(audio.currentTime) : 0;\n    const duration = audio && Number.isFinite(audio.duration) ? Math.floor(audio.duration) : 0;\n    const volume = audio ? Math.round((audio.muted ? 0 : audio.volume) * 100) : 100;\n\n    return {\n      type: "PLAYER_STATE",\n      site: SITE,\n      title,\n      artist,\n      album,\n      cover,\n      state,\n      position,\n      duration,\n      volume,\n    };\n  }\n\n  function executeCommand(command, arg) {\n    const audio = findAudio();\n\n    if (command === "TRY_SET_STATE") {\n      const wantPlay = arg === "0" || arg === "PLAYING";\n      if (SITE === "VK") {\n        const vkBtn = document.querySelector(".audio_page_player_play, .top_audio_player_play");\n        if (vkBtn) {\n          const isPlaying = vkBtn.classList.contains("audio_playing") ||\n            (navigator.mediaSession && navigator.mediaSession.playbackState === "playing");\n          if (wantPlay !== isPlaying) vkBtn.click();\n          return true;\n        }\n      }\n      if (audio) {\n        if (wantPlay) audio.play().catch(() => {});\n        else audio.pause();\n        return true;\n      }\n      return clickFirst([\n        \'button[aria-label*="Play"]\',\n        \'button[aria-label*="Pause"]\',\n        \'button[aria-label*="Воспроизвести"]\',\n        \'button[aria-label*="Пауза"]\',\n      ]);\n    }\n\n    if (command === "TRY_SKIP_NEXT") {\n      return clickFirst([\n        ".audio_page_player_next",\n        ".top_audio_player_next",\n        ".next-button",\n        \'button[data-testid="control-button-skip-forward"]\',\n        \'button[aria-label*="Next"]\',\n        \'button[aria-label*="Следующ"]\',\n      ]);\n    }\n\n    if (command === "TRY_SKIP_PREVIOUS") {\n      return clickFirst([\n        ".audio_page_player_prev",\n        ".top_audio_player_prev",\n        ".previous-button",\n        \'button[data-testid="control-button-skip-back"]\',\n        \'button[aria-label*="Previous"]\',\n        \'button[aria-label*="Предыдущ"]\',\n      ]);\n    }\n\n    if (command === "TRY_SET_POSITION" && audio) {\n      const sec = Number(arg);\n      if (Number.isFinite(sec)) {\n        audio.currentTime = sec;\n        return true;\n      }\n    }\n\n    if (command === "TRY_SET_VOLUME" && audio) {\n      const vol = Number(arg);\n      if (Number.isFinite(vol)) {\n        audio.volume = Math.max(0, Math.min(1, vol / 100));\n        return true;\n      }\n    }\n\n    return false;\n  }\n\n  let lastPayload = "";\n  function report() {\n    const data = readState();\n    if (!data.title && data.state === 2) return;\n    const key = JSON.stringify([data.title, data.artist, data.state, data.position, data.duration, data.volume]);\n    if (key === lastPayload) return;\n    lastPayload = key;\n    chrome.runtime.sendMessage(data).catch(() => {});\n  }\n\n  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {\n    if (msg.type === "COMMAND") {\n      const ok = executeCommand(msg.command, msg.arg);\n      setTimeout(report, 250);\n      sendResponse({ ok });\n      return true;\n    }\n  });\n\n  setInterval(report, 1000);\n  report();\n}\n', 'manifest.json': '{\n  "manifest_version": 3,\n  "name": "Astra Music Bridge",\n  "version": "0.1.0",\n  "description": "Connects browser music tabs (VK Music, Yandex Music, YouTube Music, Spotify, SoundCloud) to Astra.",\n  "permissions": [\n    "tabs",\n    "alarms"\n  ],\n  "host_permissions": [\n    "https://vk.com/*",\n    "https://vk.ru/*",\n    "https://music.yandex.ru/*",\n    "https://music.youtube.com/*",\n    "https://open.spotify.com/*",\n    "https://soundcloud.com/*"\n  ],\n  "background": {\n    "service_worker": "background.js"\n  },\n  "content_scripts": [\n    {\n      "matches": [\n        "https://vk.com/*",\n        "https://vk.ru/*",\n        "https://music.yandex.ru/*",\n        "https://music.youtube.com/*",\n        "https://open.spotify.com/*",\n        "https://soundcloud.com/*"\n      ],\n      "js": [\n        "content.js"\n      ],\n      "run_at": "document_idle"\n    }\n  ],\n  "action": {\n    "default_title": "Astra Music Bridge",\n    "default_popup": "popup.html"\n  }\n}\n', 'popup.html': '<!doctype html>\n<html lang="ru">\n<head>\n  <meta charset="utf-8" />\n  <title>Astra Music Bridge</title>\n  <style>\n    body {\n      margin: 0;\n      padding: 14px;\n      width: 280px;\n      background: #141417;\n      color: #f2f2f5;\n      font: 13px/1.4 system-ui, -apple-system, sans-serif;\n    }\n    h1 {\n      margin: 0 0 8px;\n      font-size: 15px;\n    }\n    .status {\n      display: inline-block;\n      padding: 3px 8px;\n      border-radius: 999px;\n      font-size: 12px;\n      font-weight: 600;\n      margin-bottom: 10px;\n    }\n    .ok { background: #1e3a2c; color: #7ee2b8; }\n    .off { background: #3a2424; color: #f59b9b; }\n    .list {\n      display: flex;\n      flex-direction: column;\n      gap: 6px;\n      margin: 8px 0 12px;\n    }\n    .item {\n      padding: 8px;\n      border-radius: 8px;\n      background: #1f1f24;\n    }\n    .site { font-weight: 600; }\n    .track { color: #a7a7b3; font-size: 12px; }\n    button {\n      width: 100%;\n      padding: 8px;\n      border: 1px solid #353540;\n      border-radius: 8px;\n      background: #23232a;\n      color: #f2f2f5;\n      cursor: pointer;\n      font: inherit;\n    }\n    button:hover { background: #2c2c35; }\n  </style>\n</head>\n<body>\n  <h1>Astra Music Bridge</h1>\n  <div id="status" class="status off">Подключение…</div>\n  <div id="list" class="list"></div>\n  <button id="reconnect" type="button">Переподключить</button>\n  <script src="popup.js"></script>\n</body>\n</html>\n', 'popup.js': 'const statusEl = document.getElementById("status");\nconst listEl = document.getElementById("list");\nconst reconnectBtn = document.getElementById("reconnect");\n\nfunction render(data) {\n  if (!data) return;\n  statusEl.textContent = data.connected ? "Подключено к Astra (6420)" : "Ожидание Astra (6420)…";\n  statusEl.className = `status ${data.connected ? "ok" : "off"}`;\n\n  listEl.innerHTML = "";\n  if (!data.players || data.players.length === 0) {\n    const empty = document.createElement("div");\n    empty.className = "track";\n    empty.textContent = "Музыкальные вкладки не найдены";\n    listEl.appendChild(empty);\n    return;\n  }\n\n  for (const p of data.players) {\n    const item = document.createElement("div");\n    item.className = "item";\n    const site = document.createElement("div");\n    site.className = "site";\n    site.textContent = p.name;\n    const track = document.createElement("div");\n    track.className = "track";\n    track.textContent = [p.artist, p.title].filter(Boolean).join(" — ") || "Готово к запуску";\n    item.append(site, track);\n    listEl.appendChild(item);\n  }\n}\n\nfunction refresh() {\n  chrome.runtime.sendMessage({ type: "GET_STATUS" }, render);\n}\n\nreconnectBtn.addEventListener("click", () => {\n  chrome.runtime.sendMessage({ type: "RECONNECT" }, () => setTimeout(refresh, 400));\n});\n\nrefresh();\nsetInterval(refresh, 1500);\n'}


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


def install_extension() -> Path:
    target = _target_dir()
    target.mkdir(parents=True, exist_ok=True)
    for name, content in EXTENSION_FILES.items():
        (target / name).write_text(content, encoding='utf-8')

    _copy_to_clipboard(str(target))
    install_page = _write_install_page(target)
    webbrowser.open(install_page.as_uri())
    return target
