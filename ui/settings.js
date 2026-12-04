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
  settings: null,
  draft: {},
  notice: '',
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
      const prefs = await astra.callBackend('settings.get', {});
      state.strings = {...answer.strings, ...prefs.strings};
      state.services = answer.services || [];
      state.settings = prefs.settings;
      document.documentElement.lang = answer.language || 'en';
      state.errors._page = '';
    } catch (error) {
      state.errors._page = 'ui.failed';
    }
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
      h('button', {type: 'button', className: 'ms-guide-button', 'aria-expanded': String(open),
        onClick: () => { state.open[id] = !open; render(); }},
        t('ui.howTo'), h('span', {'aria-hidden': 'true'}, open ? '▴' : '▾')),
      open ? h('div', null, ...children) : null);
  }

  function detail(s) {
    const lines = [];
    if (s.enabled && s.message) {
      const key = s.status === 'error' ? 'ui.serviceError'
        : s.id === 'ytmusic' && s.status === 'signed_out' ? 'ui.ytmusic.checkDesktop'
          : s.status === 'connecting' ? 'ui.status.connecting' : null;
      if (key) lines.push(h('p', {className: 'ms-detail'}, t(key)));
    }
    if (state.errors[s.id]) lines.push(h('p', {className: 'ms-detail', role: 'alert'}, t(state.errors[s.id])));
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
          h('li', null, t('ui.spotify.step1'), ' ', h('button', {type: 'button', className: 'ms-guide-button ms-dashboard',
            onClick: () => openLink('spotify_dashboard')},
            t('ui.spotify.dashboard'), h('span', {'aria-hidden': 'true'}, '↗'))),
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
      s.login || (!s.client_id_set && s.status !== 'ready') ? null : connectButtons(s),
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
        h('li', null, t('ui.wnp.step1'), ' ', h('button', {type: 'button', className: 'ms-guide-button ms-dashboard',
          onClick: () => openLink('wnp')}, t('ui.wnp.get'), h('span', {'aria-hidden': 'true'}, '↗'))),
        h('li', null, t('ui.wnp.step2', {port: s.port ?? ''}))),
      s.enabled && s.status !== 'error' ? h('p', {className: 'ms-detail'}, t('ui.wnp.browsers', {count: s.browsers ?? 0})) : null,
      h('p', {className: 'ms-detail'}, t('ui.wnp.limits')),
      ...detail(s),
      connectButtons(s),
    ];
  }

  function field(key, type) {
    const name = 'config.' + key;
    const value = state.draft[key] ?? state.settings[key];
    const change = event => {
      const input = event.currentTarget;
      state.draft[key] = type === 'checkbox' ? input.checked : type === 'number' ? input.valueAsNumber : input.value;
      state.notice = '';
      render();
    };
    const props = {id: key, disabled: !!state.busy, 'aria-describedby': `${key}-help`, [type === 'text' || type === 'number' ? 'onInput' : 'onChange']: change};
    if (type === 'checkbox') {
      return h('input', {...props, type, role: 'switch', className: 'ms-switch',
        'aria-label': t(name + '.title'), 'aria-describedby': undefined, checked: value});
    }
    return h('div', {className: 'ms-field', key},
      h(type === 'select' ? 'span' : 'label', {id: `${key}-label`, htmlFor: type === 'select' ? undefined : key}, t(name + '.title')),
      type === 'select' ? h('fieldset', {className: 'ms-options', id: key, disabled: !!state.busy, 'aria-labelledby': `${key}-label`},
        ...['auto', 'spotify', 'yandex', 'ytmusic'].map(id => h('label', {key: id},
          h('input', {type: 'radio', name: key, value: id, checked: value === id, onChange: change}),
          h('span', null, id === 'auto' ? t('ui.settings.auto') : (state.services.find(s => s.id === id)?.name || id)))))
        : h('input', {...props, type, ...(type === 'checkbox' ? {checked: value} : {value: Number.isNaN(value) ? '' : value}), ...(type === 'number' ? {min: 1024, max: 65535, required: true} : {})}),
      h('small', {id: `${key}-help`}, t(name + '.description')));
  }

  async function save(event) {
    event.preventDefault();
    state.busy = 'save';
    render();
    try {
      const answer = await astra.callBackend('settings.save', {settings: state.draft});
      if (answer.errors || answer.ok === false) {
        state.notice = Object.entries(answer.errors || {}).map(([key, error]) => key === '_form' ? t(error) : `${t('config.' + key + '.title')}: ${t(error)}`).join(' · ') || t('ui.settings.saveFailed');
      } else {
        state.settings = answer.settings;
        state.draft = {};
        state.notice = t('ui.settings.saved');
      }
    } catch (error) {
      state.notice = t('ui.settings.saveFailed');
      console.error(error);
    } finally {
      state.busy = '';
      await refresh();
    }
  }

  const ENABLE = {spotify: 'spotify_enabled', yandex: 'yandex_enabled', ytmusic: 'ytmusic_enabled', wnp: 'web_players_enabled'};
  const BODIES = {yandex, spotify, ytmusic, wnp};

  function render() {
    const cards = state.services.map(s => h(ui.Card, {key: s.id, variant: 'subtle', padding: 'md', className: 'ms-service'},
      h('div', {className: 'ms-head'}, h('span', {className: 'ms-name'}, s.name), badge(s),
        state.settings && ENABLE[s.id] ? field(ENABLE[s.id], 'checkbox') : null),
      ...(BODIES[s.id] ? BODIES[s.id](s) : detail(s)).filter(Boolean),
      state.settings && s.id === 'spotify' ? field('spotify_client_id', 'text') : null));
    const tree = h('form', {className: 'ms-page', onSubmit: save},
      h('h1', null, t('ui.settings.title')),
      h('p', {className: 'ms-intro'}, t('ui.intro')),
      state.errors._page ? h('p', {className: 'ms-detail', role: 'alert'}, t(state.errors._page)) : null,
      ...cards,
      state.settings ? field('preferred_service', 'select') : null,
      state.settings ? h('details', {className: 'ms-advanced'}, h('summary', null, t('ui.settings.advanced')),
        ...['spotify_redirect_port', 'pear_port', 'ytmd_port', 'wnp_port'].map(key => field(key, 'number'))) : null,
      state.settings ? h('button', {className: 'ms-save', type: 'submit', disabled: !!state.busy || !Object.keys(state.draft).length}, t('ui.settings.save')) : null,
      h('p', {role: 'status'}, state.notice));
    if (root) root.render(tree); else root = ui.mount(container, tree);
  }

  await refresh();
  timer = setInterval(() => { if (!document.hidden && !state.busy) refresh(); }, POLL_MS);
  window.addEventListener('pagehide', () => { clearInterval(timer); root.unmount(); }, {once: true});
} catch (error) {
  container.textContent = 'Update Astra to use this page. ' + 'ui.failed';
}
