"""Kerf/fit compensation for mounting slots (issue #1): always on, for every product."""
import sys,unittest,math
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tmp/pylibs'));sys.path.insert(0,str(ROOT/'scripts'))
import numpy as np
import pymupdf as fitz
from shapely.geometry import box
from laser_paths import slot_path,audit_path,cut_path
import build_a3_release
from build_a3_release import len_slot_fit,compensate_len_slots,prepare_product,product_revisions,draw_path,MM,CONFIG
from verify_a3_release import check_slots,slot_counts,slot_counts_svg
from vector_utils import svg_doc,layer

def size(poly):
    c=np.array(poly.minimum_rotated_rectangle.exterior.coords)
    return sorted([math.hypot(*(c[1]-c[0])),math.hypot(*(c[2]-c[1]))],reverse=True)

def entry(poly,protected=False):
    path=cut_path(poly);stats,actual=audit_path(path)
    return dict(path=path,poly=actual,protected=protected,stats=stats)

def rounded(cx,cy,l,w,r=.35):
    return box(cx-l/2+r,cy-w/2+r,cx+l/2-r,cy+w/2-r).buffer(r,quad_segs=16)

class LenSlotFitTests(unittest.TestCase):
    def test_standard_values_and_formula(self):
        self.assertEqual(len_slot_fit('3T'),(17.9,2.9))
        self.assertEqual(len_slot_fit('5T'),(17.8,4.85))
        self.assertNotIn('applies_to',CONFIG['len_slot_fit'])
        fit=CONFIG['len_slot_fit']
        for t,(length,width) in [('3T',len_slot_fit('3T')),('5T',len_slot_fit('5T'))]:
            v=fit['thickness'][t]
            # After cutting: slot grows one kerf, tab shrinks one kerf.
            self.assertAlmostEqual(width+v['kerf_mm']-v['part_thickness_mm'],v['thickness_clearance_mm'],9)
            self.assertAlmostEqual((length+v['kerf_mm'])-(fit['tab_width_mm']-v['kerf_mm']),v['side_clearance_mm'],9)

    def test_slot_path_is_exact_at_any_angle(self):
        for angle in [0,15,90,135]:
            _,poly=audit_path(slot_path((40,30),angle,17.9,2.9,.35))
            a,b=size(poly)
            self.assertAlmostEqual(a,17.9,5);self.assertAlmostEqual(b,2.9,5)
            self.assertAlmostEqual(poly.centroid.x,40,6);self.assertAlmostEqual(poly.centroid.y,30,6)

    def test_only_nominal_len_slots_change(self):
        outer=entry(box(0,0,120,60))
        len_slot=entry(rounded(30,20,18.8,3))
        other_hole=entry(rounded(80,20,20.2,3.2))
        guarded=entry(rounded(60,45,18.8,3),protected=True)
        piece=dict(paths=[outer,len_slot,other_hole,guarded],bounds=outer['poly'].bounds)
        before={id(e):e['path'] for e in piece['paths']}
        b=len_slot['poly'].bounds;mid=((b[0]+b[2])/2,(b[1]+b[3])/2)
        self.assertEqual(compensate_len_slots([piece],'3T'),1)
        a,b=size(len_slot['poly'])
        self.assertAlmostEqual(a,17.9,4);self.assertAlmostEqual(b,2.9,4)
        self.assertAlmostEqual(len_slot['poly'].centroid.x,mid[0],6)
        self.assertAlmostEqual(len_slot['poly'].centroid.y,mid[1],6)
        self.assertEqual(len_slot['slot_fit']['angle_degrees']%180,0)
        for e in [outer,other_hole,guarded]:self.assertEqual(e['path'],before[id(e)])

    def test_new_product_is_compensated_without_config_changes(self):
        def dummy(t):
            outer=entry(box(0,0,200,60));thick=float(t[0])
            standard=[entry(rounded(40,20,18.8,thick)),entry(rounded(100,20,18.8,thick))]
            wide=entry(rounded(160,20,30.8,thick))
            return [dict(paths=[outer,*standard,wide],bounds=outer['poly'].bounds)],standard,wide
        rev={'family':'99_dummy','slug':'dummy','pieces':1,'closed_paths':4,'slots':2}
        revision_blocks={k:v for k,v in CONFIG.items() if k.endswith('_revision')}
        with patch.dict(build_a3_release.CONFIG,{'dummy_revision':rev}):
            self.assertIn('99_dummy',product_revisions())
            for t,drawn in [('3T',(17.9,2.9)),('5T',(17.8,4.85))]:
                pieces,standard,wide=dummy(t)
                prepare_product(pieces,rev,t)
                for e in standard:
                    for a,b in zip(drawn,size(e['poly'])):self.assertAlmostEqual(a,b,4)
                self.assertNotIn('slot_fit',wide)
                declared={**rev,'slots':3,'wide_slot':{'source_slot_mm':30.8,'tab_width_mm':30}}
                pieces,standard,wide=dummy(t)
                prepare_product(pieces,declared,t)
                for a,b in zip(len_slot_fit(t,30),size(wide['poly'])):self.assertAlmostEqual(a,b,4)
        self.assertEqual({k:v for k,v in CONFIG.items() if k.endswith('_revision')},revision_blocks)

    def test_every_registered_product_is_in_the_release(self):
        revs=product_revisions()
        self.assertTrue(set(CONFIG['combined_revision']['families'])<=set(revs))
        self.assertEqual({g.split('/')[0] for g in CONFIG['current_groups']},set(revs)|{'10_combined'})
        for rev in revs.values():
            self.assertGreater(rev['slots'],0)
            for t in CONFIG['thicknesses']:
                self.assertIn(f'{rev["family"]}/{t}',CONFIG['current_groups'])

    def test_verify_rejects_any_nominal_slot_in_a_released_cut(self):
        def cut_pdf(*pages_slots):
            doc=fitz.open()
            for slots in pages_slots:
                page=doc.new_page(width=420*MM,height=297*MM)
                draw_path(page,cut_path(box(20,20,220,90)))
                for i,(length,width) in enumerate(slots):
                    draw_path(page,slot_path((60+60*i,50),0,length,width,.35))
            return doc.tobytes()
        def cut_svg(slots):
            paths=[cut_path(box(20,20,220,90))]+[slot_path((60+60*i,50),0,l,w,.35) for i,(l,w) in enumerate(slots)]
            body=''.join(f'<path d="{p}" fill="none" stroke="#ff0000" stroke-width="0.001"/>' for p in paths)
            return svg_doc(420,297,layer('LASER_CUT',body))
        good=[(17.9,2.9),(17.9,2.9)]
        sources=[('a/03_CUT_ONLY.pdf','pdf',cut_pdf(good)),('a/03_CUT_ONLY.svg','svg',cut_svg(good))]
        self.assertEqual(slot_counts(cut_pdf(good),'3T'),{'nominal':0,'compensated':2})
        self.assertEqual(slot_counts_svg(cut_svg(good),'3T'),{'nominal':0,'compensated':2})
        self.assertEqual(check_slots('99_dummy/3T',sources),
            {'a/03_CUT_ONLY.pdf':{'nominal':0,'compensated':2},'a/03_CUT_ONLY.svg':{'nominal':0,'compensated':2}})
        for nominal in [(18.8,3),(36.8,3),(27.8,3)]:
            with self.assertRaisesRegex(AssertionError,'nominal'):
                check_slots('99_dummy/3T',[('a/03_CUT_ONLY.pdf','pdf',cut_pdf([good[0],nominal]))])
            with self.assertRaisesRegex(AssertionError,'nominal'):
                check_slots('99_dummy/3T',[('a/03_CUT_ONLY.svg','svg',cut_svg([good[0],nominal]))])
        # A nominal slot on page 2 of a multi-page cut PDF is counted, not skipped.
        two_pages=cut_pdf(good,[(18.8,3)])
        self.assertEqual(slot_counts(two_pages,'3T'),{'nominal':1,'compensated':2})
        with self.assertRaisesRegex(AssertionError,'nominal'):
            check_slots('99_dummy/3T',[('a/03_CUT_ONLY.pdf','pdf',two_pages)])
        with self.assertRaisesRegex(AssertionError,'count'):
            check_slots('07_len_origin/3T',sources)

if __name__=='__main__':unittest.main()
