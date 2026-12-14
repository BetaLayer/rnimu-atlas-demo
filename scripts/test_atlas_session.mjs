import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import {runInNewContext} from 'node:vm';

const client = await readFile(new URL('../atlas-session.js', import.meta.url), 'utf8');
const pages = 'https://betalayer.github.io/rnimu-atlas-demo/';
const first = 'https://first.atlas.test';
const second = 'https://second.atlas.test';
const grant = {access_token: 'fixture-session-for-client-test', token_type: 'bearer', expires_in: 600};

function storage() {
  const values = {};
  return Object.assign(Object.create({
    getItem: key => values[key] ?? null,
    setItem(key, value) { values[key] = value; this[key] = value; },
    removeItem(key) { delete values[key]; delete this[key]; },
  }), values);
}

async function browser({origin = first, href = pages, store = storage(), reply, page} = {}) {
  const requests = [];
  const status = {};
  const url = new URL(href);
  url.assign = value => { url.href = value; };
  url.replace = url.assign;
  const window = {};
  window.parent = window;
  const context = {
    URL, URLSearchParams, Uint8Array, Headers, AbortController, setTimeout, clearTimeout, btoa,
    crypto: webcrypto, TextEncoder, location: url, sessionStorage: store, window,
    history: {replaceState(_state, _title, path) { url.href = new URL(path, url).href; }},
    document: {
      currentScript: {src: pages + 'atlas-session.js'}, documentElement: {dataset: {atlasAuth: page}},
      getElementById: () => Object.assign(status, {addEventListener() {}}),
    },
    fetch: async (target, options) => {
      const url = new URL(target);
      requests.push({url, options});
      if (url.href === pages + 'backend-config.json') {
        assert.equal(options.mode, 'same-origin');
        assert.equal(options.redirect, 'error');
        assert.equal(options.credentials, 'omit');
        return Response.json({apiOrigin: origin});
      }
      assert.equal(url.origin, origin);
      assert.equal(options.credentials, 'omit');
      assert.equal(options.referrerPolicy, 'no-referrer');
      assert.equal(options.redirect, 'error');
      return reply ? reply(url, options) : new Response(null, {status: 401});
    },
  };
  runInNewContext(client, context);
  await window.AtlasSession.ready;
  return {session: window.AtlasSession, requests, url, status, store, window};
}

test('opening a standalone model keeps launch data, sessions and arbitrary parameters inside Telegram', async () => {
  const b = await browser({href: pages + '?redirect=' + second + '#tgWebAppData=signed-fixture&tgWebAppVersion=9.0',
    reply: () => Response.json(grant)});
  const links = [];
  b.window.TelegramWebviewProxy = {postEvent(event, serialized) {
    assert.equal(event, 'web_app_open_link');
    links.push(JSON.parse(serialized));
  }};
  assert.equal(b.session.canUseMiniApp(), true);
  b.session.openBrowser('model');
  await b.session.signIn('model');
  assert.equal(b.session.isSignedIn(), true);
  b.session.openBrowser('photos');
  b.session.openBrowser(second);
  assert.deepEqual(links, [{url: pages + '?view=model'}, {url: pages + '?view=photos'}, {url: pages + '?view=model'}]);
  assert.equal(b.requests.length, 2);
});

test('closing the scene while Telegram signs in cannot navigate or store a late grant', async () => {
  const controller = new AbortController();
  const b = await browser({href: pages + '#tgWebAppData=fixture', reply: (_url, {signal}) => {
    controller.abort();
    assert.equal(signal.aborted, true);
    return Response.json(grant);
  }});
  await b.session.signIn('model', {signal: controller.signal});
  assert.equal(b.session.isSignedIn(), false);
  assert.equal(b.session.consumeIntent(), '');
  assert.equal(b.requests.length, 2);
  await b.session.signIn('model', {signal: controller.signal});
  assert.equal(b.requests.length, 2);
});

test('Telegram viewport swipe handling is scoped to the viewer and preserves previous settings', async () => {
  const b = await browser({href: pages + '#tgWebAppVersion=9.0'});
  const calls = [];
  b.window.TelegramWebviewProxy = {postEvent(event, serialized) {
    assert.equal(event, 'web_app_setup_swipe_behavior');
    calls.push(JSON.parse(serialized));
  }};
  const restore = b.session.holdModelGestures();
  assert.deepEqual(calls, [{allow_vertical_swipe: false}]);
  restore();
  assert.deepEqual(calls, [{allow_vertical_swipe: false}, {allow_vertical_swipe: true}]);
  b.window.Telegram = {WebApp: {isVerticalSwipesEnabled: false}};
  assert.equal(b.session.holdModelGestures(), undefined);
  assert.equal(calls.length, 2);
});

test('only canonical owner-published HTTPS origin may receive API requests or signed launch data', async () => {
  for (const origin of [null, 'https://chatgpt.site', 'https://example.chatgpt.site', 'https://chatgpt.com',
    'https://example.openai.com', 'https://example.chatgpt-team.site', 'https://x.oaiusercontent.com',
    'https://chatgpt.site.', 'http://example.test', first + '/', first + '/api', first + '?q=1',
    'https://user:password@first.atlas.test', 'https://first.atlas.test#x']) {
    const b = await browser({origin, href: pages + '?apiOrigin=' + second + '#tgWebAppData=signed-fixture'});
    await assert.rejects(b.session.signIn(), /ZIP/);
    await assert.rejects(b.session.fetch('/api/me'), /ZIP/);
    assert.equal(b.requests.length, 1);
    assert.equal(b.session.isSignedIn(), false);
    assert.equal(b.url.hash, '');
  }
  const b = await browser({href: pages + '?api=' + second + '#backend=' + second});
  await b.session.fetch('/api/me', {headers: {Authorization: 'Bearer untrusted'}});
  assert.equal(b.requests.at(-1).url.href, first + '/api/me');
  assert.equal(b.requests.at(-1).options.headers.get('authorization'), null);
  for (const target of [second + '/api/me', '//second.atlas.test/api/me', '/api/../unexpected']) {
    await assert.rejects(b.session.fetch(target), /API/);
  }
  assert.equal(b.requests.length, 2);
});

test('native login forwards launch data only to the API and accepts a valid grant', async () => {
  const signed = 'user=fixture&auth_date=fixture&signature=fixture';
  const href = pages + '#tgWebAppVersion=9.0&tgWebAppData=' + encodeURIComponent(signed);
  const b = await browser({href, reply: (url, opts) => {
    assert.equal(url.pathname, '/api/pages/miniapp');
    assert.equal(url.search, '');
    assert.equal(opts.method, 'POST');
    assert.deepEqual(JSON.parse(opts.body), {initData: signed});
    assert.equal(opts.headers.get('Authorization'), null);
    return Response.json(grant);
  }});
  assert.equal(b.url.hash, '#tgWebAppVersion=9.0');
  assert.equal(b.session.isSignedIn(), false);
  assert.equal(b.requests.length, 1);
  await b.session.signIn('upload');
  assert.equal(b.url.href, pages);
  assert.equal(b.session.isSignedIn(), true);
  assert.equal(b.session.consumeIntent(), 'upload');
  assert.equal(JSON.stringify(b.store).includes(signed), false);
  const next = await browser({store: b.store, reply: (url, opts) => {
    assert.equal(url.pathname, '/api/pages/logout');
    assert.equal(opts.headers.get('Authorization'), 'Bearer ' + grant.access_token);
    return new Response(null, {status: 204});
  }});
  assert.equal(next.session.isSignedIn(), true);
  await next.session.signOut();
  assert.equal(next.session.isSignedIn(), false);
});

test('native denial and malformed grants never create a member', async () => {
  for (const [response, fallback] of [[new Response(null, {status: 403}), false],
    [new Response(null, {status: 503}), false], [Response.json({status: 'ok'}), false],
    [new Response(null, {status: 401}), true]]) {
    const b = await browser({href: pages + '#tgWebAppData=fixture', reply: () => response});
    if (fallback) {
      await b.session.signIn();
      assert.equal(b.url.origin, first);
      assert.equal(b.url.pathname, '/pages/connect');
    } else await assert.rejects(b.session.signIn(), /не подтвердил/);
    assert.equal(b.session.isSignedIn(), false);
  }
});

test('owner server changes isolate sessions and even pending PKCE state in the same tab', async () => {
  const store = storage();
  store.setItem('rnimu-atlas:pages:v1:member', 'old');
  const b = await browser({store, href: pages + '#tgWebAppData=fixture', reply: () => Response.json(grant)});
  assert.equal(store.getItem('rnimu-atlas:pages:v1:member'), null);
  await b.session.signIn('profile');
  const logged = await browser({store});
  assert.equal(logged.session.isSignedIn(), true);
  await logged.session.signIn('profile');
  const state = logged.url.searchParams.get('state');
  assert.equal(logged.url.origin, first);
  const callback = await browser({origin: second, store, href: pages + 'auth/callback.html#code=ordinaryfixturecode&state=' + state, page: 'callback'});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(callback.url.hash, '');
  assert.equal(callback.session.isSignedIn(), false);
  assert.match(callback.status.textContent, /другой вкладке/);
  assert.equal(callback.requests.length, 1);
  assert.equal(Object.keys(store).length, 0);
  await callback.session.fetch('/api/me');
  assert.equal(callback.requests.at(-1).options.headers.get('Authorization'), null);
  const restored = await browser({store});
  assert.equal(restored.session.isSignedIn(), false);
});

test('PKCE exchanges through the owner server in the same tab and handles server revocation', async () => {
  const store = storage();
  const start = await browser({store});
  await start.session.signIn('profile');
  const state = start.url.searchParams.get('state');
  const challenge = start.url.searchParams.get('challenge');
  assert.equal(start.url.origin, first);
  const callback = await browser({store, href: pages + 'auth/callback.html#state=' + state + '&code=validtestgrantcode', page: 'callback',
    reply: async (url, opts) => {
      const params = JSON.parse(opts.body);
      assert.equal(url.pathname, '/api/pages/exchange');
      assert.equal(params.code, 'validtestgrantcode');
      assert.equal(params.state, state);
      const digest = Buffer.from(await webcrypto.subtle.digest('SHA-256', new TextEncoder().encode(params.verifier)));
      assert.equal(digest.toString('base64url'), challenge);
      return Response.json(grant);
    }});
  for (let i = 0; i < 100 && !callback.session.isSignedIn(); i++) await new Promise(resolve => setTimeout(resolve, 5));
  assert.equal(callback.url.href, pages);
  assert.equal(callback.session.isSignedIn(), true);
  const next = await browser({store});
  assert.equal(next.session.consumeIntent(), 'profile');
  assert.equal(next.session.consumeIntent(), '');
  await next.session.fetch('/api/me');
  assert.equal(next.session.isSignedIn(), false);
});
