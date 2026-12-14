import { BuildingSection, isLevel, paint, solid, detailPlan } from './section.js';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { gunzipSync } from 'three/addons/libs/fflate.module.js';
import { compactDevice, pixelRatio, releaseRenderer } from './device.js';
import payload from './geometry-payload.json';
import { readLayer, markLayer } from './model-layer.js';
import { makePlanFallback } from './plan-fallback.js';
import { createRoomNumbers } from './room-numbers.js';
import { readEvidence } from './map-evidence.js';
import { gridUniforms, updateGrid, surveyFloor, evidencePatches, removePatches } from './mesh-evidence.js';

const noRooms = [];

const ns='http://www.w3.org/2000/svg';
const V=(x,y,z)=>new THREE.Vector3(x,y,z);
const sv=(tag,attrs,parent)=>{
  const node=document.createElementNS(ns,tag);
  Object.entries(attrs||{}).forEach(([key,value])=>node.setAttribute(key,value));
  parent?.append(node);
  return node;
};
const ringContains=(ring,x,z)=>{
  let inside=false;
  for(let i=0,j=ring.length-1;i<ring.length;j=i++){
    const a=ring[i],b=ring[j];
    if((a[1]>z)!=(b[1]>z)&&x<(b[0]-a[0])*(z-a[1])/(b[1]-a[1])+a[0])inside=!inside;
  }
  return inside;
};
const inPolygon=(poly,x,z)=>ringContains(poly.outline,x,z)&&!(poly.holes||[]).some(r=>ringContains(r,x,z));
// Some plan-only observations are inside a thicker facade in the physical
// model. Move only the colour patch to the first face along its source normal.
// Keep the signed coordinates, pin positions and evidence data unchanged.
function onVisibleFace(surface,shell){
  if(!surface.one_sided || !shell?.length)return surface;
  const [a,b,c]=surface.vertices;
  const direction=V(...b).sub(V(...a)).cross(V(...c).sub(V(...a))).normalize();
  if(Math.abs(direction.y)>.03)return surface;
  const x=surface.vertices.reduce((s,p)=>s+p[0],0)/surface.vertices.length;
  const z=surface.vertices.reduce((s,p)=>s+p[2],0)/surface.vertices.length;
  const poly=shell.find(p=>inPolygon(p,x,z));
  if(!poly)return surface;
  const {x:nx,z:nz}=direction;
  let nearest=Infinity;
  for(const ring of [poly.outline,...poly.holes]){
    for(let i=0;i<ring.length;i++){
      const [x0,z0]=ring[i], [x1,z1]=ring[(i+1)%ring.length];
      const dx=x1-x0,dz=z1-z0,det=nx*dz-nz*dx;
      if(Math.abs(det)<1e-8)continue;
      const t=((x0-x)*dz-(z0-z)*dx)/det, tSeg=((x0-x)*nz-(z0-z)*nx)/det;
      if(t>=0 && tSeg>=0 && tSeg<=1)nearest=Math.min(nearest,t);
    }
  }
  if(nearest>1.1)return surface;
  const move=(x,z)=>[x+nx*(nearest+.012),z+nz*(nearest+.012)];
  const vertices=surface.vertices.map(([x,y,z])=>{const [u,v]=move(x,z);return [u,y,v];});
  // Plan mode keeps the measured trace. 3D mode uses the visible face.
  return {...surface,displayVertices:vertices};
}
function floorMaterial() {
  const material=solid('#efb6a4');
  material.userData.covered={value:1};
  material.onBeforeCompile=(shader)=>{
    shader.uniforms.atlasShade=material.userData.covered;
    shader.vertexShader='varying vec2 atlasPlan;\n'+shader.vertexShader.replace('#include <begin_vertex>','#include <begin_vertex>\n atlasPlan=position.xz;');
    shader.fragmentShader='varying vec2 atlasPlan; uniform float atlasShade;\n'+shader.fragmentShader.replace('#include <color_fragment>',`#include <color_fragment>
      float phase=(atlasPlan.x*0.48+atlasPlan.y*0.88)/1.7;
      float d=abs(fract(phase)-0.5);
      float w=clamp(fwidth(phase),.018,.55);
      float line=(1.0-smoothstep(0.025,0.025+w,d))*(1.0-smoothstep(.24,.65,w));
      diffuseColor.rgb *= 1.0-atlasShade*line*.115;`);
  };
  return material;
}
function polygonShape(poly) {
  const ring=(v,p)=>{v.forEach(([x,z],i)=>i?p.lineTo(x,-z):p.moveTo(x,-z));p.closePath();return p;};
  const shape = ring(poly.outline,new THREE.Shape());
  for (const h of poly.holes||[]) shape.holes.push(ring(h,new THREE.Path()));
  return shape;
}
class Atlas {
  constructor(host,data,canvas,context,compact=false,initial={}){
    this.host=host;this.data=data;this.level='4';this.mode='3d';this.cover=true;this.step=null;
    this.entities=[];this.scene=new THREE.Scene();this.grids=new Map();this.lastFloor='4';
    this.compact=compact;
    if(initial.level){this.level=initial.level;this.lastFloor=initial.lastFloor;}
    this.renderer=new THREE.WebGLRenderer({canvas,context,alpha:true,antialias:!compact,powerPreference:'low-power'});
    this.renderer.setClearColor('#edf1e9',0); this.renderer.shadowMap.enabled=!compact;this.renderer.shadowMap.autoUpdate=false;this.renderer.shadowMap.type=THREE.PCFSoftShadowMap;
    this.canvas=this.renderer.domElement;this.canvas.setAttribute('aria-label','Интерактивная карта РНИМУ');this.canvas.style.cssText='position:absolute;inset:0;width:100%;height:100%;display:block;touch-action:none';
    host.append(this.canvas);this.overlay=sv('svg',{'aria-hidden':'true',style:'position:absolute;inset:0;width:100%;height:100%;pointer-events:none;overflow:hidden'},host);
    this.drawRoomNumbers = createRoomNumbers(this.overlay);
    this.notes = sv('g',{},this.overlay);
    this.scene.add(new THREE.HemisphereLight('#fff8ec','#c3b8ab',1.65));
    this.sun=new THREE.DirectionalLight('#fffdf0',2.04);this.sun.castShadow=!compact;const res=host.clientWidth<620?1024:2048;this.sun.shadow.mapSize.set(res,res);
    Object.assign(this.sun.shadow.camera,{left:-220,right:220,top:185,bottom:-185,near:1,far:600});this.sun.shadow.camera.updateProjectionMatrix();
    this.sun.shadow.normalBias=.045;this.sun.shadow.bias=-.000125;this.scene.add(this.sun,this.sun.target);
    this.shadow=new THREE.Mesh(new THREE.PlaneGeometry(1100,800),new THREE.ShadowMaterial({color:'#5a6554',opacity:.22,transparent:true,depthWrite:false}));
    this.shadow.rotation.x=-Math.PI/2;this.shadow.receiveShadow=true;if(!compact)this.scene.add(this.shadow);
    this.camera=new THREE.OrthographicCamera(-1,1,1,-1,0.1,1600);
    this.controls=new OrbitControls(this.camera,this.canvas);this.controls.enableDamping=false;this.controls.enablePan=true;
    this.controls.mouseButtons={LEFT:THREE.MOUSE.PAN,MIDDLE:THREE.MOUSE.DOLLY,RIGHT:THREE.MOUSE.ROTATE};
    this.controls.touches={ONE:THREE.TOUCH.PAN,TWO:THREE.TOUCH.DOLLY_ROTATE};
    this.controls.screenSpacePanning=false;this.controls.minPolarAngle=.01;this.controls.maxPolarAngle=Math.PI*.44;this.controls.minZoom=.10;this.controls.maxZoom=18;
    this.controls.addEventListener('change',()=>this.draw());
    this.ray=new THREE.Raycaster();
    this.canvas.addEventListener('contextmenu',e=>e.preventDefault());
    let press=null;
    this.canvas.addEventListener('pointerdown',e=>{if(e.isPrimary&&e.button===0)press={x:e.clientX,y:e.clientY,moved:false};else press=null;});
    this.canvas.addEventListener('pointermove',e=>{if(press&&Math.hypot(e.clientX-press.x,e.clientY-press.y)>6)press.moved=true;});
    this.canvas.addEventListener('pointercancel',()=>press=null);
    this.canvas.addEventListener('pointerup',e=>{if(press&&!press.moved&&e.isPrimary&&e.button===0)this.pick(e);press=null;});
    this.resizeObserver=new ResizeObserver(()=>this.resize());this.resizeObserver.observe(host);
    this.buildCampus();this.resize(true);
    if(initial.pose){
      this.focusLabel=initial.focus;
      this.camera.zoom=THREE.MathUtils.clamp((this.camera.top-this.camera.bottom)/initial.pose.span,.1,18);
      this.camera.updateProjectionMatrix();
      this.orient(initial.pose.target[0],initial.pose.target[2]);
    }else this.home();
  }
  dispose(){
    this.suspend=true;
    cancelAnimationFrame(this.repaint);
    cancelAnimationFrame(this.section.frame);
    this.resizeObserver.disconnect();
    this.controls.dispose();
    for(const grid of this.grids.values())grid.evidenceGrid.value?.dispose();
    releaseRenderer(this.renderer,this.scene);
    this.canvas.remove();this.overlay.remove();
  }
  buildCampus(){
    this.model=new THREE.Group();
    this.model.name='РНИМУ';
    this.scene.add(this.model);
    this.shadow.position.set(150,-.07,40);
    this.sun.position.set(110,170,2);this.sun.target.position.set(155,0,52);
    for(const id of Object.keys(this.data.levels)) this.grids.set(id,gridUniforms());
    const grid=this.grids.get('outside');
    const graded=id=>surveyFloor(floorMaterial(),this.grids.get(id));
    this.section=new BuildingSection(this.renderer,this.model,this.data,{
      materialForFloor:graded, landmark:true, shadows:!this.compact
    });
    this.site=new THREE.Group();
    this.site.name='Кампус';
    this.model.add(this.site);
    this.exterior=[];
    const d=this.data.levels.outside;
    for(const src of d.groups){
      const g=paint(src,this.data);
      const m=surveyFloor(solid('#ffffff'),grid,true);m.vertexColors=true;
      const obj=new THREE.Mesh(g,m);
      obj.userData={kind:src.kind,level:'outside'};
      obj.name=src.kind;
      obj.castShadow=true;obj.receiveShadow=true;
      if(src.kind==='architecture') this.section.clip(obj);
      this.site.add(obj);
      this.exterior.push(obj);
    }
    const surfaces = new Map();
    const addGround=(poly,type)=>{
      if(!surfaces.has(type)) surfaces.set(type,[]);
      surfaces.get(type).push(polygonShape(poly));
    };
    for(const poly of d.terrain){
      if(poly.kind!=='building'&&poly.outline?.length>=3) addGround(poly,poly.kind==='lawn'?'lawn':'paving');
      if(poly.kind==='building') for(const h of poly.holes||[]) addGround({outline:h},'court');
    }
    this.ground=[];
    for(const [kind,shapes] of surfaces){
      const g=new THREE.ShapeGeometry(shapes);g.rotateX(-Math.PI/2);
      g.translate(0,kind==='court'?.04:kind==='lawn'?.03:.035,0);
      const m=graded('outside');
      const obj=new THREE.Mesh(g,m);obj.receiveShadow=true;
      obj.userData={kind:'floor',level:'outside',surface:kind};
      this.ground.push(obj);this.site.add(obj);
    }
    this.outsideTargets=[...this.exterior,...this.ground];
    this.main=this.exterior.find(o=>o.userData.kind==='architecture');
    this.siteBounds=new THREE.Box3().setFromObject(this.site);
    this.activate(this.level);
    this.section.apply(this.section.limit(this.level));
    this.setCoverage(this.cover);
  }
  activate(id){
    this.level=id;
    this.base=this.data.levels[id].y;
    this.grid=this.grids.get(id);
    const inside=id!=='outside';
    if(inside) this.lastFloor=id;
    this.entities=inside?[...this.section.floors.get(id).targets,this.main]:this.outsideTargets;
    this.host.dataset.level=id;
  }
  resize(initial=false){
    const w=this.host.clientWidth,h=this.host.clientHeight;if(w<2||h<2)return;
    if(this.w===w && this.h===h)return;
    const oldW=this.w;this.w=w;this.h=h;
    this.renderer.setDrawingBufferSize(w,h,pixelRatio(w,h,this.compact));
    const aspect=w/h;
    const span=w<620?Math.min(199,109/aspect):Math.max(148,Math.min(199,249/aspect));
    this.camera.top=span/2;this.camera.bottom=-span/2;this.camera.left=-span*aspect/2;this.camera.right=span*aspect/2;
    this.camera.updateProjectionMatrix();this.overlay.setAttribute('viewBox','0 0 '+w+' '+h);
    if(!initial && oldW) this.draw();
  }
  orient(x,z){
    const plan=this.mode==='plan';const y=this.section.frame?this.controls.target.y:this.base;
    this.controls.enableRotate=!plan;
    const offset=plan?V(0,300,.0002):V(-76,227,201);
    this.camera.up.set(0,1,0);this.controls.target.set(x,y,z);this.camera.position.copy(this.controls.target).add(offset);this.camera.lookAt(this.controls.target);this.controls.update();this.draw();
  }
  home(){
    const out=this.level==='outside';this.focusLabel=null;this.camera.zoom=1;this.camera.updateProjectionMatrix();
    this.orient(this.w<620?111:150,36);
  }
  fit(){
    this.focusLabel=null;
    const bounds=this.section.floors.get(this.level)?.bounds||this.siteBounds,c=bounds.getCenter(new THREE.Vector3());
    this.camera.zoom=1;this.camera.updateProjectionMatrix();this.orient(c.x,c.z);
    const pts=[];
    for(const x of [bounds.min.x,bounds.max.x])for(const z of [bounds.min.z,bounds.max.z])for(const y of [bounds.min.y,bounds.max.y])pts.push(this.project(x,y,z));
    const xs=pts.map(p=>p.x),ys=pts.map(p=>p.y);
    const width=Math.max(...xs)-Math.min(...xs),height=Math.max(...ys)-Math.min(...ys);
    this.camera.zoom=Math.max(.10,Math.min((this.w-68)/width,(this.h-144)/height));
    this.camera.updateProjectionMatrix();this.draw();
  }
  setLevel(id){
    id=String(id);if(!isLevel(id)||id===this.level)return;
    const start=this.controls.target.y;
    // Shift camera and orbit pivot together, retaining pan, bearing and zoom.
    // On exit we keep the pivot on the building, not the distant site centre.
    const dest=id==='outside'?start:this.data.levels[id].y;
    this.suspend=true;
    if(this.evidence!==undefined) this.setEvidence(null);
    this.setReconstruction(null);
    this.activate(id);
    this.selection=null;this.rec=null;this.focusLabel=null;
    this.setCoverage(this.cover);
    this.suspend=false;
    this.host.dataset.transition='true';
    this.section.move(id,(ease,done)=>{
      const y=THREE.MathUtils.lerp(start,dest,ease);
      this.camera.position.y+=y-this.controls.target.y;
      this.controls.target.y=y;
      if(done) delete this.host.dataset.transition;
      this.draw();
    },this.mode==='3d');
  }
  detailPlan(publicModel=false){
    return detailPlan(this.data,{
      target:this.controls.target.toArray(),
      direction:this.camera.position.clone().sub(this.controls.target).normalize().toArray(),
      span:(this.camera.top-this.camera.bottom)/this.camera.zoom
    },publicModel);
  }
  requestLevel(id){
    if(!this.step && !this.rec && isLevel(id))
      document.dispatchEvent(new CustomEvent('campus-level',{detail:id}));
  }
  setReconstruction(snapshot) {
    if (snapshot && snapshot.level !== this.level) return;
    const layer = readLayer(snapshot, this.level);
    if (layer && this.host.dataset.modelVersion === layer.version) return;
    if (!layer && !this.reconstructionMesh) return;
    const old = this.reconstructionMesh;
    if (old) {
      this.scene.remove(old);
      old.geometry.dispose();
      old.material.dispose();
      old.dispose();
      this.reconstructionMesh = null;
    }
    if (layer) {
      const size = layer.voxel_m;
      const mesh = new THREE.InstancedMesh(new THREE.BoxGeometry(size, size, size),
        new THREE.MeshBasicMaterial(), layer.voxels.length);
      const transform = new THREE.Matrix4(), color = new THREE.Color();
      layer.voxels.forEach(([x,y,z,r,g,b], i) => {
        mesh.setMatrixAt(i, transform.makeTranslation(x,y,z));
        mesh.setColorAt(i, color.setRGB(r/255, g/255, b/255, THREE.SRGBColorSpace));
      });
      this.reconstructionMesh = mesh;
      this.scene.add(mesh);
    }
    markLayer(this.host, layer);
    this.draw();
  }
  setMode(mode){
    if(mode!=='plan'&&mode!=='3d'||mode===this.mode)return;
    this.mode=mode;this.syncPatches();this.orient(this.controls.target.x,this.controls.target.z);
  }
  syncPatches() {
    if (!this.patches) return;
    this.patches.visible = this.cover && Boolean(this.evidence);
    for (const child of this.patches.children) child.visible = child.name === (this.mode === 'plan' ? 'plan' : 'surface');
  }
  setEvidence(snapshot) {
    // Ignore responses from an earlier floor request arriving after a switch.
    if (snapshot?.level != null && String(snapshot.level) !== this.level) return;
    this.evidence = readEvidence(snapshot,this.level);
    updateGrid(this.grid,this.evidence);
    removePatches(this.patches);this.patches=null;
    if (this.evidence?.walls.length) {
      const top = (this.level==='outside'?this.siteBounds.max.y:this.section.limit(this.level))+.055;
      const walls=this.evidence.walls.map(s=>onVisibleFace(s,this.data.levels[this.level].shell));
      this.patches=evidencePatches(this.scene,walls,top);
    }
    this.setCoverage(this.cover);
  }
  setCoverage(show){
    this.cover=Boolean(show);
    const enabled=this.cover && this.evidence!==null;
    this.grid.evidenceEnabled.value=Number(enabled && Boolean(this.grid.evidenceGrid.value));
    const outside=enabled && this.level==='outside';
    for(const [id,level] of this.section.floors){
      const active=enabled && this.level===id;
      const mat=level.floor.material;
      mat.color.set(active?'#eca898':'#efe7cf');mat.userData.covered.value=Number(active);
      level.partition.material[0].color.set(active?'#f9cfbe':'#fffae9');
      if(level.landmark) level.landmark.material.color.set(active?'#fac2af':'#ffffff');
    }
    for(const {material:m,userData:d} of this.ground){
      m.color.set(outside?'#eca898':d.surface==='paving'?'#e7e2ce':'#cbdcc0');
      m.userData.covered.value=Number(outside);
    }
    for(const obj of this.exterior) obj.material.color.set(outside?'#fac2af':'#ffffff');
    this.syncPatches();
    this.draw();
  }
  zoom(factor){this.camera.zoom=THREE.MathUtils.clamp(this.camera.zoom*factor,.10,18);this.camera.updateProjectionMatrix();this.draw();}
  focus(x,z,label){
    if(!Number.isFinite(x)||!Number.isFinite(z))return;
    this.focusLabel=label?{x,z,label}:null;this.camera.zoom=Math.max(this.camera.zoom,1.55);this.camera.updateProjectionMatrix();
    const delta=V(x-this.controls.target.x,0,z-this.controls.target.z);this.camera.position.add(delta);this.controls.target.add(delta);this.controls.update();this.draw();
  }
  setStep(step){this.step=step;this.canvas.style.cursor=step?'crosshair':'grab';}
  setSelection(camera,target){this.selection={camera,target};this.draw();}
  setRecommendation(rec){this.rec=rec;this.draw();}
  pick(evt){
    const r=this.canvas.getBoundingClientRect();
    this.ray.setFromCamera(new THREE.Vector2((evt.clientX-r.left)/r.width*2-1,1-(evt.clientY-r.top)/r.height*2),this.camera);
    if(this.section.frame) return;
    if(!this.step){
      if(this.rec) return;
      const outside=this.level==='outside';
      const hit=this.section.hits(this.ray,outside?this.outsideTargets:
        [...this.entities,...this.ground,...this.exterior.filter(o=>o!==this.main)])[0];
      if(outside && hit?.object===this.main && hit.point.y>.35){
        const {x,z}=hit.point;
        const id=[this.lastFloor,'4','3','2','1'].find(id=>this.data.levels[id].terrain.some(f=>inPolygon(f,x,z)));
        this.requestLevel(id||this.lastFloor);
      }else if(!outside && hit && hit.object!==this.main && hit.object.userData.level==='outside'){
        this.requestLevel('outside');
      }
      return;
    }
    const h=this.section.hits(this.ray,this.entities).filter(hit=>
      this.level==='outside'||hit.point.y>=this.base-.015);
    const p=h[0]?.point;
    let point;
    if(this.step==='camera'){
      // Do not place an outdoor camera on a pavement hidden behind a building.
      if(this.level==='outside' && h[0] && h[0].object.userData.kind!=='floor' && h[0].point.y>.8){
        document.dispatchEvent(new CustomEvent('campus-invalid',{detail:{step:this.step}}));return;
      }
      const floorHit=h.find(hit=>hit.object.userData.kind==='floor');
      if(floorHit){point=floorHit.point.clone();point.y+=1.6;}
      if(this.level==='outside'&&!point){
        const ground=this.ray.ray.intersectPlane(new THREE.Plane(V(0,1,0),-this.base),new THREE.Vector3());
        if(ground&&this.data.levels.outside.terrain.some(f=>f.kind!=='building'&&inPolygon(f,ground.x,ground.z))){point=ground;point.y+=1.6;}
      }
      if(point&&this.level==='outside'&&this.data.levels.outside.terrain.some(f=>f.kind==='building'&&inPolygon(f,point.x,point.z)))point=null;
    }else if(p)point=p;
    if(!point){document.dispatchEvent(new CustomEvent('campus-invalid',{detail:{step:this.step}}));return;}
    document.dispatchEvent(new CustomEvent('campus-pick',{detail:{x:+point.x.toFixed(2),y:+point.y.toFixed(2),z:+point.z.toFixed(2)}}));
  }
  project(x,y,z){const p=V(x,y,z).project(this.camera);return {x:(p.x+1)*this.w/2,y:(1-p.y)*this.h/2};}
  pill(point,text,large=false){
    const w=Math.min(208,text.length*(large?6.8:6.9)+(large?26:17));
    const g=sv('g',{transform:'translate('+point.x+' '+point.y+')'},this.notes);
    const h=large?27:22; const y=-h-9;
    sv('line',{x1:0,y1:-1,x2:0,y2:-11,stroke:'#67726b','stroke-width':.8},g);
    sv('circle',{cx:0,cy:0,r:2.1,fill:'#667169'},g);
    sv('rect',{x:-w/2,y:y+1,width:w,height:h,rx:h/2,fill:'#5d6053',opacity:.11},g);
    sv('rect',{x:-w/2,y,width:w,height:h,rx:h/2,fill:'#fffefa','fill-opacity':.97,stroke:'#b6b5a6','stroke-width':.8},g);
    const t=sv('text',{x:0,y:y+h*.67,'text-anchor':'middle',fill:'#384740','font-family':'Inter, Arial, sans-serif','font-weight':600,'font-size':large?12:11.4,'letter-spacing':'.15'},g);
    t.textContent=text.length>26?text.slice(0,25)+'…':text;
    return {left:point.x-w/2-2, right:point.x+w/2+2, top:point.y+y-2, bottom:point.y+2};
  }
  pin(point,kind){
    const camera=kind==='camera';
    const g=sv('g',{transform:'translate('+point.x+' '+point.y+')'},this.notes);
    if(camera){
      sv('ellipse',{rx:11,ry:4,cy:2,fill:'#29443b',opacity:.2},g);
      sv('path',{d:'M0,1 C-3,-4 -14,-13 -14,-23 A14,14 0 1,1 14,-23 C14,-13 4,-4 0,1Z',fill:'#175943',stroke:'#fffdf6','stroke-width':2.4},g);
      sv('path',{d:'M-6,-25h2l1.2,-2h5.6L4,-25h2v7H-6z M2.6,-21.5a2.6,2.6 0 1,1 -5.2,0a2.6,2.6 0 1,1 5.2,0',fill:'none',stroke:'white','stroke-width':1.4,'stroke-linejoin':'round'},g);
    }else {
      sv('circle',{r:7.5,fill:'#f6eee3',stroke:'#175943','stroke-width':2.1},g);
      sv('circle',{r:2.5,fill:'#175943'},g);
    }
  }
  draw(){
    if(this.suspend||this.paused||!this.w||!this.model)return;
    // Coverage, camera and the model API can all invalidate the same frame.
    // Upload the matrices once after those synchronous changes have settled.
    if(!this.repaint) this.repaint=requestAnimationFrame(()=>{
      this.repaint=0;
      if(this.suspend||this.paused||document.hidden)return;
      this.renderer.render(this.scene,this.camera);
      if(this.compact)this.annotations();
    });
    if(!this.compact){
      this.camera.updateMatrixWorld();
      this.annotations();
    }
  }
  annotations(){
    this.notes.replaceChildren();
    const moving=Boolean(this.section.frame);
    this.overlay.style.opacity=moving?'0':'1';
    if(moving)return;
    const selection=this.selection;const rec=this.rec;
    const camera=selection?.camera||(rec&&{x:rec.x,z:rec.z,y:rec.camera_y});const target=selection?.target||(!selection?.camera&&rec&&{x:rec.target_x,z:rec.target_z,y:rec.target_y});
    const point=p=>this.project(p.x,p.y??this.base+1,p.z);
    const a=camera&&point(camera),b=target&&point(target);
    const layer = this.data.levels[this.level];
    const outside = this.level === 'outside';
    const rooms = outside ? noRooms : layer.rooms;
    const mobile = this.w < 620;
    const visible = p => p.x>30 && p.x<this.w-38 && p.y>55 && p.y<this.h-(mobile?105:44);
    const obstacles = [];
    const rect=this.canvas.getBoundingClientRect();
    for(const item of document.querySelectorAll('.floor-control,.switch-view,.map-tools,.coverage-tools,.map-bottom>button')){
      const r=item.getBoundingClientRect();
      if(r.width) obstacles.push({left:r.left-rect.left-2,top:r.top-rect.top-2,right:r.right-rect.left+2,bottom:r.bottom-rect.top+2});
    }
    for (const pin of [a,b]) {
      if (pin) obstacles.push({left:pin.x-16, right:pin.x+16, top:pin.y-42, bottom:pin.y+7});
    }
    const addPill = (p, label, large=false) => {
      const box = this.pill(p,label,large);
      obstacles.push(box);
    };
    const focus = this.focusLabel;
    if (focus) {
      const point = this.project(focus.x,this.base+.55,focus.z);
      const isRoom = rooms.some(([x,z,number]) => x===focus.x && z===focus.z && String(number)===focus.label);
      if (!isRoom && visible(point)) addPill(point,focus.label,true);
    } else {
      const landmarks = (layer.landmarks||[]).map(([x,z,label])=>({p:this.project(x,this.base+.55,z),label}));
      const nearest = landmarks.filter(({p})=>visible(p) && p.x>92 && p.x<this.w-92 &&
        [a,b].every(pin=>!pin || Math.hypot(pin.x-p.x,pin.y-p.y)>90))
        .sort((first,second)=>Math.hypot(first.p.x-this.w/2,first.p.y-this.h/2)-Math.hypot(second.p.x-this.w/2,second.p.y-this.h/2))[0];
      if (nearest) addPill(nearest.p,nearest.label,true);
    }
    if (outside) {
      for (const [x,z,label] of layer.rooms) {
        const p = this.project(x,this.base+8,z);
        if (visible(p) && label!==focus?.label && obstacles.every(box=>
          p.x<box.left-60 || p.x>box.right+60 || p.y<box.top-15 || p.y>box.bottom+32)) addPill(p,label);
      }
    }
    const pixelsPerMetre = this.h * this.camera.zoom / (this.camera.top - this.camera.bottom);
    this.drawRoomNumbers(rooms,(x,z)=>this.project(x,this.base+.55,z),this.w,this.h,focus,obstacles,pixelsPerMetre);
    if(a&&b)sv('path',{d:'M'+a.x+' '+a.y+'L'+b.x+' '+b.y,stroke:'#1d6c53','stroke-width':2,'stroke-dasharray':'4 5','stroke-linecap':'round'},this.notes);
    if(b)this.pin(b,'target');if(a)this.pin(a,'camera');
  }
}
// On a phone the SVG plan owns no GL context. Release the 3D map before a
// second renderer is created. Carry only the public camera and the current
// annotation state across a swap; never send that state to the viewer.
function mount(host,data){
  const compact=compactDevice();
  let view,blocked=false,resume3d=false;
  const keep=new Map();
  function make(want3d){
    const old=view, initial=old?{
      level:old.level,lastFloor:old.lastFloor,pose:old.detailPlan().pose,focus:old.focusLabel
    }:{};
    old?.dispose();
    view=null;
    host.replaceChildren();
    delete host.dataset.transition;
    markLayer(host,null);
    if(want3d && !blocked){
      const canvas=document.createElement('canvas');
      let gl;
      try{
        gl=canvas.getContext('webgl2',{alpha:true,antialias:!compact,powerPreference:'low-power'});
        if(!gl)throw Error('WebGL 2');
        view=new Atlas(host,data,canvas,gl,compact,initial);
        canvas.addEventListener('webglcontextlost',event=>{
          if(view?.canvas!==canvas)return;
          event.preventDefault();
          blocked=true;
          make(false);
        },{once:true});
      }catch{
        blocked=true;
        gl?.getExtension('WEBGL_lose_context')?.loseContext();
      }
    }
    if(!view)view=makePlanFallback(host,data,initial);
    const current=view;
    current.compact=compact;
    current.fallback=blocked;
    current.supports3D=!blocked;
    host.dataset.renderer=current.canvas?'3d':'plan';
    for(const name of ['setSelection','setStep','setRecommendation','setCoverage','setEvidence','setReconstruction']){
      const original=current[name].bind(current);
      current[name]=(...args)=>{
        keep.set(name,args);
        return original(...args);
      };
      if(keep.has(name))original(...keep.get(name));
    }
    const change=current.setLevel.bind(current);
    current.setLevel=id=>{
      if(id!==current.level&&isLevel(id)){
        for(const name of ['setSelection','setRecommendation','setEvidence','setReconstruction'])keep.delete(name);
      }
      change(id);
    };
    const mode=current.setMode.bind(current);
    current.setMode=value=>{
      if(value===current.mode)return;
      if(value==='3d' && !current.canvas && !blocked)make(true);
      else if(value==='plan' && compact && current.canvas)make(false);
      else mode(value);
    };
    current.pauseForScene=()=>{
      if(compact && current.canvas){
        resume3d=true;
        make(false);
      }else if(current.canvas)current.paused=true;
    };
    current.resumeFromScene=(allow3d=true)=>{
      if(resume3d){
        resume3d=false;
        if(allow3d && !blocked && !document.hidden)make(true);
      }else if(current.canvas){
        current.paused=false;
        current.draw();
      }
    };
    window.campusMap=current;
    if(old)document.dispatchEvent(new CustomEvent('campus-mode',{detail:current.mode}));
    if(blocked)document.dispatchEvent(new CustomEvent('campus-fallback'));
  }
  make(!compact);
}

async function init(){
  const host=document.getElementById('map-canvas-container');if(!host)return;
  // Uint8Array.from(string, callback) allocates an intermediate array of
  // characters on several Android WebViews. Keep the decode linear instead.
  const raw=atob(payload), zipped=new Uint8Array(raw.length);
  for(let i=0;i<raw.length;i++)zipped[i]=raw.charCodeAt(i);
  const data=typeof DecompressionStream==='function'
    ? await new Response(new Blob([zipped]).stream().pipeThrough(new DecompressionStream('gzip'))).json()
    : JSON.parse(new TextDecoder().decode(gunzipSync(zipped)));
  // Lists of integer coordinates otherwise become arrays of boxed Numbers
  // on structured clone into the sandbox. Keep indices at the required width.
  for(const entry of Object.values(data.levels)){
    for(const g of entry.groups){
      g.p=new Int32Array(g.p);
      g.i=g.p.length/3<=65535?new Uint16Array(g.i):new Uint32Array(g.i);
      if(g.c)g.c=new Uint16Array(g.c);
    }
  }
  mount(host,data);
  document.dispatchEvent(new CustomEvent('campus-ready'));
}
function boot(){init().catch(()=>document.dispatchEvent(new CustomEvent('campus-map-error')));}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',boot,{once:true});else boot();
