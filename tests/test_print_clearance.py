"""Regression tests for the independent print/cut clearance checker."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tmp/pylibs'), str(ROOT / 'scripts'), str(ROOT / 'tests')]

import numpy as np
import pymupdf as fitz
import shapely
from scipy import ndimage
from shapely.geometry import LineString

import verify_print_clearance as vpc
from build_a3_release import draw_path
from laser_paths import slot_path
from sheet_factory import (PITCH, blue_reference, make_cut, make_print, make_white,
                           rect_path, save_png, validation_parts, write_release_zip,
                           write_validation)


class ClearanceRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = vpc.load_config()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, name, print_path, cut_path, white_path=None, parts=()):
        metadata = validation_parts(parts) if parts else None
        source = vpc.SheetSource(name, 'release', Path(print_path).read_bytes(),
                                 Path(cut_path).read_bytes(), str(cut_path),
                                 Path(white_path).read_bytes() if white_path else None,
                                 metadata)
        return vpc.check_sheet(source, self.cfg)

    def test_straight_line_model_2_999_3_000_3_001_mm(self):
        k = 1000
        ink_right = k * PITCH
        for distance, expected in [(2.999, 'fail'), (3.000, 'pass'), (3.001, 'pass')]:
            with self.subTest(distance=distance):
                outer = rect_path(20, 20, ink_right + distance, 150)
                print_png = make_print(self.root / f'line_{distance}.png',
                                       [(k - 10, 1000, k, 1010)])
                cut = make_cut(self.root / f'line_{distance}.pdf', [outer])
                report = self.check(f'line_{distance}', print_png, cut, parts=[('piece', [outer])])
                contour = report['contours'][0]
                self.assertEqual(contour['kind'], 'outer')
                self.assertEqual(contour['verdict'], expected)
                self.assertAlmostEqual(contour['measured_lower_bound_mm'], distance, places=4)

    def assert_exact(self, ink, line, expected):
        edt = ndimage.distance_transform_edt(~ink)
        self.assertAlmostEqual(vpc.exact_contour(ink, edt, line, 0.0)['distance'], expected, places=9)

    def test_exact_distance_matches_every_pixel_square(self):
        size = 160
        gx, gy = np.meshgrid((np.arange(size) + .5) * PITCH, (np.arange(size) + .5) * PITCH)
        for seed in range(40):
            rng = np.random.default_rng(seed)
            corners = 3 if seed % 2 else 12
            angles = np.sort(rng.uniform(0, 2 * np.pi, corners))
            radii = rng.uniform(.3, 3, corners)
            centre = size * PITCH / 2
            points = np.column_stack([centre + radii * np.cos(angles), centre + radii * np.sin(angles)])
            line = LineString(np.vstack([points, points[:1]]))
            ink = (shapely.distance(shapely.points(gx, gy), line) > 2.95) & (rng.random(gx.shape) < .02)
            iy, ix = np.where(ink)
            squares = shapely.box(ix * PITCH, iy * PITCH, (ix + 1) * PITCH, (iy + 1) * PITCH)
            with self.subTest(seed=seed):
                self.assert_exact(ink, line, shapely.distance(squares, line).min())

    def test_sharp_opening_keeps_the_nearest_of_two_pixels(self):
        corners = np.array([(80.99, 80.99), (90.99, 70.99), (160.99, 160.99), (80.99, 80.99)])
        ink = np.zeros((240, 240), dtype=bool)
        ink[186, 187] = ink[58, 53] = True
        self.assert_exact(ink, LineString((corners + .5) * PITCH), 2.995214459085)

    def test_far_ink_reports_its_real_distance_and_plate(self):
        outer = rect_path(20, 20, 1000 * PITCH + 3.2, 150)
        print_png = make_print(self.root / 'far.png', [(999, 1000, 1000, 1001)], color=(0, 0, 0, 1))
        report = self.check('far', print_png, make_cut(self.root / 'far.pdf', [outer]), parts=[('piece', [outer])])
        contour = report['contours'][0]
        self.assertTrue(report['ok'], report['failures'])
        self.assertAlmostEqual(contour['measured_lower_bound_mm'], 3.2, places=4)
        self.assertEqual(contour['plates'], ['colour'])

    def test_curved_outline_closer_than_its_chord_fails_placement(self):
        curved = 'M20 20 L60 20 L60 40 C60.0008 50 60.0008 70 60 80 L60 100 L20 100 Z'
        straight = rect_path(63.0002, 20, 100, 100)
        source = vpc.SheetSource('curve', 'release', b'',
                                 make_cut(self.root / 'curve.pdf', [curved, straight]).read_bytes(), 'curve.pdf')
        entries = vpc.parse_cut(source, vpc.clearance_config(self.cfg), False)['entries']
        placement = vpc.placement_check(entries, [0, 1], 3.0, vpc.PAGE_MM, 8.0)
        self.assertFalse(placement['ok'])
        self.assertLess(placement['minimum_outer_gap_mm'], 2.9997)

    def test_page_margin_7_9992_fails_and_8_passes(self):
        for left, expected in [(7.9992, False), (8.0, True)]:
            with self.subTest(left=left):
                outer = rect_path(left, 20, 150, 150)
                print_png = make_print(self.root / 'margin.png', [(600, 600, 610, 610)])
                report = self.check('margin', print_png, make_cut(self.root / 'margin.pdf', [outer]),
                                    parts=[('piece', [outer])])
                self.assertEqual(report['placement']['ok'], expected)
                self.assertEqual(report['ok'], expected, report['failures'])

    def test_missing_or_unreadable_member_is_never_skipped(self):
        outer = rect_path(20, 20, 100, 100)
        print_png = make_print(self.root / 'member.png', [(300, 300, 310, 310)])
        cut = make_cut(self.root / 'member.pdf', [outer])
        white = make_white(self.root / 'member_white.png')
        validation = write_validation(self.root / 'member.json', [('piece', [outer])])
        archive = write_release_zip(self.root / 'member.zip', '10_combined/3T', 1, print_png, cut, white, validation)
        self.assertTrue(vpc.verify_path(archive, self.cfg)['ok'])
        second = 'a3_release/10_combined/3T/sheet_02/'
        with zipfile.ZipFile(archive) as zf:
            members = {name: zf.read(name) for name in zf.namelist()}
        cases = {f'no {name}': {k: v for k, v in members.items() if not k.endswith(name)}
                 for name in vpc.RELEASE_MEMBERS}
        cases['second sheet has only a cut'] = {**members, second + '03_CUT_ONLY.pdf': cut.read_bytes()}
        cases['second sheet has only a preview'] = {**members, second + 'preview.png': b'preview'}
        cases['second sheet has no print'] = {**members, **{second + name.rsplit('/', 1)[1]: data for name, data
                                                            in members.items() if not name.endswith('PRINT_300ppi.png')}}
        cases['broken validation'] = {k: b'{' if k.endswith('.json') else v for k, v in members.items()}
        for label, content in cases.items():
            broken = self.root / 'broken.zip'
            with zipfile.ZipFile(broken, 'w') as zf:
                for name, data in content.items():
                    zf.writestr(name, data)
            with self.subTest(label=label), self.assertRaises(ValueError):
                vpc.verify_path(broken, self.cfg)

    def two_piece_sheet(self, name, gap, margin):
        k = 300
        left_a = k * PITCH - margin
        right_a = 60.0
        left_b = right_a + gap
        j = 1000
        right_b = j * PITCH + margin
        outer_a = rect_path(left_a, 20, right_a, 100)
        outer_b = rect_path(left_b, 20, right_b, 100)
        rects = [(k, 500, k + 10, 510), (j - 10, 500, j, 510)]
        print_png = make_print(self.root / f'{name}.png', rects)
        cut = make_cut(self.root / f'{name}.pdf', [outer_a, outer_b])
        return self.check(name, print_png, cut, parts=[('a', [outer_a]), ('b', [outer_b])])

    def test_piece_gap_3_1_with_1mm_art_margin_fails_clearance(self):
        report = self.two_piece_sheet('gap31', 3.1, 1.0)
        self.assertTrue(report['placement']['ok'])
        self.assertTrue(any(c['verdict'] == 'fail' for c in report['contours']))
        self.assertTrue(all(c['kind'] == 'outer' for c in report['contours']))

    def test_art_margin_3_2_with_piece_gap_2_9_fails_placement(self):
        report = self.two_piece_sheet('gap29', 2.9, 3.2)
        self.assertFalse(report['placement']['ok'])
        self.assertTrue(all(c['verdict'] == 'pass' for c in report['contours']))

    def slot_sheet(self, name, ink_rects, white_rects=None):
        k = 1200
        slot_right = k * PITCH - 1.5
        center_x = slot_right - 17.9 / 2
        slot = slot_path((center_x, 100), 0, 17.9, 2.9, .35)
        outer = rect_path(k * PITCH - 50, 50, (k + 10) * PITCH + 3.2, 150)
        print_png = make_print(self.root / f'{name}.png', ink_rects)
        white_png = make_white(self.root / f'{name}_white.png', white_rects or [])
        cut = make_cut(self.root / f'{name}.pdf', [outer, slot])
        return self.check(name, print_png, cut, white_png, parts=[('piece', [outer, slot])])

    def test_slot_ink_1_5mm_fails_without_changing_slot_dimensions(self):
        k = 1200
        report = self.slot_sheet('slot', [(k, 1178, k + 10, 1185)])
        slot = next(c for c in report['contours'] if c['kind'] == 'slot')
        self.assertEqual(slot['verdict'], 'fail')
        self.assertAlmostEqual(slot['measured_lower_bound_mm'], 1.5, places=3)
        outer = next(c for c in report['contours'] if c['kind'] == 'outer')
        self.assertEqual(outer['verdict'], 'pass')
        source = vpc.SheetSource('slot', 'release', b'', (self.root / 'slot.pdf').read_bytes(), 'slot.pdf')
        delivered = min((e['poly'] for e in vpc.parse_cut(source, vpc.clearance_config(self.cfg), False)['entries']),
                        key=lambda poly: poly.area)
        coords = np.array(delivered.minimum_rotated_rectangle.exterior.coords)
        sides = sorted([np.hypot(*(coords[1] - coords[0])), np.hypot(*(coords[2] - coords[1]))], reverse=True)
        self.assertAlmostEqual(sides[0], 17.9, places=3)
        self.assertAlmostEqual(sides[1], 2.9, places=3)

    def test_ink_inside_slot_or_outside_outer_fails_region(self):
        k = 1200
        center_col = int((k * PITCH - 1.5 - 17.9 / 2) / PITCH)
        inside = self.slot_sheet('inside_slot', [(center_col, 1178, center_col + 2, 1185)])
        self.assertFalse(inside['region']['ok'])
        self.assertTrue(any('inside slot' in f['reason'] for f in inside['region']['failures']))
        outer = rect_path(20, 20, 100, 100)
        print_png = make_print(self.root / 'speck.png', [(4700, 3000, 4702, 3002)])
        cut = make_cut(self.root / 'speck.pdf', [outer])
        outside = self.check('speck', print_png, cut, parts=[('piece', [outer])])
        self.assertFalse(outside['region']['ok'])
        self.assertTrue(any('outside every outer' in f['reason'] for f in outside['region']['failures']))

    def test_faint_colour_and_white_only_ink_fail_with_plate(self):
        k = 1000
        ink_right = k * PITCH
        outer = rect_path(20, 20, ink_right + 1.0, 150)
        cut = make_cut(self.root / 'faint.pdf', [outer])
        faint = make_print(self.root / 'faint.png', [(k - 10, 1000, k, 1010)], color=(0, 0, 0, 1))
        report = self.check('faint', faint, cut, parts=[('piece', [outer])])
        contour = report['contours'][0]
        self.assertEqual(contour['verdict'], 'fail')
        self.assertIn('colour', contour['plates'])
        white = make_white(self.root / 'white.png', [(k - 10, 1000, k, 1010)])
        blank = make_print(self.root / 'blank.png', [])
        report = self.check('white', blank, cut, white, parts=[('piece', [outer])])
        contour = report['contours'][0]
        self.assertEqual(contour['verdict'], 'fail')
        self.assertIn('white', contour['plates'])

    def test_merged_non_red_cut_content_is_rejected(self):
        outer = rect_path(20, 20, 100, 100)
        cut = make_cut(self.root / 'merged.pdf', [outer],
                       extra=[{'kind': 'rect', 'rect': (150, 20, 200, 80), 'color': (0, 0, 0)}])
        print_png = make_print(self.root / 'merged.png', [(300, 300, 310, 310)])
        report = self.check('merged', print_png, cut, parts=[('piece', [outer])])
        self.assertFalse(report['ok'])
        self.assertTrue(any('non-red cut content' in failure for failure in report['failures']))

    def test_missing_or_shifted_blue_reference_fails(self):
        outer = rect_path(20, 20, 100, 100)
        cut = make_cut(self.root / 'blue.pdf', [outer])
        missing = make_print(self.root / 'no_blue.png', [], blue=False)
        report = self.check('no_blue', missing, cut, parts=[('piece', [outer])])
        self.assertFalse(report['reference']['ok'])
        shifted = np.roll(blue_reference(), 3, axis=1)
        save_png(self.root / 'shifted_blue.png', shifted)
        report = self.check('shifted_blue', self.root / 'shifted_blue.png', cut, parts=[('piece', [outer])])
        self.assertFalse(report['reference']['ok'])
        self.assertFalse(report['ok'])
        trimmed = blue_reference()
        trimmed[-120:, -120:] = 0
        save_png(self.root / 'trimmed_blue.png', trimmed)
        report = self.check('trimmed_blue', self.root / 'trimmed_blue.png', cut, parts=[('piece', [outer])])
        self.assertFalse(report['reference']['ok'])
        bent = blue_reference()
        bent[:120, :120] = 0
        bent[49, 48:120] = bent[48:120, 49] = (0, 0, 255, 255)
        self.assertFalse(vpc.blue_reference(bent, vpc.clearance_config(self.cfg))[1]['ok'])
        outer_edge_only = np.zeros_like(blue_reference())
        outer_edge_only[[45, 3462], 45:4916] = outer_edge_only[45:3463, [45, 4915]] = (0, 0, 255, 255)
        self.assertFalse(vpc.blue_reference(outer_edge_only, vpc.clearance_config(self.cfg))[1]['ok'])
        for pixels, axis in [(0, 0), (1, 0), (-1, 0), (1, 1), (-1, 1)]:
            with self.subTest(pixels=pixels, axis=axis):
                moved = np.roll(blue_reference(), pixels, axis=axis)
                self.assertEqual(vpc.blue_reference(moved, vpc.clearance_config(self.cfg))[1]['ok'], pixels == 0)

    def test_cut_page_may_only_stroke_plain_paths(self):
        cut = make_cut(self.root / 'plain_cut.pdf', [rect_path(20, 20, 100, 100)])
        for label, before, after, expected in [('plain', b'', b'', True),
                                               ('clipped', b'q 0 0 150 850 re W n\n', b'\nQ', False),
                                               ('dashed', b'[3 3] 0 d\n', b'', False),
                                               ('layered', b'/OC /MC0 BDC\n', b'\nEMC', False)]:
            with self.subTest(label=label), fitz.open(cut) as doc:
                xref = doc[0].get_contents()[0]
                doc.update_stream(xref, before + doc.xref_stream(xref) + after)
                source = vpc.SheetSource(label, 'release', b'', doc.tobytes(), 'cut.pdf')
                errors = vpc.parse_cut(source, vpc.clearance_config(self.cfg), False)['errors']
                self.assertEqual(not errors, expected, errors)

    def test_cut_that_travels_a_stretch_three_times_does_not_match(self):
        approved = validation_parts([('piece', [rect_path(50, 50, 150, 150)])])
        folded = ('M50 50 L110 50 L110 50.0009 L90 50.0009 L90 50.0018 L145 50.0018 '
                  'L150 50 L150 150 L50 150 Z')
        for path, expected in [(rect_path(50, 50, 150, 150), []), (folded, ['+40.0'])]:
            cut = make_cut(self.root / 'folded.pdf', [path])
            source = vpc.SheetSource('folded', 'release', b'', cut.read_bytes(), 'cut.pdf')
            entries = vpc.parse_cut(source, vpc.clearance_config(self.cfg), False)['entries']
            errors = [e for e in vpc.match_metadata(entries, approved)[1] if e.startswith('changed')]
            self.assertEqual(len(errors), len(expected))
            self.assertTrue(all(text in error for text, error in zip(expected, errors)), errors)

    def test_blue_vector_must_be_the_rectangle_not_just_its_bounds(self):
        for label, path, expected in [('rectangle', rect_path(4, 4, 416, 293), True),
                                      ('diamond', 'M4 148.5 L210 4 L416 148.5 L210 293 Z', False)]:
            with self.subTest(label=label), fitz.open(make_cut(self.root / 'plain.pdf', [rect_path(20, 20, 100, 100)])) as doc:
                draw_path(doc[0], path, color=(0, 0, 1), width=.3)
                source = vpc.SheetSource(label, 'delivery', b'', doc.tobytes(), 'cut.ai')
                self.assertEqual(vpc.parse_cut(source, vpc.clearance_config(self.cfg), True)['blue']['ok'], expected)

    def test_real_combined_zip_is_rejected_with_all_slots(self):
        destination = self.root / 'real_report.json'
        result = subprocess.run(
            [sys.executable, 'scripts/verify_print_clearance.py',
             'output/a3_release/10_combined_3T_A3.zip', '--output', str(destination)],
            cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        report = json.loads(destination.read_text(encoding='utf-8'))
        self.assertFalse(report['ok'])
        self.assertEqual(len(report['sheets']), 2)
        self.assertEqual(sum(sheet['summary']['slot'] for sheet in report['sheets']), 30)
        self.assertEqual(sum(sheet['summary']['failing_slot'] for sheet in report['sheets']), 30)
        self.assertEqual(sum(sheet['summary']['outer'] for sheet in report['sheets']), 27)
        self.assertEqual(sum(sheet['summary']['opening'] for sheet in report['sheets']), 2)
        for sheet in report['sheets']:
            self.assertTrue(sheet['reference']['ok'], sheet['reference'])
            self.assertEqual(sheet['cut']['contours'], len(sheet['contours']))
        passing = {(c['piece_id'], c['kind']) for sheet in report['sheets'] for c in sheet['contours']
                   if c['verdict'] == 'pass'}
        self.assertEqual(passing, {(f'amd_3T_{n:02}', 'outer') for n in (2, 3, 4, 6)})
        for sheet in report['sheets']:
            self.assertTrue(all(c['verdict'] == 'fail' for c in sheet['contours'] if c['kind'] == 'slot'))


if __name__ == '__main__':
    unittest.main()
