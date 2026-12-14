import * as THREE from 'three';

export const FLOOR_IDS = ['1', '2', '3', '4'];
export const isLevel = id => id === 'outside' || FLOOR_IDS.includes(id);
export const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const clamp = THREE.MathUtils.clamp;
const lerp = THREE.MathUtils.lerp;

// Shader compilation or a busy WebView can delay the first paint past the
// nominal duration. Limit each rendered step so we still see the building
// open, even on a cold GPU. RAF timestamps can slightly precede the click.
export function transitionTime(duration, steps=6) {
  let last=performance.now(), elapsed=0;
  return (now=last) => {
    if (!duration || reducedMotion()) return 1;
    const stamp=Math.max(last,now);
    elapsed+=Math.min(stamp-last,duration/steps);
    last=stamp;
    return elapsed>=duration-1e-6 ? 1 : elapsed/duration;
  };
}

export function detailPlan(data,pose=null,publicModel=false) {
  // The frame receives only registered public geometry and the current pose.
  // No credentials, photos, upload/pick state or unrelated campus JSON.
  const levels={};
  for(const id of FLOOR_IDS) {
    const {y,groups,rooms}=data.levels[id];
    levels[id]={y,rooms,groups:publicModel?groups:groups.filter(g=>g.kind!=='landmark')};
    if(publicModel)levels[id].terrain=data.levels[id].terrain;
  }
  if(publicModel) {
    const {groups,terrain,y,rooms}=data.levels.outside;
    levels.outside={groups,terrain,y,rooms};
    return {levels,step:data.step,pose,palette:data.palette};
  }
  return {levels,step:data.step,pose};
}

export function geometry(src, step) {
  const pos = new Float32Array(src.p.length);
  for(let i=0;i<pos.length;i++)pos[i]=src.p[i]*step;
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setIndex(ArrayBuffer.isView(src.i)?new THREE.BufferAttribute(src.i,1):src.i);
  g.computeVertexNormals();
  g.computeBoundingSphere();
  return g;
}

export function paint(source, data) {
  // One pass. The original indexed normals were being discarded after expansion.
  const g = new THREE.BufferGeometry();
  const pos = new Float32Array(source.i.length*3);
  for(let i=0;i<source.i.length;i++){
    const at=source.i[i]*3;
    for(let k=0;k<3;k++)pos[3*i+k]=source.p[at+k]*data.step;
  }
  g.setAttribute('position',new THREE.BufferAttribute(pos,3));
  const palette = data.palette.map(hex => new THREE.Color(hex).lerp(new THREE.Color('#c6bcaa'), .20));
  const rgb = new Uint8Array(g.attributes.position.count * 3);
  palette.forEach(c=>c.multiplyScalar(255));
  source.c.forEach((c, i) => {
    for (let k=0; k<3; k++) palette[c].toArray(rgb, 9*i + k*3);
  });
  g.setAttribute('color', new THREE.BufferAttribute(rgb, 3,true));
  g.computeVertexNormals();
  return g;
}

export const solid = color => new THREE.MeshLambertMaterial({color, side:THREE.DoubleSide, flatShading:true});

function movableTops(mesh, y) {
  const pos = mesh.geometry.attributes.position;
  pos.setUsage(THREE.DynamicDrawUsage);
  const ids = [];
  for (let i=0; i<pos.count; i++) if (pos.getY(i) > y+3.99) ids.push(i);
  // The maximum bounding sphere was computed at full wall height. Include the
  // lower cap position even for a rim, whose original geometry is flat.
  mesh.geometry.boundingSphere.radius += 4;
  let previous = -1;
  return (height, slope) => {
    const upper = height + Math.abs(slope)*40;
    const lower = height - Math.abs(slope)*40;
    const flat = !slope || lower >= y+4 || upper <= y;
    const top = clamp(height, y, y+4);
    if (flat && previous === top) return;
    previous = flat ? top : -1;
    for (const i of ids) {
      const cut = flat ? top : clamp(height + slope * (pos.getZ(i) - 39), y, y+4);
      pos.setY(i, cut);
    }
    pos.needsUpdate = true;
  };
}

function partitionGeometry(src, step, y) {
  const g = geometry(src, step);
  const pos = g.attributes.position;
  const surfaces = [], caps = [];
  for (let i=0; i<g.index.count; i+=3) {
    const a=g.index.getX(i), b=g.index.getX(i+1), c=g.index.getX(i+2);
    const top = Math.min(pos.getY(a), pos.getY(b), pos.getY(c)) > y+3.99;
    (top ? caps : surfaces).push(a,b,c);
  }
  g.setIndex(surfaces.concat(caps));
  g.addGroup(0, surfaces.length, 0);
  g.addGroup(surfaces.length, caps.length, 1);
  return g;
}

// The public atlas, signed-in viewer and offline viewer share the same world,
// one plane in metres and the same top faces. No floor change reloads an asset.
export class BuildingSection {
  constructor(renderer, root, data, {materialForFloor=()=>solid('#f1e7cc'), landmark=false,
      shadows=false, nativeWalls=false}={}) {
    this.root = root;
    this.data = data;
    this.floors = new Map();
    this.plane = new THREE.Plane(new THREE.Vector3(0,-1,0), 26);
    renderer.localClippingEnabled = true;
    this.renderer = renderer;
    const cap = new THREE.MeshBasicMaterial({color:'#706e5e',side:THREE.DoubleSide});
    const edge = new THREE.MeshBasicMaterial({color:'#66695b',side:THREE.DoubleSide});
    for (const id of FLOOR_IDS) {
      const d = data.levels[id], y = d.y;
      const group = new THREE.Group();
      group.name = 'Floor_' + id + '_plan';
      root.add(group);
      const level = {group, y, targets:[], tops:[]};
      this.floors.set(id, level);
      for (const src of d.groups) {
        const kind = src.kind;
        let g,m;
        if (kind === 'floor') {
          g = geometry(src, data.step);
          // Coplanar with the true structural slab. Offset only in depth; the
          // user's camera and target coordinates stay in physical metres.
          m = materialForFloor(id);
          m.polygonOffset = true;
          m.polygonOffsetFactor = -1;
          m.polygonOffsetUnits = -3;
        } else if (kind === 'partition') {
          g = partitionGeometry(src, data.step, y);
          m = [solid('#fffae9'),cap];
          if (nativeWalls) g.groups[0].count = 0;
        } else if (kind === 'rim') {
          g = geometry(src, data.step);
          m = edge;
        } else if (kind === 'landmark' && landmark) {
          g = paint(src,data);
          m = solid('#ffffff');
          m.vertexColors = true;
        } else continue;
        const obj = new THREE.Mesh(g,m);
        obj.name = group.name + '_' + kind;
        obj.userData = {kind, level:id, sectioned:true};
        if (kind==='partition' || kind==='rim') level.tops.push(movableTops(obj, y));
        if (kind!=='rim') level.targets.push(obj);
        if (kind==='floor') {
          // Keep the full overlay attached to the measured slab even when
          // both materials share a depth value in the orthographic projection.
          obj.renderOrder = 1;
          level.bounds = new THREE.Box3().setFromBufferAttribute(g.attributes.position);
          level.bounds.max.y = y+2;
        }
        level[kind] = obj;
        obj.castShadow = shadows && (kind==='partition' || kind==='landmark');
        obj.receiveShadow = shadows;
        this.clip(obj);
        group.add(obj);
      }
    }
    this.height = 26;
    this.slope = 0;
    this.frame = 0;
  }
  clip(obj) {
    for (const m of Array.isArray(obj.material) ? obj.material : [obj.material]) {
      m.clippingPlanes = [this.plane];
      m.clipShadows = true;
    }
    obj.userData.sectioned = true;
    return obj;
  }
  limit(id) {
    if (id === 'outside') return 26;
    // The second floor has a 1.60 m raised gallery.
    return this.floors.get(id).y + (id === '2' ? 1.98 : 1.22);
  }
  apply(height, slope=0) {
    this.height = height;
    this.slope = slope;
    this.plane.setComponents(0, -1, slope, height-39*slope+.009).normalize();
    const low = height - Math.abs(slope)*40, high = height + Math.abs(slope)*40;
    for (const layer of this.floors.values()) {
      layer.group.visible = high >= layer.y;
      if (!layer.group.visible) continue;
      for (const move of layer.tops) move(height,slope);
      layer.rim.visible = low < layer.y+4 && high > layer.y;
    }
    this.renderer.shadowMap.needsUpdate = true;
  }
  // Three's CPU raycaster doesn't apply GPU clipping planes or ancestor
  // visibility. Filter both so a hidden roof can't receive a photo pin.
  hits(ray, objects) {
    return ray.intersectObjects(objects, false).filter(({object,point}) => {
      for (let o=object; o; o=o.parent) if (!o.visible) return false;
      return !object.userData.sectioned || this.plane.distanceToPoint(point) >= -.0001;
    });
  }
  move(id, render, animate=true) {
    cancelAnimationFrame(this.frame);
    const start = this.height, end = this.limit(id), tilt = this.slope;
    const duration = Math.min(780, 360 + Math.abs(end-start)*19);
    const progress = transitionTime(animate && (start!==end || tilt) ? duration : 0);
    const update = now => {
      const t = progress(now);
      const ease = t*t*(3-2*t);
      const done = t===1;
      // A slight sweep across Z avoids entire horizontal roofs popping in
      // the same frame. The final section is perfectly horizontal.
      const sweep = done ? 0 : lerp(tilt,0,ease) + Math.min(.058,Math.abs(end-start)/175)*Math.sin(Math.PI*ease);
      this.frame = done ? 0 : requestAnimationFrame(update);
      this.apply(lerp(start,end,ease), sweep);
      render(ease,done);
    };
    update();
  }
}
