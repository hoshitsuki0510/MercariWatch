"""Regenerate the Windows icon with Pillow. Not required to build the app."""
from pathlib import Path

from PIL import Image, ImageDraw

root = Path(__file__).resolve().parents[1]
sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def draw_icon(size):
    # Coordinates use a 128-unit canvas. Widen the eyelet on tray-size frames.
    scale = 12
    side = 128 * scale
    tile = Image.new("RGBA", (side, side))
    fill = Image.linear_gradient("L").resize(tile.size)
    tile.paste(Image.composite(Image.new("RGB", tile.size, "#e73240"),
                               Image.new("RGB", tile.size, "#ff6943"), fill))
    mask = Image.new("L", tile.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, side - 1, side - 1), 31 * scale, fill=255)
    tile.putalpha(mask)

    tag = Image.new("L", tile.size)
    shape = ImageDraw.Draw(tag)
    corners = [(25, 71), (72, 24), (101, 24), (101, 53), (54, 100)]
    points = [(x * scale, y * scale) for x, y in corners]
    shape.polygon(points, fill=255)
    shape.line(points + points[:2], fill=255, width=12 * scale, joint="curve")
    for x, y in points:
        shape.circle((x, y), 6 * scale, fill=255)
    shape.circle((86 * scale, 39 * scale), (10 if size <= 24 else 8) * scale, fill=0)

    # A four-point glint opposite the price tag.
    radius = 16 if size <= 24 else 14
    glint = [(0, -radius), (4, -4), (radius, 0), (4, 4),
             (0, radius), (-4, 4), (-radius, 0), (-4, -4)]
    shape.polygon([((92 + x) * scale, (90 + y) * scale) for x, y in glint], fill=255)
    tile.paste("white", (0, 0, side, side), tag)
    return tile.resize((size, size), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    frames = [draw_icon(size) for size in sizes]
    frames[-1].save(root / "client" / "Watch.ico", sizes=[im.size for im in frames],
                    append_images=frames[:-1])
