import * as THREE from 'three';

// At eye level, look around from a fixed point. Orbiting a distant board
// instead can take the eye through the exterior wall on the first drag.
export function lookAround(canvas,{enabled,pose,apply,render}){
  const fingers=new Map(), spherical=new THREE.Spherical(), clamp=THREE.MathUtils.clamp;
  const distance=()=>{
    const [a,b]=[...fingers.values()];
    return Math.max(12,Math.hypot(a.x-b.x,a.y-b.y));
  };
  function look(dx,dy,zoom=1){
    const p=pose(), d=p.target.clone().sub(p.eye);
    spherical.setFromVector3(d);
    spherical.theta+=dx;
    spherical.phi=clamp(spherical.phi-dy,.54,Math.PI-.54);
    p.target.copy(p.eye).add(d.setFromSpherical(spherical));
    p.fov=clamp(p.fov*zoom,36,90);
    apply(p);render();
  }
  canvas.addEventListener('pointerdown',e=>{
    if(!enabled() || e.button!==0)return;
    canvas.setPointerCapture(e.pointerId);
    fingers.set(e.pointerId,{x:e.clientX,y:e.clientY});
  });
  const release=e=>fingers.delete(e.pointerId);
  for(const name of ['pointerup','pointercancel','lostpointercapture'])canvas.addEventListener(name,release);
  canvas.addEventListener('pointermove',e=>{
    const f=fingers.get(e.pointerId);
    if(!f || !enabled())return;
    const dx=e.clientX-f.x,dy=e.clientY-f.y;
    const pinching=fingers.size===2, before=pinching?distance():0;
    f.x=e.clientX;f.y=e.clientY;
    if(pinching)look(0,0,before/distance());
    else if(fingers.size===1){
      const speed=pose().fov*Math.PI/(180*canvas.clientHeight);
      look(dx*speed,dy*speed);
    }
  });
  canvas.addEventListener('wheel',e=>{
    if(!enabled())return;
    e.preventDefault();
    look(0,0,Math.exp(clamp(e.deltaY,-160,160)*.001));
  },{passive:false});
  canvas.addEventListener('keydown',e=>{
    if(!enabled())return;
    const rotate={ArrowLeft:[.11,0],ArrowRight:[-.11,0],ArrowDown:[0,-.08],ArrowUp:[0,.08],
                  '+':[0,0,.91],'-':[0,0,1.1]}[e.key];
    if(rotate){look(...rotate);e.preventDefault();}
  });
}

// A single, local soft light, aimed from the glazing towards the desks.
// It exists only for inspection and contributes no camera or survey data.
export function indoorLighting(scene,model,areas,compact=false){
  const boxes=new Map();
  for(const area of areas){
    const box=new THREE.Box3();
    model.traverse(o=>{
      if(!o.isMesh || o.userData.draftKey!==area.id || o.material.name!=='int_window')return;
      box.expandByObject(o);
    });
    if(!box.isEmpty())boxes.set(area.id,box);
  }
  if(!boxes.size)return ()=>{};
  const light=new THREE.SpotLight(0xfff6e8,16,8,1.28,.56,1.9);
  light.castShadow=!compact;
  const side=innerWidth<600?512:1024;
  light.shadow.mapSize.set(side,side);
  light.shadow.bias=-.0002;
  light.shadow.normalBias=.012;
  light.shadow.camera.near=.04;
  light.shadow.camera.far=9;
  light.visible=false;
  scene.add(light,light.target);
  return area=>{
    const box=boxes.get(area?.id);
    light.visible=!!box;
    if(box){
      light.target.position.set(area.focus[0],area.eye[1]-.85,area.focus[1]);
      box.getCenter(light.position);
      light.position.y=box.max.y-.15;
      const n=light.target.position.clone().sub(light.position).setY(0).normalize();
      light.position.addScaledVector(n,.34);
    }
  };
}

// Keep every control point immutable while interpolating. A temporary vector
// must never be subtracted in place from a control point retained by the curve.
export function doorwayPath(start,destination,opening) {
  const centre=new THREE.Vector3().fromArray(opening);
  const approach=centre.clone().sub(start.eye).normalize();
  const exit=destination.eye.clone().sub(centre).normalize();
  const before=centre.clone().addScaledVector(approach,-.42);
  const after=centre.clone().addScaledVector(exit,.46);
  const path=new THREE.CatmullRomCurve3([start.eye.clone(),before,centre,after,destination.eye.clone()]);
  const forward=new THREE.Vector3().subVectors(after,before).normalize();
  const first=new THREE.Vector3().subVectors(start.target,start.eye);
  const last=new THREE.Vector3().subVectors(destination.target,destination.eye);
  const a=first.length(),b=last.length();
  first.normalize();last.normalize();
  const {lerp,smoothstep}=THREE.MathUtils;
  function turn(from,to,k){
    const yaw=Math.atan2(from.x*to.z-from.z*to.x,from.x*to.x+from.z*to.z);
    const dir=from.clone().applyAxisAngle(new THREE.Vector3(0,1,0),-yaw*k);
    const pitch=lerp(Math.asin(from.y),Math.asin(to.y),k);
    dir.setY(0).normalize().multiplyScalar(Math.cos(pitch));
    return dir.setY(Math.sin(pitch));
  }
  return t=>{
    const k=smoothstep(t,0,1),eye=path.getPointAt(k);
    const dir=t<.5?turn(first,forward,smoothstep(t,0,.34)):
                         turn(forward,last,smoothstep(t,.66,1));
    return {eye,target:eye.clone().addScaledVector(dir,lerp(a,b,k)),fov:lerp(start.fov,destination.fov,k)};
  };
}
