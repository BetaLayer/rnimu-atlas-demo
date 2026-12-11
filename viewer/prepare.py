"""Register the public room partitions on the actual structural slabs, in metres.

The original, already public map is the only source of facade triangles. No
participant data or server assets are needed to build the GitHub Pages map.
"""
import ast
import base64
import collections
import gzip
import json
from pathlib import Path
import re

import numpy as np
import shapely as shp
from shapely.affinity import scale

HERE = Path(__file__).resolve().parent
STEP = .02


def unpack():
    data = json.loads(gzip.decompress(base64.b64decode(json.loads((HERE / 'source-map.json').read_text()))))
    assert data['step'] == STEP
    return data


def parts(geometry):
    if geometry.is_empty:
        return
    if isinstance(geometry, shp.Polygon):
        yield geometry
    elif hasattr(geometry, 'geoms'):
        for sub in geometry.geoms:
            yield from parts(sub)


def quantized(g):
    return shp.set_precision(g, STEP).simplify(.00001, preserve_topology=True)


def partitions(path=HERE.parent / 'model/rnimu.forma'):
    rows = collections.defaultdict(list)
    for line in path.read_text().splitlines():
        match = re.match(r'^wall_([1-4])_\d+ = wall\((.*)\) \| group\(', line)
        if not match:
            continue
        outline, base, top, *voids = ast.literal_eval(match[2])
        assert base == 5 * int(match[1]) - 4 and 1 < top - base < 1.3
        poly = shp.Polygon(outline, voids[0] if voids else [])
        assert poly.is_valid
        rows[match[1]].append(scale(poly, 1, -1, origin=(0, 0)))
    assert set(rows) == set('1234')
    return rows


def extract(source):
    triangles = np.asarray(source['p']).reshape(-1, 3)[np.asarray(source['i']).reshape(-1, 3)]
    return triangles * STEP


def footprint(triangles):
    planar = shp.polygons(triangles[:, :, [0, 2]])
    return quantized(shp.union_all(planar[shp.area(planar) > .000001]))


def register(data):
    outside = data['levels']['outside']
    mesh = next(g for g in outside['groups'] if g['kind'] == 'architecture')
    triangles, colors = extract(mesh), np.array(mesh['c'])
    plans = partitions()
    slab = colors == data['palette'].index('#b4b8b4')
    facade = colors == data['palette'].index('#e9e7dc')
    lo, hi = triangles[:, :, 1].min(1), triangles[:, :, 1].max(1)
    for n in '1234':
        level = data['levels'][n]
        base = level['y']
        # Work from the physical slab, not the rectangular bounds of the PDF.
        # Its voids include the five courtyards and the double-height gallery.
        floor = footprint(triangles[slab & (lo == base) & (hi == base)])
        shell = footprint(triangles[facade & (lo >= base) & (hi <= base+4)])
        assert floor.area > 10000 and shell.area > 1000
        allowed = floor - shell
        if n == '2':
            # Raised stone floor and walls are part of the measured gallery.
            allowed = allowed - shp.box(95, 0, 146, 11)
        # Keep the measured plan positions. Remove coincident exterior strokes,
        # without stretching the room grid to fit a simplified outside box.
        strokes = quantized(shp.union_all(plans[n]))
        walls = quantized(strokes & allowed)
        assert walls.is_valid and walls.area > 300
        assert (walls - allowed).area < .001
        assert (shell & walls).area < .001
        yield n, floor, shell, walls


class Mesh:
    def __init__(self, kind):
        self.kind, self.vertices, self.faces = kind, {}, []

    def facet(self, a, b, c):
        for point in (a, b, c):
            p = tuple(round(v / STEP) for v in point)
            self.faces.append(self.vertices.setdefault(p, len(self.vertices)))

    def cap(self, shape, y):
        for tri in shp.constrained_delaunay_triangles(shape).geoms:
            pts = [(x, y, z) for x, z in list(tri.exterior.coords)[:3]]
            if tri.exterior.is_ccw:
                pts.reverse()
            self.facet(*pts)

    def partition(self, walls, y):
        self.cap(walls, y + 4)
        for poly in parts(walls):
            for ring in [poly.exterior, *poly.interiors]:
                vertices = list(ring.coords)
                for (x, z), (u, v) in zip(vertices, vertices[1:]):
                    a, b, c, d = (x, y, z), (u, y, v), (u, y+4, v), (x, y+4, z)
                    self.facet(a, d, c)
                    self.facet(a, c, b)

    def result(self):
        return dict(kind=self.kind, p=[v for p in self.vertices for v in p], i=self.faces)


def ring(coords):
    return [[round(x, 2), round(z, 2)] for x, z in list(coords)[:-1]]


def prepare():
    data = unpack()
    for n, floor, shell, walls in register(data):
        layer = data['levels'][n]
        base = layer['y']
        surface, interior, border = Mesh('floor'), Mesh('partition'), Mesh('rim')
        surface.cap(floor, base)
        if n == '2':
            # Preserve the steps and raised floor at y = 7.6 m.
            old = next(m for m in layer['groups'] if m['kind'] == 'floor')
            for triangle in extract(old):
                if triangle[:, 1].min() > base + .2:
                    surface.facet(*triangle)
        interior.partition(walls, base)
        border.cap(shell, base + 4)
        layer['shell'] = [dict(outline=ring(p.exterior.coords),
                               holes=[ring(r.coords) for r in p.interiors]) for p in parts(shell)]
        layer['terrain'] = [dict(kind='floor', outline=ring(p.exterior.coords),
                                 holes=[ring(r.coords) for r in p.interiors]) for p in parts(floor)]
        layer['groups'] = [surface.result(), interior.result(), border.result()] + [
            g for g in layer['groups'] if g['kind'] == 'landmark']
        print('Floor', n, 'slab', round(floor.area, 1), 'm², partition footprint', round(walls.area, 1),
              'm², pieces', sum(1 for _ in parts(walls)))
    # Only the teaching building is sectioned. Library, trees and tower stay whole.
    site = data['levels']['outside']
    mesh = next(g for g in site['groups'] if g['kind'] == 'architecture')
    v = extract(mesh)
    centre = v[:, :, 2].mean(1)
    main = (centre > -6) & (centre < 88)
    site['groups'] = []
    for kind, keep in [('architecture', main), ('context', ~main)]:
        indices = np.asarray(mesh['i']).reshape(-1, 3)[keep]
        used, inv = np.unique(indices.ravel(), return_inverse=True)
        site['groups'].append(dict(kind=kind, p=np.asarray(mesh['p']).reshape(-1, 3)[used].ravel().tolist(),
                                   i=inv.ravel().tolist(), c=np.asarray(mesh['c'])[keep].tolist()))
    encoded = gzip.compress(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode(), mtime=0)
    (HERE / 'geometry-payload.json').write_text(json.dumps(base64.b64encode(encoded).decode()))


if __name__ == '__main__':
    prepare()
