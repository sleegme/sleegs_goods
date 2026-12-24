"""Build and verify per-sheet print-shop deliveries from the A3 release ZIPs.

Every package is staged, reopened and checked before it reaches
output/print_delivery. There is deliberately no way to bypass clearance or
registration checks.
"""
from io import BytesIO
from pathlib import Path
import argparse
import json
import re
import shutil
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tmp/pylibs'))
sys.path.insert(0, str(ROOT / 'scripts'))

import numpy as np
import pymupdf as fitz
import shapely
from PIL import Image

import verify_print_clearance as clearance
from artifact_hash import artifact_sha256
from build_a3_release import MM, clip_art, inputs, pdf_destination, reviewed_layout, shifted_poly

RELEASE_ROOT = ROOT / 'output/a3_release'
DELIVERY_ROOT = ROOT / 'output/print_delivery'
NAME_RE = re.compile(r'^(?P<group>.+)_(?P<thickness>3T|5T)_S(?P<sheet>\d{2})_R(?P<revision>\d{2})_(?P<kind>PRINT|CUT_WITH_BLUE|WHITE)\.(?P<ext>png|ai)$')
SHOP_NOTICE = ('같은 시트 번호와 개정 번호의 PRINT와 CUT_WITH_BLUE를 한 쌍으로 사용해 주세요. '
               'A3 가로, 실제 크기 100%로 놓고 파란 사각형의 네 모서리가 모두 일치하는지 확인해 주세요. '
               '자동 맞춤과 여백 자르기는 꺼 주세요. 빨간 선만 재단하고 파란 선은 위치 확인에만 사용해 주세요. '
               '한 곳만 맞으면 작업을 멈추고 시트 번호와 화면을 공유해 주세요.')


class DeliveryError(RuntimeError):
    pass


def package_name(group, sheet, revision):
    family, thickness = group.split('/')
    return f'{family}_{thickness}_S{sheet:02d}_{revision}'


def delivery_name(group, sheet, revision, kind):
    family, thickness = group.split('/')
    extension = 'ai' if kind == 'CUT_WITH_BLUE' else 'png'
    return f'{family}_{thickness}_S{sheet:02d}_{revision}_{kind}.{extension}'


def master_layout(group):
    batches = dict(inputs(group))
    if group not in batches:
        raise DeliveryError(f'{group}: not a registered release group')
    return batches[group], reviewed_layout(group, batches[group])


def sheet_number(page, fallback):
    match = re.search(r'sheet_(\d+)$', page['folder'])
    return int(match.group(1)) if match else fallback


def write_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8', newline='\n')


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def write_cut_ai(cut_data, destination, cfg):
    inset = float(cfg.get('reference_inset_mm', 4.0))
    width, height = cfg['canvas_mm']
    doc = fitz.open(stream=cut_data, filetype='pdf')
    if len(doc) != 1:
        raise DeliveryError('cut source must have exactly one page')
    page = doc[0]
    page.draw_rect(fitz.Rect(inset * MM, inset * MM, (width - inset) * MM, (height - inset) * MM),
                   color=(0, 0, 1), width=.3 * MM)
    doc.save(destination, garbage=4, deflate=True)
    doc.close()


def white_has_ink(data, alpha_min):
    if data is None:
        return False
    with Image.open(BytesIO(data)) as image:
        return bool(np.any(np.array(image.convert('RGBA'))[:, :, 3] >= alpha_min))


def readme_text(group, sheet, revision, names, white_included):
    family, thickness = group.split('/')
    lines = [
        f'# {family} {thickness} · 시트 {sheet:02d} · 개정 {revision}',
        '',
        SHOP_NOTICE,
        '',
        f'- 인쇄: `{names["PRINT"]}` (A3 가로 420×297mm, 300ppi, 실제 크기 100%)',
        f'- 재단: `{names["CUT_WITH_BLUE"]}` (빨간 선만 재단, 파란 사각형은 위치 확인 전용)',
        '- 파란 사각형은 412×289mm, 대지 끝에서 4mm 안쪽이며 자르지 않습니다.',
    ]
    if white_included:
        lines.append(f'- 백색: `{names["WHITE"]}` 별도 백색판을 같은 원점으로 동봉합니다. RIP에서 바깥으로 확장하면 그 범위까지 다시 검사해야 합니다.')
    else:
        lines.append('- 백색: 별도 백색판이 없습니다. 필요하면 인쇄소 RIP에서 생성해 주세요(백색 정합은 미검증). RIP에서 바깥으로 확장하면 그 범위까지 다시 검사해야 합니다.')
    lines += ['', '이 묶음은 시트 번호와 개정 번호가 같은 파일끼리만 한 쌍으로 사용합니다.', '']
    return '\n'.join(lines)


def render_piece_crop(piece, placement, plate='art'):
    bounds = piece['bounds']
    pad = .15
    clip = fitz.Rect((bounds[0] - pad) * MM, (bounds[1] - pad) * MM,
                     (bounds[2] + pad) * MM, (bounds[3] + pad) * MM)
    destination = pdf_destination(placement, pad)
    source = clip_art(piece[plate], piece)
    doc = fitz.open()
    page = doc.new_page(width=420 * MM, height=297 * MM)
    if source is not None and source[0].get_contents():
        page.show_pdf_page(destination, source, 0, clip=clip, rotate=placement['rotation'])
    pix = page.get_pixmap(dpi=300, alpha=True)
    array = np.array(Image.open(BytesIO(pix.tobytes('png'))).convert('RGBA'))
    doc.close()
    if source is not None:
        source.close()
    return destination, array


def pixel_box(destination, shape, pad_mm=1.0):
    scale = 300 / 72
    pad = pad_mm * 300 / 25.4
    x0 = max(0, int(np.floor(destination.x0 * scale - pad)))
    y0 = max(0, int(np.floor(destination.y0 * scale - pad)))
    x1 = min(shape[1], int(np.ceil(destination.x1 * scale + pad)))
    y1 = min(shape[0], int(np.ceil(destination.y1 * scale + pad)))
    return x0, y0, x1, y1


def check_registration(print_path, cut_path, placements, white_path=None):
    """Compare every delivered plate and cut with the pinned masters at the reviewed placements."""
    with Image.open(print_path) as image:
        art = np.array(image.convert('RGBA'))
    white = np.zeros_like(art)
    if white_path:
        with Image.open(white_path) as image:
            white = np.array(image.convert('RGBA'))
    source = clearance.SheetSource('registration', 'delivery', b'', Path(cut_path).read_bytes(), Path(cut_path).name)
    cut = clearance.parse_cut(source, clearance.clearance_config(), False)
    assignments, match_errors, _ = clearance.match_metadata(cut['entries'], {'parts': expected_parts(placements)})
    errors = cut['errors'] + match_errors
    piece_reports = []
    for part_index, placement in enumerate(placements):
        piece = placement['piece']
        mismatch = {}
        for plate, delivered in [('art', art), ('white', white)]:
            destination, rendered = render_piece_crop(piece, placement, plate)
            x0, y0, x1, y1 = pixel_box(destination, delivered.shape)
            expected = rendered[y0:y1, x0:x1]
            observed = delivered[y0:y1, x0:x1]
            if expected.shape != observed.shape:
                mismatch[plate] = max(expected.shape[0] * expected.shape[1], observed.shape[0] * observed.shape[1])
            else:
                outer = shifted_poly(piece['poly'], placement).buffer(1.0)
                gx, gy = np.meshgrid((np.arange(x0, x1) + .5) * (25.4 / 300), (np.arange(y0, y1) + .5) * (25.4 / 300))
                visible = (expected[:, :, 3] > 0) | (observed[:, :, 3] > 0)
                differs = visible & np.any(expected != observed, axis=2)
                mismatch[plate] = int((differs & shapely.contains_xy(outer, gx, gy)).sum())
            if mismatch[plate]:
                errors.append(f'{piece["id"]}: {mismatch[plate]} delivered {plate} pixels differ from the pinned master render')
        deviations = [None] * len(piece['paths'])
        for index, (part, path_index) in assignments.items():
            if part == part_index:
                deviations[path_index] = cut['entries'][index]['deviation_mm']
        piece_reports.append({'id': piece['id'], 'art_mismatch_pixels': mismatch['art'],
                              'white_mismatch_pixels': mismatch['white'], 'cut_path_deviations_mm': deviations,
                              'ok': not any(mismatch.values()) and None not in deviations})
    return {'ok': not errors, 'pieces': piece_reports, 'errors': errors}


def write_overlay(print_path, cut_path, destination):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    page = doc.new_page(width=420 * MM, height=297 * MM)
    page.insert_image(page.rect, filename=str(print_path))
    with fitz.open(cut_path) as cut:
        page.show_pdf_page(page.rect, cut, 0)
    page.insert_text((36, 36), 'NOT FOR PRODUCTION / REVIEW ONLY', fontsize=14, color=(1, 0, 0))
    doc.save(destination, garbage=4, deflate=True)
    doc.close()
    with fitz.open(destination) as check:
        if len(check) != 1 or 'NOT FOR PRODUCTION' not in check[0].get_text():
            raise DeliveryError('review overlay is missing its not-for-production mark')


def expected_parts(placements):
    parts = []
    for placement in placements:
        piece = placement['piece']
        paths = [shifted_poly(entry['poly'], placement) for entry in piece['paths']]
        outer = max(range(len(paths)), key=lambda i: paths[i].area)
        parts.append({'id': piece['id'],
                      'expected_paths': [[list(point) for point in path.exterior.coords] for path in paths],
                      'outer_path_index': outer,
                      'source_bounds_mm': list(piece['bounds']),
                      'placed_bounds_mm': [placement['x'], placement['y'],
                                          placement['x'] + placement['w'], placement['y'] + placement['h']],
                      'rotation_degrees': placement['rotation']})
    return parts


def zip_members(folder):
    folder = Path(folder)
    return sorted(path for path in folder.rglob('*') if path.is_file())


def write_zip(folder, destination):
    folder = Path(folder)
    with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED) as zf:
        for path in zip_members(folder):
            zf.write(path, path.relative_to(folder).as_posix())


def file_hashes(folder):
    folder = Path(folder)
    return {path.relative_to(folder).as_posix(): artifact_sha256(path) for path in zip_members(folder)}


def verify_delivery_package(path, cfg=None):
    cfg = cfg or clearance.load_config()
    path = Path(path)
    temp = None
    if path.is_dir():
        folder = path
    elif zipfile.is_zipfile(path):
        with clearance.open_archive(path) as zf:
            temp = Path(tempfile.mkdtemp(prefix='sg_delivery_verify_'))
            zf.extractall(temp)
        roots = [p for p in temp.iterdir() if p.is_dir()]
        folder = roots[0] if len(roots) == 1 and (roots[0] / 'delivery').is_dir() else temp
    else:
        raise DeliveryError(f'{path}: missing delivery package')
    try:
        delivery = folder / 'delivery'
        if not delivery.is_dir():
            raise DeliveryError(f'{path}: missing delivery folder')
        actual = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}
        prints = sorted(delivery.glob('*_PRINT.png'))
        cuts = sorted(delivery.glob('*_CUT_WITH_BLUE.ai'))
        if len(prints) != 1 or len(cuts) != 1:
            raise DeliveryError(f'{path}: expected one PRINT.png and one CUT_WITH_BLUE.ai')
        match = NAME_RE.match(prints[0].name)
        if not match:
            raise DeliveryError(f'{prints[0].name}: invalid delivery name')
        identity = match.groupdict()
        expected_names = {
            'delivery/' + delivery_name(f'{identity["group"]}/{identity["thickness"]}', int(identity['sheet']),
                                       'R' + identity['revision'], 'PRINT'),
            'delivery/' + delivery_name(f'{identity["group"]}/{identity["thickness"]}', int(identity['sheet']),
                                       'R' + identity['revision'], 'CUT_WITH_BLUE'),
            'delivery/README.md', 'review/overlay.pdf', 'audit/registration.json',
        }
        whites = sorted(delivery.glob('*_WHITE.png'))
        if len(whites) > 1:
            raise DeliveryError(f'{path}: more than one WHITE.png')
        if whites:
            expected_names.add('delivery/' + delivery_name(f'{identity["group"]}/{identity["thickness"]}',
                                                           int(identity['sheet']), 'R' + identity['revision'], 'WHITE'))
            alpha_min = int(cfg.get('print_clearance', {}).get('ink_alpha_min_8bit', 1))
            with Image.open(whites[0]) as white_image:
                if not np.any(np.array(white_image.convert('RGBA'))[:, :, 3] >= alpha_min):
                    raise DeliveryError(f'{path}: empty white plate must not be delivered')
        for name in actual:
            if name not in expected_names:
                raise DeliveryError(f'{path}: unexpected member {name}')
        missing = expected_names - actual
        if missing:
            raise DeliveryError(f'{path}: missing members {sorted(missing)}')
        registration_path = folder / 'audit/registration.json'
        registration = json.loads(registration_path.read_text(encoding='utf-8'))
        expected_identity = {'group': identity['group'] + '/' + identity['thickness'],
                             'thickness': identity['thickness'], 'sheet': int(identity['sheet']),
                             'revision': 'R' + identity['revision']}
        for key, value in expected_identity.items():
            if registration.get(key) != value:
                raise DeliveryError(f'{path}: registration {key} mismatch')
        if registration.get('verdict') != 'pass':
            raise DeliveryError(f'{path}: registration verdict is not pass')
        if not registration.get('clearance', {}).get('ok') or not registration.get('registration', {}).get('ok'):
            raise DeliveryError(f'{path}: registration does not record passing clearance and registration checks')
        if set(registration.get('outputs', {})) != actual - {'audit/registration.json'}:
            raise DeliveryError(f'{path}: output hash inventory does not match package members')
        report = clearance.verify_path(folder, cfg)
        if not report['ok']:
            reasons = [failure for sheet in report['sheets'] for failure in sheet.get('failures', [])]
            raise DeliveryError(f'{path}: clearance failed: {reasons}')
        group = expected_identity['group']
        _, pages = master_layout(group)
        page_index = int(identity['sheet']) - 1
        if page_index >= len(pages):
            raise DeliveryError(f'{path}: sheet {identity["sheet"]} missing from reviewed layout')
        registration_check = check_registration(prints[0], cuts[0], pages[page_index]['placements'],
                                                whites[0] if whites else None)
        if not registration_check['ok']:
            raise DeliveryError(f'{path}: registration failed: {registration_check["errors"]}')
        with fitz.open(folder / 'review/overlay.pdf') as overlay:
            if len(overlay) != 1 or 'NOT FOR PRODUCTION' not in overlay[0].get_text():
                raise DeliveryError(f'{path}: review overlay is not marked')
        return {'package': path.name, 'identity': expected_identity, 'clearance': report,
                'registration': registration.get('registration'), 'ok': True}
    finally:
        if temp is not None:
            shutil.rmtree(temp, ignore_errors=True)


def verify_delivery_packages(root=None, cfg=None):
    root = Path(root or DELIVERY_ROOT)
    if not root.is_dir():
        return []
    packages = sorted(p for p in root.glob('*.zip') if p.is_file())
    packages += sorted(p for p in root.iterdir()
                       if p.is_dir() and not p.name.startswith('.') and (p / 'delivery').is_dir())
    return [verify_delivery_package(path, cfg) for path in packages]


def build_sheet(group, page_index, page, revision, manifest, cfg=None, release_root=None, output_root=None):
    cfg = cfg or clearance.load_config()
    release_root = Path(release_root or RELEASE_ROOT)
    output_root = Path(output_root or DELIVERY_ROOT)
    output_root.mkdir(parents=True, exist_ok=True)
    family, thickness = group.split('/')
    sheet = sheet_number(page, page_index + 1)
    if sheet != page_index + 1:
        raise DeliveryError(f'{group}: manifest sheet order does not match {page["folder"]}')
    package = package_name(group, sheet, revision)
    archive = release_root / f'{family}_{thickness}_A3.zip'
    if not archive.is_file():
        raise DeliveryError(f'{archive}: release ZIP missing')
    staging_root = Path(tempfile.mkdtemp(prefix='.staging-', dir=output_root))
    stage = staging_root / package
    try:
        delivery = stage / 'delivery'
        delivery.mkdir(parents=True)
        with clearance.open_archive(archive) as zf:
            prefix = page['folder'].rstrip('/') + '/'
            required = {prefix + name for name in clearance.RELEASE_MEMBERS}
            missing = [name for name in required if name not in zf.namelist()]
            if missing:
                raise DeliveryError(f'{archive}: missing {missing}')
            print_data = zf.read(prefix + '01_PRINT_300ppi.png')
            cut_data = zf.read(prefix + '03_CUT_ONLY.pdf')
            white_data = zf.read(prefix + '04_WHITE_INK_MASK_300ppi.png')
            source_validation = json.loads(zf.read(prefix + 'validation.json'))
            if (source_validation.get('pieces'), source_validation.get('closed_contours')) != (page.get('pieces'), page.get('contours')):
                raise DeliveryError(f'{archive}: {prefix} validation counts differ from manifest')
            source_hashes = {name: artifact_sha256(name, zf.read(name)) for name in sorted(required)}
        names = {kind: delivery_name(group, sheet, revision, kind) for kind in ('PRINT', 'CUT_WITH_BLUE', 'WHITE')}
        (delivery / names['PRINT']).write_bytes(print_data)
        write_cut_ai(cut_data, delivery / names['CUT_WITH_BLUE'], cfg)
        alpha_min = int(cfg.get('print_clearance', {}).get('ink_alpha_min_8bit', 1))
        white_included = white_has_ink(white_data, alpha_min)
        if white_included:
            (delivery / names['WHITE']).write_bytes(white_data)
        write_text(delivery / 'README.md', readme_text(group, sheet, revision, names, white_included))
        _, pages = master_layout(group)
        if len(pages) != len(manifest['groups'][group]):
            raise DeliveryError(f'{group}: reviewed layout page count differs from manifest')
        placements = pages[page_index]['placements']
        registration = {
            'package': package, 'group': group, 'thickness': thickness, 'sheet': sheet,
            'revision': revision, 'source_revision': manifest.get('revision'),
            'page_mm': list(cfg['canvas_mm']), 'png_pixels': [4961, 3508],
            'reference': {'inset_mm': cfg.get('reference_inset_mm', 4.0),
                          'bounds_mm': [cfg.get('reference_inset_mm', 4.0), cfg.get('reference_inset_mm', 4.0),
                                        cfg['canvas_mm'][0] - cfg.get('reference_inset_mm', 4.0),
                                        cfg['canvas_mm'][1] - cfg.get('reference_inset_mm', 4.0)],
                          'line_mm': .3},
            'parts': expected_parts(placements),
            'inputs': {'release_zip': archive.name, 'sha256': artifact_sha256(archive),
                       'members': source_hashes},
            'source_validation': {'pieces': source_validation.get('pieces'),
                                  'closed_contours': source_validation.get('closed_contours')},
            'outputs': file_hashes(stage), 'verdict': 'pending',
        }
        write_json(stage / 'audit/registration.json', registration)
        report = clearance.verify_path(stage, cfg)
        if not report['ok']:
            reasons = [failure for sheet_report in report['sheets'] for failure in sheet_report.get('failures', [])]
            raise DeliveryError(f'{package}: clearance failed: {reasons}')
        registration_check = check_registration(delivery / names['PRINT'], delivery / names['CUT_WITH_BLUE'], placements,
                                                delivery / names['WHITE'] if white_included else None)
        if not registration_check['ok']:
            raise DeliveryError(f'{package}: registration failed: {registration_check["errors"]}')
        write_overlay(delivery / names['PRINT'], delivery / names['CUT_WITH_BLUE'], stage / 'review/overlay.pdf')
        registration['clearance'] = report
        registration['registration'] = registration_check
        registration['outputs'] = {name: digest for name, digest in file_hashes(stage).items()
                                   if name != 'audit/registration.json'}
        registration['verdict'] = 'pass'
        write_json(stage / 'audit/registration.json', registration)
        staged = verify_delivery_package(stage, cfg)
        archive_dest = staging_root / f'{package}.zip'
        write_zip(stage, archive_dest)
        verify_delivery_package(archive_dest, cfg)
        final_dir = output_root / package
        final_zip = output_root / f'{package}.zip'
        if final_dir.exists():
            shutil.rmtree(final_dir)
        if final_zip.exists():
            final_zip.unlink()
        shutil.move(str(stage), str(final_dir))
        shutil.move(str(archive_dest), str(final_zip))
        return {'package': package, 'folder': str(final_dir), 'zip': str(final_zip),
                'clearance': staged['clearance'], 'registration': registration_check}
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def build_packages(revision, only=None, cfg=None, release_root=None, output_root=None):
    cfg = cfg or clearance.load_config()
    release_root = Path(release_root or RELEASE_ROOT)
    manifest = json.loads((release_root / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('revision') != cfg.get('revision'):
        raise DeliveryError('manifest revision differs from configs/a3_release.json')
    results = []
    for group, pages in manifest['groups'].items():
        if only and group != only:
            continue
        for index, page in enumerate(pages):
            results.append(build_sheet(group, index, page, revision, manifest, cfg,
                                       release_root=release_root, output_root=output_root))
    if only and not results:
        raise DeliveryError(f'{only}: not a registered release group')
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True, help='delivery revision, e.g. R01')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'R\d{2}', args.revision):
        parser.error('--revision must look like R01')
    try:
        results = build_packages(args.revision)
    except Exception as exc:
        print(f'print delivery failed: {exc}', file=sys.stderr)
        return 1
    for result in results:
        print(result['package'], 'ok', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
