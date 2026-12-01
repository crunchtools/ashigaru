# /// script
# requires-python = ">=3.12"
# dependencies = ["pillow==12.3.0", "fonttools==4.62.0"]
# ///
"""Generate the Desk's PWA icons and favicon: 足軽 in Shippori Mincho B1 800.

Run from the repo root, from the script's own lockfile (desk_icons.py.lock); it downloads the font
from npm each time, or pass --font PATH:

    uv run --locked --script tools/desk_icons.py

Writes icon-192/512.png, icon-maskable-512.png, icon-32.png and icon.svg into the Desk's
static dir. Colours are the dark palette in desk.css. Output is deterministic.
"""

import argparse
import hashlib
import io
import math
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

SHA256 = "53cd833172e619aeb5d6a97d874d496f5ac5e376276fb049bb86c1c85418898e"
MEMBER = "package/files/shippori-mincho-b1-110-800-normal.woff"  # holds U+8DB3 and U+8EFD
TEXT = "足軽"
GROUND = "#10151c"
INK = "#8fb0e6"
STATIC = Path(__file__).resolve().parent.parent / "src/ashigaru/desk/ui/static"
SS = 4  # supersampling factor for PNGs
ANY_WIDTH = 0.74  # ink width as a fraction of the icon, "any" purpose
SAFE_RADIUS = 0.40  # W3C maskable safe zone
MASK_RADIUS = 0.385  # ink half-diagonal target, inside the safe zone
CORNER = 0.19  # corner radius as a fraction of the icon, "any" purpose
ANY_SIZES = (192, 512)
MASKABLE_SIZE = 512
FAVICON_SIZE = 32


def fetch_font() -> bytes:
    tarball = "https://registry.npmjs.org/@fontsource/shippori-mincho-b1/-/shippori-mincho-b1-5.3.0.tgz"
    with urllib.request.urlopen(tarball, timeout=60) as resp:
        blob = resp.read()
    if hashlib.sha256(blob).hexdigest() != SHA256:
        raise SystemExit("font tarball sha256 mismatch")
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        member = tar.extractfile(MEMBER)
        if member is None:
            raise SystemExit(f"{MEMBER} missing from tarball")
        return member.read()


class Layout:
    """Two glyphs on one baseline, in font units (y up), with their joint ink box."""

    def __init__(self, font: TTFont) -> None:
        self.font = font
        cmap = font.getBestCmap()
        self.glyphs = [cmap[ord(c)] for c in TEXT]
        gset = font.getGlyphSet()
        self.offsets, x, boxes = [], 0, []
        for name in self.glyphs:
            pen = BoundsPen(gset)
            gset[name].draw(pen)
            x0, y0, x1, y1 = pen.bounds
            boxes.append((x + x0, y0, x + x1, y1))
            self.offsets.append(x)
            x += gset[name].width
        self.box = (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )

    def scale_for(self, size: int, maskable: bool) -> float:
        x0, y0, x1, y1 = self.box
        w, h = x1 - x0, y1 - y0
        if maskable:
            return MASK_RADIUS * size / (math.hypot(w, h) / 2)
        return min(ANY_WIDTH * size / w, 0.9 * size / h)

    def origin(self, size: int, scale: float) -> tuple[float, float]:
        """Pixel position (y down) of the baseline origin that centres the ink box."""
        x0, y0, x1, y1 = self.box
        return size / 2 - (x0 + x1) / 2 * scale, size / 2 + (y0 + y1) / 2 * scale


def render(layout: Layout, ttf: Path, size: int, purpose: str) -> Image.Image:
    """One PNG icon: `maskable` is full bleed with the ink in the safe zone, `any` has rounded corners."""
    maskable = purpose == "maskable"
    big = size * SS
    scale = layout.scale_for(big, maskable)
    ox, oy = layout.origin(big, scale)
    face = ImageFont.truetype(
        str(ttf), round(layout.font["head"].unitsPerEm * scale), layout_engine=ImageFont.Layout.BASIC
    )
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    radius = 0 if maskable else round(CORNER * big)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=GROUND)
    for char, off in zip(TEXT, layout.offsets, strict=True):
        draw.text((round(ox + off * scale), round(oy)), char, font=face, fill=INK, anchor="ls")
    return img.resize((size, size), Image.Resampling.LANCZOS)


def svg(layout: Layout) -> str:
    size = 512
    scale = layout.scale_for(size, maskable=False)
    ox, oy = layout.origin(size, scale)
    gset = layout.font.getGlyphSet()
    pen = SVGPathPen(gset, ntos=lambda v: f"{v:.1f}".rstrip("0").rstrip("."))
    for name, off in zip(layout.glyphs, layout.offsets, strict=True):
        gset[name].draw(TransformPen(pen, (scale, 0, 0, -scale, ox + off * scale, oy)))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}">'
        f'<rect width="{size}" height="{size}" rx="{round(CORNER * size)}" fill="{GROUND}"/>'
        f'<path fill="{INK}" d="{pen.getCommands()}"/></svg>\n'
    )


def safe_zone(img: Image.Image) -> float:
    """Max distance of any non-ground pixel from the centre, as a fraction of the size."""
    size, px, far = img.width, img.load(), 0.0
    ground = Image.new("RGBA", (1, 1), GROUND).getpixel((0, 0))
    for y in range(size):
        for x in range(size):
            if px[x, y] != ground:
                far = max(far, math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2))
    return far / size


def save_png(img: Image.Image, name: str) -> None:
    img.save(STATIC / name, format="PNG", optimize=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--font", type=Path, help="local Shippori Mincho B1 800 .woff/.ttf with the two kanji")
    args = ap.parse_args()
    raw = args.font.read_bytes() if args.font else fetch_font()
    font = TTFont(io.BytesIO(raw))
    layout = Layout(font)
    with tempfile.TemporaryDirectory() as font_dir:
        ttf = Path(font_dir) / "font.ttf"
        font.flavor = None
        font.save(ttf)
        for size in (*ANY_SIZES, FAVICON_SIZE):
            save_png(render(layout, ttf, size, "any"), f"icon-{size}.png")
        maskable = render(layout, ttf, MASKABLE_SIZE, "maskable")
        save_png(maskable, f"icon-maskable-{MASKABLE_SIZE}.png")
    (STATIC / "icon.svg").write_text(svg(layout), encoding="utf-8")
    radius = safe_zone(maskable)
    print(f"maskable max glyph radius {radius:.3f} of size (limit {SAFE_RADIUS})")
    if radius > SAFE_RADIUS:
        raise SystemExit("maskable glyphs leave the safe zone")


if __name__ == "__main__":
    main()
