# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "opencv-python-headless", "shapely>=2.1", "PyMuPDF", "Pillow", "pypdf", "svgpathtools", "scipy"]
# ///
# How to run: python scripts/build_amd_stand.py
"""Build clear AMD plates and a shallow front projection for review."""
from io import BytesIO
import json
from pathlib import Path
from typing import Final

from build_a3_release import MM, ROOT, draw_path
import numpy as np
import pymupdf as fitz
from PIL import Image
from shapely import affinity
from shapely.geometry import box

from build_sooplin_diorama import rounded, silhouette, tab_shape
from laser_paths import cut_path
from pdf_layers import mark_pdf_layers
from slot_fit import mounting_slot_cuts

CFG: Final = json.loads((ROOT / "configs/amd_stand.json").read_text())
RIM: Final = CFG["clear_border_mm"]
WIDTH, DEPTH = CFG["base_mm"]
LEFT: Final = CFG["base_left_scene_mm"]


def die_print(photo: Image.Image) -> Image.Image:
    """Fit the complete micrograph above the name strip without stretching it."""
    ppi = 300 / 25.4
    side = round(CFG["carrier_mm"] * ppi)
    width, height = CFG["die_limit_mm"]
    ratio = min(width / photo.width, height / photo.height) * ppi
    die = photo.resize((round(photo.width * ratio), round(photo.height * ratio)),
                       Image.Resampling.LANCZOS)
    carrier = Image.new("RGBA", (side, side))
    carrier.paste(die, ((side - die.width) // 2, round(2 * ppi) +
                       (round(height * ppi) - die.height) // 2))
    return carrier


def clear_print(image: Image.Image) -> Image.Image:
    """Remove the black matte, keeping only the original logo and trace ink."""
    pixels = np.array(image)
    red = pixels[:, :, 0].astype(float)
    alpha = np.clip((red - 40) / 180, 0, 1)
    pixels[:, :, 3] = np.rint(pixels[:, :, 3] * alpha)
    pixels[:, :, :3] = np.clip(pixels[:, :, :3] * (245 / np.maximum(red, 1))[:, :, None], 0, 255)
    return Image.fromarray(pixels)


def raster_rect(x: float, y: float, size: tuple[float, float]) -> fitz.Rect:
    w, h = size
    return fitz.Rect(x * MM, y * MM, (x + w) * MM, (y + h) * MM)


def build(name: str, thickness: float, folder: Path) -> None:
    """Share scene coordinates between tabs, slot cuts and assembly artwork."""
    folder.mkdir(parents=True, exist_ok=True)
    master, cuts, view = fitz.open(), fitz.open(), fitz.open()
    w, h = CFG["board_mm"]
    page = master.new_page(width=w * MM, height=h * MM)
    laser = cuts.new_page(width=w * MM, height=h * MM)
    preview = view.new_page(width=(WIDTH + 20) * MM, height=135 * MM)
    preview.draw_rect(preview.rect, fill=(.85, .87, .89), color=None)
    layers = {key: master.add_ocg(key) for key in
              ("3_ARTWORK", "2_CORNER_REFERENCE", "1_LASER_CUT")}
    streams = {layer: [] for layer in layers.values()}
    outlines, slots, standing = [], [], []
    height = 0
    base = CFG["base"]
    bx, by = base["board_xy_mm"]
    length = CFG["slot_length_mm"]
    for spec in CFG["pieces"]:
        for x in spec["tabs_scene_x_mm"]:
            slots.append(rounded(bx + x - LEFT - length / 2,
                                 by + DEPTH - spec["row_mm"] - thickness / 2,
                                 length, thickness, CFG["slot_corner_radius_mm"]))
    assert all(a.distance(b) >= 3 for i, a in enumerate(slots) for b in slots[:i])

    # Draw the base first in the preview, then the plates from back to front.
    for spec in [base, *sorted(CFG["pieces"], key=lambda p: -p["row_mm"])]:
        with Image.open(ROOT / CFG["source_pack"] / spec["file"]) as source:
            assert list(source.size) == spec["source_px"]
            image = source.convert("RGBA")
        if "die_crop" in spec:
            image = die_print(image.crop(spec["die_crop"]))
            scale = CFG["carrier_mm"] / image.width
        else:
            scale = spec["mm_per_px"]
        if spec.get("crop_to_alpha"):
            ys, xs = np.nonzero(np.asarray(image)[:, :, 3] > 8)
            image = image.crop((xs.min(), ys.min(), xs.max()+1, ys.max()+1))
        iw, ih = image.width * scale, image.height * scale
        x, y = spec["board_xy_mm"]
        if spec is base:
            assert (iw + 2*RIM, ih + 2*RIM) == (WIDTH, DEPTH)
            ink = box(0, 0, iw, ih)
            shape = ink.buffer(RIM)
            clear = CFG["base_slot_ink_clearance_mm"]
            for slot in slots:
                l, t, r, b = slot.bounds
                image.paste((0, 0, 0, 0), (
                    round((l-clear-x-RIM)/scale), round((t-clear-y-RIM)/scale),
                    round((r+clear-x-RIM)/scale), round((b+clear-y-RIM)/scale)))
            target = raster_rect(10+RIM, 100+RIM*.24, (iw, ih*.24))
            preview.draw_rect(raster_rect(10, 100, (WIDTH, DEPTH*.24+thickness)),
                              color=(.54, .58, .61), fill=(.72, .76, .79))
        else:
            ink = silhouette(image, scale, CFG["contour_sigma_px"]) if spec.get(
                "crop_to_alpha") else box(0, 0, iw, ih)
            # The stepped perimeter belongs to the acrylic, not the isolated ink.
            if spec.get("remove_black"):
                image = clear_print(image)
            shape = ink.buffer(RIM, quad_segs=28).simplify(.008)
            shoulder = shape.bounds[3]
            height = max(height, shoulder - shape.bounds[1])
            left = spec["center_scene_x_mm"] - iw/2
            row = spec["row_mm"]
            for other_row, other_shape in standing:
                if row == other_row:
                    assert affinity.translate(shape, left).distance(other_shape) >= CFG["same_row_clearance_mm"]
                else:
                    assert abs(row-other_row) >= thickness + CFG["depth_air_mm"]
            standing.append((row, affinity.translate(shape, left)))
            for cx in spec["tabs_scene_x_mm"]:
                shape = shape.union(tab_shape(cx-left, shoulder,
                                    thickness-CFG["tab_bottom_clearance_mm"], CFG["tab_width_mm"]))
            px, py = 10+left-LEFT, 100+(DEPTH-row)*.24-shoulder
            target = raster_rect(px, py, (iw, ih))
            draw_path(preview, cut_path(affinity.translate(shape, px, py)),
                      color=(.96, .98, 1), width=.28)
        assert shape.geom_type == "Polygon" and shape.contains(ink)
        assert shape.boundary.distance(ink) >= RIM-.025
        dx, dy = x-shape.bounds[0], y-shape.bounds[1]
        outlines.append(affinity.translate(shape, dx, dy))
        buf = BytesIO()
        image.save(buf, "PNG")
        page.insert_image(raster_rect(dx, dy, (iw, ih)), stream=buf.getvalue())
        streams[layers["3_ARTWORK"]].append(master.xref_stream(page.get_contents()[-1]))
        preview.insert_image(target, stream=buf.getvalue(), keep_proportion=False)

    assert all(box(8, 8, w-8, h-8).contains(p) for p in outlines)
    assert all(a.distance(b) >= 3 for i, a in enumerate(outlines) for b in outlines[:i])
    assert all(outlines[0].contains(s) and outlines[0].boundary.distance(s) >= 6 for s in slots)
    page.draw_rect(raster_rect(4, 4, (w-8, h-8)), color=(0, 0, 1), width=.3*MM)
    streams[layers["2_CORNER_REFERENCE"]].append(master.xref_stream(page.get_contents()[-1]))
    paths = [d for d, _ in mounting_slot_cuts(outlines[0], slots, name, __file__)]
    for d in paths + [cut_path(p) for p in outlines]:
        draw_path(page, d)
        draw_path(laser, d)
        streams[layers["1_LASER_CUT"]].append(master.xref_stream(page.get_contents()[-1]))
    mark_pdf_layers(page, streams)
    master.save(folder / "02_MASTER.ai", garbage=4, deflate=True)
    cuts.save(folder / "03_CUT_ONLY.pdf", garbage=4, deflate=True)
    (folder / "preview").mkdir(exist_ok=True)
    preview.get_pixmap(dpi=160).save(folder / "preview/assembly.png")
    print(name, "XYZ mm:", WIDTH, DEPTH, height + thickness)


if __name__ == "__main__":
    for preset in CFG["presets"]:
        assert preset["part_thickness_mm"] == preset["base_thickness_mm"] == preset["slot_width_mm"]
        build(preset["name"], preset["base_thickness_mm"],
              ROOT / "tmp" / CFG["output_dir"] / preset["name"])
