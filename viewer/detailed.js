import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
import {GLTFLoader} from 'three/addons/loaders/GLTFLoader.js';
import {mergeGeometries} from 'three/addons/utils/BufferGeometryUtils.js';
import {BuildingSection, isLevel, transitionTime, paint, solid} from './section.js';
import {compactDevice, pixelRatio, releaseRenderer} from './device.js';
import {compactModel} from './mobile-glb.js';
import {makePlanFallback} from './plan-fallback.js';
import {finish, lightScene} from './finishes.js';
import {createRoomNumbers} from './room-numbers.js';
import {indoorLighting, lookAround, doorwayPath} from './interior.js';
import {inspectSketches, sketches} from './sketches.js';
import {inspectPortal, linkPortal, walkView} from './portal.js';

const $ = id => document.getElementById(id);
const canvas = document.querySelector('canvas'), message=$('status'), menu=$('views-choice');
const buttons = [...document.querySelectorAll('[data-section]')];
const v = (x,y,z)=>new THREE.Vector3(x,y,z);
const lerp=THREE.MathUtils.lerp;
const ease=t=>t*t*(3-2*t);
function binary(id){
  const raw=atob($(id).textContent),bytes=new Uint8Array(raw.length);
  for(let i=0;i<raw.length;i++)bytes[i]=raw.charCodeAt(i);
  return bytes;
}
const notify=data=>{if(window.parent!==window)parent.postMessage(data,'*');};

async function incoming() {
  if($('local-model')){
    const stream = new Blob([binary('local-plan')]).stream().pipeThrough(new DecompressionStream('gzip'));
    return {campusModel:binary('local-model').buffer, campusPlan:await new Response(stream).json(), campusLevel:'4',campusFocus:'photos'};
  }
  return new Promise(resolve=>{
    function receive(event){
      if(event.source!==parent || !(event.data?.campusModel instanceof ArrayBuffer || event.data?.basic===true)) return;
      window.removeEventListener('message',receive);
      resolve(event.data);
    }
    window.addEventListener('message',receive);
  });
}

function prepare(root,section,compact) {
  const buffers=new Map(), singles=[], materials=new Map();
  const context=new Set(['Library','Library_DNA','Tower','Landscape','Plaza']);
  const hitTargets=[];
  root.updateMatrixWorld(true);
  for(const category of root.children) {
    const main=!context.has(category.name);
    category.traverse(mesh=>{
      if(!mesh.isMesh) return;
      if(compact){
        if(main)section.clip(mesh);
        hitTargets.push(mesh);
        return;
      }
      const keyFor=m=>m.uuid+':'+main+':'+(mesh.userData.draftKey||'');
      function choose(m) {
        const key=keyFor(m);
        if(!materials.has(key)) {
          const material=m.clone();
          if(material.transmission>0) material.transmission=0;
          if(mesh.userData.draftKey && material.name==='int_light') {
            material.emissive.set(0xfffbe0);material.emissiveIntensity=1.2;
          }
          if(mesh.userData.draftKey && material.name==='int_window') {
            material.emissive.set(0xc5e3fc);material.emissiveIntensity=.45;
          }
          if(material.name==='calcite')finish(material,'wall');
          if(material.name==='smooth_stone')finish(material,'slab');
          materials.set(key,material);
        }
        return materials.get(key);
      }
      mesh.material=Array.isArray(mesh.material)?mesh.material.map(choose):choose(mesh.material);
      if(main) section.clip(mesh);
      if(mesh.userData.movable || Array.isArray(mesh.material) || mesh.isSkinnedMesh || mesh.isInstancedMesh ||
         mesh.matrixWorld.determinant()<=0) {
        singles.push(mesh);return;
      }
      const g=mesh.geometry;
      const key=mesh.material.uuid+':'+Object.keys(g.attributes).sort().join(',')+':'+Boolean(g.index);
      if(!buffers.has(key))buffers.set(key,[]);
      buffers.get(key).push(mesh);
    });
  }
  // Batch by material AND section membership. A concrete wall of the library
  // must not be clipped merely because the same material is used in the lab.
  for(const group of buffers.values()) {
    if(group.length<3){singles.push(...group);continue;}
    const source=group[0];
    const pieces=group.map(o=>o.geometry.clone().applyMatrix4(o.matrixWorld));
    const g=mergeGeometries(pieces,false);
    pieces.forEach(o=>o.dispose());
    if(!g){singles.push(...group);continue;}
    group.forEach(o=>o.removeFromParent());
    const batch=new THREE.Mesh(g,source.material);
    batch.name=source.name;
    batch.userData.draftKey=source.userData.draftKey;
    batch.userData.sectioned=source.userData.sectioned;
    root.add(batch);
    singles.push(batch);
  }
  for(const m of singles) {
    m.castShadow=!m.material.transparent && !m.userData.movable;
    m.receiveShadow=!m.material.transparent && !m.material.map;
    hitTargets.push(m);
  }
  return hitTargets;
}

function publicBuilding(data){
  const root=new THREE.Group();
  for(const src of data.levels.outside.groups){
    const material=solid('#ffffff');material.vertexColors=true;
    const part=new THREE.Mesh(paint(src,data),material);
    part.name=src.kind==='architecture'?'Teaching':'Landscape';
    root.add(part);
  }
  return root;
}

function focusedRoom(data,id){
  const index=data.pose?.roomIndex;
  const room=Number.isInteger(index) && data.levels[id]?.rooms?.[index];
  return room?{x:room[0],z:room[1],label:String(room[2])}:null;
}

function showPlan(data,id){
  const host=$('light-plan');
  host.hidden=false;
  canvas.hidden=true;
  $('labels').style.display='none';
  document.querySelector('.views').hidden=true;
  document.querySelector('header').hidden=false;
  const plan=makePlanFallback(host,data,{level:id,lastFloor:id==='outside'?'4':id,pose:data.pose,focus:focusedRoom(data,id)});
  plan.setCoverage(false);
  function choose(level){
    if(!isLevel(level))return;
    plan.setLevel(level);
    for(const b of buttons)b.setAttribute('aria-pressed',String(b.dataset.section===level));
  }
  choose(id);
  for(const button of buttons)button.addEventListener('click',()=>choose(button.dataset.section));
  document.addEventListener('campus-level',e=>choose(e.detail));
  message.hidden=true;
  notify('campus-scene-rendered');
}

let dispose=()=>{};
let failed=false;
function fail(reason){
  if(failed)return;
  failed=true;
  dispose();
  message.textContent=reason==='webgl'||reason==='lost'?'Для этой модели нужен WebGL 2.':'Не удалось прочитать модель.';
  message.hidden=false;
  notify({type:'campus-scene-error',reason});
}
window.addEventListener('pagehide',()=>{failed=true;dispose();},{once:true});
canvas.addEventListener('webglcontextlost',event=>{event.preventDefault();fail('lost');});

async function start() {
  const payload=await incoming();
  const {campusPlan:data,campusLevel,campusFocus,basic=false,planOnly=false} = payload;
  if(!data?.levels || !isLevel(campusLevel))throw Error('Missing floor registration');
  if(planOnly && basic)return showPlan(data,campusLevel);
  const compact=!!payload.compact || compactDevice() || basic;
  let renderer;
  try{
    renderer=new THREE.WebGLRenderer({canvas,antialias:!compact,powerPreference:compact?'low-power':'high-performance'});
  }catch{return fail('webgl');}
  const scene=new THREE.Scene();
  dispose=()=>releaseRenderer(renderer,scene);
  const model=basic?publicBuilding(data):compact?
    await compactModel(payload.campusModel,renderer.capabilities.maxTextureSize):
    (await new GLTFLoader().parseAsync(payload.campusModel,'')).scene;
  payload.campusModel=null;
  if(failed)return;
  model.updateMatrixWorld(true);
  const nativeWalls = !!model.getObjectByName('partitions');
  const portal=inspectPortal(model);
  if(basic){
    // The map includes the gallery but not the surveyed entrances. At the
    // detailed camera positions a tree crown and a plain wall fill the view.
    menu.querySelector('[value="entry"]').textContent='Главный корпус';
    menu.querySelector('[value="court"]').textContent='Внутренний двор';
  }

  renderer.outputColorSpace=THREE.SRGBColorSpace;
  renderer.toneMapping=THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure=1.07;
  scene.background=new THREE.Color(0xe8eee6);
  const building = new THREE.Group();
  scene.add(building);
  building.add(model);
  const section=new BuildingSection(renderer,building,data,{nativeWalls,landmark:basic,shadows:!compact});
  for(const layer of section.floors.values()){
    finish(layer.floor.material,'floor');
    finish(layer.partition.material[0],'wall');
  }
  const studies=inspectSketches(model,data);
  const lighting=indoorLighting(scene,model,studies,compact);
  const targets=prepare(model,section,compact);
  linkPortal(portal,section);
  lightScene(scene,renderer,compact);
  canvas.dataset.quality=compact?'compact':'full';
  canvas.dataset.source=basic?'plan':'scene';
  const camera=new THREE.PerspectiveCamera(49,1,.04,2200);
  const orbit=new OrbitControls(camera,canvas);
  orbit.maxPolarAngle=Math.PI*.495;
  orbit.minPolarAngle=.045;
  orbit.minDistance=.28;
  orbit.maxDistance=1250;
  orbit.screenSpacePanning=false;
  orbit.zoomToCursor=true;
  const labels=$('labels');
  const numbers=createRoomNumbers(labels);
  const focus=focusedRoom(data,campusLevel);
  const frustum=new THREE.Frustum(),projection=new THREE.Matrix4();
  let current=campusLevel, last=current==='outside'?'4':current;
  let atDoor=false, inside=false, overhead=true, motion=0, frame=0, width=0, height=0;
  let skip=false,repaint=0,painted=false;
  const drafts=sketches(studies,data,targets,{
    visit:showDraft, overview:a=>changeSection(a.level,true), focus:focusRoom,
    redraw:()=>{renderer.shadowMap.needsUpdate=true;render();}
  });

  function resize(){
    const w=Math.max(1,canvas.clientWidth),h=Math.max(1,canvas.clientHeight);
    if(width===w && height===h)return;
    width=w;height=h;
    renderer.setDrawingBufferSize(width,height,pixelRatio(width,height,compact,1.65));
    camera.aspect=width/height;
    camera.updateProjectionMatrix();
    labels.setAttribute('viewBox','0 0 '+width+' '+height);
    render();
  }
  function render(){
    if(skip||!width||failed||document.hidden||repaint)return;
    repaint=requestAnimationFrame(()=>{
      repaint=0;
      if(failed||document.hidden)return;
      try{
        draw();
        if(!painted){
          painted=true;
          message.hidden=true;
          requestAnimationFrame(()=>{if(!failed)notify('campus-scene-rendered');});
        }
      }catch{fail('webgl');}
    });
  }
  function draw(){
    // Eye-level near plane for the doorway, greater depth precision at
    // campus scale to keep a 2 cm paving joint visible without Z fighting.
    const near=THREE.MathUtils.clamp((camera.position.y-32)*.035,.04,4);
    const far=compact && drafts.active && !motion?80:2200;
    if(camera.near!==near||camera.far!==far){camera.near=near;camera.far=far;camera.updateProjectionMatrix();}
    camera.updateMatrixWorld();
    if(compact && !basic){
      frustum.setFromProjectionMatrix(projection.multiplyMatrices(camera.projectionMatrix,camera.matrixWorldInverse));
      for(const mesh of targets){
        const info=mesh.userData;
        if(info.draftKey)continue; // User controls their visibility.
        const clipped=info.sectioned && info.minY>section.height+Math.abs(section.slope)*40+.02;
        const behindSlab=(overhead || drafts.active) && !section.frame && !motion && info.floor &&
          mesh.parent?.name==='partitions' && info.floor!==current;
        const ball=mesh.geometry.boundingSphere;
        const distant=info.range && ball && camera.position.distanceTo(ball.center)>info.range+ball.radius;
        // Compact batches are in absolute metres. A sphere around a wing
        // many times longer than it is wide still intersects a room view.
        // The moving door is local to its hinge, so leave it to Three.
        const box=mesh.geometry.boundingBox;
        const offscreen=!info.movable && box && !frustum.intersectsBox(box);
        mesh.visible=!(clipped||behindSlab||distant||offscreen);
      }
    }
    renderer.render(scene,camera);
    const layer=section.floors.get(current);
    const show=overhead && layer && !motion && !section.frame && orbit.getPolarAngle()<1.25;
    labels.style.opacity=show?'1':'0';
    canvas.dataset.level=current;
    canvas.dataset.cut=String(+section.height.toFixed(3));
    canvas.dataset.moving=(motion||section.frame)?'1':'0';
    if(!show){$('draft-pin').hidden=true;return;}
    const project=(x,z)=>{
      const p=v(x,layer.y+.55,z).project(camera);
      return p.z>=1||p.z< -1?{x:-1,y:-1}:{x:(p.x+1)*width/2,y:(1-p.y)*height/2};
    };
    drafts.position(current,project,show,width,height);
    const pixels=height / (2*orbit.getDistance()*Math.tan(camera.fov*Math.PI/360));
    const avoid=[...document.querySelectorAll('nav,.views,#draft-controls button:not([hidden]),#draft-panel:not([hidden]),#draft-pin:not([hidden])')].map(e=>e.getBoundingClientRect());
    numbers(data.levels[current].rooms,project,width,height,current===campusLevel?focus:null,avoid,pixels);
  }
  function changePose({eye,target,fov}) {
    skip=true;
    camera.position.copy(eye);
    orbit.target.copy(target);
    camera.fov=fov;
    camera.updateProjectionMatrix();
    orbit.update();
    skip=false;
  }
  function currentPose() {
    return {eye:camera.position.clone(),target:orbit.target.clone(),fov:camera.fov};
  }
  function overview(id) {
    const y=section.floors.get(id)?.y??9;
    const centre=v(width<550?113:155,y,37);
    const distance=Math.min(420,Math.max(225,446/camera.aspect));
    const viewDir=v(-.29,.94,.62).normalize();
    return {eye:centre.clone().addScaledVector(viewDir,distance),target:centre,fov:49};
  }
  function fromMap(id) {
    const p=data.pose;
    if(!p||!Array.isArray(p.target)||!Array.isArray(p.direction)) return overview(id);
    const fov=42;
    const distance=THREE.MathUtils.clamp(p.span/(2*Math.tan(fov*Math.PI/360)),6,900);
    const target=v().fromArray(p.target),offset=v().fromArray(p.direction).normalize();
    return {target,eye:target.clone().addScaledVector(offset,distance),fov};
  }
  function sync(id){
    orbit.maxPolarAngle=Math.PI*(overhead?.495:.85);
    current=id;
    if(id!=='outside') last=id;
    for(const b of buttons)b.setAttribute('aria-pressed',String(b.dataset.section===id));
    drafts.update(drafts.byId(menu.value));
    orbit.enabled=!drafts.active;
    lighting(drafts.active);
    renderer.shadowMap.needsUpdate=true;
    $('walk').hidden=!portal || !!drafts.active || drafts.editing;
    canvas.dataset.study=drafts.active?.type || '';
    $('walk').querySelector('span').textContent=inside?'Выйти во двор':'Войти со двора';
    $('walk').querySelector('svg').style.transform=inside?'scaleX(-1)':'';
    canvas.dataset.inside=String(inside);
    canvas.dataset.ready=String(menu.selectedIndex);
  }
  function stop(){
    if(!drafts.active && menu.value!=='mural' && section.height<26 && !section.frame && !overhead) section.apply(26);
    ++frame;
    cancelAnimationFrame(motion);
    motion=0;
  }
  // Preset changes interpolate direction on the unit sphere: the camera never
  // passes through its own pivot when looking from opposite sides.
  function fly(destination,duration=720,done=()=>{},arrival=''){
    stop();
    const ticket=frame;
    const from=currentPose(), startCut=section.height;
    const inCourt=p=>p.x>104 && p.x<139 && p.z>15 && p.z<65 && p.y<21;
    const direct=arrival==='court' && inCourt(from.eye);
    const descend=arrival && !direct;
    const gate=arrival==='court'?v(126,33,41):arrival==='entry'?v(183,33,-29):
      v(destination.eye.x,33,destination.eye.z);
    const low=from.eye.y<27;
    if(descend)duration=Math.max(duration,low?1980:1450);
    const smooth=THREE.MathUtils.smoothstep;
    const dir=from.eye.clone().sub(from.target);
    const to=destination.eye.clone().sub(destination.target);
    const a=dir.length(), b=to.length();
    const rot=new THREE.Quaternion().setFromUnitVectors(dir.normalize(),to.normalize());
    const progress=transitionTime(duration,compact?6:arrival==='draft'?20:descend?10:6);
    const animate=now=>{
      if(ticket!==frame) return;
      const t=progress(now);
      const k=ease(t);
      const target=from.target.clone().lerp(destination.target,k);
      const offset=dir.clone().applyQuaternion(new THREE.Quaternion().slerp(rot,k));
      const eye=target.clone().addScaledVector(offset,lerp(a,b,k));
      if(direct){
        eye.copy(from.eye).lerp(destination.eye,k);
      }else if(descend){
        // Move horizontally above the roofline first. A straight interpolation
        // from the overview would pass through the opposite wing of the court.
        const align=smooth(t,low?.18:0,arrival==='draft'?.60:.74);
        const drop=arrival==='draft'?smooth(t,.44,.86):smooth(t,.54,1);
        eye.copy(from.eye).lerp(gate,align);
        eye.y=lerp(from.eye.y,gate.y,smooth(t,0,low?.25:arrival==='draft'?.56:.69));
        eye.addScaledVector(destination.eye.clone().sub(gate),drop);
        target.copy(from.target).lerp(destination.target,smooth(t,low?.15:0,arrival==='draft'?.61:.72));
        if(arrival==='draft'){
          // Keep the plan open until the eye is below the study ceiling.
          const lowCut=section.limit(current);
          const opening=lerp(startCut,lowCut,smooth(t,0,.30));
          const walls=lerp(opening,lowCut+2.42,smooth(t,.757,.945));
          const cut=lerp(walls,26,smooth(t,.937,1));
          if(section.height!==cut)section.apply(cut);
        }
        if(arrival==='mural' && t>.7){
          // Open the double-height gallery until the eye is below the ceiling.
          const ceiling=Math.max(11.9,eye.y-.5);
          section.apply(Math.min(26,lerp(ceiling,26,smooth(t,.87,1))));
        }
      }
      motion=t===1?0:requestAnimationFrame(animate);
      changePose({eye,target,fov:lerp(from.fov,destination.fov,k)});
      render();
      if(t===1)done();
    };
    animate();
  }
  function changeSection(id,reset=false){
    if(!isLevel(id))return;
    const elevated=!overhead || orbit.getPolarAngle()>1.27 || orbit.getDistance()<6;
    if(current===id && !elevated && !reset && !drafts.editing) return;
    drafts.reset();
    stop();
    if(portal)portal.leaf.rotation.y=0;
    inside=false;atDoor=false;overhead=true;
    menu.value='overview';
    const oldY=orbit.target.y, newY=section.floors.get(id)?.y??oldY;
    sync(id);
    const reframe=elevated||reset;
    if(reframe){
      const dest=overview(id);
      if(!reset&&elevated){
        const x=THREE.MathUtils.clamp(orbit.target.x,15,316);
        const z=THREE.MathUtils.clamp(orbit.target.z,12,66);
        dest.eye.sub(dest.target).normalize().multiplyScalar(width<600?76:58);
        dest.target.set(x,newY,z);
        dest.eye.add(dest.target);
      }
      fly(dest);
    }
    section.move(id,(t)=>{
      if(!reframe){
        const y=lerp(oldY,newY,t);
        camera.position.y+=y-orbit.target.y;
        orbit.target.y=y;
      }
      render();
    });
  }
  function preset(name) {
    if(name==='overview') {changeSection(current,true);return;}
    const sketch=drafts.byId(name);
    if(sketch){drafts.choose(sketch);return;}
    drafts.reset();
    inside=false;atDoor=false;overhead=false;
    if(portal)portal.leaf.rotation.y=0;
    const views={
      entry:basic?{eye:v(122,50,-83),target:v(166,8,9),fov:49}:
        {eye:v(186,4.3,-27.5),target:v(189.5,3.25,-.2),fov:51},
      court:basic?{eye:v(168,94,112),target:v(114,10,26),fov:53}:
        {eye:v(125.6,4.5,58.5),target:v(101.5,5.9,40),fov:53},
      mural:{eye:v(101.6,9.25,4.3),target:v(119.5,10.1,9.9),fov:62}
    };
    const target=views[name];
    if(!target)return;
    target.fov*=camera.aspect<.8?1.19:1;
    sync(name==='mural'?'2':'outside');
    section.move('outside',render);
    fly(target,850,()=>{},basic && name!=='mural'?'':name);
  }
  // The door is a shared point in world coordinates, not a second model.
  // Align with the jamb before crossing, then look back into the new space.
  function throughDoor(destination,opening){
    stop();
    const ticket=frame, start=currentPose(), progress=transitionTime(1850,15);
    const sample=doorwayPath(start,destination,opening);
    const step=now=>{
      if(frame!==ticket)return;
      const t=progress(now);
      motion=t===1?0:requestAnimationFrame(step);
      changePose(sample(t));
      render();
    };
    step();
  }
  function showDraft(a){
    const from=drafts.active;
    const cross=from && drafts.mate(from)===a && !motion &&
      camera.position.distanceTo(v().fromArray(from.eye))<.32;
    stop();
    drafts.reset();
    inside=false;atDoor=false;overhead=false;
    if(portal)portal.leaf.rotation.y=0;
    menu.value=a.id;
    sync(a.level);
    cancelAnimationFrame(section.frame);section.frame=0;
    const pose={eye:v().fromArray(a.eye),target:v().fromArray(a.target),fov:camera.aspect<.82?83:66};
    if(cross){throughDoor(pose,a.portal);return;}
    if(from===a && camera.position.distanceTo(pose.eye)<.35){
      section.apply(26);fly(pose,390);return;
    }
    fly(pose,1400,()=>{},'draft');
  }
  function focusRoom(a){
    stop();
    inside=false;atDoor=false;overhead=true;
    menu.value='overview';
    const target=v(a.focus[0],section.floors.get(a.level).y,a.focus[1]);
    sync(a.level);
    const eye=target.clone().addScaledVector(v(-.14,.91,.47).normalize(),width<550?29:19);
    fly({eye,target,fov:49});
    section.move(a.level,render);
  }
  function walk(){
    if(!portal)return;
    const outward=inside;
    overhead=false;
    menu.value='court';
    section.move('outside',render);
    const travel=()=>{
      stop();
      const ticket=frame;
      const progress=transitionTime(3950,20);
      const tick=now=>{
        if(ticket!==frame)return;
        const t=progress(now);
        const q=outward?1-ease(t):ease(t);
        const pose=walkView(portal,q);
        // Turn towards the length of the corridor only once clear of the
        // door. At the end of the return trip, look back at the entrance.
        const yaw=outward?2.89*THREE.MathUtils.smoothstep(t,.68,1):
          Math.PI-1.99*THREE.MathUtils.smoothstep(t,.67,1);
        pose.target=pose.eye.clone().add(v(6*Math.cos(yaw),outward?.30:.02,6*Math.sin(yaw)));
        const within=pose.eye.x<portal.face;
        if(within!==inside){inside=within;sync(inside?'1':'outside');}
        motion=t===1?0:requestAnimationFrame(tick);
        atDoor=t===1;
        changePose(pose);
        render();
      };
      tick();
    };
    const approach=walkView(portal,outward?1:0);
    if(outward){approach.target.x=approach.eye.x+6;approach.target.y=approach.eye.y+.30;}
    // Keep an eye-level turn inside the room rather than orbiting through a wall.
    if(outward||atDoor) {
      const first=currentPose(), progress=transitionTime(720);
      stop();
      const ticket=frame;
      const turn=now=>{
        if(ticket!==frame)return;
        const t=progress(now);
        const k=ease(t);
        const eye=first.eye.clone().lerp(approach.eye,k);
        const dir=first.target.clone().sub(first.eye).normalize();
        const desired=approach.target.clone().sub(approach.eye).normalize();
        const turnAngle=Math.atan2(dir.x*desired.z-dir.z*desired.x,dir.x*desired.x+dir.z*desired.z);
        dir.applyAxisAngle(v(0,1,0),-turnAngle*k);
        dir.y=lerp(dir.y,desired.y,k);
        changePose({eye,target:eye.clone().addScaledVector(dir,6),fov:lerp(first.fov,approach.fov,k)});
        motion=t===1?0:requestAnimationFrame(turn);
        render();
        if(t===1)travel();
      };
      turn();
    }else fly(approach,1100,travel,'court');
  }

  lookAround(canvas,{enabled:()=>!!drafts.active&&!motion,pose:currentPose,apply:changePose,render});
  resize();
  section.apply(section.limit(current));
  changePose(fromMap(current));
  sync(current);
  if(campusFocus==='photos' && studies.length) {
    const a=studies[0];
    overhead=false;menu.value=a.id;sync(a.level);
    section.apply(26);
    changePose({eye:v().fromArray(a.eye),target:v().fromArray(a.target),fov:camera.aspect<.82?83:66});
  }
  document.querySelector('header').hidden=false;
  orbit.addEventListener('change',render);
  orbit.addEventListener('start',()=>{if(motion){stop();render();}});
  for(const button of buttons)button.addEventListener('click',()=>changeSection(button.dataset.section));
  $('walk').addEventListener('click',walk);
  menu.addEventListener('change',()=>preset(menu.value));
  $('reset').addEventListener('click',()=>preset(menu.value));
  const ray=new THREE.Raycaster();
  let press=null;
  canvas.addEventListener('pointerdown',e=>press=e.isPrimary&&e.button===0?[e.clientX,e.clientY]:null);
  canvas.addEventListener('pointercancel',()=>press=null);
  canvas.addEventListener('pointerup',e=>{
    const down=press;press=null;
    if(!down||!overhead||motion||section.frame||Math.hypot(e.clientX-down[0],e.clientY-down[1])>5)return;
    const rect=canvas.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2((e.clientX-rect.left)/rect.width*2-1,1-(e.clientY-rect.top)/rect.height*2),camera);
    const layer=section.floors.get(current);
    const hit=section.hits(ray,layer?targets.concat(layer.targets):targets)[0];
    const a=drafts.byId(hit?.object.userData.draftKey);
    if(a && current===a.level){drafts.choose(a);return;}
    if(!layer&&hit?.object.userData.sectioned&&hit.point.y>.35)changeSection(last);
    else if(layer&&(!hit||!hit.object.userData.sectioned))changeSection('outside');
  });
  const observer=new ResizeObserver(resize);
  observer.observe(canvas);
  document.addEventListener('visibilitychange',render);
  dispose=()=>{
    cancelAnimationFrame(repaint);
    cancelAnimationFrame(motion);
    cancelAnimationFrame(section.frame);
    observer.disconnect();
    orbit.dispose();
    releaseRenderer(renderer,scene);
  };
  render();
}

start().catch(e=>fail(e?.reason||'data'));
