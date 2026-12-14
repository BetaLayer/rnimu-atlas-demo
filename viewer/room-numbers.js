// Screen-space labels keep their size while the plan underneath is zoomed or rotated.
const ns = 'http://www.w3.org/2000/svg';
const fontSize = 10.5;
const namedFontSize = 12.5;
const rowHeight = 16;
const edge = 3;
const gap = 2;
const fontFamily = 'Arial, sans-serif';

// Order once per floor in world space. A more detailed view always starts
// with the same landmarks, even when the user pans or turns the building.
// The label is wider than it is tall, so give adjacent rows some extra room.
const rankings = new WeakMap();
export function rankRooms(rooms) {
  if(rankings.has(rooms))return rankings.get(rooms);
  const named=[], ordinary=[], ranked=[];
  rooms.forEach(([x,z,number,priority],index)=>{
    const item={x,z,number:String(number),named:priority==='named',index,
      distance:Infinity,weight:(priority==='overview' ? 1.1 : 1)*(String(number).includes('.') ? .8 : 1)};
    (item.named?named:ordinary).push(item);
  });
  function add(marker){
    ranked.push(marker);
    for(const entry of ordinary){
      const dx=entry.x-marker.x,dz=(entry.z-marker.z)*1.65;
      entry.distance=Math.min(entry.distance,dx*dx+dz*dz);
    }
  }
  for(const entry of named){
    // The second floor has two doors per auditorium. Keep their two source
    // positions searchable, with one label when both doors are in view.
    entry.mate=named.find(other=>other!==entry && other.number===entry.number &&
      Math.hypot(entry.x-other.x,entry.z-other.z)<9);
    add(entry);
  }
  while(ordinary.length){
    let best=0;
    for(let i=1;i<ordinary.length;i++){
      if(ordinary[i].distance*ordinary[i].weight>ordinary[best].distance*ordinary[best].weight)best=i;
    }
    add(ordinary.splice(best,1)[0]);
  }
  const result={ranked,named:named.length};
  rankings.set(rooms,result);
  return result;
}

// CSS pixels per metre, independent of DPR. At 1, 3.5, 8 and 17 px/m,
// respectively ~2%, 10%, 34% and all ordinary rooms can receive labels.
export function labelBudget(total,named,pixelsPerMetre) {
  const scale=Math.max(0,Math.min(1,pixelsPerMetre/17));
  return named+Math.min(total-named,Math.max(1,Math.round((total-named)*scale**1.45)));
}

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

function place(rows, anchor, width, viewportWidth, viewportHeight, important) {
  const half = width / 2;
  let best = null;
  for (const row of rows) {
    const dy = row.y - anchor.y;
    if (best && dy>0 && dy*dy>=best.cost) break;
    if (best && dy * dy >= best.cost) continue;
    for (const [start, end] of row.free) {
      if (end - start < width) continue;
      const x = Math.min(end - half, Math.max(start + half, anchor.x));
      const cost = (x - anchor.x) ** 2 + dy * dy;
      if (!best || cost < best.cost) best = {x, y: row.y, row, cost};
    }
  }
  // Do not move an ordinary number onto an unrelated room when the nearest
  // space is already taken by another room, a pin or an overlaid control.
  if(!important && (!best || best.cost>11*11))return null;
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
  const widths=new Map();
  const mounted=new Map();
  let previous, scale=0;

  return function render(rooms, project, width, height, focus, obstacles, pixelsPerMetre) {
    // A little hysteresis prevents repeated insertion during pinch jitter.
    if(previous!==rooms || Math.abs(scale-pixelsPerMetre)>scale*.025)scale=pixelsPerMetre;
    previous=rooms;
    const {ranked,named}=rankRooms(rooms);
    const limit=labelBudget(rooms.length,named,scale);
    const focusRoom=focus && ranked.find(item=>item.x===focus.x && item.z===focus.z && item.number===focus.label);
    const spacing=Math.max(31,83-scale*3.25);
    const rowAnchor=ranked.length ? project(ranked[0].x,ranked[0].z).y : 0;
    const rows = makeRows(width,height,[...controlBounds(svg),...obstacles],rowAnchor);
    const taken=[], visible=new Set();
    const leaders = [], anchors = [];
    const fmt = val => val.toFixed(1);
    for (let i=focusRoom?-1:0;i<limit;i++) {
      const entry=i<0?focusRoom:ranked[i];
      if(i>=0 && entry===focusRoom)continue;
      const selected=i<0, important=selected || entry.named;
      const p=project(entry.x,entry.z);
      if(!(p.x>=0 && p.x<=width && p.y>=0 && p.y<=height))continue;
      if(!selected && entry.mate){
        if(visible.has(entry.mate))continue;
        const q=project(entry.mate.x,entry.mate.z);
        if(q.x>=0 && q.x<=width && q.y>=0 && q.y<=height){
          p.x=(p.x+q.x)/2;
          p.y=(p.y+q.y)/2;
        }
      }
      if(!selected && taken.some(a=>{
        const dx=Math.abs(p.x-a.x),dy=Math.abs(p.y-a.y);
        if(a.number===entry.number && dx<38 && dy<20)return true;
        if(important)return false;
        const pad=mounted.has(entry) ? .96 : 1;
        return dx<spacing*pad && dy<spacing*.53*pad;
      }))continue;
      if(!widths.has(entry)){
        measure.font=(entry.named?'700 '+namedFontSize:'600 '+fontSize)+'px '+fontFamily;
        widths.set(entry,Math.ceil(measure.measureText(entry.number).width)+3);
      }
      const slot=place(rows,p,widths.get(entry),width,height,important);
      if(!slot)continue;
      taken.push({x:p.x,y:p.y,number:entry.number});
      visible.add(entry);
      let item=mounted.get(entry);
      if(!item){
        const style=entry.named?{'font-size':namedFontSize,'font-weight':'700','data-named':'true'}:{};
        const text=element('text',{'class':'room-number','data-room-index':entry.index,...style},layer);
        text.textContent=entry.number;
        item={text,width:widths.get(entry)};
        mounted.set(entry,item);
      }
      if (selected && !item.selected) {
        item.text.setAttribute('fill','#006646');
        item.text.setAttribute('stroke-width','4');
        item.text.setAttribute('text-decoration','underline');
      } else if(!selected && item.selected) {
        item.text.removeAttribute('fill');
        item.text.removeAttribute('stroke-width');
        item.text.removeAttribute('text-decoration');
      }
      item.selected=!!selected;
      const sx=fmt(slot.x),sy=fmt(slot.y);
      if(item.sx!==sx)item.text.setAttribute('x',item.sx=sx);
      if(item.sy!==sy)item.text.setAttribute('y',item.sy=sy);
      const dx = p.x - slot.x, dy = p.y - slot.y;
      // Stop at the edge of the label, so the line never runs through the digits.
      const boundary = Math.max(Math.abs(dx) / (item.width / 2 + 1), Math.abs(dy) / 6.3);
      if (boundary > 1 && Math.hypot(dx,dy) > 9) {
        leaders.push('M'+fmt(p.x)+' '+fmt(p.y)+'L'+fmt(slot.x+dx/boundary)+' '+fmt(slot.y+dy/boundary));
        anchors.push('M'+fmt(p.x)+' '+fmt(p.y)+'h.01');
      }
    }
    for(const [entry,item] of mounted){
      if(visible.has(entry))continue;
      item.text.remove();
      mounted.delete(entry);
    }
    const lines=leaders.join(''),points=anchors.join('');
    if(stems.getAttribute('d')!==lines)stems.setAttribute('d',lines);
    if(dots.getAttribute('d')!==points)dots.setAttribute('d',points);
  };
}
