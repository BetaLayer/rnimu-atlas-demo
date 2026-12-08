import { AtlasMap } from './map.js';
import { LandmarkSearch, located, note } from './landmarks.js';
import { tone, tones, pct, corners, surfaceData, surfaceStatus, choices, coverageField, fieldCell } from './coverage.js';
const $ = (s) => document.querySelector(s);
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};
const icons = {
  search: 'M15 15l6 6M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0z',
  info: 'M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z M12 11v6 M12 7h.01',
  pin: 'M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 1 1 16 0z M12 13a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
  camera: 'M3 7h4l2-3h6l2 3h4v13H3z M12 16a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z',
  campus: 'M3 20h18 M5 20V9l7-5 7 5v11 M9 10v3m6-3v3m-6 3v3m6-3v3',
  layers: 'm2 8 10-5 10 5-10 5z M3 12l9 5 9-5 M3 16l9 5 9-5',
  fit: 'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5',
  plus: 'M12 5v14 M5 12h14',
  minus: 'M5 12h14',
  cube: 'm3 7 9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5M12 12v10',
  focus: 'M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5 M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
  x: 'm6 6 12 12M18 6 6 18',
  aim: 'm3 10 18-7-7 18-3-8z',
  upload: 'M12 15V3m-5 5 5-5 5 5M3 16v5h18v-5',
  refresh: 'M20 8a9 9 0 0 0-16-2m0-4v5h5M4 16a9 9 0 0 0 16 2m0 4v-5h-5',
  map: 'm2 5 7-2 6 3 7-2v15l-7 2-6-3-7 2z M9 3v15m6-12v15',
};
function icon(name) {
  const wrap = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  wrap.setAttribute('viewBox', '0 0 24 24');
  wrap.setAttribute('fill', 'none');
  wrap.setAttribute('stroke', 'currentColor');
  wrap.setAttribute('stroke-width', '1.65');
  wrap.setAttribute('stroke-linecap', 'round');
  wrap.setAttribute('stroke-linejoin', 'round');
  wrap.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(wrap.namespaceURI, 'path');
  path.setAttribute('d', icons[name] || '');
  wrap.append(path);
  return wrap;
}
document.querySelectorAll('[data-icon]').forEach((e) => e.append(icon(e.dataset.icon)));
const state = {
  base: null,
  view: 'plan',
  landmarks: [],
  landmark: null,
  record: null,
  authMode: null,
  needsAuth: false,
  level: 'outside',
  coverage: null,
  surfaces: [],
  recommendations: [],
  surface: null,
  fieldPoint: null,
  shade: true,
  manualView: false,
  selected: null,
  editing: false,
  stage: 'eye',
  eye: null,
  target: null,
  sequence: 0,
  feedSeq: 0,
  sending: false,
  page: 0,
};
const map = new AtlasMap($('#map'), { onPlace: placePoint, onCell: selectCell, onSurface: selectSurface, onField: selectField });
const statuses = {
  queued: 'В очереди',
  processing: 'Обрабатывается',
  verified: 'Подтверждена',
  unverified: 'Мало данных',
  review: 'На проверке',
  rejected: 'Отклонена',
  duplicate: 'Повтор',
};
const states = { needed: 'Нужны фото', partial: 'Мало ракурсов', covered: 'Достаточно' };
const dateText = (s) => {
  const d = new Date(s);
  return isNaN(d)
    ? ''
    : d.toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
};
const format = (n) => Number(n).toLocaleString('ru-RU', { maximumFractionDigits: 2 });
const pos = (p) => (p ? 'X ' + format(p.x) + ' · Z ' + format(p.z) : 'не отмечена');
const levelName = (n) => (n === 'outside' ? 'Улица' : 'Этаж ' + n);
const serverUrl = (url) =>
  typeof url === 'string' && url.startsWith('/api/') && !url.includes('\\') ? url : null;
async function api(url, opts = {}) {
  const res = await fetch(url, { headers: { Accept: 'application/json' }, ...opts });
  let data;
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (res.status === 401) {
    state.needsAuth = true;
    if (state.authMode === 'invite') location.assign('/join');
    throw Error('Сессия истекла. Войдите снова.');
  }
  if (!res.ok)
    throw Error(typeof data.detail === 'string' ? data.detail : 'Сервис вернул ошибку (' + res.status + ').');
  return data;
}
function error(msg) {
  const e = $('#global-error');
  e.hidden = !msg;
  e.textContent = msg;
  if (msg && state.needsAuth) {
    const signIn = el('a', 'secondary', 'Войти');
    signIn.href = state.authMode === 'sites' ? '/signin-with-chatgpt?return_to=/' : '/';
    signIn.target = '_top';
    e.append(' ', signIn);
  }
}
function fail(msg) {
  error(msg);
}
function info(text, ok = false) {
  const n = $('#upload-message');
  n.textContent = text;
  n.classList.toggle('ok', ok);
  n.hidden = !text;
}
function openDialog(title, ...children) {
  const d = $('#dialog');
  $('#dialog-title').textContent = title;
  $('#dialog-body').replaceChildren(...children);
  if (!d.open) d.showModal();
}
function closeDialog() {
  $('#dialog').close();
}
$('#dialog-close').onclick = closeDialog;
$('#dialog').addEventListener('click', (e) => {
  if (e.target === $('#dialog')) {
    const b = e.target.getBoundingClientRect();
    if (e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom) closeDialog();
  }
});
$('#help').onclick = () => {
  const tools = [];
  if (state.role === 'curator') {
    const review = el('a', 'secondary', 'Очередь проверки');
    review.href = '/moderate';
    tools.push(review);
  }
  if (state.authMode === 'sites') {
    const signOut = el('a', 'secondary', 'Выйти через ChatGPT');
    signOut.href = '/signout-with-chatgpt?return_to=/';
    signOut.target = '_top';
    tools.push(signOut);
  } else if (state.authMode === 'invite') {
    const logout = el('button', 'secondary', 'Выйти на этом устройстве');
    logout.onclick = async () => {
      try {
        await api('/api/logout', { method: 'POST' });
        location.assign('/join');
      } catch (e) {
        fail(e.message);
        closeDialog();
      }
    };
    tools.push(logout);
  }
  openDialog(
    'Об атласе',
    el(
      'p',
      '',
      'Снимки участников закрытой группы помогают восстановить кампус Пироговского университета в 3D. У каждого кадра есть место съёмки, этаж и направление взгляда.',
    ),
    el(
      'p',
      '',
      'Цвет показывает, насколько нужен конкретный ракурс. Покрытие меняется после подтверждения независимых кадров. Копии, спорные геометки и снимки с одной позиции не закрывают пробел на карте.',
    ),
    el('p', '', 'Проверенные превью доступны участникам группы. Свои заявки можно открыть в истории.'),
    ...tools,
  );
};
const finder = new LandmarkSearch(chooseLandmark);
let scene, scenePromise;
function lookupCell(id) {
  return state.recommendations.find((c) => c.id === id) || state.coverage?.cells.find((c) => c.id === id);
}
function shotCoordinates(cell) {
  const eye = { x: cell.x, z: cell.z },
    target = { x: cell.mapped_target_x ?? cell.target_x, z: cell.mapped_target_z ?? cell.target_z };
  if (Number.isFinite(cell.camera_y)) eye.y = cell.camera_y;
  if (Number.isFinite(cell.target_y)) target.y = cell.target_y;
  return { eye, target };
}
function displayedPose() {
  if (state.editing) return { eye: state.eye, target: state.target };
  if (state.record) return state.record;
  const cell = lookupCell(state.selected);
  return cell ? shotCoordinates(cell) : {};
}
function syncLandmarks() {
  const local = state.landmarks.filter((item) => item.level === state.level);
  const chosen = state.landmark?.level === state.level ? state.landmark : null;
  map.setLandmarks(local, chosen);
  scene?.setLandmarks(local, chosen);
  $('#landmark-choice').hidden = !chosen;
  if (chosen) {
    $('#landmark-name').textContent = chosen.label;
    $('#landmark-note').textContent = note(chosen);
  }
}
function zoomTo(p) {
  map.zoomTo(p.x, p.z);
  scene?.zoomTo(p.x, p.z);
}
async function chooseLandmark(item) {
  if (state.sending) return;
  state.landmark = item;
  if (state.level !== item.level) await setLevel(item.level);
  if (state.landmark !== item || state.level !== item.level) return;
  syncLandmarks();
  if (located(item)) zoomTo(item);
  else {
    map.fit();
    scene?.fit();
  }
}
$('#clear-landmark').onclick = () => {
  state.landmark = null;
  finder.input.value = '';
  syncLandmarks();
  finder.input.focus();
};
function perspective(on = false) {
  $('#eye-view-label').textContent = on ? 'Вернуться к обзору' : 'Вид из точки';
  $('#eye-view').setAttribute('aria-pressed', String(on));
  const pose = displayedPose();
  $('#eye-view').hidden = state.view !== '3d' || !scene || !pose.eye || !pose.target;
  $('#zoom-in').disabled = on;
  $('#zoom-out').disabled = on;
}
function sceneMessage(text) {
  const n = $('#scene-status');
  n.textContent = text;
  n.hidden = !text;
}
function showMiss(message) {
  if (state.editing) info(message);
  sceneMessage(message);
}
async function switchView(view, automatic = false) {
  state.view = view;
  const model = view === '3d';
  $('#view-3d').setAttribute('aria-pressed', String(model));
  $('#view-plan').setAttribute('aria-pressed', String(!model));
  $('.map-frame').classList.toggle('is-3d', model);
  $('#map').toggleAttribute('hidden', model);
  $('#scene-3d').hidden = !model;
  $('#view-hint').hidden = !model;
  if (!model) {
    scene?.leaveEye();
    scene?.setVisible(false);
    perspective(false);
    map.render();
    refreshPose(false);
    return;
  }
  if (!scene) {
    sceneMessage('Загружаем модель кампуса…');
    try {
      scenePromise ||= import('./scene3d.js').then((m) =>
        m.makeView({
          context: map.context || [],
          onPlace: placePoint,
          onCell: selectCell,
          onSurface: selectSurface,
          onField: selectField,
          onMiss: showMiss,
          onPerspective: perspective,
          cameraAllowed,
        }),
      );
      scene = await scenePromise;
    } catch (err) {
      scenePromise = null;
      if (automatic && state.view === '3d' && !state.manualView) {
        await switchView('plan');
        $('#coverage-note').textContent =
          '3D недоступен в этом браузере. На плане показаны те же оценки поверхностей.';
        return;
      }
      sceneMessage(
        'Не удалось открыть 3D. ' +
          (err.message?.includes('WebGL') ? 'Для просмотра нужен WebGL 2.' : err.message || '') +
          ' Можно продолжить на плане.',
      );
      return;
    }
  }
  if (state.view !== '3d') {
    scene.setVisible(false);
    return;
  }
  scene.setVisible(true);
  scene.setLayer(layer());
  drawSurfaces();
  syncLandmarks();
  renderPoints();
  refreshPose(false);
  if (located(state.landmark)) scene.zoomTo(state.landmark.x, state.landmark.z);
  else if (state.record?.eye) scene.zoomTo(state.record.eye.x, state.record.eye.z);
  $('#scene-3d').dataset.ready = 'true';
  sceneMessage('');
  perspective(scene.fp);
}
$('#view-3d').onclick = () => {
  state.manualView = true;
  return switchView('3d');
};
$('#view-plan').onclick = () => {
  state.manualView = true;
  return switchView('plan');
};
$('#eye-view').onclick = () => scene?.switchEye();
$('#view-hint').onclick = () =>
  openDialog(
    'Как работать с 3D-моделью',
    el(
      'p',
      '',
      'Перетащите модель, чтобы повернуть её. Для сдвига удерживайте правую кнопку мыши или потяните двумя пальцами. Колесо и щипок меняют масштаб.',
    ),
    el(
      'p',
      '',
      'Выберите этаж для разреза здания. В форме снимка сначала нажмите на пол в месте съёмки, затем на видимую поверхность объекта. Камера будет на 1,6 м выше места нажатия.',
    ),
    el(
      'p',
      '',
      '«Вид из точки» показывает перспективу камеры. Потяните, чтобы осмотреться, и нажмите «Вернуться к обзору» для продолжения разметки.',
    ),
  );
const activeView = () => (state.view === '3d' ? scene : map);
$('#fit').onclick = () => activeView()?.fit();
$('#zoom-in').onclick = () => activeView()?.scaleAt(1.38);
$('#zoom-out').onclick = () => activeView()?.scaleAt(1 / 1.38);
function layer() {
  return state.base?.layers.find((l) => l.id === state.level);
}
function setEditing(on, preset = null) {
  if (state.sending) return;
  state.record = null;
  scene?.leaveEye();
  sceneMessage('');
  state.editing = on;
  state.stage = 'eye';
  const pose = preset ? shotCoordinates(preset) : {};
  state.eye = pose.eye || null;
  state.target = pose.target || null;
  if (preset) state.stage = 'done';
  $('#upload-card').hidden = !on;
  $('#browse-card').hidden = on;
  $('#new-submission').hidden = on;
  drawSurfaces();
  $('#upload').reset();
  $('#file-name').textContent = 'Выбрать файл';
  $('#coordinate-details').open = false;
  info('');
  refreshPose();
}
function start(preset = null) {
  if (location.hash === '#submissions') {
    history.replaceState(null, '', '#map');
    drawPage();
  }
  setEditing(true, preset);
  if (preset) {
    map.focus(preset.x, preset.z);
    scene?.frameShot(state.eye, state.target);
  }
  if (window.innerWidth <= 700) $('#map-screen').scrollIntoView({ block: 'start' });
}
$('#new-submission').onclick = () => start();
$('#cancel').onclick = () => setEditing(false);
const inputIds = { eye: ['#eye-x', '#eye-z'], target: ['#target-x', '#target-z'] };
function refreshPose(fill = true) {
  if (fill)
    Object.entries(inputIds).forEach(([key, fields]) =>
      fields.forEach((f, i) => {
        $(f).value = state[key] ? state[key][i ? 'z' : 'x'] : '';
      }),
    );
  $('#set-eye').setAttribute('aria-pressed', String(state.stage === 'eye'));
  $('#set-target').setAttribute('aria-pressed', String(state.stage === 'target'));
  let guide =
    state.stage === 'eye'
      ? state.view === '3d'
        ? 'Нажмите на пол в месте съёмки'
        : 'Нажмите в месте съёмки'
      : 'Нажмите на объект в кадре';
  if (!state.eye && !state.target)
    $('#pose-summary').textContent = 'Укажите на плане или модели, откуда снят кадр.';
  else {
    const poseText = (p) => pos(p) + (Number.isFinite(p?.y) ? ' · Y ' + format(p.y) + ' м' : '');
    $('#pose-summary').textContent =
      'Камера: ' + poseText(state.eye) + '. Цель: ' + poseText(state.target) + '.';
  }
  if (state.eye && state.target && state.stage === 'done') guide = 'Камера и цель отмечены';
  $('#gps-entry').hidden = state.level !== 'outside';
  $('#map-guide').hidden = !state.editing;
  $('#map-guide').textContent = guide;
  const { eye, target } = displayedPose();
  map.setMarking(state.editing ? state.stage : false, eye, target);
  scene?.setPose(state.editing ? state.stage : false, eye, target);
  perspective(scene?.fp);
  if (state.view === 'plan') map.render();
}
function pick(stage) {
  scene?.leaveEye();
  sceneMessage('');
  state.stage = stage;
  refreshPose(false);
  if (window.innerWidth <= 700) $('#map-screen').scrollIntoView({ block: 'start' });
}
$('#set-eye').onclick = () => pick('eye');
$('#set-target').onclick = () => pick('target');
function cameraAllowed(p) {
  const l = layer();
  if (!l || !p) return false;
  const b = l.bounds;
  if (p.x < b[0] || p.z < b[1] || p.x > b[2] || p.z > b[3]) return false;
  function inside(ring) {
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [x0, z0] = ring[j],
        [x1, z1] = ring[i];
      if (z0 > p.z !== z1 > p.z && p.x < ((x1 - x0) * (p.z - z0)) / (z1 - z0) + x0) inside = !inside;
    }
    return inside;
  }
  const cover = l.features.some(
    (f) =>
      f.kind === (state.level === 'outside' ? 'building' : 'floor') &&
      inside(f.outline) &&
      !(f.holes || []).some(inside),
  );
  return state.level === 'outside' ? !cover : cover;
}
function placePoint(p) {
  if (!state.editing || state.sending) return;
  if (state.stage === 'done') {
    info('Для изменения нажмите «Камера» или «Цель».', true);
    return;
  }
  const point = { x: Math.round(p.x * 100) / 100, z: Math.round(p.z * 100) / 100 };
  if (state.stage === 'eye' && !cameraAllowed(point)) {
    info('Положение камеры вне выбранного уровня. Выберите точку внутри этажа или переключитесь на улицу.');
    return;
  }
  if (Number.isFinite(p.y)) point.y = Math.round(p.y * 100) / 100;
  sceneMessage('');
  state[state.stage] = point;
  state.stage =
    state.stage === 'eye' && !state.target ? 'target' : state.eye && state.target ? 'done' : 'eye';
  info('');
  refreshPose();
}
Object.entries(inputIds).forEach(([key, [a, b]]) => {
  const update = () => {
    const ax = $(a),
      bz = $(b);
    state[key] =
      ax.value !== '' &&
      bz.value !== '' &&
      Number.isFinite(ax.valueAsNumber) &&
      Number.isFinite(bz.valueAsNumber)
        ? { x: ax.valueAsNumber, z: bz.valueAsNumber }
        : null;
    state.stage = state.eye && state.target ? 'done' : state.eye ? 'target' : 'eye';
    info('');
    refreshPose(false);
  };
  $(a).oninput = update;
  $(b).oninput = update;
});
$('#gps').onclick = () => {
  if (!navigator.geolocation) {
    info('Браузер не предоставляет геопозицию. Отметьте позицию на карте.');
    return;
  }
  info('Определяем положение по разрешению браузера…', true);
  navigator.geolocation.getCurrentPosition(
    (location) => {
      if (!state.editing || state.level !== 'outside') return;
      const g = state.base.georef,
        here = location.coords;
      const east = (here.longitude - g.anchor.longitude) * g.metres_per_degree.longitude,
        north = (here.latitude - g.anchor.latitude) * g.metres_per_degree.latitude;
      const xy = (axis) => east * g.axes_east_north[axis][0] + north * g.axes_east_north[axis][1];
      const x = g.anchor.x_m + xy('x'),
        z = g.anchor.z_m + xy('z'),
        b = layer().bounds;
      if (x < b[0] || x > b[2] || z < b[1] || z > b[3]) {
        info('Геопозиция за пределами кампуса. Укажите место съёмки на схеме.');
        return;
      }
      state.eye = { x: Math.round(x * 100) / 100, z: Math.round(z * 100) / 100 };
      state.stage = 'target';
      const accuracy = Math.max(1, Math.min(150, Math.ceil(here.accuracy)));
      const select = $('#accuracy');
      let opt = [...select.options].find((o) => o.value === String(accuracy));
      if (!opt) {
        opt = new Option('Около ' + accuracy + ' м', String(accuracy));
        select.add(opt);
      }
      select.value = String(accuracy);
      map.focus(state.eye.x, state.eye.z);
      scene?.zoomTo(state.eye.x, state.eye.z);
      info('Проверьте отметку телефона и выберите цель.', true);
      refreshPose();
    },
    () => info('Геопозиция недоступна. Укажите место съёмки на схеме.'),
    { enableHighAccuracy: true, timeout: 14000 },
  );
};
$('#file-hint').textContent = 'JPEG, PNG, WebP или видео MP4, MOV, WebM. До 48 МиБ и 2 минут.';
$('#consent').nextElementSibling.textContent =
  'У меня есть право передать файл. Разрешаю использовать его для реконструкции и показывать проверенное превью.';
$('#file').onchange = () => {
  const f = $('#file').files[0];
  $('#file-name').textContent = f ? f.name : 'Выбрать файл';
  info('');
};
async function setLevel(id) {
  if (!state.base || state.sending) return;
  const changed = state.level !== id;
  if (changed) {
    sceneMessage('');
    state.record = null;
    if (state.landmark?.level !== id) {
      state.landmark = null;
      finder.input.value = '';
    }
  }
  state.level = id;
  state.selected = null;
  state.coverage = null;
  state.surfaces = [];
  state.recommendations = [];
  state.surface = null;
  state.fieldPoint = null;
  drawSurfaces();
  $('#recommendation-section').hidden = true;
  const generation = ++state.sequence;
  $('#floor').value = id === 'outside' ? '' : id;
  $('.floor-select').classList.toggle('on', id !== 'outside');
  $('#outside-btn').setAttribute('aria-pressed', String(id === 'outside'));
  if (state.editing && changed) {
    const hadPose = state.eye || state.target;
    state.eye = state.target = null;
    state.stage = 'eye';
    info(hadPose ? 'На новом уровне отметьте камеру и цель заново.' : '', true);
  }
  $('#priority-filter').value = 'all';
  $('#points').replaceChildren(el('p', 'empty', 'Загружаем точки…'));
  $('#point-detail').hidden = true;
  map.setLayer(layer());
  scene?.setLayer(layer());
  syncLandmarks();
  refreshPose();
  try {
    const c = await api('/api/coverage?level=' + encodeURIComponent(id));
    if (generation !== state.sequence) return;
    acceptCoverage(c, true);
    error('');
  } catch (e) {
    if (generation !== state.sequence) return;
    $('#points').replaceChildren(el('p', 'empty', 'Данные покрытия не загрузились.'));
    fail(e.message);
  }
}
let coverageTimer;
function acceptCoverage(c, reset) {
  state.coverage = c;
  state.surfaces = surfaceData(c);
  state.recommendations = choices(c);
  if (reset) $('#all-stations').open = !state.recommendations.length;
  drawSurfaces();
  renderPoints();
  scheduleCoverageUpdate();
}
function scheduleCoverageUpdate() {
  clearTimeout(coverageTimer);
  const c = state.coverage;
  if (!c || (!c.probability_pending && !Array.isArray(c.surfaces))) return;
  const level = state.level,
    generation = state.sequence;
  coverageTimer = setTimeout(
    async () => {
      if (state.sequence !== generation) return;
      if (document.hidden || $('#map-screen').hidden || state.sending) {
        scheduleCoverageUpdate();
        return;
      }
      try {
        const current = await api('/api/coverage?level=' + encodeURIComponent(level), { cache: 'no-store' });
        if (state.sequence !== generation) return;
        // Preserve focus, the current section and uploaded photographs while inspectors work.
        if (JSON.stringify(current) !== JSON.stringify(state.coverage)) acceptCoverage(current, false);
        else scheduleCoverageUpdate();
      } catch {
        if (state.sequence === generation && !state.needsAuth) scheduleCoverageUpdate();
      }
    },
    c.probability_pending ? 12000 : 60000,
  );
}
$('#floor').onchange = () => setLevel($('#floor').value || 'outside');
$('#outside-btn').onclick = () => setLevel('outside');
function caption(c) {
  const known = {
    'Тыльная продольная плоскость': 'Задний фасад корпуса',
    'Северо-западная торцевая плоскость': 'Северо-западный торец',
    'Внутренний двор центра': 'Двор Центра им. Когана',
  };
  const dirs = { 'X+': 'северо-запад', 'X−': 'юго-восток', 'Z+': 'северо-восток', 'Z−': 'юго-запад' };
  const side = /^(Библиотека · сторона |Сторона )([XZ][+−])$/.exec(c.label);
  return (
    known[c.label] ||
    (side
      ? (side[1].startsWith('Библиотека') ? 'Библиотека' : 'Центр им. Когана') + ' · ' + dirs[side[2]]
      : c.label)
  );
}
function priorityStyle(c) {
  return c.state === 'needed' && c.archive_evidence ? 'Известный вид' : states[c.state] || 'Точка';
}
function targetEvidence(point) {
  if (point.surface_id) return state.surfaces.find((s) => s.id === point.surface_id);
  const field = coverageField(state.coverage);
  if (point.field_cell && field)
    return fieldCell(field, point.target_x, point.target_z) || { state: 'unseen', independent_views: 0 };
  return null;
}
function drawSurfaces() {
  const c = state.coverage,
    field = coverageField(c),
    pending = Boolean(c?.probability_pending),
    hasData = field || Array.isArray(c?.surfaces) || pending;
  const visible = Boolean(hasData && !pending && state.shade);
  map.setCoverage(state.surfaces, visible, state.surface, field);
  scene?.setCoverage(state.surfaces, visible, state.surface, field);
  $('#surface-key').hidden = !hasData;
  $('#station-key').hidden = hasData;
  $('#coverage-toggle').disabled = pending || (!field && !state.surfaces.length);
  $('#coverage-toggle').setAttribute('aria-pressed', String(visible));
  const note = $('#coverage-note');
  const unit = state.level === 'outside' ? 'территории' : 'этажа';
  note.textContent = pending
    ? 'Покрытие пересчитывается после проверки снимков.'
    : state.shade
      ? (field ? (Number.isFinite(field.state_counts?.unseen) ? 'Без подтверждённых ракурсов — ' +
          format(field.state_counts.unseen) + ' из ' + format(field.scoped_cell_count) + ' ячеек ' + unit +
          '. Шаг сетки ' + format(field.step_m) + ' м.' : 'Красным показаны участки без подтверждённых ракурсов.')
          : 'Доступны оценки отдельных поверхностей. Данные о покрытии всей площади ещё не загружены.')
      : 'Подсветка поверхностей скрыта.';
  const anchor = visible && state.surfaces.find((s) => s.id === state.surface);
  const at = visible && field && state.fieldPoint;
  const cell = at?.ground && fieldCell(field, at.x, at.z);
  const s = anchor || (at && {
    label: at.ground ? (state.level === 'outside' ? 'Участок территории' : 'Участок этажа') : 'Поверхность модели',
    state: 'unseen', independent_views: 0, ...cell,
  });
  const label = $('#surface-label');
  label.hidden = !s || state.editing;
  label.textContent = s ? s.label + ' · ' + surfaceStatus(s) : '';
  const detail = $('#surface-detail');
  detail.hidden = !s;
  if (!s) {
    detail.replaceChildren();
    return;
  }
  const heading = el('div', 'surface-head');
  heading.append(
    el('strong', '', s.label),
    el('span', 'estimate-tag', surfaceStatus(s)),
  );
  const texts = [];
  if (at) texts.push('X ' + format(at.x) + ' м · Z ' + format(at.z) + ' м.');
  if (Number.isFinite(s.independent_views)) texts.push('Независимых ракурсов: ' + s.independent_views + '.');
  if (Number.isFinite(s.p_need) && tone(s) !== 'unseen') texts.push('Вероятность нехватки ракурсов ' + pct(s.p_need) + '.');
  if (s.independent_views >= 2 && Number.isFinite(s.angular_spread_deg))
    texts.push('Разброс направлений: ' + format(s.angular_spread_deg) + '°.');
  if (s.kind === 'plan_projection') texts.push('Полоса у стены показывает проекцию на план.');
  if (anchor && !corners(s)) texts.push('Положение показано на плане. Трёхмерная плоскость уточняется.');
  detail.replaceChildren(heading, el('p', '', texts.join(' ')));
  const choice = anchor &&
    (state.recommendations.find((p) => p.surface_id === s.id) || c.cells.find((p) => p.surface_id === s.id));
  if (choice && !state.editing) {
    const button = el('button', 'secondary', 'Откуда снять');
    button.id = 'surface-camera';
    button.onclick = () => chooseStation(choice);
    detail.append(button);
  }
}
function selectSurface(id) {
  if (state.editing || !state.shade) return;
  state.surface = id;
  state.fieldPoint = null;
  drawSurfaces();
}
function selectField(point, ground) {
  if (state.editing || !state.shade) return;
  state.surface = null;
  state.fieldPoint = { x: point.x, z: point.z, ground };
  drawSurfaces();
}
$('#coverage-toggle').onclick = () => {
  state.shade = !state.shade;
  drawSurfaces();
};
$('#coverage-help').onclick = () =>
  openDialog(
    'Как оценены слепые зоны',
    el(
      'p',
      '',
      'Красным показаны участки без подтверждённых ракурсов. Цвет пола отражает видимые зоны на плане, а у отдельных стен и фасадов есть собственные оценки. Нажмите на участок, чтобы узнать число независимых ракурсов.',
    ),
    el(
      'p',
      '',
      'Модель учитывает качество подтверждённых снимков, разнос камер и угол съёмки. Повтор одного кадра с той же позиции почти не меняет покрытие. Значения пока не откалиброваны на контрольных съёмках.',
    ),
    el(
      'p',
      '',
      'Полосы на плане обозначают отдельные стены. Цифрами отмечены предложенные позиции камеры. Для съёмки можно выбрать любую доступную точку.',
    ),
  );
function renderRecommendations() {
  const ranked = state.recommendations.length > 0;
  $('#station-title').textContent = ranked ? 'Рекомендуемые ракурсы' : 'Точки съёмки';
  $('#station-intro').textContent = ranked
    ? 'Выберите предложенную точку, чтобы увидеть, где встать и куда направить камеру.'
    : 'С каких позиций сейчас полезнее снимать.';
  $('#recommendation-section').hidden = !ranked;
  const box = $('#recommendations');
  box.replaceChildren();
  for (const [i, p] of state.recommendations.entries()) {
    const btn = el('button', 'point-row' + (state.selected === p.id ? ' selected' : ''));
    btn.type = 'button';
    btn.dataset.cell = p.id;
    btn.setAttribute('aria-pressed', String(state.selected === p.id));
    const copy = el('span', 'row-copy');
    const count = p.surface_ids?.length || 1;
    const subjects = count === 1 ? '1 участок' : count + ' ' + (count < 5 ? 'участка' : 'участков');
    const target = targetEvidence(p);
    const status = target && tone(target) === 'unseen' ? tones.unseen.label : subjects + ' в кадре · риск нехватки ' + pct(p.p_need);
    copy.append(
      el('strong', '', caption(p)),
      el('small', '', 'Камера ' + pos(p)),
      el('small', '', status),
    );
    const arrow = el('span', 'row-tail');
    arrow.append(icon('aim'));
    btn.append(el('span', 'rank', String(i + 1)), copy, arrow);
    btn.onclick = () => chooseStation(p);
    box.append(btn);
  }
}
async function chooseStation(station) {
  if (state.editing || state.sending) return;
  state.manualView = true;
  $('#priority-filter').value = 'all';
  const level = state.level;
  selectCell(station.id);
  await switchView('3d');
  if (state.level !== level || state.selected !== station.id || state.view !== '3d') return;
  const { eye, target } = shotCoordinates(station);
  scene?.frameShot(eye, target);
  if (window.innerWidth <= 700) $('#map-screen').scrollIntoView({ block: 'start' });
}
function renderPoints() {
  const filter = $('#priority-filter').value,
    cells = state.coverage?.cells || [];
  const frequency = new Map();
  const items = cells
    .filter((c) => filter === 'all' || c.state === filter)
    .map((c) => {
      const rank = frequency.get(c.label) || 0;
      frequency.set(c.label, rank + 1);
      return { c, rank };
    })
    .sort((a, b) => b.c.priority - a.c.priority || a.rank - b.rank)
    .map((item) => item.c);
  if (
    state.selected &&
    !items.some((c) => c.id === state.selected) &&
    !state.recommendations.some((c) => c.id === state.selected)
  ) {
    state.selected = null;
    refreshPose(false);
    $('#point-detail').hidden = true;
  }
  renderRecommendations();
  $('#station-count').textContent = String(cells.length);
  const topOnly = !$('#all-stations').open && state.recommendations.length;
  const markers = topOnly ? state.recommendations.slice() : items;
  const chosen = lookupCell(state.selected);
  if (topOnly && chosen && !markers.some((m) => m.id === chosen.id)) markers.push(chosen);
  map.setPoints(markers);
  map.setSelection(state.selected);
  scene?.setPoints(markers, state.selected);
  const list = $('#points');
  list.replaceChildren();
  if (!items.length) {
    list.append(el('p', 'empty', 'Таких ракурсов на выбранном уровне пока нет.'));
    return;
  }
  items.forEach((c, i) => {
    const row = el('button', 'point-row' + (c.id === state.selected ? ' selected' : ''));
    row.type = 'button';
    row.dataset.cell = c.id;
    row.setAttribute('aria-pressed', String(c.id === state.selected));
    const rank = el('span', 'point-status ' + c.state, String(i + 1));
    const copy = el('span', 'row-copy');
    copy.append(el('strong', '', caption(c)), el('small', '', priorityStyle(c) + ' · ' + pos(c)));
    row.append(rank, copy, el('span', 'row-tail', '›'));
    row.onclick = () => selectCell(c.id);
    list.append(row);
  });
}
function selectCell(id) {
  const c = lookupCell(id);
  if (!c || state.editing) return;
  state.record = null;
  scene?.leaveEye();
  state.selected = id;
  state.surface = c.surface_id || null;
  state.fieldPoint = c.field_cell ? { x: c.target_x, z: c.target_z, ground: true } : null;
  drawSurfaces();
  refreshPose(false);
  renderPoints();
  map.focus(c.x, c.z);
  scene?.zoomTo(c.x, c.z);
  const d = $('#point-detail'),
    inner = el('div', 'point-detail-wrap'),
    button = el('button', 'primary full', 'Снять с этой точки');
  button.onclick = () => start(c);
  const surface = state.surfaces.find((p) => p.id === c.surface_id);
  const target = targetEvidence(c);
  inner.append(
    el(
      'span',
      'mini-label ' + (c.state || 'needed'),
      target ? surfaceStatus(target) : states[c.state] || 'Точка съёмки',
    ),
    el('h3', '', caption(c)),
  );
  if (surface && surface.label !== caption(c)) inner.append(el('p', '', 'В кадре: ' + surface.label + '.'));
  if (c.reason) inner.append(el('p', '', c.reason));
  if (Number.isFinite(c.expected_gain))
    inner.append(
      el('p', '', 'Ожидаемое снижение суммарной нехватки: ' + format(c.expected_gain) + ' участка.'),
    );
  inner.append(button);
  d.replaceChildren(inner);
  d.hidden = false;
}
$('#priority-filter').onchange = renderPoints;
$('#all-stations').ontoggle = renderPoints;
$('#upload').onsubmit = async (e) => {
  e.preventDefault();
  if (state.sending) return;
  if (!state.eye || !state.target) {
    info('Укажите положение камеры и цель на схеме или введите обе пары координат.');
    return;
  }
  if (!cameraAllowed(state.eye)) {
    info('Положение камеры вне выбранного уровня. Проверьте этаж и координаты.');
    return;
  }
  if (Math.hypot(state.eye.x - state.target.x, state.eye.z - state.target.z) < 0.18) {
    info('Камера и цель должны находиться в разных точках.');
    return;
  }
  const f = $('#file').files[0];
  if (!f || !f.size || f.size > 48 * 1024 * 1024) {
    info('Выберите непустой файл размером до 48 МиБ.');
    return;
  }
  const form = new FormData();
  const values = {
    level: state.level,
    x: state.eye.x,
    z: state.eye.z,
    target_x: state.target.x,
    target_z: state.target.z,
    accuracy: $('#accuracy').value,
    source: $('#source').value.trim(),
    consent: String($('#consent').checked),
  };
  if (Number.isFinite(state.eye.y)) values.camera_y = state.eye.y;
  if (Number.isFinite(state.target.y)) values.target_y = state.target.y;
  Object.entries(values).forEach(([k, v]) => form.append(k, String(v)));
  form.append('file', f);
  state.sending = true;
  const formEls = [
    ...$('#upload').querySelectorAll('input,button,select'),
    $('#floor'),
    $('#outside-btn'),
    $('#cancel'),
  ];
  for (const control of formEls) control.disabled = true;
  info(
    state.authMode === 'sites'
      ? 'Загружаем материал в очередь проверки…'
      : 'Загружаем материал и проверяем кадр…',
    true,
  );
  try {
    const result = await api('/api/submissions', { method: 'POST', body: form });
    state.sending = false;
    setEditing(false);
    await setLevel(state.level);
    const history = el('button', 'primary', 'Мои заявки');
    history.onclick = () => {
      closeDialog();
      location.hash = 'submissions';
    };
    openDialog(
      'Кадр принят',
      el('p', '', statuses[result.status] || result.status),
      el('p', '', result.reason || 'Результат обработки сохранён в истории заявок.'),
      history,
    );
  } catch (err) {
    info(err.message);
  } finally {
    state.sending = false;
    formEls.forEach((control) => (control.disabled = false));
  }
};
function displayItemName(row) {
  return row.source || (row.kind === 'video' ? 'Видео кампуса' : 'Фотография кампуса');
}
async function detail(id) {
  try {
    const row = await api('/api/submissions/' + encodeURIComponent(id));
    const nodes = [];
    if (serverUrl(row.preview_url)) {
      const im = el('img');
      im.alt = displayItemName(row);
      im.src = row.preview_url;
      nodes.push(im);
    }
    nodes.push(
      el('p', '', levelName(row.level) + ' · ' + dateText(row.created_at)),
      el('p', '', (statuses[row.status] || row.status) + '. ' + (row.reason || '')),
      el(
        'p',
        '',
        'Исходная отметка камеры: ' + pos(row) + '. Цель: ' + pos({ x: row.target_x, z: row.target_z }) + '.',
      ),
    );
    if (Number.isFinite(row.camera_y) || Number.isFinite(row.target_y)) {
      const heights = [];
      if (Number.isFinite(row.camera_y)) heights.push('камера ' + format(row.camera_y) + ' м');
      if (Number.isFinite(row.target_y)) heights.push('цель ' + format(row.target_y) + ' м');
      nodes.push(el('p', '', 'Высота в модели: ' + heights.join(', ') + '.'));
    }
    if (row.verified_x != null)
      nodes.push(
        el(
          'p',
          '',
          'Подтверждённая отметка: ' +
            levelName(row.verified_level) +
            ' · ' +
            pos({ x: row.verified_x, z: row.verified_z }) +
            '.',
        ),
      );
    const showPose = el('button', 'secondary', 'Посмотреть отметку на модели');
    showPose.id = 'show-record-pose';
    showPose.onclick = async () => {
      closeDialog();
      location.hash = 'map';
      drawPage();
      const verified = Number.isFinite(row.verified_x) && Number.isFinite(row.verified_z);
      const oldLevel = String(row.level),
        level = verified ? String(row.verified_level || row.level) : oldLevel;
      if (state.level !== level) await setLevel(level);
      if (state.level !== level) return;
      setEditing(false);
      const eye = { x: verified ? row.verified_x : row.x, z: verified ? row.verified_z : row.z };
      const target = {
        x: verified ? (row.verified_target_x ?? row.target_x) : row.target_x,
        z: verified ? (row.verified_target_z ?? row.target_z) : row.target_z,
      };
      if (!verified || (level === oldLevel && eye.x === row.x && eye.z === row.z)) eye.y = row.camera_y;
      if (!verified || (level === oldLevel && target.x === row.target_x && target.z === row.target_z))
        target.y = row.target_y;
      state.record = { eye, target };
      state.landmark = null;
      state.selected = null;
      syncLandmarks();
      await switchView('3d');
      zoomTo(eye);
      refreshPose(false);
      $('#map-screen').scrollIntoView({ block: 'start' });
    };
    nodes.push(showPose);
    for (const pair of row.pairs || [])
      for (const [kind, url] of Object.entries(pair.artifacts || {})) {
        if (!serverUrl(url)) continue;
        const a = el(
          'a',
          'secondary',
          kind === 'cloud'
            ? 'Облако точек'
            : kind === 'mosaic'
              ? 'Совмещённые кадры'
              : 'Результат сопоставления',
        );
        a.href = url;
        a.target = '_blank';
        a.rel = 'noopener';
        nodes.push(a);
      }
    for (const part of row.assembly?.components || []) {
      const url = serverUrl(part.artifacts?.mosaic);
      if (!url) continue;
      const link = el('a', 'secondary', 'Открыть общую мозаику');
      link.href = url;
      link.target = '_blank';
      link.rel = 'noopener';
      nodes.push(link);
    }
    openDialog(displayItemName(row), ...nodes);
  } catch (e) {
    fail(e.message);
  }
}
async function loadFeed() {
  const generation = ++state.feedSeq,
    offset = state.page * 25,
    container = $('#feed');
  container.replaceChildren(el('p', 'empty', 'Загружаем заявки…'));
  try {
    const data = await api('/api/submissions?mine=true&limit=25&offset=' + offset);
    if (generation !== state.feedSeq) return;
    error('');
    container.replaceChildren();
    if (!data.items.length) {
      const empty = el('div', 'feed-empty'),
        button = el('button', 'primary', 'Добавить снимок');
      button.onclick = () => start();
      empty.append(
        el('h2', '', offset ? 'На этой странице нет заявок' : 'Пока нет заявок'),
        el(
          'p',
          '',
          offset
            ? 'Вернитесь на предыдущую страницу.'
            : 'Здесь появятся материалы, которые вы отправите в атлас.',
        ),
        button,
      );
      container.append(empty);
    }
    for (const row of data.items) {
      const btn = el('button', 'feed-row'),
        thumb = el('span', 'feed-pic');
      if (serverUrl(row.preview_url)) {
        const im = el('img');
        im.alt = '';
        im.src = row.preview_url;
        im.loading = 'lazy';
        thumb.append(im);
      } else thumb.append(icon('camera'));
      const copy = el('span', 'row-copy');
      copy.append(
        el('strong', '', displayItemName(row)),
        el('small', '', levelName(row.level) + ' · ' + dateText(row.created_at)),
      );
      btn.append(
        thumb,
        copy,
        el('span', 'feed-state ' + row.status, statuses[row.status] || row.status),
        el('span', 'row-tail', '›'),
      );
      btn.onclick = () => detail(row.id);
      container.append(btn);
    }
    if (offset || offset + data.items.length < data.total) {
      const bar = el('div', 'feed-toolbar'),
        prev = el('button', 'secondary', 'Назад'),
        next = el('button', 'secondary', 'Далее');
      prev.disabled = offset === 0;
      next.disabled = offset + data.items.length >= data.total;
      prev.onclick = () => {
        state.page--;
        loadFeed();
      };
      next.onclick = () => {
        state.page++;
        loadFeed();
      };
      bar.append(prev, next);
      container.append(bar);
    }
  } catch (e) {
    if (generation === state.feedSeq) {
      container.replaceChildren();
      fail(e.message);
    }
  }
}
function drawPage() {
  const feed = location.hash === '#submissions';
  $('#map-screen').hidden = feed;
  $('#feed-screen').hidden = !feed;
  $('#page-title').textContent = feed ? 'Мои заявки' : 'Карта съёмки';
  $('#subtitle').textContent = feed
    ? 'Статусы снимков и результаты привязки к модели.'
    : 'Выберите точку кампуса и добавьте ракурс для 3D-модели.';
  document.title = (feed ? 'Мои заявки' : 'Карта съёмки') + ' · Атлас РНИМУ';
  [
    [$('#nav-map'), !feed],
    [$('#nav-feed'), feed],
  ].forEach(([a, active]) => {
    if (active) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  $('#new-submission').hidden = !feed && state.editing;
  if (feed) {
    state.page = 0;
    loadFeed();
  }
}
$('#refresh').onclick = () => loadFeed();
addEventListener('hashchange', drawPage);
async function boot() {
  drawPage();
  $('#new-submission').disabled = true;
  try {
    const [base, me, context] = await Promise.all([
      api('/api/map'),
      api('/api/me'),
      api('/static/context.json'),
    ]);
    state.base = base;
    state.role = me.role;
    state.authMode = me.auth_mode === 'sites' ? 'sites' : 'invite';
    map.context = context.features;
    const attr = $('#attribution');
    attr.replaceChildren();
    const text = el('span', '', state.base.attribution || 'Схема по модели кампуса РНИМУ.');
    attr.append(text);
    if (state.base.attribution_url === 'https://www.openstreetmap.org/copyright') {
      const a = el('a', '', ' Условия OSM');
      a.href = state.base.attribution_url;
      a.target = '_blank';
      a.rel = 'noopener';
      attr.append(a);
    }
    await setLevel('outside');
    if (
      !state.manualView &&
      !state.editing &&
      location.hash !== '#submissions' &&
      Array.isArray(state.coverage?.surfaces)
    )
      switchView('3d', true);
    api('/api/landmarks')
      .then((data) => {
        state.landmarks = data.items || [];
        finder.load(data);
        syncLandmarks();
      })
      .catch(() => {
        finder.input.placeholder = 'Справочник недоступен';
      });
    $('#new-submission').disabled = false;
  } catch (e) {
    fail('Не удалось открыть карту. ' + e.message);
  }
}
boot();
