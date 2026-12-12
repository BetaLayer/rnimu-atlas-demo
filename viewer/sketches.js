// Optional, explicitly provisional interiors. Only the authenticated GLB
// carries the actual areas, view counts and poses. Legacy GLBs work as-is.
const $=id=>document.getElementById(id);
const inside=(v,a,b)=>Number.isFinite(v) && v>=a && v<=b;
const point=a=>Array.isArray(a) && a.length===2 && inside(a[0],-100,480) && inside(a[1],-180,240);
const camera=(a,y)=>Array.isArray(a) && a.length===3 && point([a[0],a[2]]) && inside(a[1],y+.2,y+3.6);
const key=s=>String(s).trim().toUpperCase().replace(/\s/g,'');
const photos=n=>n+' '+(n%10===1 && n%100!==11?'снимок':
  n%10>=2 && n%10<=4 && !(n%100>=12 && n%100<=14)?'снимка':'снимков');

export function inspectSketches(model,plan) {
  const root=model.children.find(o=>o.userData.campusDrafts?.schema===1);
  const meta=root?.userData.campusDrafts;
  if(!meta || meta.status!=='provisional'|| !Array.isArray(meta.areas) || meta.areas.length>12)return [];
  const areas=[];
  for(const a of meta.areas){
    if(!a || !['room','hall'].includes(a.type) || !['1','2','3','4'].includes(a.level))continue;
    const floor=plan.levels[a.level], group=root.children.find(c=>c.name===a.group);
    if(!floor || !group || !point(a.focus) || !Number.isInteger(a.views) || !inside(a.views,1,10000) ||
       ![a.eye,a.target,a.portal].every(p=>camera(p,floor.y)) ||
       Math.hypot(...a.eye.map((x,i)=>x-a.target[i]))<.3 ||
       Math.hypot(a.eye[0]-a.focus[0],a.eye[2]-a.focus[1])>25 ||
       Math.hypot(a.eye[0]-a.portal[0],a.eye[2]-a.portal[2])>12 ||
       areas.some(b=>b.group===a.group))continue;
    const num=a.type==='room' && floor.rooms.find(([x,z,n])=>n===a.room && Math.hypot(x-a.focus[0],z-a.focus[1])<2)?.[2];
    const title=a.type==='room'?(num?'Аудитория ≈ '+num:'Аудитория'):'Коридор';
    const id='draft-'+areas.length;
    group.traverse(mesh=>{if(mesh.isMesh)mesh.userData.draftKey=id;});
    areas.push({id,title,group:a.group,type:a.type,level:a.level,views:a.views,number:num,
                focus:a.focus,eye:a.eye,target:a.target,portal:a.portal});
  }
  return areas;
}

export function sketches(areas,plan,targets,{visit,overview,redraw,focus}){
  let active=null,visible=true,proposed=null;
  const byId=id=>areas.find(a=>a.id===id);
  const mate=a=>a && areas.find(b=>b!==a && b.type!==a.type && b.level===a.level &&
    b.portal.every((x,i)=>Math.abs(x-a.portal[i])<.01));
  const tag=$('draft-tag'), panel=$('draft-panel'), pin=$('draft-pin'), controls=$('draft-controls');
  const menu=$('views-choice'), floor=$('revision-floor'), number=$('revision-room');
  const request=$('draft-photo'), field=$('revision'), online=window.parent!==window && !$('local-model');
  const meshes=targets.filter(m=>m.userData.draftKey);
  function close(refocus=false){
    panel.hidden=true;
    tag.setAttribute('aria-expanded','false');
    field.hidden=true;
    if(refocus)tag.focus({preventScroll:true});
  }
  function display(on){
    visible=on;
    $('show-drafts').checked=on;
    for(const m of meshes)m.visible=on;
    tag.classList.toggle('muted',!on);
    if(!on && active)overview(active);
    else redraw();
  }
  function choose(a){
    if(!visible)display(true);
    close();
    menu.value=a.id;
    visit(a);
  }
  function current(){
    return proposed||active;
  }
  function revise(){
    const match=plan.levels[floor.value].rooms.filter(r=>key(r[2])===key(number.value));
    if(match.length!==1){
      number.setCustomValidity(match.length?'На этаже несколько таких номеров. Выберите точку вручную.':'Проверьте номер и этаж по плану.');
      number.reportValidity();return;
    }
    const [x,z,n]=match[0];
    proposed={source:proposed?.source || active.id,level:floor.value,focus:[x,z],title:'Предложено · '+n,number:n};
    close();
    focus(proposed);
  }
  function update(a){
    if(!areas.length)return;
    if(active!==a)close();
    active=a||null;
    const other=mate(active);
    $('draft-tag-text').textContent=active?'Эскиз · '+photos(active.views):
      proposed?'Поправка':('Эскизы · '+areas.length);
    tag.setAttribute('aria-label',active?active.title+'. Эскиз по фото. Уточнить место':'Эскизы по фотографиям');
    $('draft-list').hidden=!!active || !!proposed;
    $('draft-detail').hidden=!active && !proposed;
    $('draft-heading').textContent=active?active.title:proposed?'Другое место':'По фотографиям';
    if(active||proposed){
      const hall=active?.type==='hall';
      $('draft-note').textContent=proposed?'Этаж '+proposed.level+', помещение '+proposed.number+'. Это ваша отметка. Она не меняет общую модель.':
        hall?'Положение участка приблизительное. Нужен вид вдоль коридора с перекрёстком и дверью в одном кадре.':
        'Номер и размеры требуют проверки. Снимите табличку на двери так, чтобы через проём была видна часть аудитории.';
    }
    $('draft-next').hidden=!active && !proposed;
    $('draft-next').textContent=proposed?'К эскизам':other?(other.type==='room'?'В аудиторию':'В коридор'):'К плану этажа';
    $('draft-toggle').hidden=!!proposed;
    $('draft-correct').textContent=proposed?'Изменить номер':'Другое место?';
    request.hidden=!online;
    $('draft-export').hidden=online || !proposed;
    controls.hidden=false;
    $('draft-tools').hidden=false;
    tag.hidden=false;
    pin.hidden=true;
  }
  function show(){
    field.hidden=true;
    panel.hidden=false;
    tag.setAttribute('aria-expanded','true');
    $('draft-close').focus({preventScroll:true});
  }
  function position(level,project,allowed,width,height){
    pin.hidden=true;
    if(!areas.length || !allowed || (!visible && !proposed) || active)return;
    const a=proposed || areas.find(b=>b.level===level);
    if(!a || a.level!==level)return;
    const {x,y}=project(...a.focus);
    if(!(x>18 && x<width-18 && y>114 && y<height-72))return;
    pin.hidden=false;
    pin.style.left=x+'px';
    pin.style.top=(y-16)+'px';
    pin.classList.toggle('suggested',!!proposed);
    pin.title=pin.ariaLabel=proposed?a.title:'Открыть эскиз. '+a.title;
    pin.onclick=()=>proposed?show():choose(a);
  }
  if(areas.length){
    const group=document.createElement('optgroup');
    group.label='Эскизы по фото';
    for(const entry of areas){
      group.append(new Option(entry.title,entry.id));
      const row=document.createElement('button');
      row.type='button';
      row.className='area';
      row.textContent=entry.title;
      const n=document.createElement('span');
      n.textContent=photos(entry.views)+' ›';
      row.append(n);
      row.onclick=()=>choose(entry);
      $('draft-list').append(row);
    }
    menu.append(group);
    tag.onclick=()=>panel.hidden?show():close();
    $('draft-close').onclick=()=>close(true);
    document.addEventListener('keydown',e=>{
      if(e.key==='Escape' && !panel.hidden){e.preventDefault();close(true);}
    });
    document.addEventListener('pointerdown',e=>{
      if(!panel.hidden && !panel.contains(e.target) && !tag.contains(e.target))close();
    });
    $('show-drafts').onchange=e=>display(e.target.checked);
    $('draft-next').onclick=()=>{
      const next=mate(active);
      if(next){choose(next);return;}
      const here=current(); proposed=null;
      close();overview(here);
    };
    $('draft-correct').onclick=()=>{
      field.hidden=!field.hidden;
      if(field.hidden)return;
      floor.value=current().level;
      number.value=proposed?.number || '';
      number.setCustomValidity('');
      number.focus();
    };
    number.oninput=floor.onchange=()=>number.setCustomValidity('');
    field.onsubmit=e=>e.preventDefault();
    $('revision-go').onclick=()=>{if(number.reportValidity())revise();};
    number.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();$('revision-go').click();}};
    $('draft-export').onclick=()=>{
      if(online || !proposed)return;
      const source=byId(proposed.source);
      if(!source)return;
      const data={schema:1,kind:'location-proposal',confirmed:false,area:source.type,
        from:{level:source.level,centre:source.focus},to:{level:proposed.level,room:proposed.number,centre:proposed.focus}};
      const link=document.createElement('a');
      link.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
      link.download='rnimu-proposal.json';link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),4000);
    };
    request.onclick=()=>{
      const a=current();
      if(!online||!a)return;
      // The parent starts the normal two-pin flow. Never prefill coordinates,
      // grant consent, select an image or submit anything from this iframe.
      parent.postMessage({type:'campus-photo-request',level:a.level,near:a.focus},'*');
    };
  }
  return {
    byId,mate,update,position,choose,
    get active(){return active;},
    get editing(){return !!proposed;},
    reset(){proposed=null;close();},
  };
}
