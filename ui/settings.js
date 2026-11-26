// SPDX-License-Identifier: MIT
//
// Connect / disconnect each music service. Everything shown comes from the
// plugin (`services_status`), strings included, so the page follows Astra's
// language without a locale of its own. It polls while it is open: a sign-in
// completes in another app (a browser tab, Pear Desktop's Allow dialog).

const container = document.getElementById('app');
const POLL_MS = 2000;

const state = {
  strings: {},
  services: [],
  busy: '',
  errors: {},
  open: {},
};

const fmt = (text, args) => String(text || '').replace(/\{(\w+)\}/g, (all, name) => (name in args ? String(args[name]) : all));

try {
  const ui = await astra.loadUi({apiVersion: 1});
  const {h} = ui;
  const t = (key, args = {}) => fmt(state.strings[key] ?? key, args);
  let root;
  let timer = null;

  async function refresh() {
    try {
      const answer = await astra.callBackend('services_status', {});
      state.strings = answer.strings || state.strings;
      state.services = answer.services || [];
      state.errors._page = '';
    } catch (error) {
      state.errors._page = String(error?.message || error);
    }
    render();
  }

  async function act(id, method, params = {}) {
    state.busy = id + ':' + method;
    state.errors[id] = '';
    render();
    try {
      const answer = await astra.callBackend(method, {service: id, ...params});
      if (answer && answer.ok === false) state.errors[id] = answer.error || t('ui.failed');
    } catch (error) {
      state.errors[id] = String(error?.message || error);
    }
    state.busy = '';
    await refresh();
  }

  const openLink = target => astra.callBackend('open_link', {target}).catch(() => {});

  const TONES = {ready: 'success', signed_out: 'neutral', error: 'warning', disabled: 'neutral'};

  function badge(s) {
    return h(ui.Badge, {tone: TONES[s.status] || 'neutral', size: 'sm'}, t('ui.status.' + s.status));
  }

  function connectButtons(s, extra) {
    const busy = state.busy.startsWith(s.id + ':');
    if (!s.enabled) return h('p', {className: 'ms-detail'}, t('ui.turnedOff'));
    const connected = s.status === 'ready' && s.id !== 'wnp';
    return h('div', {className: 'ms-actions'},
      ...(extra || []),
      connected
        ? h(ui.Button, {variant: 'secondary', size: 'sm', loading: busy, onClick: () => act(s.id, 'service_disconnect')}, t('ui.disconnect'))
        : s.id === 'ytmusic' || s.id === 'wnp'
          ? null
          : h(ui.Button, {variant: 'primary', size: 'sm', loading: busy, onClick: () => act(s.id, 'service_connect')}, t('ui.connect')));
  }

  function howTo(id, ...children) {
    const open = !!state.open[id];
    return h('div', null,
      h(ui.Button, {variant: 'ghost', size: 'sm', 'aria-expanded': open, onClick: () => { state.open[id] = !open; render(); }}, t('ui.howTo')),
      open ? h('div', null, ...children) : null);
  }

  function detail(s) {
    const lines = [];
    if (s.message) lines.push(h('p', {className: 'ms-detail'}, s.message));
    if (state.errors[s.id]) lines.push(h('p', {className: 'ms-detail', role: 'alert'}, state.errors[s.id]));
    return lines;
  }

  function yandex(s) {
    const login = s.login;
    return [
      h('p', {className: 'ms-detail'}, t('ui.yandex.help')),
      login
        ? h('div', null,
            h('p', {className: 'ms-detail'}, t('ui.yandex.code')),
            h('p', {className: 'ms-code', 'aria-live': 'polite'}, login.code),
            h(ui.Button, {variant: 'ghost', size: 'sm', onClick: () => astra.callBackend('open_login', {service: 'yandex'}).catch(() => {})}, t('ui.yandex.openAgain')))
        : null,
      ...detail(s),
      login ? null : connectButtons(s),
    ];
  }

  function spotify(s) {
    return [
      h('p', {className: 'ms-detail'}, t('ui.spotify.premium')),
      howTo('spotify',
        h('p', {className: 'ms-detail'}, t('ui.spotify.help')),
        h('ol', {className: 'ms-steps'},
          h('li', null, t('ui.spotify.step1'), ' ', h(ui.Button, {variant: 'ghost', size: 'sm', onClick: () => openLink('spotify_dashboard')}, t('ui.spotify.dashboard'))),
          h('li', null, t('ui.spotify.step2'), ' ', h('span', {className: 'ms-uri'}, s.redirect_uri || '')),
          h('li', null, t('ui.spotify.step3')),
          h('li', null, t('ui.spotify.step4')))),
      s.login
        ? h('div', null,
            h('p', {className: 'ms-detail', 'aria-live': 'polite'}, t('ui.spotify.waiting')),
            h(ui.Button, {variant: 'ghost', size: 'sm', onClick: () => astra.callBackend('open_login', {service: 'spotify'}).catch(() => {})}, t('ui.yandex.openAgain')))
        : null,
      s.enabled && !s.client_id_set && s.status !== 'ready' ? h('p', {className: 'ms-detail'}, t('ui.spotify.noClientId')) : null,
      ...detail(s),
      s.login ? null : connectButtons(s),
    ];
  }

  function ytmusic(s) {
    const login = s.login;
    const busy = state.busy.startsWith('ytmusic:');
    const connect = app => act('ytmusic', 'service_connect', {app});
    return [
      h('p', {className: 'ms-detail'}, t('ui.ytmusic.browser')),
      howTo('ytmusic',
        h('p', {className: 'ms-detail'}, t('ui.ytmusic.help')),
        h('ol', {className: 'ms-steps'},
          h('li', null, t('ui.ytmusic.pear'), ' ', h(ui.Button, {variant: 'ghost', size: 'sm', onClick: () => openLink('pear')}, t('ui.ytmusic.getPear'))),
          h('li', null, t('ui.ytmusic.ytmd'), ' ', h(ui.Button, {variant: 'ghost', size: 'sm', onClick: () => openLink('ytmd')}, t('ui.ytmusic.getYtmd'))))),
      login && login.app === 'pear' ? h('p', {className: 'ms-detail', 'aria-live': 'polite'}, t('ui.ytmusic.pearWaiting')) : null,
      login && login.app === 'ytmd'
        ? h('p', {className: 'ms-detail', 'aria-live': 'polite'}, t('ui.ytmusic.ytmdCode'), ' ', h('span', {className: 'ms-code'}, login.code))
        : null,
      ...detail(s),
      connectButtons(s, s.enabled && !login ? [
        h(ui.Button, {variant: 'secondary', size: 'sm', loading: busy, onClick: () => connect('pear')}, t('ui.ytmusic.connectPear')),
        h(ui.Button, {variant: 'secondary', size: 'sm', loading: busy, onClick: () => connect('ytmd')}, t('ui.ytmusic.connectYtmd')),
      ] : []),
    ];
  }

  function wnp(s) {
    return [
      h('p', {className: 'ms-detail'}, t('ui.wnp.help')),
      h('ol', {className: 'ms-steps'},
        h('li', null, t('ui.wnp.step1'), ' ', h(ui.Button, {variant: 'ghost', size: 'sm', onClick: () => openLink('wnp')}, t('ui.wnp.get'))),
        h('li', null, t('ui.wnp.step2', {port: s.port ?? ''}))),
      s.enabled && s.status !== 'error' ? h('p', {className: 'ms-detail'}, t('ui.wnp.browsers', {count: s.browsers ?? 0})) : null,
      h('p', {className: 'ms-detail'}, t('ui.wnp.limits')),
      ...detail(s),
      connectButtons(s),
    ];
  }

  const BODIES = {yandex, spotify, ytmusic, wnp};

  // Astra frames this page as a section of Settings (heading, rail entry) and
  // sizes it to what is drawn here, so the page is only the body: the intro and
  // one card per service — never a `Section` of its own, and no scroller.
  function render() {
    const cards = state.services.map(s => h(ui.Card, {key: s.id, variant: 'subtle', padding: 'md', className: 'ms-service'},
      h('div', {className: 'ms-head'}, h('span', {className: 'ms-name'}, s.name), badge(s)),
      ...(BODIES[s.id] ? BODIES[s.id](s) : detail(s)).filter(Boolean)));
    const tree = h('div', {className: 'ms-page'},
      h('p', {className: 'ms-intro'}, t('ui.intro')),
      state.errors._page ? h('p', {className: 'ms-detail', role: 'alert'}, state.errors._page) : null,
      ...cards);
    if (root) root.render(tree); else root = ui.mount(container, tree);
  }

  render();
  await refresh();
  timer = setInterval(() => { if (!document.hidden && !state.busy) refresh(); }, POLL_MS);
  window.addEventListener('pagehide', () => { clearInterval(timer); root.unmount(); }, {once: true});
} catch (error) {
  container.textContent = 'Update Astra to use this page. ' + String(error?.message || error);
}
