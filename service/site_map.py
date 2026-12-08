"""Model-space map and conservative camera-station coverage (all distances in metres)."""
from collections import Counter
import json
import math
from pathlib import Path

_DATA=json.loads((Path(__file__).parent/'geo'/'campus.json').read_text(encoding="utf-8"))
_LAYERS={layer['id']:layer for layer in _DATA['layers']}
# Candidate rays are an implementation detail of /coverage; /map exposes just the base.
_MAP={**_DATA,'layers':[{k:v for k,v in layer.items() if k!='views'} for layer in _DATA['layers']]}

def get_map():
    return _MAP

def in_ring(x,z,ring):
    inside=False
    a=ring[-1]
    for b in ring:
        if (a[1]>z)!=(b[1]>z) and x<(b[0]-a[0])*(z-a[1])/(b[1]-a[1])+a[0]:
            inside=not inside
        a=b
    return inside

def position_allowed(level,x,z):
    layer=_LAYERS.get(str(level))
    if not layer or not (math.isfinite(x) and math.isfinite(z)):return False
    x0,z0,x1,z1=layer['bounds']
    if not(x0<=x<=x1 and z0<=z<=z1):return False
    exterior=layer['id']=='outside'
    kind='building' if exterior else 'floor'
    covered=any(f['kind']==kind and in_ring(x,z,f['outline']) and
                not any(in_ring(x,z,h) for h in f.get('holes',[])) for f in layer['features'])
    return not covered if exterior else covered

def angle(u,v):
    # Unitless cosine angle between two rays. Opposite directions remain distinct.
    return abs(math.degrees(math.atan2(u[0]*v[1]-u[1]*v[0],u[0]*v[0]+u[1]*v[1])))

def records(level,rows):
    for row in rows:
        if row.get('status')!='verified' or str(row.get('verified_level'))!=level:continue
        pos=tuple(row.get('verified_'+field) for field in ('x','z','target_x','target_z'))
        if not all(isinstance(v,(int,float)) and math.isfinite(v) for v in pos):continue
        actor=row.get('contributor_hash')
        family=row.get('family') or row.get('sha256')
        if not actor or not family:continue
        x,z,tx,tz=pos
        if math.dist((x,z),(tx,tz))<.2: continue
        quality=float(row.get('quality') if row.get('quality') is not None else .75)
        if not math.isfinite(quality) or quality<.22:continue
        yield ((x,z),(tx,tz),min(1.0,quality),actor,family,str(row.get('id','')))

def score(view,shots,outdoor):
    camera=(view['x'],view['z']); target=(view['target_x'],view['target_z'])
    radius=24 if outdoor else 8
    target_radius=13 if outdoor else 5
    separation=2 if outdoor else .8
    ideal=(camera[0]-target[0],camera[1]-target[1])
    options=[]
    for pos,aim,quality,actor,family,uid in shots:
        distance=math.dist(camera,pos)
        if distance>radius or math.dist(target,aim)>target_radius:continue
        ray=(target[0]-pos[0],target[1]-pos[1])
        heading=(aim[0]-pos[0],aim[1]-pos[1])
        if math.hypot(*ray)<.4 or angle(ray,heading)>28:continue
        if angle(ideal,(-ray[0],-ray[1]))>57:continue
        value=quality*(1-.36*distance/radius)*(1-.20*angle(ray,heading)/28)
        options.append((value,uid,pos,ray,actor,family))
    actors,families=set(),set()
    selected=[]
    for value,uid,pos,ray,actor,family in sorted(options,key=lambda o:(-o[0],o[1])):
        if actor in actors or family in families:continue
        if any(math.dist(pos,p)<separation or angle(ray,r)<7 for _,p,r in selected):continue
        actors.add(actor);families.add(family)
        selected.append((value,pos,ray))
        if len(selected)==3:break
    count=len(selected)
    spread=max((angle(a[2],b[2]) for a in selected for b in selected),default=0)
    prior=view['prior']
    support=sum(v for v,_,_ in selected)/2.45
    # A single optical centre cannot triangulate depth even if a large number of people submit it.
    if count<2: support=min(support,.31)
    enough=count>=3 and spread>=15 and support>=.75
    state='covered' if enough else 'partial' if count else 'needed'
    priority=0.0 if enough else max(.15,1-prior-min(.78,support))
    if enough:reason='Есть три независимых подтверждённых ракурса с разносом камер.'
    elif count:reason='Нужен подтверждённый снимок этой поверхности с другой позиции.'
    elif prior:reason='Поверхность есть в архивных источниках. Нужен привязанный кадр с этой стороны.'
    else:reason='Для этой поверхности и направления пока нет подтверждённых снимков.'
    return {k:view[k] for k in ('id','label','x','z','target_x','target_z')} | {
        'priority':round(priority,3),'state':state,'count':count,'reason':reason,
        'angular_spread_deg':round(spread,1),'archive_evidence':bool(prior)}

def coverage(level,rows):
    from probabilistic_coverage import evaluate
    from coverage_field import field, diversify
    level=str(level); layer=_LAYERS[level]
    rows=list(rows)
    shots=list(records(level,rows))
    cells=[]
    estimates=evaluate(layer,rows,position_allowed)
    estimates["field"] = field(layer, rows, position_allowed)
    estimates["recommendations"] = diversify(layer, estimates["field"], estimates["recommendations"])
    surfaces={s['id']:s for s in estimates['surfaces']}
    for view in layer['views']:
        surface=surfaces.get(view['id'])
        cell=score(view,[] if surface else shots,level=='outside')
        cells.append(cell)
        cell['surface_id']=surface['id'] if surface else None
        cell['p_need']=surface['p_need'] if surface else None
        if surface:
            cell.update(camera_y=surface['camera_y'],target_y=surface['target_y'],
                        mapped_target_x=surface['x'],mapped_target_z=surface['z'])
            # Catalogue stations use the same occlusion, elevation and independence checks as the overlay.
            if surface['independent_views']:
                cell.update(count=surface['independent_views'], state=surface['state'],
                            angular_spread_deg=surface['angular_spread_deg'])
                cell['priority'] = 0 if surface['state'] == 'covered' else round((surface['p_need'] + surface['p_unseen']) / 2, 3)
                cell['reason'] = ('Есть независимые ракурсы для оценки глубины.' if surface['state'] == 'covered'
                                  else 'Нужен подтверждённый снимок этой поверхности с другой позиции.')
    counts=Counter(r['status'] for r in rows if str(r.get('verified_level') if r.get('status')=='verified' else r.get('level'))==level)
    return {'level':level,'cell_size':24 if level=='outside' else 8,
            **estimates,'cells':sorted(cells,key=lambda v:(-v['priority'],v['id'])),
            'counts':{'total':sum(counts.values()),**{s:counts[s] for s in ('verified','review','unverified','duplicate','rejected')}}}
