// Screen-space labels keep their size while the plan underneath is zoomed or rotated.
const ns = 'http://www.w3.org/2000/svg';
const fontSize = 10.5;
const namedFontSize = 12.5;
const rowHeight = 16;
// At this scale typical adjacent positions (4–5 m apart) have room for
// two full numbers. The gap between thresholds avoids flicker on a pinch.
const showDetailAt = 7;
const hideDetailBelow = 6.3;
const edge = 3;
const gap = 2;
const fontFamily = 'Arial, sans-serif';

function element(tag, attributes, parent) {
  const node = document.createElementNS(ns, tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  parent.append(node);
  return node;
}

function subtract(intervals, left, right) {
  const result = [];
  for (const [start, end] of intervals) {
    if (left >= end || right <= start) result.push([start, end]);
    else {
      if (start < left) result.push([start, left]);
      if (end > right) result.push([right, end]);
    }
  }
  return result;
}

// Each horizontal band holds disjoint text boxes. Use the closest free box
// to each visible room position.
function makeRows(width, height, obstacles, anchorY) {
  const rows = [];
  const offset = ((anchorY % rowHeight) + rowHeight) % rowHeight;
  for (let y = offset; y <= height - rowHeight / 2; y += rowHeight) {
    if (y < rowHeight / 2) continue;
    let free = [[edge, width - edge]];
    for (const box of obstacles) {
      if (box.top < y + rowHeight / 2 && box.bottom > y - rowHeight / 2) {
        free = subtract(free, box.left - gap, box.right + gap);
      }
    }
    rows.push({y, free});
  }
  return rows;
}

function place(rows, anchor, width, viewportWidth, viewportHeight) {
  const half = width / 2;
  let best = null;
  for (const row of rows) {
    const dy = row.y - anchor.y;
    if (best && dy * dy >= best.cost) continue;
    for (const [start, end] of row.free) {
      if (end - start < width) continue;
      const x = Math.min(end - half, Math.max(start + half, anchor.x));
      const cost = (x - anchor.x) ** 2 + dy * dy;
      if (!best || cost < best.cost) best = {x, y: row.y, row, cost};
    }
  }
  if (best) {
    best.row.free = subtract(best.row.free, best.x - half - gap, best.x + half + gap);
    return best;
  }
  // Even if an open sheet fills a very small viewport, retain the actual number.
  return {
    x: Math.max(half, Math.min(viewportWidth - half, anchor.x)),
    y: Math.max(rowHeight / 2, Math.min(viewportHeight - rowHeight / 2, anchor.y)),
  };
}

function controlBounds(svg) {
  const frame = svg.closest('.map-shell');
  if (!frame) return [];
  const origin = svg.getBoundingClientRect();
  const boxes = [];
  for (const node of frame.querySelectorAll('.floor-btn,#floor-menu,.switch-view,.map-tools,.map-bottom button,.sheet,#toast')) {
    const rect = node.getBoundingClientRect();
    if (!rect.width || !rect.height || getComputedStyle(node).visibility === 'hidden') continue;
    boxes.push({left: rect.left - origin.left, right: rect.right - origin.left,
      top: rect.top - origin.top, bottom: rect.bottom - origin.top});
  }
  return boxes;
}

export function createRoomNumbers(svg) {
  const group = element('g', {'class':'room-numbers', 'aria-hidden':'true', 'pointer-events':'none'}, svg);
  const stems = element('path', {fill:'none', stroke:'#53635a', opacity:'.68', 'stroke-width':'.8'}, group);
  const dots = element('path', {fill:'none', stroke:'#3e5146', 'stroke-width':'2', 'stroke-linecap':'round'}, group);
  const layer = element('g', {
    fill:'#263d32', stroke:'#fffdf6', 'stroke-width':'2.6', 'stroke-linejoin':'round',
    'paint-order':'stroke', 'text-anchor':'middle', 'dominant-baseline':'central',
    'font-family':fontFamily, 'font-size':fontSize, 'font-weight':'600',
  }, group);
  const measure = document.createElement('canvas').getContext('2d');
  let previous, items = [], detail = false;

  return function render(rooms, project, width, height, focus, obstacles, pixelsPerMetre) {
    if (previous !== rooms) {
      previous = rooms;
      layer.replaceChildren();
      items = rooms.map(([x,z,number,priority], i) => {
        const named = priority === 'named';
        const style = named ? {'font-size':namedFontSize,'font-weight':'700'} : {};
        const text = element('text', {'class':'room-number','data-room-index':i,...style}, layer);
        text.textContent = number;
        measure.font = (named ? '700 '+namedFontSize : '600 '+fontSize) + 'px ' + fontFamily;
        return {x, z, number:String(number), priority, text, width:Math.ceil(measure.measureText(number).width) + 3};
      });
      // Named rooms get first choice of the available space. Keep the original
      // index on every node, including duplicate numbers at separate positions.
      items.sort((a,b)=>Number(b.priority === 'named') - Number(a.priority === 'named'));
    }
    detail = pixelsPerMetre >= (detail ? hideDetailBelow : showDetailAt);
    const points = items.map(item => project(item.x, item.z));
    const rows = makeRows(width, height, [...controlBounds(svg), ...obstacles], points[0]?.y ?? 0);
    const leaders = [], anchors = [];
    const fmt = val => val.toFixed(1);
    for (let i = 0; i < items.length; i++) {
      const item = items[i], p = points[i];
      const selected = focus && focus.label === item.number && focus.x === item.x && focus.z === item.z;
      const visible = p.x >= 0 && p.x <= width && p.y >= 0 && p.y <= height;
      if (!visible || (!detail && item.priority === 'detail' && !selected)) {
        item.text.setAttribute('display','none');
        continue;
      }
      item.text.removeAttribute('display');
      if (selected) {
        item.text.setAttribute('fill','#006646');
        item.text.setAttribute('stroke-width','4');
        item.text.setAttribute('text-decoration','underline');
      } else {
        item.text.removeAttribute('fill');
        item.text.removeAttribute('stroke-width');
        item.text.removeAttribute('text-decoration');
      }
      const slot = place(rows, p, item.width, width, height);
      item.text.setAttribute('x',fmt(slot.x));
      item.text.setAttribute('y',fmt(slot.y));
      const dx = p.x - slot.x, dy = p.y - slot.y;
      // Stop at the edge of the label, so the line never runs through the digits.
      const boundary = Math.max(Math.abs(dx) / (item.width / 2 + 1), Math.abs(dy) / 6.3);
      if (boundary > 1 && Math.hypot(dx,dy) > 9) {
        leaders.push('M'+fmt(p.x)+' '+fmt(p.y)+'L'+fmt(slot.x+dx/boundary)+' '+fmt(slot.y+dy/boundary));
        anchors.push('M'+fmt(p.x)+' '+fmt(p.y)+'h.01');
      }
    }
    stems.setAttribute('d',leaders.join(''));
    dots.setAttribute('d',anchors.join(''));
  };
}
