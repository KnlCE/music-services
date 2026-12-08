(() => {
  if (typeof window.__astraMusicBridgeCleanup === "function") {
    try {
      window.__astraMusicBridgeCleanup();
    } catch {}
  }

  function detectSite() {
    const host = location.hostname.toLowerCase();
    if (host === "vk.com" || host === "vk.ru" || host.endsWith(".vk.com") || host.endsWith(".vk.ru")) {
      return "VK";
    }
    if (host === "music.yandex.ru" || host === "music.yandex.com") return "Yandex Music";
    if (host === "music.youtube.com") return "YouTube Music";
    if (host === "www.youtube.com" || host === "youtube.com") return "YouTube";
    if (host === "open.spotify.com") return "Spotify";
    if (host === "soundcloud.com") return "SoundCloud";
    return null;
  }

  const SITE = detectSite();
  if (!SITE) return;

  const COMMAND_ALIASES = {
    "0": "TRY_SET_STATE",
    "1": "TRY_SKIP_PREVIOUS",
    "2": "TRY_SKIP_NEXT",
    "3": "TRY_SET_POSITION",
    "4": "TRY_SET_VOLUME",
    "5": "TRY_SET_RATING",
    "6": "TRY_SET_REPEAT",
    "7": "TRY_SET_SHUFFLE",
  };

  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function queryFirst(selectors, requireVisible = false) {
    for (const sel of selectors) {
      const list = document.querySelectorAll(sel);
      for (const el of list) {
        if (!requireVisible || isVisible(el)) return el;
      }
    }
    return null;
  }

  function findAudio() {
    const list = Array.from(document.querySelectorAll("audio, video"));
    const playing = list.find((el) => !el.paused && el.readyState > 0);
    return playing || list.find((el) => el.duration > 0) || list[0] || null;
  }

  // Media that never had any data is not playing, whatever the page's button
  // and media session say. Chrome holds back the load in a tab nobody has
  // looked at yet (one restored with the browser, one opened in the
  // background) while the page already shows «pause»; it starts once the tab
  // is shown or a press from Astra wakes it (background.js,
  // enableBackgroundFocus). An element that once had data stays trusted: a new
  // track empties it for a moment.
  const loadedMedia = new WeakSet();
  function neverLoaded(el) {
    if (!el) return false;
    if (el.readyState > 0) loadedMedia.add(el);
    return !loadedMedia.has(el);
  }

  // The site's play/pause button: readState() reads the state from it and
  // TRY_SET_STATE presses it.
  const PLAY_SELECTORS = {
    VK: [
      ".audio_page_player_play",
      ".top_audio_player_play",
      'button[aria-label*="Воспроизвести"]',
      'button[aria-label*="Пауза"]',
      '[data-testid*="audio-player-play"]',
      '[class*="AudioMix"] button',
      '[class*="vkmix"] button',
      ".audio_row_play_btn",
    ],
    "Yandex Music": [
      '[class*="PlayerBar"] button[aria-label*="Пауза"]',
      '[class*="PlayerBar"] button[aria-label*="Воспроизвести"]',
      '[class*="PlayerBar"] button[aria-label*="Pause"]',
      '[class*="PlayerBar"] button[aria-label*="Play"]',
      ".player-controls__btn_play",
      'button[aria-label*="Моя волна"]',
    ],
    "YouTube Music": ["#play-pause-button", 'ytmusic-player-bar button[aria-label*="Pause"]', 'ytmusic-player-bar button[aria-label*="Play"]'],
    Spotify: ['button[data-testid="control-button-playpause"]', '[data-testid="play-button"]'],
    SoundCloud: [".playControls__play", ".playControl"],
    YouTube: [".ytp-play-button"],
  };

  function findPlayButton() {
    const selectors = PLAY_SELECTORS[SITE] || [];
    return queryFirst(selectors, true) || queryFirst(selectors, false);
  }

  function findLikeButton() {
    if (SITE === "VK") {
      const selectors = [
        ".audio_page_player_add",
        ".top_audio_player_add",
        '[aria-label*="добавить в мою музыку" i]',
        '[aria-label*="удалить из моей музыки" i]',
        '[aria-label*="убрать из моей музыки" i]',
        '[aria-label*="добавить аудиозапись" i]',
        '[aria-label*="удалить аудиозапись" i]',
        '[aria-label*="добавить трек" i]',
        '[aria-label*="удалить трек" i]',
        '[aria-label*="добавить к себе" i]',
        '[aria-label*="в моей музыке" i]',
        '[aria-label*="add to my music" i]',
        '[aria-label*="remove from my music" i]',
        '[data-tooltip*="мою музыку" i]',
        '[title*="мою музыку" i]',
        '[data-testid*="audio-player-add" i]',
        '[class*="AudioPlayer"] [aria-label*="добав" i]',
        '[class*="AudioPlayer"] [aria-label*="удал" i]',
        '[class*="AudioPlayer"] [aria-label*="убр" i]',
        '[class*="AudioPlayer"] [aria-label*="нравит" i]',
        '[class*="AudioPlayer"] [aria-label*="add" i]',
        '[class*="AudioPlayer"] [aria-label*="remove" i]',
      ];
      const direct = queryFirst(selectors, true) || queryFirst(selectors, false);
      if (direct) return direct;

      const playerRoots = document.querySelectorAll(
        '.audio_page_player, .top_audio_player, [class*="AudioPlayer"], [class*="audio_page_player"]'
      );
      for (const root of playerRoots) {
        const btns = root.querySelectorAll('button, [role="button"]');
        for (const btn of btns) {
          const icon = btn.querySelector(
            '[class*="vkuiIcon--add"], [class*="vkuiIcon--done"], [class*="vkuiIcon--check"], [class*="vkuiIcon--like"], [class*="vkuiIcon--favorite"]'
          );
          if (icon) return btn;
        }
      }
      return null;
    }
    if (SITE === "Yandex Music") {
      const selectors = [
        '[class*="PlayerBar"] button[aria-label*="убрать лайк" i]',
        '[class*="PlayerBar"] button[aria-label*="нравится" i]',
        '[class*="PlayerBar"] button[aria-label*="like" i]',
        '[class*="PlayerBar"] button[aria-label*="remove like" i]',
        '[class*="PlayerBar"] [class*="LikeButton"] button',
        ".player-controls__btn_like",
        'button[aria-label*="убрать лайк" i]',
        'button[aria-label*="нравится" i]',
      ];
      return queryFirst(selectors, true) || queryFirst(selectors, false);
    }
    if (SITE === "YouTube Music") {
      return queryFirst([
        "ytmusic-player-bar #button-shape-like button",
        'ytmusic-player-bar ytmusic-like-button-renderer button[aria-label*="нравится" i]',
        'ytmusic-player-bar ytmusic-like-button-renderer button[aria-label*="отменить отметку" i]',
        'ytmusic-player-bar ytmusic-like-button-renderer button[aria-label*="like" i]',
      ]);
    }
    if (SITE === "Spotify") {
      const selectors = [
        '[data-testid="now-playing-widget"] button[data-testid="add-button"]',
        'button[data-testid="add-button"]',
        '[data-testid="now-playing-widget"] button[aria-label*="медиатек" i]',
        '[data-testid="now-playing-widget"] button[aria-label*="library" i]',
        '[data-testid="now-playing-widget"] button[aria-label*="liked" i]',
      ];
      return queryFirst(selectors, true) || queryFirst(selectors, false);
    }
    if (SITE === "SoundCloud") {
      return queryFirst([
        ".playbackSoundBadge__like",
        ".playControls button.sc-button-like",
      ]);
    }
    if (SITE === "YouTube") {
      return queryFirst([
        "ytd-watch-metadata like-button-view-model button",
        "ytd-watch-metadata #segmented-like-button button",
      ]);
    }
    return null;
  }

  function detectLiked(likeBtn) {
    if (SITE === "YouTube Music") {
      const renderer = document.querySelector("ytmusic-player-bar ytmusic-like-button-renderer");
      if (renderer) {
        const status = (renderer.getAttribute("like-status") || "").toUpperCase();
        if (status === "LIKE") return true;
        if (status === "INDIFFERENT" || status === "DISLIKE") return false;
      }
    }
    if (!likeBtn) return false;
    const aria = (
      (likeBtn.getAttribute("aria-label") || "") +
      " " +
      (likeBtn.getAttribute("title") || "") +
      " " +
      (likeBtn.getAttribute("data-tooltip") || "")
    ).toLowerCase();
    const pressed = likeBtn.getAttribute("aria-pressed");
    const checked = likeBtn.getAttribute("aria-checked");
    if (pressed === "true" || checked === "true") return true;
    if (
      likeBtn.classList.contains("audio_page_player_btn_added") ||
      likeBtn.classList.contains("added") ||
      likeBtn.classList.contains("d-like_on") ||
      likeBtn.classList.contains("sc-button-selected") ||
      likeBtn.querySelector('.d-icon_heart-full, [class*="vkuiIcon--done"], [class*="vkuiIcon--check"]')
    ) {
      return true;
    }
    if (
      aria.includes("удалить") ||
      aria.includes("убрать") ||
      aria.includes("добавлено") ||
      aria.includes("в моей музыке") ||
      aria.includes("отменить отметку") ||
      aria.includes("remove") ||
      aria.includes("unlike") ||
      aria.includes("delete")
    ) {
      return true;
    }
    return false;
  }

  function findShuffleButton() {
    if (SITE === "VK") {
      return queryFirst([".audio_page_player_shuffle", 'button[aria-label*="Перемешать"]'], true);
    }
    if (SITE === "Yandex Music") {
      return queryFirst(['[class*="PlayerBar"] button[aria-label*="Перемешать"]', ".player-controls__btn_shuffle"], true);
    }
    if (SITE === "YouTube Music") {
      return queryFirst(["ytmusic-player-bar .shuffle", 'ytmusic-player-bar button[aria-label*="Перемешать"]', 'ytmusic-player-bar button[aria-label*="Shuffle"]']);
    }
    if (SITE === "Spotify") {
      return queryFirst(['button[data-testid="control-button-shuffle"]']);
    }
    if (SITE === "SoundCloud") {
      return queryFirst([".shuffleControl"]);
    }
    return null;
  }

  function findRepeatButton() {
    if (SITE === "VK") {
      return queryFirst([".audio_page_player_repeat", 'button[aria-label*="Повторять"]'], true);
    }
    if (SITE === "Yandex Music") {
      return queryFirst(['[class*="PlayerBar"] button[aria-label*="Повтор"]', ".player-controls__btn_repeat"], true);
    }
    if (SITE === "YouTube Music") {
      return queryFirst(["ytmusic-player-bar .repeat", 'ytmusic-player-bar button[aria-label*="Повтор"]', 'ytmusic-player-bar button[aria-label*="Repeat"]']);
    }
    if (SITE === "Spotify") {
      return queryFirst(['button[data-testid="control-button-repeat"]']);
    }
    if (SITE === "SoundCloud") {
      return queryFirst([".repeatControl"]);
    }
    return null;
  }

  // The largest picture Astra can draw. Its island decodes PNG, JPEG and
  // WebP, not AVIF: a YouTube video whose last artwork entry was AVIF showed
  // no cover at all (the owner, 2026-12-07).
  function pickArtwork(meta) {
    const list = meta && Array.isArray(meta.artwork) ? meta.artwork : [];
    for (let i = list.length - 1; i >= 0; i--) {
      const src = list[i].src || "";
      const type = (list[i].type || "").toLowerCase();
      if (src && !type.includes("avif") && !/\.avif([?#]|$)/i.test(src)) return src;
    }
    return "";
  }

  function readState() {
    const audio = findAudio();
    const meta = navigator.mediaSession && navigator.mediaSession.metadata;

    let title = (meta && meta.title) || "";
    let artist = (meta && meta.artist) || "";
    let album = (meta && meta.album) || "";
    let cover = pickArtwork(meta);

    if (SITE === "VK") {
      if (!title) {
        const song = queryFirst([
          ".audio_page_player_title_song",
          '[class*="AudioPlayer"] [class*="title"]',
          '[data-testid*="audio"] [class*="title"]',
        ]);
        if (song) title = song.textContent.trim();
      }
      if (!artist) {
        const performer = queryFirst([
          ".audio_page_player_title_performer",
          '[class*="AudioPlayer"] [class*="performer"]',
          '[class*="AudioPlayer"] [class*="artist"]',
        ]);
        if (performer) artist = performer.textContent.trim();
      }
      if (!title) {
        const topTitle = document.querySelector(".top_audio_player_title");
        if (topTitle) {
          const raw = topTitle.textContent.trim();
          const parts = raw.split(/\s+[—–-]\s+/);
          if (parts.length >= 2) {
            if (!artist) artist = parts[0].trim();
            title = parts.slice(1).join(" - ").trim();
          } else {
            title = raw;
          }
        }
      }
    } else if (SITE === "Yandex Music") {
      if (!title) {
        const t = queryFirst(['[class*="PlayerBar"] [class*="Meta_title"]', '[class*="PlayerBarTitle"]', ".track__title"]);
        if (t) title = t.textContent.trim();
      }
      if (!artist) {
        const a = queryFirst(['[class*="PlayerBar"] [class*="Meta_artists"]', ".track__artists"]);
        if (a) artist = a.textContent.trim();
      }
    } else if (SITE === "YouTube Music") {
      if (!title) {
        const t = document.querySelector("ytmusic-player-bar .title");
        if (t) title = t.textContent.trim();
      }
      if (!artist) {
        const a = document.querySelector("ytmusic-player-bar .byline");
        if (a) artist = a.textContent.trim();
      }
    } else if (SITE === "Spotify") {
      if (!title) {
        const t = document.querySelector('[data-testid="context-item-info-title"]');
        if (t) title = t.textContent.trim();
      }
      if (!artist) {
        const a = document.querySelector('[data-testid="context-item-info-subtitles"]');
        if (a) artist = a.textContent.trim();
      }
    } else if (SITE === "SoundCloud") {
      if (!title) {
        const t = document.querySelector(".playbackSoundBadge__titleLink");
        if (t) title = (t.getAttribute("title") || t.textContent || "").trim();
      }
      if (!artist) {
        const a = document.querySelector(".playbackSoundBadge__lightLink");
        if (a) artist = (a.getAttribute("title") || a.textContent || "").trim();
      }
    } else if (SITE === "YouTube") {
      // A video's own page: its title, its channel, its thumbnail.
      if (!title) {
        const t = document.querySelector("ytd-watch-metadata h1 yt-formatted-string, ytd-watch-metadata h1");
        if (t) title = t.textContent.trim();
      }
      if (!artist) {
        const a = document.querySelector("ytd-watch-metadata ytd-channel-name a, #owner ytd-channel-name a");
        if (a) artist = a.textContent.trim();
      }
      // The video's own thumbnail, always a JPEG: what the page lists as
      // artwork may be a format Astra cannot draw.
      const id = new URLSearchParams(location.search || "").get("v");
      if (id) cover = `https://i.ytimg.com/vi/${encodeURIComponent(id)}/hqdefault.jpg`;
    }

    let state = 2;
    const playBtn = findPlayButton();
    const playBtnAria = playBtn ? (playBtn.getAttribute("aria-label") || playBtn.getAttribute("title") || "").toLowerCase() : "";
    const playBtnIsPause = Boolean(
      playBtn &&
        (playBtn.classList.contains("audio_playing") ||
          playBtn.classList.contains("top_audio_player_playing") ||
          playBtn.classList.contains("playing") ||
          playBtn.getAttribute("aria-pressed") === "true" ||
          playBtnAria.includes("пауз") ||
          playBtnAria.includes("приостанов") ||
          playBtnAria.includes("pause"))
    );

    if (navigator.mediaSession && navigator.mediaSession.playbackState === "playing") {
      state = 0;
    } else if (playBtnIsPause) {
      state = 0;
    } else if (SITE === "VK" && document.querySelector(".audio_playing, .top_audio_player_playing, [class*='AudioPlayer'] button[aria-label*='пауз' i]")) {
      state = 0;
    } else if (audio) {
      state = audio.paused ? 1 : 0;
    } else if (navigator.mediaSession && navigator.mediaSession.playbackState === "paused") {
      state = 1;
    } else if (title) {
      state = 1;
    }
    if (state === 0 && neverLoaded(audio)) state = 1;

    // The page itself says it is paused: Chrome's "audible" flag, which stays
    // on for about two seconds after the sound stops, must not outvote it.
    const pausedSure =
      state !== 0 &&
      ((navigator.mediaSession && navigator.mediaSession.playbackState === "paused") ||
        ((SITE === "YouTube" || SITE === "YouTube Music") && Boolean(audio && audio.paused)));

    const duration = audio && Number.isFinite(audio.duration) ? Math.floor(audio.duration) : 0;
    const position = audio && Number.isFinite(audio.currentTime) ? Math.floor(audio.currentTime) : 0;
    const volume = audio ? Math.round((audio.muted ? 0 : audio.volume) * 100) : 100;

    const likeBtn = findLikeButton();
    const liked = detectLiked(likeBtn);
    const shuffleBtn = findShuffleButton();
    const shuffle = Boolean(
      shuffleBtn &&
        (shuffleBtn.getAttribute("aria-pressed") === "true" ||
          shuffleBtn.getAttribute("aria-checked") === "true" ||
          shuffleBtn.classList.contains("audio_page_player_btn_enabled") ||
          shuffleBtn.classList.contains("m-shuffling"))
    );

    return {
      type: "PLAYER_STATE",
      site: SITE,
      title,
      artist,
      album,
      cover,
      state,
      pausedSure,
      position,
      duration,
      volume,
      rating: liked ? 5 : 0,
      rating_system: 1,
      can_set_rating: 1,
      shuffle: shuffle ? 1 : 0,
      can_set_shuffle: shuffleBtn ? 1 : 0,
      can_set_repeat: findRepeatButton() ? 1 : 0,
      available_repeat: 7,
    };
  }

  function clickBtn(selectors) {
    const el = queryFirst(selectors, true) || queryFirst(selectors, false);
    if (!el) return false;
    el.click();
    return true;
  }

  function isPlayButtonPlaying(btn) {
    if (!btn) return false;
    const aria = (btn.getAttribute("aria-label") || "").toLowerCase();
    return (
      btn.classList.contains("audio_playing") ||
      btn.classList.contains("playing") ||
      btn.classList.contains("player-controls__btn_pause") ||
      Boolean(btn.closest(".audio_playing, .top_audio_player_playing")) ||
      aria.includes("пауза") ||
      aria.includes("pause") ||
      (navigator.mediaSession && navigator.mediaSession.playbackState === "playing")
    );
  }

  function executeCommand(rawCommand, arg) {
    const command = COMMAND_ALIASES[String(rawCommand)] || String(rawCommand);
    const audio = findAudio();

    if (command === "TRY_SET_STATE") {
      const wantPlay = arg === "0" || arg === "PLAYING";
      const btn = findPlayButton();
      if (btn) {
        if (wantPlay !== isPlayButtonPlaying(btn)) btn.click();
        return true;
      }
      if (audio) {
        if (wantPlay) audio.play().catch(() => {});
        else audio.pause();
        return true;
      }
      return false;
    }

    if (command === "TRY_SKIP_NEXT") {
      return clickBtn([
        ".audio_page_player_next",
        ".top_audio_player_next",
        '[class*="PlayerBar"] button[aria-label*="Следующ"]',
        '[class*="PlayerBar"] button[aria-label*="Next"]',
        ".player-controls__btn_next",
        ".next-button",
        '[data-testid="control-button-skip-forward"]',
        ".skipControl__next",
        ".playControls__next",
        ".ytp-next-button",
        'button[aria-label*="Следующ"]',
        'button[aria-label*="Next"]',
      ]);
    }

    if (command === "TRY_SKIP_PREVIOUS") {
      return clickBtn([
        ".audio_page_player_prev",
        ".top_audio_player_prev",
        '[class*="PlayerBar"] button[aria-label*="Предыдущ"]',
        '[class*="PlayerBar"] button[aria-label*="Previous"]',
        ".player-controls__btn_prev",
        ".previous-button",
        '[data-testid="control-button-skip-back"]',
        ".skipControl__previous",
        ".playControls__prev",
        ".ytp-prev-button",
        'button[aria-label*="Предыдущ"]',
        'button[aria-label*="Previous"]',
      ]);
    }

    if (command === "TRY_SET_RATING") {
      const wantLike = Number(arg) >= 4;
      const likeBtn = findLikeButton();
      if (!likeBtn) return false;
      const currentlyLiked = detectLiked(likeBtn);
      if (wantLike !== currentlyLiked) {
        likeBtn.click();
      }
      return true;
    }

    if (command === "TRY_SET_SHUFFLE") {
      const btn = findShuffleButton();
      if (!btn) return false;
      btn.click();
      return true;
    }

    if (command === "TRY_SET_REPEAT") {
      const btn = findRepeatButton();
      if (!btn) return false;
      btn.click();
      return true;
    }

    if (command === "TRY_SET_VOLUME" && audio) {
      const val = Number(arg);
      if (Number.isFinite(val)) {
        audio.muted = val <= 0;
        audio.volume = Math.max(0, Math.min(1, val / 100));
        return true;
      }
    }

    if (command === "TRY_SET_POSITION" && audio) {
      const sec = Number(arg);
      if (Number.isFinite(sec)) {
        audio.currentTime = Math.max(0, sec);
        return true;
      }
    }

    return false;
  }

  function isMusicTabActive(data) {
    // YouTube's other pages (home, search) play silent previews: a player is a
    // video's page, or the miniplayer still playing a named video over them.
    if (SITE === "YouTube") {
      return /^\/(watch|shorts|live)\b/.test(location.pathname) || (data.state === 0 && Boolean(data.title));
    }
    if (SITE !== "VK") return true;
    if (data.title || data.state !== 2) return true;
    if (/^\/(audio|audios|music)/i.test(location.pathname)) return true;
    return Boolean(document.querySelector(".top_audio_player, .audio_page_player, #top_audio_player"));
  }

  let lastPayload = "";
  function report(force = false) {
    const data = readState();
    if (!isMusicTabActive(data)) return null;
    const key = JSON.stringify([
      data.title,
      data.artist,
      data.state,
      data.position,
      data.duration,
      data.volume,
      data.rating,
      data.shuffle,
    ]);
    if (!force && key === lastPayload) return data;
    lastPayload = key;
    chrome.runtime.sendMessage(data).catch(() => {});
    return data;
  }

  const onMessage = (msg, _sender, sendResponse) => {
    if (msg.type === "REQUEST_STATE") {
      const data = report(true);
      sendResponse({ ok: true, stateData: data });
      return true;
    }
    if (msg.type === "COMMAND") {
      const ok = executeCommand(msg.command, msg.arg);
      setTimeout(() => report(true), 250);
      sendResponse({ ok });
      return true;
    }
  };

  chrome.runtime.onMessage.addListener(onMessage);
  const timer = setInterval(() => report(false), 1000);
  // A play or a pause is told at once, not at the next tick (a background
  // tab's timers may run late). Twice: the page updates its own state, its
  // buttons and its media session a moment after the element's event.
  const onMedia = () => {
    setTimeout(() => report(false), 100);
    setTimeout(() => report(false), 400);
  };
  const MEDIA_EVENTS = ["play", "playing", "pause", "ended"];
  for (const kind of MEDIA_EVENTS) document.addEventListener(kind, onMedia, true);
  // The first data of an element: from now on it may be told as playing, and
  // its length is known.
  const onLoaded = (event) => {
    if (event.target instanceof HTMLMediaElement) loadedMedia.add(event.target);
    onMedia();
  };
  document.addEventListener("loadedmetadata", onLoaded, true);

  window.__astraMusicBridgeCleanup = () => {
    clearInterval(timer);
    for (const kind of MEDIA_EVENTS) document.removeEventListener(kind, onMedia, true);
    document.removeEventListener("loadedmetadata", onLoaded, true);
    chrome.runtime.onMessage.removeListener(onMessage);
  };

  report(true);
})();
