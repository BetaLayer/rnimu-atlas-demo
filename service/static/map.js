import { tone, tones, namedSurface, trace, groundPolygons, polygonPath, isPavedDetail } from './coverage.js';
import { located, nearbyLabels } from './landmarks.js';
const NS = 'http://www.w3.org/2000/svg';
export function svgNode(tag, attrs, parent) {
  const element = document.createElementNS(NS, tag);
  Object.entries(attrs).forEach(([key, value]) => element.setAttribute(key, value));
  if (parent) parent.append(element);
  return element;
}
const fills = {
  lawn: '#d5e0c8',
  paving: '#e4e1d3',
  building: '#eae5da',
  floor: '#f8f6eb',
  wall: '#a6aa97',
  landmark: '#c4d2be',
};
const strokes = {
  lawn: '#b3c5a6',
  paving: '#c8caba',
  building: '#8f998b',
  floor: '#a4ad97',
  wall: '#889380',
  landmark: '#a2b197',
};
const colors = {
  needed: ['#f3a185', '#963c26'],
  partial: ['#f4cf77', '#855b11'],
  covered: ['#95c7a2', '#306c4b'],
};
const radians = (-10 * Math.PI) / 180,
  cos = Math.cos(radians),
  sin = Math.sin(radians);
function flat(x, z) {
  return { x: cos * x + sin * z, y: sin * x - cos * z };
}
function unflat(x, y) {
  return { x: cos * x + sin * y, z: sin * x - cos * y };
}
const num = (x) => Number.isFinite(x);
const keyFor = (p) => [p.x, p.z].map((v) => Math.round(v * 10) / 10).join(',');
function pathRing(points) {
  return points.map((p, i) => (i ? 'L' : 'M') + p[0] + ' ' + p[1]).join(' ');
}
export class AtlasMap {
  constructor(svg, callbacks) {
    this.svg = svg;
    this.callbacks = callbacks;
    this.points = [];
    this.mode = false;
    this.pointers = new Map();
    this.world = svg.querySelector('#world');
    this.features = svg.querySelector('#features');
    this.marks = svg.querySelector('#marks');
    const div = svg.parentElement;
    this.w = div.clientWidth;
    this.h = div.clientHeight;
    this.zoom = 1;
    this.centre = { x: 0, y: 0 };
    this.calcProjection();
    this.observer = new ResizeObserver(() => {
      const w = div.clientWidth,
        h = div.clientHeight;
      if (!w || !h) return;
      this.w = w;
      this.h = h;
      this.calcProjection();
      this.render();
    });
    this.observer.observe(div);
    svg.addEventListener(
      'wheel',
      (e) => {
        e.preventDefault();
        this.scaleAt(Math.exp(-Math.max(-110, Math.min(110, e.deltaY)) * 0.0023), this.local(e));
      },
      { passive: false },
    );
    svg.addEventListener('pointerdown', (e) => this.down(e));
    svg.addEventListener('pointermove', (e) => this.move(e));
    svg.addEventListener('pointerup', (e) => this.up(e));
    svg.addEventListener('pointercancel', (e) => {
      this.pointers.delete(e.pointerId);
      this.hadDrag = true;
      this.pinch = null;
    });
    svg.addEventListener('keydown', (e) => {
      if (e.target !== svg) return;
      const moves = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
      if (moves[e.key]) {
        e.preventDefault();
        this.centre.x += (moves[e.key][0] * 34) / this.scale;
        this.centre.y += (moves[e.key][1] * 34) / this.scale;
        this.render();
      }
      if (['+', '=', '-', 'Home'].includes(e.key)) {
        e.preventDefault();
        if (e.key === 'Home') this.fit();
        else this.scaleAt(e.key === '-' ? 0.8 : 1.25);
      }
    });
  }
  local(e) {
    const rect = this.svg.getBoundingClientRect();
    return { x: e.clientX - rect.left, y: e.clientY - rect.top };
  }
  down(e) {
    if (e.button !== 0 && e.pointerType !== 'touch') return;
    if (!this.pointers.size) {
      this.hadDrag = false;
      this.pressedMarker = e.target.closest('.map-marker')?.dataset.cell;
      this.pressedSurface = e.target.closest('.coverage-patch')?.dataset.surface;
      this.pressedField = e.target.closest('[data-field-zone]')?.dataset.fieldZone;
    }
    const p = this.local(e);
    this.pointers.set(e.pointerId, { ...p, first: p });
    this.svg.setPointerCapture(e.pointerId);
    if (this.pointers.size === 2) {
      this.hadDrag = true;
      const [a, b] = this.pointers.values();
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      this.pinch = {
        distance: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
        zoom: this.zoom,
        anchor: this.screenFlat(mid),
      };
    }
  }
  move(e) {
    const old = this.pointers.get(e.pointerId);
    if (!old) return;
    const p = this.local(e);
    this.pointers.set(e.pointerId, { ...p, first: old.first });
    if (this.pointers.size >= 2 && this.pinch) {
      const [a, b] = this.pointers.values();
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      this.zoom = this.bounded((this.pinch.zoom * Math.hypot(a.x - b.x, a.y - b.y)) / this.pinch.distance);
      this.calcProjection();
      this.centre = {
        x: this.pinch.anchor.x - (mid.x - this.w / 2) / this.scale,
        y: this.pinch.anchor.y - (mid.y - this.h / 2) / this.scale,
      };
      this.render();
      return;
    }
    if (Math.hypot(p.x - old.first.x, p.y - old.first.y) > 4) this.hadDrag = true;
    if (this.hadDrag) {
      this.centre.x -= (p.x - old.x) / this.scale;
      this.centre.y -= (p.y - old.y) / this.scale;
      this.render();
    }
  }
  up(e) {
    if (!this.pointers.has(e.pointerId)) return;
    this.pointers.delete(e.pointerId);
    this.pinch = null;
    if (!this.pointers.size && !this.hadDrag) {
      const p = this.screenFlat(this.local(e)),
        world = unflat(p.x, p.y);
      if (this.mode) this.callbacks.onPlace(world);
      else if (this.pressedMarker) this.callbacks.onCell(this.pressedMarker);
      else if (this.pressedSurface) this.callbacks.onSurface(this.pressedSurface);
      else if (this.pressedField) this.callbacks.onField(world, this.pressedField === 'ground');
    }
  }
  bounded(n) {
    return Math.max(0.6, Math.min(22, n));
  }
  screenFlat(p) {
    return {
      x: this.centre.x + (p.x - this.w / 2) / this.scale,
      y: this.centre.y + (p.y - this.h / 2) / this.scale,
    };
  }
  project(x, z) {
    const p = flat(x, z);
    return {
      x: this.w / 2 + (p.x - this.centre.x) * this.scale,
      y: this.h / 2 + (p.y - this.centre.y) * this.scale,
    };
  }
  calcProjection() {
    const b = this.layer?.bounds || [-25, -110, 335, 180];
    const corners = [flat(b[0], b[1]), flat(b[2], b[1]), flat(b[0], b[3]), flat(b[2], b[3])];
    const xs = corners.map((v) => v.x),
      ys = corners.map((v) => v.y),
      dx = Math.max(...xs) - Math.min(...xs),
      dy = Math.max(...ys) - Math.min(...ys);
    this.baseScale = Math.min((this.w - 28) / Math.max(dx, 1), (this.h - 58) / Math.max(dy, 1));
    this.scale = this.baseScale * this.zoom;
  }
  fit() {
    if (!this.layer) return;
    const b = this.layer.bounds;
    this.centre = flat((b[0] + b[2]) / 2, (b[1] + b[3]) / 2);
    this.zoom = 1;
    this.calcProjection();
    this.render();
  }
  scaleAt(factor, p = { x: this.w / 2, y: this.h / 2 }) {
    const before = this.screenFlat(p);
    this.zoom = this.bounded(this.zoom * factor);
    this.calcProjection();
    this.centre = {
      x: before.x - (p.x - this.w / 2) / this.scale,
      y: before.y - (p.y - this.h / 2) / this.scale,
    };
    this.render();
  }
  setLayer(layer) {
    this.layer = layer;
    this.points = [];
    this.selected = null;
    this.fieldData = undefined;
    this.svg.querySelector('#coverage-field').replaceChildren();
    this.features.replaceChildren();
    const bounds = layer.bounds,
      extent = 1800;
    svgNode(
      'rect',
      {
        x: bounds[0] - extent,
        y: bounds[1] - extent,
        width: bounds[2] - bounds[0] + extent * 2,
        height: bounds[3] - bounds[1] + extent * 2,
        fill: 'url(#grid)',
      },
      this.features,
    );
    const wallSegments = [];
    (layer.features || []).forEach((f) => {
      if (!f.outline?.length) return;
      const closed = f.shape !== 'polyline',
        kind = f.kind;
      let d = pathRing(f.outline) + (closed ? 'Z' : '');
      (f.holes || []).forEach((r) => {
        d += pathRing(r) + 'Z';
      });
      if (!closed && kind === 'wall' && !f.label) {
        wallSegments.push(d);
        return;
      }
      const style = {
        d,
        fill: closed ? fills[kind] || '#e4e5d6' : 'none',
        stroke: strokes[kind] || '#9ba794',
        'fill-rule': 'evenodd',
        'stroke-width': kind === 'building' ? 1.5 : kind === 'wall' ? 1.1 : 0.7,
        'stroke-linejoin': 'round',
        'vector-effect': 'non-scaling-stroke',
      };
      svgNode('path', style, this.features);
      if (kind === 'lawn' && closed)
        svgNode('path', { d, fill: 'url(#grass)', 'fill-rule': 'evenodd' }, this.features);
    });
    if (wallSegments.length)
      svgNode(
        'path',
        {
          d: wallSegments.join(' '),
          fill: 'none',
          stroke: strokes.wall,
          'stroke-width': 0.85,
          'vector-effect': 'non-scaling-stroke',
        },
        this.features,
      );
    if (layer.id === 'outside')
      for (const f of this.context || []) {
        const palette = {
          warm_paving: ['#e4d7ba', '#cfbd95'],
          gray_paving: ['#d5d7ca', '#c1c6b8'],
          rim: ['#dce0d4', '#9fa89c'],
          step: ['#e2ddcd', '#a5ab9a'],
          roof: ['#e2ddcd', '#969e90'],
          crown: ['#b5c6a5', '#829a78'],
        };
        const [fill, stroke] = palette[f.kind];
        let d = pathRing(f.outline) + 'Z';
        for (const h of f.holes) d += pathRing(h) + 'Z';
        svgNode(
          'path',
          {
            d,
            fill,
            stroke,
            'fill-rule': 'evenodd',
            'stroke-width': 0.62,
            'vector-effect': 'non-scaling-stroke',
          },
          this.features,
        );
      }
    this.fit();
  }
  setField(field, visible) {
    const group = this.svg.querySelector('#coverage-field');
    group.style.display = field && visible ? '' : 'none';
    if (this.fieldData === field || !this.layer) return;
    this.fieldData = field;
    group.replaceChildren();
    if (!field) return;
    const addPolygon = (f, parent, attrs) => svgNode('path', {
      d: polygonPath(f), 'fill-rule': 'evenodd', 'clip-rule': 'evenodd', ...attrs,
    }, parent);
    const context = this.context || [];
    const ground = groundPolygons(this.layer, context);
    const buildings = this.layer.id === 'outside'
      ? [...this.layer.features.filter((f) => f.kind === 'building'), ...context.filter((f) => !isPavedDetail(f))]
      : [];
    const defs = svgNode('defs', {}, group);
    const clip = svgNode('clipPath', { id: 'coverage-ground-clip' }, defs);
    for (const f of ground) {
      addPolygon(f, clip, {});
      addPolygon(f, group, { fill: '#e6a295', 'data-field-zone': 'ground' });
    }
    // One path per state, independent of the number of observed grid squares.
    const seen = svgNode('g', { 'clip-path': 'url(#coverage-ground-clip)', 'pointer-events': 'none' }, group);
    const step = field.step_m;
    for (const state of ['partial', 'covered']) {
      const cells = field.cells.filter((c) => c.state === state && c.independent_views > 0);
      if (!cells.length) continue;
      const d = cells.map(({ ix, iz }) => {
        const x = field.origin[0] + ix * step, z = field.origin[1] + iz * step;
        return 'M' + x + ' ' + z + 'h' + step + 'v' + step + 'h-' + step + 'Z';
      }).join('');
      svgNode('path', { d, fill: state === 'partial' ? '#e7be61' : '#74bfb1', 'data-field-state': state }, seen);
    }
    for (const f of buildings) addPolygon(f, group, { fill: '#e6a295', 'data-field-zone': 'building' });
  }
  setCoverage(surfaces, visible, selected, field) {
    this.setField(field, visible);
    const group = this.svg.querySelector('#coverage-patches');
    group.style.display = visible ? '' : 'none';
    if (this.patchData === surfaces && this.patchId === selected) return;
    this.patchData = surfaces;
    this.patchId = selected;
    group.replaceChildren();
    for (const surface of surfaces) {
      const coords = trace(surface);
      if (coords.length < 2) continue;
      const state = tone(surface),
        color = tones[state].color;
      const patch = svgNode(
        'g',
        {
          class: 'coverage-patch',
          'data-surface': surface.id,
          'data-need': surface.p_need,
          'data-state': state,
          tabindex: 0,
          role: 'button',
          'aria-label': namedSurface(surface),
          'aria-pressed': String(surface.id === selected),
        },
        group,
      );
      svgNode('title', {}, patch).textContent = namedSurface(surface);
      const area =
        coords.length > 2 &&
        Math.abs(
          coords.reduce((sum, a, i) => {
            const b = coords[(i + 1) % coords.length];
            return sum + a[0] * b[1] - a[1] * b[0];
          }, 0),
        ) > 0.12;
      const d = pathRing(coords) + (area ? 'Z' : '');
      const stroke = (value, width, extra = {}) =>
        svgNode(
          'path',
          {
            d,
            stroke: value,
            fill: 'none',
            'stroke-width': width,
            'vector-effect': 'non-scaling-stroke',
            'stroke-linecap': 'round',
            'stroke-linejoin': 'round',
            ...extra,
          },
          patch,
        );
      if (surface.id === selected) stroke('#263e38', 11);
      stroke('#fffef6', 8);
      stroke(color, 5.7, area ? { fill: color, 'fill-opacity': 0.63 } : {});
      if (state !== 'covered')
        stroke('#fff7e7', 1.25, { 'stroke-dasharray': state === 'needed' ? '2 3' : '8 5' });
      stroke('transparent', 14, { 'pointer-events': 'stroke' });
      patch.onkeydown = (e) => {
        if (!this.mode && (e.key === ' ' || e.key === 'Enter')) {
          e.preventDefault();
          this.callbacks.onSurface(surface.id);
        }
      };
    }
  }
  setPoints(points) {
    this.points = points;
    this.render();
  }
  setSelection(id) {
    this.selected = id;
    this.render();
  }
  setMarking(mode, eye, target) {
    this.mode = mode;
    this.eye = eye;
    this.target = target;
    this.svg.classList.toggle('marking', Boolean(mode));
    this.render();
  }
  setLandmarks(items, chosen) {
    this.landmarks = items;
    this.chosen = chosen;
    this.render();
  }
  zoomTo(x, z) {
    this.centre = flat(x, z);
    this.zoom = this.bounded(Math.max(this.zoom, 4));
    this.calcProjection();
    this.render();
  }
  focus(x, z) {
    const p = this.project(x, z);
    if (p.x < 48 || p.x > this.w - 48 || p.y < 65 || p.y > this.h - 54) {
      this.centre = flat(x, z);
      this.render();
    }
  }
  crossPoint(p, kind) {
    const q = this.project(p.x, p.z),
      g = svgNode(
        'g',
        { transform: 'translate(' + q.x + ' ' + q.y + ')', 'pointer-events': 'none' },
        this.marks,
      );
    svgNode(
      'circle',
      {
        r: 9,
        fill: kind === 'eye' ? '#204e43' : '#fffefa',
        stroke: kind === 'eye' ? '#fffefa' : '#204e43',
        'stroke-width': 2.8,
      },
      g,
    );
    if (kind === 'eye') svgNode('circle', { r: 2.4, fill: '#fffefa' }, g);
    else svgNode('path', { d: 'M-4 0H4M0-4V4', stroke: '#204e43', 'stroke-width': 1.8 }, g);
  }
  render() {
    if (!this.w || !this.h || !this.scale) return;
    this.svg.setAttribute('viewBox', '0 0 ' + this.w + ' ' + this.h);
    const s = this.scale;
    this.world.setAttribute(
      'transform',
      'matrix(' +
        [
          s * cos,
          s * sin,
          s * sin,
          -s * cos,
          this.w / 2 - this.centre.x * s,
          this.h / 2 - this.centre.y * s,
        ].join(' ') +
        ')',
    );
    this.marks.replaceChildren();
    if (this.layer) {
      const labeled = new Set();
      for (const f of this.layer.features || []) {
        if (
          !f.label ||
          !['landmark', 'building'].includes(f.kind) ||
          labeled.has(f.label) ||
          !f.outline?.length
        )
          continue;
        labeled.add(f.label);
        const ring = f.outline;
        const at = this.project(
          ring.reduce((a, p) => a + p[0], 0) / ring.length,
          ring.reduce((a, p) => a + p[1], 0) / ring.length,
        );
        const t = svgNode(
          'text',
          { x: at.x, y: at.y + 3, 'text-anchor': 'middle', class: 'map-label' },
          this.marks,
        );
        t.textContent = f.label;
      }
    }
    const selected = this.points.find((x) => x.id === this.selected);
    const points = [...this.points.filter((x) => x.id !== this.selected), ...(selected ? [selected] : [])];
    const duplicate = new Set();
    for (const c of points) {
      if (!num(c.x) || !num(c.z)) continue;
      const q = this.project(c.x, c.z);
      if (q.x < -20 || q.x > this.w + 20 || q.y < -20 || q.y > this.h + 20) continue;
      if (duplicate.has(keyFor(c)) && c.id !== this.selected) continue;
      duplicate.add(keyFor(c));
      const [baseFill, stroke] = colors[c.state] || colors.needed;
      const fill = c.state === 'needed' && c.archive_evidence ? '#efb49d' : baseFill;
      const chosen = this.selected === c.id;
      const end = this.project(c.target_x, c.target_z),
        dx = end.x - q.x,
        dy = end.y - q.y,
        l = Math.hypot(dx, dy);
      if (chosen && !this.mode && l > 0.01) {
        svgNode(
          'line',
          {
            x1: q.x,
            y1: q.y,
            x2: end.x,
            y2: end.y,
            stroke: '#365d47',
            'stroke-width': 2,
            'stroke-dasharray': '4 4',
          },
          this.marks,
        );
        svgNode(
          'circle',
          { cx: end.x, cy: end.y, r: 4, fill: '#fffcef', stroke: '#365d47', 'stroke-width': 2 },
          this.marks,
        );
      }
      const g = svgNode(
        'g',
        {
          transform: 'translate(' + q.x + ' ' + q.y + ')',
          class: 'map-marker',
          tabindex: this.mode ? -1 : 0,
          role: 'button',
          'data-cell': c.id,
          'aria-label':
            c.label +
            ', ' +
            ({ needed: 'нужны фото', partial: 'мало ракурсов', covered: 'достаточно' }[c.state] || 'точка'),
          opacity: this.mode ? 0.45 : 1,
        },
        this.marks,
      );
      g.addEventListener('keydown', (e) => {
        if (!this.mode && (e.key === 'Enter' || e.key === ' ')) {
          e.preventDefault();
          this.callbacks.onCell(c.id);
        }
      });
      if (chosen && !this.mode)
        svgNode('circle', { r: 15, fill: 'none', stroke: '#284c3b', 'stroke-width': 1.6 }, g);
      svgNode('circle', { r: 13, fill: 'transparent' }, g);
      svgNode('circle', { r: 7.8, fill, stroke: '#fffefa', 'stroke-width': 2.4, class: 'marker-bg' }, g);
      if (l > 0.01)
        svgNode(
          'path',
          {
            d: 'M-2.8 2.4L0-3.1l2.8 5.5L0 1.15z',
            transform: 'rotate(' + ((Math.atan2(dy, dx) * 180) / Math.PI + 90) + ')',
            fill: stroke,
          },
          g,
        );
    }
    if (this.eye) {
      if (this.target) {
        const a = this.project(this.eye.x, this.eye.z),
          b = this.project(this.target.x, this.target.z);
        svgNode(
          'line',
          {
            x1: a.x,
            y1: a.y,
            x2: b.x,
            y2: b.y,
            stroke: '#204e43',
            'stroke-width': 2.5,
            'stroke-dasharray': '5 3',
          },
          this.marks,
        );
        this.crossPoint(this.target, 'target');
      }
      this.crossPoint(this.eye, 'eye');
    } else if (this.target) this.crossPoint(this.target, 'target');
    const chosen = this.chosen;
    const project = (p) => this.project(p.x, p.z);
    if (this.zoom > 2.8) {
      for (const { item, p } of nearbyLabels(this.landmarks || [], chosen, project, this.w, this.h)) {
        svgNode(
          'text',
          {
            x: p.x,
            y: p.y,
            'text-anchor': 'middle',
            class: 'named-label near-label',
            'pointer-events': 'none',
          },
          this.marks,
        ).textContent = item.label.length > 22 ? item.label.slice(0, 21) + '…' : item.label;
      }
    }
    if (located(chosen)) {
      const p = project(chosen);
      if (p.x >= 0 && p.x <= this.w && p.y >= 0 && p.y <= this.h) {
        const g = svgNode('g', { 'pointer-events': 'none', 'data-landmark': chosen.id }, this.marks);
        svgNode('circle', { cx: p.x, cy: p.y, r: 6, fill: '#61467a', stroke: 'white', 'stroke-width': 2 }, g);
        const limit = Math.min(36, Math.floor(this.w / 8) - 3);
        const label = chosen.label.length > limit ? chosen.label.slice(0, limit - 1) + '…' : chosen.label;
        const half = Math.min(this.w / 2 - 4, label.length * 3.9);
        svgNode(
          'text',
          {
            x: Math.min(this.w - half - 4, Math.max(half + 4, p.x)),
            y: Math.max(18, p.y - 13),
            'text-anchor': 'middle',
            class: 'named-label',
          },
          g,
        ).textContent = label;
      }
    }
    const metres = [1, 2, 5, 10, 20, 50, 100, 200].reduce(
      (a, b) => (Math.abs(b * s - 58) < Math.abs(a * s - 58) ? b : a),
      1,
    );
    document.querySelector('#scale-line').style.width = Math.max(1, metres * s) + 'px';
    document.querySelector('#scale-caption').textContent = metres + ' м';
    if (!this.svg.hidden && !this.svg.hasAttribute('hidden')) {
      document.querySelector('#zoom-in').disabled = this.zoom >= 21.99;
      document.querySelector('#zoom-out').disabled = this.zoom <= 0.601;
    }
  }
}
