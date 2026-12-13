"""Cut rendered previs shots into an animatic with burned-in shot labels.

    python previs/animatic.py previs/lighthouse.json frames_dir animatic.mp4

frames_dir is the output of stage.py (or any directory with shot_<id>/frame_*.png).
Each frame gets a slate bar: shot id and name, lens, frame counter and timecode.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def main(sequence: str, frames_dir: str, output: str) -> None:
    n, fps = build(json.loads(Path(sequence).read_text()), frames_dir, output)
    print(f"{output}: {n} frames, {n / fps:.1f}s at {fps} fps")


def build(seq: dict, frames_dir, output) -> tuple[int, int]:
    fps = seq["fps"]
    src = Path(frames_dir)
    with tempfile.TemporaryDirectory() as tmp:
        n = 0
        for shot in seq["shots"]:
            frames = sorted((src / f"shot_{shot['id']}").glob("frame_*.png"))
            if not frames:
                raise RuntimeError(f"No frames for shot {shot['id']} in {src}")
            for i, path in enumerate(frames, 1):
                img = Image.open(path).convert("RGB")
                w, h = img.size
                bar = max(22, h // 12)
                slate = Image.new("RGB", (w, h + bar), (12, 12, 14))
                slate.paste(img, (0, 0))
                draw = ImageDraw.Draw(slate)
                f = font(int(bar * 0.52))
                y = h + bar / 2
                draw.text((8, y), f"SHOT {shot['id']}  {shot['name']}", font=f, fill=(240, 240, 240), anchor="lm")
                total = n / fps
                right = f"{shot['lens']}mm   {i:03d}/{len(frames):03d}   {int(total // 60):02d}:{total % 60:05.2f}"
                draw.text((w - 8, y), right, font=f, fill=(242, 184, 75), anchor="rm")
                n += 1
                slate.save(Path(tmp) / f"{n:05d}.png")
        subprocess.run(
            [ffmpeg(), "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(Path(tmp) / "%05d.png"),
             "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p", "-c:v", "libx264", "-crf", "18",
             "-movflags", "+faststart", str(output)],
            check=True,
        )
    return n, fps


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
