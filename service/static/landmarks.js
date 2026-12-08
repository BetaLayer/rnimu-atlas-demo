const precision = {
  printed_leader: 'Помещение указано выноской на поэтажном плане',
  printed_label: 'Положение подписи на поэтажном плане',
  room_key: 'Кабинет найден по номеру на плане',
  zone_key: 'Приблизительная зона по легенде плана',
  model_reference: 'Ориентир по фотопривязке модели',
  floor_only: 'Известен этаж, точка пока не установлена',
};
export function note(item) {
  return (
    (item.level === 'outside' ? 'Улица' : 'Этаж ' + item.level) +
    ' · ' +
    (precision[item.precision] || 'Ориентировочная отметка на плане') +
    (item.near_room ? ' · рядом с каб. ' + item.near_room : '') +
    (item.kind === 'room' && item.unit
      ? ' · ' + (item.unit_precision === 'zone_key' ? 'зона «' + item.unit + '»' : item.unit)
      : '')
  );
}
export function located(item) {
  return item && Number.isFinite(item.x) && Number.isFinite(item.z);
}
const normalize = (text) =>
  String(text ?? '')
    .toLocaleLowerCase('ru')
    .replace(/ё/g, 'е')
    .replace(/кабинет|аудитория|каб\.|ауд\.|№/g, ' ')
    .replace(/[^а-яa-z0-9]+/g, ' ')
    .trim();
export class LandmarkSearch {
  constructor(onChoose) {
    this.onChoose = onChoose;
    this.form = document.querySelector('#landmark-search');
    this.input = document.querySelector('#landmark-query');
    this.list = document.querySelector('#landmark-results');
    this.entries = [];
    this.input.oninput = () => this.render();
    this.input.onfocus = () => {
      if (this.input.value.trim()) this.render();
    };
    this.form.addEventListener('focusout', (e) => {
      if (!this.form.contains(e.relatedTarget)) this.list.hidden = true;
    });
    this.form.onsubmit = (e) => {
      e.preventDefault();
      this.list.querySelector('button')?.click();
    };
    this.form.onkeydown = (e) => {
      if (e.key === 'Escape') {
        this.list.hidden = true;
        this.input.focus();
        this.list.hidden = true;
        return;
      }
      if (!['ArrowDown', 'ArrowUp'].includes(e.key)) return;
      e.preventDefault();
      if (this.list.hidden) this.render();
      const buttons = [...this.list.querySelectorAll('button')];
      const index = buttons.indexOf(document.activeElement);
      buttons[(index + (e.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length]?.focus();
    };
  }
  load(data) {
    this.entries = [...(data.items || []), ...(data.directory || [])].map((item) => ({
      item,
      words: normalize(
        [item.label, item.room, item.unit, item.department, ...(item.aliases || [])].join(' '),
      ),
      room: normalize(item.room),
    }));
    if (document.activeElement === this.input) this.render();
  }
  render() {
    this.list.replaceChildren();
    const raw = this.input.value.trim();
    if (!raw) {
      this.list.hidden = true;
      return;
    }
    const query = normalize(raw),
      words = query.split(' ').filter(Boolean);
    const matches = this.entries
      .filter((e) => words.every((w) => e.words.includes(w)))
      .sort((a, b) => {
        const rank = (e) =>
          e.room === query && query
            ? 0
            : e.words.startsWith(query)
              ? 1
              : e.words.includes(' ' + query + ' ')
                ? 2
                : 3;
        return (
          rank(a) - rank(b) ||
          (a.item.kind === 'room') - (b.item.kind === 'room') ||
          a.item.label.localeCompare(b.item.label, 'ru', { numeric: true })
        );
      })
      .slice(0, 20);
    for (const { item } of matches) {
      const button = document.createElement('button');
      button.type = 'button';
      const name = document.createElement('strong');
      name.textContent = item.label;
      const small = document.createElement('small');
      small.textContent = note(item);
      button.append(name, small);
      button.onclick = () => {
        this.input.value = item.label;
        this.list.hidden = true;
        this.onChoose(item);
      };
      this.list.append(button);
    }
    if (!matches.length) {
      const msg = document.createElement('p');
      msg.textContent = this.entries.length ? 'По запросу ничего не найдено.' : 'Справочник пока недоступен.';
      this.list.append(msg);
    }
    this.list.hidden = false;
  }
}
export function nearbyLabels(items, selected, project, w, h) {
  const candidates = items
    .filter((i) => located(i) && i.id !== selected?.id)
    .map((item) => ({ item, p: project(item) }))
    .filter(({ p }) => p && p.x > 55 && p.y > 62 && p.x < w - 55 && p.y < h - 40);
  candidates.sort(
    (a, b) =>
      (a.item.kind === 'room') - (b.item.kind === 'room') ||
      Math.hypot(a.p.x - w / 2, a.p.y - h / 2) - Math.hypot(b.p.x - w / 2, b.p.y - h / 2),
  );
  const result = [],
    occupied = [];
  if (located(selected)) {
    const p = project(selected);
    if (p) occupied.push(p);
  }
  for (const entry of candidates) {
    if (occupied.some((p) => Math.abs(p.x - entry.p.x) < 130 && Math.abs(p.y - entry.p.y) < 35)) continue;
    occupied.push(entry.p);
    result.push(entry);
    if (result.length >= 6) break;
  }
  return result;
}
