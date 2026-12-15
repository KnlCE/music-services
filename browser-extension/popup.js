const t = (key) => chrome.i18n.getMessage(key) || key;
document.documentElement.lang = chrome.i18n.getUILanguage();
for (const el of document.querySelectorAll("[data-i18n]")) el.textContent = t(el.dataset.i18n);

const statusEl = document.getElementById("status");
const listEl = document.getElementById("list");
const reconnectBtn = document.getElementById("reconnect");

function render(data) {
  if (!data) return;
  statusEl.textContent = t(data.connected ? "statusConnected" : "statusWaiting");
  statusEl.className = `status ${data.connected ? "ok" : "off"}`;

  listEl.innerHTML = "";
  if (!data.players || data.players.length === 0) {
    const empty = document.createElement("div");
    empty.className = "track";
    empty.textContent = t("noTabs");
    listEl.appendChild(empty);
    return;
  }

  for (const p of data.players) {
    const item = document.createElement("div");
    item.className = "item";
    const site = document.createElement("div");
    site.className = "site";
    site.textContent = p.name;
    const track = document.createElement("div");
    track.className = "track";
    track.textContent = [p.artist, p.title].filter(Boolean).join(" — ") || t("readyToPlay");
    item.append(site, track);
    listEl.appendChild(item);
  }
}

function refresh() {
  chrome.runtime.sendMessage({ type: "GET_STATUS" }, render);
}

reconnectBtn.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "RECONNECT" }, () => setTimeout(refresh, 400));
});

refresh();
setInterval(refresh, 1500);
