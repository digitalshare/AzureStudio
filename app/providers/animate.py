"""Turn a still image into a moving clip with ffmpeg (pan and zoom)."""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

from .base import ProviderError

FPS = 30
OUTPUT_SIZE = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (960, 960)}


def ffmpeg_path() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover - depends on the machine
        raise ProviderError("ffmpeg was not found. Install ffmpeg or `pip install imageio-ffmpeg`.") from exc


def _zoompan(motion: str, frames: int, w: int, h: int) -> str:
    last = max(frames - 1, 1)
    t = f"(on/{last})"  # 0..1 across the clip
    centre_x, centre_y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if motion == "zoom-out":
        z, x, y = f"1.3-0.3*{t}", centre_x, centre_y
    elif motion == "pan-right":
        z, x, y = "1.2", f"(iw-iw/zoom)*{t}", centre_y
    elif motion == "pan-left":
        z, x, y = "1.2", f"(iw-iw/zoom)*(1-{t})", centre_y
    else:  # zoom-in
        z, x, y = f"1+0.3*{t}", centre_x, centre_y
    return f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={w}x{h}:fps={FPS}"


async def animate_image(image: Path, out: Path, aspect: str, seconds: int, motion: str) -> None:
    w, h = OUTPUT_SIZE[aspect]
    frames = seconds * FPS
    # Work at 2x so the slow zoom stays smooth instead of jittering between pixels.
    vf = (
        f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,"
        f"crop={w * 2}:{h * 2},{_zoompan(motion, frames, w, h)},format=yuv420p"
    )
    cmd = [
        ffmpeg_path(), "-y", "-loglevel", "error", "-i", str(image),
        "-vf", vf, "-frames:v", str(frames),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-movflags", "+faststart", str(out),
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, err = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()  # reap it, so no zombie process or open pipe is left behind
        raise
    if proc.returncode != 0:
        raise ProviderError(f"ffmpeg failed: {err.decode(errors='replace')[-300:]}")
