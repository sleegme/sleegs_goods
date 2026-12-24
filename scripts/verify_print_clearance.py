"""Independent ink-to-cut clearance checks on finished print and cut files.

The checker never uses generator geometry: it reopens the delivered PNG, white
plate and cut PDF/AI, measures pixel squares against cut centrelines, and fails
closed on missing or unmeasurable inputs.
"""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import argparse
import json
import math
import re
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tmp/pylibs'))
sys.path.insert(0, str(ROOT / 'scripts'))

import numpy as np
import pymupdf as fitz
import shapely
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.spatial import cKDTree
from shapely.geometry import Polygon, box
from shapely.ops import nearest_points, unary_union
from svgpathtools import CubicBezier, Line, parse_path

from artifact_hash import artifact_sha256
from build_a3_release import MM, polygon_of
from laser_paths import flatten_cubic
from slot_fit import CONFIG, extra_nominals, len_slot_fit, product_revisions
from verify_laser_paths import contours

PITCH = 25.4 / 300
HALF_DIAG = PITCH * math.sqrt(2) / 2
EXACT_FLATNESS = 1e-4
DENSE_STEP = 0.01
DECISION_EPS = 1e-4
PAGE_MM = (420.0, 297.0)
PNG_SIZE = (4961, 3508)
REFERENCE_INSET = 4.0
REFERENCE_LINE = 0.3
# Everything our builders emit in a cut page. Clips, dashes, transparency, layers, images and text all need another operator.
CUT_OPERATORS = {b'q', b'Q', b'm', b'l', b'c', b'h', b're', b'w', b'RG', b'S'}
RELEASE_MEMBERS = ('01_PRINT_300ppi.png', '03_CUT_ONLY.pdf', '04_WHITE_INK_MASK_300ppi.png', 'validation.json')


@dataclass
class SheetSource:
    label: str
    kind: str
    print_data: bytes
    cut_data: bytes
    cut_name: str
    white_data: bytes | None = None
    metadata: dict | None = None


def load_config():
    return json.loads((ROOT / 'configs/a3_release.json').read_text(encoding='utf-8'))


def clearance_config(cfg=None):
    cfg = cfg or load_config()
    block = cfg.get('print_clearance', {})
    return {
        'threshold': float(block.get('min_ink_to_cut_mm', 3.0)),
        'design_allowance': float(block.get('design_allowance_mm', 0.25)),
        'include_inner': bool(block.get('include_inner_cuts', True)),
        'alpha_min': int(block.get('ink_alpha_min_8bit', 1)),
        'inset': float(cfg.get('reference_inset_mm', REFERENCE_INSET)),
        'canvas': tuple(cfg.get('canvas_mm', PAGE_MM)),
        'piece_gap': float(cfg.get('piece_gap_mm', 3.0)),
        'page_margin': float(cfg.get('page_margin_mm', 8.0)),
    }


def _one(names, prefix, suffix, label, required=True):
    found = [n for n in names if n.startswith(prefix) and n.endswith(suffix)]
    if len(found) > 1 or (required and not found):
        raise ValueError(f'{label}: expected one {prefix}*{suffix}, found {len(found)}')
    return found[0] if found else None


def _release_sheet(names, read, prefix, label):
    missing = [name for name in RELEASE_MEMBERS if prefix + name not in names]
    if missing:
        raise ValueError(f'{label}: missing {missing}')
    art, cut, white, validation = (prefix + name for name in RELEASE_MEMBERS)
    return SheetSource(label, 'release', read(art), read(cut), cut, read(white), json.loads(read(validation)))


def _delivery_sheet(names, read, prefix, label):
    folder = prefix + 'delivery/'
    art = _one(names, folder, '_PRINT.png', label)
    cut = _one(names, folder, '_CUT_WITH_BLUE.ai', label)
    white = _one(names, folder, '_WHITE.png', label, required=False)
    audit = prefix + 'audit/registration.json'
    if audit not in names:
        raise ValueError(f'{label}: missing {audit}')
    metadata = json.loads(read(audit))
    outputs = metadata.get('outputs', {})
    for name in sorted({*outputs, *(member[len(prefix):] for member in (art, cut, white) if member)}):
        if prefix + name not in names or artifact_sha256(name, read(prefix + name)) != outputs.get(name):
            raise ValueError(f'{label}: {name} is missing or differs from the audited file')
    return SheetSource(label, 'delivery', read(art), read(cut), cut, read(white) if white else None, metadata)


def _sheets(label, names, read):
    """Every sheet folder and every prefix that owns a sheet member is a sheet, so a missing member is an error, not a skip."""
    packages = {match.group(1) for n in names if (match := re.match(r'((?:.*/)?)(?:delivery|review|audit)/', n))}
    releases = {n[:-len(name)] for n in names for name in RELEASE_MEMBERS if n == name or n.endswith('/' + name)}
    releases |= {match.group(1) for n in names if (match := re.match(r'((?:.*/)?sheet_\d+/)', n))}
    if not packages and not releases:
        raise ValueError(f'{label}: no release sheet or delivery folder')
    return [build(names, read, prefix, f'{label}:{prefix.rstrip("/")}' if prefix else label)
            for build, prefixes in [(_delivery_sheet, packages), (_release_sheet, releases)]
            for prefix in sorted(prefixes)]


def open_archive(path):
    """Open a ZIP for reading, refusing member names that would land on one file: extraction and reads by name hide all but one copy."""
    archive = zipfile.ZipFile(path)
    names = [name.rstrip('/') for name in archive.namelist()]
    unclear = [name for name in names if '\\' in name or {'', '.', '..'} & set(name.split('/'))]
    if unclear or len({name.casefold() for name in names}) != len(names):
        archive.close()
        raise ValueError(f'{path}: duplicate or ambiguous ZIP member names')
    return archive


def discover(path):
    path = Path(path)
    if path.is_dir():
        root = path.parent if path.name == 'delivery' else path
        names = [p.relative_to(root).as_posix() + '/' * p.is_dir() for p in root.rglob('*')]
        return _sheets(root.name, names, lambda name: (root / name).read_bytes())
    if not zipfile.is_zipfile(path):
        raise ValueError(f'{path}: missing input or not a ZIP archive')
    with open_archive(path) as zf:
        return _sheets(path.stem, zf.namelist(), zf.read)


def slot_dimensions():
    tabs = {None} | {tab for rev in product_revisions().values() for tab in extra_nominals(rev).values()}
    return {len_slot_fit(thickness, tab) for thickness in CONFIG['len_slot_fit']['thickness'] for tab in tabs}


def contour_kind(poly, outer_polys, slots):
    if not outer_polys:
        return 'opening'
    if any(outer.contains(poly) for outer in outer_polys if not outer.equals(poly)):
        rect = np.array(poly.minimum_rotated_rectangle.exterior.coords)
        sides = sorted([np.hypot(*(rect[1] - rect[0])), np.hypot(*(rect[2] - rect[1]))], reverse=True)
        if any(abs(sides[0] - length) < .005 and abs(sides[1] - width) < .005 for length, width in slots):
            return 'slot'
        return 'opening'
    return 'outer'


def parse_cut(source, cfg, require_blue):
    doc = fitz.open(stream=source.cut_data, filetype='pdf')
    errors = []
    if len(doc) != 1:
        errors.append(f'cut file has {len(doc)} pages')
    page = doc[0]
    if page.rotation != 0:
        errors.append(f'cut page rotation {page.rotation}')
    width_mm = page.rect.width / MM
    height_mm = page.rect.height / MM
    if abs(width_mm - PAGE_MM[0]) > .01 or abs(height_mm - PAGE_MM[1]) > .01:
        errors.append(f'cut page size {width_mm:.4f} x {height_mm:.4f} mm')
    if any(rect != page.rect for rect in (page.mediabox, page.cropbox, page.trimbox, page.artbox, page.bleedbox)):
        errors.append('cut page boxes are not all the full sheet')
    if page.first_annot or page.first_widget or page.first_link:
        errors.append('cut page has annotations')
    unknown = {token for token in page.read_contents().split()
               if token not in CUT_OPERATORS and not re.fullmatch(rb'[+-]?(\d+\.?\d*|\.\d+)', token)}
    if unknown:
        errors.append(f'cut page uses unexpected drawing commands: {sorted(unknown)[:5]}')
    entries = []
    blue_drawings = []
    for index, drawing in enumerate(page.get_drawings()):
        color = drawing.get('color')
        fill = drawing.get('fill')
        if color is not None and color[0] > .99 and color[1] < .01 and color[2] < .01:
            if fill is not None:
                errors.append(f'red cut drawing {index} has a fill')
            if abs(drawing['width'] / MM - .001) > .0001:
                errors.append(f'red cut drawing {index} stroke width {drawing["width"] / MM:.6f} mm')
            try:
                paths = contours(drawing)
            except ValueError as exc:
                errors.append(f'red cut drawing {index}: {exc}')
                continue
            for subpath, path in enumerate(paths):
                try:
                    line, flat_error = cut_line(path)
                    if not line.is_ring:
                        raise ValueError('cut contour crosses or retraces itself')
                    poly = Polygon(line.coords)
                except Exception as exc:
                    errors.append(f'red cut {index}:{subpath}: {exc}')
                    continue
                entries.append({'path': path, 'poly': poly, 'line': line, 'flat_error': flat_error,
                                'drawing': index, 'subpath': subpath})
        elif color is not None and color[2] > .99 and color[0] < .01 and color[1] < .01:
            blue_drawings.append((index, drawing))
        else:
            errors.append(f'non-red cut content in drawing {index}: color={color} fill={fill}')
    if require_blue and len(blue_drawings) != 1:
        errors.append(f'expected one blue corner reference, found {len(blue_drawings)}')
    if len(blue_drawings) > 1:
        errors.append('more than one blue drawing')
    blue_info = None
    if blue_drawings:
        index, drawing = blue_drawings[0]
        fill = drawing.get('fill')
        try:
            paths = contours(drawing)
            line = cut_line(paths[0])[0] if len(paths) == 1 else None
            expected = (cfg['inset'], cfg['inset'], cfg['canvas'][0] - cfg['inset'], cfg['canvas'][1] - cfg['inset'])
            ok = (line is not None and fill is None and same_outline(line, box(*expected).exterior, .01) and
                  abs(drawing['width'] / MM - REFERENCE_LINE) < .001)
            blue_info = {'drawing': index, 'bounds_mm': list(line.bounds) if line is not None else None,
                         'expected_bounds_mm': list(expected), 'ok': bool(ok)}
            if not ok:
                errors.append('blue corner reference geometry does not match the configured rectangle')
        except Exception as exc:
            errors.append(f'blue corner reference: {exc}')
    if not entries:
        errors.append('no red cut contours')
    return {'entries': entries, 'errors': errors, 'page_mm': [width_mm, height_mm],
            'blue': blue_info}


def cut_line(path, tolerance=EXACT_FLATNESS):
    points = []
    curved = False
    for segment in parse_path(path):
        if isinstance(segment, Line):
            if not points:
                points.append((segment.start.real, segment.start.imag))
            points.append((segment.end.real, segment.end.imag))
        elif isinstance(segment, CubicBezier):
            curved = True
            curve = np.array([[z.real, z.imag] for z in
                              [segment.start, segment.control1, segment.control2, segment.end]])
            flat = flatten_cubic(curve, tolerance)
            if not points:
                points.append(tuple(flat[0]))
            points.extend(tuple(point) for point in flat[1:])
        else:
            raise ValueError(f'unsupported cut segment {type(segment).__name__}')
    if len(points) < 2:
        raise ValueError('degenerate cut contour')
    return shapely.LineString(points), (tolerance if curved else 0.0)


def same_outline(line, other, tolerance):
    """Whether two closed lines follow each other along their whole length, not just at bounds or corners."""
    return bool(line.is_ring and other.buffer(tolerance).covers(line) and line.buffer(tolerance).covers(other))


def blue_reference(rgba, cfg):
    """Compare the print's reference with a fresh drawing of the configured rectangle.

    Only the pixels of that drawing are reference; blue anywhere else is ink and fails the region check.
    """
    width, height = cfg['canvas']
    doc = fitz.open()
    page = doc.new_page(width=width * MM, height=height * MM)
    page.draw_rect(fitz.Rect(cfg['inset'] * MM, cfg['inset'] * MM, (width - cfg['inset']) * MM, (height - cfg['inset']) * MM),
                   color=(0, 0, 1), width=REFERENCE_LINE * MM)
    pix = page.get_pixmap(dpi=300, alpha=True)
    expected = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 4)
    doc.close()
    if rgba.shape != expected.shape:
        return np.zeros(rgba.shape[:2], dtype=bool), {'ok': False, 'pixels': 0}
    mask = expected[:, :, 3] > 0
    drawn = rgba[mask].astype(np.int16)
    # Edge pixels may differ by a sixteenth of a pixel of coverage between renderer builds.
    differs = np.any(drawn[:, :3] != (0, 0, 255), axis=1) | (np.abs(drawn[:, 3] - expected[mask][:, 3]) > 16)
    return mask, {'ok': not differs.any(), 'pixels': len(drawn), 'differing_pixels': int(differs.sum())}


def match_metadata(entries, metadata):
    if not metadata or not metadata.get('parts'):
        return {}, ['no part metadata; cut contours cannot be matched to pieces'], []
    parts = metadata['parts']
    assignments = {}
    errors = []
    used = set()
    expected_rows = []
    for part_index, part in enumerate(parts):
        for path_index, coords in enumerate(part.get('expected_paths', [])):
            expected_rows.append((part_index, path_index, Polygon(coords)))
    for part_index, path_index, expected in expected_rows:
        choices = [i for i, entry in enumerate(entries)
                   if i not in used and all(abs(a - b) < .01 for a, b in zip(expected.bounds, entry['poly'].bounds))]
        if not choices:
            errors.append(f'missing cut contour for {parts[part_index].get("id", part_index)} path {path_index}')
            continue
        delta, index = min((expected.boundary.hausdorff_distance(entries[i]['poly'].boundary), i) for i in choices)
        # Equal length as well as equal position, so the cutter cannot travel any stretch twice.
        extra = polygon_of(entries[index]['path']).exterior.length - expected.exterior.length
        if delta > .002 or abs(extra) > .002 or not same_outline(entries[index]['line'], expected.boundary, .002):
            errors.append(f'changed cut contour for {parts[part_index].get("id", part_index)} path {path_index}: '
                          f'{delta:.6f} mm away, {extra:+.6f} mm longer')
            continue
        used.add(index)
        entries[index]['deviation_mm'] = float(delta)
        assignments[index] = (part_index, path_index)
    for index in range(len(entries)):
        if index not in used:
            errors.append(f'unexpected cut contour {index}')
    outer_path = {}
    for part_index, part in enumerate(parts):
        paths = part.get('expected_paths', [])
        if paths:
            outer_path[part_index] = max(range(len(paths)), key=lambda i: Polygon(paths[i]).area)
    return assignments, errors, [outer_path.get(i) for i in range(len(parts))]


def region_check(ink, entries, outer_indices, inner_indices):
    failures = []
    bad = np.zeros(ink.shape, dtype=bool)
    outer_polys = [entries[i]['poly'] for i in outer_indices]
    if not outer_polys:
        return [{'reason': 'no outer cut contours'}], bad
    union = unary_union(outer_polys)
    inside_any = np.zeros(ink.shape, dtype=bool)
    for poly in outer_polys:
        minx, miny, maxx, maxy = poly.bounds
        c0 = max(0, int(math.floor(minx / PITCH - .5)))
        c1 = min(ink.shape[1], int(math.ceil(maxx / PITCH - .5)) + 1)
        r0 = max(0, int(math.floor(miny / PITCH - .5)))
        r1 = min(ink.shape[0], int(math.ceil(maxy / PITCH - .5)) + 1)
        if c1 <= c0 or r1 <= r0:
            continue
        xs = (np.arange(c0, c1) + .5) * PITCH
        ys = (np.arange(r0, r1) + .5) * PITCH
        gx, gy = np.meshgrid(xs, ys)
        inside = shapely.contains_xy(poly, gx, gy)
        inside_any[r0:r1, c0:c1] |= inside
    outside = ink & ~inside_any
    if outside.any():
        ys, xs = np.where(outside)
        bad |= outside
        failures.append({'reason': 'ink outside every outer outline', 'pixels': int(len(xs)),
                         'bbox_mm': [(float(xs.min()) * PITCH), (float(ys.min()) * PITCH),
                                     (float(xs.max() + 1) * PITCH), (float(ys.max() + 1) * PITCH)]})
    distance_inside = ndimage.distance_transform_edt(inside_any)
    candidate = ink & inside_any & (distance_inside * PITCH < HALF_DIAG + PITCH)
    ys, xs = np.where(candidate)
    if len(xs):
        boxes = shapely.box((xs + .5) * PITCH - PITCH / 2, (ys + .5) * PITCH - PITCH / 2,
                            (xs + .5) * PITCH + PITCH / 2, (ys + .5) * PITCH + PITCH / 2)
        covered = shapely.covers(union, boxes)
        if not covered.all():
            bad_y = ys[~covered]
            bad_x = xs[~covered]
            bad[bad_y, bad_x] = True
            failures.append({'reason': 'ink pixel square crosses an outer outline', 'pixels': int(len(bad_x)),
                             'bbox_mm': [float(bad_x.min() * PITCH), float(bad_y.min() * PITCH),
                                         float((bad_x.max() + 1) * PITCH), float((bad_y.max() + 1) * PITCH)]})
    for index in inner_indices:
        poly = entries[index]['poly']
        minx, miny, maxx, maxy = poly.bounds
        pad = HALF_DIAG + PITCH
        c0 = max(0, int(math.floor((minx - pad) / PITCH - .5)))
        c1 = min(ink.shape[1], int(math.ceil((maxx + pad) / PITCH - .5)) + 1)
        r0 = max(0, int(math.floor((miny - pad) / PITCH - .5)))
        r1 = min(ink.shape[0], int(math.ceil((maxy + pad) / PITCH - .5)) + 1)
        if c1 <= c0 or r1 <= r0:
            continue
        sub = ink[r0:r1, c0:c1]
        if not sub.any():
            continue
        ys, xs = np.where(sub)
        px = (xs + c0 + .5) * PITCH
        py = (ys + r0 + .5) * PITCH
        distance = shapely.distance(shapely.points(px, py), poly)
        near = distance <= HALF_DIAG
        if not near.any():
            continue
        xs = xs[near]
        ys = ys[near]
        boxes = shapely.box((xs + c0 + .5) * PITCH - PITCH / 2, (ys + r0 + .5) * PITCH - PITCH / 2,
                            (xs + c0 + .5) * PITCH + PITCH / 2, (ys + r0 + .5) * PITCH + PITCH / 2)
        hit = shapely.intersects(boxes, poly)
        if hit.any():
            hit_x = xs[hit] + c0
            hit_y = ys[hit] + r0
            bad[hit_y, hit_x] = True
            kind = entries[index].get('kind', 'inner')
            failures.append({'reason': f'ink inside {kind} contour', 'contour': index,
                             'piece_id': entries[index].get('piece_id'), 'pixels': int(len(hit_x)),
                             'bbox_mm': [float(hit_x.min() * PITCH), float(hit_y.min() * PITCH),
                                         float((hit_x.max() + 1) * PITCH), float((hit_y.max() + 1) * PITCH)]})
    return failures, bad


def exact_contour(ink, edt_ink, line, flat_error):
    """Distance from the cut line to the nearest ink pixel square, searched without a guessed band.

    Every filter below keeps the true nearest square: a sample is at most HALF_DIAG from the centre of
    its raster pixel, a square reaches at most HALF_DIAG past its own centre, and any point of the line
    is at most half a step from a sample.
    """
    count = max(1, int(math.ceil(line.length / DENSE_STEP)))
    samples = shapely.get_coordinates(
        shapely.line_interpolate_point(line, np.linspace(0, line.length, count + 1)))
    cols, rows = np.floor(samples / PITCH).astype(int).T
    on_page = (cols >= 0) & (cols < ink.shape[1]) & (rows >= 0) & (rows < ink.shape[0])
    if not on_page.any():
        return None
    rows, cols = rows[on_page], cols[on_page]
    reach = float(edt_ink[rows, cols].min()) * PITCH + HALF_DIAG
    minx, miny, maxx, maxy = line.bounds
    c0 = max(0, int(math.floor((minx - reach) / PITCH)))
    c1 = min(ink.shape[1], int(math.ceil((maxx + reach) / PITCH)))
    r0 = max(0, int(math.floor((miny - reach) / PITCH)))
    r1 = min(ink.shape[0], int(math.ceil((maxy + reach) / PITCH)))
    raster = np.zeros((r1 - r0, c1 - c0), dtype=bool)
    raster[rows - r0, cols - c0] = True
    distance_to_cut = ndimage.distance_transform_edt(~raster) * PITCH
    sub = ink[r0:r1, c0:c1]
    ys, xs = np.where(sub & (distance_to_cut <= distance_to_cut[sub].min() + 3 * HALF_DIAG + DENSE_STEP))
    xs = xs + c0
    ys = ys + r0
    centre_distance = cKDTree(samples).query(np.column_stack([xs + .5, ys + .5]) * PITCH)[0]
    keep = centre_distance <= centre_distance.min() + HALF_DIAG + DENSE_STEP
    xs = xs[keep]
    ys = ys[keep]
    boxes = shapely.box(xs * PITCH, ys * PITCH, (xs + 1) * PITCH, (ys + 1) * PITCH)
    distances = shapely.distance(boxes, line)
    k = int(np.argmin(distances))
    cut_point, ink_point = nearest_points(line, boxes[k])
    return {'distance': float(distances[k]), 'lower': max(0.0, float(distances[k]) - flat_error),
            'ink_point_mm': [float(ink_point.x), float(ink_point.y)],
            'cut_point_mm': [float(cut_point.x), float(cut_point.y)],
            'pixel': [int(xs[k]), int(ys[k])], 'candidate_pixels': int(len(xs))}


def placement_check(entries, outer_indices, threshold, page_mm, page_margin):
    """Piece gaps and page margins from the finely flattened curves, less their flattening error."""
    polys = [(i, entries[i]['poly']) for i in outer_indices]
    failures = []
    pairs = []
    minimum = None
    for n, (i, poly) in enumerate(polys):
        for j, other in polys[:n]:
            distance = (entries[i]['line'].distance(entries[j]['line'])
                        - entries[i]['flat_error'] - entries[j]['flat_error'])
            minimum = distance if minimum is None else min(minimum, distance)
            intersection = poly.intersection(other)
            overlap = intersection.area > 1e-9
            containment = poly.contains(other) or other.contains(poly)
            if overlap or containment:
                failures.append({'reason': 'outer outlines overlap or contain another piece',
                                 'pieces': [entries[i].get('piece_id'), entries[j].get('piece_id')]})
            if distance < threshold - DECISION_EPS:
                failures.append({'reason': 'outer outline gap below threshold',
                                 'pieces': [entries[i].get('piece_id'), entries[j].get('piece_id')],
                                 'distance_mm': distance})
            pairs.append({'pieces': [entries[i].get('piece_id'), entries[j].get('piece_id')],
                          'distance_mm': distance, 'overlap': bool(overlap), 'containment': bool(containment)})
    page = box(0, 0, page_mm[0], page_mm[1])
    margins = []
    for i, poly in polys:
        minx, miny, maxx, maxy = poly.bounds
        margin = min(minx, miny, page_mm[0] - maxx, page_mm[1] - maxy) - entries[i]['flat_error']
        margins.append({'piece_id': entries[i].get('piece_id'), 'margin_mm': float(margin)})
        if margin < page_margin - DECISION_EPS or not page.covers(poly):
            failures.append({'reason': f'page margin below {page_margin} mm',
                             'piece_id': entries[i].get('piece_id'), 'margin_mm': float(margin)})
    return {'ok': not failures, 'failures': failures, 'pairs': pairs,
            'minimum_outer_gap_mm': minimum, 'margins': margins}


def check_sheet(source, cfg=None):
    cfg = cfg or load_config()
    cc = clearance_config(cfg)
    threshold = cc['threshold']
    report = {'label': source.label, 'kind': source.kind, 'cut_file': source.cut_name,
              'threshold_mm': threshold, 'decision_epsilon_mm': DECISION_EPS,
              'design_allowance_mm': cc['design_allowance'],
              'pixel_pitch_mm': PITCH, 'failures': []}
    try:
        image = Image.open(BytesIO(source.print_data))
        image.load()
    except Exception as exc:
        report['failures'].append(f'print PNG unreadable: {exc}')
        report['ok'] = False
        return report
    report['print'] = {'size_px': list(image.size), 'mode': image.mode,
                       'dpi': list(image.info.get('dpi', ())) if image.info.get('dpi') else None}
    if image.size != PNG_SIZE:
        report['failures'].append(f'print PNG size {image.size} != {PNG_SIZE}')
    if image.mode != 'RGBA':
        report['failures'].append(f'print PNG mode {image.mode} != RGBA')
    dpi = image.info.get('dpi')
    if not dpi or any(abs(value - 300) > .1 for value in dpi):
        report['failures'].append(f'print PNG dpi {dpi} != 300')
    rgba = np.array(image.convert('RGBA'))
    reference_mask, reference = blue_reference(rgba, cc)
    report['reference'] = reference
    if not reference['ok']:
        report['failures'].append('blue corner reference missing or misplaced')
    colour_ink = (rgba[:, :, 3] >= cc['alpha_min']) & ~reference_mask
    white_ink = np.zeros(colour_ink.shape, dtype=bool)
    if source.white_data is not None:
        try:
            white_image = Image.open(BytesIO(source.white_data))
            white_image.load()
            report['white'] = {'size_px': list(white_image.size), 'mode': white_image.mode,
                               'dpi': list(white_image.info.get('dpi', ())) if white_image.info.get('dpi') else None}
            if white_image.size != PNG_SIZE or white_image.mode != 'RGBA':
                report['failures'].append('white PNG must be 4961x3508 RGBA')
            white_dpi = white_image.info.get('dpi')
            if not white_dpi or any(abs(value - 300) > .1 for value in white_dpi):
                report['failures'].append(f'white PNG dpi {white_dpi} != 300')
            white_rgba = np.array(white_image.convert('RGBA'))
            white_ink = white_rgba[:, :, 3] >= cc['alpha_min']
        except Exception as exc:
            report['failures'].append(f'white PNG unreadable: {exc}')
    ink = colour_ink | white_ink
    report['ink_pixels'] = int(ink.sum())
    empty_ink = not bool(ink.any())
    if empty_ink:
        report['failures'].append('no ink pixels; clearance cannot be measured')
    cut = parse_cut(source, cc, source.kind == 'delivery')
    report['cut'] = {'page_mm': cut['page_mm'], 'blue': cut['blue'], 'contours': len(cut['entries'])}
    report['failures'].extend(cut['errors'])
    if cut['errors'] and not cut['entries']:
        report['ok'] = False
        return report
    entries = cut['entries']
    slots = slot_dimensions()
    assignments, match_errors, outer_paths = match_metadata(entries, source.metadata)
    report['failures'].extend(match_errors)
    classified_outers = [i for i, entry in enumerate(entries)
                         if not any(other['poly'].contains(entry['poly']) for j, other in enumerate(entries) if i != j)]
    if assignments:
        outer_indices = sorted({i for i, (part_index, path_index) in assignments.items()
                                if outer_paths[part_index] == path_index})
        for part_index, outer_index in enumerate(outer_paths):
            if outer_index is None or not any(assignments.get(i, (None, None))[0] == part_index and
                                              assignments.get(i, (None, None))[1] == outer_index
                                              for i in outer_indices):
                report['failures'].append(f'missing outer contour for part {source.metadata["parts"][part_index].get("id", part_index)}')
        if not outer_indices:
            outer_indices = classified_outers
    else:
        outer_indices = classified_outers
    outer_set = set(outer_indices)
    inner_indices = [i for i in range(len(entries)) if i not in outer_set]
    for i, entry in enumerate(entries):
        part_index, path_index = assignments.get(i, (None, None))
        if part_index is not None:
            entry['piece_id'] = source.metadata['parts'][part_index].get('id')
        else:
            entry['piece_id'] = None
        if i in outer_set:
            entry['kind'] = 'outer'
        else:
            entry['kind'] = contour_kind(entry['poly'], [entries[j]['poly'] for j in outer_indices], slots)
    region_failures, region_bad = region_check(ink, entries, outer_indices, inner_indices)
    report['region'] = {'ok': not region_failures, 'failures': region_failures}
    if region_failures:
        report['failures'].append('region checks failed')
    placement = placement_check(entries, outer_indices, cc['piece_gap'], cc['canvas'], cc['page_margin'])
    report['placement'] = placement
    if not placement['ok']:
        report['failures'].append('piece placement checks failed')
    edt_ink = ndimage.distance_transform_edt(~ink)
    contour_reports = []
    for index, entry in enumerate(entries):
        if entry['kind'] != 'outer' and not cc['include_inner']:
            continue
        flat_error = entry['flat_error']
        result = None if empty_ink else exact_contour(ink, edt_ink, entry['line'], flat_error)
        lower = result['lower'] if result else -math.inf
        if not math.isfinite(lower):
            verdict = 'fail'
            reason = 'unmeasurable distance'
        elif lower >= threshold - DECISION_EPS:
            verdict = 'pass'
            reason = 'ok'
        else:
            verdict = 'fail'
            reason = 'ink to cut centreline below threshold'
        plates = []
        if result:
            column, row = result['pixel']
            plates = [name for name, plate in [('colour', colour_ink), ('white', white_ink)] if plate[row, column]]
        contour_reports.append({
            'contour': index, 'drawing': entry['drawing'], 'subpath': entry['subpath'],
            'piece_id': entry['piece_id'], 'kind': entry['kind'],
            'nearest_ink_mm': result['ink_point_mm'] if result else None,
            'nearest_cut_mm': result['cut_point_mm'] if result else None,
            'measured_lower_bound_mm': float(lower), 'threshold_mm': threshold,
            'verdict': verdict, 'reason': reason,
            'curve_flatten_error_mm': flat_error, 'plates': plates,
            'candidate_pixels': result['candidate_pixels'] if result else 0,
        })
    report['contours'] = contour_reports
    failing = [c for c in contour_reports if c['verdict'] != 'pass']
    if failing:
        report['failures'].append(f'{len(failing)} cut contours below ink clearance')
    report['summary'] = {
        'contours': len(contour_reports),
        'outer': sum(c['kind'] == 'outer' for c in contour_reports),
        'slot': sum(c['kind'] == 'slot' for c in contour_reports),
        'opening': sum(c['kind'] == 'opening' for c in contour_reports),
        'failing_contours': len(failing),
        'failing_outer': sum(c['kind'] == 'outer' for c in failing),
        'failing_slot': sum(c['kind'] == 'slot' for c in failing),
        'failing_opening': sum(c['kind'] == 'opening' for c in failing),
        'minimum_by_kind': {},
    }
    for kind in ('outer', 'slot', 'opening'):
        values = [c['measured_lower_bound_mm'] for c in contour_reports if c['kind'] == kind]
        report['summary']['minimum_by_kind'][kind] = min(values) if values else None
    report['ok'] = not report['failures']
    report['_region_bad'] = region_bad
    report['_entries'] = entries
    return report


def verify_path(path, cfg=None, keep_private=False):
    cfg = cfg or load_config()
    sources = discover(path)
    sheets = []
    for source in sources:
        try:
            sheets.append(check_sheet(source, cfg))
        except Exception as exc:
            sheets.append({'label': source.label, 'ok': False, 'failures': [f'unmeasurable: {exc}'],
                           'contours': [], 'summary': {}})
    if not keep_private:
        for sheet in sheets:
            sheet.pop('_region_bad', None)
            sheet.pop('_entries', None)
    return {'ok': all(sheet.get('ok') for sheet in sheets), 'input': Path(path).name,
            'threshold_mm': clearance_config(cfg)['threshold'], 'sheets': sheets}


def public_report(report):
    sheets = []
    for sheet in report['sheets']:
        sheets.append({key: value for key, value in sheet.items() if not key.startswith('_')})
    return {**report, 'sheets': sheets}


def write_overlay(source, sheet, destination):
    image = Image.open(BytesIO(source.print_data)).convert('RGBA')
    base = Image.new('RGBA', image.size, (20, 20, 20, 255))
    base.alpha_composite(image)
    draw = ImageDraw.Draw(base)
    bad = sheet.get('_region_bad')
    if bad is not None and bad.any():
        overlay = np.array(base)
        overlay[bad] = (255, 0, 255, 255)
        base = Image.fromarray(overlay, 'RGBA')
        draw = ImageDraw.Draw(base)
    for contour in sheet.get('contours', []):
        color = (0, 220, 0, 255) if contour['verdict'] == 'pass' else (255, 40, 40, 255)
        entry_index = contour['contour']
        entries = sheet.get('_entries')
        if entries is None:
            continue
        line = entries[entry_index]['line']
        points = [(x / PITCH - .5, y / PITCH - .5) for x, y in line.coords]
        draw.line(points, fill=color, width=2)
        if contour['verdict'] != 'pass' and contour['nearest_ink_mm']:
            x, y = contour['nearest_ink_mm']
            cx, cy = x / PITCH - .5, y / PITCH - .5
            draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), outline=(255, 255, 0, 255), width=2)
    draw.text((20, 20), f'{sheet["label"]}: {"PASS" if sheet.get("ok") else "FAIL"}', fill=(255, 255, 0, 255))
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    base.convert('RGB').save(destination)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', help='release ZIP, delivery folder, or delivery ZIP')
    parser.add_argument('--output', help='write the JSON report here instead of stdout')
    parser.add_argument('--overlay', help='write a failing-spot overlay PNG')
    args = parser.parse_args(argv)
    try:
        report = verify_path(args.path, keep_private=bool(args.overlay))
    except Exception as exc:
        report = {'ok': False, 'input': args.path, 'sheets': [], 'failures': [str(exc)]}
    if args.overlay:
        try:
            sources = discover(args.path)
            for index, (source, sheet) in enumerate(zip(sources, report['sheets'])):
                destination = Path(args.overlay)
                if len(report['sheets']) > 1:
                    destination = destination.with_name(f'{destination.stem}_S{index + 1:02}{destination.suffix}')
                write_overlay(source, sheet, destination)
        except Exception as exc:
            report.setdefault('failures', []).append(f'overlay failed: {exc}')
            report['ok'] = False
    text = json.dumps(public_report(report), ensure_ascii=False, indent=2) + '\n'
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text, encoding='utf-8', newline='\n')
    else:
        sys.stdout.write(text)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
