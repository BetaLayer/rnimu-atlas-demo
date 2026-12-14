"""Browser regression tests for one retained campus. No uploads or live credentials.

Use --glb to exercise the sandbox with an authorized local campus GLB.
"""
from argparse import ArgumentParser
from pathlib import Path
import math
import os
import shutil
from urllib.parse import urlparse, parse_qs

from playwright.sync_api import sync_playwright, expect

HERE = Path(__file__).resolve().parent
VERSION = 'b' * 64
URL = 'https://campus.test/'
MOCK = """window.AtlasSession={
  ready:Promise.resolve(), consumeIntent:()=>null,
  isSignedIn:()=>window.member===true,
  signIn:async()=>{ window.asked=true; },
  fetch:(...args)=>fetch(...args)
};"""


def check(browser, root, glb, fallback):
    errors, scenes = [], []
    page=browser.new_page(viewport={'width':960,'height':650},reduced_motion='reduce')
    page.set_default_timeout(45000)
    page.on('pageerror',lambda e: errors.append(str(e)))
    page.on('console',lambda m:errors.append(m.text[:200]) if 'Shader Error' in m.text else None)

    def serve(route):
        url=urlparse(route.request.url)
        path=url.path
        if url.hostname != 'campus.test' or route.request.method != 'GET':
            errors.append('unexpected network request')
            route.abort()
        elif path == '/atlas-session.js':
            route.fulfill(content_type='application/javascript', body=MOCK)
        elif path == '/api/model/scene.glb':
            assert parse_qs(url.query)['version']==[VERSION]
            scenes.append(VERSION)
            route.fulfill(path=glb,content_type='model/gltf-binary')
        elif path == '/api/model':
            route.fulfill(json={'level':parse_qs(url.query).get('level',[None])[0],'version':VERSION,
                'status':'baseline','voxels':[]})
        elif path.startswith('/api/'):
            route.fulfill(json={})
        elif path in ('/','/atlas-profile.js'):
            route.fulfill(path=root / (path.lstrip('/') or 'index.html'))
        else:
            route.fulfill(status=404,body='')

    page.route('**/*',serve)
    page.goto(URL)
    page.wait_for_function('window.campusMap')
    assert page.evaluate('!!campusMap.fallback')==fallback
    page.locator('#open-campus-scene').click()
    # Guests may inspect the existing public plan in the sandbox. Access to
    # the private GLB and the sketches still requires a separate member grant.
    iframe=page.locator('#campus-scene-host iframe')
    expect(iframe).to_have_attribute('data-rendered','base',timeout=20000)
    assert not page.evaluate('!!window.asked')
    if not fallback:
        page.locator('#scene-action').click()
        assert page.evaluate('window.asked')
    else:
        expect(page.frame_locator('#campus-scene-host iframe').locator('#light-plan')).to_be_visible()
    page.locator('#close-campus-scene').click()
    expect(iframe).to_have_count(0)
    assert not scenes
    labels=page.locator('#map-canvas-container .room-number')
    assert 0<labels.count()<80
    assert labels.count()==page.locator('#map-canvas-container .room-number:visible').count()
    page.evaluate("campusMap.focus(60,31,'');campusMap.zoom(1.09)")
    if fallback:
        def transform():
            return page.locator('#map-canvas-container g[transform^=translate]').first.get_attribute('transform')
        old=transform()
        page.locator('#street-view').click()
        assert old==transform()
        page.locator('#floor-btn').click()
        page.locator('[data-level="2"]').click()
        assert transform()==old
        page.evaluate("document.dispatchEvent(new CustomEvent('campus-level',{detail:'outside'}))")
        assert page.evaluate("campusMap.level==='outside' && campusMap.lastFloor==='2'")
        assert not errors,errors
        print('PASS 2D fallback, public guest gate, retained pan and zoom')
        return
    page.evaluate("""() => {
      const m=campusMap;
      window.baseline=[m.scene,m.model,m.camera,m.controls,m.main,...Array.from(m.section.floors.values(),f=>f.partition)];
      window.offset=()=>[m.camera.zoom,m.camera.top,m.controls.target.x,m.controls.target.z,
        ...m.camera.position.clone().sub(m.controls.target).toArray()];
      window.pin=(x,y,z)=>{
        const m=campusMap,p=m.project(x,y,z),r=m.canvas.getBoundingClientRect();
        return [r.left+p.x,r.top+p.y];
      };
      window.kept=()=>baseline.every((v,i)=>v===[m.scene,m.model,m.camera,m.controls,m.main,
        ...Array.from(m.section.floors.values(),f=>f.partition)][i]);
    }""")
    start=page.evaluate('offset()')
    for level in ['outside','1','2','3','4','outside']:
        page.evaluate("id=>document.querySelector('[data-level=\u0022'+id+'\u0022]').click()",level)
        actual=page.evaluate('offset()')
        assert all(math.isclose(a,b,abs_tol=1e-6) for a,b in zip(start,actual)),(level,actual,start)
        assert page.evaluate("""id=>{const m=campusMap;return kept() && m.level===id &&
          m.section.floors.size===4 && m.section.height===m.section.limit(id) &&
          m.section.slope===0 && m.main.visible && m.site.visible &&
          (id==='outside' || m.section.floors.get(id).group.visible);
        }""",level)
    page.mouse.click(*page.evaluate('pin(60,21,8)'))
    assert page.evaluate('campusMap.level')=='4'
    page.mouse.click(*page.evaluate('pin(44,0,36)'))
    assert page.evaluate('campusMap.level')=='outside'
    page.evaluate("""()=>{
      const m=campusMap;
      document.querySelector('[data-level="2"]').click();
      document.querySelector('[data-mode=plan]').click();
      window.picks=[];
      document.addEventListener('campus-pick',e=>picks.push(e.detail));
      m.setStep('camera');
    }""")
    page.mouse.click(*page.evaluate('pin(59,6,9)'))
    p=page.evaluate('picks[0]')
    assert p and abs(p['y']-7.6)<.005 and abs(p['x']-59)<.06 and abs(p['z']-9)<.06,p
    page.mouse.click(*page.evaluate('pin(44,0,36)'))
    assert page.evaluate("campusMap.level==='2' && picks.length===1")
    page.evaluate("campusMap.setStep('target')")
    page.mouse.click(*page.evaluate('pin(57,6,9)'))
    assert page.evaluate("picks.length===2 && picks[1].y>=6 && picks[1].y<8")
    page.evaluate("""() => {
      campusMap.setStep(null);
      document.querySelector('[data-mode="3d"]').click();
    }""")
    page.emulate_media(reduced_motion='no-preference')
    # Simulate one second between frames. A missed first frame must never
    # collapse the entire transition into an instantaneous floor swap.
    delayed=page.evaluate("""()=>{
      const raf=window.requestAnimationFrame, heights=[];
      let cb=null, now=performance.now();
      const section={height:7.98, slope:0, frame:0, limit:()=>26, apply:h=>heights.push(h)};
      try {
        window.requestAnimationFrame=f=>{cb=f;return 1};
        campusMap.section.move.call(section,'outside',()=>{});
        for(let i=0;section.frame && i<12;i++) cb(now+=1000);
      } finally {window.requestAnimationFrame=raf}
      return heights;
    }""")
    assert len(delayed)>=7 and delayed[0]==7.98 and delayed[-1]==26 and delayed==sorted(delayed),delayed
    page.evaluate("""()=>{
      window.cuts=[];
      const s=campusMap.section, apply=s.apply.bind(s);
      s.apply=(h,t)=>{cuts.push(h);apply(h,t)};
      document.querySelector('#street-view').click();
    }""")
    page.wait_for_function('!campusMap.section.frame')
    assert page.evaluate('cuts.length>2 && cuts[0]===7.98 && cuts.at(-1)===26 && cuts.every((v,i)=>!i||v>=cuts[i-1])'),page.evaluate('cuts')
    page.evaluate("""()=>{
      for(const id of ['2','4','outside','1','3']) document.querySelector('[data-level="'+id+'"]').click();
    }""")
    page.wait_for_function('!campusMap.section.frame')
    assert page.evaluate("kept() && campusMap.level==='3' && campusMap.section.height===12.22 && !campusMap.section.slope")
    page.emulate_media(reduced_motion='reduce')
    print('PASS shared building, retained camera, direct entry/exit, pins, clipping, rapid changes, reduced motion')
    if glb:
        page.evaluate('window.member=true')
        page.locator('#open-campus-scene').click()
        frame=page.locator('#campus-scene-host iframe')
        expect(frame).to_have_attribute('data-rendered',VERSION,timeout=45000)
        assert frame.get_attribute('sandbox')=='allow-scripts'
        viewer=page.frame_locator('#campus-scene-host iframe')
        canvas=viewer.locator('canvas')
        expect(canvas).to_have_attribute('data-level','3')
        for n in ('outside','4','2','1','outside'):
            viewer.locator('[data-section="'+n+'"]').click()
            expect(canvas).to_have_attribute('data-level',n)
        assert len(scenes)==1
        if viewer.locator('#walk').is_visible():
            viewer.locator('#walk').click()
            expect(canvas).to_have_attribute('data-inside','true')
            viewer.locator('#walk').click()
            expect(canvas).to_have_attribute('data-inside','false')
            print('PASS courtyard doorway in both directions')
        if viewer.locator('#draft-tag').is_visible():
            viewer.locator('#draft-tag').click()
            expect(viewer.locator('#draft-panel')).to_be_visible()
            viewer.locator('#show-drafts').uncheck()
            expect(viewer.locator('#draft-pin')).to_be_hidden()
            viewer.locator('#show-drafts').check()
            viewer.locator('#draft-list button').first.click()
            assert canvas.get_attribute('data-study') in ('room','hall')
            current=canvas.get_attribute('data-study')
            if viewer.locator('#draft-list button').count()==2:
                viewer.locator('#draft-next').click()
                assert canvas.get_attribute('data-study')!=current
                viewer.locator('#draft-next').click()
                expect(canvas).to_have_attribute('data-study',current)
            expect(viewer.locator('#walk')).to_be_hidden()
            viewer.locator('#draft-tag').click()
            expect(viewer.locator('#draft-photo')).to_be_visible()
            expect(viewer.locator('#draft-export')).to_be_hidden()
            viewer.locator('#draft-close').click()
            assert len(scenes)==1
            print('PASS optional interiors, layer toggle, one GLB, provisional status')
        else:
            expect(viewer.locator('#draft-pin')).to_be_hidden()
            expect(viewer.locator('#draft-next')).to_be_hidden()
        viewer.locator('#views-choice').select_option('mural')
        expect(canvas).to_have_attribute('data-level','2')
        assert len(scenes)==1
        page.evaluate("window.member=false;document.dispatchEvent(new Event('atlas-signed-out'))")
        expect(frame).to_have_count(0)
        page.locator('#close-campus-scene').click()
        assert page.evaluate("kept() && campusMap.level==='3'")
        print('PASS sandbox, one authorized GLB, member logout, current floor kept')
        if len(scenes)==1 and b'campusDrafts' in glb.read_bytes():
            page.evaluate("window.member=true")
            page.locator('#open-campus-scene').click()
            expect(frame).to_have_attribute('data-rendered',VERSION,timeout=45000)
            # Ignore a message from outside the active sandbox.
            page.evaluate("window.postMessage({type:'campus-photo-request',level:'2',near:[30,30]},'*')")
            viewer.locator('#views-choice').select_option('draft-0')
            viewer.locator('#draft-tag').click()
            viewer.locator('#draft-correct').click()
            level,number=page.evaluate("""()=>{
                const r=campusMap.detailPlan().levels['2'].rooms;
                return ['2', r.find(a=>r.filter(b=>a[2]===b[2]).length===1)[2]];
            }""")
            viewer.locator('#revision-floor').select_option(level)
            viewer.locator('#revision-room').fill('??')
            viewer.locator('#revision-go').click()
            expect(viewer.locator('#revision')).to_be_visible()
            viewer.locator('#revision-room').fill(number)
            viewer.locator('#revision-go').click()
            expect(canvas).to_have_attribute('data-level',level)
            expect(viewer.locator('#draft-pin')).to_be_visible()
            viewer.locator('#draft-tag').click()
            viewer.locator('#draft-photo').click()
            expect(frame).to_have_count(0)
            assert page.evaluate("""campusMap.level==='2' && campusMap.step==='camera'
                && !campusMap.selection.camera && !campusMap.selection.target
                && !document.getElementById('share-consent').checked
                && !document.getElementById('flow-file').files.length""")
            page.locator('#flow-close').click()
            print('PASS location correction, alternate floor, no fabricated camera or automatic upload')
            page.goto(URL+'?view=photos')
            expect(page.locator('#scene-enter')).to_be_visible(timeout=15000)
            assert not page.evaluate('window.asked || false') and len(scenes)==2
            page.locator('#close-campus-scene').click()
            page.add_init_script('window.member=true')
            page.goto(URL+'?view=photos')
            expect(frame).to_have_attribute('data-rendered',VERSION,timeout=45000)
            expect(canvas).to_have_attribute('data-study',current)
            assert len(scenes)==3
            page.locator('#close-campus-scene').click()
            print('PASS direct link, guest gesture required, authorized landing in the study')


    for width in (320,375,390,430,810,1280):
        page.set_viewport_size(dict(width=width,height=750))
        assert page.evaluate("""()=>{
          const a=document.querySelector('.floor-control').getBoundingClientRect();
          const b=document.querySelector('.switch-view').getBoundingClientRect();
          return a.right<=b.left && a.left>=1 && b.right<=innerWidth && document.documentElement.scrollWidth<=innerWidth;
        }"""),width
    assert not errors,errors
    print('PASS header and viewport at six widths')


if __name__=='__main__':
    parser=ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=HERE.parent)
    parser.add_argument('--glb',type=Path)
    args=parser.parse_args()
    with sync_playwright() as pw:
        for fallback in (False,True):
            flags=['--no-sandbox','--disable-dev-shm-usage']+(['--disable-webgl'] if fallback else
                      ['--use-angle=swiftshader','--enable-unsafe-swiftshader'])
            browser=pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'),args=flags)
            try:
                check(browser,args.root,args.glb,fallback)
            finally:
                browser.close()
