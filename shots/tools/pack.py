"""Packs a run of proof screenshots for the branch: quantized PNGs (Pillow, 256 colours) and side-by-side sheets.

    python pack.py shrink <dir>...                       every PNG of the directories quantized in place
    python pack.py pair <app dir> <proto dir> <out dir> [id-width-theme ...]
                                                         app | prototype sheets, each half at most 900 px wide
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw


def shrink(path: Path) -> None:
    image = Image.open(path).convert("RGB")
    image.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(path, optimize=True)


def pair(app: Path, proto: Path, out: Path) -> None:
    left, right = Image.open(app).convert("RGB"), Image.open(proto).convert("RGB")
    scale = min(1.0, 900 / max(left.width, right.width))
    if scale < 1:
        left = left.resize((int(left.width * scale), int(left.height * scale)))
        right = right.resize((int(right.width * scale), int(right.height * scale)))
    sheet = Image.new("RGB", (left.width + right.width + 24, max(left.height, right.height) + 28), "#888888")
    sheet.paste(left, (0, 28))
    sheet.paste(right, (left.width + 24, 28))
    draw = ImageDraw.Draw(sheet)
    draw.text((8, 8), "app", fill="#000000")
    draw.text((left.width + 32, 8), "prototype", fill="#000000")
    sheet.save(out, optimize=True)


def main(argv: list[str]) -> int:
    if argv[0] == "shrink":
        for folder in argv[1:]:
            for path in sorted(Path(folder).glob("*.png")):
                shrink(path)
        return 0
    app, proto, out = Path(argv[1]), Path(argv[2]), Path(argv[3])
    out.mkdir(parents=True, exist_ok=True)
    names = argv[4:] or sorted(path.stem for path in app.glob("*.png"))
    for name in names:
        if (app / f"{name}.png").exists() and (proto / f"{name}.png").exists():
            pair(app / f"{name}.png", proto / f"{name}.png", out / f"{name}.png")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
