"""Repeatable WebView regression checks. All API traffic is local and synthetic.
Pass a local, authorized campus GLB to test the detailed scene. No network or storage writes.
"""
import argparse
import os
from pathlib import Path
import shutil
from urllib.parse import urlparse, parse_qs

from playwright.sync_api import sync_playwright, expect

HERE = Path(__file__).resolve().parent
SITE = 'https://campus.test/'
UA = ('Mozilla/5.0 (Linux; Android 12; Mobile; wv) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Version/4.0 Chrome/126.0 Mobile Safari/537.36 Telegram-Android/11')
VERSION = 'b'*64
OLD = 'a'*64
SESSION = """
window.AtlasSession={
  ready:Promise.resolve(),consumeIntent:()=>null,
  isSignedIn:()=>window.member!==false,
  signIn:async()=>{window.asked=true;},
  openBrowser:v=>{window.browserView=v;},
  fetch:(...args)=>fetch(...args)
};
"""
INIT = """
window.audit={gl:0,aa:[],states:[],draws:0};
const context=HTMLCanvasElement.prototype.getContext;
HTMLCanvasElement.prototype.getContext=function(name,options){
  const gl=context.call(this,name,options);
  if(name==="webgl2"&&gl&&!gl.track){
    gl.track=true;
    audit.gl++;
    this.addEventListener('webglcontextlost',()=>audit.gl--);
    audit.aa.push(gl.getContextAttributes().antialias);
    for(const fn of ["drawElements","drawArrays","drawElementsInstanced","drawArraysInstanced"]){
      const orig=gl[fn]; gl[fn]=function(...args){audit.draws++;return orig.apply(this,args);};
    }
  }
  return gl;
};
document.addEventListener("DOMContentLoaded",()=>{
  const text=document.querySelector('#campus-scene-status');
  if(text)new MutationObserver(()=>audit.states.push(text.textContent)).observe(text,{childList:true});
});
"""


def run(browser, root, glb, shots=None):
    seen, errors = [], []
    mode='network'
    page=browser.new_page(viewport={'width':390,'height':844},device_scale_factor=3,
                          is_mobile=True,has_touch=True,user_agent=UA,reduced_motion='reduce')
    page.add_init_script(INIT)
    page.set_default_timeout(25000)
    page.on('pageerror',lambda e: errors.append(str(e)))
    page.on('console',lambda msg:errors.append(msg.text[:130]) if 'Shader Error' in msg.text else None)

    def serve(route):
        req=route.request
        url=urlparse(req.url)
        path=url.path
        if url.hostname!='campus.test' or req.method!='GET':
            errors.append('unexpected request');route.abort()
        elif path=='/atlas-session.js':
            route.fulfill(content_type='application/javascript',body=SESSION)
        elif path=='/api/model':
            seen.append('level' if url.query else 'all')
            if mode=='network' or (mode=='query-drop' and url.query):
                route.abort()
            elif mode.isnumeric():
                route.fulfill(status=int(mode),json={'detail':'private data'})
            elif mode=='empty':
                route.fulfill(json={'version':None,'status':'baseline'})
            elif mode=='missing-index' and url.query:
                route.fulfill(status=503,json={})
            else:
                level=parse_qs(url.query).get('level',['4'])[0]
                v=OLD if mode=='stale' and 'old' not in seen else VERSION
                route.fulfill(json={'version':v,'status':'baseline','level':int(level) if level.isdigit() else level})
        elif path=='/api/model/scene.glb':
            v=parse_qs(url.query)['version'][0]
            seen.append('old' if v==OLD else 'glb')
            if mode=='bad':
                route.fulfill(body='<!doctype html>session lost')
            elif mode=='truncated':
                route.fulfill(body=b'glTF\x02\0\0\0\x80\0\0\0xxxxxxxxxxxx')
            elif mode=='oversize':
                route.fulfill(body=b'glTF\x02\0\0\0\x00\x00\x00\x30')
            elif mode=='file410':
                route.fulfill(status=410,json={})
            elif mode=='file404' or v==OLD:
                route.fulfill(status=404,json={})
            elif glb and v==VERSION:
                route.fulfill(path=glb,content_type='model/gltf-binary')
            else:
                errors.append('unexpected GLB');route.abort()
        elif path.startswith('/api/'):
            route.fulfill(json={})
        elif path in ('/','/atlas-profile.js'):
            route.fulfill(path=root/(path[1:] or 'index.html'))
        else:
            route.fulfill(status=404,body='')

    def shot(name):
        if shots:
            shots.mkdir(exist_ok=True,parents=True)
            page.screenshot(path=shots/(name+'.png'),scale='css')

    frame=page.locator('#campus-scene-host iframe')
    def opened(version):
        expect(frame).to_have_attribute('data-rendered',version,timeout=30000)
        assert frame.get_attribute('sandbox')=='allow-scripts'
        assert page.evaluate('audit.gl===0 && audit.states.every(s=>!s.includes("Модель временно недоступна"))')
        return frame.element_handle().content_frame()

    def close():
        page.locator('#close-campus-scene').click()
        expect(frame).to_have_count(0)
        expect(page.locator('#campus-scene')).not_to_be_visible()

    page.route('**/*',serve)
    page.goto(SITE+'#tgWebAppVersion=9.0&tgWebAppPlatform=android')
    page.wait_for_function('window.campusMap')
    assert page.evaluate("audit.gl===0 && campusMap.mode==='plan' && !campusMap.fallback")
    expect(page.locator('[data-mode=plan]')).to_have_attribute('aria-pressed','true')
    labels=page.locator('#map-canvas-container .room-number')
    assert 2<=labels.count()<=15
    assert labels.count()==page.locator('.room-number:visible').count()
    shot('plan')
    for level in ('1','2','3','4'):
        page.click('#floor-btn')
        page.locator('#floor-menu [data-level="'+level+'"]').click()
        page.evaluate('campusMap.fit()')
        assert 1<=labels.count()<=12, (level,labels.count())
        if level in ('2','3'):
            assert sorted(page.locator('.room-number[data-named]').all_text_contents())==['А1','А2','А3','А4']
        if level=='2':shot('overview')
    # Keep one physical corridor in the field of view while zooming. Other
    # corridors leave the viewport, so measure density within this strip.
    counts=page.evaluate("""()=>{
        const m=campusMap;
        const rooms=m.data.levels['4'].rooms;
        const inside=([x,z])=>x>=54&&x<=74&&z<14;
        const count=()=>[...document.querySelectorAll('.room-number')].filter(el=>inside(rooms[+el.dataset.roomIndex])).length;
        m.home();m.focus(64,7,'');m.zoom(.58);
        const a=count();m.zoom(2.4);const b=count();m.zoom(2.15);
        return [a,b,count(),rooms.filter(inside).length];
    }""")
    assert counts[0]<counts[2] and counts[0]<=counts[1]<=counts[2]<=counts[3],counts
    shot('near')
    page.evaluate('campusMap.home()')
    page.click('#mobile-search')
    page.fill('#search-input','4009.1')
    page.locator('.search-hit').first.click()
    page.evaluate('campusMap.zoom(.28)')
    expect(page.locator('.room-number[text-decoration=underline]')).to_have_text('4009.1')
    page.click('#open-campus-scene')
    selected=opened('base')
    expect(selected.locator('.room-number[text-decoration=underline]')).to_have_text('4009.1')
    for key,label in (('entry','Главный корпус'),('court','Внутренний двор')):
        expect(selected.locator('#views-choice option[value="'+key+'"]')).to_have_text(label)
        selected.select_option('#views-choice',key)
        expect(selected.locator('canvas')).to_have_attribute('data-level','outside')
        shot('guest-'+key)
    close()
    page.evaluate('campusMap.home()')
    print('PASS all floors, progressive labels in a fixed corridor',counts,'search highlight in plan and model')
    page.click('[data-mode="3d"]')
    page.wait_for_function("campusMap.mode==='3d' && audit.draws>0")
    assert page.evaluate('!audit.aa[0] && campusMap.canvas.width*campusMap.canvas.height<=420000')
    page.click('#floor-btn')
    page.locator('#floor-menu [data-level="2"]').click()
    page.evaluate("campusMap.focus(60,9,'');campusMap.zoom(1.3)")
    original=page.evaluate("campusMap.detailPlan().pose")
    page.click('#open-campus-scene')
    app=opened('base')
    expect(app.locator('canvas')).to_have_attribute('data-level','2')
    assert 'связи' in page.inner_text('#campus-scene-status')
    app.locator('[data-section=outside]').click()
    expect(app.locator('canvas')).to_have_attribute('data-level','outside')
    shot('public')
    close()
    page.wait_for_function("campusMap.mode==='3d' && campusMap.level==='2'")
    after=page.evaluate("campusMap.detailPlan().pose")
    assert all(abs(after['target'][i]-original['target'][i])<.001 for i in [0,2])
    assert abs(after['span']-original['span'])<.01
    page.click('[data-mode=plan]')
    page.wait_for_function('audit.gl===0')
    print('PASS Android cold plan, optional 3D, no simultaneous renderers, floor/camera restoration')
    for mode,reason in [('503','503'),('401','истекло'),('403','доступа'),('410','снята'),
                        ('empty','не опубликовал'),('file404','404'),('file410','снята'),
                        ('bad','повреждён'),('truncated','не полностью'),('oversize','слишком большой')]:
        seen.clear()
        page.click('#open-campus-scene')
        public=opened('base')
        assert public.evaluate("audit.gl===1 && !audit.aa[0]")
        status=page.inner_text('#campus-scene-status')
        assert reason in status and 'private' not in status,(mode,status)
        if mode in ('401','403','410'):assert 'glb' not in seen and 'all' not in seen
        if mode=='file404':assert seen.count('glb')==1
        if mode=='503':shot('unavailable')
        close()
        page.wait_for_load_state('networkidle')
    print('PASS 401/403/410, 503, missing version, missing/revoked/corrupt/truncated/oversized GLB')
    if glb:
        mode='bad'
        page.click('#open-campus-scene')
        opened('base')
        mode='missing-index'
        seen.clear()
        page.click('#scene-action')
        app=opened(VERSION)
        assert seen==['level','all','glb'],seen
        assert app.evaluate("audit.gl===1 && !audit.aa[0] && audit.draws<200")
        assert app.locator('canvas').get_attribute('data-quality')=='compact'
        expect(page.locator('#scene-notice')).to_be_hidden()
        page.click('#scene-browser')
        assert page.evaluate('browserView')=='model'
        before=app.evaluate('audit.draws')
        app.evaluate('new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))')
        assert app.evaluate('audit.draws')==before
        shot('detail')
        for level in ('outside','1','2','3','4'):
            app.locator('[data-section="'+level+'"]').click()
            expect(app.locator('canvas')).to_have_attribute('data-level',level)
        if app.locator('#walk').is_visible():
            app.click('#walk')
            expect(app.locator('canvas')).to_have_attribute('data-inside','true')
            app.click('#walk')
            expect(app.locator('canvas')).to_have_attribute('data-inside','false')
        if app.locator('#draft-tag').is_visible():
            app.locator('#views-choice').select_option('draft-0')
            expect(app.locator('canvas')).to_have_attribute('data-study','room')
            shot('room')
            if app.locator('#draft-list button').count()>1:
                app.click('#draft-next')
                expect(app.locator('canvas')).to_have_attribute('data-study','hall')
                shot('corridor')
        app.locator('#views-choice').select_option('mural')
        expect(app.locator('canvas')).to_have_attribute('data-level','2')
        shot('mural')
        assert seen.count('glb')==1
        app.evaluate("document.querySelector('canvas').getContext('webgl2').getExtension('WEBGL_lose_context').loseContext()")
        fallback=opened('base')
        expect(fallback.locator('#light-plan')).to_be_visible()
        assert fallback.evaluate('audit.gl===0') and seen.count('glb')==1
        shot('lost')
        close()
        print('PASS retry without index, one compact GLB, consent-safe loss of WebGL context, fallback with no GL')
        mode='stale'
        seen.clear()
        page.click('#open-campus-scene')
        app=opened(VERSION)
        assert seen.count('old')==seen.count('glb')==1,seen
        mode='ready'
        page.evaluate("""()=>{
          Object.defineProperty(document,'hidden',{value:true,configurable:true});
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        expect(frame).to_have_count(0)
        page.evaluate("delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))")
        opened(VERSION)
        assert seen.count('glb')==2
        close()
        print('PASS version change during download, pause/revalidation after app switch')
        mode='query-drop'
        seen.clear()
        page.click('#open-campus-scene')
        opened(VERSION)
        assert 'all' in seen and seen.count('glb')==1
        close()
        print('PASS dropped floor index and idle viewer')
    page.evaluate("sessionStorage.setItem('rnimu:scene-loading:v1',String(Date.now()))")
    page.click('#open-campus-scene')
    app=opened('base')
    expect(app.locator('#light-plan')).to_be_visible()
    close()
    page.evaluate("window.member=false;document.dispatchEvent(new Event('atlas-signed-out'))")
    page.evaluate("""()=>{
      AtlasSession.canUseMiniApp=()=>true;
      window.originalLogin=AtlasSession.signIn;
      AtlasSession.signIn=(_view,{signal})=>new Promise(resolve=>{
        signal.addEventListener('abort',()=>{window.cancelled=true;resolve();});
      });
    }""")
    page.click('#open-campus-scene')
    expect(page.locator('#campus-scene-status')).to_have_text('Входим через Архо…')
    page.click('#scene-action')
    opened('base')
    assert page.evaluate('window.cancelled')
    close()
    page.evaluate("AtlasSession.canUseMiniApp=()=>false;AtlasSession.signIn=window.originalLogin")
    seen.clear()
    page.click('#open-campus-scene')
    app=opened('base')
    assert not seen and app.locator('#draft-tag').is_hidden()
    page.click('#scene-action')
    assert page.evaluate('window.asked')
    close()
    assert not errors,errors
    print('PASS re-entry after interrupted startup, guest isolation, explicit login')
    page.close()


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root',type=Path,default=HERE.parent)
    ap.add_argument('--glb',type=Path)
    ap.add_argument('--shots',type=Path)
    args=ap.parse_args()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'),
            args=['--no-sandbox','--disable-dev-shm-usage','--use-angle=swiftshader','--enable-unsafe-swiftshader'])
        try:
            run(browser,args.root,args.glb,args.shots)
        finally:
            browser.close()
