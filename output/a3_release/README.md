# A3 제작 파일 · 현재 3T

**A3 가로 420×297mm, 실제 크기 100%, 자동 맞춤 해제. 시험편 없음.** 5T는 대안이며 3T와 한 폴더·한 시트에 섞지 않습니다.

| 세트 | ZIP | 구성 |
|---|---|---|
| [Len Diorama ORIGIN V16](07_len_origin) | [3T](07_len_origin_3T_A3.zip) · [5T](07_len_origin_5T_A3.zip) | 7조각 / A3 1장 |
| [Sooplin Diorama V2](08_sooplin) | [3T](08_sooplin_3T_A3.zip) · [5T](08_sooplin_5T_A3.zip) | 12조각 / A3 1장 |
| [Gachon-gil Diorama V1](09_gachon_gil) | [3T](09_gachon_gil_3T_A3.zip) · [5T](09_gachon_gil_5T_A3.zip) | 5조각 / A3 1장 |
| [AMD CPU Architecture Timeline Stand V1](11_amd_stand) | [3T](11_amd_stand_3T_A3.zip) · [5T](11_amd_stand_5T_A3.zip) | 8조각 / A3 1장 |
| [통합 배치](10_combined) | [3T](10_combined_3T_A3.zip) · [5T](10_combined_5T_A3.zip) | 27조각 / A3 2장 |

제품별 시트를 따로 출력하거나, 세 제품을 통합 배치로 한 번에 출력합니다(둘 중 하나).

## ZIP 구성

- `01_PRINT_300ppi.png`: 인쇄(파란 기준선은 자르지 않음).
- `03_CUT_ONLY.pdf` / `.svg`: 재단. 빨강 #FF0000, 선 두께 **0.001mm**, 안쪽 홈·구멍 먼저.
- `04_WHITE_INK_MASK_300ppi.png`: 제공된 백색판만 유지. 별도 백색이 없는 그림은 RIP에서 설정합니다.
- `preview.png`, `cut_detail.png`: 검토용. 재단 파일로 사용하지 않습니다.
- `validation.json`: 조각별 회전·위치·칼선 기록.

인쇄 PDF, 레이어 마스터(`02_MASTER.pdf/.ai/.vectorcraft`)는 `python scripts/build_a3_release.py`로 시트 폴더에 다시 만듭니다.

## 홈 칼 폭 보정(상시 적용)

3T 표준 홈 17.9×2.9mm(커프 0.15mm) · 5T 표준 홈 17.8×4.85mm(커프 0.2mm). 받침 홈은 원래 18.8mm×판 두께(넓은 돌기 홈은 각 제품이 선언한 길이)로 그려지던 것을 칼 폭·끼움 여유만큼 줄여 그립니다. 값은 표준 시작값이며 실측 전입니다.

실물 재단·끼움·인쇄 정합은 아직 검증하지 않았습니다. [A3 검사](A3_VALIDATION.json)
