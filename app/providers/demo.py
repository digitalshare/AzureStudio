"""Demo mode: no Azure calls. Lets you try the studio before credentials are set up."""
from __future__ import annotations

import hashlib
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .animate import OUTPUT_SIZE, animate_image
from .base import ClipRequest, Progress, Provider


def placeholder_image(prompt: str, aspect: str, path: Path) -> None:
    w, h = (v * 2 for v in OUTPUT_SIZE[aspect])
    digest = hashlib.sha256(prompt.encode()).digest()
    top = tuple(40 + b // 3 for b in digest[0:3])
    bottom = tuple(10 + b // 8 for b in digest[3:6])
    column = Image.new("RGB", (1, h))
    column.putdata([
        tuple(round(top[c] + (bottom[c] - top[c]) * y / (h - 1)) for c in range(3)) for y in range(h)
    ])
    img = column.resize((w, h))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=w // 26)
    except TypeError:  # older Pillow
        font = ImageFont.load_default()
    text = "DEMO PLACEHOLDER\n\n" + "\n".join(textwrap.wrap(prompt, 30)[:6])
    draw.multiline_text((w / 2, h / 2), text, font=font, fill=(255, 255, 255), anchor="mm", align="center")
    img.save(path)


class DemoProvider(Provider):
    id = "demo"
    label = "Demo (no Azure)"
    description = "Placeholder clip made locally. Free; shows how the studio works without Azure."
    uses_azure = False

    def available(self) -> bool:
        return True

    async def generate(self, req: ClipRequest, out: Path, progress: Progress) -> None:
        progress(0.1, "Drawing placeholder")
        image = out.with_suffix(".png")
        placeholder_image(req.prompt, req.aspect, image)
        try:
            progress(0.5, "Animating")
            await animate_image(image, out, req.aspect, req.seconds, req.motion)
        finally:
            image.unlink(missing_ok=True)
