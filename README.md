# sleegs_goods · 아크릴 디오라마와 스탠드 4종

**렌 오리진(Len ORIGIN) · 숲린(Sooplin) · 가천길 · AMD CPU 스탠드**의 개별 제작 파일과 가천길을 제외한 **통합 A3 배치**를 담았습니다.
현재 선택은 **3T / A3 420×297mm / 100% 실척 / 시험편 없음**이며, 5T는 별도 대안입니다(3T와 섞지 않음).

| 세트 | 구성 | 제작 ZIP (3T · 5T) |
|---|---|---|
| Len ORIGIN V16 | 받침 1 + 파츠 6 = 7조각, 홈 8개, A3 1장 | `output/a3_release/07_len_origin_{3T,5T}_A3.zip` |
| Sooplin 디오라마 V2 | 받침 1 + 스탠디 11 = 12조각, 홈 12개(수프린 36.8mm 홈 1개 포함), A3 1장 | `output/a3_release/08_sooplin_{3T,5T}_A3.zip` |
| 가천길 디오라마 V1 | 받침 1 + 스탠디 4 = 5조각, 홈 6개(책 스템 27.8mm 홈 1개 포함), A3 1장 | `output/a3_release/09_gachon_gil_{3T,5T}_A3.zip` |
| [AMD CPU 스탠드 V1](output/a3_release/11_amd_stand/assembly.png) | 받침 + 뒷판 + 칩 5개 + 이름판 = 8조각, 홈 10개, A3 1장 | `output/a3_release/11_amd_stand_{3T,5T}_A3.zip` |
| 통합 배치 | 렌 오리진 + 숲린 + AMD 27조각, 두께별 A3 2장. 첫 장은 기존 그대로, 둘째 장에 AMD 전 부품 추가. 가천길 제외 | `output/a3_release/10_combined_{3T,5T}_A3.zip` |

통합 배치에 포함된 제품은 개별 시트와 중복 출력하지 않습니다. 가천길은 개별 시트로만 출력합니다. 자세한 안내는 [output/a3_release](output/a3_release)에 있습니다.

AMD 조립 크기(가로×깊이×높이)는 3T 254×86×94.38mm, 5T 254×86×96.38mm입니다. 앞에서부터 이름판, 칩 5개(이름 순서대로), 투명 AMD 뒷판을 끼웁니다. [다이 사진 출처 및 이용 조건](assets/amd_stand/SOURCES.md)은 단독·통합 ZIP에도 포함됩니다. `python scripts/build_amd_stand.py`로 `tmp/amd_stand_v1/{3T,5T}/`에 검토용 마스터와 조립도를 만듭니다.
실물 재단·끼움·커프·인쇄 정합은 아직 검증하지 않았습니다.

## 홈 칼 폭 보정 (상시 적용)

모든 받침 홈은 칼 폭(커프)과 끼움 여유를 반영한 크기로 그립니다. 값은 `configs/a3_release.json`의 `len_slot_fit`에만 있고, 소유자의 지시 없이 바꾸지 않습니다.

| 두께 | 커프 | 두께 여유 | 옆 여유 | 그려지는 홈 (18mm 돌기용) |
|---|---|---|---|---|
| 3T | 0.15mm | 0.05mm | 0.2mm | **17.9 × 2.9mm** |
| 5T | 0.2mm | 0.05mm | 0.2mm | **17.8 × 4.85mm** |

공식: 폭 = 판 두께 + 두께 여유 − 커프, 길이 = 돌기 폭 + 옆 여유 − 2×커프. 모서리 반경 0.35mm. 표준 시작값이며 실측 전입니다(Issue #1).
넓은 돌기 홈도 같은 공식입니다(수프린 36mm 돌기 → 3T 35.9mm, 가천길 책 27mm 돌기 → 3T 26.9mm).

보정은 허용 목록 없이 **모든 제품의 마스터를 만들 때** 기본으로 적용됩니다. 제품 빌더가 18.8mm × 판 두께인 홈과 제품이 선언한 넓은 홈을 다시 그려 `02_MASTER.ai`와 `03_CUT_ONLY.pdf`에 넣습니다. A3는 이 칼선을 다시 보정하지 않고 배치만 합니다.
검사는 제품별 마스터(`verify_repository.py`)와 A3 ZIP의 모든 재단 PDF·SVG(`verify_a3_release.py`)에서 보정 전(nominal) 홈이 하나라도 남아 있거나 홈 개수가 맞지 않으면 실패합니다. CI가 모든 브랜치 push와 PR에서 이를 확인합니다.

## 제품 추가 방법

1. 그림 에셋을 `assets/<제품>/`에 넣고, 제품 빌더(`scripts/build_<제품>.py`)와 설정(`configs/<제품>.json`)을 기존 빌더처럼 만듭니다. 인쇄 이미지는 그대로 쓰고, 칼선은 알파 외곽 + 제품 설정의 `clear_border_mm`(현재 1.0mm) 투명 테두리(`laser_paths.cut_path`), 빨강 0.001mm로 그립니다. 받침 홈은 **원래 치수(18.8mm × 판 두께, 18mm 돌기용)**로 모델링하고, 마스터의 칼선을 내보낼 때 `slot_fit.mounting_slot_cuts(받침, 홈, 두께, __file__)`이 반환한 경로를 사용합니다.
2. 빌더 출력(`output/<제품>_vN/{3T,5T}/02_MASTER.ai`, `03_CUT_ONLY.pdf`, `3T/preview/assembly.png`)을 검토한 뒤 `masters/<제품>_vN/`로 옮기고, 각 파일의 sha256을 `configs/a3_release.json`의 `sources`에 등록합니다.
3. `configs/a3_release.json`에 `<제품>_revision` 블록을 추가합니다. 필수 키: `family`(예: `11_new`), `slug`, `product`, `source_dir`, `preview`, `pieces`, `closed_paths`, `slots`, `base_mm`, `clear_border_mm`, `builder`, `config`. 18mm가 아닌 돌기가 있으면 **2단계 빌드 전에** 블록에 `{"source_slot_mm": 원래 홈 길이, "tab_width_mm": 돌기 폭}` 항목을 추가합니다(예: Sooplin `wide_slot`).
   **공통 칼 폭 보정 설정은 건드리지 않습니다.** 표준 홈은 블록을 등록하기 전에도 제품 빌더가 기본으로 보정합니다(`tests/test_len_slot_fit.py`). 블록을 등록하면 A3 빌드·검사·패키지가 그 제품을 포함합니다.
4. `current_groups`에 `11_new/3T`, `11_new/5T` 조각 수를 넣습니다. 배치는 `configs/a3_placements.json`에 검토한 좌표가 있으면 그대로 재현하고, 없으면 15° 윤곽 배치로 새로 찾습니다. 새 배치를 검토한 뒤 좌표를 등록하세요. 통합 배치에 넣으려면 `combined_revision.families`와 조각 수·장수를 갱신합니다.
5. **새 에셋과 새 스크립트를 등록합니다.** `configs/repository_inventory.json`의 `preserved_source_assets`에 `assets/<제품>/` 아래 파일별 sha256을 추가하고(계산: `python -c "import sys; sys.path.insert(0,'scripts'); from artifact_hash import artifact_sha256; from pathlib import Path; print(artifact_sha256(Path('assets/<제품>/파일.png')))"`), 새 빌더 스크립트 이름을 `active_source_scripts`에 추가합니다. 등록하지 않으면 `verify_repository.py`가 실패합니다.
6. 아래 검사를 모두 통과한 뒤 커밋합니다. 제품을 추가할 때는 2~4단계(빌드와 배치 좌표 등록)를 먼저 마칩니다. 새 제품의 좌표가 `a3_placements.json`에 등록되기 전, ZIP이 패키징되기 전에는 검사가 실패하는 것이 정상입니다(배치 인벤토리·ZIP이 불완전함).

## 재생성과 검사

Python 3.11 이상, `pip install -r requirements.txt`, 그리고 VectorCraft CLI(`PATH` 또는 `VECTORCRAFT_CLI`)가 필요합니다.

```sh
python scripts/build_a3_release.py        # --only 07_len_origin 등 부분 생성 가능
python scripts/package_a3_release.py      # 유닛테스트의 ZIP 검사가 패키징된 ZIP을 봅니다
python -m unittest discover -s tests
python scripts/verify_release.py           # 칼선 전수·A3·저장소 검사와 PDF 렌더
python scripts/verify_a3_release.py --zips-only   # CI와 같은 ZIP 칼선·nominal 홈 검사
python scripts/verify_repository.py
```

- `masters/`: 네 제품의 최종 빌드(3T·5T 각각 `02_MASTER.ai`·`03_CUT_ONLY.pdf`, 3T 조립 시안). `configs/a3_release.json`의 sha256과 바이트가 같아야 빌드됩니다.
- `output/a3_release/`: 커밋하는 것은 안내 문서·`manifest.json`·`A3_VALIDATION.json`·조립 시안·ZIP뿐입니다. 시트 폴더(인쇄 PDF, 레이어 마스터, `.vectorcraft`)는 빌드하면 로컬에 생기고 커밋하지 않습니다.
- 기존 디오라마 빌더는 `output/<제품>_vN/`, AMD 빌더는 `tmp/amd_stand_v1/`에 씁니다. 새 마스터로 쓰려면 검토 후 `masters/`로 옮기고 다시 고정합니다.

[칼선 생성·검사 기준](docs/laser-cut-quality.md) · 에이전트 규칙: [AGENTS.md](AGENTS.md)

기존 디오라마 세 제품은 [dpbr_goods](https://github.com/ark1st/dpbr_goods)의 after_days/sleeg 작업에서 옮겼고 AMD 스탠드는 이 저장소에서 추가했습니다.
캐릭터·그림 권리는 원저작자에게 있습니다. 별도의 공개 라이선스를 부여하지 않았습니다.
