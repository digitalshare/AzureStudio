"""Turn a rendered previs into finished shots, using each shot's staging as a guide.

    python -m previs.finish previs/lighthouse.json frames_dir out_dir

For every shot this sends the previs key frame to FLUX.2-pro as a reference image,
together with the shot prompt and a layout description derived from the 3D scene
(layout.json, written by stage.py). The resulting key frame is animated with the
shot's camera motion and the shots are cut together as out_dir/final.mp4.
Needs AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY and AZURE_IMAGE_DEPLOYMENT=FLUX.2-pro (.env).
One image per shot is billed.
"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
from collections import defaultdict
from pathlib import Path

import httpx

from app.config import load_settings
from app.providers.animate import animate_image, ffmpeg_path
from app.providers.base import ProviderError, send



def _band(value: float, names: list[str]) -> str:
    return names[min(int(value * len(names)), len(names) - 1)]


def _horizontal(x: float) -> str:
    return _band(x, ["at the far left", "left of centre", "in the centre", "right of centre", "at the far right"])


def _vertical(y: float) -> str:
    return _band(y, ["the top", "the upper third", "the middle", "the lower third", "the bottom"])


def _size(width: float, height: float) -> str:
    extent = max(width, height)
    if extent < 0.08:
        return "tiny in frame"
    if extent < 0.22:
        return "small in frame"
    if width > 0.8:
        return "spanning the full width of the frame"
    if width > 0.55:
        return "about two thirds of the frame wide"
    if width > 0.28:
        return "about a third of the frame wide"
    return "tall in frame" if height > 0.4 else "medium sized in frame"


def layout_text(layout: dict) -> str:
    """Describe the staged composition in words an image model can follow."""
    h = layout["horizon"]
    if h > 1:
        parts = ["the camera looks upward, so the horizon is out of frame below and sky fills the background"]
    elif h < 0:
        parts = ["the camera looks downward, so no sky is visible"]
    else:
        parts = [f"the horizon is a level line across {_vertical(h)} of the frame"]
    groups: dict[str, list] = defaultdict(list)
    for item in layout["items"]:
        groups[item["label"]].append(item["box"])
    for label, boxes in groups.items():
        if len(boxes) > 1:
            x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
            x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
            parts.append(f"{len(boxes)} separate objects, each a {label}, spread {_horizontal((x0 + x1) / 2)} in {_vertical((y0 + y1) / 2)} of the frame")
            continue
        x0, y0, x1, y1 = boxes[0]
        top, bottom = _vertical(y0), _vertical(y1)
        span = f"in {top}" if top == bottom else f"from {top} down to {bottom}"
        where = f"{_horizontal((x0 + x1) / 2)}, {span} of the frame"
        parts.append(f"one {label}, {_size(x1 - x0, y1 - y0)}, {where}")
    return "; ".join(parts) + "."


def build_prompt(shot: dict, layout: dict) -> str:
    return (
        "Photorealistic cinematic film still, shot on 35mm. The reference image is a 3D previs layout: "
        "reproduce its framing, camera angle and object placement precisely, replacing the simple shapes "
        f"with real materials and adding nothing that is not staged. {shot['prompt']}. "
        f"Layout, matching the reference: {layout_text(layout)}"
    )


def flux_deployment(settings) -> str | None:
    """The FLUX.2 deployment to use for finishing, if one is configured."""
    name = settings.image_deployment
    return name if settings.has_azure and name.lower() in ("flux.2-pro", "flux.2-flex") else None


def missing_key_frames(seq: dict, out_dir: Path) -> int:
    return sum(1 for shot in seq["shots"] if not (Path(out_dir) / f"shot_{shot['id']}_key.png").exists())


async def finish(seq: dict, frames_dir: Path, out_dir: Path, settings, progress=None, on_image=None) -> Path:
    """Generate a guided key frame per shot, animate it, and cut final.mp4.

    `progress(fraction, text)` and `on_image()` (called once per billed image) are optional.
    """
    progress = progress or (lambda fraction, text: None)
    model = flux_deployment(settings)
    if not model:
        raise ProviderError("Finishing needs a FLUX.2-pro deployment (AZURE_IMAGE_DEPLOYMENT).")
    src, out = Path(frames_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    url = f"{settings.endpoint}/providers/blackforestlabs/v1/{model.lower().replace('.', '-')}"
    clips = []
    shots = seq["shots"]
    async with httpx.AsyncClient(timeout=300, headers={"api-key": settings.api_key}) as client:
        for n, shot in enumerate(shots):
            progress(n / len(shots), f"Shot {shot['id']}: generating key frame")
            shot_dir = src / f"shot_{shot['id']}"
            layout = json.loads((shot_dir / "layout.json").read_text())
            prompt = build_prompt(shot, layout)
            (out / f"shot_{shot['id']}_prompt.txt").write_text(prompt)
            key = out / f"shot_{shot['id']}_key.png"
            if not key.exists():  # re-runs reuse key frames already paid for
                reference = base64.b64encode((shot_dir / layout["key_frame"]).read_bytes()).decode()
                body = {"model": model, "prompt": prompt, "input_image": reference,
                        "width": 1536, "height": 864, "output_format": "png"}
                for attempt in range(6):
                    try:
                        resp = await send(client, "POST", url, params={"api-version": "preview"}, json=body)
                        break
                    except ProviderError as exc:
                        # Small deployments allow only a few requests a minute.
                        if "429" not in str(exc) or attempt == 5:
                            raise
                        progress(n / len(shots), f"Shot {shot['id']}: Azure rate limit, waiting a minute")
                        await asyncio.sleep(60)
                try:
                    data = base64.b64decode(resp.json()["data"][0]["b64_json"])
                except (ValueError, KeyError, IndexError, TypeError) as exc:
                    raise ProviderError("Azure returned no image.") from exc
                tmp = key.with_suffix(".part")
                tmp.write_bytes(data)
                tmp.replace(key)
                if on_image:
                    on_image()
            progress((n + 0.6) / len(shots), f"Shot {shot['id']}: animating")
            clip = out / f"shot_{shot['id']}.mp4"
            await animate_image(key, clip, "16:9", round(shot["seconds"]), shot.get("motion", "zoom-in"))
            clips.append(clip)
    listing = out / "cut.txt"
    listing.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    final = out / "final.mp4"
    proc = await asyncio.create_subprocess_exec(
        ffmpeg_path(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
        "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(final))
    try:
        code = await proc.wait()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    if code != 0:
        raise ProviderError("Could not cut the final video.")
    return final


def _cli(sequence: str, frames_dir: str, out_dir: str) -> None:
    settings = load_settings()
    seq = json.loads(Path(sequence).read_text())
    final = asyncio.run(finish(seq, Path(frames_dir), Path(out_dir), settings,
                               progress=lambda fraction, text: print(f"{fraction:4.0%} {text}")))
    print(final)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    _cli(*sys.argv[1:])
