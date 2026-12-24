"""Validate A3 artifacts against source contours after rigid placement.

Kerf compensation is always on: every released cut file of every group — every
page of every cut PDF and every cut SVG — is scanned for nominal
(uncompensated) mounting slots, whatever product it holds.
"""
from pathlib import Path
import sys,json,zipfile,math,hashlib
import xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tmp/pylibs'))
import numpy as np
import pymupdf as fitz
from PIL import Image
from shapely.geometry import Polygon
from build_a3_release import polygon_of,extract_layers,MM,GAP,MARGIN
from slot_fit import CONFIG,len_slot_fit,product_revisions,extra_nominals
from verify_laser_paths import contours,native_pdf,inspect_pdf
from artifact_hash import artifact_sha256

ZIP_MEMBERS={'01_PRINT_300ppi.png','03_CUT_ONLY.pdf','03_CUT_ONLY.svg','04_WHITE_INK_MASK_300ppi.png','preview.png','cut_detail.png','README.md','validation.json'}
MAX_FILE_BYTES=95_000_000

def compare_geometry(file,spec):
    if file.name=='03_CUT_ONLY.pdf':doc=fitz.open(file)
    else:doc=extract_layers(file,['LASER_CUT'])
    assert len(doc)==1 and abs(doc[0].rect.width/MM-420)<.01 and abs(doc[0].rect.height/MM-297)<.01,file
    actual=[polygon_of(s).buffer(0) for d in doc[0].get_drawings() for s in contours(d)]
    expected=[Polygon(q) for p in spec['parts'] for q in p['expected_paths']]
    assert len(actual)==len(expected),(file,len(actual),len(expected))
    remaining=set(range(len(actual)));maximum=0
    for e in expected:
        choices=[i for i in remaining if all(abs(x-y)<.01 for x,y in zip(e.bounds,actual[i].bounds))]
        assert choices,(file,'missing original path',e.bounds)
        delta,i=min((e.boundary.hausdorff_distance(actual[i].boundary),i) for i in choices)
        assert delta<=.002,(file,'changed mechanical geometry',delta)
        remaining.remove(i);maximum=max(maximum,delta)
    return maximum

def slot_specs():
    """Nominal slot length -> tab width: the standard slot plus every product's declared extras."""
    fit=CONFIG['len_slot_fit'];specs={fit['source_slot_mm'][0]:fit['tab_width_mm']}
    for rev in product_revisions().values():specs.update(extra_nominals(rev))
    return specs

def _slot_refs(thickness):
    t=float(thickness.removesuffix('T'))
    return [(key,ref) for length,tab in slot_specs().items()
            for key,ref in [('nominal',(length,t)),('compensated',len_slot_fit(thickness,tab))]]

def _count_slot_size(poly,refs,counts):
    c=np.array(poly.minimum_rotated_rectangle.exterior.coords)
    size=sorted([math.hypot(*(c[1]-c[0])),math.hypot(*(c[2]-c[1]))],reverse=True)
    for key,ref in refs:
        if all(abs(a-b)<.005 for a,b in zip(size,ref)):counts[key]+=1

def slot_counts(source,thickness,*,cut_layer_only=False):
    """Count nominal vs kerf-compensated mounting slots on EVERY page of a cut PDF."""
    doc=fitz.open(stream=source,filetype='pdf') if isinstance(source,(bytes,bytearray)) else fitz.open(source)
    refs=_slot_refs(thickness);counts={'nominal':0,'compensated':0}
    with doc:
        if cut_layer_only:
            ocgs=doc.get_ocgs()
            cut=[i for i,g in ocgs.items() if g['name']=='1_LASER_CUT']
            assert cut,(source,'missing master cut layer')
            doc.set_layer(-1,basestate='OFF',on=cut,off=[i for i in ocgs if i not in cut])
            return slot_counts(doc.tobytes(),thickness)
        for page in doc:
            for d in page.get_drawings():
                for s in contours(d):_count_slot_size(polygon_of(s).buffer(0),refs,counts)
    return counts

def check_product_master_slots(folder,thickness,expected):
    """Check each product master independently, including the layered AI cut plate."""
    for file in (folder/'02_MASTER.ai',folder/'03_CUT_ONLY.pdf'):
        counts=slot_counts(file,thickness,cut_layer_only=file.suffix=='.ai')
        assert counts['nominal']==0,(file,'nominal (uncompensated) slot in a product master',counts)
        assert counts['compensated']==expected,(file,'compensated slot count changed',counts)

def svg_cut_paths(source):
    """Every cut-layer path string of a released cut SVG."""
    text=Path(source).read_text(encoding='utf-8') if not isinstance(source,str) else source
    root=ET.fromstring(text)
    layers=[e for e in root.iter() if e.get('id') in ('1_LASER_CUT','LASER_CUT')]
    return [p.get('d') for g in layers for p in g.iter('{http://www.w3.org/2000/svg}path')]

def slot_counts_svg(source,thickness):
    """Count nominal vs kerf-compensated mounting slots in a released cut SVG."""
    refs=_slot_refs(thickness);counts={'nominal':0,'compensated':0}
    for d in svg_cut_paths(source):_count_slot_size(polygon_of(d).buffer(0),refs,counts)
    return counts

def expected_slots(group):
    family=group.split('/')[0];revs=product_revisions()
    if family in revs:return revs[family]['slots']
    if family=='10_combined':return sum(revs[f]['slots'] for f in CONFIG['combined_revision']['families'])
    return None

def check_slots(group,cut_sources):
    """Every released cut file must hold zero nominal slots and the group's slot count.

    cut_sources: (label, kind, data) tuples; kind 'pdf' (path or bytes) or
    'svg' (path or text). The nominal check is per file; the compensated count
    is checked per format, summed over the group's files.
    """
    expected=expected_slots(group)
    report={};totals={}
    for label,kind,data in cut_sources:
        thickness=group.split('/')[-1]
        counts=slot_counts(data,thickness) if kind=='pdf' else slot_counts_svg(data,thickness)
        assert counts['nominal']==0,(group,label,'nominal (uncompensated) slot in a released cut path',counts)
        report[label]=counts
        total=totals.setdefault(kind,{'nominal':0,'compensated':0})
        for key,n in counts.items():total[key]+=n
    if expected is not None:
        for kind,total in totals.items():
            assert total['compensated']==expected,(group,kind,'compensated slot count changed',total)
    return report

def zip_expected_members(group,pages):
    expected={'a3_release/README.md','a3_release/'+group.split('/')[0]+'/README.md'}
    expected.update(p['folder']+'/'+n for p in pages for n in ZIP_MEMBERS)
    return expected

def released_zip_audit():
    """CI check of the committed release ZIPs alone (sheet folders are local build output)."""
    base=ROOT/'output/a3_release';manifest=json.loads((base/'manifest.json').read_text(encoding='utf-8'))
    assert set(manifest['groups'])==set(CONFIG['current_groups']),'Incomplete A3 release'
    tmp=ROOT/'tmp/zip_audit';tmp.mkdir(parents=True,exist_ok=True)
    records=[]
    for group,pages in sorted(manifest['groups'].items()):
        file=base/(group.replace('/','_')+'_A3.zip')
        assert file.is_file(),(group,'release ZIP missing; run build_a3_release.py and package_a3_release.py first')
        assert file.stat().st_size<MAX_FILE_BYTES,file
        assert sum(p['pieces'] for p in pages)==CONFIG['current_groups'][group],group
        with zipfile.ZipFile(file) as z:
            assert z.testzip() is None
            names=z.namelist()
            assert len(names)==len(set(names)) and set(names)==zip_expected_members(group,pages),(file,'Missing, duplicate or extra ZIP members')
            cuts=[]
            for page in pages:
                spec=json.loads(z.read(page['folder']+'/validation.json'))
                assert spec['pieces']==page['pieces'] and spec['closed_contours']==page['contours'],page['folder']
                pdf=z.read(page['folder']+'/03_CUT_ONLY.pdf')
                assert len(fitz.open(stream=pdf,filetype='pdf'))==1,(page['folder'],'unexpected extra cut PDF page')
                cuts.append((page['folder']+'/03_CUT_ONLY.pdf','pdf',pdf))
                svg=z.read(page['folder']+'/03_CUT_ONLY.svg').decode('utf-8')
                assert len(svg_cut_paths(svg))==spec['closed_contours'],(page['folder'],'SVG cut path count changed')
                cuts.append((page['folder']+'/03_CUT_ONLY.svg','svg',svg))
                target=tmp/(page['folder'].replace('/','_')+'.pdf');target.write_bytes(pdf)
                protected=[Polygon(q) for p in spec['parts'] if p['protected_original'] for q in p['expected_paths']]
                laser=inspect_pdf(target,(),protected)
                assert not laser['errors'],(page['folder'],laser['errors'])
                assert laser['outer_contours']==spec['pieces'] and laser['contours']==spec['closed_contours'],page['folder']
                assert laser['minimum_piece_gap_mm'] is None or laser['minimum_piece_gap_mm']>=2.998,page['folder']
            slots=check_slots(group,cuts)
        records.append({'group':group,'zip':file.name,'pages':len(pages),'slots':slots})
        print(group,'zip ok, slots',slots,flush=True)
    from print_delivery import verify_delivery_packages
    deliveries=verify_delivery_packages()
    (tmp/'report.json').write_text(json.dumps(records,indent=2),encoding='utf-8')
    print(json.dumps({'zips_checked':len(records),'delivery_packages':len(deliveries),'nominal_slots':0,'errors':0}),flush=True)
    return records

def main(check_zips=True,check_native=True):
    out=ROOT/'output';base=out/'a3_release';manifest=json.loads((base/'manifest.json').read_text(encoding='utf-8'))
    wanted=CONFIG['current_groups'];revs=product_revisions();combined=CONFIG['combined_revision']
    reviewed=json.loads((ROOT/'configs/a3_placements.json').read_text(encoding='utf-8'))['groups']
    family_ids={};family_protected={}
    for group,pages in manifest['groups'].items():
        if group.split('/')[0] not in combined['families']:continue
        t=group.split('/')[-1]
        parts=[p for page in pages for p in json.loads((out/page['folder']/'validation.json').read_text(encoding='utf-8'))['parts']]
        family_ids.setdefault(t,set()).update(p['id'] for p in parts)
        family_protected[t]=family_protected.get(t,0)+sum(p['protected_original'] for p in parts)
    assert set(manifest['groups'])==set(wanted),'Incomplete A3 release'
    assert set(reviewed)==set(wanted),'Incomplete reviewed layout inventory'
    assert CONFIG['include_test_pieces'] is False and manifest['test_pieces_included'] is False
    records=[];slot_report={};minimum_proof={}
    for group,pages in manifest['groups'].items():
        family,t=group.split('/')
        assert sum(p['pieces'] for p in pages)==wanted[group]
        assert len(pages)==(combined['sheets'][t] if family=='10_combined' else 1),(group,'A3 sheet count')
        protected_count=0;ids=[];cuts=[];parts=[]
        for page in pages:
            folder=out/page['folder'];spec=json.loads((folder/'validation.json').read_text(encoding='utf-8'))
            assert spec['canvas_mm']==[420,297] and spec['artwork_scale']==1
            assert spec['pieces']==page['pieces'] and spec['closed_contours']==page['contours']
            assert spec['minimum_gap_mm']>=2.998
            assert spec['layout_method']=='15-degree contour nesting'
            planned={r['id']:r for r in reviewed[group]}
            page_ids={p['id'] for p in spec['parts']}
            if family=='10_combined':assert page_ids<=set(planned),(group,'page part outside reviewed inventory')
            else:assert set(planned)==page_ids
            for p in spec['parts']:
                r=planned[p['id']]
                assert p['rotation_degrees']==r['rotation_degrees'] and p['rotation_degrees']%15==0,(group,p['id'],'Changed reviewed rotation')
                assert p.get('rotated_origin_mm') is not None
                assert max(abs(a-b) for a,b in zip(p['placed_bounds_mm'][:2],[r['x'],r['y']]))<.0001
                assert max(abs(a-b) for a,b in zip(p['source_bounds_mm'],r['source_bounds_mm']))<.0001
            protected_count+=sum(p['protected_original'] for p in spec['parts'])
            ids.extend(p['id'] for p in spec['parts']);parts.extend(spec['parts'])
            changes={name:compare_geometry(folder/name,spec) for name in ['03_CUT_ONLY.pdf','02_MASTER.pdf','02_MASTER.ai']}
            cuts.append((page['folder']+'/03_CUT_ONLY.pdf','pdf',folder/'03_CUT_ONLY.pdf'))
            cuts.append((page['folder']+'/03_CUT_ONLY.svg','svg',folder/'03_CUT_ONLY.svg'))
            if check_native:
                native=folder/'02_MASTER.vectorcraft'
                rel=native.relative_to(out).as_posix()
                cached=ROOT/'tmp/laser_preflight'/(hashlib.sha256(rel.encode()).hexdigest()[:16]+'.pdf')
                if not cached.exists() or cached.stat().st_mtime<native.stat().st_mtime:
                    cached.parent.mkdir(parents=True,exist_ok=True)
                    assert native_pdf(native,cached)
                changes['02_MASTER.vectorcraft']=compare_geometry(cached,spec)
            images=[]
            for name in ['01_PRINT_300ppi.png','04_WHITE_INK_MASK_300ppi.png']:
                p=folder/name
                with Image.open(p) as im:
                    assert im.size==tuple(math.ceil(x*300/25.4) for x in [420,297]),(p,im.size)
                    assert im.mode=='RGBA' and all(abs(x-300)<.1 for x in im.info['dpi'])
                    images.append({'file':str(p.relative_to(out)),'pixels':im.size})
            # Pixel geometry of the authoritative print PDF and previewed master.
            a=extract_layers(folder/'02_MASTER.pdf',['PRINT_ARTWORK','CORNER_REFERENCE'])
            b=fitz.open(folder/'01_PRINT.pdf')
            ap=a[0].get_pixmap(matrix=fitz.Matrix(1,1),alpha=True)
            bp=b[0].get_pixmap(matrix=fitz.Matrix(1,1),alpha=True)
            assert ap.samples==bp.samples,(folder,'master print content differs')
            files=[p for p in folder.iterdir() if p.is_file()]
            assert all(p.stat().st_size<MAX_FILE_BYTES for p in files),(folder,'oversize artifact')
            records.append({'folder':page['folder'],'pieces':spec['pieces'],'contours':spec['closed_contours'],
                            'max_export_deviation_mm':changes,'png':images,
                            'sha256':{p.name:artifact_sha256(p) for p in files}})
        slot_report[group]=check_slots(group,cuts)
        assert len(ids)==len(set(ids)),group
        assert all(x.endswith(tuple(f'_{n:02}' for n in range(1,100))) and f'_{t}_' in x for x in ids),(group,'3T and 5T pieces mixed')
        assert not any('fit' in x.lower() or 'test' in x.lower() for x in ids),(group,'Test pieces are prohibited')
        if family in revs:
            rev=revs[family]
            assert set(ids)=={f'{rev["slug"]}_{t}_{i:02}' for i in range(1,rev['pieces']+1)}
            assert sum(p['contours'] for p in pages)==rev['closed_paths']
        if family=='10_combined':
            assert set(ids)==family_ids[t],(group,'Combined inventory changed')
            assert protected_count==family_protected[t],(group,'Combined protected originals changed')
            # Subtract through-holes for physical material, not bounding boxes. Pieces
            # kept GAP apart exclude disjoint half-gap envelopes, so their total area
            # must fit the usable area grown by the same half gap.
            material_area=0;footprint=0
            for p in parts:
                polys=[Polygon(q) for q in p['expected_paths']];areas=[q.area for q in polys]
                material_area+=2*max(areas)-sum(areas)
                footprint+=polys[areas.index(max(areas))].buffer(GAP/2).area
            usable=(CONFIG['canvas_mm'][0]-2*MARGIN)*(CONFIG['canvas_mm'][1]-2*MARGIN)
            grown=(CONFIG['canvas_mm'][0]-2*MARGIN+GAP)*(CONFIG['canvas_mm'][1]-2*MARGIN+GAP)
            lower_bound=max(math.ceil(material_area/(420*297)),math.ceil(footprint/grown))
            assert lower_bound==len(pages)==combined['sheets'][t],(group,'combined sheet count is not the area lower bound')
            minimum_proof[t]={'net_material_area_mm2':material_area,'single_A3_area_mm2':420*297,
                'half_gap_footprint_mm2':footprint,'usable_area_mm2':usable,'usable_area_with_half_gap_mm2':grown,
                'area_lower_bound_sheets':lower_bound,'feasible_sheets':len(pages),'optimal_sheet_count_proven':lower_bound==len(pages)}
    packages=[]
    if check_zips:
        for group in sorted(wanted):
            file=base/(group.replace('/','_')+'_A3.zip')
            with zipfile.ZipFile(file) as z:
                assert z.testzip() is None
                names=z.namelist()
                assert len(names)==len(set(names)) and set(names)==zip_expected_members(group,manifest['groups'][group]),(file,'Missing, duplicate or extra ZIP members')
                for name in names:
                    current=out/name
                    assert current.is_file(),(file,name)
                    assert artifact_sha256(current,z.read(name))==artifact_sha256(current),(file,name,'stale ZIP entry')
            assert file.stat().st_size<MAX_FILE_BYTES,file
            packages.append({'file':file.relative_to(out).as_posix(),'bytes':file.stat().st_size,'sha256':artifact_sha256(file)})
        assert len(packages)==len(wanted),len(packages)
    result={'revision':CONFIG['revision'],'checked_pages':len(records),'native_geometry_checked':check_native,
            'slot_fit':{'status':CONFIG['len_slot_fit']['status'],'nominal_slots_released':0,'groups':slot_report},
            'records':records,'packages':packages,'errors':[],'selected_thickness':CONFIG['selected_thickness'],
            'combined_minimum_sheet_proof':minimum_proof,
            'source_artwork_scale':1,'physical_cut_test':False,'test_pieces_included':False,
            'limitations':['Software checks do not validate physical kerf, material thickness or printer registration.',
                           'Kerf compensation values are standard starting values, not physically measured.',
                           'Native editing state is in .vectorcraft. Compact .ai retains PDF-compatible vector layers.']}
    (base/'A3_VALIDATION.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'a3_pages_checked':len(records),'a3_packages':len(packages),'nominal_slots':0,'errors':0}),flush=True)
    return result

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--skip-native',action='store_true')
    parser.add_argument('--zips-only',action='store_true',help='check only the committed release ZIPs (CI)')
    args=parser.parse_args()
    if args.zips_only:released_zip_audit()
    else:main(check_native=not args.skip_native)
