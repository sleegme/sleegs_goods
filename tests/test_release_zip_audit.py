"""Planted nominal-slot defects in released cut files must fail the ZIP audit."""
import math,os,shutil,subprocess,sys,tempfile,unittest,zipfile
from pathlib import Path
import xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'tmp/pylibs')]
import numpy as np
import pymupdf as fitz
from build_a3_release import polygon_of,draw_path,MM
from laser_paths import slot_path
from slot_fit import len_slot_fit
from verify_laser_paths import contours

ZIP='output/a3_release/07_len_origin_3T_A3.zip'
PDF_MEMBER='a3_release/07_len_origin/3T/sheet_01/03_CUT_ONLY.pdf'
SVG_MEMBER='a3_release/07_len_origin/3T/sheet_01/03_CUT_ONLY.svg'
SVG_NS='{http://www.w3.org/2000/svg}path'

def scratch_release():
    d=Path(tempfile.mkdtemp(prefix='sg_zip_audit_'))
    shutil.copytree(ROOT/'scripts',d/'scripts',ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(ROOT/'configs',d/'configs')
    (d/'output/a3_release').mkdir(parents=True)
    shutil.copy2(ROOT/'output/a3_release/manifest.json',d/'output/a3_release/manifest.json')
    for z in (ROOT/'output/a3_release').glob('*_A3.zip'):shutil.copy2(z,d/'output/a3_release')
    return d

def run_audit(root):
    env=dict(os.environ)
    pylibs=ROOT/'tmp/pylibs'
    if pylibs.is_dir():env['PYTHONPATH']=str(pylibs)
    else:env.pop('PYTHONPATH',None)
    return subprocess.run([sys.executable,'scripts/verify_a3_release.py','--zips-only'],
                          cwd=root,env=env,capture_output=True,text=True,timeout=600)

def slot_geometry(path):
    poly=polygon_of(path).buffer(0)
    c=np.array(poly.minimum_rotated_rectangle.exterior.coords)
    size=sorted([math.hypot(*(c[1]-c[0])),math.hypot(*(c[2]-c[1]))],reverse=True)
    return size,poly

def nominal_slot(path,thickness='3T'):
    """Same center and orientation as the compensated slot, nominal size."""
    size,poly=slot_geometry(path)
    assert all(abs(a-b)<.005 for a,b in zip(size,len_slot_fit(thickness))),size
    c=np.array(poly.minimum_rotated_rectangle.exterior.coords)
    a,b=c[1]-c[0],c[2]-c[1]
    long,short=(a,b) if np.hypot(*a)>=np.hypot(*b) else (b,a)
    angle=math.degrees(math.atan2(long[1],long[0]))
    return slot_path(poly.centroid.coords[0],angle,18.8,float(thickness[0]),.35)

def nominal_pdf(pdf_bytes):
    doc=fitz.open(stream=pdf_bytes,filetype='pdf')
    paths=[s for d in doc[0].get_drawings() for s in contours(d)]
    out=fitz.open();page=out.new_page(width=doc[0].rect.width,height=doc[0].rect.height)
    replaced=False
    for path in paths:
        if not replaced and all(abs(a-b)<.005 for a,b in zip(slot_geometry(path)[0],len_slot_fit('3T'))):
            path=nominal_slot(path);replaced=True
        draw_path(page,path)
    assert replaced
    return out.tobytes()

def nominal_extra_page(pdf_bytes):
    doc=fitz.open(stream=pdf_bytes,filetype='pdf')
    out=fitz.open();out.insert_pdf(doc)
    page=out.new_page(width=doc[0].rect.width,height=doc[0].rect.height)
    draw_path(page,slot_path((100,100),0,18.8,3.0,.35))
    return out.tobytes()

def nominal_svg(svg_text):
    root=ET.fromstring(svg_text)
    layer=next(e for e in root.iter() if e.get('id') in ('1_LASER_CUT','LASER_CUT'))
    replaced=False
    for p in layer.iter(SVG_NS):
        if not replaced and all(abs(a-b)<.005 for a,b in zip(slot_geometry(p.get('d'))[0],len_slot_fit('3T'))):
            p.set('d',nominal_slot(p.get('d')));replaced=True
    assert replaced
    return ET.tostring(root,encoding='unicode')

@unittest.skipIf(not (ROOT/'output/a3_release/manifest.json').is_file(),'release ZIPs are not built')
class ReleaseZipAuditPlantedDefects(unittest.TestCase):
    def run_with_member(self,member,data):
        d=scratch_release();self.addCleanup(shutil.rmtree,d,ignore_errors=True)
        with zipfile.ZipFile(d/ZIP) as z:payload={i.filename:z.read(i.filename) for i in z.infolist()}
        payload[member]=data
        rebuilt=(d/ZIP).with_suffix('.rebuilt')
        with zipfile.ZipFile(rebuilt,'w',zipfile.ZIP_DEFLATED) as z:
            for name,member_bytes in payload.items():z.writestr(name,member_bytes)
        rebuilt.replace(d/ZIP)
        result=run_audit(d)
        self.assertNotIn('ModuleNotFoundError',result.stderr)
        return result

    def test_clean_release_copy_passes(self):
        d=scratch_release();self.addCleanup(shutil.rmtree,d,ignore_errors=True)
        result=run_audit(d)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_nominal_slot_on_pdf_page_1_is_rejected(self):
        with zipfile.ZipFile(ROOT/ZIP) as z:pdf=z.read(PDF_MEMBER)
        result=self.run_with_member(PDF_MEMBER,nominal_pdf(pdf))
        self.assertNotEqual(result.returncode,0)
        self.assertIn('nominal',result.stderr)

    def test_nominal_slot_on_pdf_page_2_is_rejected(self):
        with zipfile.ZipFile(ROOT/ZIP) as z:pdf=z.read(PDF_MEMBER)
        result=self.run_with_member(PDF_MEMBER,nominal_extra_page(pdf))
        self.assertNotEqual(result.returncode,0)
        self.assertIn('extra cut PDF page',result.stderr)

    def test_nominal_slot_in_cut_svg_is_rejected(self):
        with zipfile.ZipFile(ROOT/ZIP) as z:svg=z.read(SVG_MEMBER).decode('utf-8')
        result=self.run_with_member(SVG_MEMBER,nominal_svg(svg).encode('utf-8'))
        self.assertNotEqual(result.returncode,0)
        self.assertIn('nominal',result.stderr)

if __name__=='__main__':unittest.main()
