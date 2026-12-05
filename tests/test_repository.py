from pathlib import Path
import sys,json,hashlib,tempfile,unittest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from source_pins import pinned_input,input_records
from verify_repository import output_inventory,PAGE_FILES

class RepositoryRegression(unittest.TestCase):
    def test_nesting_does_not_extend_protection_to_nearby_owned_paths(self):
        from verify_laser_paths import protected_contour
        from shapely.geometry import Polygon
        protected=Polygon([(0,0),(20,0),(20,5),(5,5),(5,20),(0,20)])
        self.assertFalse(protected_contour('M8 8 L12 8 L12 12 L8 12 Z',[protected]))
        self.assertFalse(protected_contour('M0 0 L20 0 L20 20 L0 20 Z',[protected]))
        self.assertTrue(protected_contour('M0 0 L20 0 L20 5 L5 5 L5 20 L0 20 Z',[protected]))

    def test_pinned_input_rejects_modified_bytes_and_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);data=b'original master'
            (root/'masters').mkdir();(root/'masters/plate.ai').write_bytes(data)
            spec={'file':'masters/plate.ai','sha256':hashlib.sha256(data).hexdigest()}
            self.assertEqual(pinned_input(spec,root),root/'masters/plate.ai')
            (root/'masters/plate.ai').write_bytes(b'altered')
            with self.assertRaisesRegex(ValueError,'Changed source'):pinned_input(spec,root)
            with self.assertRaises(ValueError):pinned_input({**spec,'file':'../escape'},root)

    def test_every_master_file_is_pinned_and_vice_versa(self):
        records=input_records()
        pinned={r['file'] for r in records}
        on_disk={p.relative_to(ROOT).as_posix() for p in (ROOT/'masters').rglob('*') if p.is_file()}
        self.assertGreater(len(pinned),0)
        self.assertEqual(pinned,on_disk)
        for r in records:self.assertIn('origin',r)

    def test_unregistered_and_partial_release_files_block_publication(self):
        config={'demo_revision':{'family':'07_demo'}}
        with tempfile.TemporaryDirectory() as d:
            out=Path(d);base=out/'a3_release';page=base/'07_demo/3T/sheet_01'
            (base/'07_demo').mkdir(parents=True)
            (base/'manifest.json').write_text(json.dumps({'groups':{'07_demo/3T':[{'folder':'a3_release/07_demo/3T/sheet_01'}]}}))
            for p in [base/'README.md',base/'07_demo/README.md',base/'07_demo/assembly.png',base/'07_demo_3T_A3.zip']:p.touch()
            output_inventory(out,config)
            page.mkdir(parents=True)
            for n in PAGE_FILES:(page/n).touch()
            output_inventory(out,config)
            rogue=page/'04_FIT_TEST.svg';rogue.touch()
            with self.assertRaisesRegex(ValueError,'Unregistered'):output_inventory(out,config)
            rogue.unlink();(page/'03_CUT_ONLY.pdf').unlink()
            with self.assertRaisesRegex(ValueError,'Missing'):output_inventory(out,config)
            (base/'07_demo/assembly.png').unlink()
            for n in PAGE_FILES:(page/n).unlink(missing_ok=True)
            with self.assertRaisesRegex(ValueError,'Missing'):output_inventory(out,config)

if __name__=='__main__':unittest.main()
