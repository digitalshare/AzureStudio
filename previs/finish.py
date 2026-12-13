"""Turn a rendered previs into finished shots, using each shot's staging as a guide.

    python -m previs.finish previs/lighthouse.json frames_dir out_dir

For every shot this sends the previs key frame to FLUX.2-pro as a reference image,
together with the shot prompt and a layout description derived from the 3D scene
(layout.json, written by stage.py). The resulting key frame is animated with the
shot's camera motion and the shots are cut together as out_dir/final.mp4.
Needs AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_API_KEY (.env) and a FLUX.2-pro deployment.
One image per shot is billed.
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import httpx

from app.config import load_settings
from app.providers.animate import animate_image, ffmpeg_path
from app.providers.base import ProviderError, send

MODEL = "FLUX.2-pro"
ROUTE = "flux-2-pro"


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


async def finish(sequence: str, frames_dir: str, out_dir: str) -> None:
    settings = load_settings()
    if not settings.has_azure:
        raise SystemExit("Azure is not configured (.env).")
    seq = json.loads(Path(sequence).read_text())
    src, out = Path(frames_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    url = f"{settings.endpoint}/providers/blackforestlabs/v1/{ROUTE}"
    clips = []
    async with httpx.AsyncClient(timeout=300, headers={"api-key": settings.api_key}) as client:
        for shot in seq["shots"]:
            shot_dir = src / f"shot_{shot['id']}"
            layout = json.loads((shot_dir / "layout.json").read_text())
            prompt = build_prompt(shot, layout)
            (out / f"shot_{shot['id']}_prompt.txt").write_text(prompt)
            key = out / f"shot_{shot['id']}_key.png"
            if not key.exists():  # re-runs reuse key frames already paid for
                reference = base64.b64encode((shot_dir / layout["key_frame"]).read_bytes()).decode()
                body = {"model": MODEL, "prompt": prompt, "input_image": reference,
                        "width": 1536, "height": 864, "output_format": "png"}
                for attempt in range(6):
                    try:
                        resp = await send(client, "POST", url, params={"api-version": "preview"}, json=body)
                        break
                    except ProviderError as exc:
                        # Small deployments allow only a few requests a minute.
                        if "429" not in str(exc) or attempt == 5:
                            raise
                        print(f"shot {shot['id']}: rate limited, waiting a minute")
                        await asyncio.sleep(60)
                key.write_bytes(base64.b64decode(resp.json()["data"][0]["b64_json"]))
            clip = out / f"shot_{shot['id']}.mp4"
            await animate_image(key, clip, "16:9", round(shot["seconds"]), shot.get("motion", "zoom-in"))
            clips.append(clip)
            print(f"shot {shot['id']}: {clip}")
    listing = out / "cut.txt"
    listing.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    final = out / "final.mp4"
    subprocess.run([ffmpeg_path(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                    "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(final)], check=True)
    print(final)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    asyncio.run(finish(*sys.argv[1:]))
