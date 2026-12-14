  // Inline in both the Pages and the participant app, with the same sandbox.
  const sceneDialog=$('campus-scene'),sceneHost=$('campus-scene-host');
  const sceneStatus=$('campus-scene-status'),sceneAction=$('scene-action');
  const sceneClient=window.AtlasSession;
  const hasAccess=()=>online && (!sceneClient || sceneClient.isSignedIn());
  const modelFetch=(path,opts)=>sceneClient ? sceneClient.fetch(path,opts) : fetch(path,opts);
  const sceneActive=()=>sceneDialog.open && $('scene-gate').hidden;
  const validVersion=v=>typeof v==='string' && /^[a-f0-9]{64}$/.test(v);
  let modelLanding=false, sceneVersion='', sceneRequest, frameTimer;
  let modelRequest, modelTag, modelTimer, loginRequest, basic=false, planOnly=false;
  let actionReason='', paused=false, restoreGestures;
  const interrupted='rnimu:scene-loading:v1';
  function loadingFlag(on){
    try {
      if(on)sessionStorage.setItem(interrupted,String(Date.now()));
      else sessionStorage.removeItem(interrupted);
    }catch{}
  }
  function interruptedRecently(){
    try {
      const elapsed=Date.now()-Number(sessionStorage.getItem(interrupted));
      return elapsed>=0 && elapsed<180000;
    }catch{return false;}
  }
  function notice(text='',button='',action=null){
    $('scene-notice').classList.remove('waiting');
    sceneStatus.textContent=text;
    sceneAction.textContent=button;
    sceneAction.hidden=!button;
    sceneAction.disabled=false;
    sceneAction.onclick=action;
    $('scene-notice').hidden=!text && !button;
  }
  function discardScene(){
    restoreGestures?.();
    restoreGestures=null;
    clearTimeout(frameTimer);
    sceneRequest?.abort();
    sceneRequest=null;
    sceneVersion='';
    sceneHost.replaceChildren();
    loadingFlag(false);
  }
  function abortMetadata(){
    clearTimeout(modelTimer);
    modelTimer=null;
    modelRequest?.abort();
    modelRequest=null;
  }
  function cancelLogin(){
    loginRequest?.abort();
    loginRequest=null;
  }
  function applyModel(value){
    map('setReconstruction',value);
    const status=$('model-layer-status');
    status.hidden=!$('map-canvas-container').dataset.modelVersion;
    if(!status.hidden) {
      const updated=new Date(value?.updated_at);
      status.title=Number.isFinite(updated.getTime())?'Обновлено '+updated.toLocaleString('ru-RU'):'';
    }
  }
  function errorFor(response,where){
    const code=response.status;
    if(code===401)return 'Время входа истекло. Войдите снова.';
    if(code===403)return 'Нет доступа к подробной модели.';
    if(code===410)return 'Эта версия снята с публикации.';
    if(code===429)return 'Слишком много запросов. Повторите позже.';
    if(code===503)return 'Сервер модели временно занят (503).';
    if(code===404 && where==='file')return 'Сервер не нашёл файл этой версии (404).';
    return (where==='file'?'Ошибка загрузки файла':'Ошибка проверки версии')+' ('+code+').';
  }
  async function enterModel(){
    const btn=$('scene-gate').hidden ? sceneAction : $('scene-enter');
    cancelLogin();
    const request=loginRequest=new AbortController();
    btn.disabled=true;
    try{await sceneClient.signIn(modelLanding?'photos':'model',{signal:request.signal});}
    catch{
      if(request.signal.aborted)return;
      const message='Не удалось войти через Архо. Проверьте соединение.';
      if($('scene-gate').hidden)notice(message,'Войти',enterModel);
      else $('scene-enter-status').textContent=message;
    } finally {
      if(request===loginRequest)loginRequest=null;
      btn.disabled=false;
    }
  }
  function baseNotice(){
    $('scene-kind').textContent=planOnly?'План':'Базовая модель';
    if(planOnly && window.campusMap?.fallback){
      notice('Открыт план. Для 3D нужен браузер с WebGL 2.');
    }else if(planOnly) {
      notice(actionReason || 'Здесь доступен план. Попробуйте открыть 3D в браузере.',
        'Попробовать 3D',()=>{planOnly=false;retryScene();});
    }else if(!hasAccess() && sceneClient){
      notice(actionReason || 'Для подробной модели войдите через Архо.','Войти',enterModel);
    }else{
      notice(actionReason || 'Открыта общая схема без эскизов по фото.','Повторить',retryScene);
    }
  }
  function detachedFallback(){
    // A WebView that cannot even start a sandbox still has the main SVG plan.
    planOnly=true;
    sceneDialog.close();
    setMode('plan');
    toast('Открыт план. Для 3D попробуйте обычный браузер.');
  }
  function frameFailed(reason){
    if(!sceneActive())return;
    if(planOnly)return detachedFallback();
    const gpu=reason==='webgl'||reason==='lost';
    const message=reason==='lost'?'3D прервалось. Открыт план.':
      gpu?'3D не запустилось на этом устройстве.':
      reason==='limit'?'Для подробной модели нужно больше памяти.':
      reason==='timeout'?'Просмотрщик не ответил вовремя.':'Не удалось прочитать подробную модель.';
    publicScene(message,gpu || basic);
  }
  function mountFrame(bytes,version){
    if(document.hidden){paused=true;return;}
    const frame=document.createElement('iframe');
    frame.title='Интерактивная модель вуза';
    frame.setAttribute('sandbox','allow-scripts');
    const isPublic=version==='base';
    if(window.campusMap?.compact && !planOnly)loadingFlag(true);
    frame.srcdoc = /* VIEWER_DOCUMENT */;
    frame.addEventListener('load',()=>{
      if(sceneHost.firstElementChild!==frame || !sceneActive() || document.hidden)return;
      if(!isPublic && !hasAccess())return publicScene('Войдите снова для просмотра эскизов.');
      try{
        const campusPlan=map('detailPlan',isPublic);
        if(!campusPlan)throw Error();
        const focus=window.campusMap?.focusLabel;
        if(focus && campusPlan.pose && state.level!=='outside'){
          const index=campusPlan.levels[state.level].rooms.findIndex(([x,z,n])=>
            x===focus.x && z===focus.z && String(n)===focus.label);
          if(index>=0)campusPlan.pose.roomIndex=index;
        }
        // Keep credentials, launch arguments and the raw map out of srcdoc.
        frame.contentWindow.postMessage({campusModel:bytes,campusPlan,campusLevel:state.level,
          campusFocus:modelLanding?'photos':'',basic:isPublic,planOnly,
          compact:!!window.campusMap?.compact},'*',bytes?[bytes]:[]);
      }catch{frameFailed('data');}
    },{once:true});
    clearTimeout(frameTimer);
    frameTimer=setTimeout(()=>frameFailed('timeout'),isPublic?18000:30000);
    sceneVersion=version;
    sceneHost.replaceChildren(frame);
  }
  function publicScene(reason='',plan=false){
    if(!sceneActive())return;
    cancelLogin();
    abortMetadata();
    discardScene();
    basic=true;planOnly=plan || !!window.campusMap?.fallback;
    actionReason=reason;
    baseNotice();
    mountFrame(null,'base');
  }
  function busyScene(text){
    $('scene-kind').textContent='Модель вуза';
    notice(text,'Базовая модель',()=>publicScene('Можно снова загрузить подробную модель.'));
    $('scene-notice').classList.add('waiting');
  }
  function retryScene(){
    if(!sceneActive() || document.hidden)return;
    if(!hasAccess())return publicScene();
    discardScene();
    basic=false;
    planOnly=false;
    busyScene('Проверяем версию модели…');
    refreshModel(true);
  }
  async function showScene(fromButton=false){
    if(!mapInitialized){
      document.addEventListener('campus-ready',()=>showScene(fromButton),{once:true});return;
    }
    $('scene-gate').hidden=true;
    sceneDialog.classList.remove('gate');
    if(!sceneDialog.open)sceneDialog.showModal();
    $('scene-browser').hidden=!window.campusMap?.compact || !sceneClient?.openBrowser;
    map('pauseForScene');
    if(interruptedRecently())return publicScene('Прошлый запуск прервался. Открыт план.',true);
    if(window.campusMap.fallback)return publicScene('',true);
    if(fromButton && sceneClient && !hasAccess()){
      cancelLogin();
      const request=loginRequest=new AbortController();
      busyScene('Открываем модель…');
      try{
        await sceneClient.ready;
        if(request.signal.aborted || !sceneActive())return;
        if(!hasAccess() && sceneClient.canUseMiniApp?.()){
          busyScene('Входим через Архо…');
          await sceneClient.signIn('model',{signal:request.signal});
          if(request.signal.aborted || !sceneActive())return;
          // On native success the grant redirects to a new document. An
          // external authorization, however, can leave this WebView active.
          if(hasAccess())return;
        }
      }catch{
        if(!request.signal.aborted)return publicScene('Не удалось войти через Архо.');
        return;
      }finally{if(request===loginRequest)loginRequest=null;}
    }
    if(!hasAccess())return publicScene();
    retryScene();
  }
  $('open-campus-scene').hidden=!online;
  listen('open-campus-scene','click',()=>{if(!sceneDialog.open)showScene(true);});
  listen('close-campus-scene','click',()=>sceneDialog.close());
  listen('scene-enter','click',enterModel);
  listen('scene-browser','click',()=>sceneClient?.openBrowser?.(modelLanding?'photos':'model'));
  listen('scene-public','click',()=>showScene());
  sceneDialog.addEventListener('close',()=>{
    if(sceneDialog.open)return;
    const wasScene=$('scene-gate').hidden;
    modelLanding=false;
    $('scene-gate').hidden=true;
    sceneDialog.classList.remove('gate');
    cancelLogin();
    discardScene();
    notice();
    if(wasScene)map('resumeFromScene',!planOnly);
    planOnly=false;basic=false;paused=false;
    if(wasScene && hasAccess() && !document.hidden && !modelRequest && !modelTimer)refreshModel();
  });
  window.addEventListener('message',event=>{
    const frame=sceneHost.querySelector('iframe');
    if(!frame || !sceneActive() || event.source!==frame.contentWindow)return;
    if(event.data?.type==='campus-scene-error'){
      frameFailed(event.data.reason);return;
    }
    if(event.data==='campus-scene-rendered'){
      clearTimeout(frameTimer);
      if(!basic && !hasAccess())return publicScene('Время входа истекло.');
      frame.dataset.rendered=sceneVersion;
      if(!restoreGestures && window.campusMap?.compact)restoreGestures=sceneClient?.holdModelGestures?.();
      loadingFlag(false);
      if(basic)baseNotice();
      else {
        $('scene-kind').textContent='Модель вуза';
        notice();
      }
      return;
    }
    if(!basic && frame.dataset.rendered===sceneVersion && validVersion(sceneVersion) &&
        event.data?.type==='campus-photo-request'){
      const {level,near}=event.data;
      if(!hasAccess() || state.stage || state.busy || !['1','2','3','4'].includes(level) ||
          !Array.isArray(near) || near.length!==2 || !near.every(Number.isFinite) ||
          near[0]<-100 || near[0]>480 || near[1]<-180 || near[1]>240)return;
      sceneDialog.close();
      changeFloor(level);
      map('focus',near[0],near[1],'');
      startFlow($('open-campus-scene'),false);
    }
  });
  // Only release a complete GLB to the sandbox. Bound untrusted lengths and
  // handle a compressed transfer where Content-Length is not the decoded size.
  async function sceneBytes(response,request){
    const limit=(window.campusMap.compact?24:64)*1024*1024;
    const invalid=Error('Файл модели повреждён или загружен не полностью.');
    const large=Error('Файл слишком большой для этого устройства.');
    const size=Number(response.headers.get('content-length'));
    if(size>limit)throw large;
    let bytes;
    if(response.body?.getReader){
      const reader=response.body.getReader();
      const head=new Uint8Array(12);
      let used=0;
      try{
        while(true){
          const {value,done}=await reader.read();
          if(done)break;
          if(!value.length)continue;
          if(!bytes){
            const take=Math.min(12-used,value.length);
            head.set(value.subarray(0,take),used);
            if(used+take<12){used+=take;continue;}
            const dv=new DataView(head.buffer),count=dv.getUint32(8,true);
            if(dv.getUint32(0,true)!==0x46546c67 || dv.getUint32(4,true)!==2 || count<28)throw invalid;
            if(count>limit)throw large;
            bytes=new Uint8Array(count);
            bytes.set(head);
          }
          if(used+value.length>bytes.length)throw invalid;
          bytes.set(value,used);used+=value.length;
          if(request===sceneRequest && used>=request.progress+1048576){
            request.progress=used;
            sceneStatus.textContent='Загружаем модель · '+Math.floor(used/bytes.length*100)+'%';
          }
        }
        if(!bytes || used!==bytes.length)throw invalid;
      }catch(e){reader.cancel().catch(()=>{});throw e;}
      finally{reader.releaseLock();}
      return bytes.buffer;
    }
    const buffer=await response.arrayBuffer();
    if(buffer.byteLength>limit)throw large;
    const header=new DataView(buffer);
    if(buffer.byteLength<28 || header.getUint32(0,true)!==0x46546c67 ||
       header.getUint32(4,true)!==2 || header.getUint32(8,true)!==buffer.byteLength)throw invalid;
    return buffer;
  }
  async function displayScene(version,allowRecheck){
    if(!sceneActive() || basic || document.hidden || !hasAccess())return;
    if(version===sceneVersion)return;
    discardScene();
    sceneVersion=version;
    const request=new AbortController();
    request.progress=0;
    sceneRequest=request;
    busyScene('Загружаем подробную модель…');
    const timeout=setTimeout(()=>request.abort(),90000);
    try{
      const response=await modelFetch('/api/model/scene.glb?version='+version,{signal:request.signal,cache:'no-store'});
      if(request!==sceneRequest)return;
      if(response.status===404 && allowRecheck){
        // The publisher may have changed slots between metadata and download.
        discardScene();
        busyScene('Проверяем обновление…');
        await refreshModel(true,version);
        return;
      }
      if(!response.ok){
        if([401,403,410].includes(response.status))applyModel(null);
        return publicScene(errorFor(response,'file'));
      }
      const bytes=await sceneBytes(response,request);
      if(request!==sceneRequest)return;
      if(!hasAccess())return publicScene('Время входа истекло.');
      busyScene('Открываем модель…');
      mountFrame(bytes,version);
    }catch(error){
      if(request!==sceneRequest)return;
      const fileError=/^Файл (модели повреждён|слишком большой)/.test(error.message);
      publicScene(fileError?error.message:request.signal.aborted?'Сервер долго не отвечает.':'Загрузка прервалась. Проверьте соединение.');
    }finally{clearTimeout(timeout);}
  }
  async function refreshModel(reset=false,stale=''){
    if(!online || !mapInitialized)return;
    abortMetadata();
    if(reset || !hasAccess()){
      modelTag=null;
      // Clearing old floor evidence is not a failed scene request.
      applyModel(null);
    }
    if(!hasAccess()){
      if(sceneActive() && !basic)publicScene('Для подробной модели войдите через Архо.');
      return;
    }
    if(document.hidden)return;
    const level=state.level;
    const request=new AbortController();
    modelRequest=request;
    const current=()=>request===modelRequest && level===state.level && !document.hidden;
    const timeout=setTimeout(()=>request.abort(),15000);
    const wantsScene=()=>sceneActive() && !basic;
    const fail=text=>{
      if(!current())return;
      modelTag=null;applyModel(null);
      if(wantsScene())publicScene(text);
    };
    try{
      const useTag=modelTag && (!wantsScene() || sceneHost.querySelector('iframe[data-rendered]'));
      let response,layer,whole=false;
      // A server can have the verified GLB even when its per-floor measurement
      // index is empty or temporarily unreadable. Check the same protected API.
      for(const path of ['/api/model?level='+encodeURIComponent(level),'/api/model']){
        whole=path==='/api/model';
        try {
          response=await modelFetch(path,{signal:request.signal,cache:'no-store',credentials:'same-origin',
            headers:!whole && useTag?{'If-None-Match':modelTag}:{}});
        }catch(error){
          if(!whole && wantsScene() && current() && !request.signal.aborted && hasAccess() && navigator.onLine!==false)continue;
          throw error;
        }
        if(!current())return;
        if(!hasAccess() || [401,403,410,429].includes(response.status))return fail(errorFor(response,'version'));
        if(response.status===304 && !whole && useTag)return;
        layer=response.ok ? await response.json().catch(()=>null) : null;
        if(!current())return;
        if(validVersion(layer?.version) && (whole || layer.level==null || String(layer.level)===level))break;
        if(!wantsScene())break;
      }
      if(!current())return;
      if(!response.ok)return fail(errorFor(response,'version'));
      if(!validVersion(layer?.version))return fail(layer?.status==='baseline'
        ?'Сервер ещё не опубликовал подробную модель.':'Сервер не передал версию модели.');
      if(!whole && String(layer.level)===level){
        applyModel({...layer,level});
        modelTag=response.headers.get('etag');
      }else{
        applyModel(null);
        modelTag=null;
      }
      if(!wantsScene())return;
      if(layer.version===stale)return fail('Сервер не нашёл файл этой версии (404).');
      displayScene(layer.version,!stale);
    }catch{
      fail(request.signal.aborted?'Сервер долго не отвечает.':'Нет связи с сервером модели.');
    }finally{
      clearTimeout(timeout);
      if(request===modelRequest){
        modelRequest=null;
        if(!document.hidden && !basic)modelTimer=setTimeout(refreshModel,60000);
      }
    }
  }
  function suspendModel(){
    paused=true;
    abortMetadata();
    clearTimeout(refreshTimer);
    currentRequest?.abort();
    currentRequest=null;
    modelTag=null;
    if(mapInitialized)applyModel(null);
    if(sceneActive() && (!basic || window.campusMap?.compact || !sceneHost.querySelector('iframe[data-rendered]'))){
      cancelLogin();
      discardScene();
      if(!basic)busyScene('Проверяем доступ…');
    }else if(!sceneActive() && window.campusMap?.compact)map('pauseForScene');
  }
  function resumeModel(){
    if(document.hidden)return;
    paused=false;
    if(!sceneActive() && window.campusMap?.compact)map('resumeFromScene');
    if(mapInitialized)refreshCoverage();
    if(!basic)refreshModel(true);
    else if(sceneActive() && !sceneHost.firstElementChild)mountFrame(null,'base');
    window.campusMap?.draw?.();
  }
  if(online){
    document.title='Атлас РНИМУ';
    document.addEventListener('visibilitychange',()=>{
      if(document.hidden)suspendModel();
      else resumeModel();
    });
    window.addEventListener('focus',()=>{
      if(!document.hidden && !paused && !modelRequest && !basic && !sceneActive())refreshModel();
    });
    window.addEventListener('pageshow',e=>{
      if(e.persisted && paused)resumeModel();
    });
    window.addEventListener('pagehide',suspendModel);
  }
  document.addEventListener('campus-mode',event=>{
    const button=document.querySelector('[data-mode="3d"]');
    if(window.campusMap?.fallback){
      button.disabled=true;
      button.title='Для 3D нужен WebGL. Доступен план с разметкой.';
      toast('Открыт план. Устройство не смогло запустить 3D.');
    }
    setMode(event.detail);
  });
  document.addEventListener('campus-map-error',()=>{
    toast('План не загрузился. Обновите страницу в браузере.');
  });
