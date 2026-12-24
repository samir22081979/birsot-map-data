#!/usr/bin/env python3
"""Turn OpenStreetMap extracts into small map squares for Birsot's "What's nearby" distances.

Input : GeoJSON sequences made by `osmium export` (one per region) + Geofabrik .poly region outlines.
Output: site/index.json and three sets of squares the app loads around a plot:
  f/X_Y.json  0.05° squares: every public road (for "nearest road")
  c/X_Y.json  0.25° squares: main roads, power lines, gas pipes, water (shapes simplified to ~5 m)
  p/X_Y.json  1°   squares: villages, towns, schools, clinics, shops (one point each)
  s/X_Y.json  2°   squares, whole world: sea coast lines from Natural Earth (public domain, 1:10m), for "distance to the sea"
Coordinates are stored as integers (degrees × 1e5, about 1 m), lines delta-encoded.
Data © OpenStreetMap contributors, available under the Open Database License (ODbL).
Coast: Natural Earth (naturalearthdata.com), public domain; stored as degrees × 1e4 (about 10 m), delta-encoded.
"""
import json, math, os, re, sys, glob, datetime, shutil, subprocess

FINE, COARSE, PTS, SEA = 0.05, 0.25, 1.0, 2.0
MAIN = r'^(motorway|trunk|primary|secondary|tertiary)$'
ROAD = r'^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street|motorway_link|trunk_link|primary_link|secondary_link|tertiary_link)$'
Q = 1e5


def classify(g):
    out, h = [], g.get('highway', '')
    if re.match(ROAD, h):
        out.append('road')
        if re.match(MAIN, h): out.append('main')
    if re.match(r'^(line|minor_line|cable)$', g.get('power', '')): out.append('power')
    if 'gas' in g.get('substance', '') and (g.get('man_made') == 'pipeline' or g.get('pipeline')): out.append('gas')
    if re.match(r'^(river|stream|canal)$', g.get('waterway', '')) or g.get('natural') in ('water', 'coastline'): out.append('water')
    if re.match(r'^(school|kindergarten)$', g.get('amenity', '')): out.append('school')
    if re.match(r'^(hospital|clinic|doctors)$', g.get('amenity', '')) or re.match(r'^(hospital|clinic|centre|doctor)$', g.get('healthcare', '')): out.append('health')
    if re.match(r'^(supermarket|convenience|general|grocery)$', g.get('shop', '')): out.append('shop')
    if re.match(r'^(village|town|city|hamlet|suburb)$', g.get('place', '')): out.append('village')
    if re.match(r'^(town|city)$', g.get('place', '')): out.append('town')
    return out


def extra(k, g):
    """Small facts shown under a distance: name, road surface, voltage, kind of water."""
    e = {}
    for key, short in (('name', 'n'), ('name:en', 'ne'), ('name:ru', 'nr'), ('name:az', 'na'), ('name:ka', 'nk')):
        v = g.get(key)
        if v and (short == 'n' or v != g.get('name')): e[short] = v[:80]
    if not e.get('n') and g.get('ref'): e['n'] = g['ref'][:40]
    if k in ('road', 'main'):
        s = g.get('surface', '')
        if re.match(r'^(asphalt|paved|concrete|concrete:plates|paving_stones|sett|chipseal)$', s): e['p'] = 1
        elif re.match(r'^(unpaved|gravel|dirt|ground|compacted|earth|sand|fine_gravel|grass|mud)$', s): e['p'] = -1
    if k == 'power':
        try:
            v = round(float(str(g.get('voltage', '')).split(';')[0]) / 1000)
            if v > 0: e['v'] = v
        except ValueError: pass
    if k == 'water':
        e['w'] = 'Sea' if g.get('natural') == 'coastline' else {'river': 'River', 'stream': 'Stream', 'canal': 'Canal'}.get(g.get('waterway', ''), 'Reservoir' if g.get('water') == 'reservoir' else 'Lake')
    return e


def simplify(pts, tol):
    """Douglas-Peucker in a flat metre grid (tol in metres)."""
    if len(pts) < 3 or tol <= 0: return pts
    lat0 = pts[0][1]; kx = math.cos(math.radians(lat0)) * 111320; ky = 110540
    P = [(p[0] * kx, p[1] * ky) for p in pts]
    keep = [False] * len(pts); keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = P[a]; bx, by = P[b]; dx, dy = bx - ax, by - ay; L = dx * dx + dy * dy
        best, bi = -1, -1
        for i in range(a + 1, b):
            px, py = P[i]
            t = ((px - ax) * dx + (py - ay) * dy) / L if L else 0
            t = max(0, min(1, t))
            d = math.hypot(px - ax - t * dx, py - ay - t * dy)
            if d > best: best, bi = d, i
        if best > tol:
            keep[bi] = True; stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(pts, keep) if k]


def lines_of(geom):
    t, c = geom['type'], geom['coordinates']
    if t == 'LineString': return [c]
    if t == 'MultiLineString': return c
    if t == 'Polygon': return c                       # outline rings, so the edge of a lake counts
    if t == 'MultiPolygon': return [r for poly in c for r in poly]
    return []


def point_of(geom):
    t, c = geom['type'], geom['coordinates']
    if t == 'Point': return c
    ring = lines_of(geom)
    if not ring or not ring[0]: return None
    r = ring[0]
    return [sum(p[0] for p in r) / len(r), sum(p[1] for p in r) / len(r)]


def cells(lng0, lat0, lng1, lat1, size):
    for ix in range(math.floor(min(lng0, lng1) / size), math.floor(max(lng0, lng1) / size) + 1):
        for iy in range(math.floor(min(lat0, lat1) / size), math.floor(max(lat0, lat1) / size) + 1):
            yield ix, iy


def add_line(out, layer, size, k, e, coords):
    """Cut a line into the squares it passes through (each piece keeps whole segments)."""
    runs = {}                                         # cell -> list of runs, each a list of points
    last = {}                                         # cell -> index of the last segment added
    for i in range(len(coords) - 1):
        a, b = coords[i], coords[i + 1]
        for c in cells(a[0], a[1], b[0], b[1], size):
            if last.get(c) == i - 1: runs[c][-1].append(b)
            else: runs.setdefault(c, []).append([a, b])
            last[c] = i
    for c, rs in runs.items():
        for r in rs:
            flat, px, py = [], 0, 0
            for p in r:
                x, y = round(p[0] * Q), round(p[1] * Q)
                flat += [x - px, y - py]; px, py = x, y
            out.write(f'{layer}/{c[0]}_{c[1]}\t' + json.dumps(dict(k=k, g=flat, **e), ensure_ascii=False, separators=(',', ':')) + '\n')


def read_poly(path):
    """Geofabrik .poly outline -> list of outer rings [[lng, lat], ...] (holes are ignored).
    Format: a name line, then sections ("id" line, coordinate lines, "END"; "!id" = hole), then a final "END"."""
    lines = [l.strip() for l in open(path) if l.strip()][1:]
    rings, cur, hole = [], None, False
    for s in lines:
        if cur is None:
            if s == 'END': break                      # end of file
            cur, hole = [], s.startswith('!')
        elif s == 'END':
            if not hole and len(cur) > 2: rings.append(simplify(cur, 300))
            cur = None
        else:
            a = s.split(); cur.append([float(a[0]), float(a[1])])
    return rings


def build_sea(src, out):
    """Natural Earth coastline (it includes the Caspian Sea) cut into 2° squares. A line crossing into the next
    square keeps that one segment in both squares, so the distance to it is right from either side."""
    path = os.path.join(src, 'ne_10m_coastline.geojson')
    if not os.path.exists(path): print('no coastline file, skipping the sea'); return [], 0
    os.makedirs(os.path.join(out, 's'), exist_ok=True)
    tiles = {}
    for f in json.load(open(path, encoding='utf-8'))['features']:
        g = f.get('geometry') or {}
        lines = g.get('coordinates') or []
        if g.get('type') == 'LineString': lines = [lines]
        for L in lines:
            piece, key = [], None
            for x, y in L:
                k = (math.floor(x / SEA), math.floor(y / SEA))
                if key is not None and k != key:
                    piece.append((x, y)); tiles.setdefault(key, []).append(piece)
                    piece = [piece[-2]]
                piece.append((x, y)); key = k
            if key is not None and len(piece) >= 2: tiles.setdefault(key, []).append(piece)
    size = 0
    for (ix, iy), pieces in tiles.items():
        enc = []
        for pc in pieces:
            flat, px, py = [], 0, 0
            for x, y in pc:
                qx, qy = round(x * 1e4), round(y * 1e4); flat += [qx - px, qy - py]; px, py = qx, qy
            enc.append(flat)
        body = json.dumps(enc, separators=(',', ':'))
        open(os.path.join(out, 's', f'{ix}_{iy}.json'), 'w').write(body); size += len(body)
    return sorted(f'{ix}_{iy}' for ix, iy in tiles), size


def main(src, out):
    """Regions are read one at a time; every square piece goes to a scratch file that is sorted on disk,
    so even large countries need little memory."""
    tmp = os.path.join(src, 'pieces.tsv')
    n = {}
    with open(tmp, 'w', encoding='utf-8') as fh:
        for f in sorted(glob.glob(os.path.join(src, '*.geojsonseq'))):
            for ln in open(f, encoding='utf-8'):
                ln = ln.strip().lstrip('\x1e')
                if not ln: continue
                try: feat = json.loads(ln)
                except ValueError: continue
                g, geom = feat.get('properties') or {}, feat.get('geometry')
                if not geom: continue
                for k in classify(g):
                    n[k] = n.get(k, 0) + 1
                    e = extra(k, g)
                    if k in ('village', 'town', 'school', 'health', 'shop'):
                        p = point_of(geom)
                        if not p: continue
                        fh.write(f'p/{math.floor(p[0] / PTS)}_{math.floor(p[1] / PTS)}\t'
                                 + json.dumps(dict(k=k, g=[round(p[0] * Q), round(p[1] * Q)], **e), ensure_ascii=False, separators=(',', ':')) + '\n')
                    elif k == 'road':
                        for ln2 in lines_of(geom):
                            if len(ln2) >= 2: add_line(fh, 'f', FINE, k, e, ln2)
                    else:
                        for ln2 in lines_of(geom):
                            ln2 = simplify(ln2, 5)
                            if len(ln2) >= 2: add_line(fh, 'c', COARSE, k, e, ln2)
            print('read', os.path.basename(f), n, flush=True)
    srt = tmp + '.sorted'
    subprocess.run(['sort', '-t', '\t', '-k1,1', '-S', '1G', '-T', src, '-o', srt, tmp], check=True, env=dict(os.environ, LC_ALL='C'))
    os.remove(tmp)
    if os.path.exists(out): shutil.rmtree(out)
    for d in ('f', 'c', 'p'): os.makedirs(os.path.join(out, d))
    keys = {'f': [], 'c': [], 'p': []}
    sizes = {'f': 0, 'c': 0, 'p': 0}
    cur, items = None, []
    def flush():
        if cur is None: return
        body = '[' + ','.join(items) + ']'
        open(os.path.join(out, cur + '.json'), 'w', encoding='utf-8').write(body)
        keys[cur[0]].append(cur[2:]); sizes[cur[0]] += len(body.encode())
    with open(srt, encoding='utf-8') as fh:
        for ln in fh:
            key, item = ln.rstrip('\n').split('\t', 1)
            if key != cur: flush(); cur, items = key, []
            items.append(item)
    flush()
    os.remove(srt)
    sea_keys, sea_size = build_sea(src, out)
    keys['s'] = sea_keys; sizes['s'] = sea_size
    areas = []
    for p in sorted(glob.glob(os.path.join(src, '*.poly'))):
        for r in read_poly(p): areas.append([[round(x, 4), round(y, 4)] for x, y in r])
    index = {
        'v': 1, 'built': datetime.date.today().isoformat(),
        'sizes': {'f': FINE, 'c': COARSE, 'p': PTS, 's': SEA},
        'areas': areas,                               # outlines of the regions this data covers
        'f': sorted(keys['f']), 'c': sorted(keys['c']), 'p': sorted(keys['p']), 's': keys['s'],
        'attribution': '© OpenStreetMap contributors (ODbL); coast: Natural Earth (public domain)',
    }
    json.dump(index, open(os.path.join(out, 'index.json'), 'w'), separators=(',', ':'))
    open(os.path.join(out, '.nojekyll'), 'w').close()
    print('features:', n)
    print('squares (count, MB):', {k: (len(keys[k]), round(sizes[k] / 1e6, 1)) for k in keys},
          'total MB:', round(sum(sizes.values()) / 1e6, 1), 'index KB:', round(os.path.getsize(os.path.join(out, 'index.json')) / 1024), 'outline rings:', len(areas))


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'work', sys.argv[2] if len(sys.argv) > 2 else 'site')
