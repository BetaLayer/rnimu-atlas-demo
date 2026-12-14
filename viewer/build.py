"""Rebundle the map and the isolated GLB viewer without replacing deployment configuration."""
import argparse
import json
from pathlib import Path
import re
import subprocess

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent


def bundle(name):
    target = HERE / (name + '.bundle.js')
    subprocess.run([str(HERE / 'node_modules/.bin/esbuild'), name+'.js', '--bundle', '--minify',
                    '--charset=utf8', '--format=iife', '--outfile='+str(target)], cwd=HERE, check=True)
    js = target.read_text().strip()
    assert '</script' not in js.lower()
    return js


def once(s, old, new):
    if s.count(old) != 1:
        raise ValueError(f'Cannot identify unique insertion point {old[:80]}')
    return s.replace(old, new)


def controls(s):
    css = (HERE / 'section.css').read_text().strip()
    tag = '<style id="campus-section-style">'
    rules = tag + '\n' + css + '\n</style>'
    if tag in s:
        i = s.index(tag)
        return s[:i] + rules + s[s.index('</style>', i)+8:]
    # Upgrade legacy participant shells as well as the public interface.
    s = once(s, '</head>', rules + '\n</head>')
    s = once(s,'<div class="floor-control">','''<div class="floor-control" role="group" aria-label="Разрез здания">
        <button type="button" id="street-view" aria-pressed="false" title="Показать здание целиком. Нажмите на корпус, чтобы открыть этаж."><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 21h18M5 21V8l7-5 7 5v13M10 21v-6h4v6M9 10h.5m5 0h.5"/></svg>Улица</button>''')
    s = once(s, "    if ($('osm-credit')) $('osm-credit').hidden = state.level!=='outside';", """    if ($('osm-credit')) $('osm-credit').hidden = false;
    const outside = state.level === 'outside';
    $('street-view').setAttribute('aria-pressed',String(outside));
    floorButton.classList.toggle('is-active', !outside);
    if(outside) $('current-floor').textContent = levelName(window.campusMap?.lastFloor || '4');
    floorButton.title = outside ? 'Выбрать этаж учебного корпуса' : 'Изменить высоту разреза';
    floorButton.setAttribute('aria-label', floorButton.title + '. ' + levelName(state.level));""")
    s = once(s, "  floorButton.setAttribute('aria-controls','floor-menu');", """  document.addEventListener('campus-level', event => {
    if (!state.stage && !state.busy && !activeRecommendation &&
        ['outside','1','2','3','4'].includes(event.detail)) changeFloor(event.detail);
  });
  listen('street-view','click',()=>{closeSearch();changeFloor('outside');});
  floorButton.setAttribute('aria-controls','floor-menu');""")
    s = s.replace('>Модель вуза</button>', '>Модель<span class="scene-extra"> вуза</span></button>')
    return s


def update(path, script, detail=None):
    original = path.read_text()
    s = controls(original)
    blocks = [m for m in re.finditer(r'<script>(.*?)</script>', s, re.S)
              if 'campus-ready' in m[1] and 'fallback-unseen' in m[1] and 'frame.srcdoc = ' not in m[1]]
    if len(blocks) != 1:
        raise ValueError(f'Expected the inline application at {path}, got {len(blocks)}')
    block = blocks[0]
    s = s[:block.start(1)] + script + s[block.end(1):]
    if detail and 'frame.srcdoc = ' in s:
        shell = (HERE / 'scene-shell.html').read_text().strip()
        i = s.index('<dialog id="campus-scene"')
        s = s[:i] + shell + s[s.index('</style>', i)+8:]
        begin, end = '  // BEGIN SCENE HOST', '  // END SCENE HOST'
        if begin not in s:
            i = s.index('  const sceneDialog = ')
            j = s.index('  async function refreshCoverage(', i)
            s = s[:i] + begin + '\n' + end + '\n\n' + s[j:]
        controller = once((HERE / 'scene-host.js').read_text(), '/* VIEWER_DOCUMENT */',
                          json.dumps(detail,ensure_ascii=False).replace('<',r'\u003c'))
        s = s[:s.index(begin)] + begin + '\n' + controller + s[s.index(end):]
        starter = "    if (window.campusMap.mode === 'plan') state.mode = 'plan';"
        if starter not in s:
            s = once(s, '    mapInitialized=true;', '    mapInitialized=true;\n' + starter)
    if s != original:
        path.write_text(s)
    print(path, 'updated' if s!=original else 'unchanged')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('paths',nargs='*',type=Path)
    args = p.parse_args()
    script = bundle('map-source')
    detail = None
    if (HERE / 'detailed.js').exists():
        detail = once((HERE / 'detailed.html').read_text(),'/* VIEWER */',bundle('detailed'))
    for path in args.paths or [PROJECT / 'index.html', PROJECT / 'service/static/participant-atlas.html']:
        update(path,script,detail)
