"""Sooplin layered slot-in acrylic diorama, V2 (single build, no variants).

First build of the Sooplin stand-up diorama, modelled on the Len ORIGIN
pipeline (configs/len_diorama_origin.json + scripts/build_len_diorama_origin.py):
the same cut/print conventions - 18 mm tabs (36 mm under Sup Rin's seat
since the owner's 2026-11-30 stability request), 18.8 mm nominal slots
(36.8 mm where the tab is 36 mm) with 0.4 mm bottom clearance,
1.0 mm clear rims, ink 0.5 mm inside every cut,
closed fail-closed laser paths through laser_paths.cut_path, the same
2_CORNER_REFERENCE/1_LASER_CUT layer stack and the same hard checks
(positioned slots, row clearance, depth air, load path, minimum feature,
print registration). Shared helpers are imported (laser_paths,
vector_utils); the standee machinery here is the trimmed Sooplin form of
the ORIGIN builder - every plate is a simple silhouette standee: no
one-piece tree skeleton, no printed-sky gap fill, no island surgery, and
each Sooplin source PNG is one connected silhouette.

Layout (from the owner's concept art, assets/Sooplin/15_diorama_concept_art.png):
window back upper centre-right (2 tabs), large tree left + smaller tree
right on row 51, lamp left in front of the tree (row 40), Sup Rin
front-centre (row 36), the hollow heart-effect frame in front of her
(row 24.5), the flower bed (row 30), books and two single flowers along
the front edge (row 19), the ribbon with the bow emblem merged as one
front-most piece (row 19). The base is the cloud-shaped art
(13_base.png) cut to its scalloped silhouette +1.0 mm rim with the
twelve slots ink-cleared 1.5 mm; the five outlined rectangles the base
art itself draws stay printed label-field decoration (see
configs/sooplin_diorama.json "drawn_slot_note").

Coordinate frames: every standee plate is y-down with the art's top at
y=0 and the tab hanging below the shoulder, as in the ORIGIN builder.
The cloud base is built straight from the art raster, so y=0 is the
image TOP = the BACK edge, and a slot at row r (mm from the front edge)
sits at plate y = front_y - r; the art raster is therefore placed on the
board unflipped, unlike the ORIGIN rectangle base.

The heart's big middle is NOT cut out: the frame prints on clear acrylic
and the empty middle stays clear, so the character shows through it.

V2 is the V1a layout minus the bench: the owner deprecated the bench
asset on 2026-11-30 ('벤치 에셋 deprecated'), so 07_bench.png stays in
the repo unused (configs/sooplin_diorama.json "deprecated_assets") and
this one build, with no variant switch, writes output/sooplin_diorama_v2.
"""
from pathlib import Path
import sys, json, base64, io, hashlib, math
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tmp/pylibs'))
import numpy as np
import cv2
import pymupdf as fitz
from PIL import Image
from scipy.ndimage import gaussian_filter1d
from shapely.geometry import Polygon, box, LineString, Point
from shapely import affinity
from shapely.ops import unary_union
from pypdf import PdfReader
from laser_paths import cut_path, audit_path
from slot_fit import mounting_slot_cuts
from vector_utils import runvc, svg_doc, path, poly_path, layer

CFG = json.loads((ROOT/'configs/sooplin_diorama.json').read_text(encoding='utf-8'))
SRC = ROOT/CFG['source_pack']
OUTROOT = ROOT/'output'
TMP = ROOT/'tmp/sooplin_diorama_v2'
BOARD = tuple(CFG['board_mm'])
PPI = 300/25.4
RED, BLUE = '#ff0000', '#0000ff'
LOAD_PATH_FLOOR_MM = CFG['load_path_floor_mm']
RISER_WIDTH_MM = LOAD_PATH_FLOOR_MM+.25
MIN_FEATURE_MM = CFG['min_feature_mm']
DEPTH_AIR_MM = CFG['depth_air_mm']
SAME_ROW_MM = CFG['same_row_clearance_mm']


def write_svg(dest, w, h, content, title=''):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(svg_doc(w, h, content, title), encoding='utf-8')
    return dest


def render(svg, png, scale=2):
    pdf = TMP/(svg.stem+'-'+str(round(scale*100))+'.pdf')
    runvc(['convert', svg, pdf])
    with fitz.open(pdf) as doc:
        doc[0].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=True).save(str(png))


def rounded(x, y, w, h, r):
    return box(x+r, y+r, x+w-r, y+h-r).buffer(r, quad_segs=24)


def svg_text(x, y, text, size=3.2, color='#5e5a51', anchor='start'):
    import html
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" '
            f'text-anchor="{anchor}" font-family="Arial">{html.escape(text)}</text>')


def tab_shape(cx, shoulder, depth, width):
    half = width/2; chamfer = .4
    return Polygon([(cx-half, shoulder-1), (cx+half, shoulder-1),
                    (cx+half, shoulder+depth-chamfer),
                    (cx+half-chamfer, shoulder+depth),
                    (cx-half+chamfer, shoulder+depth),
                    (cx-half, shoulder+depth-chamfer)])


def piece_tab_width(spec):
    """Tab width for one piece: global default unless the piece overrides
    it (the character's 36 mm stand)."""
    return spec.get('tab_width_mm', CFG['tab_width_mm'])


def slot_length_for(spec):
    """Nominal slot length matching a piece's tab (same 0.8 mm fit slack)."""
    return piece_tab_width(spec)+CFG['slot_length_mm']-CFG['tab_width_mm']


def artwork_layer(items):
    return ''.join(f'<g id="{p["name"]}" transform="translate({p["tx"]:.6f} {p["ty"]:.6f})">{p["ink"]}</g>' for p in items)


def cut_layer(items, slot_paths, stroke=.001):
    # Interior slots first, closed outside profiles second.
    holes = [cut_path(h) for p in items[:-1] for h in p['holes']]
    return ''.join(path(c, 'none', RED, stroke) for c in holes+slot_paths+[cut_path(p['poly']) for p in items])


def export_native(svg, folder, name='02_MASTER'):
    commands = [{'command': 'document.setUnits', 'params': {'units': 'Millimeters'}},
        {'command': 'document.save', 'params': {'path': str(folder/f'{name}.vectorcraft'), 'format': 'vectorcraft', 'compress': False}},
        {'command': 'document.export', 'params': {'path': str(folder/f'{name}.ai'), 'format': 'ai', 'createLayers': True, 'preserveEditing': True}}]
    cf = TMP/f'{folder.name}-{name}.json'
    cf.write_text(json.dumps(commands), encoding='utf-8')
    runvc(['run', '--in', svg, '--commands', cf])


def export_png(svg, dest):
    cf = TMP/f'{dest.parent.name}-{dest.stem}.json'
    cf.write_text(json.dumps([{'command': 'document.export', 'params': {'path': str(dest), 'format': 'png', 'ppi': 300, 'background': 'transparent', 'includeArtboardFill': False}}]), encoding='utf-8')
    runvc(['run', '--in', svg, '--commands', cf])


def embed_raster(im, w, h, source, extra):
    pw, ph = im.size
    tw, th = max(1, min(round(w*PPI), pw)), max(1, min(round(h*PPI), ph))
    res = im.resize((tw, th), Image.LANCZOS)
    ra = np.asarray(res); solid = ra[:, :, 3] > 128
    buf = io.BytesIO(); res.save(buf, 'PNG', optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode()
    ink = (f'<image x="0" y="0" width="{w:.6f}" height="{h:.6f}" '
           f'xlink:href="data:image/png;base64,{b64}" href="data:image/png;base64,{b64}"/>')
    return dict({'file': source.name,
        'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'source_px': [pw, ph], 'resample_px': [tw, th],
        'w': w, 'h': h, 'ink': ink, 'clip': None,
        'opaque_px': int((ra[:, :, 3] > 8).sum()),
        'res_alpha': ra[:, :, 3].copy(),
        'mean_rgb': ra[solid][:, :3].mean(0) if solid.any() else np.zeros(3),
        'native_cap': bool(tw < pw-1 or (tw == pw and th == ph and round(w*PPI) > pw)),
        'effective_ppi': round(tw/(w/25.4))}, **extra)


def silhouette(im, s, sigma_px):
    """Smoothed EXTERNAL alpha silhouette in mm. Interior alpha holes are
    deliberately ignored: they stay clear unprinted regions inside the
    solid plate (the heart's middle, her hair gaps)."""
    mask = (np.asarray(im)[:, :, 3] > 8).astype('uint8')
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    polys = []
    for c in contours:
        if cv2.contourArea(c) <= 6:
            continue
        pts = c[:, 0, :].astype(float)
        if len(pts) > 8:
            pts = np.stack([gaussian_filter1d(pts[:, 0], sigma_px, mode='wrap'),
                            gaussian_filter1d(pts[:, 1], sigma_px, mode='wrap')], 1)
        p = Polygon(pts*[s, s]).buffer(0)
        if p.geom_type != 'Polygon':
            p = max(p.geoms, key=lambda g: g.area)
        polys.append(Polygon(p.exterior))
    assert polys, 'empty silhouette'
    return unary_union(polys)


def load_asset(spec):
    source = SRC/spec['file']
    im = Image.open(source)
    if im.mode != 'RGBA': im = im.convert('RGBA')
    a = np.asarray(im)
    ys, xs = np.nonzero(a[..., 3] > 8)
    assert len(ys), source
    im = im.crop((xs.min(), ys.min(), xs.max()+1, ys.max()+1))
    h = spec['art_height_mm']; s = h/im.size[1]
    w = im.size[0]*s
    r = embed_raster(im, w, h, source, {'anchor': 'base', 'dx': 0.0, 'dy': 0.0,
        'art_height_mm_config': h, 'tab_x_mm': spec.get('tab_x_mm'),
        'tab_width_mm': spec.get('tab_width_mm')})
    r['art'] = silhouette(im, s, CFG['contour_sigma_px'])
    return r


def load_piece(spec):
    """A plate: base raster plus overlays merged onto it (the ribbon+bow)."""
    rasters = [load_asset(spec)]
    base = rasters[0]
    ink = base['ink']; art = base['art']
    for ov in spec.get('overlays', []):
        r = load_asset(ov)
        dx, dy = (base['w']-r['w'])/2, float(ov.get('top_margin_mm', 0))
        assert 0 <= dx and dy >= 0 and dx+r['w'] <= base['w']+1e-9 and r['h'] <= base['h']+1e-9, \
            (spec['id'], ov['file'], 'overlay leaves the base raster')
        ink += f'<g transform="translate({dx:.6f} {dy:.6f})">{r["ink"]}</g>'
        art = unary_union([art, affinity.translate(r['art'], dx, dy)])
        rasters.append(dict(r, dx=dx, dy=dy, anchor='overlay', note=ov.get('note')))
    return {'id': spec['id'], 'src_name': base['file'], 'w': base['w'], 'h': base['h'],
        'ink': ink, 'art': art, 'rasters': rasters, 'tab_x_mm': base.get('tab_x_mm'),
        'tab_width_mm': base.get('tab_width_mm'),
        'opaque_px': sum(r['opaque_px'] for r in rasters),
        'processing': None if len(rasters) == 1 else
            'overlays positioned on the base raster: '+', '.join(r['file'] for r in rasters[1:])}


def neck_width(poly):
    for k in range(1, 16):
        e = poly.buffer(-k*.25, quad_segs=16)
        parts = [g for g in (e.geoms if hasattr(e, 'geoms') else ([] if e.is_empty else [e])) if g.area > 1e-3]
        if len(parts) > 1: return 2*(k*.25-.125)
    return None


def _window_section(g, y, cx, half):
    seg = g.intersection(LineString([(cx-half-4.001, y), (cx+half+4.001, y)]))
    if seg.is_empty: return 0.0, []
    parts = list(seg.geoms) if seg.geom_type == 'MultiLineString' else [seg]
    return seg.length, parts


def bud_guard(g, tab_cx, half, rise, shoulder, a_id):
    """Raise a slim clear riser under a floating pose until the buffered
    silhouette alone meets the load-path floor (ORIGIN V4 bug fixes kept:
    an empty tab window raises the riser on the tab axis and every riser
    is clamped inside the tab window)."""
    boxes = {}; recs = {}
    for cx in tab_cx:
        samples = []
        for i in range(160):
            y = shoulder-rise-.125-.25*i
            if y < shoulder-40: break
            w, parts = _window_section(g, y, cx, half)
            samples.append((w, y, parts))
            if w >= 2*half-.001: break
        if not samples or min(s[0] for s in samples) >= LOAD_PATH_FLOOR_MM-.05:
            continue
        worst = min(samples, key=lambda s: s[0])
        pinch_top = min(y for w, y, _ in samples if w < LOAD_PATH_FLOOR_MM)
        rw = RISER_WIDTH_MM
        if worst[2]:
            load = max(worst[2], key=lambda p: p.length)
            mx = (load.bounds[0]+load.bounds[2])/2
        else:
            mx = cx
        mx = min(max(mx, cx-half+rw/2), cx+half-rw/2)
        top = pinch_top-.25
        boxes[cx] = box(mx-rw/2, top, mx+rw/2, shoulder)
        recs[round(cx, 2)] = {'riser_width_mm': round(rw, 2),
            'riser_top_above_slot_mm': round(shoulder-top, 2),
            'worst_section_before_mm': round(worst[0], 2),
            'worst_at_above_slot_mm': round(shoulder-worst[1], 2),
            'riser_axis': 'tab axis (window empty)' if not worst[2] else 'narrowest ligament'}
        print(f"bud guard: {a_id} cx={cx:.1f} worst {worst[0]:.2f} mm at "
              f"{shoulder-worst[1]:.2f} mm above slot -> riser {rw:.2f} mm wide "
              f"to {shoulder-top:.2f} mm", flush=True)
    return list(boxes.values()), recs


def standee(a, base_thickness, mounts, plinth_rise=8, simplify_tol=.008):
    border = CFG['clear_border_mm']; art = a['art']
    body = art.buffer(border, quad_segs=28)
    if body.geom_type != 'Polygon': body = max(body.geoms, key=lambda g: g.area)
    body = Polygon(body.exterior)
    shoulder = art.bounds[3]+border
    depth = base_thickness-CFG['tab_bottom_clearance_mm']
    mean_x = sum(m[0] for m in mounts)/len(mounts)
    tab_w = a['tab_width_mm'] if a.get('tab_width_mm') is not None else CFG['tab_width_mm']
    half = tab_w/2
    tab_x = a['tab_x_mm'] if a.get('tab_x_mm') is not None else a['w']/2
    tabs = []; bridges = []
    tab_cx = []
    for mx, my in mounts:
        cx = (mx-mean_x)+tab_x
        tab_cx.append(cx)
        tabs.append(tab_shape(cx, shoulder, depth, tab_w))
        if plinth_rise > 0:
            bridges.append(box(cx-half-4, shoulder-plinth_rise, cx+half+4, shoulder))
    union = unary_union([body]+bridges)
    if union.geom_type == 'Polygon': union = Polygon(union.exterior)
    guard, guard_recs = bud_guard(union, tab_cx, half, plinth_rise, shoulder, a['id'])
    if guard: union = unary_union([union]+guard)
    body = union.intersection(box(-80, -80, BOARD[0]+80, shoulder))
    if body.geom_type == 'Polygon': body = Polygon(body.exterior)
    union = unary_union([body]+tabs)
    if union.geom_type == 'Polygon': union = Polygon(union.exterior)
    shape = union.simplify(simplify_tol, preserve_topology=True)
    assert shape.geom_type == 'Polygon' and shape.is_valid and not shape.interiors
    assert shape.contains(art), (a['id'], 'cut does not enclose the art')
    assert shape.contains(art), (a['id'], 'cut does not enclose the art')
    # Nominal 1.0 mm rim; Douglas-Peucker can shave ~2x its tolerance at
    # stair-stepped art (book page edges), so the window allows that. The
    # physical floor - ink 0.5 mm inside the cut - is checked on the 300 ppi
    # print grid in validate(), not here.
    clearance = shape.boundary.distance(art)
    assert border-.025 <= clearance <= border+.05, (a['id'], clearance)
    for cx in tab_cx:
        section = shape.intersection(LineString([(cx-30, shoulder+.15), (cx+30, shoulder+.15)]))
        assert abs(section.length-2*half) < .001, (a['id'], cx, section.length)
    # Load path: between the slot line and the first full-width section the
    # buffered silhouette inside every mount window must meet the floor.
    for cx in tab_cx:
        y = shoulder-plinth_rise-.125
        while y > shoulder-40:
            w, _ = _window_section(shape, y, cx, half)
            if w >= 2*half-.001: break
            assert w >= LOAD_PATH_FLOOR_MM-.2, (a['id'], round(shoulder-y, 2), round(w, 2))
            y -= .25
    assert depth > 1 and abs(shape.bounds[3]-shoulder-depth) < .001
    return {'poly': shape, 'tab_cx': tab_cx, 'shoulder': shoulder, 'depth': depth,
        'mount_mean_x': mean_x, 'clearance': clearance, 'border': border, 'bud_guard': guard_recs,
        'tab_x_mm': tab_x, 'body': body, 'openings': [], 'risers': list(guard), 'riser': 0,
        'stand_line': shoulder}


def load_base():
    """Cloud-shaped base plate: the art's external scalloped silhouette
    buffered 1.0 mm. Plate y=0 = the art image TOP = the BACK edge."""
    source = SRC/'13_base.png'
    im = Image.open(source)
    if im.mode != 'RGBA': im = im.convert('RGBA')
    a = np.asarray(im)
    ys, xs = np.nonzero(a[..., 3] > 8)
    assert len(ys), source
    im = im.crop((xs.min(), ys.min(), xs.max()+1, ys.max()+1))
    aw = CFG['base_art_width_mm']; s = aw/im.size[0]; ah = im.size[1]*s
    art = silhouette(im, s, CFG['contour_sigma_px'])
    plate = art.buffer(CFG['base_rim_mm'], quad_segs=28)
    if plate.geom_type != 'Polygon': plate = max(plate.geoms, key=lambda g: g.area)
    plate = Polygon(plate.exterior).simplify(.01, preserve_topology=True)
    return {'im': im, 'aw': aw, 'ah': ah, 's': s, 'plate': plate,
        'front_y': plate.bounds[3], 'source': source,
        'sha256': hashlib.sha256(source.read_bytes()).hexdigest()}


def base_art_ink(base, slots, slot_w):
    """Base print raster with every slot window ink-cleared 1.5 mm
    (2.0 mm clip = 1.5 spec + LANCZOS transition slack, PAD convention).
    Slot row r from the front edge lands at art y = front_y - r, because
    the art image top is the plate back edge."""
    im, aw, ah = base['im'], base['aw'], base['ah']
    tw, th = max(1, min(round(aw*PPI), im.size[0])), max(1, min(round(ah*PPI), im.size[1]))
    res = im.resize((tw, th), Image.LANCZOS)
    arr = np.asarray(res).copy()
    cleared = []
    for pid, mx, my, L in slots:
        cx_img = mx
        cy_img = base['front_y']-my
        window = rounded(cx_img-L/2, cy_img-slot_w/2,
                         L, slot_w, CFG['slot_corner_radius_mm']).buffer(2.0)
        outline = np.round(np.asarray(window.exterior.coords)*np.array([tw/aw, th/ah])).astype(np.int32)
        cv2.fillPoly(arr, [outline], (0, 0, 0, 0))
        cleared.append({'id': pid, 'center_art_px': [int(cx_img*tw/aw), int(cy_img*th/ah)]})
    r = embed_raster(Image.fromarray(arr, 'RGBA'), aw, ah, base['source'],
        {'anchor': 'base', 'dx': 0.0, 'dy': 0.0, 'art_height_mm_config': ah,
         'tab_x_mm': None, 'processing': 'slot windows ink-cleared 1.5 mm in-memory by the builder'})
    r['cleared'] = cleared
    return r


def drawn_slot_rectangles(base):
    """The five outlined label-field rectangles the base art itself draws,
    in plate mm (art at plate x 0 / y 0, image-top = back)."""
    a = np.asarray(Image.open(SRC/'13_base.png').convert('RGBA'))
    alpha = (a[..., 3] > 8).astype('uint8')
    inx, iny = 11, 14  # alpha bbox offset inside the source image
    s = CFG['base_art_width_mm']/alpha.shape[1]
    cnts, hier = cv2.findContours(alpha, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    rects = []
    if hier is not None:
        for i, c in enumerate(cnts):
            if hier[0][i][3] == -1: continue
            x, y, w, h = cv2.boundingRect(c)
            if cv2.contourArea(c) < 200: continue
            px, py = (x-inx)*s, (y-iny)*s
            rects.append({'art_px': [int(x), int(y), int(w), int(h)],
                'plate_mm': [round(px, 1), round(py, 1), round(w*s, 1), round(h*s, 1)],
                'center_mm': [round(px+w*s/2, 1), round(py+h*s/2, 1)],
                'row_from_front_mm': round(base['front_y']-py-h*s/2, 1)})
    return sorted(rects, key=lambda r: (-r['plate_mm'][1], r['plate_mm'][0]))


def base_slots(preset, pieces, base):
    r = CFG['slot_corner_radius_mm']; sw = preset['slot_width_mm']
    fy = base['front_y']
    slots = []
    for p in pieces:
        L = slot_length_for(p)
        for mx, my in p['mounts_mm']:
            slots.append((p['id'], mx, my, rounded(mx-L/2, fy-my-sw/2, L, sw, r), L))
    return slots


def standing_cuts(shapes, pieces):
    """Cut silhouettes as the plates stand (front view, y up from the base top)."""
    out = {}
    for p in pieces:
        s = shapes[p['id']]; mts = p['mounts_mm']
        txs = [mx-cx for (mx, my), cx in zip(mts, s['tab_cx'])]
        assert max(txs)-min(txs) < 1e-9, (p['id'], txs)
        g = affinity.translate(s['poly'], txs[0], 0)
        g = affinity.scale(g, xfact=1, yfact=-1, origin=(0, 0))
        out[p['id']] = (affinity.translate(g, 0, s['stand_line']), mts[0][1])
    return out


def assembly_clearance(shapes, pieces, base_w):
    st = standing_cuts(shapes, pieces)
    rows = {}
    for pid, (g, my) in st.items(): rows.setdefault(my, []).append((pid, g))
    mind, worst, pairs = None, None, []
    for my, members in sorted(rows.items()):
        for i in range(len(members)):
            for j in range(i+1, len(members)):
                d = members[i][1].distance(members[j][1])
                pairs.append({'row_mm': my, 'pair': [members[i][0], members[j][0]], 'standing_cut_distance_mm': round(d, 2)})
                if mind is None or d < mind: mind, worst = d, (members[i][0], members[j][0])
    over = {}
    for pid, (g, my) in st.items():
        b = g.bounds
        assert b[0] >= -12 and b[2] <= base_w+12, (pid, b[0], b[2])
        if b[0] < 0 or b[2] > base_w:
            over[pid] = round(max(0, -b[0])+max(0, b[2]-base_w), 2)
    assert mind is None or mind >= SAME_ROW_MM, (worst, mind)
    return (round(mind, 2) if mind is not None else None), worst, over, \
        sorted(pairs, key=lambda r: r['standing_cut_distance_mm'])


def depth_stack(shapes, pieces, preset, base_w):
    t = preset['part_thickness_mm']
    st = standing_cuts(shapes, pieces)
    order = sorted(st.items(), key=lambda kv: kv[1][1])
    gaps = {}; worst = None
    clip = box(-300, 0, 700, 300)
    for i, (a, (ga, ra)) in enumerate(order):
        for b, (gb, rb) in order[i+1:]:
            if ra == rb: continue
            if ga.intersection(clip).intersection(gb.intersection(clip)).area <= 0: continue
            gap = abs(rb-ra)-t
            pair = a+'_to_'+b
            gaps[pair] = round(gap, 3)
            if worst is None or gap < worst[1]: worst = (pair, gap)
    assert worst is not None and worst[1] >= DEPTH_AIR_MM, ('depth air between front-view-overlapping plates', worst)
    return {'part_thickness_mm': t,
        'rows_mm': {k: round(v, 2) for k, v in sorted({pid: my for pid, (g, my) in st.items()}.items(), key=lambda kv: kv[1])},
        'depth_air_mm': gaps, 'worst_pair': worst[0], 'worst_air_mm': round(worst[1], 3),
        'rule': 'every pair of standing cuts that overlaps in the front view keeps at least 0.4 mm of physical depth air at both presets'}


def scene_geometry(assets, shapes, pieces):
    out = {}
    for spec in pieces:
        a = assets[spec['id']]; s = shapes[spec['id']]
        mx = sum(m[0] for m in spec['mounts_mm'])/len(spec['mounts_mm'])
        tabx = s['tab_x_mm'] if s['tab_x_mm'] is not None else a['w']/2
        out[spec['id']] = {'art': a, 'shape': s, 'mx': mx, 'my': spec['mounts_mm'][0][1],
            'left': mx-tabx, 'top': s['stand_line']}
    return out


def _ink_mask(raster, x0, ztop, base_w, res=.25):
    """Printed pixels of one raster as a scene grid (x from the plate left,
    z up from the base top) at `res` mm per cell."""
    ra = (raster['res_alpha'] > 128).astype('uint8')
    h, w = ra.shape; sc = raster['h']/h
    nz0 = 120
    nx = int(math.ceil((base_w+40)/res))+1; nz = int(math.ceil(nz0/res))+1
    m = np.zeros((nz, nx), bool)
    ix0 = int(round(x0/res)); iz0 = int(round((nz0-ztop)/res))
    tw, th = max(1, int(round(w*sc/res))), max(1, int(round(h*sc/res)))
    up = cv2.resize(ra, (tw, th), interpolation=cv2.INTER_NEAREST) > 0
    j0 = max(0, iz0); j1 = min(nz, iz0+th); i0 = max(0, ix0); i1 = min(nx, ix0+tw)
    if j1 > j0 and i1 > i0:
        m[j0:j1, i0:i1] = up[j0-iz0:j1-iz0, i0-ix0:i1-ix0]
    return m


def visibility_report(assets, shapes, pieces, base_w):
    """Front-view ink visibility of key pieces (reported, not asserted).
    Occlusion is measured against the front plates' PRINTED INK, not their
    cut silhouettes: the heart's clear middle shows the character through,
    so polygon occlusion would overstate blocking (ORIGIN front_view_policy
    lesson). Covers the window star clearance."""
    geo = scene_geometry(assets, shapes, pieces)
    res = .25
    masks = {}
    for pid, g in geo.items():
        m = None
        for r in g['art']['rasters']:
            mm = _ink_mask(r, g['left']+r['dx'], g['shape']['stand_line']-r['dy'], base_w)
            m = mm if m is None else (m | mm)
        masks[pid] = m
    def front_ink(pid):
        parts = [masks[q] for q, g in geo.items() if g['my'] < geo[pid]['my'] and q != pid]
        return np.any(parts, axis=0) if parts else None
    out = {}
    for pid in ('heart', 'character', 'ribbon'):
        m = masks[pid]; total = int(m.sum())
        front = front_ink(pid)
        seen = int((m & ~front).sum()) if front is not None else total
        out[pid] = {'ink_cells': total,
            'visible_pct_not_hidden_by_front_plates_printed_ink': round(100*seen/total, 1) if total else None}
    star = np.zeros_like(masks['window'])
    i0, i1 = int(191.0/res), int(216.0/res)
    j0, j1 = int((120-82.0)/res), int((120-60.0)/res)
    star[j0:j1, i0:i1] = masks['window'][j0:j1, i0:i1]
    total = int(star.sum())
    front = front_ink('window')
    seen = int((star & ~front).sum()) if front is not None else total
    out['window_star'] = {'zone_mm': 'x 191-216, z 60-82 (measured star ink bbox at scene scale)',
        'ink_cells_in_star_zone': total,
        'visible_pct_not_hidden_by_front_plates_printed_ink': round(100*seen/total, 1) if total else None}
    return out


def positioned(assets, shapes, preset, pieces, base):
    plate = base['plate']; pb = plate.bounds
    tx, ty = 45.0, 8.0
    shift = (tx-pb[0], ty-pb[1])
    base_item_poly = affinity.translate(plate, *shift)
    slots = base_slots(preset, pieces, base)
    for pid, mx, my, s, _ in slots:
        sp = affinity.translate(s, *shift)
        assert base_item_poly.contains(sp) and base_item_poly.boundary.distance(sp) > 8, (pid, mx, my)
    slot_gaps = []
    for i in range(len(slots)):
        for j in range(i+1, len(slots)):
            gap = slots[i][3].distance(slots[j][3])
            slot_gaps.append((round(gap, 3), slots[i][0], slots[j][0]))
            assert gap >= 2.99, (slots[i][:3], slots[j][:3], gap)
    items = []
    for p in pieces:
        a = assets[p['id']]; s = shapes[p['id']]
        poly = s['poly']; bx, by = poly.bounds[0], poly.bounds[1]
        x, y = p['board_xy_mm']; txx, tyy = x-bx, y-by
        items.append({'name': p['id'], 'poly': affinity.translate(poly, txx, tyy),
                      'tx': txx, 'ty': tyy, 'ink': a['ink'], 'holes': [],
                      'rasters': [dict(r, x=txx+r['dx'], y=tyy+r['dy']) for r in a['rasters']],
                      'opaque_px': a['opaque_px']})
    bink = base_art_ink(base, [(pid, mx, my, L) for pid, mx, my, _, L in slots],
                        preset['slot_width_mm'])
    items.append({'name': 'base', 'poly': base_item_poly, 'tx': shift[0], 'ty': shift[1],
                  'ink': bink["ink"],
                  'holes': [affinity.translate(s[3], *shift) for s in slots],
                  'rasters': [dict(bink, x=shift[0], y=shift[1], anchor='base')],
                  'opaque_px': bink['opaque_px']})
    for p in items:
        assert box(8, 8, BOARD[0]-8, BOARD[1]-6).contains(p['poly']), (p['name'], p['poly'].bounds)
    gap = min(p['poly'].distance(q['poly']) for i, p in enumerate(items) for q in items[:i])
    assert gap >= 6, gap
    return items, gap, min(slot_gaps)


def make_board(assets, shapes, preset, folder, pieces, base):
    items, gap, slot_gap = positioned(assets, shapes, preset, pieces, base)
    w, h = BOARD
    ink = layer('3_ARTWORK', artwork_layer(items))
    reference = layer('2_CORNER_REFERENCE', f'<rect x="4" y="4" width="{w-8}" height="{h-8}" fill="none" stroke="{BLUE}" stroke-width="0.3"/>')
    base_item = items[-1]
    slot_paths = [c for c, _ in mounting_slot_cuts(base_item['poly'], base_item['holes'], preset['name'], __file__)]
    cutting = layer('1_LASER_CUT', cut_layer(items, slot_paths))
    master = write_svg(folder/'02_MASTER.svg', w, h, ink+reference+cutting)
    printing = write_svg(folder/'01_PRINT.svg', w, h, ink+reference)
    write_svg(folder/'03_CUT_ONLY.svg', w, h, cutting)
    export_native(master, folder)
    export_png(printing, folder/'01_PRINT_300ppi.png')
    runvc(['convert', printing, folder/'01_PRINT.pdf'])
    runvc(['convert', folder/'03_CUT_ONLY.svg', folder/'03_CUT_ONLY.pdf'])
    rows = sorted({m[1] for p in pieces for m in p['mounts_mm']})
    nslots = sum(len(p['mounts_mm']) for p in pieces)
    lens = sorted({round(slot_length_for(p), 1) for p in pieces})
    plist = '  '.join(f'{p["id"].upper()} {assets[p["id"]]["w"]:.0f}x{assets[p["id"]]["h"]:.0f}' for p in pieces)
    labels = (svg_text(13, 396, f'SOOPLIN DIORAMA V2 / {preset["name"]} / {len(pieces)+1} PIECES', 4.0)
        + svg_text(13, 403, f'BASE cloud cut {base["plate"].bounds[2]-base["plate"].bounds[0]:.1f} x {base["plate"].bounds[3]-base["plate"].bounds[1]:.1f} / art 275 x {base["ah"]:.1f} + {CFG["base_rim_mm"]:.1f} rim / {nslots} slots {" / ".join(f"{l:g}" for l in lens)} x {preset["slot_width_mm"]:.2f} / rows y {rows}', 3.1)
        + svg_text(13, 410, plist, 3.1)
        + svg_text(13, 417, f'clear rim {CFG["clear_border_mm"]:.1f} on every plate / heart middle stays clear acrylic / V2: V1a layout minus the bench (owner deprecated the bench asset)', 3.1))
    preview = write_svg(folder/'preview/flat_layout.svg', w, h,
        f'<rect width="{w}" height="{h}" fill="#fffdf8"/>'+ink+reference+cut_layer(items, slot_paths, .17)+labels)
    render(preview, folder/'preview/pieces.png', 2.2)
    preview.unlink()
    return items, gap, slot_gap


def assembly_preview(assets, shapes, preset, folder, pieces, base, base_w):
    """FRONT VIEW of the assembled diorama: the plates' printed rasters at
    their true scene positions with thin lit cut edges, the base unfolded
    below the base line (art + slots as cut), back to front by depth row.
    Clear acrylic is drawn see-through on the dark mauve ground."""
    pb = base['plate'].bounds
    W, H = 330, 215
    ox, baseline = (W-base_w)/2, 112.0
    EDGE, EDGE_W = '#f2b9ff', .26
    TEXT = '#efe6f7'
    parts = [f'<rect width="{W}" height="{H}" fill="#5f4f82"/>',
             f'<ellipse cx="{W/2}" cy="{baseline+70}" rx="{base_w/2+18}" ry="11" fill="rgba(40,28,66,.45)"/>',
             f'<ellipse cx="{W/2}" cy="{baseline+46}" rx="{base_w/2+8}" ry="26" fill="rgba(214,170,236,.16)"/>']
    bink = base_art_ink(base, [(p['id'], m[0], m[1], slot_length_for(p))
                               for p in pieces for m in p['mounts_mm']],
                        preset['slot_width_mm'])
    uy = baseline+3.0
    parts.append(f'<g transform="translate({ox:.2f} {uy:.2f})">{bink["ink"]}'
        + ''.join(path(poly_path(s[3]), 'rgba(40,28,66,.35)', 'rgba(242,185,255,.55)', .18)
                  for s in base_slots(preset, pieces, base))
        + path(poly_path(base['plate']), 'none', EDGE, EDGE_W) + '</g>')
    parts.append(svg_text(ox+3, uy+bink['h']+4.5, 'base unfolded (art + slots; image-top = back edge, row 0 at the front)', 2.3, 'rgba(239,230,247,.85)'))
    for spec in sorted(pieces, key=lambda q: -q['mounts_mm'][0][1]):
        a = assets[spec['id']]; s = shapes[spec['id']]
        mx = sum(m[0] for m in spec['mounts_mm'])/len(spec['mounts_mm'])
        left = mx-s['tab_x_mm']
        X = ox+left; Y = baseline-s['stand_line']
        body = s['poly'].intersection(box(-200, -200, 600, s['stand_line']))
        if body.geom_type != 'Polygon': body = max(body.geoms, key=lambda g: g.area)
        edges = path(poly_path(body), 'none', EDGE, EDGE_W)
        parts.append(f'<g transform="translate({X:.4f} {Y:.4f})">{edges}{a["ink"]}</g>')
    parts.append(f'<line x1="{ox}" y1="{baseline}" x2="{ox+base_w}" y2="{baseline}" stroke="{EDGE}" stroke-width=".35" stroke-dasharray="1.6 1"/>')
    parts.append(svg_text(13, 15, 'SOOPLIN DIORAMA V2 - bench removed (owner: deprecated asset)', 5, TEXT))
    parts.append(svg_text(13, 23, f'front view / base {base_w:.0f} x {pb[3]-pb[1]:.1f} mm cut / {len(pieces)+1} pieces / clear rim {CFG["clear_border_mm"]:.1f} mm / clear acrylic see-through on a dark ground', 3.4, TEXT))
    geo = scene_geometry(assets, shapes, pieces)
    for spec in sorted(pieces, key=lambda q: q['mounts_mm'][0][1]):
        g = geo[spec['id']]
        parts.append(svg_text(ox+g['left']-1.2, baseline-g['top']+4.0, spec['id'], 2.2, 'rgba(242,185,255,.9)', 'end'))
    vis = visibility_report(assets, shapes, pieces, base_w)
    parts.append(svg_text(13, 34, f'window star visible {vis["window_star"].get("visible_pct_not_hidden_by_front_plates_printed_ink")} % / heart {vis["heart"].get("visible_pct_not_hidden_by_front_plates_printed_ink")} % / character {vis["character"].get("visible_pct_not_hidden_by_front_plates_printed_ink")} % of ink not hidden by the printed ink in front (clear acrylic shows through)', 2.6, TEXT))
    parts.append(svg_text(13, 208, 'rows front to back: '+', '.join(f'{p["id"]} {p["mounts_mm"][0][1]:g}' for p in sorted(pieces, key=lambda q: q['mounts_mm'][0][1]))+' / window on two tabs', 2.6, TEXT))
    svg = write_svg(folder/'preview/assembly.svg', W, H, ''.join(parts))
    render(svg, folder/'preview/assembly.png', 2.7)
    svg.unlink()
    return vis


def validate(assets, shapes, preset, items, gap, slot_gap, pieces, base, vis):
    folder = OUTROOT/CFG['output_dir']/preset['name']
    base_w = round(base['plate'].bounds[2]-base['plate'].bounds[0], 2)
    mind, worst, over, pairs = assembly_clearance(shapes, pieces, base_w)
    dstack = depth_stack(shapes, pieces, preset, base_w)
    im = Image.open(folder/'01_PRINT_300ppi.png')
    assert im.mode == 'RGBA' and im.size == tuple(round(v*PPI) for v in BOARD)
    assert abs(im.info['dpi'][0]-300) < .1
    arr = np.asarray(im)
    blue = (arr[:, :, 2] > 240)&(arr[:, :, 0] < 10)&(arr[:, :, 1] < 10)&(arr[:, :, 3] > 150)
    w, h = BOARD
    for x, y in [(w/2, 4), (w/2, h-4), (4, h/2), (w-4, h/2)]:
        xx, yy = round(x*PPI), round(y*PPI)
        assert blue[yy-3:yy+4, xx-3:xx+4].any()
    m = round(3.7*PPI)
    strips = [arr[:m, :, :], arr[-m:, :, :], arr[:, :m, :], arr[:, -m:, :]]
    nonblue = lambda a: int(((a[:, :, 3] > 10)&~((a[:, :, 2] > 240)&(a[:, :, 0] < 10)&(a[:, :, 1] < 10))).sum())
    assert [nonblue(s) for s in strips] == [0, 0, 0, 0]
    reader = PdfReader(folder/'02_MASTER.ai'); page = reader.pages[0]
    assert abs(float(page.mediabox.width)*25.4/72-BOARD[0]) < .01
    assert abs(float(page.mediabox.height)*25.4/72-BOARD[1]) < .01
    names = [r.get_object()['/Name'] for r in reader.trailer['/Root']['/OCProperties']['/OCGs']]
    assert names == ['3_ARTWORK', '2_CORNER_REFERENCE', '1_LASER_CUT']
    text = (folder/'03_CUT_ONLY.svg').read_text(encoding='utf-8')
    ncut = len(pieces)+sum(len(p['mounts_mm']) for p in pieces)+1  # standees + slots + base
    assert text.count('<path ') == ncut and text.count(' Z"') == ncut and BLUE not in text
    assert len(items) == len(pieces)+1 and sum(len(p['holes']) for p in items) == sum(len(p['mounts_mm']) for p in pieces)
    for p in items:
        for hole in p['holes']: assert p['poly'].contains(hole)
    # Slot centres carry no ink; tab tips are unprinted.
    for p in items:
        if p['name'] == 'base':
            mask = np.zeros(arr.shape[:2], np.uint8)
            for hole in p['holes']:
                outline = np.round(np.asarray(hole.buffer(1.5).exterior.coords)*PPI).astype(np.int32)
                cv2.fillPoly(mask, [outline], 1)
            assert not arr[:, :, 3][mask.astype(bool)].any(), 'Ink must clear every slot by 1.5 mm'
        else:
            s = shapes[p['name']]
            for cx in s['tab_cx']:
                x, y = p['tx']+cx, p['ty']+s['stand_line']+s['depth']/2
                assert arr[round(y*PPI), round(x*PPI), 3] == 0
    # Standee hard checks: ink 0.5 mm inside the cut, minimum feature,
    # aspect ratios, rasters printed where they sit.
    for p in pieces:
        a = assets[p['id']]; s = shapes[p['id']]
        item = next(q for q in items if q['name'] == p['id'])
        pm = np.zeros(arr.shape[:2], np.uint8)
        ext = np.round(np.asarray(item['poly'].exterior.coords)*PPI).astype('int32')
        cv2.fillPoly(pm, [ext], 1)
        x0, y0 = round(item['rasters'][0]['x']*PPI), round(item['rasters'][0]['y']*PPI)
        ra = a['rasters'][0]
        rw, rh = round(ra['w']*PPI), round(ra['h']*PPI)
        ink = np.zeros(arr.shape[:2], bool)
        alpha_img = np.asarray(Image.fromarray(ra['res_alpha']).resize((rw, rh), Image.BILINEAR)) > 128
        ink[y0:min(y0+rh, arr.shape[0]), x0:min(x0+rw, arr.shape[1])] = \
            alpha_img[:max(0, min(rh, arr.shape[0]-y0)), :max(0, min(rw, arr.shape[1]-x0))]
        assert (ink & (pm == 0)).sum() == 0, (p['id'], 'ink outside the cut')
        dt = cv2.distanceTransform(pm, cv2.DIST_L2, 3)/PPI
        assert dt[ink].min() >= .5, (p['id'], 'ink closer than 0.5 mm to the cut', float(dt[ink].min()))
        nf = neck_width(s['poly'])
        assert nf is None or nf >= MIN_FEATURE_MM, (p['id'], 'minimum feature', nf)
        stats, _ = audit_path(cut_path(s['poly']))
        assert stats['segments'] <= max(100, 1.5*stats['perimeter_mm']), (p['id'], stats)
        for r in a['rasters']:
            assert abs(r['w']/r['h']-r['source_px'][0]/r['source_px'][1]) < 1e-9
    # The cloud base: its art reaches the silhouette, so the printed border
    # ink must keep 0.5 mm from the buffered, smoothed cut as well.
    bitem = next(q for q in items if q['name'] == 'base')
    bpm = np.zeros(arr.shape[:2], np.uint8)
    bext = np.round(np.asarray(bitem['poly'].exterior.coords)*PPI).astype('int32')
    cv2.fillPoly(bpm, [bext], 1)
    br = bitem['rasters'][0]
    bink = np.zeros(arr.shape[:2], bool)
    bx0, by0 = round(br['x']*PPI), round(br['y']*PPI)
    brw, brh = round(br['w']*PPI), round(br['h']*PPI)
    balpha = np.asarray(Image.fromarray(br['res_alpha']).resize((brw, brh), Image.BILINEAR)) > 128
    bink[by0:min(by0+brh, arr.shape[0]), bx0:min(bx0+brw, arr.shape[1])] = \
        balpha[:max(0, min(brh, arr.shape[0]-by0)), :max(0, min(brw, arr.shape[1]-bx0))]
    assert (bink & (bpm == 0)).sum() == 0, ('base', 'ink outside the cut')
    bdt = cv2.distanceTransform(bpm, cv2.DIST_L2, 3)/PPI
    assert bdt[bink].min() >= .5, ('base', 'ink closer than 0.5 mm to the cut', float(bdt[bink].min()))
    for p in items:
        for r in p['rasters']:
            x0, y0 = round(r['x']*PPI), round(r['y']*PPI)
            region = arr[y0:y0+round(r['h']*PPI), x0:x0+round(r['w']*PPI), 3]
            rpx = r['resample_px']
            if r['anchor'] != 'base':
                mask = np.asarray(Image.fromarray(r['res_alpha']).resize((region.shape[1], region.shape[0]), Image.BILINEAR)) > 128
                printed = arr[y0:y0+region.shape[0], x0:x0+region.shape[1], :3][mask].astype(float)
                assert len(printed) >= .4*int((r['res_alpha'] > 128).sum()), (p['name'], r['file'], 'overlay missing')
                delta = float(np.linalg.norm(printed.mean(0)-r['mean_rgb']))
                assert delta < 30, (p['name'], r['file'], 'overlay colour', round(delta, 1))
                continue
            if (region.shape[1], region.shape[0]) != tuple(rpx):
                region = np.asarray(Image.fromarray(region).resize(tuple(rpx), Image.BILINEAR))
            cnt = int((region > 8).sum())
            assert .5*r['opaque_px'] <= cnt <= 1.8*r['opaque_px'], (p['name'], r['file'], cnt, r['opaque_px'])
    geo = scene_geometry(assets, shapes, pieces)
    heights = {pid: round(preset['base_thickness_mm']+shapes[pid]['stand_line']-shapes[pid]['poly'].bounds[1], 2)
               for pid in assets}
    nslots = sum(len(p['mounts_mm']) for p in pieces)
    report = {'revision': CFG['revision'], 'product': CFG['product'],
        'concept_title': CFG['concept_title'], 'character': CFG['character'],
        'source_pack': CFG['source_pack'], 'preset': preset, 'canvas_mm': list(BOARD),
        'base_plate_cut_bounds_mm': [round(v, 2) for v in base['plate'].bounds],
        'base_plate_size_mm': [base_w, round(base['plate'].bounds[3]-base['plate'].bounds[1], 1)],
        'base_art_mm': [round(base['aw'], 1), round(base['ah'], 1)],
        'base_sha256': base['sha256'],
        'pieces': len(pieces)+1, 'standing_plates': len(pieces), 'slot_count': nslots,
        'cut_closed_paths': ncut,
        'clear_border_mm': CFG['clear_border_mm'],
        'tab_width_mm': CFG['tab_width_mm'], 'tab_depth_mm': shapes[pieces[0]['id']]['depth'],
        'slot_length_mm': CFG['slot_length_mm'], 'slot_width_mm': preset['slot_width_mm'],
        'minimum_slot_gap_mm': slot_gap, 'minimum_piece_gap_mm': gap,
        'assembled_height_mm': heights,
        'depth_rows_mm': sorted({m[1] for p in pieces for m in p['mounts_mm']}),
        'same_row_standing_clearance_mm': mind, 'same_row_worst_pair': list(worst) if worst else None,
        'same_row_pairs': pairs, 'art_overhang_beyond_base_mm': over,
        'depth_stack_mm': dstack,
        'visibility_front_view_pct': vis,
        'drawn_slot_rectangles': drawn_slot_rectangles(base),
        'drawn_slot_note': CFG['drawn_slot_note'],
        'load_path_floor_mm': LOAD_PATH_FLOOR_MM, 'riser_width_mm': RISER_WIDTH_MM,
        'minimum_feature_mm': MIN_FEATURE_MM,
        'fit_status': 'UNTESTED; no fit-test pieces by repo policy',
        'physical_fit_test': False, 'test_pieces_included': False,
        'ai_layers': names, 'blue_reference_four_sides': True,
        'unprinted_tabs_and_slots': True, 'slot_ink_clearance_checked_mm': 1.5,
        'margins_nonblue_ink': True,
        'piece_list': [{'id': p['id'], 'file': p['file'],
            'art_mm': [round(assets[p['id']]['w'], 2), round(assets[p['id']]['h'], 2)],
            'plate_cut_bounds_mm': [round(v, 2) for v in shapes[p['id']]['poly'].bounds],
            'slots': [{'tab_scene_x_mm': round(m[0], 1), 'row_mm': round(m[1], 1),
                'tab_width_mm': piece_tab_width(p),
                'slot_length_mm': round(slot_length_for(p), 1)} for m in p['mounts_mm']],
            'depth_row_mm': p['mounts_mm'][0][1],
            'assembled_height_mm': heights[p['id']],
            'scene_span_x_mm': [round(geo[p['id']]['left'], 1), round(geo[p['id']]['left']+assets[p['id']]['w'], 1)],
            'minimum_art_to_cut_mm': round(shapes[p['id']]['clearance'], 3),
            'minimum_feature_mm': neck_width(shapes[p['id']]['poly']),
            'bud_guard_risers': shapes[p['id']]['bud_guard'],
            'note': p.get('note')} for p in pieces],
        'assets': {p['id']: {'file': assets[p['id']]['src_name'],
            'sha256': assets[p['id']]['rasters'][0]['sha256'],
            'rasters': [{'file': r['file'], 'sha256': r['sha256'], 'anchor': r['anchor'],
                'offset_mm': [round(r['dx'], 3), round(r['dy'], 3)],
                'source_px': r['source_px'], 'resample_px': r['resample_px'],
                'art_width_mm': round(r['w'], 3), 'art_height_mm': round(r['h'], 3),
                'configured_art_height_mm': r['art_height_mm_config'],
                'effective_ppi': r['effective_ppi'], 'native_cap': r['native_cap']}
                for r in assets[p['id']]['rasters']],
            'art_width_mm': round(assets[p['id']]['w'], 3), 'art_height_mm': round(assets[p['id']]['h'], 3),
            'minimum_art_to_cut_mm': round(shapes[p['id']]['clearance'], 3),
            'minimum_feature_mm': neck_width(shapes[p['id']]['poly']),
            'resample': 'LANCZOS; exact 300 ppi print size, never upscaled past native pixels',
            'redrawn': False, 'processing': assets[p['id']]['processing']} for p in pieces},
        'revision_note': CFG['revision_note'],
        'a3_registration': 'NOT registered - deferred until the owner approves the layout (per instructions)'}
    (folder/'validation_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def prune_archive(folder, keep_previews):
    keep = {'02_MASTER.ai', '03_CUT_ONLY.pdf', 'validation_report.json'}
    for file in sorted(folder.iterdir()):
        if file.is_file() and file.name not in keep:
            file.unlink()
    preview = folder/'preview'
    if preview.is_dir():
        for file in sorted(preview.iterdir()):
            if not (keep_previews and file.name in ('assembly.png', 'pieces.png')):
                file.unlink()
        if not any(preview.iterdir()):
            preview.rmdir()


def main():
    OUTROOT.mkdir(parents=True, exist_ok=True); TMP.mkdir(parents=True, exist_ok=True)
    base = load_base()
    base_w = round(base['plate'].bounds[2]-base['plate'].bounds[0], 2)
    pieces = CFG['pieces']
    assets = {p['id']: load_piece(p) for p in pieces}
    for preset in CFG['presets']:
        folder = OUTROOT/CFG['output_dir']/preset['name']
        (folder/'preview').mkdir(parents=True, exist_ok=True)
        shapes = {p['id']: standee(assets[p['id']], preset['base_thickness_mm'], p['mounts_mm'],
                                   p.get('plinth_rise_mm', 8), p.get('simplify_mm', .008)) for p in pieces}
        items, gap, slot_gap = make_board(assets, shapes, preset, folder, pieces, base)
        vis = assembly_preview(assets, shapes, preset, folder, pieces, base, base_w)
        report = validate(assets, shapes, preset, items, gap, slot_gap, pieces, base, vis)
        print(json.dumps({'product': CFG['product'], 'preset': preset['name'],
            'pieces': len(pieces)+1, 'cut_paths': report['cut_closed_paths'],
            'same_row_mm': report['same_row_standing_clearance_mm'],
            'slot_gap_mm': report['minimum_slot_gap_mm'],
            'worst_depth_air_mm': report['depth_stack_mm']['worst_air_mm'],
            'star_visible_pct': vis['window_star'].get('visible_pct_not_hidden_by_front_plates_printed_ink'),
            'risers': {p['id']: shapes[p['id']]['bud_guard'] for p in pieces if shapes[p['id']]['bud_guard']},
            'base': [base_w, round(base['plate'].bounds[3]-base['plate'].bounds[1], 1)]}, ensure_ascii=False), flush=True)
        prune_archive(folder, keep_previews=preset is CFG['presets'][0])
    print(json.dumps({'product': CFG['product'],
        'archive': [str(p.relative_to(ROOT)) for p in sorted(OUTROOT.rglob('*')) if p.is_file() and 'sooplin' in str(p)]}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
