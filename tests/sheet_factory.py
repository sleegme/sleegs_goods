"""Small exact-geometry sheets for clearance and delivery regression tests."""
from io import BytesIO
from pathlib import Path
import json
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tmp/pylibs'), str(ROOT / 'scripts')]

import numpy as np
import pymupdf as fitz
from PIL import Image

from build_a3_release import MM, draw_path, polygon_of

PITCH = 25.4 / 300
PNG_SIZE = (4961, 3508)


def blue_reference():
    with fitz.open() as doc:
        page = doc.new_page(width=420 * MM, height=297 * MM)
        page.draw_rect(fitz.Rect(4 * MM, 4 * MM, 416 * MM, 293 * MM), color=(0, 0, 1), width=.3 * MM)
        png = page.get_pixmap(dpi=300, alpha=True).tobytes('png')
    return np.array(Image.open(BytesIO(png)).convert('RGBA'))


def save_png(path, rgba):
    Image.fromarray(rgba, 'RGBA').save(path, dpi=(300, 300))


def blank_rgba():
    return np.zeros((PNG_SIZE[1], PNG_SIZE[0], 4), dtype=np.uint8)


def paint_rects(rgba, rects, color):
    for c0, r0, c1, r1 in rects:
        rgba[r0:r1, c0:c1] = color
    return rgba


def make_print(path, rects=(), color=(0, 0, 0, 255), blue=True):
    rgba = blue_reference() if blue else blank_rgba()
    paint_rects(rgba, rects, color)
    save_png(path, rgba)
    return path


def make_white(path, rects=(), color=(255, 255, 255, 255)):
    rgba = paint_rects(blank_rgba(), rects, color)
    save_png(path, rgba)
    return path


def rect_path(x0, y0, x1, y1):
    return f'M{x0:.6f} {y0:.6f} L{x1:.6f} {y0:.6f} L{x1:.6f} {y1:.6f} L{x0:.6f} {y1:.6f} Z'


def make_cut(path, paths, blue=False, extra=None):
    doc = fitz.open()
    page = doc.new_page(width=420 * MM, height=297 * MM)
    for item in paths:
        draw_path(page, item)
    for drawing in extra or []:
        if drawing['kind'] == 'rect':
            page.draw_rect(fitz.Rect(*(value * MM for value in drawing['rect'])),
                           color=drawing.get('color', (0, 0, 0)), width=drawing.get('width', .3) * MM)
        elif drawing['kind'] == 'line':
            page.draw_line(fitz.Point(*(value * MM for value in drawing['from'])),
                           fitz.Point(*(value * MM for value in drawing['to'])),
                           color=drawing.get('color', (0, 0, 0)), width=drawing.get('width', .3) * MM)
    if blue:
        page.draw_rect(fitz.Rect(4 * MM, 4 * MM, 416 * MM, 293 * MM), color=(0, 0, 1), width=.3 * MM)
    doc.save(path, garbage=4, deflate=True)
    doc.close()
    return path


def validation_parts(parts):
    result = []
    for part_id, paths in parts:
        polygons = [polygon_of(path) for path in paths]
        result.append({'id': part_id,
                       'expected_paths': [[list(point) for point in poly.exterior.coords] for poly in polygons],
                       'path_count': len(paths)})
    return {'parts': result}


def write_validation(path, parts):
    data = validation_parts(parts)
    data['pieces'] = len(parts)
    data['closed_contours'] = sum(len(paths) for _, paths in parts)
    path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    return path


def write_manifest(path, groups, revision='SG-2026-12-17-amd-v1'):
    path.write_text(json.dumps({'revision': revision, 'groups': groups}, indent=2) + '\n', encoding='utf-8')
    return path


def write_release_zip(path, group, sheet, print_png, cut_pdf, white_png, validation, extra=None):
    prefix = f'a3_release/{group}/sheet_{sheet:02d}/'
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, source in [('01_PRINT_300ppi.png', print_png), ('03_CUT_ONLY.pdf', cut_pdf),
                             ('04_WHITE_INK_MASK_300ppi.png', white_png), ('validation.json', validation)]:
            zf.write(source, prefix + name)
        for name, data in (extra or {}).items():
            zf.writestr(prefix + name, data)
    return path


def make_art_doc(rects):
    doc = fitz.open()
    page = doc.new_page(width=420 * MM, height=297 * MM)
    for rect in rects:
        page.draw_rect(fitz.Rect(*(value * MM for value in rect)), fill=(0, 0, 0), color=None)
    return doc


def make_piece(piece_id, outer_path, art_doc, extra_paths=()):
    paths = [outer_path, *extra_paths]
    entries = [{'path': path, 'poly': polygon_of(path), 'protected': False} for path in paths]
    outer = max(entries, key=lambda entry: entry['poly'].area)
    return {'id': piece_id, 'bounds': outer['poly'].bounds, 'poly': outer['poly'],
            'paths': entries, 'art': art_doc, 'white': None, 'source': 'synthetic'}


def make_placement(piece, x, y, rotation=0):
    from nest_contours import rotated
    poly, origin = rotated(piece, rotation)
    return {'piece': piece, 'x': x, 'y': y, 'rotation': rotation, 'rotated_origin': origin,
            'w': poly.bounds[2], 'h': poly.bounds[3], 'page': 1}


def render_sheet(placements, path, blue=True):
    canvas = Image.new('RGBA', PNG_SIZE, (0, 0, 0, 0))
    for placement in placements:
        from print_delivery import render_piece_crop
        _, array = render_piece_crop(placement['piece'], placement)
        canvas = Image.alpha_composite(canvas, Image.fromarray(array, 'RGBA'))
    if blue:
        canvas = Image.alpha_composite(canvas, Image.fromarray(blue_reference(), 'RGBA'))
    save_png(path, np.array(canvas))
    return path
