"""Windows「衡线」图标源稿。使用本机 Pillow 运行 python generate.py。"""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from struct import pack

from PIL import Image, ImageDraw


TILE = "#066F60"
INK = "#FFFFFF"
SUPERSAMPLE = 8


@dataclass(frozen=True)
class Design:
    tile_radius: float
    paper: tuple[float, float, float, float]
    paper_radius: float
    stroke: float
    opening: tuple[float, float, float, float]
    bar: tuple[float, float, float, float]
    mark: tuple[float, float, float]


# 正交边落在整数像素上，三个母版分别调整轮廓粗细、星点开口和横线留白。
DESIGNS = {
    16: Design(3.5, (4, 3, 12, 13), 2, 2, (9, 2, 13, 7), (2, 7, 14, 9), (11.75, 4, 1.25)),
    24: Design(5, (6, 4, 18, 20), 3, 2, (13, 3, 19, 11), (3, 10, 21, 13), (17.5, 6.25, 1.75)),
    32: Design(7, (8, 5, 24, 27), 4, 3, (18, 4, 25, 15), (4, 14, 28, 18), (23.5, 8, 2.5)),
}
ICO_MASTERS = {16: 16, 20: 16, 24: 24, 30: 32, 32: 32, 36: 32,
               40: 32, 48: 32, 64: 32, 96: 32, 128: 32, 256: 32}
PNG_SIZES = {"32x32.png": 32, "128x128.png": 128, "128x128@2x.png": 256, "icon.png": 512}


def render(size: int, master: int) -> Image.Image:
    design = DESIGNS[master]
    resolution = size * SUPERSAMPLE
    scale = resolution / master
    image = Image.new("RGBA", (resolution, resolution))
    draw = ImageDraw.Draw(image)

    def box(bounds):
        left, top, right, bottom = (round(edge * scale) for edge in bounds)
        return left, top, right - 1, bottom - 1

    draw.rounded_rectangle(box((0, 0, master, master)), round(design.tile_radius * scale), fill=TILE)
    draw.rounded_rectangle(box(design.paper), round(design.paper_radius * scale),
                           outline=INK, width=round(design.stroke * scale))
    draw.rectangle(box(design.opening), fill=TILE)
    draw.rounded_rectangle(box(design.bar), round((design.bar[3] - design.bar[1]) * scale / 2), fill=INK)

    x, y, radius = design.mark
    if master < 32:
        draw.ellipse(box((x - radius, y - radius, x + radius, y + radius)), fill=INK)
    else:
        inset = radius * 0.32
        vertices = [(x, y - radius), (x + inset, y - inset), (x + radius, y),
                    (x + inset, y + inset), (x, y + radius), (x - inset, y + inset),
                    (x - radius, y), (x - inset, y - inset)]
        draw.polygon([(round(px * scale), round(py * scale)) for px, py in vertices], fill=INK)
    return image.resize((size, size), Image.Resampling.BOX)


def write_ico(path: Path, images: dict[int, Image.Image]) -> None:
    directory = bytearray(pack("<HHH", 0, 1, len(images)))
    payload = bytearray()
    offset = len(directory) + 16 * len(images)
    for size, image in images.items():
        stream = BytesIO()
        image.save(stream, format="PNG")
        data = stream.getvalue()
        dimension = size % 256
        directory.extend(pack("<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(data), offset))
        payload.extend(data)
        offset += len(data)
    path.write_bytes(directory + payload)


def main() -> None:
    output = Path(__file__).resolve().parent
    images = {size: render(size, master) for size, master in ICO_MASTERS.items()}
    write_ico(output / "icon.ico", images)
    for filename, size in PNG_SIZES.items():
        image = images.get(size)
        if image is None:
            image = render(size, 32)
        image.save(output / filename)


if __name__ == "__main__":
    main()
