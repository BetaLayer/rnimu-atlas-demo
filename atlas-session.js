/* First-party GitHub Pages client. Each tab holds its own short-lived member session. */
(() => {
  'use strict';
  const root = new URL('.', document.currentScript.src);
  const api = 'https://rnimu-photo-atlas-421.afootpause3.chatgpt.site';
  const prefix = 'rnimu-atlas:pages:v1:';
  const pending = 'login', session = 'member', intent = 'after-login';
  const validView = view => ['upload', 'profile'].includes(view) ? view : '';
  const status = message => { document.getElementById('auth-status').textContent = message; };

  function read(key) {
    try { return JSON.parse(sessionStorage.getItem(prefix + key)); }
    catch { return null; }
  }
  function write(key, value) {
    try { sessionStorage.setItem(prefix + key, JSON.stringify(value)); }
    catch { throw Error('Браузер не сохранил данные входа. Откройте атлас в обычной вкладке и повторите вход.'); }
  }
  function remove(key) {
    try { sessionStorage.removeItem(prefix + key); } catch { /* storage unavailable */ }
  }
  function member() {
    const data = read(session);
    if (data && typeof data.token === 'string' && data.until > Date.now()) return data;
    remove(session);
    return null;
  }
  function b64url(bytes) {
    return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  function random() { return b64url(crypto.getRandomValues(new Uint8Array(32))); }
  async function request(path, options = {}, token = null) {
    if (typeof path !== 'string' || !path.startsWith('/api/')) throw Error('Неизвестный адрес API атласа.');
    const url = new URL(path, api);
    if (url.origin !== api || !url.pathname.startsWith('/api/') || url.username || url.password) {
      throw Error('Неизвестный адрес API атласа.');
    }
    const headers = new Headers(options.headers);
    headers.delete('Authorization');
    if (token) headers.set('Authorization', 'Bearer ' + token);
    try {
      return await fetch(url.href, {...options, headers, mode: 'cors', credentials: 'omit',
        cache: 'no-store', referrerPolicy: 'no-referrer', redirect: 'error'});
    } catch (error) {
      if (error.name === 'AbortError') throw error;
      throw Error('Не удалось связаться с сервером атласа. Проверьте соединение и попробуйте ещё раз.');
    }
  }
  async function apiFetch(path, options) {
    const token = member()?.token;
    const response = await request(path, options, token);
    if (response.status === 401 && token && member()?.token === token) remove(session);
    return response;
  }
  async function begin(view) {
    const verifier = random(), state = random();
    const challenge = b64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))));
    write(pending, {verifier, state, view: validView(view), until: Date.now() + 20 * 60 * 1000});
    const target = new URL('/pages/connect', api);
    target.searchParams.set('state', state);
    target.searchParams.set('challenge', challenge);
    location.assign(target.href);
  }
  function openExternal(url) {
    // Telegram's external browser must create its own verifier in the tab that will receive the callback.
    const data = {url: url.href};
    if (window.Telegram?.WebApp?.initData && typeof window.Telegram.WebApp.openLink === 'function') {
      window.Telegram.WebApp.openLink(data.url);
      return true;
    }
    if (typeof window.TelegramWebviewProxy?.postEvent === 'function') {
      window.TelegramWebviewProxy.postEvent('web_app_open_link', JSON.stringify(data));
      return true;
    }
    if (typeof window.external?.notify === 'function') {
      window.external.notify(JSON.stringify({eventType: 'web_app_open_link', eventData: data}));
      return true;
    }
    if (window.parent !== window) {
      let parentOrigin = location.ancestorOrigins?.[0];
      if (!parentOrigin && document.referrer) parentOrigin = new URL(document.referrer).origin;
      if (parentOrigin === 'https://web.telegram.org') {
        window.parent.postMessage(JSON.stringify({eventType: 'web_app_open_link', eventData: data}), parentOrigin);
      } else {
        const anchor = document.createElement('a');
        anchor.href = data.url;
        anchor.target = '_blank';
        anchor.rel = 'noopener noreferrer';
        anchor.click();
      }
      return true;
    }
    return false;
  }
  async function signIn(view = '') {
    const landing = new URL('auth/start.html', root);
    if (validView(view)) landing.searchParams.set('view', view);
    if (!openExternal(landing)) await begin(view);
  }
  async function signOut() {
    const saved = member();
    remove(pending);
    remove(intent);
    try {
      if (saved) {
        const response = await request('/api/pages/logout', {method: 'POST'}, saved.token);
        if (!response.ok && response.status !== 401) throw Error('Сервер не подтвердил завершение сессии. Вход на этом устройстве сброшен.');
      }
    } finally {
      if (!saved || member()?.token === saved.token) remove(session);
    }
  }
  function consumeIntent() {
    const value = read(intent);
    remove(intent);
    return validView(value);
  }
  async function finish(fragment) {
    const saved = read(pending);
    const code = fragment.get('code');
    if (!saved || saved.until <= Date.now() || fragment.getAll('code').length !== 1 ||
        fragment.getAll('state').length !== 1 || fragment.get('state') !== saved.state ||
        !/^[A-Za-z0-9._~-]{16,256}$/.test(code || '')) {
      throw Error('Подтверждение входа истекло или было открыто в другой вкладке. Начните вход заново.');
    }
    const response = await request('/api/pages/exchange', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({code, verifier: saved.verifier, state: saved.state})
    });
    if (!response.ok) throw Error(response.status >= 500 ?
      'Сервер временно не смог подтвердить вход. Попробуйте ещё раз.' :
      'Подтверждение истекло. Начните вход заново.');
    const {access_token, token_type, expires_in} = await response.json();
    if (typeof access_token !== 'string' || !/^[A-Za-z0-9._~-]{20,512}$/.test(access_token) ||
        typeof token_type !== 'string' || token_type.toLowerCase() !== 'bearer' ||
        !Number.isFinite(expires_in) || expires_in <= 0) throw Error('Сервер не подтвердил сессию. Повторите вход.');
    write(session, {token: access_token, until: Date.now() + expires_in * 1000});
    write(intent, validView(saved.view));
    remove(pending);
    location.replace(root.href);
  }

  window.AtlasSession = Object.freeze({fetch: apiFetch, signIn, signOut,
    isSignedIn: () => Boolean(member()), consumeIntent});

  const page = document.documentElement.dataset.atlasAuth;
  if (page === 'start' || page === 'callback') {
    const fragment = new URLSearchParams(location.hash.slice(1));
    if (page === 'callback') history.replaceState(null, '', location.pathname);
    const view = validView(new URLSearchParams(location.search).get('view'));
    const retry = document.getElementById('auth-retry');
    const start = () => begin(page === 'callback' ? read(pending)?.view : view);
    retry.addEventListener('click', () => {
      retry.disabled = true;
      start().catch(error => {status(error.message); retry.disabled = false;});
    });
    (page === 'callback' ? finish(fragment) : start()).catch(error => {
      status(error.message);
      retry.hidden = false;
    });
  }
})();
