"""Regression tests for per-sheet print-shop delivery packages."""
from pathlib import Path
import json
import shutil
import sys
import tempfile
import unittest
import warnings
import zipfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tmp/pylibs'), str(ROOT / 'scripts'), str(ROOT / 'tests')]

import numpy as np
from PIL import Image

import print_delivery as pd
import verify_print_clearance as vpc
from artifact_hash import artifact_sha256
from sheet_factory import (make_art_doc, make_cut, make_piece, make_placement,
                           make_white, rect_path, render_sheet, write_manifest,
                           write_release_zip, write_validation)


class SyntheticDelivery:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.group = '10_combined/3T'
        self.sheet = 1
        self.revision = 'R01'
        self.outer_source = rect_path(30, 30, 130, 130)
        self.outer_page = rect_path(50, 50, 150, 150)
        art = make_art_doc([(40, 40, 120, 120)])
        self.piece = make_piece('piece_3T_01', self.outer_source, art)
        self.placement = make_placement(self.piece, 50, 50, 0)
        self.pages = [{'placements': [self.placement]}]
        self.print_png = render_sheet([self.placement], self.root / 'print.png')
        self.cut_pdf = make_cut(self.root / 'cut.pdf', [self.outer_page])
        self.white_png = make_white(self.root / 'white.png', [])
        self.validation = write_validation(self.root / 'validation.json',
                                           [('piece_3T_01', [self.outer_page])])
        self.release_root = self.root / 'release'
        self.release_root.mkdir()
        write_manifest(self.release_root / 'manifest.json',
                       {self.group: [{'folder': f'a3_release/{self.group}/sheet_01',
                                      'pieces': 1, 'contours': 1}]})
        write_release_zip(self.release_root / '10_combined_3T_A3.zip', self.group, 1,
                          self.print_png, self.cut_pdf, self.white_png, self.validation,
                          extra={'preview.png': b'first preview'})

    def build(self, output_root, release_root=None):
        return pd.build_packages('R01', only=self.group, cfg=vpc.load_config(),
                                 release_root=release_root or self.release_root,
                                 output_root=output_root)


class PrintDeliveryRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.synthetic = SyntheticDelivery(cls.root / 'synthetic')
        cls.real_master_layout = pd.master_layout
        cls.patcher = mock.patch.object(pd, 'master_layout',
                                        return_value=([cls.synthetic.piece], cls.synthetic.pages))
        cls.patcher.start()
        cls.output = cls.root / 'delivery'
        cls.result = cls.synthetic.build(cls.output)[0]
        cls.package = cls.output / cls.result['package']
        cls.archive = cls.output / f'{cls.result["package"]}.zip'

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop()
        cls.tmp.cleanup()

    def test_build_writes_a_verifiable_folder_and_zip(self):
        self.assertTrue(self.package.is_dir())
        self.assertTrue(self.archive.is_file())
        names = sorted(path.name for path in (self.package / 'delivery').iterdir())
        self.assertEqual(names, ['10_combined_3T_S01_R01_CUT_WITH_BLUE.ai',
                                 '10_combined_3T_S01_R01_PRINT.png', 'README.md'])
        self.assertTrue((self.package / 'review/overlay.pdf').is_file())
        self.assertTrue((self.package / 'audit/registration.json').is_file())
        self.assertTrue(pd.verify_delivery_package(self.package)['ok'])
        self.assertTrue(pd.verify_delivery_package(self.archive)['ok'])
        packages = pd.verify_delivery_packages(self.output)
        self.assertEqual(len(packages), 2)
        self.assertTrue(all(package['ok'] for package in packages))

    def test_blue_match_does_not_hide_a_half_millimetre_piece_shift(self):
        shifted = make_placement(self.synthetic.piece, 50.5, 50, 0)
        shifted_print = render_sheet([shifted], self.root / 'shifted.png')
        report = pd.check_registration(shifted_print, self.synthetic.cut_pdf,
                                        [self.synthetic.placement])
        self.assertFalse(report['ok'])
        self.assertTrue(any('piece_3T_01' in error for error in report['errors']))
        self.assertTrue(any(piece['art_mismatch_pixels'] > 0 for piece in report['pieces']))

    def test_art_lands_at_its_page_position_in_millimetres(self):
        with Image.open(self.synthetic.print_png) as image:
            rgba = np.array(image)
        rows, columns = np.where((rgba[:, :, 3] > 128) & (rgba[:, :, 2] < 128))
        edges = np.array([columns.min(), rows.min(), columns.max() + 1, rows.max() + 1]) * 25.4 / 300
        np.testing.assert_allclose(edges, [60, 60, 140, 140], atol=.05)

    def test_white_plate_must_match_the_pinned_master(self):
        extra = make_white(self.root / 'extra_white.png', [(1200, 1200, 1201, 1201)])
        release = self.root / 'white_release'
        shutil.copytree(self.synthetic.release_root, release)
        write_release_zip(release / '10_combined_3T_A3.zip', self.synthetic.group, 1, self.synthetic.print_png,
                          self.synthetic.cut_pdf, extra, self.synthetic.validation)
        output = self.root / 'white_delivery'
        with self.assertRaisesRegex(pd.DeliveryError, 'white pixels differ'):
            self.synthetic.build(output, release_root=release)
        self.assertEqual(list(output.iterdir()), [])
        approved = {**self.synthetic.piece, 'white': make_art_doc([(50, 50, 60, 60)])}
        report = pd.check_registration(self.synthetic.print_png, self.synthetic.cut_pdf,
                                       [make_placement(approved, 50, 50, 0)])
        self.assertGreater(report['pieces'][0]['white_mismatch_pixels'], 0)
        self.assertFalse(report['ok'])

    def test_extra_stroke_on_an_approved_cut_is_refused(self):
        spur = 'M50 50 L100 50 L100 55 L100 50 L150 50 L150 150 L50 150 Z'
        release = self.root / 'spur_release'
        shutil.copytree(self.synthetic.release_root, release)
        write_release_zip(release / '10_combined_3T_A3.zip', self.synthetic.group, 1, self.synthetic.print_png,
                          make_cut(self.root / 'spur.pdf', [spur]), self.synthetic.white_png, self.synthetic.validation)
        output = self.root / 'spur_delivery'
        with self.assertRaisesRegex(pd.DeliveryError, 'crosses or retraces itself'):
            self.synthetic.build(output, release_root=release)
        self.assertEqual(list(output.iterdir()), [])

    def test_backup_audit_does_not_replace_the_audit(self):
        folder = self.root / 'backup_audit'
        shutil.copytree(self.package, folder)
        (folder / 'audit/registration.json').rename(folder / 'audit/registration.json.bak')
        with self.assertRaisesRegex(ValueError, 'missing audit/registration.json'):
            vpc.verify_path(folder)

    def test_checker_refuses_audited_files_that_are_lost_or_changed(self):
        for label, change in [('lost', Path.unlink), ('changed', lambda path: path.write_bytes(path.read_bytes() + b'\n'))]:
            with self.subTest(label=label):
                folder = self.root / f'audited_{label}'
                shutil.copytree(self.package, folder)
                change(folder / 'review/overlay.pdf')
                with self.assertRaisesRegex(ValueError, 'review/overlay.pdf is missing or differs'):
                    vpc.verify_path(folder)
        folder = self.root / 'audited_nothing'
        shutil.copytree(self.package, folder)
        audit = folder / 'audit/registration.json'
        audit.write_text(json.dumps({**json.loads(audit.read_text(encoding='utf-8')), 'outputs': {}}), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'is missing or differs from the audited file'):
            vpc.verify_path(folder)

    def test_second_copy_of_a_print_is_refused_in_either_order(self):
        bad = render_sheet([make_placement(self.synthetic.piece, 40, 50, 0)], self.root / 'bad.png').read_bytes()
        release = self.synthetic.release_root / '10_combined_3T_A3.zip'
        outputs = self.root / 'duplicate_outputs'
        for source, ending, check in [
                (self.archive, '_PRINT.png', pd.verify_delivery_package),
                (self.archive, '_PRINT.png', vpc.verify_path),
                (release, '01_PRINT_300ppi.png', vpc.verify_path),
                (release, '01_PRINT_300ppi.png', lambda path: self.synthetic.build(outputs, path.parent))]:
            with zipfile.ZipFile(source) as zf:
                members = [(name, zf.read(name)) for name in zf.namelist()]
            name = next(name for name, _ in members if name.endswith(ending))
            for alias in (name, name.upper(), './' + name, name.replace('/', '//', 1)):
                for order in ([(alias, bad), *members], [*members, (alias, bad)]):
                    with self.subTest(source=source.name, alias=alias, first=order[0][0]):
                        folder = Path(tempfile.mkdtemp(dir=self.root))
                        shutil.copy2(self.synthetic.release_root / 'manifest.json', folder)
                        with warnings.catch_warnings(), zipfile.ZipFile(folder / source.name, 'w') as zf:
                            warnings.simplefilter('ignore')
                            for member, data in order:
                                zf.writestr(member, data)
                        with self.assertRaisesRegex(ValueError, 'duplicate or ambiguous ZIP member names'):
                            check(folder / source.name)
        self.assertEqual(list(outputs.iterdir()), [])

    def test_audit_does_not_record_build_machine_paths(self):
        audit = (self.package / 'audit/registration.json').read_text(encoding='utf-8')
        self.assertNotIn(str(self.root), audit)
        self.assertNotIn('.staging-', audit)

    def test_mixed_thickness_sheet_or_revision_fails_package(self):
        for label, old, new in [
            ('thickness', '10_combined_3T_S01_R01', '10_combined_5T_S01_R01'),
            ('sheet', '10_combined_3T_S01_R01', '10_combined_3T_S02_R01'),
            ('revision', '10_combined_3T_S01_R01', '10_combined_3T_S01_R02'),
        ]:
            with self.subTest(label=label):
                folder = self.root / f'mixed_{label}'
                shutil.copytree(self.package, folder)
                cut = next((folder / 'delivery').glob('*_CUT_WITH_BLUE.ai'))
                cut.rename(cut.with_name(cut.name.replace(old, new)))
                with self.assertRaises(pd.DeliveryError):
                    pd.verify_delivery_package(folder)

    def test_preview_only_change_keeps_print_pixels_and_cut_geometry(self):
        other_release = self.root / 'other_release'
        other_release.mkdir()
        write_manifest(other_release / 'manifest.json',
                       {self.synthetic.group: [{'folder': f'a3_release/{self.synthetic.group}/sheet_01',
                                                'pieces': 1, 'contours': 1}]})
        write_release_zip(other_release / '10_combined_3T_A3.zip', self.synthetic.group, 1,
                          self.synthetic.print_png, self.synthetic.cut_pdf,
                          self.synthetic.white_png, self.synthetic.validation,
                          extra={'preview.png': b'second preview'})
        other_output = self.root / 'other_delivery'
        other = self.synthetic.build(other_output, release_root=other_release)[0]
        other_package = other_output / other['package']
        first_print = next((self.package / 'delivery').glob('*_PRINT.png'))
        second_print = next((other_package / 'delivery').glob('*_PRINT.png'))
        self.assertEqual(artifact_sha256(first_print), artifact_sha256(second_print))
        first_cut, second_cut = (
            vpc.parse_cut(vpc.discover(package)[0], vpc.clearance_config(), True)['entries']
            for package in (self.package, other_package))
        self.assertEqual(len(first_cut), len(second_cut))
        for a, b in zip(first_cut, second_cut):
            self.assertLess(a['poly'].boundary.hausdorff_distance(b['poly'].boundary), .000001)
        first_audit = json.loads((self.package / 'audit/registration.json').read_text())
        second_audit = json.loads((other_package / 'audit/registration.json').read_text())
        self.assertEqual(first_audit['parts'], second_audit['parts'])

    def test_real_combined_zip_is_refused_and_leaves_no_output(self):
        refused = self.root / 'refused'
        with mock.patch.object(pd, 'master_layout', self.__class__.real_master_layout):
            with self.assertRaisesRegex(pd.DeliveryError, 'clearance failed: .*below ink clearance'):
                pd.build_packages('R01', only='10_combined/3T', cfg=vpc.load_config(),
                                  release_root=ROOT / 'output/a3_release', output_root=refused)
        self.assertTrue(refused.is_dir())
        self.assertEqual(list(refused.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
