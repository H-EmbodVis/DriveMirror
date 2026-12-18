"""Drawing of the first-frame BEV: entities at t=0 plus every participant's 0-8 s trajectory.

Port of the original first-frame overview drawing (grid, halo trajectories, one dot per second,
arrowheads every 2 s and at segment ends, time labels, t=0 footprint outlines, signal labels,
header and legend). Geometry, colours, sizes and layout are unchanged; the header, legend and
"appears" labels are English (the judged images of the reported runs carried the same text in Chinese).
"""

from __future__ import annotations

import colorsys
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .entities import outline
from .scene import blender_binary

HALO = (255, 255, 255)
SIGNAL_COLOUR = (185, 70, 20)
EGO_COLOUR = (220, 35, 45)
HEADER_PX = 110
FONT_NAME = "Noto Sans CJK Regular.woff2"  # bundled with Blender; used for the reported images


def label_font(size: int, blender: str | None = None):
    """Blender's bundled Noto Sans (Pillow reads WOFF2), else Pillow's default font."""
    binary = Path(blender_binary(blender))
    try:
        binary = binary.resolve()
    except OSError:
        pass
    for root in (binary.parent, *binary.parents[:3]):
        found = sorted(root.glob(f"*/datafiles/fonts/{FONT_NAME}"))
        if found:
            try:
                return ImageFont.truetype(str(found[0]), size)
            except OSError:
                break
    return ImageFont.load_default(size)


def arrowhead(draw, tip, direction, colour, size):
    direction = np.asarray(direction, dtype=float)
    norm = np.linalg.norm(direction)
    if norm < 1e-9:
        return
    d = direction / norm
    n = np.array([-d[1], d[0]])
    tip = np.asarray(tip, dtype=float)
    base = tip - d * size
    draw.polygon([tuple(tip), tuple(base + n * size * 0.55), tuple(base - n * size * 0.55)], fill=colour,
                 outline=(255, 255, 255))


class Labels:
    """Labels placed beside their anchors without overlapping each other (else listed as skipped)."""

    def __init__(self, size, blocked=()):
        self.width, self.height = size
        self.placed, self.items, self.skipped = list(blocked), [], []

    def add(self, anchor, text, colour, font, radius=7):
        u, v = anchor
        w, h = font.getlength(text), font.size + 2
        for r in (radius, radius * 2.2):
            for x, y in ((u + r, v - h / 2), (u - r - w, v - h / 2), (u - w / 2, v - r - h), (u - w / 2, v + r),
                         (u + r * 0.7, v - r * 0.7 - h), (u - r * 0.7 - w, v - r * 0.7 - h),
                         (u + r * 0.7, v + r * 0.7), (u - r * 0.7 - w, v + r * 0.7)):
                box = (x - 2, y - 1, x + w + 2, y + h + 1)
                if (box[0] >= 0 and box[1] >= 0 and box[2] <= self.width and box[3] <= self.height
                        and not any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3]
                                    for b in self.placed)):
                    self.placed.append(box)
                    self.items.append(((x, y), text, colour, font))
                    return True
        self.skipped.append(text)
        return False

    def draw(self, draw):
        for xy, text, colour, font in self.items:
            draw.text(xy, text, font=font, fill=colour, stroke_width=3, stroke_fill=HALO)


def draw_grid(draw, mapper, size, font, step=10):
    width, height = size
    x_lo, x_hi = mapper.x0, mapper.x0 + mapper.width_m
    y_lo, y_hi = mapper.y1 - mapper.height_m, mapper.y1
    for value in range(int(math.floor(x_lo / step) * step), int(x_hi) + 1, step):
        u = mapper([[value, 0]])[0, 0]
        draw.line([(u, 0), (u, height)], fill=(255, 255, 255) if value == 0 else (200, 200, 200), width=1)
        if value % (2 * step) == 0:
            draw.text((u + 3, height - 20), f"{value} m", font=font, fill=(40, 40, 40), stroke_width=2,
                      stroke_fill=HALO)
    for value in range(int(math.floor(y_lo / step) * step), int(y_hi) + 1, step):
        v = mapper([[0, value]])[0, 1]
        draw.line([(0, v), (width, v)], fill=(255, 255, 255) if value == 0 else (200, 200, 200), width=1)
        if value % (2 * step) == 0:
            draw.text((4, v + 2), f"{value} m", font=font, fill=(40, 40, 40), stroke_width=2, stroke_fill=HALO)


def blend_grid(image, mapper, font):
    layer = image.copy()
    draw_grid(ImageDraw.Draw(layer), mapper, image.size, font)
    return Image.blend(image, layer, 0.45)


def valid_segments(track):
    """Consecutive valid sample runs, keeping gaps rather than bridging them."""
    valid = np.isfinite(track).all(axis=1)
    edges = np.flatnonzero(np.diff(np.r_[False, valid, False]))
    return [np.arange(a, b) for a, b in zip(edges[::2], edges[1::2])]


def colour_of(actor):
    if actor["id"] == "E" or actor["group"] == "ego":
        return EGO_COLOUR
    number = int(actor["id"][1:])
    base = {"vehicle": .56, "two_wheeler": .79, "pedestrian": .29}[actor["group"]]
    hue = (base + (number % 7 - 3) * .024) % 1
    return tuple(round(c * 255) for c in colorsys.hsv_to_rgb(hue, .82, .72 + .08 * (number % 3)))


def draw_overview(raw, actors, signals, mapper, path, *, case_id, fps, frames, blender=None):
    """Annotate the raw t=0 render `raw` and save the map to `path`; returns the drawing record."""
    with Image.open(raw) as source:
        image = source.convert("RGB")
    font, small = label_font(24, blender), label_font(19, blender)
    image = blend_grid(image, mapper, small)
    draw = ImageDraw.Draw(image)
    labels = Labels(image.size)
    trajectory_records = []
    for actor in sorted(actors, key=lambda a: a["id"] == "E"):
        colour = colour_of(actor)
        track = actor["track"]
        pixels = mapper(track)
        segments = valid_segments(track)
        if actor["draw_trajectory"]:
            for segment in segments:
                points = [tuple(p) for p in pixels[segment]]
                if len(points) > 1:
                    draw.line(points, fill="white", width=9, joint="curve")
                    draw.line(points, fill=colour, width=5, joint="curve")
                marks = {int(segment[0]), int(segment[-1])}
                marks.update(f for f in range(0, frames, max(1, round(fps))) if segment[0] <= f <= segment[-1])
                for f in sorted(marks):
                    u, v = pixels[f]
                    draw.ellipse((u - 5, v - 5, u + 5, v + 5), fill="white", outline=colour, width=3)
                    if f > segment[0] and (f == segment[-1] or abs(f / fps / 2 - round(f / fps / 2)) < 1e-5):
                        before = max(int(segment[0]), f - max(1, round(fps / 3)))
                        if np.linalg.norm(pixels[f] - pixels[before]) > 3:
                            arrowhead(draw, pixels[f], pixels[f] - pixels[before], colour, 17)
                    if f in {segment[0], segment[-1]}:
                        text = f"{actor['id']} · {f / fps:.2f}s"
                    elif abs(f / fps / 2 - round(f / fps / 2)) < 1e-5:
                        text = f"{f / fps:g}s"
                    else:
                        continue
                    labels.add(tuple(pixels[f]), text, colour, small, radius=7)
            trajectory_records.append({"id": actor["id"], "actor_id": actor["actor_id"], "colour_rgb": list(colour),
                                       "segments": [[int(s[0]), int(s[-1])] for s in segments]})
        box = actor["boxes"][0]
        if box is not None:
            polygon = mapper(outline(box))
            draw.line([tuple(p) for p in np.vstack([polygon, polygon[:1]])], fill=colour, width=2)
            if not actor["draw_trajectory"]:
                labels.add(tuple(mapper(box.centre[None])[0]), actor["id"], colour, small)
        elif not actor["draw_trajectory"]:
            first = actor["first_frame"]
            position = mapper(actor["boxes"][first].centre[None])[0]
            u, v = position
            draw.ellipse((u - 5, v - 5, u + 5, v + 5), outline=colour, width=2)
            labels.add(tuple(position), f"{actor['id']} · appears {first / fps:.2f}s", colour, small)
    for head in signals:
        position = mapper(np.asarray(head["position_m"])[None])[0]
        labels.add(tuple(position), head["id"], SIGNAL_COLOUR, small)
    labels.draw(ImageDraw.Draw(image))
    duration = (frames - 1) / fps
    width, height = image.size
    columns = max(1, width // 320)
    legend_rows = math.ceil(len(trajectory_records) / columns)
    footer = 104 + legend_rows * 34
    canvas = Image.new("RGB", (width, height + HEADER_PX + footer), "#fbfcfe")
    canvas.paste(image, (0, HEADER_PX))
    d = ImageDraw.Draw(canvas)
    d.text((24, 14), f"{case_id} · first-frame BEV + 0-8 s trajectories", font=label_font(34, blender), fill="#172438")
    d.text((24, 64), f"Entities at t=0; trajectories 0-{duration:.3f} s; up = first-frame ego heading; "
                     "full in-clip activity extent", font=font, fill="#40526b")
    y = height + 128
    d.text((24, y), "E ego  V motor vehicle  B two-wheeler/cyclist  P pedestrian · dots every 1 s, "
                    "arrows show the direction of motion", font=font, fill="#24354b")
    d.text((24, y + 36), "Later positions are trajectories only; lines break where the object is missing. "
                         "Crossing trajectories do not imply a same-time collision.", font=small, fill="#526076")
    for index, item in enumerate(trajectory_records):
        x = 24 + index % columns * (width // columns)
        yy = y + 76 + index // columns * 34
        d.line([(x, yy + 12), (x + 32, yy + 12)], fill=tuple(item["colour_rgb"]), width=5)
        start, end = item["segments"][0][0] / fps, item["segments"][-1][-1] / fps
        d.text((x + 42, yy), f"{item['id']}  {start:.2f}-{end:.2f}s", font=small, fill="#24354b")
    canvas.save(path, optimize=True)
    return {"trajectory_ids": [r["id"] for r in trajectory_records], "trajectories": trajectory_records,
            "labels_skipped": labels.skipped, "canvas_size": list(canvas.size),
            "entity_region_px": [0, HEADER_PX, width, height]}
