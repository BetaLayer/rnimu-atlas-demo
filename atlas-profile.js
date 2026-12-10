(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const dialog = $('ranking-dialog');
  const mine = $('my-submissions');
  const form = $('rank-form');
  const session = window.AtlasSession;
  const statuses = {
    queued: 'В очереди', processing: 'Обрабатывается', verified: 'Подтверждена',
    unverified: 'Мало данных', review: 'На проверке', rejected: 'Отклонена', duplicate: 'Повтор'
  };
  const dateFormat = new Intl.DateTimeFormat('ru-RU', {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});
  const number = new Intl.NumberFormat('ru-RU');
  let profile = null;
  let viewVersion = 0;
  let listVersion = 0;
  let offset = 0;
  let previewUrls = new Set();

  function node(tag, value) {
    const result = document.createElement(tag);
    result.textContent = value;
    return result;
  }
  function notice(message = '') {
    $('ranking-status').hidden = !message;
    $('ranking-status').textContent = message;
  }
  async function request(path, method = 'GET', payload) {
    const options = {method};
    if (payload !== undefined) {
      options.headers = {'Content-Type':'application/json'};
      options.body = JSON.stringify(payload);
    }
    const response = await session.fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = Error(data.detail || 'Не удалось связаться с атласом.');
      error.status = response.status;
      throw error;
    }
    return data;
  }
  function clearMine() {
    ++listVersion;
    offset = 0;
    for (const url of previewUrls) URL.revokeObjectURL(url);
    previewUrls.clear();
    $('my-list').replaceChildren();
    $('my-status').textContent = '';
    $('my-more').hidden = true;
    $('my-more').disabled = false;
  }
  function clearMember() {
    profile = null;
    mine.open = false;
    clearMine();
    $('ranking-member').hidden = $('ranking-standings').hidden = form.hidden = true;
    $('rank-rows').replaceChildren();
    $('rank-name').value = '';
    $('rank-identity').textContent = $('rank-score').textContent = '';
  }
  function login() {
    ++viewVersion;
    clearMember();
    $('rank-signin').hidden = false;
    $('rank-retry').hidden = true;
    notice('Войдите, чтобы увидеть свои заявки, баллы и рейтинг.');
  }
  function render(data) {
    profile = data.profile;
    $('rank-signin').hidden = $('rank-retry').hidden = true;
    $('ranking-member').hidden = false;
    $('rank-identity').textContent = profile.nickname || 'Мой вклад';
    $('rank-score').textContent = data.pending ? 'Очки пересчитываются' :
      'Очки · ' + number.format(profile.points) + (profile.rank == null ? '' : ' · Место ' + number.format(profile.rank));
    $('rank-profile-action').textContent = profile.nickname ? 'Изменить псевдоним' : 'Войти в рейтинг';
    $('rank-save').textContent = profile.nickname ? 'Сохранить' : 'Участвовать';
    $('rank-settings').hidden = !profile.nickname;
    $('ranking-standings').hidden = Boolean(data.pending);
    $('rank-empty').hidden = data.entries.length > 0;
    $('rank-table').hidden = data.entries.length === 0;
    $('rank-rows').replaceChildren(...data.entries.map(entry => {
      const row = document.createElement('tr');
      row.classList.toggle('is-me', entry.is_me);
      row.append(node('td', number.format(entry.rank)),node('td', entry.nickname + (entry.is_me ? ' · вы' : '')),node('td', number.format(entry.points)));
      return row;
    }));
    $('rank-limit').hidden = !(data.total > data.entries.length);
    $('rank-limit').textContent = $('rank-limit').hidden ? '' : 'Показаны первые ' + number.format(data.entries.length) + ' из ' + number.format(data.total);
    if (data.rules) {
      ['stereo_pair','first_view','improved'].forEach((key,i) => {
        if (Number.isFinite(data.rules[key])) $('rank-rules').querySelectorAll('dt')[i].textContent = number.format(data.rules[key]);
      });
    }
  }
  async function load(message='') {
    const version = ++viewVersion;
    if (session) await session.ready;
    if (viewVersion !== version || !dialog.open) return;
    if (!session?.isSignedIn()) return login();
    $('rank-signin').hidden = $('rank-retry').hidden = true;
    notice('Загружаем профиль…');
    try {
      const result = await request('/api/leaderboard');
      if (viewVersion !== version || !dialog.open) return;
      render(result);
      notice(message);
    } catch (error) {
      if (viewVersion !== version || !dialog.open) return;
      if (error.status === 401) return login();
      clearMember();
      $('rank-retry').hidden = false;
      notice('Профиль недоступен. Проверьте подключение и попробуйте снова.');
    }
  }
  function submissionRow(row) {
    const item = document.createElement('li');
    const level = row.level === 'outside' ? 'Улица' : 'Этаж ' + row.level;
    const time = new Date(row.created_at);
    const when = Number.isNaN(time.getTime()) ? '' : ' · ' + dateFormat.format(time);
    item.append(node('strong', (row.kind === 'video' ? 'Видео' : 'Фото') + ' · ' + level), node('span', (statuses[row.status] || 'Принята') + when));
    if (row.reason) item.append(node('small',row.reason));
    if (row.preview_url && /^(?:[0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$/i.test(row.id)) {
      const button = node('button','Посмотреть кадр');
      button.type = 'button';
      button.className = 'rank-link';
      button.onclick = async () => {
        button.disabled = true;
        try {
          const response = await session.fetch('/api/submissions/' + row.id + '/preview');
          if (!response.ok || !response.headers.get('content-type')?.startsWith('image/')) throw Error();
          const body = await response.blob();
          if (!item.isConnected || !mine.open) return;
          const src = URL.createObjectURL(body);
          previewUrls.add(src);
          const img = document.createElement('img');
          img.src = src;
          img.alt = 'Превью вашей заявки';
          button.replaceWith(img);
        } catch {
          if (item.isConnected) button.textContent = 'Повторить загрузку кадра';
        } finally {button.disabled = false;}
      };
      item.append(button);
    }
    return item;
  }
  async function loadMine(reset) {
    if (reset) clearMine();
    const version = ++listVersion;
    $('my-status').textContent = 'Загружаем заявки…';
    $('my-more').disabled = true;
    try {
      const data = await request('/api/submissions?mine=true&limit=20&offset=' + offset);
      if (!mine.open || !dialog.open || listVersion !== version) return;
      $('my-list').append(...data.items.map(submissionRow));
      offset += data.items.length;
      $('my-status').textContent = offset ? '' : 'Заявок пока нет.';
      $('my-more').hidden = offset >= data.total || !data.items.length;
      $('my-more').textContent = 'Показать ещё';
    } catch(error) {
      if (listVersion !== version || !mine.open) return;
      if (error.status === 401) return login();
      $('my-status').textContent = 'Не удалось загрузить заявки.';
      $('my-more').hidden = false;
      $('my-more').textContent = 'Повторить';
    } finally {if (listVersion === version) $('my-more').disabled = false;}
  }
  $('open-ranking').onclick = () => {dialog.showModal(); load();};
  $('rank-close').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    ++viewVersion;
    clearMember();
    $('rank-rules').open = false;
    $('open-ranking').focus({preventScroll:true});
  });
  dialog.addEventListener('keydown', e => e.stopPropagation());
  $('rank-retry').onclick = () => load();
  $('rank-signin').onclick = async () => {
    try {await session.signIn('profile');} catch(error){notice(error.message);}
  };
  $('rank-logout').onclick = async () => {
    try {await session.signOut();login();document.dispatchEvent(new Event('atlas-signed-out'));}
    catch(error) {if (!session.isSignedIn()) {login();document.dispatchEvent(new Event('atlas-signed-out'));} notice(error.message);}
  };
  $('rank-profile-action').onclick = () => {
    form.hidden = false;
    $('rank-name').value = profile?.nickname || '';
    $('rank-name').focus();
  };
  $('rank-cancel').onclick = () => {form.hidden = true;};
  async function updateProfile(method, body, message) {
    const submit = $('rank-save'), leave = $('rank-leave');
    submit.disabled = leave.disabled = true;
    try {
      await request('/api/profile',method,body);
      form.hidden = true;
      if (dialog.open) await load(message);
    } catch(error) {if (error.status === 401) login(); else notice(error.message);}
    finally {submit.disabled = leave.disabled = false;}
  }
  form.onsubmit = e => {
    e.preventDefault();
    updateProfile('PUT',{nickname:$('rank-name').value.trim()},'Псевдоним сохранён.');
  };
  $('rank-leave').onclick = () => updateProfile('DELETE',undefined,'Профиль скрыт из рейтинга.');
  mine.addEventListener('toggle', () => {if (mine.open) loadMine(true); else clearMine();});
  $('my-more').onclick = () => loadMine(false);
  $('my-refresh').onclick = () => loadMine(true);
})();
