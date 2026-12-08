import {
  Color,
  Scene,
  PerspectiveCamera,
  WebGLRenderer,
  HemisphereLight,
  DirectionalLight,
  Group,
  BufferGeometry,
  Float32BufferAttribute,
  Mesh,
  MeshLambertMaterial,
  ShaderMaterial,
  CanvasTexture,
  NearestFilter,
  FrontSide,
  DoubleSide,
  Raycaster,
  Vector2,
  Vector3,
  OrbitControls,
} from './vendor/atlas-three.js';
import { corners, tone, tones, namedSurface, pct, groundPolygons, polygonPath } from './coverage.js';
import { located, nearbyLabels } from './landmarks.js';

const vec = (x = 0, y = 0, z = 0) => new Vector3(x, y, z);
const ns = 'http://www.w3.org/2000/svg';
const eyeHeight = 1.6;

async function readModel() {
  const res = await fetch('/static/campus-3d.json.gz', { credentials: 'same-origin' });
  if (!res.ok) throw Error('Файл модели недоступен.');
  const bytes = new Uint8Array(await res.arrayBuffer());
  let json;
  if (bytes[0] === 31 && bytes[1] === 139) {
    if (!('DecompressionStream' in window)) throw Error('Браузер не поддерживает распаковку модели.');
    json = await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).json();
  } else json = JSON.parse(new TextDecoder().decode(bytes));
  if (json.version !== 1 || !json.levels?.outside || !(json.step > 0))
    throw Error('Версия модели не поддерживается.');
  return json;
}
function buildMesh(group, step, palette, material) {
  const n = group.i.length,
    positions = new Float32Array(n * 3),
    colors = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) {
    const source = group.i[i] * 3,
      offset = i * 3,
      color = palette[group.c[Math.floor(i / 3)]] || palette[0];
    positions[offset] = group.p[source] * step;
    positions[offset + 1] = group.p[source + 1] * step;
    positions[offset + 2] = group.p[source + 2] * step;
    color.toArray(colors, offset);
  }
  const geo = new BufferGeometry();
  geo.setAttribute('position', new Float32BufferAttribute(positions, 3));
  geo.setAttribute('color', new Float32BufferAttribute(colors, 3));
  geo.computeVertexNormals();
  geo.computeBoundingSphere();
  const mesh = new Mesh(geo, material);
  mesh.userData.kind = group.kind;
  return mesh;
}
// R stores the observed grid state. Alpha clips the auxiliary outdoor ground plane to mapped terrain.
function fieldTexture(field, layer, context) {
  const [x0, z0, x1, z1] = field.bounds;
  const canvas = document.createElement('canvas');
  canvas.width = Math.ceil((x1 - x0) * 3);
  canvas.height = Math.ceil((z1 - z0) * 3);
  const ctx = canvas.getContext('2d');
  ctx.scale(canvas.width / (x1 - x0), canvas.height / (z1 - z0));
  ctx.translate(-x0, -z0);
  ctx.fillStyle = '#000';
  if (layer.id === 'outside') {
    for (const f of groundPolygons(layer, context)) ctx.fill(new Path2D(polygonPath(f)), 'evenodd');
    ctx.globalCompositeOperation = 'destination-out';
    for (const f of layer.features.filter((f) => f.kind === 'building')) ctx.fill(new Path2D(polygonPath(f)), 'evenodd');
  } else {
    ctx.fillRect(x0, z0, x1 - x0, z1 - z0);
  }
  ctx.globalCompositeOperation = 'source-atop';
  const step = field.step_m;
  for (const c of field.cells) {
    if (c.independent_views <= 0 || !['covered', 'partial'].includes(c.state)) continue;
    ctx.fillStyle = c.state === 'covered' ? '#ff0000' : '#800000';
    ctx.fillRect(field.origin[0] + c.ix * step, field.origin[1] + c.iz * step, step, step);
  }
  const texture = new CanvasTexture(canvas);
  texture.flipY = false;
  texture.magFilter = texture.minFilter = NearestFilter;
  texture.generateMipmaps = false;
  return texture;
}
// Use the same lit, depth-tested triangles and authored vertex colours. Only the mapped horizontal
// ground may take its score from a plan cell. Walls and upper building surfaces keep their own evidence.
function fieldMaterial(surfaceKind, uniforms) {
  const material = new MeshLambertMaterial({ vertexColors: true, side: DoubleSide });
  material.customProgramCacheKey = () => 'atlas-field-' + surfaceKind;
  material.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, uniforms);
    shader.vertexShader = 'varying vec3 atlasPoint; varying float atlasFlat;\n' + shader.vertexShader;
    shader.vertexShader = shader.vertexShader.replace('#include <begin_vertex>', `
      #include <begin_vertex>
      atlasPoint = position;
      atlasFlat = abs(normal.y);
    `);
    shader.fragmentShader = `varying vec3 atlasPoint; varying float atlasFlat;
      uniform sampler2D atlasField; uniform vec2 atlasOrigin; uniform vec2 atlasExtent;
      uniform vec3 atlasUnseen; uniform vec3 atlasPartial; uniform vec3 atlasCovered;
    ` + shader.fragmentShader;
    shader.fragmentShader = shader.fragmentShader.replace('#include <color_fragment>', `
      #include <color_fragment>
      vec2 atlasUV = (atlasPoint.xz - atlasOrigin) / atlasExtent;
      vec4 evidence = texture2D(atlasField, clamp(atlasUV, 0.0, 1.0));
      bool inMappedGround = evidence.a > 0.5 && all(greaterThanEqual(atlasUV,vec2(0.0))) && all(lessThan(atlasUV,vec2(1.0)));
      bool showAtlas = ${surfaceKind === 'outdoor-ground' ? 'inMappedGround' : 'true'};
      bool groundEvidence = inMappedGround && atlasFlat > .8 && ${surfaceKind === 'surface' ? 'false' :
        surfaceKind === 'outdoor-object' ? 'atlasPoint.y >= -.15 && atlasPoint.y <= .75' : 'true'};
      if (showAtlas) {
        vec3 ink = !groundEvidence || evidence.r < .25 ? atlasUnseen : evidence.r < .75 ? atlasPartial : atlasCovered;
        float luminance = dot(diffuseColor.rgb, vec3(.2126,.7152,.0722));
        diffuseColor.rgb = mix(diffuseColor.rgb, ink * (.36 + .80 * luminance), .79);
      }
    `);
  };
  return material;
}
// The patch pass tests against the same depth buffer as the campus. Camera and target raycasts
// use only the original geometry, even when a patch is drawn over its visible face.
function surfaceMaterial(state) {
  return new ShaderMaterial({
    uniforms: {
      shade: { value: new Color(tones[state].color) },
      pattern: { value: ['unseen','needed'].includes(state) ? 2 : state === 'partial' ? 1 : 0 },
      chosen: { value: 0 },
    },
    vertexShader: `varying vec2 tile; void main(){tile=uv; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.0);}`,
    fragmentShader: `uniform vec3 shade; uniform int pattern; uniform int chosen; varying vec2 tile;
      void main(){
        float x=gl_FragCoord.x,y=gl_FragCoord.y;
        float stripe=pattern==2?mod(x+y,11.0):pattern==1?mod(y,9.0):5.0;
        vec3 col=mix(shade, vec3(1.0), stripe<1.6 ? 0.33:0.0);
        vec2 edge=min(tile,1.0-tile)/max(fwidth(tile),vec2(.0001));
        if(chosen==1 && min(edge.x,edge.y)<2.2)col=vec3(.02,.07,.07);
        gl_FragColor=vec4(col,.85);
        #include <colorspace_fragment>
      }`,
    transparent: true,
    depthTest: true,
    depthWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: -2,
    polygonOffsetUnits: -2,
    side: DoubleSide,
  });
}
function surfaceMesh(surface) {
  const vertices = corners(surface);
  if (!vertices) return null;
  const geometry = new BufferGeometry();
  geometry.setAttribute('position', new Float32BufferAttribute(vertices.flat(), 3));
  const indices = [];
  for (let i = 1; i < vertices.length - 1; i++) indices.push(0, i, i + 1);
  geometry.setIndex(indices);
  const uvs =
    vertices.length === 4
      ? [0, 0, 1, 0, 1, 1, 0, 1]
      : vertices.flatMap((_, i) => [
          0.5 + 0.5 * Math.cos((i * 2 * Math.PI) / vertices.length),
          0.5 + 0.5 * Math.sin((i * 2 * Math.PI) / vertices.length),
        ]);
  geometry.setAttribute('uv', new Float32BufferAttribute(uvs, 2));
  geometry.computeBoundingSphere();
  const mesh = new Mesh(geometry, surfaceMaterial(tone(surface)));
  if (surface.one_sided) {
    mesh.material.side = FrontSide;
    const origin = vec(...vertices[0]);
    mesh.userData.front = vec(...vertices[1]).sub(origin).cross(vec(...vertices[2]).sub(origin)).normalize();
  }
  mesh.renderOrder = 2;
  mesh.userData.surface = surface.id;
  mesh.userData.data = surface;
  mesh.userData.centre = new Vector3();
  for (const p of vertices) mesh.userData.centre.add(vec(...p));
  mesh.userData.centre.divideScalar(vertices.length);
  return mesh;
}
export async function makeView(callbacks) {
  const data = await readModel();
  return new CampusView(data, callbacks);
}
class CampusView {
  constructor(data, callbacks) {
    this.data = data;
    this.cb = callbacks;
    this.host = document.querySelector('#scene-3d');
    this.canvas = document.querySelector('#model-canvas');
    this.overlay = document.querySelector('#scene-overlay');
    this.patchLabels = document.querySelector('#surface-labels-3d');
    this.renderer = new WebGLRenderer({
      canvas: this.canvas,
      antialias: true,
      alpha: false,
      powerPreference: 'low-power',
    });
    this.renderer.setPixelRatio(Math.min(1.75, devicePixelRatio || 1));
    this.scene = new Scene();
    this.scene.background = new Color('#e5ece5');
    this.scene.add(new HemisphereLight(0xfffcf1, 0xc0cbb8, 1.8));
    const sun = new DirectionalLight(0xfff7df, 1.65);
    sun.position.set(-90, 155, -58);
    this.scene.add(sun);
    this.material = new MeshLambertMaterial({ vertexColors: true, side: DoubleSide });
    this.fieldUniforms = {
      atlasField: { value: null }, atlasOrigin: { value: new Vector2() }, atlasExtent: { value: new Vector2() },
      atlasUnseen: { value: new Color(tones.unseen.color) }, atlasPartial: { value: new Color(tones.partial.color) },
      atlasCovered: { value: new Color(tones.covered.color) },
    };
    this.fieldMaterials = new Map(['indoor-ground', 'outdoor-ground', 'surface', 'outdoor-object']
      .map((kind) => [kind, fieldMaterial(kind, this.fieldUniforms)]));
    this.palette = data.palette.map((value) => new Color(value));
    this.camera = new PerspectiveCamera(43, 1, 0.12, 2700);
    this.controls = new OrbitControls(this.camera, this.canvas);
    this.controls.maxPolarAngle = Math.PI * 0.48;
    this.controls.minPolarAngle = 0.045;
    this.controls.minDistance = 2;
    this.controls.maxDistance = 1400;
    this.controls.screenSpacePanning = false;
    this.controls.listenToKeyEvents(this.canvas);
    this.controls.addEventListener('change', () => this.draw());
    this.ray = new Raycaster();
    this.models = new Map();
    this.patches = new Group();
    this.scene.add(this.patches);
    this.entries = [];
    this.items = [];
    this.cells = [];
    this.showing = true;
    this.observer = new ResizeObserver(() => this.resize());
    this.observer.observe(this.host);
    this.events();
    this.resize();
  }
  resize() {
    const w = this.host.clientWidth,
      h = this.host.clientHeight;
    if (!w || !h) return;
    this.w = w;
    this.h = h;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.draw();
  }
  setVisible(on) {
    this.showing = on;
    if (on) this.resize();
  }
  setLayer(layer) {
    if (!layer || this.layer?.id === layer.id) return;
    this.leaveEye(false);
    if (this.model) this.scene.remove(this.model);
    this.layer = layer;
    const data = this.data.levels[layer.id];
    this.y = data.y;
    if (!this.models.has(layer.id)) {
      const group = new Group();
      for (const src of data.groups)
        if (src.i?.length) group.add(buildMesh(src, this.data.step, this.palette, this.material));
      this.models.set(layer.id, group);
    }
    this.model = this.models.get(layer.id);
    this.scene.add(this.model);
    this.model.updateMatrixWorld(true);
    this.overlay.replaceChildren();
    this.items = [];
    this.cells = [];
    this.chosen = null;
    this.eye = null;
    this.target = null;
    this.syncMarks();
    this.fit();
  }
  fit() {
    if (!this.layer) return;
    this.leaveEye(false);
    const [a, b, c, d] = this.layer.bounds;
    const dx = c - a,
      dz = d - b,
      fov = (this.camera.fov * Math.PI) / 180;
    const distance =
      (Math.max(dx / Math.max(0.4, this.camera.aspect), dz * 0.76 + dx * 0.13) / (2 * Math.tan(fov / 2))) *
      1.18;
    this.look((a + c) / 2, (b + d) / 2, distance, true);
  }
  look(x, z, distance, reset = false) {
    this.leaveEye(false);
    const direction = reset
      ? (this.layer.id === 'outside' ? vec(-0.19, 0.72, -1) : vec(0.12, 0.83, 1)).normalize()
      : this.camera.position.clone().sub(this.controls.target).normalize();
    if (direction.lengthSq() < 0.5) direction.set(0.12, 0.64, 0.8).normalize();
    this.controls.target.set(x, this.y, z);
    this.camera.position.copy(this.controls.target).addScaledVector(direction, distance);
    this.controls.update();
    this.draw();
  }
  zoomTo(x, z) {
    this.look(x, z, Math.max(14, Math.min(51, this.camera.position.distanceTo(this.controls.target))));
  }
  scaleAt(k) {
    if (this.fp) return;
    const v = this.camera.position.clone().sub(this.controls.target);
    const d = Math.max(2, Math.min(1400, v.length() / k));
    this.camera.position.copy(this.controls.target).add(v.normalize().multiplyScalar(d));
    this.controls.update();
    this.draw();
  }
  frameShot(eye, target) {
    this.leaveEye(false);
    const a = vec(eye.x, Number.isFinite(eye.y) ? eye.y : this.y + eyeHeight, eye.z);
    const b = vec(target.x, Number.isFinite(target.y) ? target.y : this.y + eyeHeight, target.z);
    const length = a.distanceTo(b),
      mid = a.clone().lerp(b, 0.45),
      outward = a.clone().sub(b);
    outward.y = 0;
    if (outward.lengthSq() < 0.01) outward.set(0.1, 0, 1);
    outward.normalize();
    outward.y = 0.8;
    outward.normalize();
    const distance = Math.min(250, Math.max(14, (length * 1.7) / Math.min(1, this.camera.aspect)));
    this.controls.target.copy(mid);
    this.camera.position.copy(mid).addScaledVector(outward, distance);
    this.controls.update();
    this.draw();
  }
  setCoverage(surfaces, visible, selected, field) {
    if (this.model) {
      if (this.field !== field) {
        this.field = field;
        this.fieldUniforms.atlasField.value?.dispose();
        this.fieldUniforms.atlasField.value = field ? fieldTexture(field, this.layer, this.cb.context) : null;
        if (field) {
          const [x, z, x1, z1] = field.bounds;
          this.fieldUniforms.atlasOrigin.value.set(x, z);
          this.fieldUniforms.atlasExtent.value.set(x1 - x, z1 - z);
        }
      }
      const outside = this.layer.id === 'outside';
      for (const mesh of this.model.children) {
        const ground = mesh.userData.kind === 'floor';
        const kind = outside ? (ground ? 'outdoor-ground' : 'outdoor-object') : (ground ? 'indoor-ground' : 'surface');
        mesh.material = visible && field ? this.fieldMaterials.get(kind) : this.material;
      }
    }
    if (this.patchSource !== surfaces) {
      this.patchSource = surfaces;
      for (const mesh of this.patches.children) {
        mesh.geometry.dispose();
        mesh.material.dispose();
      }
      this.patches.clear();
      for (const surface of surfaces) {
        const mesh = surfaceMesh(surface);
        if (mesh) this.patches.add(mesh);
      }
      this.patches.updateMatrixWorld(true);
    }
    this.patches.visible = visible;
    for (const mesh of this.patches.children)
      mesh.material.uniforms.chosen.value = Number(mesh.userData.surface === selected);
    this.draw();
  }
  setLandmarks(items, chosen) {
    this.items = items;
    this.chosen = chosen;
    this.syncMarks();
  }
  setPoints(cells, selected) {
    this.cells = cells;
    this.selected = selected;
    this.syncMarks();
  }
  setPose(mode, eye, target) {
    this.mode = mode;
    this.eye = eye;
    this.target = target;
    if (this.fp && (!eye || !target)) this.leaveEye();
    this.canvas.classList.toggle('marking', Boolean(mode && mode !== 'done'));
    this.overlay.classList.toggle('marking', Boolean(mode));
    this.syncMarks();
  }
  floorHeight(point) {
    const mesh = this.model?.children.find((m) => m.userData.kind === 'floor');
    if (!mesh) return this.y;
    const ray = new Raycaster(vec(point.x, this.y + 25, point.z), vec(0, -1, 0));
    return ray.intersectObject(mesh, false)[0]?.point.y ?? this.y;
  }
  eyeWorld() {
    return vec(
      this.eye.x,
      Number.isFinite(this.eye.y) ? this.eye.y : this.floorHeight(this.eye) + eyeHeight,
      this.eye.z,
    );
  }
  targetWorld() {
    return vec(
      this.target.x,
      Number.isFinite(this.target.y) ? this.target.y : this.y + eyeHeight,
      this.target.z,
    );
  }
  switchEye() {
    if (this.fp) {
      this.leaveEye();
      return;
    }
    if (!this.eye || !this.target) return;
    const eye = this.eyeWorld(),
      target = this.targetWorld();
    if (eye.distanceToSquared(target) < 0.01) return;
    this.saved = { pos: this.camera.position.clone(), target: this.controls.target.clone() };
    this.fp = true;
    this.controls.enabled = false;
    this.camera.position.copy(eye);
    const dir = target.sub(eye).normalize();
    this.yaw = Math.atan2(dir.x, dir.z);
    this.pitch = Math.asin(dir.y);
    this.orientEye();
    this.cb.onPerspective(true);
    this.draw();
  }
  orientEye() {
    const d = vec(
      Math.sin(this.yaw) * Math.cos(this.pitch),
      Math.sin(this.pitch),
      Math.cos(this.yaw) * Math.cos(this.pitch),
    );
    this.camera.lookAt(this.camera.position.clone().add(d));
    this.camera.updateMatrixWorld();
  }
  leaveEye(restore = true) {
    if (!this.fp) return;
    this.fp = false;
    this.controls.enabled = true;
    if (restore) {
      this.camera.position.copy(this.saved.pos);
      this.controls.target.copy(this.saved.target);
      this.controls.update();
    }
    this.cb.onPerspective(false);
    this.draw();
  }
  projectWorld(point) {
    const p = point.clone().project(this.camera);
    if (p.z < -1 || p.z > 1 || !Number.isFinite(p.x)) return null;
    return { x: ((p.x + 1) * this.w) / 2, y: ((1 - p.y) * this.h) / 2 };
  }
  marker(cls, title, text, point) {
    const clickable = cls.includes('recommendation');
    const e = document.createElement(clickable ? 'button' : 'div');
    e.className = 'scene-marker ' + cls;
    e.title = title;
    e.textContent = text;
    if (clickable) {
      e.type = 'button';
      e.setAttribute('aria-label', title);
    }
    this.overlay.append(e);
    this.entries.push({ e, point });
    return e;
  }
  syncMarks() {
    if (!this.model) return;
    const overlay = this.overlay;
    overlay.replaceChildren();
    this.entries = [];
    this.minors = [];
    this.line = null;
    const selectedCell = this.cells.find((c) => c.id === this.selected);
    const showPose = this.eye || this.target;
    if ((this.eye && this.target) || (!showPose && selectedCell)) {
      const s = document.createElementNS(ns, 'svg');
      s.setAttribute('class', 'sight');
      this.line = document.createElementNS(ns, 'line');
      for (const [k, v] of Object.entries({
        stroke: '#174f42',
        'stroke-width': 2,
        'stroke-dasharray': '5 3',
      }))
        this.line.setAttribute(k, v);
      s.append(this.line);
      overlay.append(s);
    }
    const seen = new Set();
    for (const c of [...(selectedCell ? [selectedCell] : []), ...this.cells]) {
      const key = c.x + ',' + c.z;
      if (seen.has(key)) continue;
      seen.add(key);
      const e = this.marker(
        'recommendation ' + c.state + (c.id === this.selected ? ' active' : ''),
        c.label,
        '•',
        vec(c.x, this.y + 0.1, c.z),
      );
      e.dataset.cell = c.id;
      e.tabIndex = this.mode ? -1 : 0;
      e.onclick = () => {
        if (!this.mode) this.cb.onCell(c.id);
      };
    }
    if (this.eye) this.marker('eye', 'Камера', '●', this.eyeWorld());
    if (this.target) this.marker('target', 'Цель', '+', this.targetWorld());
    if (located(this.chosen)) {
      const e = this.marker('named', this.chosen.label, '', vec(this.chosen.x, this.y + 0.1, this.chosen.z));
      e.dataset.landmark = this.chosen.id;
      const label = document.createElement('span');
      label.textContent = this.chosen.label;
      e.append(label);
    }
    for (let i = 0; i < 6; i++) {
      const e = document.createElement('span');
      e.className = 'scene-minor';
      overlay.append(e);
      this.minors.push(e);
    }
    this.draw();
  }
  updatePatchLabels() {
    const labels = this.patchLabels;
    labels.replaceChildren();
    if (
      !this.showing ||
      this.mode ||
      this.fp ||
      !this.patches.visible ||
      !this.model ||
      !this.host.clientWidth
    )
      return;
    const candidates = [];
    for (const mesh of this.patches.children) {
      const at = mesh.userData.centre,
        p = this.projectWorld(at);
      if (mesh.userData.front && mesh.userData.front.dot(this.camera.position.clone().sub(at)) <= 0) continue;
      if (!p || p.x < 34 || p.x > this.w - 48 || p.y < 95 || p.y > this.h - 40) continue;
      const shape = mesh.userData.data.vertices.map((v) => this.projectWorld(vec(...v)));
      if (shape.some((q) => !q)) continue;
      const area =
        Math.abs(
          shape.reduce((total, a, i) => {
            const b = shape[(i + 1) % shape.length];
            return total + a.x * b.y - a.y * b.x;
          }, 0),
        ) / 2;
      if (area >= 3) candidates.push({ mesh, p, at, area });
    }
    const selected = [];
    const ray = new Raycaster();
    for (const c of candidates.sort((a, b) => b.area - a.area).slice(0, 12)) {
      if (selected.some((p) => Math.abs(p.x - c.p.x) < 96 && Math.abs(p.y - c.p.y) < 55)) continue;
      const direction = c.at.clone().sub(this.camera.position),
        dist = direction.length();
      ray.set(this.camera.position, direction.normalize());
      ray.far = Math.max(0.01, dist - 0.17);
      if (ray.intersectObjects(this.model.children, false).length) continue;
      const surface = c.mesh.userData.data,
        b = document.createElement('button');
      b.type = 'button';
      b.className = 'patch-tag ' + tone(surface);
      b.textContent = tone(surface) === 'unseen' ? 'Нет фото' : pct(surface.p_need);
      b.title = namedSurface(surface);
      b.setAttribute('aria-label', b.title);
      b.dataset.surface = surface.id;
      b.style.left = c.p.x + 'px';
      b.style.top = c.p.y + 'px';
      b.onclick = () => this.cb.onSurface(surface.id);
      labels.append(b);
      selected.push(c.p);
      if (selected.length >= (this.w < 480 ? 2 : 3)) break;
    }
  }
  draw() {
    if (!this.showing || !this.model || !this.w || !this.h) return;
    this.camera.updateMatrixWorld();
    this.renderer.render(this.scene, this.camera);
    clearTimeout(this.labelTimer);
    this.patchLabels.replaceChildren();
    if (!this.mode && !this.fp && this.patches.visible)
      this.labelTimer = setTimeout(() => this.updatePatchLabels(), 125);
    for (const { e, point } of this.entries) {
      const p = this.projectWorld(point);
      e.hidden =
        !p || p.x < 0 || p.y < 0 || p.x > this.w || p.y > this.h || (this.fp && e.classList.contains('eye'));
      if (!e.hidden) {
        e.style.transform = 'translate(' + p.x + 'px,' + p.y + 'px)';
        const title = e.firstElementChild;
        if (title) {
          const half = title.offsetWidth / 2;
          title.style.left = 6 + Math.max(0, half - p.x + 4) - Math.max(0, p.x + half + 4 - this.w) + 'px';
        }
      }
    }
    const project = (p) => this.projectWorld(vec(p.x, this.y + 0.12, p.z));
    const nearby =
      !this.fp && this.camera.position.distanceTo(this.controls.target) < 95
        ? nearbyLabels(this.items, this.chosen, project, this.w, this.h)
        : [];
    this.minors.forEach((e, i) => {
      const m = nearby[i];
      e.hidden = !m;
      if (!m) return;
      e.textContent = m.item.label;
      e.style.transform = 'translate(' + m.p.x + 'px,' + m.p.y + 'px) translate(-50%, -50%)';
    });
    if (this.line) {
      const c = this.cells.find((v) => v.id === this.selected);
      const a = this.eye ? this.projectWorld(this.eyeWorld()) : c && project(c);
      const b = this.target
        ? this.projectWorld(this.targetWorld())
        : c && project({ x: c.target_x, z: c.target_z });
      const visible = Boolean(a && b && !this.fp);
      this.line.style.display = visible ? '' : 'none';
      if (visible)
        for (const [k, v] of Object.entries({ x1: a.x, y1: a.y, x2: b.x, y2: b.y }))
          this.line.setAttribute(k, v);
    }
  }
  pick(clientX, clientY) {
    if ((!this.mode && !this.patches.visible) || this.mode === 'done' || !this.model) return;
    const rect = this.canvas.getBoundingClientRect();
    const p = new Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      1 - ((clientY - rect.top) / rect.height) * 2,
    );
    this.ray.setFromCamera(p, this.camera);
    if (!this.mode) {
      const patch = this.ray.intersectObjects(this.patches.children, false)[0];
      const front = this.ray.intersectObjects(this.model.children, false)[0];
      if (patch && (!front || patch.distance <= front.distance + 0.15)) {
        this.cb.onSurface(patch.object.userData.surface);
      } else if (front && this.field) {
        const floor = front.object.userData.kind === 'floor';
        const outside = this.layer.id === 'outside';
        let ground = floor && Math.abs(front.face.normal.y) > .8;
        if (outside) {
          const img = this.fieldUniforms.atlasField.value.image;
          const [x, z, x1, z1] = this.field.bounds;
          const u = Math.floor((front.point.x - x) / (x1 - x) * img.width);
          const v = Math.floor((front.point.z - z) / (z1 - z) * img.height);
          const mapped = img.getContext('2d').getImageData(u, v, 1, 1).data[3] > 127;
          if (floor && !mapped) return;
          ground = mapped && Math.abs(front.face.normal.y) > .8 && (floor || (front.point.y >= -.15 && front.point.y <= .75));
        }
        this.cb.onField(front.point, ground);
      }
      return;
    }
    const hit = this.ray.intersectObjects(this.model.children, false)[0];
    if (!hit) {
      this.cb.onMiss('Выберите поверхность модели в пределах кампуса.');
      return;
    }
    if (this.mode === 'eye') {
      const kind = hit.object.userData.kind;
      if (Math.abs(hit.face.normal.y) < 0.64 || kind === 'partition' || !this.cb.cameraAllowed(hit.point)) {
        this.cb.onMiss(
          'Для камеры выберите видимый пол, ступень или площадку. Для помещения переключите этаж.',
        );
        return;
      }
    }
    this.cb.onPlace({
      x: hit.point.x,
      z: hit.point.z,
      y: hit.point.y + (this.mode === 'eye' ? eyeHeight : 0),
    });
  }
  events() {
    const active = new Map();
    let dragged = false;
    this.canvas.addEventListener('pointerdown', (e) => {
      if (!active.size) dragged = false;
      active.set(e.pointerId, { x: e.clientX, y: e.clientY, lastX: e.clientX, lastY: e.clientY });
      if (active.size > 1 || e.button !== 0) dragged = true;
      if (this.fp) this.canvas.setPointerCapture(e.pointerId);
    });
    this.canvas.addEventListener('pointermove', (e) => {
      const a = active.get(e.pointerId);
      if (!a) return;
      if (Math.hypot(e.clientX - a.x, e.clientY - a.y) > 5) dragged = true;
      if (this.fp && dragged && active.size === 1) {
        this.yaw -= (e.clientX - a.lastX) * 0.006;
        this.pitch = Math.max(-1.48, Math.min(1.48, this.pitch + (e.clientY - a.lastY) * 0.006));
        this.orientEye();
        this.draw();
      }
      a.lastX = e.clientX;
      a.lastY = e.clientY;
    });
    this.canvas.addEventListener('pointercancel', (e) => {
      dragged = true;
      active.delete(e.pointerId);
    });
    this.canvas.addEventListener('pointerup', (e) => {
      if (!active.delete(e.pointerId)) return;
      if (!dragged && !active.size) this.pick(e.clientX, e.clientY);
    });
    this.canvas.addEventListener('keydown', (e) => {
      if (e.key === 'Home') {
        e.preventDefault();
        this.fit();
      }
      if (e.key === 'Escape') {
        this.leaveEye();
      }
      if (['+', '=', '-'].includes(e.key)) {
        e.preventDefault();
        this.scaleAt(e.key === '-' ? 0.8 : 1.25);
      }
    });
    this.canvas.addEventListener('webglcontextlost', (e) => {
      e.preventDefault();
      this.cb.onMiss('Браузер потерял 3D-контекст. Перейдите на план или перезагрузите страницу.');
    });
  }
}
