"""Regression checks for real-size A3 packing and rigid mechanical dimensions."""
import sys,unittest,json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tmp/pylibs'));sys.path.insert(0,str(ROOT/'scripts'))
from shapely.geometry import box,Point
from build_a3_release import shifted_poly,product_revisions,pdf_destination,polygon_of,draw_path,SIZE,MARGIN,GAP,MM
from nest_contours import rotated

class A3PackingTests(unittest.TestCase):
    def test_release_groups_match_the_registered_products(self):
        cfg=json.loads((ROOT/'configs/a3_release.json').read_text())
        rows=json.loads((ROOT/'configs/a3_placements.json').read_text())['groups']
        revs=product_revisions()
        self.assertEqual({g.split('/')[0] for g in cfg['current_groups']},set(revs)|{'10_combined'})
        self.assertEqual(set(rows),set(cfg['current_groups']))
        for family,rev in revs.items():
            for t in cfg['thicknesses']:
                self.assertEqual(cfg['current_groups'][f'{family}/{t}'],rev['pieces'],family)
        for t in cfg['thicknesses']:
            self.assertEqual(cfg['current_groups'][f'10_combined/{t}'],
                             sum(cfg['current_groups'][f'{f}/{t}'] for f in cfg['combined_revision']['families']))
            self.assertEqual(cfg['combined_revision']['pieces'][t],cfg['current_groups'][f'10_combined/{t}'])
            self.assertEqual(cfg['combined_revision']['sheets'][t],
                             len({r['page'] for r in rows[f'10_combined/{t}']}))

    def test_3t_and_5t_pieces_never_share_a_group(self):
        rows=json.loads((ROOT/'configs/a3_placements.json').read_text())['groups']
        for group,parts in rows.items():
            t=group.split('/')[-1];other='5T' if t=='3T' else '3T'
            for r in parts:
                self.assertIn(f'_{t}_',r['id']);self.assertNotIn(f'_{other}_',r['id'])
            self.assertEqual(len({r['id'] for r in parts}),len(parts))
            self.assertTrue(all(r['rotation_degrees']%15==0 for r in parts))

    def test_combined_group_covers_its_registered_families(self):
        cfg=json.loads((ROOT/'configs/a3_release.json').read_text())
        fams=cfg['combined_revision']['families']
        for t in ['3T','5T']:
            self.assertEqual(cfg['current_groups'][f'10_combined/{t}'],
                             sum(cfg['current_groups'][f'{f}/{t}'] for f in fams))
        rows=json.loads((ROOT/'configs/a3_placements.json').read_text())['groups']
        for t in ['3T','5T']:
            group=f'10_combined/{t}'
            self.assertEqual(len(rows[group]),cfg['current_groups'][group])
            self.assertEqual(sorted({r['page'] for r in rows[group]}),
                             list(range(1,cfg['combined_revision']['sheets'][t]+1)))

    def test_densest_page_front_loads_material_and_reports_the_remainder(self):
        import io,contextlib
        from nest_contours import densest_page,contour_nest
        def piece(name,w,h):
            poly=box(0,0,w,h);return {'id':name,'bounds':poly.bounds,'poly':poly}
        pieces=[piece(f'big{i}',150,150) for i in range(3)]+[piece(f'small{i}',30,30) for i in range(4)]
        with contextlib.redirect_stdout(io.StringIO()):
            page,left=densest_page(pieces,SIZE,MARGIN,GAP,trials=4)
            second=contour_nest(left,SIZE,MARGIN,GAP,trials=2)
        self.assertEqual(len(left),1);self.assertEqual(left[0]['poly'].area,22500)
        self.assertEqual(len(page['placements']),6)
        self.assertAlmostEqual(sum(p['piece']['poly'].area for p in page['placements']),48600)
        self.assertEqual(len(second[0]['placements']),1)

    def test_new_layouts_leave_room_for_exported_curve_drift(self):
        import io,contextlib
        from build_a3_release import nest_pages
        pieces=[{'id':f'p{i}','bounds':(0,0,150,150),'poly':box(0,0,150,150)} for i in range(3)]
        with contextlib.redirect_stdout(io.StringIO()):
            pages=nest_pages(pieces,trials=2)
        self.assertEqual([len(p['placements']) for p in pages],[2,1])
        for page in pages:
            shapes=[shifted_poly(p['piece']['poly'],p) for p in page['placements']]
            for i,shape in enumerate(shapes):
                x0,y0,x1,y1=shape.bounds
                self.assertGreater(min(x0,y0,SIZE[0]-x1,SIZE[1]-y1),MARGIN+.005)
                self.assertTrue(all(shape.distance(q)>GAP+.005 for q in shapes[:i]))

    def test_large_source_oblique_cut_avoids_rounded_form_matrix(self):
        import pymupdf as fitz
        from build_a3_release import transformed_cut_path
        from verify_laser_paths import contours
        source=box(402,102,512,172)
        place={'piece':{'bounds':source.bounds},'x':8,'y':8,'rotation':195}
        path='M402 102 L512 102 L512 172 L402 172 Z'
        mapped=transformed_cut_path(path,place)
        doc=fitz.open();page=doc.new_page(width=420*MM,height=297*MM)
        draw_path(page,mapped)
        actual=polygon_of(contours(page.get_drawings()[0])[0])
        expected=shifted_poly(source,place)
        self.assertLess(actual.boundary.hausdorff_distance(expected.boundary),.0001)

    def test_reviewed_layout_rejects_changed_mechanical_dimensions(self):
        from unittest.mock import patch
        import tempfile
        import build_a3_release as builder
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'configs').mkdir()
            rows=[{'id':'part','source_bounds_mm':[10,20,30,40],'x':8,'y':8,'rotation_degrees':15}]
            (root/'configs/a3_placements.json').write_text(json.dumps({'groups':{'demo':rows}}))
            source=box(10,20,30,40)
            with patch.object(builder,'ROOT',root):
                result=builder.reviewed_layout('demo',[{'id':'part','bounds':source.bounds,'poly':source}])
                self.assertEqual(result[0]['placements'][0]['rotation'],15)
                changed=box(10,20,30.2,40)
                with self.assertRaisesRegex(AssertionError,'Source dimensions changed'):
                    builder.reviewed_layout('demo',[{'id':'part','bounds':changed.bounds,'poly':changed}])

    def test_oblique_pdf_export_preserves_outline_hole_and_slot(self):
        import pymupdf as fitz
        from verify_laser_paths import contours
        paths=['M10 20L90 20L90 65L60 65L60 85L10 85Z',
               'M30 35C30 33.89543 30.89543 33 32 33C33.10457 33 34 33.89543 34 35C34 36.10457 33.10457 37 32 37C30.89543 37 30 36.10457 30 35Z',
               'M45 40L63.8 40L63.8 43L45 43Z']
        piece={'bounds':(10,20,90,85),'poly':polygon_of(paths[0])}
        source=fitz.open();page=source.new_page(width=120*MM,height=100*MM)
        for path in paths:draw_path(page,path)
        for angle in [15,105,225,345]:
            poly,origin=rotated(piece,angle)
            placement={'piece':piece,'rotation':angle,'rotated_origin':origin,'x':25,'y':30,'w':poly.bounds[2],'h':poly.bounds[3]}
            output=fitz.open();dest=output.new_page(width=420*MM,height=297*MM)
            dest.show_pdf_page(pdf_destination(placement),source,0,clip=fitz.Rect(9.85*MM,19.85*MM,90.15*MM,85.15*MM),rotate=angle)
            actual=[polygon_of(s) for d in dest.get_drawings() for s in contours(d)]
            self.assertEqual(len(actual),3)
            for a,path in zip(actual,paths):
                expected=shifted_poly(polygon_of(path),placement)
                self.assertLess(a.boundary.hausdorff_distance(expected.boundary),.002)
                self.assertAlmostEqual(expected.area,polygon_of(path).area,7)

    def test_rotation_preserves_hole_diameter_and_slot(self):
        place={'piece':{'bounds':(10,20,110,80)},'x':8,'y':8,'rotation':90}
        hole=Point(30,40).buffer(2,quad_segs=64)
        result=shifted_poly(hole,place)
        self.assertAlmostEqual(result.area,hole.area,8)
        self.assertAlmostEqual(result.bounds[2]-result.bounds[0],4,8)
        self.assertAlmostEqual(result.centroid.x,28,8)
        self.assertAlmostEqual(result.centroid.y,88,8)
        slot=shifted_poly(box(30,40,50.2,43.2),place)
        self.assertAlmostEqual(slot.bounds[2]-slot.bounds[0],3.2,8)
        self.assertAlmostEqual(slot.bounds[3]-slot.bounds[1],20.2,8)
if __name__=='__main__':unittest.main()
