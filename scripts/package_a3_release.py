"""Package only registered A3 plates and write the release indexes."""
from pathlib import Path
import json,zipfile,shutil
from source_pins import source_path
from slot_fit import len_slot_fit,product_revisions
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'output';BASE=OUT/'a3_release'
ZIP_MEMBERS=['01_PRINT_300ppi.png','03_CUT_ONLY.pdf','03_CUT_ONLY.svg','04_WHITE_INK_MASK_300ppi.png','preview.png','cut_detail.png','README.md','validation.json']
MAX_FILE_BYTES=95_000_000

def write(p,text):
    p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding='utf-8',newline='\n')

def zip_name(group):
    return group.replace('/','_')+'_A3.zip'

def slot_line(cfg):
    fit=cfg['len_slot_fit']
    return ' · '.join(f'{t} 표준 홈 {len_slot_fit(t)[0]:g}×{len_slot_fit(t)[1]:g}mm(커프 {fit["thickness"][t]["kerf_mm"]}mm)' for t in fit['thickness'])

def main():
    cfg=json.loads((ROOT/'configs/a3_release.json').read_text(encoding='utf-8'))
    m=json.loads((BASE/'manifest.json').read_text(encoding='utf-8'))
    assert set(m['groups'])==set(cfg['current_groups'])
    m.update(revision=cfg['revision'],selected_thickness=cfg['selected_thickness'],test_pieces_included=False)
    write(BASE/'manifest.json',json.dumps(m,ensure_ascii=False,indent=2)+'\n')
    revs=product_revisions()
    credits={family:'\n'+(ROOT/rev['credits']).read_text(encoding='utf-8')
             for family,rev in revs.items() if 'credits' in rev}
    crev=cfg['combined_revision'];sheets={t:len(m['groups'][f'10_combined/{t}']) for t in cfg['thicknesses']};bound=crev['area_lower_bound_sheets']
    rows=[]
    for family,rev in revs.items():
        shutil.copy2(source_path(rev['preview']),BASE/family/'assembly.png')
        extras=[f'{v["source_slot_mm"]}mm 홈 1개({k})' for k,v in rev.items() if isinstance(v,dict) and {'source_slot_mm','tab_width_mm'}<=v.keys()]
        base='×'.join(f'{x:g}' for x in rev['base_mm'])
        text=(f'# {rev["product"]} · {rev["pieces"]}조각 / A3 1장\n\n'
              f'[3T ZIP](../{zip_name(family+"/3T")}) · [5T 대안 ZIP](../{zip_name(family+"/5T")})\n\n'
              f'받침 {base}mm, 스탠디 {rev["pieces"]-1}개, 홈 {rev["slots"]}개'+(f'(그중 {", ".join(extras)})' if extras else '')+
              f', 투명 테두리 {rev["clear_border_mm"]:.1f}mm. 그림·돌기·홈 위치는 원본 크기 그대로이며 시험편은 없습니다.\n'
              f'모든 홈은 칼 폭 보정이 적용된 크기로 그려집니다: {slot_line(cfg)}.\n\n'
              f'원본 마스터: `{rev["source_dir"]}` · 빌더: `{rev["builder"]}` · 설정: `{rev["config"]}`\n\n![조립 참고](assembly.png)\n')
        write(BASE/family/'README.md',text+'\n실물 검증 전입니다. [전체 출력 안내](../README.md)\n'+credits.get(family,''))
        rows.append(f'| [{rev["product"]}]({family}) | [3T]({zip_name(family+"/3T")}) · [5T]({zip_name(family+"/5T")}) | {rev["pieces"]}조각 / A3 1장 |')
    names=' · '.join(revs[f]['product'] for f in crev['families'])
    write(BASE/'10_combined'/'README.md',
        f'# 통합 A3 · {cfg["current_groups"]["10_combined/3T"]}조각 / {sheets["3T"]}장(3T)\n\n'
        f'[3T ZIP](../{zip_name("10_combined/3T")}) · [5T 대안 ZIP](../{zip_name("10_combined/5T")})\n\n'
        f'{names}의 모든 조각을 두께별로 한 번씩 섞어 배치했습니다. 배율 1, 조각 간격 3mm, 가장자리 8mm, 인쇄·백색·칼선은 같은 강체 변환입니다. '
        f'간격과 여백을 반영한 재료 면적의 하한이 3T {bound["3T"]}장 · 5T {bound["5T"]}장이고 실제 배치가 그 장수에 들어가므로 최소 장수입니다(`A3_VALIDATION.json`). '
        f'첫 장에 최대한 채우고 다음 장에는 나머지만 둡니다.\n'
        f'제품별 시트의 치수·홈·돌기는 그대로이며, 홈은 제품별 시트와 같은 칼 폭 보정 크기입니다.\n\n실물 검증 전입니다. [전체 출력 안내](../README.md)\n'
        + ''.join(credits.get(f,'') for f in crev['families']))
    rows.append(f'| [통합 배치](10_combined) | [3T]({zip_name("10_combined/3T")}) · [5T]({zip_name("10_combined/5T")}) | '
                f'{cfg["current_groups"]["10_combined/3T"]}조각 / A3 {sheets["3T"]}장 |')
    write(BASE/'README.md',f'''# A3 제작 파일 · 현재 {cfg["selected_thickness"]}

**A3 가로 420×297mm, 실제 크기 100%, 자동 맞춤 해제. 시험편 없음.** 5T는 대안이며 3T와 한 폴더·한 시트에 섞지 않습니다.

| 세트 | ZIP | 구성 |
|---|---|---|
{chr(10).join(rows)}

제품별 시트를 따로 출력하거나, 세 제품을 통합 배치로 한 번에 출력합니다(둘 중 하나).

## ZIP 구성

- `01_PRINT_300ppi.png`: 인쇄(파란 기준선은 자르지 않음).
- `03_CUT_ONLY.pdf` / `.svg`: 재단. 빨강 #FF0000, 선 두께 **0.001mm**, 안쪽 홈·구멍 먼저.
- `04_WHITE_INK_MASK_300ppi.png`: 제공된 백색판만 유지. 별도 백색이 없는 그림은 RIP에서 설정합니다.
- `preview.png`, `cut_detail.png`: 검토용. 재단 파일로 사용하지 않습니다.
- `validation.json`: 조각별 회전·위치·칼선 기록.

인쇄 PDF, 레이어 마스터(`02_MASTER.pdf/.ai/.vectorcraft`)는 `python scripts/build_a3_release.py`로 시트 폴더에 다시 만듭니다.

## 홈 칼 폭 보정(상시 적용)

{slot_line(cfg)}. 받침 홈은 원래 18.8mm×판 두께(넓은 돌기 홈은 각 제품이 선언한 길이)로 그려지던 것을 칼 폭·끼움 여유만큼 줄여 그립니다. 값은 표준 시작값이며 실측 전입니다.

실물 재단·끼움·인쇄 정합은 아직 검증하지 않았습니다. [A3 검사](A3_VALIDATION.json)
''')
    for group,pages in m['groups'].items():
        archive=BASE/zip_name(group)
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
            for p in [BASE/'README.md',BASE/group.split('/')[0]/'README.md']:
                z.write(p,p.relative_to(OUT).as_posix())
            for page in pages:
                for name in sorted(ZIP_MEMBERS):
                    p=OUT/page['folder']/name;z.write(p,p.relative_to(OUT).as_posix())
        assert archive.stat().st_size<MAX_FILE_BYTES,archive
    write(OUT/'README.md',f'''# 현재 제작 파일

**선택 재료 {cfg["selected_thickness"]} · A3 420×297mm · 실제 크기 100%. 시험편 없음.**

[전체 안내·ZIP·두께별 대안](a3_release) · [칼선 전수 검사](LASER_PATH_AUDIT.json) · [전체 제작 검사](RELEASE_VALIDATION.json) · [저장소 검사](REPOSITORY_AUDIT.json)

실물 재단·끼움·인쇄 정합은 미검증입니다. 5T는 대안이며 3T와 함께 출력하지 않습니다.
''')
    print('Packaged registered A3 pages only; current index replaced',flush=True)

if __name__=='__main__':main()
