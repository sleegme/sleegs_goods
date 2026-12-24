# Rules for every agent working in this repository

Products: Len Origin (07_len_origin), Sooplin (08_sooplin), Gachon-gil (09_gachon_gil),
AMD CPU Timeline (11_amd_stand). Combined A3 (10_combined) includes Len Origin +
Sooplin + AMD only. Keep all eight AMD parts on sheet 2 per thickness. Owner: sleegme.

## Kerf compensation is always on
- Product builders start with nominal mounting slots (18.8 x T, plus any declared
  wide/stem slot), then use `slot_fit.mounting_slot_cuts()` when writing the cut layer.
- Both master cut files carry compensated slots, and A3 places these cuts as-is: 3T 17.9 x 2.9 mm
  (kerf 0.15), 5T 17.8 x 4.85 mm (kerf 0.2), from 18 mm tabs, thickness clearance
  0.05, side clearance 0.2, corner radius 0.35.
- The numbers live only in `configs/a3_release.json` `len_slot_fit`. Change them only
  on the owner's explicit instruction, never to make a check pass.
- The shared builder helper compensates standard slots without an allow-list or revision
  entry. Non-standard slots use `source_slot_mm` and `tab_width_mm` in the builder's
  `*_revision` block.
- Verification scans both cut master files per product and thickness and every cut file
  in every release ZIP. Any nominal slot or slot-count mismatch fails.

## Builder conventions
- Print rasters are used as-is: no redraw, no rescale, no regenerated art.
- Cut line = alpha contour plus the product config's `clear_border_mm` (1.0 mm for the
  four current products) via `laser_paths.cut_path()`.
- Cut layer is red #FF0000 with a 0.001 mm stroke; inner holes and slots come first.
- 3T and 5T are never mixed in one folder, group or sheet. A3 scale 1, 3 mm gap, 8 mm margin.
- A multi-page group is front-loaded: the first sheet takes as much material as
  contour nesting allows and later sheets hold only the remainder (`nest_pages`).
- A one-sheet claim for a group is proven by area: the material area lower bound in
  `verify_a3_release.py` counts each piece's outline grown by half the gap against the
  usable area grown by the same half gap.
- Product masters under `masters/` are sha256-pinned in `configs/a3_release.json`.
  A changed master must be rebuilt by its builder, reviewed, and re-pinned.
- Print-shop delivery is built only by `scripts/print_delivery.py --revision R01`
  from the release ZIPs. It stages per-sheet `delivery/`, `review/`, `audit/`
  packages under `output/print_delivery/`, reopens every finished file, and writes
  the final folder and ZIP only after `verify_print_clearance.py` and per-piece
  master registration pass. There is no bypass. `verify_release.py` and
  `verify_a3_release.py --zips-only` verify every delivery package; archived V1
  A3 ZIPs are not clearance-checked.
- Register new assets and scripts in `configs/repository_inventory.json`
  (preserved_source_assets sha256, active_source_scripts); `verify_repository.py`
  fails on unregistered files.

## Before committing
Run the gate and commit only when every step exits 0:
```sh
python scripts/build_a3_release.py && python scripts/package_a3_release.py
python -m unittest discover -s tests
python scripts/verify_release.py          # needs VectorCraft CLI
python scripts/verify_a3_release.py --zips-only && python scripts/verify_repository.py
```
CI runs the tests and the last line on every push (any branch) and pull request.
Do not commit `tmp/` or the extracted sheet folders; release ZIPs are the deliverable.

After V2 parts are regenerated, build and inspect the print-shop packages with:
```sh
python scripts/print_delivery.py --revision R01
python scripts/verify_print_clearance.py output/print_delivery/10_combined_3T_S01_R01.zip
```
`print_delivery.py` refuses a failing sheet and leaves no final output; the
checker also runs on a release ZIP or an extracted delivery folder.
