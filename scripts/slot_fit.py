"""Shared mounting-slot compensation for product cut layers."""
from pathlib import Path
import json
import math

import numpy as np
from shapely import affinity
from shapely.geometry import Point, Polygon

from laser_paths import audit_path, cut_path, slot_path

CONFIG = json.loads((Path(__file__).resolve().parents[1]/'configs/a3_release.json').read_text(encoding='utf-8'))


def product_revisions():
    """Every *_revision block naming a family is a product; there is no allow-list."""
    return {rev['family']:rev for key,rev in CONFIG.items() if key.endswith('_revision') and 'family' in rev}


def extra_nominals(rev):
    """Non-standard slots a product declares as {source_slot_mm, tab_width_mm} entries."""
    return {v['source_slot_mm']:v['tab_width_mm'] for v in rev.values()
            if isinstance(v,dict) and {'source_slot_mm','tab_width_mm'}<=v.keys()}


def len_slot_fit(thickness, tab_width=None):
    """Drawn slot (length, width) after kerf and fit compensation (issue #1)."""
    fit = CONFIG['len_slot_fit']
    t = fit['thickness'][thickness]
    width = t['part_thickness_mm']+t['thickness_clearance_mm']-t['kerf_mm']
    length = (fit['tab_width_mm'] if tab_width is None else tab_width)+t['side_clearance_mm']-2*t['kerf_mm']
    return round(length, 6), round(width, 6)


def compensate_len_slots(pieces, thickness, extra_nominals=None):
    """Replace matching nominal interior paths; preserve outer and protected paths."""
    fit = CONFIG['len_slot_fit']
    thickness_mm = float(thickness.removesuffix('T'))
    nominals = {fit['source_slot_mm'][0]:fit['tab_width_mm']}
    nominals.update({float(k):v for k,v in (extra_nominals or {}).items()})
    radius = fit['corner_radius_mm']
    changed = 0
    for piece in pieces:
        outer = max(piece['paths'], key=lambda e:e['poly'].area)
        for e in piece['paths']:
            if e is outer or e['protected']:
                continue
            rect = np.array(e['poly'].minimum_rotated_rectangle.exterior.coords)
            a, b = rect[1]-rect[0], rect[2]-rect[1]
            long, short = (a,b) if np.hypot(*a)>=np.hypot(*b) else (b,a)
            nominal = next((L for L in nominals if abs(np.hypot(*long)-L)<.01), None)
            if nominal is None or abs(np.hypot(*short)-thickness_mm)>.01:
                continue
            length, width = len_slot_fit(thickness, nominals[nominal])
            angle = math.degrees(math.atan2(long[1], long[0]))
            # Source slots sit on the 15-degree layout grid; snap fitting noise.
            snapped = round(angle/15)*15
            if abs(angle-snapped)<.1:
                angle = float(snapped)
            aligned = affinity.rotate(e['poly'], -angle, origin=(0,0)).bounds
            mid = affinity.rotate(Point((aligned[0]+aligned[2])/2,(aligned[1]+aligned[3])/2), angle, origin=(0,0))
            center = (mid.x,mid.y)
            path = slot_path(center, angle, length, width, radius)
            stats, poly = audit_path(path)
            assert outer['poly'].contains(poly)
            e.update(path=path, poly=poly, stats=stats, slot_fit={'nominal_mm':[nominal,thickness_mm],
                'drawn_mm':[length,width],'center_mm':list(center),'angle_degrees':angle})
            changed += 1
    return changed


def mounting_slot_cuts(plate: Polygon, slots: list[Polygon], thickness: str, builder: str) -> list[tuple[str, Polygon]]:
    """Emit compensated cut paths and their outlines from a builder's nominal slots."""
    builder = f'scripts/{Path(builder).name}'
    rev = next((rev for rev in product_revisions().values() if rev['builder'] == builder), {})
    entries = []
    for slot in slots:
        path = cut_path(slot)
        _, poly = audit_path(path)
        entries.append(dict(path=path, poly=poly, protected=False))
    changed = compensate_len_slots([{'paths':[{'poly':plate},*entries]}], thickness, extra_nominals(rev))
    assert changed == rev.get('slots', len(slots)) == len(slots), (builder, thickness, 'slot count changed', changed)
    return [(e['path'], e['poly']) for e in entries]
