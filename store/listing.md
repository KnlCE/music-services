# Astra Music Bridge — what goes into the store forms

Everything the Chrome Web Store dashboard asks for, ready to paste. The zip comes from
`python tools/pack_extension.py` (`dist/astra-music-bridge-<version>.zip`). The privacy texts and the
answers under "Privacy practices" are the legal review's of 2026-12-08
(`C:/Workspace/legal/matters/2026-12-08-music-bridge-extension-privacy/texts.md`, section 4): change them only
together with that review.

**Name no site in the summary or the description.** The store refused the listing twice on 2026-12-08
for keyword spam («Yellow Argon»): first for the list of sites in the summary, the description and the
disclaimer, then (with 0.3.21) for the one remaining line «Supported sites: VK, Yandex Music, …». The
description now says «the music websites it supports (the policy lists them)»; the policy page names them
by domain. The single-purpose and permission fields below are for the store's reviewers, not the public
listing, and still name the sites.

**Until Astra serves the bridge itself** (plan `docs/arcs/BROWSER_BRIDGE_PLAN.md` in Astra, part B), the
extension talks to this plugin, so the description says the plugin is needed. Drop that line once part B ships.

## Store listing

- **Name:** Astra Music Bridge (from the manifest)
- **Summary:** from the manifest (`_locales/*/messages.json`, `extDescription`)
- **Category:** Productivity → Tools
- **Language:** English; add Russian as a second language with the Russian description below
- **Homepage:** https://astra.minice.ai · **Support:** contact@minice.ai
- **Icon:** `browser-extension/icons/icon-128.png`
- **Screenshots:** `store/screenshots/1-*.png` and `2-*.png`, 1280×800 (`-en` for the English listing, `-ru` for the Russian)
- **Small promo tile:** `store/screenshots/promo-small-440x280.png`

### Description — English

```
Astra Music Bridge connects the music in your browser to Astra, the desktop assistant.

Astra sees each music tab on its own: the track, its cover, playing or paused. It shows them in its player, in the island at the top of the screen and on your phone, and its buttons act on that exact tab: pause, next, previous, like.

Needs Astra with its Music Services plugin on the same computer: https://astra.minice.ai. Without Astra the extension does nothing.

Privacy. The extension reads what is playing only on the music websites it supports (the policy lists them) and passes it only to Astra on this computer, over a local connection. It sends nothing to the internet, keeps nothing on disk and has no analytics. Policy: https://minice.ai/music-bridge/privacy

Why it asks to use the debugger: music websites start sound only after a real click. For a second or two, only on the music pages of the supported websites, the extension uses the browser's debugging interface to press play the way a person does, and to let a tab in the background start playing.

Astra Music Bridge is an independent extension: it is not affiliated with or endorsed by the music services it works with. It works only together with the Astra desktop app and sends nothing to the internet.
```

### Description — Russian

```
Astra Music Bridge связывает музыку в браузере с Astra — ассистентом на компьютере.

Astra видит каждую музыкальную вкладку отдельно: трек, обложку, играет он или на паузе. Она показывает это в своём плеере, в островке вверху экрана и на телефоне, а её кнопки работают именно с этой вкладкой: пауза, следующий, предыдущий, лайк.

Нужна Astra с плагином Music Services на этом же компьютере: https://knice.tech (российское издание) или https://astra.minice.ai. Без Astra расширение ничего не делает.

Конфиденциальность. Расширение читает, что играет, только на музыкальных сайтах, которые оно поддерживает (их список — в политике), и передаёт это только Astra на этом компьютере через локальное соединение. В интернет оно ничего не отправляет, на диск ничего не пишет, аналитики нет. Политика: https://minice.ai/music-bridge/privacy

Зачем ему отладчик: музыкальные сайты включают звук только после настоящего нажатия. На секунду-две и только на музыкальных страницах поддерживаемых сайтов расширение пользуется отладочным интерфейсом браузера, чтобы нажать «играть» так, как нажимает человек, и чтобы фоновая вкладка могла начать играть.

Astra Music Bridge — независимое расширение: оно не связано с музыкальными сервисами, с которыми работает, и не одобрено ими. Оно работает только вместе с приложением Astra и ничего не отправляет в интернет.
```

## Privacy practices

**Single purpose:**

```
Connects music and video tabs on VK, Yandex Music, YouTube Music, YouTube, Spotify and SoundCloud to the Astra desktop assistant on the same computer, so Astra can show what is playing and control playback on the user's request.
```

**Permission justification:**

- `tabs`:
  ```
  Finds which open tabs belong to the supported music websites and switches to or opens such a tab when the user asks Astra to play music, and closes a tab that a music page opens to another website while the extension is pressing its buttons. Addresses of other tabs are not stored or sent anywhere.
  ```
- `alarms`:
  ```
  Keeps the local connection to Astra alive and reconnects when Astra restarts.
  ```
- `scripting`:
  ```
  Reads the track title, artist, cover and playback state from the supported music websites and finds the requested track, artist or playlist on their pages.
  ```
- `debugger`:
  ```
  Used only on tabs of the supported music websites, only when the user asks Astra to play, pause, skip or start a track: it sends a mouse click the page accepts as a user gesture (music sites ignore synthetic clicks for starting audio) and marks a background tab as active so it is allowed to start playback. It attaches only to music pages of the six supported sites, runs only expressions bundled in the extension, and detaches right after the action (typically under a few seconds). While attached, it uses Fetch interception for document requests of that tab only to check the URL: a main-frame navigation away from the supported sites is cancelled, and a new tab the page opens to another site is closed, so a click cannot lead the tab off the music site. It never reads request or response bodies, headers, cookies or form input, and sends nothing anywhere.
  ```
- Host permissions:
  ```
  Limited to the six supported music websites: the extension reads playback information and presses player buttons only there.
  ```

**Remote code:** No, I am not using remote code. (The expressions sent through the debugger are in the
package; only a tab number comes from outside.)

**Data usage — tick only:**
- Website content (title, artist, album, cover, playback state);
- Web history (the title of a music website's tab; on YouTube it is the video's title).

Leave the rest unticked. Confirm all three certifications (not sold or transferred outside the allowed cases,
not used outside the single purpose, not used for credit decisions).

**Privacy policy URL:** https://minice.ai/music-bridge/privacy

## Edge Add-ons

The same zip and texts; the privacy policy URL is https://minice.ai/music-bridge/privacy/edge.
