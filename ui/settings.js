// SPDX-License-Identifier: MIT
//
// The plugin's section in Astra's Settings (`settings.custom`). Astra draws the
// frame — the card, the heading, the rail entry — and the same section shows on
// the plugin's card in Plugins; this draws only the body, from the UI Kit.
// Everything shown comes from the plugin (`services_status`, `settings.get`),
// strings included, so the section follows Astra's language without a locale
// of its own. It polls while it is open: a sign-in completes in another app (a
// browser tab, Pear Desktop's Allow dialog). A setting is saved as it changes,
// as everywhere in Settings.

const container = document.getElementById('app');
const POLL_MS = 2000;
// A port or a Client ID is saved once typing stops: NumberInput hands out every
// in-range value on the way to the one being typed, and a saved port restarts
// its service.
const TYPING_MS = 900;
// The one text the page holds itself: what it says when the plugin does not
// answer and so cannot hand it any strings. Polling goes on, so it retries.
const UNREACHABLE = {
  en: "The plugin didn't answer. Trying again…",
  ru: 'Плагин не ответил. Пробую ещё раз…',
  uk: 'Плагін не відповів. Пробую ще раз…',
};
const OUTDATED = {
  en: 'This page needs a newer Astra.',
  ru: 'Для этой страницы нужна более новая Астра.',
  uk: 'Для цієї сторінки потрібна новіша Астра.',
};

const state = {
  strings: {},
  services: [],
  busy: '',
  errors: {},
  open: {},
  settings: null,
  draft: {},
  fieldErrors: {},
  notice: '',
};

const fmt = (text, args) => String(text || '').replace(/\{(\w+)\}/g, (all, name) => (name in args ? String(args[name]) : all));

try {
  const ui = await astra.loadUi({apiVersion: 1});
  const {h} = ui;
  const t = (key, args = {}) => fmt(state.strings[key] ?? key, args);
  let root;
  let timer = null;
  const typing = {};

  // One load at a time: a plugin that does not answer holds a call for the
  // bridge's 10 s, and the 2 s poll would stack them up behind it.
  let loading = null;
  const refresh = () => (loading ??= load().finally(() => { loading = null; }));

  // The services and the settings arrive apart, so one that fails does not
  // take the other off the page.
  async function load() {
    const [status, prefs] = await Promise.allSettled([
      astra.callBackend('services_status', {}),
      astra.callBackend('settings.get', {}),
    ]);
    if (status.status === 'fulfilled') {
      state.strings = {...state.strings, ...status.value.strings};
      state.services = status.value.services || [];
      document.documentElement.lang = status.value.language || 'en';
    }
    if (prefs.status === 'fulfilled') {
      state.strings = {...state.strings, ...prefs.value.strings};
      state.settings = prefs.value.settings;
    }
    state.errors._page = status.status === 'fulfilled' && prefs.status === 'fulfilled' ? '' : 'ui.failed';
    render();
  }

  async function act(id, method, params = {}) {
    state.busy = id + ':' + method;
    state.errors[id] = '';
    render();
    try {
      const answer = await astra.callBackend(method, {service: id, ...params});
      if (answer && answer.ok === false) state.errors[id] = 'ui.failed';
    } catch (error) {
      state.errors[id] = 'ui.failed';
    }
    state.busy = '';
    await refresh();
  }

  // ── settings: saved as they change ───────────────────────────────────────
  const value = key => (key in state.draft ? state.draft[key] : state.settings?.[key]);

  async function save(patch) {
    Object.assign(state.draft, patch);
    state.notice = '';
    render();
    try {
      const answer = await astra.callBackend('settings.save', {settings: patch});
      if (answer.errors || answer.ok === false) {
        const errors = answer.errors || {_form: 'ui.settings.saveFailed'};
        for (const key of Object.keys(patch)) state.fieldErrors[key] = errors[key] || '';
        if (errors._form) state.notice = t(errors._form);
        render();
        return;
      }
      state.settings = answer.settings;
      for (const key of Object.keys(patch)) {
        if (state.draft[key] === patch[key]) delete state.draft[key];
        state.fieldErrors[key] = '';
      }
    } catch (error) {
      state.notice = t('ui.settings.saveFailed');
      console.error(error);
    }
    await refresh();
  }

  function saveWhenTyped(key, next) {
    state.draft[key] = next;
    render();
    clearTimeout(typing[key]);
    typing[key] = setTimeout(() => saveNow(key), TYPING_MS);
  }

  function saveNow(key) {
    if (!(key in typing)) return;
    clearTimeout(typing[key]);
    delete typing[key];
    if (key in state.draft) save({[key]: state.draft[key]});
  }

  function hint(key) {
    const error = state.fieldErrors[key];
    return error ? h('span', {className: 'ms-error', role: 'alert'}, t(error)) : t(`config.${key}.description`);
  }

  function toggleRow(key) {
    return h(ui.SettingRow, {key, label: t(`config.${key}.title`), description: t(`config.${key}.description`),
      control: h(ui.Toggle, {checked: !!value(key), ariaLabel: t(`config.${key}.title`), onChange: on => save({[key]: on})})});
  }

  function portRow(key) {
    return h(ui.SettingRow, {key, label: t(`config.${key}.title`), description: hint(key), htmlFor: key,
      control: h(ui.NumberInput, {id: key, value: value(key), min: 1024, max: 65535, compact: true,
        onChange: next => saveWhenTyped(key, next)})});
  }

  // ── services ──────────────────────────────────────────────────────────────
  const TONES = {ready: 'success', signed_out: 'neutral', error: 'warning', connecting: 'info', disabled: 'neutral'};
  const ENABLE = {spotify: 'spotify_enabled', yandex: 'yandex_enabled', ytmusic: 'ytmusic_enabled'};
  const SUMMARY = {yandex: 'ui.yandex.help', spotify: 'config.spotify_enabled.description', ytmusic: 'config.ytmusic_enabled.description'};

  function badge(s) {
    return h(ui.Badge, {tone: TONES[s.status] || 'neutral', size: 'sm'}, t('ui.status.' + s.status));
  }

  function actions(...buttons) {
    const shown = buttons.filter(Boolean);
    return shown.length ? h('div', {className: 'ms-actions'}, ...shown) : null;
  }

  // Inside a card, a secondary plate is darker than the card's own overlay and
  // reads as bare text: the action is primary, its undo a ghost.
  function connectButton(s) {
    const busy = state.busy.startsWith(s.id + ':');
    return s.status === 'ready'
      ? h(ui.Button, {variant: 'ghost', size: 'sm', loading: busy, onClick: () => act(s.id, 'service_disconnect')}, t('ui.disconnect'))
      : h(ui.Button, {variant: 'primary', size: 'sm', loading: busy, onClick: () => act(s.id, 'service_connect')}, t('ui.connect'));
  }

  function howTo(id, ...children) {
    const open = !!state.open[id];
    return h('div', {className: 'ms-howto'},
      h(ui.Button, {variant: 'ghost', size: 'sm', 'aria-expanded': open, 'aria-controls': `${id}-howto`,
        iconRight: h(ui.Icon, {name: open ? 'chevron-up' : 'chevron-down', size: 14}),
        onClick: () => { state.open[id] = !open; render(); }}, t('ui.howTo')),
      h(ui.Collapse, {open},
        h('div', {id: `${id}-howto`, className: 'ms-howto__body'}, ...children)));
  }

  function notes(s) {
    const lines = [];
    if (s.message) {
      const key = s.status === 'error' ? 'ui.serviceError'
        : s.id === 'ytmusic' && s.status === 'signed_out' ? 'ui.ytmusic.checkDesktop'
          : s.status === 'connecting' ? 'ui.status.connecting' : null;
      if (key) lines.push(h('p', {className: 'ms-note'}, t(key)));
    }
    if (state.errors[s.id]) lines.push(h('p', {className: 'ms-note ms-error', role: 'alert'}, t(state.errors[s.id])));
    return lines;
  }

  const openAgain = id => h(ui.Button, {variant: 'ghost', size: 'sm',
    onClick: () => astra.callBackend('open_login', {service: id}).catch(() => {})}, t('ui.yandex.openAgain'));
  const openLink = target => astra.callBackend('open_link', {target}).catch(() => {});

  function yandex(s) {
    const login = s.login;
    return [
      login ? h('div', {className: 'ms-login', 'aria-live': 'polite'},
        h('p', {className: 'ms-note'}, t('ui.yandex.code')),
        h('p', {className: 'ms-code'}, login.code)) : null,
      ...notes(s),
      actions(login ? openAgain('yandex') : connectButton(s)),
    ];
  }

  function spotify(s) {
    const ready = s.status === 'ready';
    const key = 'spotify_client_id';
    return [
      h('p', {className: 'ms-note'}, t('ui.spotify.premium')),
      ready ? null : howTo('spotify',
        h('p', {className: 'ms-note'}, t('ui.spotify.help')),
        h('ol', {className: 'ms-steps'},
          h('li', null, t('ui.spotify.step1'), ' ',
            h(ui.Button, {variant: 'link', size: 'sm', onClick: () => openLink('spotify_dashboard')}, t('ui.spotify.dashboard'))),
          h('li', null, t('ui.spotify.step2'), ' ', h('span', {className: 'ms-uri'}, s.redirect_uri || '')),
          h('li', null, t('ui.spotify.step3')),
          h('li', null, t('ui.spotify.step4')))),
      h(ui.SettingRow, {label: t(`config.${key}.title`), description: hint(key), htmlFor: key, layout: 'stacked',
        control: h(ui.Input, {id: key, value: value(key) || '', spellCheck: false, autoComplete: 'off',
          invalid: !!state.fieldErrors[key], onChange: next => saveWhenTyped(key, next),
          onBlur: () => saveNow(key), onKeyDown: event => { if (event.key === 'Enter') saveNow(key); }})}),
      s.login ? h('p', {className: 'ms-note', 'aria-live': 'polite'}, t('ui.spotify.waiting')) : null,
      !s.client_id_set && !ready ? h('p', {className: 'ms-note'}, t('ui.spotify.noClientId')) : null,
      ...notes(s),
      actions(s.login ? openAgain('spotify') : (s.client_id_set || ready) ? connectButton(s) : null),
    ];
  }

  function ytmusic(s) {
    const login = s.login;
    const busy = state.busy.startsWith('ytmusic:');
    const connect = app => act('ytmusic', 'service_connect', {app});
    return [
      s.status === 'ready' ? null : howTo('ytmusic',
        h('p', {className: 'ms-note'}, t('ui.ytmusic.help')),
        h('ol', {className: 'ms-steps'},
          h('li', null, t('ui.ytmusic.pear'), ' ',
            h(ui.Button, {variant: 'link', size: 'sm', onClick: () => openLink('pear')}, t('ui.ytmusic.getPear'))),
          h('li', null, t('ui.ytmusic.ytmd'), ' ',
            h(ui.Button, {variant: 'link', size: 'sm', onClick: () => openLink('ytmd')}, t('ui.ytmusic.getYtmd'))))),
      login && login.app === 'pear' ? h('p', {className: 'ms-note', 'aria-live': 'polite'}, t('ui.ytmusic.pearWaiting')) : null,
      login && login.app === 'ytmd' ? h('div', {className: 'ms-login', 'aria-live': 'polite'},
        h('p', {className: 'ms-note'}, t('ui.ytmusic.ytmdCode')),
        h('p', {className: 'ms-code'}, login.code)) : null,
      ...notes(s),
      s.status === 'ready'
        ? actions(connectButton(s))
        : login ? null : actions(
          h(ui.Button, {variant: 'primary', size: 'sm', loading: busy, onClick: () => connect('pear')}, t('ui.ytmusic.connectPear')),
          h(ui.Button, {variant: 'primary', size: 'sm', loading: busy, onClick: () => connect('ytmd')}, t('ui.ytmusic.connectYtmd'))),
    ];
  }

  const BODIES = {yandex, spotify, ytmusic};

  function service(s) {
    const enable = ENABLE[s.id];
    // Before the settings arrive, whether a service is on comes with the service.
    const on = enable ? (state.settings ? !!value(enable) : s.enabled !== false) : true;
    return h(ui.Card, {key: s.id, variant: 'subtle', padding: 'md', className: 'ms-service'},
      h(ui.SettingRow, {
        label: h('span', {className: 'ms-name'}, s.name, badge(s)),
        description: t(SUMMARY[s.id] || ''),
        control: enable ? h(ui.Toggle, {checked: on, ariaLabel: s.name, onChange: next => save({[enable]: next})}) : null,
      }),
      ...(on && BODIES[s.id] ? BODIES[s.id](s).filter(Boolean) : []));
  }

  function render() {
    if (!('ui.intro' in state.strings)) {
      // Nothing from the plugin yet, strings included: no keys on screen, only
      // why, in Astra's language (the bridge sets it on <html>).
      const lang = (document.documentElement.lang || 'en').slice(0, 2);
      const tree = h('div', {className: 'ms-body'},
        state.errors._page ? h('p', {className: 'ms-note', role: 'status'}, UNREACHABLE[lang] || UNREACHABLE.en) : null);
      if (root) root.render(tree); else root = ui.mount(container, tree);
      return;
    }
    const ready = !!state.settings;
    const tree = h('div', {className: 'ms-body'},
      h('p', {className: 'ms-lead'}, t('ui.intro')),
      state.errors._page ? h('p', {className: 'ms-note ms-error', role: 'alert'}, t(state.errors._page)) : null,
      ...state.services.map(service),
      ready ? toggleRow('play_in_apps') : null,
      ready ? h(ui.SettingRow, {label: t('config.preferred_service.title'), description: t('config.preferred_service.description'), htmlFor: 'preferred_service',
        control: h(ui.Select, {id: 'preferred_service', value: value('preferred_service'), width: 'longest', title: t('config.preferred_service.title'),
          options: ['auto', 'yandex', 'spotify', 'ytmusic'].map(id => ({value: id,
            label: id === 'auto' ? t('ui.settings.auto') : (state.services.find(s => s.id === id)?.name || id)})),
          onChange: next => save({preferred_service: next})})}) : null,
      ready ? h(ui.Advanced, {label: t('ui.settings.advanced')},
        ...['spotify_redirect_port', 'pear_port', 'ytmd_port'].map(portRow)) : null,
      state.notice ? h('p', {className: 'ms-note ms-error', role: 'status'}, state.notice) : null,
      h('p', {className: 'ms-note'}, t('ui.browserMoved')));
    if (root) root.render(tree); else root = ui.mount(container, tree);
  }

  await refresh();
  timer = setInterval(() => { if (!document.hidden && !state.busy && !Object.keys(typing).length) refresh(); }, POLL_MS);
  window.addEventListener('pagehide', () => {
    clearInterval(timer);
    for (const key of Object.keys(typing)) saveNow(key);
    root.unmount();
  }, {once: true});
} catch (error) {
  // No UI Kit (an Astra older than the manifest allows) or a bug: no strings either.
  const lang = (document.documentElement.lang || 'en').slice(0, 2);
  container.textContent = OUTDATED[lang] || OUTDATED.en;
}
