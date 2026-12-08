"""Build and preflight the Gachon-gil review masters (3T and 5T presets)."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
from itertools import combinations
import json
from math import acos, cos, pi, sin
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tmp/pylibs'))

import cv2
import numpy as np
from PIL import Image
import pymupdf as fitz
from pypdf import PdfReader
from scipy.ndimage import gaussian_filter1d
from shapely import affinity
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from artifact_hash import artifact_sha256
from laser_paths import audit_path, cut_path
from slot_fit import mounting_slot_cuts
from vector_utils import layer, path, runvc, svg_doc
from verify_laser_paths import inspect_pdf, native_pdf

CFG = json.loads((ROOT/'configs/gachon_gil_diorama.json').read_text(encoding='utf-8'))
SRC = ROOT/CFG['source_pack']
OUTROOT = ROOT/'output'/CFG['output_dir']
TMP = ROOT/'tmp'/CFG['output_dir']
W, H = CFG['board_mm']
BASE_W, BASE_D = CFG['base_mm']
T = CFG['presets'][0]['part_thickness_mm']
TAB = CFG['tab_width_mm']
SLOT = CFG['slot_length_mm']
DEPTH = T-CFG['tab_bottom_clearance_mm']
SCALE = CFG['mm_per_png_pixel']
PPI = 300/25.4
RED, BLUE = '#ff0000', '#0000ff'


@dataclass(frozen=True)
class PieceSpec:
    id: str
    file: str
    source_px: list[int]
    scene_x_mm: float
    art_top_mm: float
    row_mm: float
    tabs_scene_x_mm: list[float]
    support_top_mm: float
    support_width_mm: float
    board_xy_mm: list[float]
    silhouette_close_mm: float = 0
    stem_fillet_radius_mm: float = 0
    stem_opening_mm: list[float] | None = None
    stem_min_leg_mm: float = 0

    @property
    def tab_entry_mm(self) -> float:
        return TAB+2*self.stem_fillet_radius_mm

    @property
    def slot_length_mm(self) -> float:
        return SLOT+2*self.stem_fillet_radius_mm


@dataclass(frozen=True)
class Standee:
    spec: PieceSpec
    body: Polygon
    cut: Polygon
    board_cut: Polygon
    board_xy: tuple[float, float]
    image: str
    source_alpha: np.ndarray
    source_sha256: str
    min_load_mm: float
    neck_mm: float | None
    opening: Polygon | None


def reinforced_stem(spec: PieceSpec, outline: Polygon) -> tuple[Polygon, Polygon, Polygon]:
    """Add tangent root fillets and keep the opening separate for inside-first cutting."""
    cx = spec.tabs_scene_x_mm[0]-spec.scene_x_mm
    seat = spec.art_top_mm
    half = spec.support_width_mm/2
    radius = spec.stem_fillet_radius_mm
    require(len(spec.tabs_scene_x_mm) == 1 and radius >= 4, f'{spec.id}: reinforced stem config')
    edge = outline.intersection(LineString([(cx, 0), (cx, seat)])).bounds[3]
    # Exact circular blends into a flat book edge, tested across the full join.
    root = outline.intersection(LineString([(cx-half-radius, edge-.008),
                                            (cx+half+radius, edge-.008)]))
    require(root.length >= 2*(half+radius)-.001, f'{spec.id}: upper fillet needs a flat join')
    top = seat-spec.support_top_mm
    right = [(cx+half+radius-radius*sin(t), edge+radius-radius*cos(t))
             for t in np.linspace(0, pi/2, 33)]
    left = [(2*cx-x, y) for x, y in right[::-1]]
    web = Polygon([(cx-half-radius, top), (cx+half+radius, top), *right,
                   (cx+half, seat), (cx-half, seat), *left])
    # Root curves start tangent to the seat. The matching slot is sized for
    # their wide entry, not the narrower tongue at the bottom of the tab.
    tab_right = [(cx+TAB/2+radius-radius*sin(t), seat+radius-radius*cos(t))
                 for t in np.linspace(0, acos(1-DEPTH/radius), 33)]
    tab_left = [(2*cx-x, y) for x, y in tab_right[::-1]]
    tab = Polygon([(tab_left[-1][0], seat-.8), (tab_right[0][0], seat-.8),
                   *tab_right, *tab_left])
    require(spec.stem_opening_mm is not None, f'{spec.id}: missing stem opening')
    opening_w, opening_h = spec.stem_opening_mm
    oy = (edge+seat)/2
    opening = LineString([(cx, oy-(opening_h-opening_w)/2),
                          (cx, oy+(opening_h-opening_w)/2)]).buffer(opening_w/2, quad_segs=32)
    require(spec.stem_min_leg_mm >= 12 and web.contains(opening)
            and web.boundary.distance(opening) >= spec.stem_min_leg_mm,
            f'{spec.id}: insufficient material around the stem opening')
    return web, tab, opening


def require(condition: bool, detail: str) -> None:
    if not condition:
        raise ValueError(detail)


def rounded(x: float, y: float, w: float, h: float, radius: float) -> Polygon:
    return box(x+radius, y+radius, x+w-radius, y+h-radius).buffer(radius, quad_segs=24)


def silhouette(alpha: np.ndarray, close_mm: float) -> Polygon:
    # Trace the supplied alpha at PNG resolution. Closing the backdrop fills
    # narrow notches in the extraction, not the print; no alpha is discarded.
    mask = (alpha > 8).astype('uint8')
    if close_mm:
        r = round(close_mm/SCALE)
        mask = cv2.copyMakeBorder(mask, r, r, r, r, cv2.BORDER_CONSTANT, value=0)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*r+1, 2*r+1))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)[r:-r, r:-r]
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    polygons = []
    for contour in contours:
        require(len(contour) >= 8, 'Alpha island too small to trace')
        points = gaussian_filter1d(
            contour[:, 0, :].astype(float), CFG['contour_sigma_px'], axis=0, mode='wrap')
        polygons.append(Polygon((points+.5)*SCALE).buffer(0))
    buffered = unary_union(polygons).buffer(CFG['clear_border_mm'], quad_segs=20)
    require(buffered.geom_type == 'Polygon', 'Alpha requires more than one acrylic profile')
    return Polygon(buffered.exterior)


def make_standee(spec: PieceSpec, board_shift: dict | None = None) -> Standee:
    src = SRC/spec.file
    data = src.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        require(image.mode == 'RGBA' and list(image.size) == spec.source_px, spec.file)
        alpha = np.array(image.getchannel('A'))
    w, h = (v*SCALE for v in spec.source_px)
    # This fixed scale makes the supplied raster itself ~299 ppi: embed it directly.
    png = base64.b64encode(data).decode('ascii')
    ink = (f'<image width="{w:.6f}" height="{h:.6f}" '
           f'xlink:href="data:image/png;base64,{png}"/>')
    shoulder = spec.art_top_mm
    body = silhouette(alpha, spec.silhouette_close_mm)
    require(body.bounds[3] <= shoulder+.7, f'{spec.id}: excessive trim at shoulder')
    supports, tabs = [], []
    opening = None
    min_load = float('inf')
    for mx in spec.tabs_scene_x_mm:
        cx = mx-spec.scene_x_mm
        a, b = cx-TAB/2, cx+TAB/2
        half = spec.support_width_mm/2
        top = shoulder-spec.support_top_mm
        support = box(cx-half, top, cx+half, shoulder)
        # Require a continuous 12 mm load corridor at the attachment, not
        # a sum of separated line segments on either side of a notch.
        for y in np.linspace(top+.05, top+2, 9):
            contact = body.intersection(LineString([(cx-half, y), (cx+half, y)]))
            width = max((g.length for g in getattr(contact, 'geoms', [contact])), default=0)
            min_load = min(min_load, width, spec.support_width_mm, TAB)
        if spec.stem_fillet_radius_mm:
            web, tab, opening = reinforced_stem(spec, body)
            supports.append(web)
            tabs.append(tab)
            continue
        supports.append(support)
        if half <= TAB/2:
            # A stem narrower than its tab still needs ledges that seat on
            # both sides of the slot. These flares sit behind the platform.
            foot_half = SLOT/2+2
            supports.append(Polygon([
                (cx-half, shoulder-6), (cx+half, shoulder-6),
                (cx+foot_half, shoulder-2), (cx+foot_half, shoulder),
                (cx-foot_half, shoulder), (cx-foot_half, shoulder-2)]))
        tabs.append(Polygon([(a, shoulder-.8), (b, shoulder-.8),
                             (b, shoulder+DEPTH-.4), (b-.4, shoulder+DEPTH),
                             (a+.4, shoulder+DEPTH), (a, shoulder+DEPTH-.4)]))
    body = body.intersection(box(-500, -500, 500, shoulder))
    body = unary_union([body, *supports])
    require(body.geom_type == 'Polygon' and body.is_valid, f'{spec.id}: disconnected body')
    # Round acrylic-only transitions at supports, then clip back to the seat.
    if opening is None:
        body = Polygon(body.exterior).buffer(.7).buffer(-.7).intersection(
            box(-500, -500, 500, shoulder))
    cut = unary_union([body, *tabs]).simplify(.008, preserve_topology=True)
    require(cut.geom_type == 'Polygon' and cut.is_valid and not cut.interiors,
            f'{spec.id}: invalid laser profile')
    for mx in spec.tabs_scene_x_mm:
        cx = mx-spec.scene_x_mm
        y = shoulder if opening is not None else shoulder+.15
        section = tabs[0].intersection(LineString([(cx-TAB, y), (cx+TAB, y)])) if opening is not None \
            else cut.intersection(LineString([(cx-TAB, y), (cx+TAB, y)]))
        require(abs(section.length-spec.tab_entry_mm) < .001, f'{spec.id}: tab entry width')
        foot = body.intersection(LineString([(cx-2*TAB, shoulder-.15), (cx+2*TAB, shoulder-.15)]))
        require(foot.length >= spec.slot_length_mm+2, f'{spec.id}: tab shoulder width')
    require(min_load >= CFG['load_path_floor_mm'], f'{spec.id}: load path {min_load:.3f} mm')
    require(abs(cut.bounds[3]-shoulder-DEPTH) < .001, f'{spec.id}: tab depth')
    neck = None
    material = cut if opening is None else cut.difference(opening)
    for k in range(1, 16):
        eroded = material.buffer(-k*.25, quad_segs=16)
        if sum(g.area > .001 for g in getattr(eroded, 'geoms', [eroded])) > 1:
            neck = 2*(k*.25-.125)
            break
    require(neck is None or neck >= CFG['min_feature_mm'], f'{spec.id}: features {neck} mm')
    xy = [v+o for v, o in zip(spec.board_xy_mm, (board_shift or {}).get(spec.id, (0, 0)))]
    dx, dy = (v-minimum for v, minimum in zip(xy, cut.bounds[:2]))
    return Standee(spec, body, cut, affinity.translate(cut, dx, dy), (dx, dy),
                   ink, alpha, hashlib.sha256(data).hexdigest(), min_load, neck, opening)


def place_image(part: Standee, xy: tuple[float, float]) -> str:
    return f'<g id="{part.spec.id}" transform="translate({xy[0]:.6f} {xy[1]:.6f})">{part.image}</g>'


def vc_job(source: Path, *jobs: tuple[str, dict[str, str | int | bool]]) -> str:
    script = TMP/f'{source.stem}_commands.json'
    script.write_text(json.dumps([{'command': name, 'params': args} for name, args in jobs]))
    return runvc(['run', '--in', source, '--commands', script])


def preview(name: str, w: float, h: float, content: str) -> None:
    svg = TMP/f'{name}.svg'
    svg.write_text(svg_doc(w, h, content), encoding='utf-8')
    pdf = svg.with_suffix('.pdf')
    runvc(['convert', svg, pdf])
    with fitz.open(pdf) as doc:
        doc[0].get_pixmap(matrix=fitz.Matrix(2.3, 2.3), alpha=False).save(
            OUT/'preview'/f'{name}.png')


def text(x: float, y: float, value: str, color: str, size: float = 3.5) -> str:
    return f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" font-family="Arial">{value}</text>'


def assembly(parts: list[Standee], plate: Polygon, slots: list[Polygon]) -> None:
    ox, seat = 12, 168
    edge, label = '#cec4b5', '#f4eade'
    content = '<rect width="100%" height="100%" fill="#383039"/>'
    content += text(12, 10, CFG['product'], label, 5)
    content += text(12, 16, f'ASSEMBLED FRONT  /  {T} MM CLEAR ACRYLIC', label, 2.6)
    content += (f'<rect x="{ox}" y="{seat}" width="{BASE_W}" height="{T}" rx="1" '
                f'fill="#5d535e" stroke="{edge}" stroke-width=".23"/>')
    for p in parts:
        xy = ox+p.spec.scene_x_mm, seat-p.spec.art_top_mm
        content += (f'<g transform="translate({xy[0]:.6f} {xy[1]:.6f})">'
                    + path(cut_path(p.body.simplify(.008)), 'none', edge, .16)
                    + (path(cut_path(p.opening), 'none', edge, .16) if p.opening is not None else '')
                    +p.image+'</g>')
    content += text(12, 181, 'BASE PLAN  /  BACK EDGE AT TOP', label, 2.6)
    content += f'<g transform="translate({ox} 185)">'
    content += path(cut_path(plate), '#4c414d', edge, .22)
    content += ''.join(path(cut_path(s), '#383039', edge, .18) for s in slots)+'</g>'
    preview('assembly', 204, 251, content)


def check_print(parts: list[Standee]) -> dict[str, float]:
    with Image.open(OUT/'01_PRINT_300ppi.png') as png:
        require(png.mode == 'RGBA' and png.size == (round(W*PPI), round(H*PPI))
                and abs(png.info['dpi'][0]-300) < .1, 'Print grid or DPI')
        arr = np.asarray(png)
    w, h = W, H
    alpha = arr[..., 3]
    blue = (arr[..., 2] > 240) & (arr[..., 0] < 10) & (arr[..., 1] < 10)
    for x, y in [(w/2, 4), (w/2, h-4), (4, h/2), (w-4, h/2)]:
        u, v = round(x*PPI), round(y*PPI)
        require((blue & (alpha > 150))[v-3:v+4, u-3:u+4].any(), 'Reference side missing')
    ink = (alpha > 8) & ~blue
    allowed = np.zeros(alpha.shape, dtype='uint8')
    minimum = {}
    for p in parts:
        mask = np.zeros(alpha.shape, dtype='uint8')
        cv2.fillPoly(mask, [np.rint(np.asarray(p.board_cut.exterior.coords)*PPI).astype('int32')], 1)
        if p.opening is not None:
            hole = affinity.translate(p.opening, *p.board_xy)
            cv2.fillPoly(mask, [np.rint(np.asarray(hole.exterior.coords)*PPI).astype('int32')], 0)
        allowed |= mask
        printed = ink & mask.astype(bool)
        x, y = (round(v*PPI) for v in p.board_xy)
        hpx, wpx = p.source_alpha.shape
        rw, rh = round(wpx*SCALE*PPI), round(hpx*SCALE*PPI)
        expected = cv2.resize(p.source_alpha, (rw, rh), interpolation=cv2.INTER_LINEAR) > 128
        actual = alpha[y:y+rh, x:x+rw] > 128
        require(np.sum(actual & expected)/np.sum(actual | expected) > .95, f'{p.spec.id}: print registration')
        dist = cv2.distanceTransform(mask, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)/PPI
        # One grid cell of conservative allowance for rasterized cut boundary.
        minimum[p.spec.id] = round(float(dist[printed].min())-1/PPI, 3)
        require(minimum[p.spec.id] >= .5, f'{p.spec.id}: ink-to-cut {minimum[p.spec.id]} mm')
        for mx in p.spec.tabs_scene_x_mm:
            u = round((p.board_xy[0]+mx-p.spec.scene_x_mm)*PPI)
            v = round((p.board_xy[1]+p.spec.art_top_mm+DEPTH/2)*PPI)
            require(alpha[v, u] == 0, f'{p.spec.id}: ink in tab')
    require(not (ink & ~allowed.astype(bool)).any(), 'Unregistered ink outside standees')
    return minimum


def check_formats(expected: list[Polygon]) -> dict[str, dict[str, str | int]]:
    native = OUT/'02_MASTER.vectorcraft'
    target = TMP/'native_cut.pdf'
    require(native_pdf(native, target), 'Native cutting layer missing')
    # SVG contours are audited directly below, then checked after conversion too.
    for name in ('02_MASTER.svg', '03_CUT_ONLY.svg'):
        root = ET.parse(OUT/name).getroot()
        cut = next(e for e in root if e.get('id') == '1_LASER_CUT')
        require(len(cut) == len(expected), f'{name}: path count')
        for element, polygon in zip(cut, expected):
            stats, actual = audit_path(element.attrib['d'])
            require(element.get('stroke') == RED and element.get('fill') == 'none'
                    and stats['segments'] > 0 and actual.boundary.hausdorff_distance(polygon.boundary) <= .036,
                    f'{name}: cut changed')
    files = {'03_CUT_ONLY.svg': OUT/'03_CUT_ONLY.pdf', '02_MASTER.svg': OUT/'02_MASTER.pdf',
             '03_CUT_ONLY.pdf': OUT/'03_CUT_ONLY.pdf', '02_MASTER.pdf': OUT/'02_MASTER.pdf',
             '02_MASTER.ai': OUT/'02_MASTER.ai', native.name: target}
    result = {}
    for name, pdf in files.items():
        info = inspect_pdf(pdf)
        require(info is not None and not info['errors'] and info['contours'] == len(expected)
                and info['outer_contours'] == 5 and info['minimum_piece_gap_mm'] >= 6
                and all(abs(a-b) < .01 for a, b in zip(info['dimensions_mm'], (W, H))),
                f'{name}: {info}')
        result[name] = {k: info[k] for k in ('contours', 'segments', 'curves')}
        result[name]['sha256'] = artifact_sha256(OUT/name)
    return result


def prune_archive(folder: Path, keep_previews: bool) -> None:
    """Keep the A3-relevant masters and (first preset) review previews only."""
    keep = {'02_MASTER.ai', '03_CUT_ONLY.pdf', 'validation_report.json'}
    for file in sorted(folder.iterdir()):
        if file.is_file() and file.name not in keep:
            file.unlink()
    preview = folder/'preview'
    if preview.is_dir():
        for file in sorted(preview.iterdir()):
            if not (keep_previews and file.suffix == '.png'):
                file.unlink()
        if not any(preview.iterdir()):
            preview.rmdir()


def build(preset: dict) -> None:
    """Build one thickness preset; T is plate AND slot width (Sooplin preset pattern)."""
    global T, DEPTH, OUT
    T = preset['part_thickness_mm']
    DEPTH = T-CFG['tab_bottom_clearance_mm']
    OUT = OUTROOT/preset['name']
    shift = preset.get('board_xy_shift_mm', {})
    TMP.mkdir(parents=True, exist_ok=True)
    (OUT/'preview').mkdir(parents=True, exist_ok=True)
    parts = [make_standee(PieceSpec(**spec), shift) for spec in CFG['pieces']]
    require([p.spec.row_mm for p in parts] == sorted({p.spec.row_mm for p in parts}, reverse=True),
            'Expected four distinct rows ordered back to front')
    base = rounded(0, 0, BASE_W, BASE_D, CFG['base_corner_radius_mm'])
    bx, by = [v+o for v, o in zip(CFG['base_board_xy_mm'], shift.get('base', (0, 0)))]
    slots = [rounded(mx-p.spec.slot_length_mm/2, BASE_D-p.spec.row_mm-T/2,
                     p.spec.slot_length_mm, T, CFG['slot_corner_radius_mm'])
             for p in parts for mx in p.spec.tabs_scene_x_mm]
    for slot in slots:
        require(base.contains(slot) and base.boundary.distance(slot) > 8, 'Slot edge clearance')
    slot_gap = min(a.distance(b) for a, b in combinations(slots, 2))
    require(slot_gap >= 2.99, f'Slot gap {slot_gap} mm')
    gaps = {}
    for a, b in combinations(parts, 2):
        def front(p: Standee) -> Polygon:
            return affinity.translate(p.body, p.spec.scene_x_mm, -p.spec.art_top_mm)
        if front(a).intersects(front(b)):
            gap = abs(a.spec.row_mm-b.spec.row_mm)-T
            require(gap >= CFG['depth_air_mm'], f'{a.spec.id}/{b.spec.id}: depth air')
            gaps[f'{a.spec.id}/{b.spec.id}'] = gap
    require(bool(gaps), 'Assembly has no overlapping silhouettes')
    for p in parts:
        a, _, b, _ = p.body.bounds
        require(0 <= a+p.spec.scene_x_mm < b+p.spec.scene_x_mm <= BASE_W,
                f'{p.spec.id}: base overhang')
    outsides = [p.board_cut for p in parts]+[affinity.translate(base, bx, by)]
    gap = min(a.distance(b) for a, b in combinations(outsides, 2))
    require(gap >= 6 and all(box(8, 8, W-8, H-6).contains(p) for p in outsides), 'Board spacing')
    openings = [affinity.translate(p.opening, *p.board_xy) for p in parts if p.opening is not None]
    slot_cuts = mounting_slot_cuts(outsides[-1], [affinity.translate(s, bx, by) for s in slots],
                                  preset['name'], __file__)
    polygons = [p for _, p in slot_cuts]+openings+outsides
    contours = [c for c, _ in slot_cuts]+[cut_path(poly) for poly in openings+outsides]
    art = layer('3_ARTWORK', ''.join(place_image(p, p.board_xy) for p in parts))
    ref = layer('2_CORNER_REFERENCE', f'<rect x="4" y="4" width="{W-8}" height="{H-8}" '
                f'fill="none" stroke="{BLUE}" stroke-width=".3"/>')
    cut = layer('1_LASER_CUT', ''.join(path(c, 'none', RED, .001) for c in contours))
    for stem, body in [('01_PRINT', art+ref), ('02_MASTER', art+ref+cut), ('03_CUT_ONLY', cut)]:
        svg = OUT/f'{stem}.svg'
        svg.write_text(svg_doc(W, H, body, CFG['product']), encoding='utf-8')
        if stem != '02_MASTER':
            runvc(['convert', svg, OUT/f'{stem}.pdf'])
    master = OUT/'02_MASTER.svg'
    vc_job(master,
           ('document.setUnits', {'units': 'Millimeters'}),
           ('document.save', {'path': str(OUT/'02_MASTER.vectorcraft'), 'format': 'vectorcraft', 'compress': False}),
           ('document.export', {'path': str(OUT/'02_MASTER.ai'), 'format': 'ai',
                                'createLayers': True, 'preserveEditing': True}),
           ('document.export', {'path': str(OUT/'02_MASTER.pdf'), 'format': 'pdf', 'createLayers': True}))
    vc_job(OUT/'01_PRINT.svg', ('document.export', {'path': str(OUT/'01_PRINT_300ppi.png'),
           'format': 'png', 'ppi': 300, 'background': 'transparent', 'includeArtboardFill': False}))
    reader = PdfReader(OUT/'02_MASTER.ai')
    names = [ref.get_object()['/Name'] for ref in reader.trailer['/Root']['/OCProperties']['/OCGs']]
    require(names == ['3_ARTWORK', '2_CORNER_REFERENCE', '1_LASER_CUT'], f'AI layers: {names}')
    ink = check_print(parts)
    audits = check_formats(polygons)
    assembly(parts, base, slots)
    preview('pieces', W, H, '<rect width="100%" height="100%" fill="#fffdf8"/>'
            +art+ref+''.join(path(c, 'none', RED, .16) for c in contours)
            +text(275, 234, f'{W} x {H} MM  /  {preset["name"]}', '#383039', 4)
            +text(275, 242, f'{len(outsides)} PIECES  /  {len(slots)} SLOTS', '#383039', 3.5)
            +text(275, 250, 'Red shown thicker for review', '#383039', 3))
    stem, = (p for p in parts if p.opening is not None)
    cx = stem.spec.tabs_scene_x_mm[0]-stem.spec.scene_x_mm
    left, top = cx-30, stem.opening.bounds[1]-23
    preview('stem_detail', 60, stem.cut.bounds[3]-top+5,
            '<rect width="100%" height="100%" fill="#fffdf8"/>'
            +f'<g transform="translate({-left} {-top})">'
            +path(cut_path(stem.cut), 'none', RED, .13)
            +path(cut_path(stem.opening), 'none', RED, .13)+'</g>')
    report = {'product': CFG['product'], 'board_mm': [W, H], 'base_mm': [BASE_W, BASE_D, T],
              'mm_per_native_pixel': SCALE*10, 'mm_per_png_pixel': SCALE,
              'nominal_clear_rim_mm': CFG['clear_border_mm'], 'silhouette_sigma_png_px': CFG['contour_sigma_px'],
              'tab_mm': [TAB, DEPTH], 'slot_mm': [SLOT, T], 'tab_bottom_clearance_mm': T-DEPTH,
              'total_pieces': len(outsides), 'slots': len(slots), 'closed_paths': len(polygons),
              'min_board_gap_mm': round(gap, 3), 'min_slot_gap_mm': round(slot_gap, 3),
              'depth_air_mm': gaps, 'same_row_clearance': 'N/A: one standing piece per row',
              'ai_layers': names, 'assets_resampled': False, 'formats': audits, 'pieces': [],
              'concept_sha256': artifact_sha256(SRC/CFG['concept']),
              'release_status': 'Registered as optional A3 group 09_gachon_gil for owner preview; final on approval',
              'preset': preset,
              'fit_status': 'Physical fit, kerf and optical appearance untested; no coupons'}
    _, fitted_stem = audit_path(cut_path(stem.cut))
    _, fitted_opening = audit_path(cut_path(stem.opening))
    leg = fitted_stem.boundary.distance(fitted_opening.boundary)
    require(leg >= stem.spec.stem_min_leg_mm, 'Fitted stem leg is too narrow')
    report['book_stem'] = {'web_mm': stem.spec.support_width_mm, 'min_leg_mm': round(leg, 3),
                           'opening_mm': stem.spec.stem_opening_mm,
                           'book_and_tab_root_radius_mm': stem.spec.stem_fillet_radius_mm,
                           'tab_entry_mm': stem.spec.tab_entry_mm,
                           'slot_mm': [stem.spec.slot_length_mm, T]}
    for p in parts:
        x0, y0, x1, y1 = p.cut.bounds
        report['pieces'].append({
            'id': p.spec.id, 'file': p.spec.file, 'sha256': p.source_sha256,
            'art_mm': [round(n*SCALE, 3) for n in p.spec.source_px],
            'cut_mm': [round(x1-x0, 3), round(y1-y0, 3)],
            'standing_height_above_base_mm': round(p.spec.art_top_mm-y0, 3),
            'row_from_front_mm': p.spec.row_mm, 'tabs_scene_x_mm': p.spec.tabs_scene_x_mm,
            'load_path_mm': round(p.min_load_mm, 3), 'neck_mm': p.neck_mm,
            'min_print_to_cut_mm': ink[p.spec.id]})
    (OUT/'validation_report.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    prune_archive(OUT, keep_previews=preset is CFG['presets'][0])
    print(f'{CFG["product"]} [{preset["name"]}]: {W} x {H} mm; {len(outsides)} pieces; '
          f'{len(slots)} slots; {len(polygons)} closed paths; {len(audits)} cut formats passed')
    for name, stats in audits.items():
        print(f'  {name}: {stats["contours"]} contours, {stats["segments"]} segments, '
              f'{stats["curves"]} curves OK')


def main() -> None:
    for preset in CFG['presets']:
        build(preset)


if __name__ == '__main__':
    main()
