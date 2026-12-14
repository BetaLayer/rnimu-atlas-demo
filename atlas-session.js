/* First-party GitHub Pages client. Each tab holds its own short-lived member session. */
(() => {
  'use strict';
  const root = new URL('.', document.currentScript.src);
  let api = null;
  let prefix = null;
  let configError = 'Сервер атласа ещё не подключён. Файл и ракурс можно скачать в ZIP.';
  const pending = 'login', session = 'member', intent = 'after-login';
  const validView = view => ['upload', 'profile', 'model', 'photos'].includes(view) ? view : '';
  const status = message => { document.getElementById('auth-status').textContent = message; };

  // Only the project owner's same-origin published file specifies the destination.
  async function loadConfig() {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 6000);
    try {
      const response = await fetch(new URL('backend-config.json', root), {mode: 'same-origin',
        credentials: 'omit', redirect: 'error', cache: 'no-store', referrerPolicy: 'no-referrer', signal: controller.signal});
      if (!response.ok) return;
      const {apiOrigin} = await response.json();
      if (typeof apiOrigin !== 'string') return;
      const url = new URL(apiOrigin);
      const blocked = ['chatgpt.site','chatgpt.com','chatgpt-team.site','openai.com','oaiusercontent.com'];
      if (url.protocol !== 'https:' || url.origin !== apiOrigin || url.username || url.password ||
          url.hostname.endsWith('.') || blocked.some(host => url.hostname === host || url.hostname.endsWith('.' + host))) return;
      api = url.origin;
      prefix = 'rnimu-atlas:independent:v1:' + api + ':';
      // A server change starts a fresh session. The previous grant is never sent to its successor.
      try {
        for (const key of Object.keys(sessionStorage)) {
          if (key.startsWith('rnimu-atlas:pages:v1:') ||
              (key.startsWith('rnimu-atlas:independent:v1:') && !key.startsWith(prefix))) {
            sessionStorage.removeItem(key);
          }
        }
      } catch { /* a private browsing context can disable storage */ }
    } catch {
      configError = 'Не удалось прочитать настройки сервера. Обновите карту или скачайте файл и ракурс в ZIP.';
    } finally { clearTimeout(timeout); }
  }
  const ready = loadConfig();
  async function configured() {
    await ready;
    if (!api) throw Error(configError);
  }

  // Telegram launches a Mini App with signed data in its fragment. Keep it in memory only.
  const launch = new URLSearchParams(location.hash.slice(1));
  let launchData = launch.get('tgWebAppData');
  if (launchData) {
    launch.delete('tgWebAppData');
    history.replaceState(null, '', location.pathname + location.search + (launch.size ? '#' + launch.toString() : ''));
  }

  function read(key) {
    if (!prefix) return null;
    try { return JSON.parse(sessionStorage.getItem(prefix + key)); }
    catch { return null; }
  }
  function write(key, value) {
    try { sessionStorage.setItem(prefix + key, JSON.stringify(value)); }
    catch { throw Error('Браузер не сохранил данные входа. Откройте атлас в обычной вкладке и повторите вход.'); }
  }
  function remove(key) {
    if (!prefix) return;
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
    await configured();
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
    await configured();
    const token = member()?.token;
    const response = await request(path, options, token);
    if (response.status === 401 && token && member()?.token === token) remove(session);
    return response;
  }
  async function begin(view) {
    await configured();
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
  function saveGrant(data, view) {
    const {access_token, token_type, expires_in} = data;
    if (typeof access_token !== 'string' || !/^[A-Za-z0-9._~-]{20,512}$/.test(access_token) ||
        typeof token_type !== 'string' || token_type.toLowerCase() !== 'bearer' ||
        !Number.isFinite(expires_in) || expires_in <= 0) throw Error('Сервер не подтвердил сессию. Повторите вход.');
    write(session, {token: access_token, until: Date.now() + expires_in * 1000});
    write(intent, validView(view));
    remove(pending);
    location.replace(root.href);
  }

  async function signIn(view = '', {signal} = {}) {
    await configured();
    if (signal?.aborted) return;
    const initData = launchData || window.Telegram?.WebApp?.initData;
    if (typeof initData === 'string' && initData.length > 0 && initData.length <= 16384) {
      const controller = new AbortController();
      const abort = () => controller.abort();
      signal?.addEventListener('abort', abort, {once: true});
      const timeout = setTimeout(abort, 12000);
      try {
        const response = await request('/api/pages/miniapp', {method: 'POST', signal: controller.signal,
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify({initData})});
        if (response.ok) {
          const grant = await response.json();
          if (signal?.aborted) return;
          launchData = null;
          return saveGrant(grant, view);
        }
        if (![400, 401, 404, 409].includes(response.status)) {
          throw Error('Сервер не подтвердил вход через Архо. Попробуйте позже.');
        }
      } catch (error) {
        if (signal?.aborted) return;
        if (controller.signal.aborted) throw Error('Сервер Архо долго не отвечает. Повторите вход позже.');
        throw error;
      } finally {
        clearTimeout(timeout);
        signal?.removeEventListener('abort', abort);
      }
      // An expired or previously used launch needs a new, interactive Telegram authorization.
    }
    if (signal?.aborted) return;
    const landing = new URL('auth/start.html', root);
    if (validView(view)) landing.searchParams.set('view', view);
    if (!openExternal(landing)) await begin(view);
  }
  async function signOut() {
    await configured();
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
  // Only open a fresh, canonical link. Telegram launch data, the bearer and
  // any return parameters from the current WebView must stay in this tab.
  function openBrowser(view) {
    const url = new URL(root.href);
    url.searchParams.set('view', view === 'photos' ? 'photos' : 'model');
    if (!openExternal(url)) window.open(url.href, '_blank', 'noopener,noreferrer');
  }
  // A downward orbit gesture must not minimise the Mini App. Telegram's
  // own header and the viewer back button remain available at all times.
  function holdModelGestures() {
    let toggle;
    try {
      const app = window.Telegram?.WebApp;
      if (app?.isVerticalSwipesEnabled === false) return;
      if (app?.disableVerticalSwipes && app?.enableVerticalSwipes) {
        if (app.isVersionAtLeast && !app.isVersionAtLeast('7.7')) return;
        toggle = allow => allow ? app.enableVerticalSwipes() : app.disableVerticalSwipes();
      } else {
        const proxy = window.TelegramWebviewProxy;
        if (typeof proxy?.postEvent !== 'function') return;
        const version = launch.get('tgWebAppVersion');
        if (version) {
          const [major, minor] = version.split('.').map(Number);
          if (major < 7 || (major === 7 && (minor || 0) < 7)) return;
        }
        toggle = allow => proxy.postEvent('web_app_setup_swipe_behavior',
          JSON.stringify({allow_vertical_swipe: allow}));
      }
      toggle(false);
    } catch { return; }
    return () => { try { toggle(true); } catch { /* bridge is detached */ } };
  }
  async function finish(fragment) {
    await configured();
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
    saveGrant(await response.json(), saved.view);
  }

  window.AtlasSession = Object.freeze({ready, fetch: apiFetch, signIn, signOut, openBrowser, holdModelGestures,
    canUseMiniApp: () => !!(launchData || window.Telegram?.WebApp?.initData),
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
