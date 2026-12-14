import {detailPlan} from './section.js';
import { evidenceColors, readEvidence, planTrace } from './map-evidence.js';
import { readLayer, markLayer } from './model-layer.js';
import { createRoomNumbers } from './room-numbers.js';
const noRooms = [];

// SVG plan for browsers without a WebGL context. All positions remain in atlas metres.
const ns='http://www.w3.org/2000/svg';
function node(tag, attributes, parent) {
  const el=document.createElementNS(ns,tag);
  for(const [key,value] of Object.entries(attributes)) el.setAttribute(key,value);
  parent.append(el);
  return el;
}
function inRing(ring,x,z) {
  let inside=false;
  for(let i=0,j=ring.length-1;i<ring.length;j=i++) {
    const [ax,az]=ring[i], [bx,bz]=ring[j];
    if((az>z)!==(bz>z)&&x<(bx-ax)*(z-az)/(bz-az)+ax) inside=!inside;
  }
  return inside;
}
function inShape(p,x,z) {
  return inRing(p.outline,x,z)&&!(p.holes||[]).some(h=>inRing(h,x,z));
}
const ringPath=r=>'M'+r.map(p=>p.join(' ')).join('L')+'Z';
function partitionPath(group,step) {
  const points=group.p, indices=group.i, pieces=[];
  const pos=k=>(points[k]*step).toFixed(2);
  for(let t=0;t<indices.length;t+=3) {
    const a=indices[t]*3,b=indices[t+1]*3,c=indices[t+2]*3;
    if(points[a+1]!==points[b+1]||points[a+1]!==points[c+1]) continue;
    const area=(points[b]-points[a])*(points[c+2]-points[a+2])-(points[c]-points[a])*(points[b+2]-points[a+2]);
    if(area>=0) continue; // Only upper faces of the baked partitions.
    pieces.push('M',pos(a),' ',pos(a+2),'L',pos(b),' ',pos(b+2),'L',pos(c),' ',pos(c+2),'z');
  }
  return pieces.join('');
}
export function makePlanFallback(host,data,initial={}) {
  host.replaceChildren();
  const svg=node('svg',{'aria-label':'Интерактивный план РНИМУ',role:'img',style:'width:100%;height:100%;display:block;touch-action:none;user-select:none'},host);
  const defs=node('defs',{},svg);
  const groundClip=node('clipPath',{id:'survey-floor-clip'},defs);
  const pat=node('pattern',{id:'fallback-unseen',width:2,height:2,patternUnits:'userSpaceOnUse',patternTransform:'rotate(35)'},defs);
  node('rect',{width:2,height:2,fill:'#eeb6a7'},pat);
  node('path',{d:'M0 0V2',stroke:'#dca194','stroke-width':.24},pat);
  const context=node('g',{'pointer-events':'none'},svg);
  const site=data.levels.outside.terrain;
  for(const p of site.filter(p=>p.outline?.length)){
    const fill=p.kind==='lawn'?'#d0dfc2':p.kind==='building'?'#c3b9ab':'#e4dfcf';
    node('path',{d:ringPath(p.outline)+(p.holes||[]).map(ringPath).join(''),
      fill,'fill-rule':'evenodd',stroke:'#9ba593','stroke-width':.25},context);
  }
  let lastFloor=initial.lastFloor||'4';
  const geo=node('g',{},svg);
  const drawRoomNumbers=createRoomNumbers(svg);
  const labels=node('g',{'pointer-events':'none'},svg);
  const cache=new Map(), pointers=new Map();
  let level=initial.level||'4', cx=108, cz=40, scale=1, w=1, h=1, cover=true, stage=null;
  let eye=null,aim=null,rec=null,focused=null,press=null,gesture=null,evidence;

  function dataHere(){return data.levels[level];}
  function project(x,z){return [w/2+(x-cx)*scale,h/2+(z-cz)*scale];}
  function local(e){const r=svg.getBoundingClientRect();return [e.clientX-r.left,e.clientY-r.top];}
  function fromScreen(x,z){return [(x-w/2)/scale+cx,(z-h/2)/scale+cz];}
  function drawLabels(){
    labels.replaceChildren();
    const hits=[], obstacles=[], d=dataHere();
    const cam=eye||(rec&&{x:rec.x,z:rec.z});
    const target=aim||(!eye&&rec&&{x:rec.target_x,z:rec.target_z});
    function label(x,z,text,selected=false){
      const [px,py]=project(x,z);
      if(!selected&&(px<38||px>w-38||py<65||py>h-70))return false;
      if(hits.some(p=>Math.abs(px-p[0])<100&&Math.abs(py-p[1])<55))return false;
      const t=String(text);const width=Math.min(230,Math.max(31,t.length*7+16));
      node('rect',{x:px-width/2,y:py-12,width,height:23,rx:11,fill:'#fffefa',stroke:'#bcc3b8','stroke-width':.8},labels);
      node('text',{x:px,y:py+4,'text-anchor':'middle',fill:'#365147','font-family':'Arial,sans-serif','font-size':12,'font-weight':600},labels).textContent=t.length>29?t.slice(0,28)+'…':t;
      obstacles.push({left:px-width/2-2,right:px+width/2+2,top:py-14,bottom:py+13});
      hits.push([px,py]);return true;
    }
    const outside=level==='outside', rooms=outside?noRooms:d.rooms;
    const knownRoom=focused && rooms.some(([x,z,number])=>x===focused.x && z===focused.z && String(number)===focused.name);
    if(focused && !knownRoom) label(focused.x,focused.z,focused.name,true);
    if(outside) {
      for(const [x,z,name] of d.rooms) if(name!==focused?.name) label(x,z,name);
    }
    for (const pin of [cam,target]) {
      if (!pin) continue;
      const [x,y]=project(pin.x,pin.z);
      obstacles.push({left:x-16,right:x+16,top:y-42,bottom:y+7});
    }
    const screenPoint=(x,z)=>{const [px,py]=project(x,z);return {x:px,y:py};};
    drawRoomNumbers(rooms,screenPoint,w,h,focused && {x:focused.x,z:focused.z,label:focused.name},obstacles,scale);
    if(cam&&target){
      const [x1,y1]=project(cam.x,cam.z),[x2,y2]=project(target.x,target.z);
      node('line',{x1,y1,x2,y2,stroke:'#185b45','stroke-width':2,'stroke-dasharray':'5 4'},labels);
    }
    if(target){const [x,y]=project(target.x,target.z);node('circle',{cx:x,cy:y,r:6.5,fill:'white',stroke:'#185b45','stroke-width':2},labels);node('circle',{cx:x,cy:y,r:2.4,fill:'#185b45'},labels);}
    if(cam){
      const [x,y]=project(cam.x,cam.z);
      const pin=node('g',{transform:'translate('+x+' '+y+')'},labels);
      node('path',{d:'M0 1C-3 -4 -13 -13 -13 -22a13 13 0 1 1 26 0c0 9-10 18-13 23Z',fill:'#175943',stroke:'#fffdf6','stroke-width':2},pin);
      node('path',{d:'M-6 -24h2l1-2h6l1 2h2v7H-6z M2.5 -20.5a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0',fill:'none',stroke:'white','stroke-width':1.3},pin);
    }
  }
  let pending=0;
  function panFrame(){
    if(!pending)pending=requestAnimationFrame(()=>{pending=0;redraw();});
  }
  function redraw(){
    geo.setAttribute('transform','translate('+w/2+' '+h/2+') scale('+scale+') translate('+(-cx)+' '+(-cz)+')');
    context.setAttribute('transform',geo.getAttribute('transform'));
    context.setAttribute('visibility',level==='outside'?'hidden':'visible');
    drawLabels();
  }
  function baseScale(){return level==='outside'?Math.min(w/340,h/236):Math.min(w/(w<640?108:225),h/113);}
  function home(){cx=level==='outside'?150:(w<640?86:110);cz=level==='outside'?20:37;scale=Math.max(.25,baseScale());focused=null;redraw();}
  function fit(){
    const vertices=dataHere().terrain.flatMap(feature=>feature.outline||[]);
    if(!vertices.length)return home();
    const xs=vertices.map(p=>p[0]),zs=vertices.map(p=>p[1]);
    const left=Math.min(...xs),right=Math.max(...xs),top=Math.min(...zs),bottom=Math.max(...zs);
    cx=(left+right)/2;cz=(top+bottom)/2;
    scale=Math.min(Math.max(36,w-78)/Math.max(1,right-left),Math.max(70,h-140)/Math.max(1,bottom-top));
    focused=null;redraw();
  }
  let reconstruction = null;
  function setReconstruction(snapshot) {
    if (snapshot && snapshot.level !== level) return;
    const layer = readLayer(snapshot, level);
    if (layer && layer.version === host.dataset.modelVersion) return;
    reconstruction?.remove();
    reconstruction = null;
    if (layer) {
      const size = layer.voxel_m, top = new Map(), paths = new Map();
      for (const row of layer.voxels) {
        const key = row[0] + ',' + row[2];
        if (!top.has(key) || top.get(key)[1] < row[1]) top.set(key, row);
      }
      reconstruction = node('g', {'data-reconstruction-version':layer.version, 'pointer-events':'none'}, geo);
      for (const [x,,z,r,g,b] of top.values()) {
        // A 12-bit palette groups projected squares into a bounded number of SVG paths.
        const color = '#' + [r,g,b].map(v=>Math.round(v/17).toString(16)).join('');
        if (!paths.has(color)) paths.set(color, []);
        paths.get(color).push('M'+(x-size/2)+' '+(z-size/2)+'h'+size+'v'+size+'h-'+size+'Z');
      }
      for (const [fill,parts] of paths) node('path', {fill,d:parts.join('')}, reconstruction);
    }
    markLayer(host, layer);
  }
  function paint(){
    const d=dataHere(), enabled=cover && evidence!==null;
    const floors=d.terrain.filter(p=>p.kind!=='building' && p.outline?.length);
    const buildings=d.terrain.filter(p=>p.kind==='building' && p.outline?.length);
    const courtyards=buildings.flatMap(p=>(p.holes||[]).map(outline=>({kind:'lawn',outline})));
    geo.replaceChildren();groundClip.replaceChildren();
    const area=p=>ringPath(p.outline)+(p.holes||[]).map(ringPath).join('');
    function feature(poly) {
      const neutral=poly.kind==='lawn'?'#d5deca':'#e7e0d0';
      node('path',{d:area(poly),'fill-rule':'evenodd',fill:enabled?'url(#fallback-unseen)':neutral,
        stroke:'#957867','stroke-width':.3},geo);
    }
    for(const ground of [...floors,...courtyards]) {
      feature(ground);
      if(enabled && evidence?.cells.length) node('path',{d:area(ground),'clip-rule':'evenodd'},groundClip);
    }
    if(enabled && evidence?.cells.length) {
      const group=node('g',{'clip-path':'url(#survey-floor-clip)','pointer-events':'none'},geo);
      for(const state of Object.keys(evidenceColors)) {
        const step=evidence.step;
        const path=evidence.cells.filter(c=>c.state===state).map(c=>
          'M'+(evidence.origin[0]+c.ix*step)+' '+(evidence.origin[1]+c.iz*step)+'h'+step+'v'+step+'h-'+step+'Z').join('');
        if(path) node('path',{d:path,fill:evidenceColors[state],'data-field-state':state},group);
      }
    }
    for(const building of buildings) feature(building);
    const rim=d.groups.find(g=>g.kind==='rim');
    if(rim)node('path',{d:partitionPath(rim,data.step),fill:'#66695b'},geo);
    const group=d.groups.find(g=>g.kind==='partition');
    if(group){
      if(!cache.has(level))cache.set(level,partitionPath(group,data.step));
      node('path',{d:cache.get(level),fill:'#786d5f'},geo);
    }
    if(enabled && evidence?.walls.length) {
      for(const state of Object.keys(evidenceColors)) {
        const paths=evidence.walls.filter(s=>s.state===state).map(planTrace).filter(Boolean).map(ringPath);
        if(paths.length) node('path',{d:paths.join(''),fill:evidenceColors[state],'data-wall-state':state},geo);
      }
    }
    if (reconstruction) geo.append(reconstruction);
    redraw();
  }
  function resize(){const was=w===1;w=Math.max(1,host.clientWidth);h=Math.max(1,host.clientHeight);svg.setAttribute('viewBox','0 0 '+w+' '+h);if(was)home();else redraw();}
  function zoom(factor,at=[w/2,h/2],gesture=false){
    if(!Number.isFinite(factor)||factor<=0)return;
    const before=fromScreen(...at);
    scale=Math.max(baseScale()*.45,Math.min(baseScale()*18,scale*factor));
    const after=fromScreen(...at);cx+=before[0]-after[0];cz+=before[1]-after[1];
    if(gesture)panFrame();else redraw();
  }
  function pick(x,z){
    const p=dataHere().terrain, out=level==='outside',buildings=p.filter(f=>f.kind==='building');
    const inBuilding=buildings.some(f=>inShape(f,x,z)),inCourtyard=buildings.some(f=>(f.holes||[]).some(hole=>inRing(hole,x,z)));
    if(!stage){
      const main=site.find(f=>f.kind==='building');
      if(!rec && main && (out?inShape(main,x,z):(!inShape(main,x,z) && !p.some(f=>inShape(f,x,z))))){
        const id=out?([lastFloor,'4','3','2','1'].find(i=>data.levels[i].terrain.some(f=>inShape(f,x,z)))||lastFloor):'outside';
        document.dispatchEvent(new CustomEvent('campus-level',{detail:id}));
      }
      return;
    }
    const valid=out?(stage!=='camera'&&inBuilding)||(!inBuilding&&(inCourtyard||p.some(f=>f.kind!=='building'&&inShape(f,x,z)))):p.some(f=>f.kind==='floor'&&inShape(f,x,z));
    const detail=valid?{x:+x.toFixed(2),y:dataHere().y+(stage==='camera'?1.6:0),z:+z.toFixed(2)}:{step:stage};
    document.dispatchEvent(new CustomEvent(valid?'campus-pick':'campus-invalid',{detail}));
  }
  function twoFingers(){const [a,b]=[...pointers.values()];return {gap:Math.hypot(a[0]-b[0],a[1]-b[1]),mid:[(a[0]+b[0])/2,(a[1]+b[1])/2]};}
  svg.addEventListener('pointerdown',e=>{
    if(e.button!==0)return;
    const p=local(e);pointers.set(e.pointerId,p);svg.setPointerCapture(e.pointerId);
    if(pointers.size===1)press={id:e.pointerId,start:p,moved:false};
    else {press=null;if(pointers.size===2)gesture=twoFingers();}
  });
  svg.addEventListener('pointermove',e=>{
    const prev=pointers.get(e.pointerId);if(!prev)return;
    const p=local(e);pointers.set(e.pointerId,p);
    if(pointers.size===2){
      const next=twoFingers();if(gesture&&gesture.gap>0&&next.gap>0){
        cx+=(gesture.mid[0]-next.mid[0])/scale;cz+=(gesture.mid[1]-next.mid[1])/scale;zoom(next.gap/gesture.gap,next.mid,true);
      }
      gesture=next;
    }else if(pointers.size===1){
      if(press&&!press.moved){if(Math.hypot(p[0]-press.start[0],p[1]-press.start[1])<5)return;press.moved=true;}
      cx+=(prev[0]-p[0])/scale;cz+=(prev[1]-p[1])/scale;panFrame();
    }
  });
  svg.addEventListener('pointerup',e=>{
    if(press&&press.id===e.pointerId&&!press.moved)pick(...fromScreen(...local(e)));
    pointers.delete(e.pointerId);press=null;gesture=null;
  });
  svg.addEventListener('pointercancel',e=>{pointers.delete(e.pointerId);press=null;gesture=null;});
  svg.addEventListener('wheel',e=>{e.preventDefault();zoom(Math.exp(-Math.max(-240,Math.min(240,e.deltaY))*.002),local(e));},{passive:false});
  host.dataset.level=level;resize();
  if(initial.pose){
    const {target,span}=initial.pose;
    cx=target[0];cz=target[2];scale=h/span;
    const label=initial.focus;
    if(label)focused={x:label.x,z:label.z,name:label.label};
  }
  paint();
  const observer=new ResizeObserver(resize);observer.observe(host);
  return {
    mode:'plan',supports3D:false,data,get level(){return level;},get lastFloor(){return lastFloor;},
    detailPlan:(publicModel=false)=>detailPlan(data,{target:[cx,dataHere().y,cz],direction:[-.29,.94,.62],span:h/scale},publicModel),
    get focusLabel(){return focused && {x:focused.x,z:focused.z,label:focused.name};},
    dispose(){cancelAnimationFrame(pending);observer.disconnect();pointers.clear();svg.remove();},
    setReconstruction,
    setMode(value){if(value==='3d')document.dispatchEvent(new CustomEvent('campus-plan-only'));},
    setLevel(id){id=String(id);if(!data.levels[id]||level===id)return;setReconstruction(null);level=id;if(evidence!==undefined)evidence=null;eye=aim=rec=focused=null;if(id!=='outside') lastFloor=id;host.dataset.level=id;paint();},
    setEvidence(snapshot){
      if(snapshot?.level!=null && String(snapshot.level)!==level)return;
      evidence=readEvidence(snapshot,level);paint();
    },
    setCoverage(value){if(cover!==Boolean(value)){cover=Boolean(value);paint();}},home,zoom,fit,
    focus(x,z,label){if(!Number.isFinite(x)||!Number.isFinite(z))return;cx=x;cz=z;scale=Math.max(scale,baseScale()*1.7);focused=label?{x,z,name:label}:null;redraw();},
    setStep(value){stage=value;svg.style.cursor=value?'crosshair':'grab';},
    setSelection(camera,target){eye=camera;aim=target;redraw();},
    setRecommendation(value){rec=value;redraw();}
  };
}
