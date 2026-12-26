"""Regenerates the PNGs in dotart/images (needs Pillow)."""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).parent / "dotart" / "images"
HEART = ["0110110", "1111111", "1111111", "0111110", "0011100", "0001000"]


def heart(width, height, cell):
    img = Image.new("RGB", (width, height), "black")
    draw = ImageDraw.Draw(img)
    left = (width - 7 * cell) // 2
    top = (height - 6 * cell) // 2
    for y, row in enumerate(HEART):
        for x, bit in enumerate(row):
            px, py = left + x * cell, top + y * cell
            fill = (224, 36, 43) if bit == "1" else (28, 28, 28)
            draw.ellipse((px + 2, py + 2, px + cell - 3, py + cell - 3), fill=fill)
    return img


# Drawn 8x larger and scaled down so the edges are smooth. The dot PNG is the
# exact on-screen size, so the Roku never has to resize it.
big = Image.new("L", (192, 192), 0)
ImageDraw.Draw(big).ellipse((16, 16, 175, 175), fill=255)
mask = big.resize((24, 24), Image.LANCZOS)

dot = Image.new("RGBA", (24, 24), (255, 255, 255, 0))
dot.putalpha(mask)
dot.save(OUT / "dot.png")

grid = Image.new("RGB", (1920, 1080), "black")
for y in range(36):
    for x in range(64):
        grid.paste((28, 28, 28), (x * 30 + 3, y * 30 + 3), mask)
grid.save(OUT / "grid.png")

heart(290, 218, 30).save(OUT / "icon_hd.png")
heart(540, 405, 56).save(OUT / "icon_fhd.png")
heart(1920, 1080, 60).save(OUT / "splash.png")
