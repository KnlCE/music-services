const PORT = 6420;
const WS_URL = `ws://127.0.0.1:${PORT}`;
const KEEPALIVE_ALARM = "astra-music-keepalive";

const FIELDS = [
  "id",
  "name",
  "title",
  "artist",
  "album",
  "cover",
  "state",
  "position",
  "duration",
  "volume",
  "rating",
  "repeat",
  "shuffle",
  "rating_system",
  "available_repeat",
  "can_set_state",
  "can_skip_previous",
  "can_skip_next",
  "can_set_position",
  "can_set_volume",
  "can_set_rating",
  "can_set_repeat",
  "can_set_shuffle",
  "created_at",
  "updated_at",
  "active_at",
];

const SERVICE_TO_SITE = {
  vk: "VK",
  yandex: "Yandex Music",
  ytmusic: "YouTube Music",
  spotify: "Spotify",
  soundcloud: "SoundCloud",
};

const PLAYLIST_SEARCH_URLS = {
  vk: (q) => `https://vk.ru/audios?q=${encodeURIComponent(q)}`,
  yandex: (q) => `https://music.yandex.ru/search?text=${encodeURIComponent(q)}&type=playlists`,
  ytmusic: (q) => `https://music.youtube.com/search?q=${encodeURIComponent(q)}`,
  spotify: (q) => `https://open.spotify.com/search/${encodeURIComponent(q)}/playlists`,
  soundcloud: (q) => `https://soundcloud.com/search/sets?q=${encodeURIComponent(q)}`,
};

// An artist's own page, as each site links it from its search results.
const ARTIST_PAGE = {
  vk: /^https:\/\/vk\.(ru|com)\/artist\/[^/?#]+/,
  yandex: /^https:\/\/music\.yandex\.(ru|com|by|kz|uz)\/artist\/\d+/,
  ytmusic: /^https:\/\/music\.youtube\.com\/(channel\/UC|browse\/UC)[\w-]+/,
  spotify: /^https:\/\/open\.spotify\.com\/(intl-[a-z]+\/)?artist\/[A-Za-z0-9]+/,
  // A SoundCloud account is one path segment; only the search results' own links count.
  soundcloud: /^https:\/\/soundcloud\.com\/[^/?#]+\/?$/,
};

let socket = null;
let connected = false;
let reconnectTimer = null;
let reconnectDelayMs = 2000;
let keepaliveTimer = null;
const players = new Map();

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

function encodeField(value) {
  if (value === undefined || value === null) return "";
  const str = String(value);
  if (str === "") return "\u0001";
  return str.replace(/\|/g, "\\|").replace(/\n/g, " ");
}

function encodePlayer(player) {
  return FIELDS.map((key) => encodeField(player[key])).join("|") + "|";
}

function sendFrame(text) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    try {
      socket.send(text);
    } catch {}
  }
}

function pushAllPlayers() {
  for (const player of players.values()) {
    sendFrame(`0 ${player.id} ${encodePlayer(player)}`);
  }
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  const delay = reconnectDelayMs;
  reconnectDelayMs = Math.min(reconnectDelayMs * 2, 15000);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connect();
  }, delay);
}

function connect() {
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
    return;
  }
  try {
    socket = new WebSocket(WS_URL);
  } catch {
    scheduleReconnect();
    return;
  }

  socket.addEventListener("open", () => {
    connected = true;
    // Tells the plugin this is Astra's own bridge: it then reads this browser's
    // tabs from here alone, and no longer hears the official WebNowPlaying
    // extension in the same browser.
    sendFrame("ASTRA_BRIDGE " + chrome.runtime.getManifest().version);
    reconnectDelayMs = 2000;
    if (keepaliveTimer) clearInterval(keepaliveTimer);
    keepaliveTimer = setInterval(() => {
      sendFrame("PING");
    }, 20000);
    scanExistingTabs().finally(() => pushAllPlayers());
  });

  socket.addEventListener("message", (event) => {
    handleServerMessage(String(event.data || ""));
  });

  socket.addEventListener("close", () => {
    connected = false;
    socket = null;
    if (keepaliveTimer) {
      clearInterval(keepaliveTimer);
      keepaliveTimer = null;
    }
    scheduleReconnect();
  });

  socket.addEventListener("error", () => {
    connected = false;
    try {
      socket.close();
    } catch {}
  });
}

function detectSiteFromUrl(rawUrl) {
  if (!rawUrl) return null;
  try {
    const u = new URL(rawUrl);
    if (u.protocol !== "https:") return null;
    const host = u.hostname.toLowerCase();
    if (host === "vk.com" || host === "vk.ru" || host.endsWith(".vk.com") || host.endsWith(".vk.ru")) {
      return { site: "VK", service: "vk", path: u.pathname };
    }
    if (host === "music.yandex.ru" || host === "music.yandex.com") {
      return { site: "Yandex Music", service: "yandex", path: u.pathname };
    }
    if (host === "music.youtube.com") {
      return { site: "YouTube Music", service: "ytmusic", path: u.pathname };
    }
    if (host === "open.spotify.com") {
      return { site: "Spotify", service: "spotify", path: u.pathname };
    }
    if (host === "soundcloud.com") {
      return { site: "SoundCloud", service: "soundcloud", path: u.pathname };
    }
    if (host === "www.youtube.com" || host === "youtube.com") {
      return { site: "YouTube", service: "youtube", path: u.pathname };
    }
  } catch {}
  return null;
}

// The bridge acts only on a page of a site it serves, over https. Whatever
// sends it commands on 127.0.0.1 — Astra, or any program holding the port
// while Astra is not running — cannot make it open, read, click in or debug
// another page, nor make a click carry a tab off these sites.
function isServicePage(tab) {
  if (!tab || !detectSiteFromUrl(tab.url || "")) return false;
  return !tab.pendingUrl || Boolean(detectSiteFromUrl(tab.pendingUrl));
}

async function isServiceTab(tabId) {
  try {
    return isServicePage(await chrome.tabs.get(tabId));
  } catch {
    return false;
  }
}

// VK is a whole social network: only its music pages may be read, or clicked by text.
const VK_MUSIC_PATH = new RegExp("^/(music|audio|artist)");

function isMusicPage(tab, service) {
  if (!isServicePage(tab)) return false;
  const info = detectSiteFromUrl(tab.url);
  if (service && info.service !== service) return false;
  return info.service !== "vk" || VK_MUSIC_PATH.test(info.path);
}

async function isMusicTab(tabId, service = "") {
  try {
    return isMusicPage(await chrome.tabs.get(tabId), service);
  } catch {
    return false;
  }
}

// Tabs the debugger is attached to, each with its main frame's id.
const debuggerTabs = new Map();
// Tabs a debugged page opened, until their first address is known.
const openedByDebuggedTab = new Set();

// The one way the bridge attaches Chrome's debugger: to a music page only. While
// attached, the page's own frame cannot navigate off the music sites.
async function attachDebugger(target) {
  if (!(await isServiceTab(target.tabId))) throw new Error("not a music page");
  listenToDebugger();
  await chrome.debugger.attach(target, "1.3");
  try {
    const tree = await chrome.debugger.sendCommand(target, "Page.getFrameTree");
    debuggerTabs.set(target.tabId, tree.frameTree.frame.id);
    await chrome.debugger.sendCommand(target, "Fetch.enable", {
      patterns: [{ resourceType: "Document", requestStage: "Request" }],
    });
  } catch (error) {
    await detachDebugger(target);
    throw error;
  }
}

async function detachDebugger(target) {
  debuggerTabs.delete(target.tabId);
  await chrome.debugger.detach(target).catch(() => {});
}

// Tabs the bridge is moving to another page (navigateMusicTab), each with what
// to call once the new page's request goes out.
const leavingTabs = new Map();

function onDebuggerEvent(source, method, params) {
  if (!debuggerTabs.has(source.tabId)) return;
  if (method === "Page.javascriptDialogOpening") {
    // Only the «Leave site?» question, and only on the way to a page the bridge asked for.
    if (params.type === "beforeunload" && leavingTabs.has(source.tabId)) {
      chrome.debugger.sendCommand(source, "Page.handleJavaScriptDialog", { accept: true }).catch(() => {});
    }
    return;
  }
  if (method !== "Fetch.requestPaused") return;
  const mainFrame = params.frameId === debuggerTabs.get(source.tabId);
  // "Aborted" cancels the navigation and keeps the music page (measured
  // 2026-12-08); any other failure would leave Chrome's error page in the tab.
  const leaves = mainFrame && !detectSiteFromUrl(params.request.url);
  if (mainFrame && !leaves) leavingTabs.get(source.tabId)?.();
  const reply = leaves
    ? chrome.debugger.sendCommand(source, "Fetch.failRequest", { requestId: params.requestId, errorReason: "Aborted" })
    : chrome.debugger.sendCommand(source, "Fetch.continueRequest", { requestId: params.requestId });
  reply.catch(() => {});
}

// Moves a tab to another page of its site. A page the bridge clicked in (a click
// through the debugger is the person's gesture) may ask «Leave site?» on the
// way: YouTube Music does while it plays (2026-12-16), and the bridge's request
// then stood behind a question nobody expected. The person asked Astra for the
// new page, so the bridge answers that question, for this navigation only.
// Without the debugger nothing was clicked that way, and the tab just moves.
async function navigateMusicTab(tabId, props) {
  const target = { tabId };
  let attached = false;
  if (chrome.debugger) {
    try {
      await attachDebugger(target);
      attached = true;
      await chrome.debugger.sendCommand(target, "Page.enable");
    } catch {
      if (attached) await detachDebugger(target);
      attached = false;
    }
  }
  if (!attached) {
    await chrome.tabs.update(tabId, props);
    return;
  }
  try {
    const left = new Promise((resolve) => {
      leavingTabs.set(tabId, resolve);
      setTimeout(resolve, 3000);
    });
    await chrome.tabs.update(tabId, props);
    await left;
  } finally {
    leavingTabs.delete(tabId);
    await detachDebugger(target);
  }
}

// Without the debugger permission chrome.debugger does not exist, and a
// listener added at start would stop the whole worker; with it granted later,
// the first attach adds them.
let debuggerListened = false;
function listenToDebugger() {
  if (debuggerListened || !chrome.debugger) return;
  debuggerListened = true;
  chrome.debugger.onEvent.addListener(onDebuggerEvent);
  chrome.debugger.onDetach.addListener((source) => debuggerTabs.delete(source.tabId));
}
listenToDebugger();

// A tab a debugged page opens (a link with target=_blank) is closed when it
// leads off the music sites.
function closeIfOffSite(tabId, url) {
  if (!url) return;
  openedByDebuggedTab.delete(tabId);
  if (!detectSiteFromUrl(url)) chrome.tabs.remove(tabId).catch(() => {});
}

chrome.tabs.onCreated.addListener((tab) => {
  if (tab.id == null || tab.openerTabId == null || !debuggerTabs.has(tab.openerTabId)) return;
  openedByDebuggedTab.add(tab.id);
  setTimeout(() => openedByDebuggedTab.delete(tab.id), 10000);
  closeIfOffSite(tab.id, tab.pendingUrl || tab.url);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (openedByDebuggedTab.has(tabId)) closeIfOffSite(tabId, changeInfo.url);
});

function isLikelyMusicTab(tab, info) {
  if (!info) return false;
  // A video's page, or a tab playing out loud (the miniplayer over the home page).
  if (info.site === "YouTube") return Boolean(tab.audible) || /^\/(watch|shorts|live)\b/.test(info.path || "");
  if (info.site !== "VK") return true;
  if (tab.audible) return true;
  return /^\/(audio|audios|music)/i.test(info.path || "");
}

function cleanTabTitle(rawTitle, site) {
  const title = (rawTitle || "").trim();
  if (!title) return site;
  return title
    .replace(/\s*[-|—]\s*(YouTube Music|YouTube|Spotify|SoundCloud|Яндекс Музыка|Yandex Music|ВКонтакте|VK).*$/i, "")
    .trim() || site;
}

// An audible tab plays, unless its page says for sure it is paused: Chrome
// keeps "audible" on for about two seconds after the sound stops, so every
// pause reached Astra ~2.5 s late (the owner's trace, 2026-12-07).
function audibleState(tab, data) {
  return tab.audible && !data.pausedSure ? { ...data, state: 0 } : data;
}

function upsertPlayer(tabId, data) {
  const now = Date.now();
  const prev = players.get(tabId);
  const player = {
    id: tabId,
    name: data.site || (prev && prev.name) || "Generic",
    title: data.title || (prev && prev.title) || data.site || "Music",
    artist: data.artist !== undefined ? data.artist : (prev && prev.artist) || "",
    album: data.album !== undefined ? data.album : (prev && prev.album) || "",
    cover: data.cover !== undefined ? data.cover : (prev && prev.cover) || "",
    state: data.state ?? (prev ? prev.state : 1),
    position: data.position ?? (prev ? prev.position : 0),
    duration: data.duration ?? (prev ? prev.duration : 0),
    volume: data.volume ?? (prev ? prev.volume : 100),
    rating: data.rating ?? (prev ? prev.rating : 0),
    repeat: data.repeat ?? (prev ? prev.repeat : 1),
    shuffle: data.shuffle ?? (prev ? prev.shuffle : 0),
    rating_system: data.rating_system ?? 1,
    available_repeat: data.available_repeat ?? 7,
    can_set_state: 1,
    can_skip_previous: 1,
    can_skip_next: 1,
    can_set_position: 1,
    can_set_volume: 1,
    can_set_rating: data.can_set_rating ?? 1,
    can_set_repeat: data.can_set_repeat ?? 1,
    can_set_shuffle: data.can_set_shuffle ?? 1,
    created_at: prev ? prev.created_at : now,
    updated_at: now,
    active_at: now,
  };
  players.set(tabId, player);
  sendFrame(`${prev ? "1" : "0"} ${player.id} ${encodePlayer(player)}`);
}

async function sendMessageWithInject(tabId, payload) {
  try {
    return await chrome.tabs.sendMessage(tabId, payload);
  } catch {
    if (!chrome.scripting) return null;
    try {
      await chrome.scripting.executeScript({
        target: { tabId },
        files: ["content.js"],
      });
      return await chrome.tabs.sendMessage(tabId, payload);
    } catch {
      return null;
    }
  }
}

async function scanExistingTabs() {
  try {
    const allTabs = await chrome.tabs.query({});
    const openMusicIds = new Set();

    await Promise.all(
      allTabs.map(async (tab) => {
        if (tab.id == null) return;
        const info = detectSiteFromUrl(tab.url);
        if (!info) return;

        const isMusic = isLikelyMusicTab(tab, info);
        const resp = await sendMessageWithInject(tab.id, { type: "REQUEST_STATE" });
        if (resp && resp.stateData) {
          openMusicIds.add(tab.id);
          const stateData = audibleState(tab, resp.stateData);
          upsertPlayer(tab.id, stateData);
        } else if (isMusic) {
          openMusicIds.add(tab.id);
          if (!players.has(tab.id)) {
            upsertPlayer(tab.id, {
              site: info.site,
              title: cleanTabTitle(tab.title, info.site),
              artist: "",
              state: tab.audible ? 0 : 1,
            });
          } else if (tab.audible) {
            const prev = players.get(tab.id);
            if (prev.state !== 0) {
              upsertPlayer(tab.id, { state: 0 });
            }
          }
        }
      })
    );

    for (const tabId of Array.from(players.keys())) {
      if (!openMusicIds.has(tabId)) {
        players.delete(tabId);
        sendFrame(`2 ${tabId}`);
      }
    }
  } catch {}
}

async function waitForTabComplete(tabId, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (!tab) return false;
      if (tab.status === "complete") return true;
    } catch {
      return false;
    }
    await sleep(200);
  }
  return false;
}

async function hasUserActivation(tabId) {
  if (!chrome.scripting) return false;
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => Boolean(navigator.userActivation && navigator.userActivation.hasBeenActive),
    });
    return Boolean(results && results[0] && results[0].result);
  } catch {
    return false;
  }
}

async function waitUntilAudible(tabId, timeoutMs = 3200) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (!tab) return false;
      if (tab.audible) return true;
    } catch {
      return false;
    }
    await sleep(200);
  }
  return false;
}

async function findArtistPage(tabId, service, query) {
  if (!chrome.scripting || !ARTIST_PAGE[service]) return "";
  const res = await chrome.scripting
    .executeScript({
      target: { tabId },
      args: [service, query, ARTIST_PAGE[service].source],
      func: (svc, wanted, pattern) => {
        const re = new RegExp(pattern);
        const norm = (s) =>
          String(s || "")
            .toLowerCase()
            .replace(/ё/g, "е")
            .replace(/[^\p{L}\p{N}]+/gu, " ")
            .trim();
        const want = norm(wanted);
        const scope = svc === "soundcloud" ? ".searchList__item a[href]" : "a[href]";
        const links = [...document.querySelectorAll(scope)].filter((a) => {
          const r = a.getBoundingClientRect();
          return r.width > 0 && r.height > 0 && re.test(a.href);
        });
        const name = (a) => norm(a.innerText || a.getAttribute("aria-label") || a.title);
        const pick =
          links.find((a) => name(a) === want) ||
          links.find((a) => want && name(a).includes(want)) ||
          links[0];
        return pick ? pick.href : "";
      },
    })
    .catch(() => null);
  const href = res && res[0] && typeof res[0].result === "string" ? res[0].result : "";
  return href && ARTIST_PAGE[service].test(href) && detectSiteFromUrl(href)?.service === service ? href : "";
}

// The artist's radio on their page («Микс», «Моя волна», «Radio», «Station»), else nothing.
function buildArtistRadioExpr() {
  return `() => {
    const re = /^(микс|радио|моя волна|волна|станция)|волн|радио|^(mix|radio|my vibe|vibe|station)\\b|\\bmix\\b|\\bradio\\b/i;
    const label = (el) => (el.getAttribute("aria-label") || el.innerText || "").trim().replace(/\\s+/g, " ");
    for (const el of document.querySelectorAll("button, [role=button], a[role=button]")) {
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0 || !re.test(label(el))) continue;
      el.scrollIntoView({ block: "center" });
      const rr = el.getBoundingClientRect();
      window.__astraLastTarget = el;
      const x = Math.round(rr.left + rr.width / 2);
      const y = Math.round(rr.top + rr.height / 2);
      const hit = document.elementFromPoint(x, y);
      return { found: true, x, y, hitMatches: Boolean(hit && (hit === el || el.contains(hit) || hit.contains(el))) };
    }
    return { found: false };
  }`;
}

async function restorePreviousTab(musicTabId, previousTabId) {
  if (previousTabId == null || previousTabId === musicTabId) return;
  try {
    const musicTab = await chrome.tabs.get(musicTabId);
    if (!musicTab || !musicTab.active) return;
    await chrome.tabs.update(previousTabId, { active: true });
  } catch {}
}

async function runMainWorldAction(tabId, command, arg) {
  if (!chrome.scripting) return false;
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      args: [String(command), String(arg ?? "")],
      func: (rawCmd, rawArg) => {
        const aliases = {
          "0": "TRY_SET_STATE",
          "1": "TRY_SKIP_PREVIOUS",
          "2": "TRY_SKIP_NEXT",
          "5": "TRY_SET_RATING",
        };
        const cmd = aliases[rawCmd] || rawCmd;
        const host = location.hostname.toLowerCase();
        const isVk = host === "vk.com" || host === "vk.ru" || host.endsWith(".vk.com") || host.endsWith(".vk.ru");

        if (isVk && typeof window.getAudioPlayer === "function") {
          const ap = window.getAudioPlayer();
          if (ap) {
            if (cmd === "TRY_SET_STATE") {
              const wantPlay = rawArg === "0" || rawArg === "PLAYING";
              const playing = typeof ap.isPlaying === "function" && ap.isPlaying();
              if (wantPlay) {
                if (playing) return true;
                if (typeof ap.play === "function" && typeof ap.getCurrentAudio === "function" && ap.getCurrentAudio()) {
                  ap.play();
                  return true;
                }
              } else {
                if (!playing) return true;
                if (typeof ap.pause === "function") {
                  ap.pause();
                  return true;
                }
              }
            } else if (cmd === "TRY_SKIP_NEXT" && typeof ap.playNext === "function") {
              ap.playNext();
              return true;
            } else if (cmd === "TRY_SKIP_PREVIOUS" && typeof ap.playPrev === "function") {
              ap.playPrev();
              return true;
            }
          }
        }

        // A skip presses what the page gave the browser's media keys (page-media.js),
        // as Chrome's own controls do, but in this tab. On YouTube Music the content
        // script found no button to click and neither its player's API answered:
        // every skip Astra asked for was refused (the owner, 2026-12-08).
        const mediaAction = { TRY_SKIP_NEXT: "nexttrack", TRY_SKIP_PREVIOUS: "previoustrack" }[cmd];
        if (mediaAction && typeof window.__astraMediaAction === "function" && window.__astraMediaAction(mediaAction)) {
          return true;
        }
        return false;
      },
    });
    return Boolean(results && results[0] && results[0].result);
  } catch {
    return false;
  }
}

async function enableBackgroundFocus(target) {
  await chrome.debugger.sendCommand(target, "Page.setWebLifecycleState", { state: "active" }).catch(() => {});
  await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: true }).catch(() => {});
}

async function disableBackgroundFocus(target) {
  await chrome.debugger.sendCommand(target, "Emulation.setFocusEmulationEnabled", { enabled: false }).catch(() => {});
}

// Chrome holds back the media of a tab nobody has looked at yet (one restored
// with the browser, one opened in the background) while the page already
// shows «pause»: its element is not paused and has no data.
async function mediaHeldBack(tabId) {
  if (!chrome.scripting) return false;
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      func: () => Array.from(document.querySelectorAll("audio, video")).some((m) => !m.paused && m.readyState === 0),
    });
    return Boolean(results && results[0] && results[0].result);
  } catch {
    return false;
  }
}

// Shows such a tab to Chrome until its media has data: that alone starts it,
// and a click on the page's button would then land on «pause». Answers
// whether it plays afterwards.
async function wakeHeldBackMedia(tabId, timeoutMs = 2000) {
  if (!chrome.debugger) return false;
  const target = { tabId };
  try {
    await attachDebugger(target);
  } catch {
    return false;
  }
  const anyMedia = (test) =>
    chrome.debugger
      .sendCommand(target, "Runtime.evaluate", {
        returnByValue: true,
        expression: `Array.from(document.querySelectorAll("audio, video")).some((m) => ${test})`,
      })
      .then((res) => Boolean(res && res.result && res.result.value))
      .catch(() => false);
  try {
    await enableBackgroundFocus(target);
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline && !(await anyMedia("m.readyState > 0"))) await sleep(100);
    await sleep(300);
    return await anyMedia("!m.paused && m.readyState > 0");
  } catch {
    return false;
  } finally {
    await disableBackgroundFocus(target);
    await detachDebugger(target);
  }
}

async function trustedClickByEvaluator(tabId, evalExpression) {
  if (!chrome.debugger) return { ok: false, data: null };
  const target = { tabId };
  try {
    await attachDebugger(target);
  } catch {
    return { ok: false, data: null };
  }

  try {
    await enableBackgroundFocus(target);
    await sleep(60);
    const res = await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
      userGesture: true,
      returnByValue: true,
      expression: `(() => {
        try {
          const AC = window.AudioContext || window.webkitAudioContext;
          if (AC) { const ctx = new AC(); ctx.resume().then(() => ctx.close()).catch(() => {}); }
        } catch {}
        return (${evalExpression})();
      })()`,
    });

    const targetInfo = res && res.result ? res.result.value : null;
    if (!targetInfo || !targetInfo.found) {
      return { ok: false, data: targetInfo };
    }
    if (targetInfo.alreadyDone) {
      return { ok: true, data: targetInfo };
    }

    if (targetInfo.directClicked !== true) {
      if (targetInfo.hitMatches && typeof targetInfo.x === "number" && typeof targetInfo.y === "number") {
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
          type: "mouseMoved",
          x: targetInfo.x,
          y: targetInfo.y,
        });
        await sleep(30);
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
          type: "mousePressed",
          x: targetInfo.x,
          y: targetInfo.y,
          button: "left",
          clickCount: 1,
        });
        await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
          type: "mouseReleased",
          x: targetInfo.x,
          y: targetInfo.y,
          button: "left",
          clickCount: 1,
        });
        if (targetInfo.nonToggle) {
          await sleep(80);
          await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
            userGesture: true,
            returnByValue: true,
            expression: `(() => {
              const el = window.__astraLastTarget;
              if (!el) return false;
              const isStillVisible = el.isConnected && el.getBoundingClientRect().width > 0;
              if (!isStillVisible) return false;
              el.click();
              return true;
            })()`,
          }).catch(() => {});
        }
      } else {
        await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
          userGesture: true,
          returnByValue: true,
          expression: `(() => {
            const el = window.__astraLastTarget;
            if (!el) return false;
            const opts = { bubbles: true, cancelable: true, view: window };
            try { el.dispatchEvent(new PointerEvent("pointerdown", opts)); } catch {}
            try { el.dispatchEvent(new MouseEvent("mousedown", opts)); } catch {}
            try { el.dispatchEvent(new PointerEvent("pointerup", opts)); } catch {}
            try { el.dispatchEvent(new MouseEvent("mouseup", opts)); } catch {}
            el.click();
            return true;
          })()`,
        });
      }
    }

    await sleep(120);
    return { ok: true, data: targetInfo };
  } catch {
    return { ok: false, data: null };
  } finally {
    await disableBackgroundFocus(target);
    await detachDebugger(target);
  }
}

function buildFindMainPlayExpr(allowToggleWhenPaused = false) {
  return `() => {
    const selectors = [
      ".audio_page_player_play",
      ".top_audio_player_play",
      '[class*="PlayerBar"] button[aria-label*="Воспроизвести"]',
      '[class*="PlayerBar"] button[aria-label*="Play"]',
      ".player-controls__btn_play",
      "#play-pause-button",
      'button[data-testid="control-button-playpause"]',
      '[data-testid="action-bar-row"] [data-testid="play-button"]',
      ".playControls__play",
      ".playControl",
      'button[aria-label*="Воспроизвести"]',
      'button[aria-label*="Play"]',
      '[data-testid="play-button"]',
      '[class*="AudioMix"] button',
      '[class*="vkmix"] button',
      ".audio_row_play_btn"
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (!el) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) continue;
      const aria = (el.getAttribute("aria-label") || "").toLowerCase();
      const isPause =
        el.classList.contains("audio_playing") ||
        el.classList.contains("playing") ||
        el.classList.contains("player-controls__btn_pause") ||
        Boolean(el.closest(".audio_playing, .top_audio_player_playing")) ||
        aria.includes("пауза") ||
        aria.includes("pause");
      if (isPause && !${Boolean(allowToggleWhenPaused)}) {
        return { found: true, alreadyDone: true };
      }
      window.__astraLastTarget = el;
      const x = Math.round(rect.left + rect.width / 2);
      const y = Math.round(rect.top + rect.height / 2);
      const hit = document.elementFromPoint(x, y);
      const hitMatches = Boolean(hit && (hit === el || el.contains(hit) || hit.contains(el)));
      return { found: true, x, y, hitMatches };
    }
    return { found: false };
  }`;
}

async function waitForPagePlayerReady(tabId, service, timeoutMs = 8000) {
  if (!chrome.scripting) return false;
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    let tab;
    try {
      tab = await chrome.tabs.get(tabId);
    } catch {
      return false;
    }
    if (!tab) return false;
    if (tab.audible) return true;

    if (tab.status === "complete") {
      try {
        const results = await chrome.scripting.executeScript({
          target: { tabId },
          world: "MAIN",
          func: () => {
            const selectors = [
              ".audio_page_player_play",
              ".top_audio_player_play",
              '[class*="PlayerBar"] button',
              ".player-controls__btn_play",
              "#play-pause-button",
              'button[data-testid="control-button-playpause"]',
              '[data-testid="play-button"]',
              ".playControls__play",
              ".playControl",
              'button[aria-label*="Воспроизвести" i]',
              'button[aria-label*="Play" i]',
              ".audio_row_play_btn",
            ];
            return selectors.some((sel) => {
              const el = document.querySelector(sel);
              if (!el) return false;
              const r = el.getBoundingClientRect();
              return r.width > 0 && r.height > 0;
            });
          },
        });
        if (results && results[0] && results[0].result) return true;
      } catch {}
    }
    await sleep(250);
  }
  return false;
}

async function clickFirstVisibleInPage(tabId, selectors, textMatch = "") {
  if (!chrome.scripting) return false;
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      args: [selectors, textMatch],
      func: (sels, matchText) => {
        const needle = (matchText || "").toLowerCase().trim();
        for (const sel of sels) {
          const list = document.querySelectorAll(sel);
          for (const el of list) {
            const r = el.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0) continue;
            if (needle) {
              const txt = (
                (el.textContent || "") +
                " " +
                (el.getAttribute("aria-label") || "") +
                " " +
                (el.getAttribute("title") || "")
              ).toLowerCase();
              if (!txt.includes(needle)) continue;
            }
            el.scrollIntoView({ block: "center" });
            el.click();
            return true;
          }
        }
        return false;
      },
    });
    return Boolean(results && results[0] && results[0].result);
  } catch {
    return false;
  }
}

async function findAndOpenNamedPlaylist(tabId, service, query) {
  if (!chrome.scripting || !query) return false;
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    try {
      const results = await chrome.scripting.executeScript({
        target: { tabId },
        args: [service, query],
        func: (svc, q) => {
          const needle = q.toLowerCase().trim();
          const cardSelectors =
            svc === "vk"
              ? [
                  ".audio_pl_item2",
                  '[class*="Playlist"]',
                  'a[href*="playlist"]',
                  'a[href*="z=audio_playlist"]',
                ]
              : svc === "yandex"
              ? [
                  'a[href*="/playlists/"]',
                  '[class*="PlaylistCard"]',
                  ".playlist",
                ]
              : svc === "ytmusic"
              ? [
                  "ytmusic-two-row-item-renderer",
                  "ytmusic-responsive-list-item-renderer",
                  'a[href*="playlist?list="]',
                ]
              : svc === "spotify"
              ? [
                  '[data-testid="herocard-click-handler"]',
                  '[data-testid="rootlist-item"]',
                  'a[href*="/playlist/"]',
                  '[role="listitem"]',
                ]
              : [
                  'a[href*="/sets/"]',
                  ".soundList__item",
                  ".playableTile",
                ];

          for (const sel of cardSelectors) {
            const items = document.querySelectorAll(sel);
            for (const item of items) {
              const r = item.getBoundingClientRect();
              if (r.width <= 0 || r.height <= 0) continue;
              const text = (
                (item.textContent || "") +
                " " +
                (item.getAttribute("aria-label") || "") +
                " " +
                (item.getAttribute("title") || "")
              ).toLowerCase();
              if (!text.includes(needle)) continue;
              item.scrollIntoView({ block: "center" });
              const link = item.matches("a") ? item : item.querySelector("a[href]") || item;
              link.click();
              return true;
            }
          }
          return false;
        },
      });
      if (results && results[0] && results[0].result) return true;
    } catch {}
    await sleep(300);
  }
  return false;
}

function buildActionPlayExpr(service, action) {
  if (action === "wave") {
    const selectors =
      service === "vk"
        ? ['[class*="AudioMix"] button', '[class*="vkmix"] button', 'button[aria-label*="VK Микс"]', 'button[aria-label*="Микс"]']
        : service === "yandex"
        ? ['button[aria-label*="Моя волна"]', '[class*="Vibe"] button', '[class*="Wave"] button']
        : ['[data-testid="play-button"]', "#play-pause-button", ".playControls__play"];
    return `() => {
      const sels = ${JSON.stringify(selectors)};
      for (const sel of sels) {
        const el = document.querySelector(sel);
        if (!el) continue;
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        el.scrollIntoView({ block: "center" });
        const rr = el.getBoundingClientRect();
        window.__astraLastTarget = el;
        const x = Math.round(rr.left + rr.width / 2);
        const y = Math.round(rr.top + rr.height / 2);
        const hit = document.elementFromPoint(x, y);
        return { found: true, x, y, hitMatches: Boolean(hit && (hit === el || el.contains(hit) || hit.contains(el))) };
      }
      return (${buildFindMainPlayExpr(false)})();
    }`;
  }

  if (action === "liked" || action === "playlist" || action === "search") {
    const selectors =
      service === "vk"
        ? [
            '[role="dialog"] .audio_pl_snippet_play_btn',
            '[aria-modal="true"] .audio_pl_snippet_play_btn',
            '.box_layout .audio_pl_snippet_play_btn',
            '#box_layer .audio_pl_snippet_play_btn',
            '[role="dialog"] button[aria-label*="Слушать" i]',
            '[aria-modal="true"] button[aria-label*="Слушать" i]',
            '.box_layout button[aria-label*="Слушать" i]',
            '[role="dialog"] button[aria-label*="Воспроизвести" i]',
            '[aria-modal="true"] button[aria-label*="Воспроизвести" i]',
            '.box_layout button[aria-label*="Воспроизвести" i]',
            '[role="dialog"] button[aria-label*="Play" i]',
            '[aria-modal="true"] button[aria-label*="Play" i]',
            ".audio_pl_snippet_play_btn",
            'button[aria-label*="Слушать" i]',
            'button[aria-label*="Воспроизвести" i]',
          ]
        : service === "yandex"
        ? [
            '[class*="PlaylistHeader"] button[aria-label*="Воспроизвести"]',
            '[class*="PlaylistHeader"] button[aria-label*="Слушать"]',
            '[class*="PlaylistHeader"] button[aria-label*="Play"]',
            '[class*="PageHeader"] button[aria-label*="Воспроизвести"]',
            '[class*="PageHeader"] button[aria-label*="Слушать"]',
            '[class*="CommonTrack"] button',
            ".d-track__play",
            ".button-play",
            'main button[aria-label*="Воспроизвести"]',
            'main button[aria-label*="Play"]',
          ]
        : service === "ytmusic"
        ? [
            "ytmusic-responsive-header-renderer yt-button-renderer button",
            "ytmusic-detail-header-renderer yt-button-renderer button",
            "ytmusic-card-shelf-renderer yt-button-renderer button",
            "ytmusic-play-button-renderer",
            "#play-pause-button",
          ]
        : service === "spotify"
        ? [
            '[data-testid="action-bar-row"] [data-testid="play-button"]',
            '[data-testid="top-result-card"] [data-testid="play-button"]',
            '[data-testid="tracklist-row"] button[aria-label*="Play"]',
            '[data-testid="tracklist-row"] button[aria-label*="Воспроизвести"]',
            'main [data-testid="play-button"]',
            'button[data-testid="control-button-playpause"]',
          ]
        : [
            ".listenEngagement__playButton",
            ".soundTitle__playButton",
            ".soundList__item .sc-button-play",
            ".playableTile__playButton",
            ".playControls__play",
          ];

    return `() => {
      const isChromeChromeUi = (el) =>
        Boolean(
          el.closest(
            '#side_bar, #page_header, #top_nav, header, nav, [class*="LeftMenu" i], [class*="TopNav" i], .top_audio_player, #top_audio_player, .audio_page_player, [class*="AudioPlayer" i], [class*="PlayerBar" i]'
          )
        );
      const dialog = document.querySelector(
        '[role="dialog"], [aria-modal="true"], .box_layout, #box_layer .popup_box_container, [class*="AudioPlaylistModal" i], [class*="PlaylistModal" i]'
      );
      const containers = [
        dialog,
        document.querySelector('#page_body, #content, main, [role="main"], .audio_page_content') || document.body,
      ].filter(Boolean);
      for (const scope of containers) {
        const btns = scope.querySelectorAll('button, [role="button"], a');
        for (const btn of btns) {
          if (isChromeChromeUi(btn)) continue;
          const r = btn.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const txt = ((btn.innerText || btn.textContent || "") + " " + (btn.getAttribute("aria-label") || ""))
            .toLowerCase()
            .replace(/\\s+/g, " ")
            .trim();
          if (!txt || txt.includes("vk микс") || txt.includes("vk mix") || txt.includes("микс по")) continue;
          if (
            txt === "слушать" ||
            txt === "слушать всё" ||
            txt === "слушать все" ||
            txt === "воспроизвести" ||
            txt === "play" ||
            txt === "play all" ||
            txt.startsWith("слушать ") ||
            txt.includes("воспроизвести")
          ) {
            btn.scrollIntoView({ block: "center", behavior: "instant" });
            const rr = btn.getBoundingClientRect();
            window.__astraLastTarget = btn;
            const x = Math.round(rr.left + rr.width / 2);
            const y = Math.round(rr.top + rr.height / 2);
            const hit = document.elementFromPoint(x, y);
            return { found: true, nonToggle: true, x, y, hitMatches: Boolean(hit && (hit === btn || btn.contains(hit) || hit.contains(btn))) };
          }
        }
      }
      const sels = ${JSON.stringify(selectors)};
      for (const sel of sels) {
        const list = document.querySelectorAll(sel);
        for (const el of list) {
          if (isChromeChromeUi(el)) continue;
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          const label = ((el.textContent || "") + " " + (el.getAttribute("aria-label") || "")).toLowerCase();
          if (label.includes("vk микс") || label.includes("vk mix")) continue;
          el.scrollIntoView({ block: "center", behavior: "instant" });
          const rr = el.getBoundingClientRect();
          window.__astraLastTarget = el;
          const x = Math.round(rr.left + rr.width / 2);
          const y = Math.round(rr.top + rr.height / 2);
          const hit = document.elementFromPoint(x, y);
          return { found: true, x, y, hitMatches: Boolean(hit && (hit === el || el.contains(hit) || hit.contains(el))) };
        }
      }
      if (${JSON.stringify(service)} === "vk" && dialog) {
        const dr = dialog.getBoundingClientRect();
        const actionBtns = Array.from(dialog.querySelectorAll('button, [role="button"]')).filter((btn) => {
          const r = btn.getBoundingClientRect();
          if (r.width < 28 || r.height < 24 || r.width > 240 || r.height > 72) return false;
          if (r.width < 46 && r.top - dr.top < 72 && dr.right - r.right < 90) return false;
          const label = (
            (btn.textContent || "") +
            " " +
            (btn.getAttribute("aria-label") || "") +
            " " +
            (btn.getAttribute("title") || "") +
            " " +
            (typeof btn.className === "string" ? btn.className : "")
          ).toLowerCase();
          if (
            label.includes("закрыт") ||
            label.includes("close") ||
            label.includes("ещё") ||
            label.includes("еще") ||
            label.includes("more") ||
            label.includes("действ") ||
            label.includes("поделит") ||
            label.includes("share") ||
            label.includes("перемеш") ||
            label.includes("shuffle") ||
            label.includes("добав") ||
            label.includes("add") ||
            label.includes("микс") ||
            label.includes("mix") ||
            label.includes("показать все")
          ) {
            return false;
          }
          return Boolean(btn.querySelector("svg")) || label.includes("слушать") || label.includes("play");
        });
        if (actionBtns.length > 0) {
          actionBtns.sort((a, b) => {
            const ra = a.getBoundingClientRect();
            const rb = b.getBoundingClientRect();
            const aWide = ra.width >= 48 ? 0 : 1;
            const bWide = rb.width >= 48 ? 0 : 1;
            if (aWide !== bWide) return aWide - bWide;
            return Math.abs(ra.top - rb.top) < 16 ? ra.left - rb.left : ra.top - rb.top;
          });
          const btn = actionBtns[0];
          btn.scrollIntoView({ block: "center", behavior: "instant" });
          const rr = btn.getBoundingClientRect();
          window.__astraLastTarget = btn;
          const x = Math.round(rr.left + rr.width / 2);
          const y = Math.round(rr.top + rr.height / 2);
          const hit = document.elementFromPoint(x, y);
          return { found: true, x, y, hitMatches: Boolean(hit && (hit === btn || btn.contains(hit) || hit.contains(btn))) };
        }
      }
      if (${JSON.stringify(service)} === "vk") {
        const dialogOrList = dialog || document.querySelector('.audio_section_search, .CatalogBlock__content');
        const locStr = location.pathname + location.search;
        const allowRows = Boolean(dialogOrList) || locStr.includes("/audios") || locStr.includes("section=") || locStr.includes("q=") || locStr.includes("z=audio_playlist");
        if (allowRows) {
          const rowPlaySelectors = [
            '[role="dialog"] .audio_row_play_btn',
            '.box_layout .audio_row_play_btn',
            ".audio_row_play_btn",
            ".audio_row__play_btn",
            '[data-testid*="audio-row" i] button',
            ".audio_row .audio_row_cover",
          ];
          for (const rsel of rowPlaySelectors) {
            for (const el of document.querySelectorAll(rsel)) {
              if (isChromeChromeUi(el)) continue;
              const rr = el.getBoundingClientRect();
              if (rr.width <= 0 || rr.height <= 0) continue;
              el.scrollIntoView({ block: "center", behavior: "instant" });
              const r2 = el.getBoundingClientRect();
              window.__astraLastTarget = el;
              const x = Math.round(r2.left + r2.width / 2);
              const y = Math.round(r2.top + r2.height / 2);
              const hit = document.elementFromPoint(x, y);
              return { found: true, x, y, hitMatches: Boolean(hit && (hit === el || el.contains(hit) || hit.contains(el))) };
            }
          }
        }
      }
      return ${action === "liked" ? `(${buildFindMainPlayExpr(false)})()` : `{ found: false }`};
    }`;
  }

  return buildFindMainPlayExpr(false);
}

async function waitForContentElement(tabId, service, action, timeoutMs = 7000) {
  if (!chrome.scripting) return false;
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    let tab;
    try {
      tab = await chrome.tabs.get(tabId);
    } catch {
      return false;
    }
    if (!tab) return false;
    if (tab.status === "complete") {
      try {
        const res = await chrome.scripting.executeScript({
          target: { tabId },
          world: "MAIN",
          args: [service, action],
          func: (svc, act) => {
            if (act === "open") return true;
            const check =
              svc === "vk"
                ? '.audio_row, .audio_pl_item2, .audio_page_player_play, [class*="AudioMix"], [class*="AudioPlayer"], button[aria-label*="Воспроизвести" i]'
                : svc === "yandex"
                ? "[class*='Track'], [class*='Playlist'], [class*='Vibe'], .d-track, [class*='PlayerBar']"
                : svc === "ytmusic"
                ? "ytmusic-responsive-list-item-renderer, ytmusic-play-button-renderer, #play-pause-button"
                : svc === "spotify"
                ? '[data-testid="play-button"], [data-testid="tracklist-row"], [data-testid="control-button-playpause"]'
                : ".soundList__item, .soundTitle__playButton, .playControls__play";
            return Boolean(document.querySelector(check));
          },
        });
        if (res && res[0] && res[0].result) return true;
      } catch {}
    }
    await sleep(250);
  }
  return false;
}

async function prepareContextPage(tabId, service, action, query) {
  if (action === "liked") {
    if (service === "vk") {
      await clickFirstVisibleInPage(tabId, ['a[href*="section=all"]', 'a[href*="/audios"]', 'button, a, [role="tab"]'], "моя музыка");
      await sleep(1100);
    } else if (service === "yandex") {
      await clickFirstVisibleInPage(tabId, ['a[href*="/playlists/3"]', 'a[href*="/collection/likes"]', 'a, button'], "мне нравится");
      await sleep(1100);
    }
    return;
  }

  if (action === "playlist") {
    if (service === "vk") {
      if (query) {
        const openedOnHome = await findAndOpenNamedPlaylist(tabId, service, query, 1800);
        if (openedOnHome) {
          await sleep(1200);
          return;
        }
      }
      await clickFirstVisibleInPage(tabId, ['a[href*="section=all"]', 'a[href*="/audios"]', 'button, a, [role="tab"]'], "моя музыка");
      await sleep(1100);
      if (query) {
        const openedInMyMusic = await findAndOpenNamedPlaylist(tabId, service, query, 2400);
        if (openedInMyMusic) {
          await sleep(1200);
          return;
        }
      } else {
        return;
      }
    } else if (query) {
      const opened = await findAndOpenNamedPlaylist(tabId, service, query, 3000);
      if (opened) {
        await sleep(1100);
        return;
      }
    }

    if (query) {
      const searchUrl = PLAYLIST_SEARCH_URLS[service] ? PLAYLIST_SEARCH_URLS[service](query) : "";
      if (searchUrl) {
        await navigateMusicTab(tabId, { url: searchUrl });
        await waitForTabComplete(tabId, 12000);
        await sleep(1100);
        await findAndOpenNamedPlaylist(tabId, service, query, 2500);
        await sleep(1000);
      }
    }
  }
}

async function findServiceTabId(service, preferredTabId = null) {
  if (preferredTabId != null) {
    try {
      const existing = await chrome.tabs.get(preferredTabId);
      if (existing && existing.id != null && isServicePage(existing)) return existing.id;
    } catch {}
  }
  const targetSite = Object.hasOwn(SERVICE_TO_SITE, service) ? SERVICE_TO_SITE[service] : null;
  if (targetSite) {
    const tabs = await chrome.tabs.query({});
    const found = tabs.find((t) => {
      const info = detectSiteFromUrl(t.url);
      return info && info.site === targetSite && isLikelyMusicTab(t, info);
    });
    if (found && found.id != null) return found.id;
  }
  return null;
}

async function handleScanPage(payload) {
  const reqId = payload && payload.reqId ? String(payload.reqId) : "";
  if (!reqId) return;
  const service = (payload && payload.service) || "vk";
  const query = (payload && payload.query) || "";
  const limit = Math.max(1, Math.min(20, Number(payload && payload.limit) || 10));
  const tabId = await findServiceTabId(service, payload ? payload.tabId : null);
  if (tabId == null || !chrome.scripting || !(await isMusicTab(tabId, service))) {
    sendFrame(`SCAN_RESULT ${reqId} []`);
    return;
  }

  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      args: [service, query, limit],
      func: (svc, rawQuery, maxItems) => {
        const norm = (s) =>
          String(s || "")
            .toLowerCase()
            .replace(/ё/g, "е")
            .replace(/\s+/g, " ")
            .trim();

        const isIgnored = (el) =>
          Boolean(
            el.closest(
              '#side_bar, #page_header, header, nav, [class*="LeftMenu" i], [class*="TopNav" i], .top_audio_player, .audio_page_player, [class*="AudioPlayer" i], [class*="PlayerBar" i]'
            )
          );

        const root =
          document.querySelector('#page_body, #content, main, [role="main"], .audio_page_content') ||
          document.body;

        const seen = new Set();
        const found = [];

        const pushItem = (title, subtitle, kind) => {
          const clean = String(title || "").replace(/\s+/g, " ").trim();
          if (!clean || clean.length < 2 || clean.length > 90) return;
          const key = norm(clean);
          if (!key || seen.has(key)) return;
          if (/^(подключить|настроить|показать все|смотреть все|главная|обзор|обновления|радио|профиль|лента|мессенджер|друзья|сообщества|фото|музыка|видео|клипы|игры|сервисы|маркет|закладки|файлы|реклама|помощь)$/.test(key)) {
            return;
          }
          seen.add(key);
          found.push({ title: clean, subtitle: String(subtitle || "").trim(), kind });
        };

        const cardSelectors =
          svc === "vk"
            ? [
                '[class*="AudioMix" i]',
                '[class*="vkmix" i]',
                ".audio_pl_item2",
                '[class*="Playlist" i]',
                '[class*="audio_pl" i]',
                '[class*="Mix" i]',
                '[class*="Genre" i]',
                'a[href*="playlist" i]',
                'a[href*="audio_playlist" i]',
                'a[href*="section=recoms" i]',
                'a[href*="section="]',
              ]
            : svc === "yandex"
            ? [
                '[class*="Vibe" i]',
                '[class*="PlaylistCard" i]',
                'a[href*="/playlists/"]',
                '[class*="Mix" i]',
                ".playlist",
              ]
            : svc === "ytmusic"
            ? [
                "ytmusic-two-row-item-renderer",
                "ytmusic-responsive-list-item-renderer",
                'a[href*="playlist?list="]',
              ]
            : svc === "spotify"
            ? [
                '[data-testid="herocard-click-handler"]',
                '[data-testid="rootlist-item"]',
                '[data-testid="shortcuts-item"]',
                'a[href*="/playlist/"]',
              ]
            : ['a[href*="/sets/"]', ".playableTile", ".soundList__item"];

        for (const sel of cardSelectors) {
          for (const el of root.querySelectorAll(sel)) {
            if (isIgnored(el)) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 40 || r.height < 24 || r.width > 1200 || r.height > 600) continue;
            const lines = (el.innerText || el.textContent || "")
              .split(/\n+/)
              .map((l) => l.trim())
              .filter(Boolean);
            if (!lines.length) continue;
            const title = lines[0];
            const subtitle = lines[1] || "";
            const kind = /микс|mix|волн|vibe|радио|radio/i.test(title) ? "wave" : "playlist";
            pushItem(title, subtitle, kind);
          }
        }

        if (found.length < 6) {
          for (const el of root.querySelectorAll('a[href], button, [role="button"], [role="link"]')) {
            if (isIgnored(el)) continue;
            const r = el.getBoundingClientRect();
            if (r.width < 80 || r.height < 32 || r.width > 1200 || r.height > 450) continue;
            const lines = (el.innerText || el.textContent || "")
              .split(/\n+/)
              .map((l) => l.trim())
              .filter(Boolean);
            if (!lines.length) continue;
            const title = lines[0];
            const subtitle = lines[1] || "";
            const kind = /микс|mix|волн|vibe|радио|radio/i.test(title) ? "wave" : "playlist";
            pushItem(title, subtitle, kind);
          }
        }

        const needle = norm(rawQuery);
        if (needle) {
          found.sort((a, b) => {
            const na = norm(a.title);
            const nb = norm(b.title);
            const score = (n) => (n === needle ? 3 : n.startsWith(needle) ? 2 : n.includes(needle) ? 1 : 0);
            return score(nb) - score(na);
          });
          const filtered = found.filter((x) => norm(x.title + " " + x.subtitle).includes(needle));
          if (filtered.length) return filtered.slice(0, maxItems);
        }
        return found.slice(0, maxItems);
      },
    });
    const list = results && results[0] && Array.isArray(results[0].result) ? results[0].result : [];
    sendFrame(`SCAN_RESULT ${reqId} ${JSON.stringify(list)}`);
  } catch {
    sendFrame(`SCAN_RESULT ${reqId} []`);
  }
}

async function trustedHoverAndClickCard(tabId, variants) {
  if (!chrome.debugger || !variants || !variants.length) return { ok: false, directPlay: false, openedCard: false };
  if (!(await isMusicTab(tabId))) return { ok: false, directPlay: false, openedCard: false };
  const target = { tabId };
  try {
    await attachDebugger(target);
  } catch {
    return { ok: false, directPlay: false, openedCard: false };
  }

  try {
    await enableBackgroundFocus(target);
    await sleep(60);
    const locateRes = await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
      userGesture: true,
      returnByValue: true,
      expression: `(() => {
        try {
          const AC = window.AudioContext || window.webkitAudioContext;
          if (AC) { const ctx = new AC(); ctx.resume().then(() => ctx.close()).catch(() => {}); }
        } catch {}

        const norm = (s) => String(s || "").toLowerCase().replace(/ё/g, "е").replace(/\\s+/g, " ").trim();
        const variants = ${JSON.stringify(variants)}.map(norm).filter(Boolean);
        if (!variants.length) return { found: false };

        const isIgnored = (el) =>
          Boolean(
            el.closest(
              '#side_bar, #page_header, header, nav, [class*="LeftMenu" i], [class*="TopNav" i], .top_audio_player, .audio_page_player, [class*="AudioPlayer" i], [class*="PlayerBar" i]'
            )
          );

        const root =
          document.querySelector('#page_body, #content, main, [role="main"], .audio_page_content') ||
          document.body;

        let bestEl = null;
        let bestScore = -1;
        let bestArea = Infinity;

        const candidates = root.querySelectorAll(
          'a, button, [role="button"], [role="link"], h1, h2, h3, h4, span, div, p'
        );

        for (const el of candidates) {
          if (isIgnored(el)) continue;
          const r = el.getBoundingClientRect();
          if (r.width < 16 || r.height < 12 || r.width > 1200 || r.height > 550) continue;
          const raw = (el.innerText || el.textContent || "").trim();
          const aria = el.getAttribute("aria-label") || "";
          const titleAttr = el.getAttribute("title") || "";
          const combined = norm(raw + " " + aria + " " + titleAttr);
          if (!combined || combined.length > 220) continue;

          const firstLine = norm((raw.split(/\\n+/)[0] || ""));
          let score = -1;
          for (const v of variants) {
            if (firstLine === v || combined === v) score = Math.max(score, 4);
            else if (firstLine.startsWith(v) || norm(aria) === v) score = Math.max(score, 3);
            else if (firstLine.includes(v)) score = Math.max(score, 2);
            else if (combined.includes(v)) score = Math.max(score, 1);
          }
          if (score < 0) continue;

          const area = r.width * r.height;
          if (score > bestScore || (score === bestScore && area < bestArea)) {
            bestScore = score;
            bestArea = area;
            bestEl = el;
          }
        }

        if (!bestEl) return { found: false };

        const findPlayButtonsIn = (container) => {
          const playCandidates = container.querySelectorAll(
            'button, [role="button"], [data-testid*="play" i], [class*="play" i], .audio_pl_snippet_play_btn, .audio_pl__play_btn, .audio_row_play_btn, .audio_row_cover'
          );
          const matched = [];
          const cr = container.getBoundingClientRect();
          for (const btn of playCandidates) {
            const cls = typeof btn.className === "string" ? btn.className.toLowerCase() : "";
            if (cls.includes("playlist") || cls.includes("player") || cls.includes("playable") || cls.includes("display")) {
              if (!btn.matches('button, [role="button"], [data-testid*="play" i]')) continue;
            }
            const br = btn.getBoundingClientRect();
            if (br.width < 16 || br.height < 16) continue;
            const text = (btn.textContent || "").toLowerCase();
            const aria = (btn.getAttribute("aria-label") || "").toLowerCase();
            const label = text + " " + aria + " " + cls;
            if (
              label.includes("настро") ||
              label.includes("menu") ||
              label.includes("more") ||
              label.includes("ещё") ||
              label.includes("еще") ||
              label.includes("подключ") ||
              label.includes("закрыт") ||
              label.includes("close") ||
              label.includes("добав") ||
              label.includes("add") ||
              label.includes("лайк") ||
              label.includes("like") ||
              label.includes("поделит") ||
              label.includes("share") ||
              label.includes("explicit")
            ) {
              continue;
            }
            const isBottomLeftBadge =
              cr.width > 120 &&
              cr.height > 120 &&
              br.width <= 36 &&
              br.height <= 36 &&
              br.left - cr.left < 40 &&
              cr.bottom - br.bottom < 40;
            if (isBottomLeftBadge) continue;
            const isExplicitPlay =
              aria.includes("play") ||
              aria.includes("слушать") ||
              aria.includes("воспроизвест") ||
              text.includes("слушать") ||
              cls.includes("play_btn") ||
              cls.includes("playbtn") ||
              cls.includes("playbutton") ||
              cls.includes("audio_row_cover") ||
              Boolean(btn.querySelector("svg"));
            if (isExplicitPlay) {
              matched.push(btn);
            }
          }
          return matched;
        };

        let card = bestEl;
        let interactiveCard = null;
        let interactiveWidth = 0;
        let playCard = null;
        let cur = bestEl;
        for (let depth = 0; depth < 7 && cur && cur !== root; depth++) {
          const r = cur.getBoundingClientRect();
          if (r.width > 1200 || r.height > 520) break;
          if (interactiveCard && r.width > interactiveWidth * 1.4) break;
          if (depth > 0 && cur.querySelectorAll("a[href]").length > 1) {
            const isTrackRow =
              r.height <= 96 ||
              cur.matches('.audio_row, [data-testid*="audio" i], [role="row"], [role="listitem"]');
            if (!isTrackRow) break;
          }
          if (!interactiveCard && cur.matches('a[href], button, [role="button"], [role="link"]')) {
            interactiveCard = cur;
            interactiveWidth = r.width;
          }
          const plays = findPlayButtonsIn(cur);
          if (plays.length === 1) {
            playCard = cur;
            break;
          }
          if (plays.length > 1) break;
          cur = cur.parentElement;
        }
        card = playCard || interactiveCard || bestEl;

        card.scrollIntoView({ block: "center", behavior: "instant" });
        const cr = card.getBoundingClientRect();
        const opts = { bubbles: true, cancelable: true, view: window, clientX: Math.round(cr.left + cr.width / 2), clientY: Math.round(cr.top + cr.height / 2) };
        for (const node of [card, bestEl]) {
          try { node.dispatchEvent(new PointerEvent("pointerover", opts)); } catch {}
          try { node.dispatchEvent(new PointerEvent("pointerenter", { ...opts, bubbles: false })); } catch {}
          try { node.dispatchEvent(new MouseEvent("mouseover", opts)); } catch {}
          try { node.dispatchEvent(new MouseEvent("mouseenter", { ...opts, bubbles: false })); } catch {}
        }
        window.__astraMatchedCard = card;
        return {
          found: true,
          x: Math.round(cr.left + cr.width / 2),
          y: Math.round(cr.top + cr.height / 2),
        };
      })()`,
    });

    const loc = locateRes && locateRes.result ? locateRes.result.value : null;
    if (!loc || !loc.found) {
      return { ok: false, directPlay: false, openedCard: false };
    }

    await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
      type: "mouseMoved",
      x: loc.x,
      y: loc.y,
    }).catch(() => {});
    await sleep(180);

    const clickTargetRes = await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
      userGesture: true,
      returnByValue: true,
      expression: `(() => {
        const card = window.__astraMatchedCard;
        if (!card) return { found: false };
        card.scrollIntoView({ block: "center", behavior: "instant" });
        const cr = card.getBoundingClientRect();

        const playCandidates = card.querySelectorAll(
          'button, [role="button"], [data-testid*="play" i], [class*="play" i], .audio_pl_snippet_play_btn, .audio_pl__play_btn, .audio_row_play_btn, .audio_row_cover, svg'
        );
        let playBtn = null;
        for (const rawEl of playCandidates) {
          const btn = rawEl.tagName && rawEl.tagName.toLowerCase() === "svg"
            ? rawEl.closest('button, [role="button"], [class*="play" i], div, span') || rawEl
            : rawEl;
          const r = btn.getBoundingClientRect();
          if (r.width < 18 || r.height < 18 || r.width > cr.width * 0.9 || r.height > cr.height * 0.9) continue;
          const cls = typeof btn.className === "string" ? btn.className.toLowerCase() : "";
          const text = (btn.textContent || "").toLowerCase();
          const aria = (btn.getAttribute("aria-label") || "").toLowerCase();
          const label = text + " " + aria + " " + cls;
          if (
            label.includes("настро") ||
            label.includes("menu") ||
            label.includes("more") ||
            label.includes("ещё") ||
            label.includes("еще") ||
            label.includes("подключ") ||
            label.includes("закрыт") ||
            label.includes("close") ||
            label.includes("добав") ||
            label.includes("add") ||
            label.includes("лайк") ||
            label.includes("like") ||
            label.includes("поделит") ||
            label.includes("share") ||
            label.includes("explicit")
          ) {
            continue;
          }
          const isBottomLeftBadge =
            cr.width > 120 &&
            cr.height > 120 &&
            r.width <= 36 &&
            r.height <= 36 &&
            r.left - cr.left < 40 &&
            cr.bottom - r.bottom < 40;
          if (isBottomLeftBadge) continue;
          const isCenterCardOverlay =
            rawEl.tagName.toLowerCase() === "svg" &&
            cr.height > 110 &&
            r.left > cr.left + cr.width * 0.2 &&
            r.right < cr.right - cr.width * 0.2;
          if (
            aria.includes("play") ||
            aria.includes("слушать") ||
            aria.includes("воспроизвест") ||
            text.includes("слушать") ||
            cls.includes("play_btn") ||
            cls.includes("playbtn") ||
            cls.includes("playbutton") ||
            cls.includes("audio_row_cover") ||
            isCenterCardOverlay
          ) {
            playBtn = btn;
            break;
          }
        }

        const clickEl = playBtn || (card.matches("a[href], button") ? card : card.querySelector("a[href]") || card);
        const isPlayTrigger = Boolean(
          playBtn &&
            (playBtn.matches('button, [role="button"], [data-testid*="play" i], .audio_pl_snippet_play_btn, .audio_pl__play_btn, .audio_row_play_btn') ||
              (playBtn.className && /play_btn|playbtn|playbutton|audio_row_cover/i.test(String(playBtn.className))))
        );
        const r = clickEl.getBoundingClientRect();
        const x = Math.round(r.left + r.width / 2);
        const y = Math.round(r.top + r.height / 2);
        const hit = document.elementFromPoint(x, y);
        const insideCard = x >= cr.left && x <= cr.right && y >= cr.top && y <= cr.bottom;
        const hitMatches = Boolean(
          insideCard &&
            hit &&
            (hit === clickEl || clickEl.contains(hit) || hit.contains(clickEl) || card.contains(hit))
        );
        window.__astraLastTarget = clickEl;
        window.__astraLastCard = card;
        return {
          found: true,
          directPlay: isPlayTrigger || Boolean(playBtn),
          x,
          y,
          hitMatches,
          beforeUrl: location.href,
        };
      })()`,
    });

    const ct = clickTargetRes && clickTargetRes.result ? clickTargetRes.result.value : null;
    if (!ct || !ct.found) {
      return { ok: false, directPlay: false, openedCard: false };
    }

    if (typeof ct.x === "number" && typeof ct.y === "number" && ct.x > 0 && ct.y > 0) {
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mouseMoved",
        x: ct.x,
        y: ct.y,
      });
      await sleep(50);
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mousePressed",
        x: ct.x,
        y: ct.y,
        button: "left",
        clickCount: 1,
      });
      await chrome.debugger.sendCommand(target, "Input.dispatchMouseEvent", {
        type: "mouseReleased",
        x: ct.x,
        y: ct.y,
        button: "left",
        clickCount: 1,
      });
    } else {
      await chrome.debugger.sendCommand(target, "Runtime.evaluate", {
        expression: `(() => {
          const el = window.__astraLastTarget;
          if (el) el.click();
          return Boolean(el);
        })()`,
        userGesture: true,
        returnByValue: true,
      });
    }

    await sleep(220);
    return { ok: true, directPlay: ct.directPlay, openedCard: !ct.directPlay, beforeUrl: ct.beforeUrl };
  } catch {
    return { ok: false, directPlay: false, openedCard: false };
  } finally {
    await disableBackgroundFocus(target);
    await detachDebugger(target);
  }
}

async function waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, timeoutMs = 2600) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (!tab) return false;
      const stateResp = await sendMessageWithInject(tabId, { type: "REQUEST_STATE" });
      if (stateResp && stateResp.stateData) {
        const sd = tab.audible ? { ...stateResp.stateData, state: 0 } : stateResp.stateData;
        upsertPlayer(tabId, sd);
      }
      const p = players.get(tabId);
      const nowTrack = p ? `${p.title || ""}|${p.artist || ""}` : "";
      if (beforeTrack && nowTrack && nowTrack !== beforeTrack) {
        return true;
      }
      if (!wasAudible && (tab.audible || (p && p.state === 0))) {
        return true;
      }
    } catch {
      return false;
    }
    await sleep(160);
  }
  return false;
}

async function runPlayAction(payload) {
  const service = payload.service || "vk";
  if (!Object.hasOwn(SERVICE_TO_SITE, service)) return null;
  const action = payload.action || "open";
  const query = payload.query || "";
  if (payload.url && detectSiteFromUrl(payload.url)?.service !== service) return null;
  const url = payload.url || "https://vk.ru/music";

  let previousTabId = null;
  try {
    const [activeTab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    if (activeTab && activeTab.id != null) {
      previousTabId = activeTab.id;
    }
  } catch {}

  let tabId = await findServiceTabId(service, payload.tabId ?? null);

  let navigated = false;
  // A tab opened for this request stays in front: the person sees what plays. Only a tab that
  // was already open in the background gives the front back.
  let openedForRequest = false;
  let beforeTrack = "";
  let wasAudible = false;

  if (tabId == null) {
    const tab = await chrome.tabs.create({ url, active: true });
    if (!tab || tab.id == null) return;
    tabId = tab.id;
    chrome.tabs.update(tabId, { autoDiscardable: false }).catch(() => {});
    navigated = true;
    openedForRequest = true;
  } else {
    const currentTab = await chrome.tabs.get(tabId).catch(() => null);
    wasAudible = Boolean(currentTab && currentTab.audible);
    const prevPlayer = players.get(tabId);
    beforeTrack = prevPlayer ? `${prevPlayer.title || ""}|${prevPlayer.artist || ""}` : "";

    if (currentTab && currentTab.discarded) {
      await chrome.tabs.reload(tabId);
      navigated = true;
    }
    const alreadyOnService = Boolean(currentTab && detectSiteFromUrl(currentTab.url)?.service === service);
    const shouldNavigate =
      !alreadyOnService ||
      (action === "liked" && service !== "vk") ||
      (action === "open" && !alreadyOnService);

    if (shouldNavigate) {
      await navigateMusicTab(tabId, { url, active: true });
      navigated = true;
    } else if (currentTab && !currentTab.active) {
      await chrome.tabs.update(tabId, { active: true });
      await sleep(180);
    }
  }

  try {
    if (navigated) {
      const completed = await waitForTabComplete(tabId, 12000);
      if (!completed) return;
    }

    if (action === "artist" && query) {
      // Astra sends the site's artist search; from it, the artist's own page.
      if (!navigated) {
        await navigateMusicTab(tabId, { url, active: true });
        if (!(await waitForTabComplete(tabId, 12000))) return;
      }
      await waitForContentElement(tabId, service, "search", 6000);
      await sleep(service === "vk" ? 700 : 500);
      const artistPage = await findArtistPage(tabId, service, query);
      if (artistPage) {
        await navigateMusicTab(tabId, { url: artistPage });
        if (!(await waitForTabComplete(tabId, 12000))) return;
        await waitForPagePlayerReady(tabId, service, 8000);
        await sleep(service === "vk" ? 900 : 600);
      }
      let clicked = { ok: false };
      if (payload.kind === "wave") clicked = await trustedClickByEvaluator(tabId, buildArtistRadioExpr());
      if (!clicked.ok) clicked = await trustedClickByEvaluator(tabId, buildActionPlayExpr(service, "playlist"));
      if (!clicked.ok) await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(false));
      await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 3500);
      return;
    }

    if (action === "open") {
      const ready = await waitForPagePlayerReady(tabId, service, 8000);
      if (!ready) return;
      await sleep(service === "vk" ? 900 : 500);
      const first = await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(false));
      if (!first.ok) {
        await sendMessageWithInject(tabId, { type: "COMMAND", command: "0", arg: "0" });
      }
      if (await waitUntilAudible(tabId, 3200)) {
        const stateResp = await sendMessageWithInject(tabId, { type: "REQUEST_STATE" });
        if (stateResp && stateResp.stateData) upsertPlayer(tabId, stateResp.stateData);
        return;
      }
      await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(true));
      await sleep(450);
      await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(false));
      await waitUntilAudible(tabId, 2600);
      return;
    }

    await waitForContentElement(tabId, service, action, 5000);
    await sleep(navigated ? (service === "vk" ? 450 : 350) : 120);

    if (action === "wave") {
      const variants =
        service === "vk"
          ? ["слушать vk микс", "vk микс", "вк микс", query].filter(Boolean)
          : service === "yandex"
          ? ["моя волна", "my vibe", query].filter(Boolean)
          : [query || "mix"].filter(Boolean);
      let cardRes = await trustedHoverAndClickCard(tabId, variants);
      if (!cardRes.ok && service === "vk") {
        await clickFirstVisibleInPage(tabId, ['a[href*="/music"]', 'button, a, [role="tab"]'], "главная");
        await sleep(900);
        cardRes = await trustedHoverAndClickCard(tabId, variants);
      }
      if (cardRes.ok) {
        await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 3500);
        return;
      }
      await trustedClickByEvaluator(tabId, buildActionPlayExpr(service, "wave"));
      await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 2600);
      return;
    }

    if (action === "liked") {
      if (navigated) {
        await waitForPagePlayerReady(tabId, service, 8000);
        await sleep(service === "vk" ? 700 : 400);
      } else {
        await prepareContextPage(tabId, service, "liked", "");
      }
      const likedClick = await trustedClickByEvaluator(tabId, buildActionPlayExpr(service, "liked"));
      if (!likedClick.ok) {
        await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(false));
      }
      if (await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 3200)) {
        return;
      }
      if (navigated) {
        await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(true));
        await sleep(450);
        await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(false));
        await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 2600);
      }
      return;
    }

    if ((action === "playlist" || action === "search") && query) {
      const finishMatchedCard = async (cardRes) => {
        const checkViewOpened = async () => {
          const navState = await chrome.scripting.executeScript({
            target: { tabId },
            args: [cardRes.beforeUrl || ""],
            func: (prevUrl) => {
              const hasDialog = Boolean(
                document.querySelector('[role="dialog"], [aria-modal="true"], .box_layout, #box_layer .popup_box_container')
              );
              const urlChanged = prevUrl && location.href !== prevUrl;
              const onDetailPage = /z=audio_playlist|\/audio[-_0-9]/i.test(location.pathname + location.search);
              return hasDialog || urlChanged || onDetailPage;
            },
          }).catch(() => null);
          return Boolean(navState && navState[0] && navState[0].result);
        };

        let openedNewView = false;
        if (cardRes.directPlay) {
          const raceDeadline = Date.now() + 2200;
          while (Date.now() < raceDeadline) {
            const tab = await chrome.tabs.get(tabId).catch(() => null);
            const stateResp = await sendMessageWithInject(tabId, { type: "REQUEST_STATE" });
            if (stateResp && stateResp.stateData) {
              const sd = tab && tab.audible ? { ...stateResp.stateData, state: 0 } : stateResp.stateData;
              upsertPlayer(tabId, sd);
            }
            const p = players.get(tabId);
            const nowTrack = p ? `${p.title || ""}|${p.artist || ""}` : "";
            if ((beforeTrack && nowTrack && nowTrack !== beforeTrack) || (!wasAudible && tab && tab.audible)) {
              return true;
            }
            if (await checkViewOpened()) {
              openedNewView = true;
              break;
            }
            await sleep(160);
          }
          if (!openedNewView) {
            await chrome.scripting.executeScript({
              target: { tabId },
              func: () => {
                const card = window.__astraLastCard;
                if (!card) return false;
                const link = card.matches("a[href]") ? card : card.querySelector("a[href]");
                if (link) {
                  link.click();
                  return true;
                }
                return false;
              },
            }).catch(() => {});
          }
        }

        if (!openedNewView) {
          const viewDeadline = Date.now() + 2600;
          while (Date.now() < viewDeadline) {
            if (await checkViewOpened()) {
              openedNewView = true;
              break;
            }
            await sleep(150);
          }
        }
        if (!openedNewView) {
          return false;
        }

        const playExpr = buildActionPlayExpr(service, action);
        const clickDeadline = Date.now() + 4500;
        while (Date.now() < clickDeadline) {
          const clicked = await trustedClickByEvaluator(tabId, playExpr);
          if (clicked.ok) {
            if (await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 2600)) {
              return true;
            }
          }
          await sleep(200);
        }
        return false;
      };

      const onCurrentPage = await trustedHoverAndClickCard(tabId, [query]);
      if (onCurrentPage.ok) {
        await finishMatchedCard(onCurrentPage);
        return;
      }

      if (service === "vk" && action === "playlist") {
        await clickFirstVisibleInPage(tabId, ['a[href*="/music"]', 'button, a, [role="tab"]'], "главная");
        await sleep(500);
        const onHome = await trustedHoverAndClickCard(tabId, [query]);
        if (onHome.ok) {
          await finishMatchedCard(onHome);
          return;
        }

        await clickFirstVisibleInPage(tabId, ['a[href*="section=all"]', 'a[href*="/audios"]', 'button, a, [role="tab"]'], "моя музыка");
        await sleep(600);
        const inMyMusic = await trustedHoverAndClickCard(tabId, [query]);
        if (inMyMusic.ok) {
          await finishMatchedCard(inMyMusic);
          return;
        }
      }

      const fallbackUrl =
        action === "playlist" && PLAYLIST_SEARCH_URLS[service]
          ? PLAYLIST_SEARCH_URLS[service](query)
          : url;
      if (fallbackUrl) {
        await navigateMusicTab(tabId, { url: fallbackUrl, active: true });
        await waitForTabComplete(tabId, 10000);
        await waitForContentElement(tabId, service, action, 4500);
        await sleep(350);
        const foundInSearch = await trustedHoverAndClickCard(tabId, [query]);
        if (foundInSearch.ok) {
          await finishMatchedCard(foundInSearch);
          return;
        }
        await trustedClickByEvaluator(tabId, buildActionPlayExpr(service, action));
        await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 2600);
      }
      return;
    }

    await prepareContextPage(tabId, service, action, query);
    await trustedClickByEvaluator(tabId, buildActionPlayExpr(service, action));
    await waitForTrackStartOrChange(tabId, beforeTrack, wasAudible, 3000);
  } finally {
    const stateResp = await sendMessageWithInject(tabId, { type: "REQUEST_STATE" });
    if (stateResp && stateResp.stateData) upsertPlayer(tabId, stateResp.stateData);
    if (!openedForRequest) await restorePreviousTab(tabId, previousTabId);
  }
}

async function handleServerMessage(raw) {
  if (!raw || raw.startsWith("ADAPTER_VERSION")) return;

  if (raw.startsWith("SCAN_PAGE ")) {
    try {
      const payload = JSON.parse(raw.slice("SCAN_PAGE ".length).trim());
      handleScanPage(payload);
    } catch {}
    return;
  }

  if (raw.startsWith("PLAY_ACTION ")) {
    try {
      const payload = JSON.parse(raw.slice("PLAY_ACTION ".length).trim());
      runPlayAction(payload);
    } catch {}
    return;
  }

  if (raw.startsWith("OPEN_URL ")) {
    const url = raw.slice("OPEN_URL ".length).trim();
    const info = detectSiteFromUrl(url);
    if (info && Object.hasOwn(SERVICE_TO_SITE, info.service)) {
      runPlayAction({
        service: info.service,
        action: "open",
        query: "",
        url,
        tabId: null,
      });
    }
    return;
  }

  const parts = raw.trim().split(" ");
  if (parts.length < 3) return;
  const tabId = Number(parts[0]);
  const eventId = parts[1];
  const command = parts[2];
  const arg = parts.slice(3).join(" ");

  if (!Number.isFinite(tabId) || !(await isServiceTab(tabId))) {
    sendFrame(`3 ${eventId} 2`);
    return;
  }

  try {
    const tab = await chrome.tabs.get(tabId);
    if (tab && tab.discarded) {
      await chrome.tabs.reload(tabId);
      await waitForTabComplete(tabId, 10000);
    }
  } catch {}

  let ok = false;
  const wantPlay = (command === "0" || command === "TRY_SET_STATE") && (arg === "0" || arg === "PLAYING");
  if (wantPlay && !(await hasUserActivation(tabId))) {
    // Held-back media needs only to be shown; a page that paused it again once
    // it had data still gets its play button.
    ok = (await mediaHeldBack(tabId)) && (await wakeHeldBackMedia(tabId));
    if (!ok) {
      const res = await trustedClickByEvaluator(tabId, buildFindMainPlayExpr(false));
      ok = res.ok;
    }
  }
  if (!ok) {
    ok = await runMainWorldAction(tabId, command, arg);
  }
  if (!ok) {
    const response = await sendMessageWithInject(tabId, { type: "COMMAND", command, arg });
    ok = Boolean(response && response.ok);
  }
  sendFrame(`3 ${eventId} ${ok ? "1" : "2"}`);

  setTimeout(async () => {
    const stateResp = await sendMessageWithInject(tabId, { type: "REQUEST_STATE" });
    if (stateResp && stateResp.stateData) upsertPlayer(tabId, stateResp.stateData);
  }, 350);
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === "GET_STATUS") {
    const reply = () =>
      sendResponse({
        connected,
        players: Array.from(players.values()).map((p) => ({
          id: p.id,
          name: p.name,
          title: p.title,
          artist: p.artist,
          state: p.state,
        })),
      });
    scanExistingTabs().finally(reply);
    return true;
  }

  if (msg.type === "RECONNECT") {
    if (socket) {
      try {
        socket.close();
      } catch {}
      socket = null;
    }
    connect();
    scanExistingTabs().finally(() => sendResponse({ ok: true }));
    return true;
  }

  if (msg.type === "PLAYER_STATE" && sender.tab && sender.tab.id != null) {
    const stateData = audibleState(sender.tab, msg);
    upsertPlayer(sender.tab.id, stateData);
    sendResponse({ ok: true });
    return true;
  }
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.url || changeInfo.status === "complete" || "audible" in changeInfo) {
    const info = detectSiteFromUrl(tab.url);
    if (info && isLikelyMusicTab(tab, info)) {
      if (!players.has(tabId)) {
        upsertPlayer(tabId, {
          site: info.site,
          title: cleanTabTitle(tab.title, info.site),
          artist: "",
          state: tab.audible ? 0 : 1,
        });
      } else if ("audible" in changeInfo) {
        upsertPlayer(tabId, { state: tab.audible ? 0 : 1 });
      }
      if (changeInfo.status === "complete") {
        sendMessageWithInject(tabId, { type: "REQUEST_STATE" }).then((resp) => {
          if (resp && resp.stateData) upsertPlayer(tabId, resp.stateData);
        });
      }
    } else if (players.has(tabId) && changeInfo.url) {
      players.delete(tabId);
      sendFrame(`2 ${tabId}`);
    }
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  if (players.has(tabId)) {
    players.delete(tabId);
    sendFrame(`2 ${tabId}`);
  }
});

chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 0.4 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === KEEPALIVE_ALARM) {
    if (!connected && !reconnectTimer) {
      connect();
    } else if (connected) {
      sendFrame("PING");
      scanExistingTabs();
    }
  }
});

chrome.runtime.onInstalled.addListener(() => {
  connect();
  scanExistingTabs();
});
chrome.runtime.onStartup.addListener(() => {
  connect();
  scanExistingTabs();
});
connect();
scanExistingTabs();
