from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

EXTENSION_FILES: dict[str, str] = {'background.js': 'const PORT = 6420;\nconst WS_URL = `ws://127.0.0.1:${PORT}`;\nconst KEEPALIVE_ALARM = "astra-music-keepalive";\n\nconst FIELDS = [\n  "id",\n  "name",\n  "title",\n  "artist",\n  "album",\n  "cover",\n  "state",\n  "positionSeconds",\n  "durationSeconds",\n  "volume",\n  "rating",\n  "repeat",\n  "shuffle",\n  "ratingSystem",\n  "availableRepeat",\n  "canSetState",\n  "canSkipPrevious",\n  "canSkipNext",\n  "canSetPosition",\n  "canSetVolume",\n  "canSetRating",\n  "canSetRepeat",\n  "canSetShuffle",\n  "createdAt",\n  "updatedAt",\n  "activeAt",\n  "isWebBrowser",\n  "platform",\n];\n\nlet socket = null;\nlet connected = false;\nlet reconnectTimer = null;\nconst players = new Map();\n\nfunction encodeField(value) {\n  if (value === undefined || value === null) return "";\n  const str = String(value);\n  if (str === "") return "\\u0001";\n  return str.replace(/\\\\/g, "\\\\\\\\").replace(/;/g, "\\\\;").replace(/\\n/g, "\\\\n");\n}\n\nfunction encodePlayer(player) {\n  return FIELDS.map((key) => encodeField(player[key])).join(";");\n}\n\nfunction sendFrame(text) {\n  if (socket && socket.readyState === WebSocket.OPEN) {\n    socket.send(text);\n  }\n}\n\nfunction pushAllPlayers() {\n  for (const player of players.values()) {\n    sendFrame(`0 ${encodePlayer(player)}`);\n  }\n}\n\nfunction scheduleReconnect() {\n  if (reconnectTimer) return;\n  reconnectTimer = setTimeout(() => {\n    reconnectTimer = null;\n    connect();\n  }, 2000);\n}\n\nfunction connect() {\n  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {\n    return;\n  }\n  try {\n    socket = new WebSocket(WS_URL);\n  } catch {\n    connected = false;\n    scheduleReconnect();\n    return;\n  }\n\n  socket.onopen = () => {\n    connected = true;\n    pushAllPlayers();\n  };\n\n  socket.onclose = () => {\n    connected = false;\n    socket = null;\n    scheduleReconnect();\n  };\n\n  socket.onerror = () => {\n    connected = false;\n  };\n\n  socket.onmessage = (event) => {\n    handleServerMessage(String(event.data || ""));\n  };\n}\n\nfunction handleServerMessage(raw) {\n  if (!raw || raw.startsWith("ADAPTER_VERSION")) return;\n\n  if (raw.startsWith("OPEN_URL ")) {\n    const url = raw.slice("OPEN_URL ".length).trim();\n    if (url) {\n      chrome.tabs.create({ url, active: true });\n    }\n    return;\n  }\n\n  const parts = raw.split(" ");\n  if (parts.length < 3) return;\n  const [playerId, eventId, command, ...rest] = parts;\n  const tabId = Number(playerId);\n  const arg = rest.join(" ");\n\n  if (!Number.isFinite(tabId) || !players.has(tabId)) {\n    sendFrame(`3 ${eventId} 2`);\n    return;\n  }\n\n  chrome.tabs.sendMessage(tabId, { type: "COMMAND", command, arg }, (response) => {\n    if (chrome.runtime.lastError || !response || !response.ok) {\n      sendFrame(`3 ${eventId} 2`);\n      return;\n    }\n    sendFrame(`3 ${eventId} 0`);\n  });\n}\n\nchrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {\n  if (msg.type === "GET_STATUS") {\n    sendResponse({\n      connected,\n      players: Array.from(players.values()).map((p) => ({\n        id: p.id,\n        name: p.name,\n        title: p.title,\n        artist: p.artist,\n        state: p.state,\n      })),\n    });\n    return true;\n  }\n\n  if (msg.type === "RECONNECT") {\n    if (socket) {\n      try {\n        socket.close();\n      } catch {}\n      socket = null;\n    }\n    connect();\n    sendResponse({ ok: true });\n    return true;\n  }\n\n  if (msg.type === "PLAYER_STATE" && sender.tab && sender.tab.id != null) {\n    const tabId = sender.tab.id;\n    const isNew = !players.has(tabId);\n    const now = Date.now();\n    const prev = players.get(tabId);\n    const player = {\n      id: String(tabId),\n      name: msg.site,\n      title: msg.title || "",\n      artist: msg.artist || "",\n      album: msg.album || "",\n      cover: msg.cover || "",\n      state: msg.state ?? 2,\n      positionSeconds: msg.position ?? 0,\n      durationSeconds: msg.duration ?? 0,\n      volume: msg.volume ?? 100,\n      rating: msg.rating ?? 0,\n      repeat: 0,\n      shuffle: 0,\n      ratingSystem: 1,\n      availableRepeat: 0,\n      canSetState: 1,\n      canSkipPrevious: 1,\n      canSkipNext: 1,\n      canSetPosition: 1,\n      canSetVolume: 1,\n      canSetRating: 0,\n      canSetRepeat: 0,\n      canSetShuffle: 0,\n      createdAt: prev ? prev.createdAt : now,\n      updatedAt: now,\n      activeAt: msg.state === 0 ? now : (prev ? prev.activeAt : now),\n      isWebBrowser: 1,\n      platform: 1,\n    };\n    players.set(tabId, player);\n    sendFrame(`${isNew ? "0" : "1"} ${encodePlayer(player)}`);\n  }\n});\n\nchrome.tabs.onRemoved.addListener((tabId) => {\n  if (players.delete(tabId)) {\n    sendFrame(`2 ${tabId}`);\n  }\n});\n\nchrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.4 });\nchrome.alarms.onAlarm.addListener((alarm) => {\n  if (alarm.name === KEEPALIVE_ALARM) {\n    connect();\n  }\n});\n\nchrome.runtime.onInstalled.addListener(() => connect());\nchrome.runtime.onStartup.addListener(() => connect());\nconnect();\n', 'content.js': 'function detectSite() {\n  const host = location.hostname.toLowerCase();\n  if (host === "vk.com" || host === "vk.ru" || host.endsWith(".vk.com") || host.endsWith(".vk.ru")) {\n    return "VK";\n  }\n  if (host === "music.yandex.ru") return "Yandex Music";\n  if (host === "music.youtube.com") return "YouTube Music";\n  if (host === "open.spotify.com") return "Spotify";\n  if (host === "soundcloud.com") return "SoundCloud";\n  return null;\n}\n\nconst SITE = detectSite();\n\nif (SITE) {\n  function findAudio() {\n    const media = Array.from(document.querySelectorAll("audio, video"));\n    return media.find((el) => !el.paused) || media[0] || null;\n  }\n\n  function clickFirst(selectors) {\n    for (const sel of selectors) {\n      const el = document.querySelector(sel);\n      if (el) {\n        el.click();\n        return true;\n      }\n    }\n    return false;\n  }\n\n  function readState() {\n    const meta = navigator.mediaSession && navigator.mediaSession.metadata;\n    const audio = findAudio();\n\n    let title = (meta && meta.title) || "";\n    let artist = (meta && meta.artist) || "";\n    let album = (meta && meta.album) || "";\n    let cover = (meta && meta.artwork && meta.artwork[0] && meta.artwork[0].src) || "";\n\n    if (!title && SITE === "VK") {\n      const t = document.querySelector(".audio_page_player_title_song, .top_audio_player_title");\n      if (t) title = t.textContent.trim();\n    }\n    if (!artist && SITE === "VK") {\n      const a = document.querySelector(".audio_page_player_title_performer");\n      if (a) artist = a.textContent.trim();\n    }\n\n    let state = 2;\n    if (navigator.mediaSession && navigator.mediaSession.playbackState === "playing") {\n      state = 0;\n    } else if (navigator.mediaSession && navigator.mediaSession.playbackState === "paused") {\n      state = 1;\n    } else if (audio) {\n      state = audio.paused ? 1 : 0;\n    } else if (title) {\n      state = 1;\n    }\n\n    const position = audio && Number.isFinite(audio.currentTime) ? Math.floor(audio.currentTime) : 0;\n    const duration = audio && Number.isFinite(audio.duration) ? Math.floor(audio.duration) : 0;\n    const volume = audio ? Math.round((audio.muted ? 0 : audio.volume) * 100) : 100;\n\n    return {\n      type: "PLAYER_STATE",\n      site: SITE,\n      title,\n      artist,\n      album,\n      cover,\n      state,\n      position,\n      duration,\n      volume,\n    };\n  }\n\n  function executeCommand(command, arg) {\n    const audio = findAudio();\n\n    if (command === "TRY_SET_STATE") {\n      const wantPlay = arg === "0" || arg === "PLAYING";\n      if (SITE === "VK") {\n        const vkBtn = document.querySelector(".audio_page_player_play, .top_audio_player_play");\n        if (vkBtn) {\n          const isPlaying = vkBtn.classList.contains("audio_playing") ||\n            (navigator.mediaSession && navigator.mediaSession.playbackState === "playing");\n          if (wantPlay !== isPlaying) vkBtn.click();\n          return true;\n        }\n      }\n      if (audio) {\n        if (wantPlay) audio.play().catch(() => {});\n        else audio.pause();\n        return true;\n      }\n      return clickFirst([\n        \'button[aria-label*="Play"]\',\n        \'button[aria-label*="Pause"]\',\n        \'button[aria-label*="Воспроизвести"]\',\n        \'button[aria-label*="Пауза"]\',\n      ]);\n    }\n\n    if (command === "TRY_SKIP_NEXT") {\n      return clickFirst([\n        ".audio_page_player_next",\n        ".top_audio_player_next",\n        ".next-button",\n        \'button[data-testid="control-button-skip-forward"]\',\n        \'button[aria-label*="Next"]\',\n        \'button[aria-label*="Следующ"]\',\n      ]);\n    }\n\n    if (command === "TRY_SKIP_PREVIOUS") {\n      return clickFirst([\n        ".audio_page_player_prev",\n        ".top_audio_player_prev",\n        ".previous-button",\n        \'button[data-testid="control-button-skip-back"]\',\n        \'button[aria-label*="Previous"]\',\n        \'button[aria-label*="Предыдущ"]\',\n      ]);\n    }\n\n    if (command === "TRY_SET_POSITION" && audio) {\n      const sec = Number(arg);\n      if (Number.isFinite(sec)) {\n        audio.currentTime = sec;\n        return true;\n      }\n    }\n\n    if (command === "TRY_SET_VOLUME" && audio) {\n      const vol = Number(arg);\n      if (Number.isFinite(vol)) {\n        audio.volume = Math.max(0, Math.min(1, vol / 100));\n        return true;\n      }\n    }\n\n    return false;\n  }\n\n  let lastPayload = "";\n  function report() {\n    const data = readState();\n    if (!data.title && data.state === 2) return;\n    const key = JSON.stringify([data.title, data.artist, data.state, data.position, data.duration, data.volume]);\n    if (key === lastPayload) return;\n    lastPayload = key;\n    chrome.runtime.sendMessage(data).catch(() => {});\n  }\n\n  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {\n    if (msg.type === "COMMAND") {\n      const ok = executeCommand(msg.command, msg.arg);\n      setTimeout(report, 250);\n      sendResponse({ ok });\n      return true;\n    }\n  });\n\n  setInterval(report, 1000);\n  report();\n}\n', 'manifest.json': '{\n  "manifest_version": 3,\n  "name": "Astra Music Bridge",\n  "version": "0.1.0",\n  "description": "Connects browser music tabs (VK Music, Yandex Music, YouTube Music, Spotify, SoundCloud) to Astra.",\n  "permissions": [\n    "tabs",\n    "alarms"\n  ],\n  "host_permissions": [\n    "https://vk.com/*",\n    "https://vk.ru/*",\n    "https://music.yandex.ru/*",\n    "https://music.youtube.com/*",\n    "https://open.spotify.com/*",\n    "https://soundcloud.com/*"\n  ],\n  "background": {\n    "service_worker": "background.js"\n  },\n  "content_scripts": [\n    {\n      "matches": [\n        "https://vk.com/*",\n        "https://vk.ru/*",\n        "https://music.yandex.ru/*",\n        "https://music.youtube.com/*",\n        "https://open.spotify.com/*",\n        "https://soundcloud.com/*"\n      ],\n      "js": [\n        "content.js"\n      ],\n      "run_at": "document_idle"\n    }\n  ],\n  "action": {\n    "default_title": "Astra Music Bridge",\n    "default_popup": "popup.html"\n  }\n}\n', 'popup.html': '<!doctype html>\n<html lang="ru">\n<head>\n  <meta charset="utf-8" />\n  <title>Astra Music Bridge</title>\n  <style>\n    body {\n      margin: 0;\n      padding: 14px;\n      width: 280px;\n      background: #141417;\n      color: #f2f2f5;\n      font: 13px/1.4 system-ui, -apple-system, sans-serif;\n    }\n    h1 {\n      margin: 0 0 8px;\n      font-size: 15px;\n    }\n    .status {\n      display: inline-block;\n      padding: 3px 8px;\n      border-radius: 999px;\n      font-size: 12px;\n      font-weight: 600;\n      margin-bottom: 10px;\n    }\n    .ok { background: #1e3a2c; color: #7ee2b8; }\n    .off { background: #3a2424; color: #f59b9b; }\n    .list {\n      display: flex;\n      flex-direction: column;\n      gap: 6px;\n      margin: 8px 0 12px;\n    }\n    .item {\n      padding: 8px;\n      border-radius: 8px;\n      background: #1f1f24;\n    }\n    .site { font-weight: 600; }\n    .track { color: #a7a7b3; font-size: 12px; }\n    button {\n      width: 100%;\n      padding: 8px;\n      border: 1px solid #353540;\n      border-radius: 8px;\n      background: #23232a;\n      color: #f2f2f5;\n      cursor: pointer;\n      font: inherit;\n    }\n    button:hover { background: #2c2c35; }\n  </style>\n</head>\n<body>\n  <h1>Astra Music Bridge</h1>\n  <div id="status" class="status off">Подключение…</div>\n  <div id="list" class="list"></div>\n  <button id="reconnect" type="button">Переподключить</button>\n  <script src="popup.js"></script>\n</body>\n</html>\n', 'popup.js': 'const statusEl = document.getElementById("status");\nconst listEl = document.getElementById("list");\nconst reconnectBtn = document.getElementById("reconnect");\n\nfunction render(data) {\n  if (!data) return;\n  statusEl.textContent = data.connected ? "Подключено к Astra (6420)" : "Ожидание Astra (6420)…";\n  statusEl.className = `status ${data.connected ? "ok" : "off"}`;\n\n  listEl.innerHTML = "";\n  if (!data.players || data.players.length === 0) {\n    const empty = document.createElement("div");\n    empty.className = "track";\n    empty.textContent = "Музыкальные вкладки не найдены";\n    listEl.appendChild(empty);\n    return;\n  }\n\n  for (const p of data.players) {\n    const item = document.createElement("div");\n    item.className = "item";\n    const site = document.createElement("div");\n    site.className = "site";\n    site.textContent = p.name;\n    const track = document.createElement("div");\n    track.className = "track";\n    track.textContent = [p.artist, p.title].filter(Boolean).join(" — ") || "Готово к запуску";\n    item.append(site, track);\n    listEl.appendChild(item);\n  }\n}\n\nfunction refresh() {\n  chrome.runtime.sendMessage({ type: "GET_STATUS" }, render);\n}\n\nreconnectBtn.addEventListener("click", () => {\n  chrome.runtime.sendMessage({ type: "RECONNECT" }, () => setTimeout(refresh, 400));\n});\n\nrefresh();\nsetInterval(refresh, 1500);\n'}


def _target_dir() -> Path:
    base = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local' / 'share'))
    return base / 'AstraMusicBridge' / 'extension'


def _copy_to_clipboard(text: str) -> None:
    if sys.platform == 'win32':
        subprocess.run(['clip'], input=text.encode('utf-16-le'), check=False)


CHROMIUM_EXES = (
    'chrome.exe',
    'msedge.exe',
    'browser.exe',
    'brave.exe',
    'opera.exe',
    'vivaldi.exe',
    'chromium.exe',
    'arc.exe',
    'comet.exe',
)


def _installed_candidates() -> list[tuple[str, Path]]:
    pf = Path(os.environ.get('PROGRAMFILES', 'C:/Program Files'))
    pf86 = Path(os.environ.get('PROGRAMFILES(X86)', 'C:/Program Files (x86)'))
    la = Path(os.environ.get('LOCALAPPDATA', ''))
    return [
        ('chrome.exe', pf / 'Google/Chrome/Application/chrome.exe'),
        ('chrome.exe', pf86 / 'Google/Chrome/Application/chrome.exe'),
        ('chrome.exe', la / 'Google/Chrome/Application/chrome.exe'),
        ('msedge.exe', pf86 / 'Microsoft/Edge/Application/msedge.exe'),
        ('msedge.exe', pf / 'Microsoft/Edge/Application/msedge.exe'),
        ('browser.exe', la / 'Yandex/YandexBrowser/Application/browser.exe'),
        ('brave.exe', pf / 'BraveSoftware/Brave-Browser/Application/brave.exe'),
        ('brave.exe', la / 'BraveSoftware/Brave-Browser/Application/brave.exe'),
        ('opera.exe', la / 'Programs/Opera/opera.exe'),
        ('vivaldi.exe', la / 'Vivaldi/Application/vivaldi.exe'),
    ]


def _extract_exe_from_command(command: str) -> Path | None:
    text = command.strip()
    if not text:
        return None
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            return Path(text[1:end])
    parts = shlex.split(text, posix=False)
    return Path(parts[0].strip('"')) if parts else None


def _default_chromium_browser() -> str | None:
    if sys.platform != 'win32':
        return None
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice',
        ) as key:
            prog_id, _ = winreg.QueryValueEx(key, 'ProgId')
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf'{prog_id}\shell\open\command') as key:
            command, _ = winreg.QueryValueEx(key, '')
    except OSError:
        return None

    exe = _extract_exe_from_command(str(command))
    if exe and exe.name.lower() in CHROMIUM_EXES and exe.is_file():
        return str(exe)
    return None


def _running_chromium_browser() -> str | None:
    if sys.platform != 'win32':
        return None
    try:
        output = subprocess.check_output(
            ['tasklist', '/FO', 'CSV', '/NH'],
            text=True,
            errors='ignore',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except OSError:
        return None

    running = {
        line.split(',', 1)[0].strip('"').lower()
        for line in output.splitlines()
        if line.strip()
    }
    candidates = _installed_candidates()
    for exe_name in CHROMIUM_EXES:
        if exe_name not in running:
            continue
        for candidate_name, path in candidates:
            if candidate_name == exe_name and path.is_file():
                return str(path)
        found = shutil.which(exe_name)
        if found:
            return found
    return None


def _find_browser() -> str | None:
    default_browser = _default_chromium_browser()
    if default_browser:
        return default_browser
    running_browser = _running_chromium_browser()
    if running_browser:
        return running_browser
    for _, path in _installed_candidates():
        if path.is_file():
            return str(path)
    for exe in CHROMIUM_EXES:
        found = shutil.which(exe)
        if found:
            return found
    return None


def install_extension() -> Path:
    target = _target_dir()
    target.mkdir(parents=True, exist_ok=True)
    for name, content in EXTENSION_FILES.items():
        (target / name).write_text(content, encoding='utf-8')

    _copy_to_clipboard(str(target))
    if sys.platform == 'win32':
        exe = _find_browser()
        if exe is not None:
            subprocess.Popen([exe, 'chrome://extensions'])
    return target
