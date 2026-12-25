"""Multi-shot sequences: stage in Blender, render an animatic, finish with FLUX."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import shutil
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from previs import animatic
from previs.finish import finish, flux_deployment, missing_key_frames

from .config import Settings
from .providers import ProviderError
from .studio import StudioError

log = logging.getLogger("azurestudio")
REPO = Path(__file__).resolve().parent.parent
STAGE_SCRIPT = REPO / "previs" / "stage.py"
EXAMPLE = REPO / "previs" / "lighthouse.json"

# Fixed server-side so a sequence cannot ask for an unbounded render.
PREVIS_FPS = 8
PREVIS_RESOLUTION = [480, 270]
PREVIS_SAMPLES = 12
MAX_SHOTS = 8
MAX_SET_ITEMS = 40
RENDER_TIMEOUT = 60 * 60

Coord = float
Vec3 = tuple[float, float, float]
Color = tuple[float, float, float]
REQUIRED = {
    "sea": ("size",), "ground": ("size",), "cliff": ("at", "size"), "box": ("at", "size"),
    "rock": ("at", "size"), "tower": ("at", "radius", "height"), "cylinder": ("at", "radius", "height"),
    "house": ("at", "size"), "tree": ("at", "height"), "figure": ("at", "height"),
}
SET_TYPES = tuple(REQUIRED)
VECTOR_SIZE = {"cliff", "box", "house"}


def _bounded(values, low, high, what):
    for v in values:
        if not low <= v <= high:
            raise ValueError(f"{what} must be between {low} and {high}")


class Light(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sun_elevation: float = Field(ge=-10, le=90)
    sun_azimuth: float = Field(ge=0, le=360)
    sun_strength: float = Field(ge=0, le=20)
    sky: Color
    horizon: Color

    @model_validator(mode="after")
    def check(self):
        _bounded(self.sky + self.horizon, 0, 1, "colours")
        return self


class SetItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["sea", "ground", "cliff", "box", "rock", "tower", "cylinder", "house", "tree", "figure"]
    label: Optional[str] = Field(default=None, max_length=80)
    at: Optional[Vec3] = None
    size: Optional[float | Vec3] = None
    radius: Optional[float] = Field(default=None, gt=0, le=200)
    height: Optional[float] = Field(default=None, gt=0, le=500)
    color: Color = (0.5, 0.5, 0.5)
    lamp: Optional[Color] = None
    roof: Optional[Color] = None
    seed: Optional[int] = Field(default=None, ge=0, le=10_000)

    @model_validator(mode="after")
    def check(self):
        for name in REQUIRED[self.type]:
            if getattr(self, name) is None:
                raise ValueError(f"a {self.type} needs '{name}'")
        if self.size is not None:
            wants_vector = self.type in VECTOR_SIZE
            if wants_vector != isinstance(self.size, tuple):
                raise ValueError(f"a {self.type} needs 'size' as {'[x, y, z]' if wants_vector else 'one number'}")
            _bounded(self.size if wants_vector else (self.size,), 0.01, 2000, "size")
        if self.at:
            _bounded(self.at, -2000, 2000, "positions")
        for colour in (self.color, self.lamp, self.roof):
            if colour:
                _bounded(colour, 0, 1, "colours")
        return self


class Shot(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    id: str = Field(pattern=r"^[A-Za-z0-9]{1,4}$")
    name: str = Field(min_length=1, max_length=80)
    seconds: int = Field(ge=1, le=6)
    lens: float = Field(ge=10, le=200)
    from_: Vec3 = Field(alias="from")
    to: Vec3
    look_from: Vec3
    look_to: Optional[Vec3] = None
    prompt: str = Field(min_length=3, max_length=600)
    motion: Literal["zoom-in", "zoom-out", "pan-right", "pan-left"] = "zoom-in"

    @model_validator(mode="after")
    def check(self):
        _bounded(self.from_ + self.to + self.look_from + (self.look_to or ()), -2000, 2000, "positions")
        return self


class Spec(BaseModel):
    """A sequence as the user writes it. fps/resolution are accepted but overridden."""
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=80)
    fps: Optional[int] = None
    resolution: Optional[tuple[int, int]] = None
    light: Light
    set: list[SetItem] = Field(min_length=1, max_length=MAX_SET_ITEMS)
    shots: list[Shot] = Field(min_length=1, max_length=MAX_SHOTS)

    @model_validator(mode="after")
    def check(self):
        ids = [s.id for s in self.shots]
        if len(set(ids)) != len(ids):
            raise ValueError("shot ids must be unique")
        return self

    def normalised(self) -> dict:
        data = self.model_dump(by_alias=True, exclude_none=True)
        data["fps"], data["resolution"] = PREVIS_FPS, PREVIS_RESOLUTION
        return data


@dataclass
class Sequence:
    id: str
    title: str
    spec: dict
    status: str = "idle"  # idle | running | failed
    stage: str = ""  # stills | animatic | final (the stage running or last run)
    progress: float = 0.0
    message: str = ""
    error: str = ""
    has_stills: bool = False
    has_animatic: bool = False
    has_final: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0
    billed: list[float] = field(default_factory=list)  # when each Azure image was generated


def find_blender_python(settings: Settings) -> str:
    if settings.blender_python:
        return settings.blender_python if Path(settings.blender_python).exists() else ""
    return sys.executable if importlib.util.find_spec("bpy") else ""


class Sequences:
    def __init__(self, settings: Settings, usage_today: Callable[[], int]):
        self.settings = settings
        self.usage_today = usage_today  # Azure images used today across the whole studio
        self.blender_python = find_blender_python(settings)
        self.root = settings.data_dir / "sequences"
        self.root.mkdir(parents=True, exist_ok=True)
        self.index = settings.data_dir / "sequences.json"
        self.items: dict[str, Sequence] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.slot = asyncio.Semaphore(1)  # one Blender / finishing job at a time
        self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> None:
        if not self.index.exists():
            return
        try:
            rows = json.loads(self.index.read_text())
        except ValueError:
            log.warning("Ignoring unreadable %s", self.index)
            return
        for row in rows:
            seq = Sequence(**row)
            if seq.status == "running":
                seq.status, seq.error = "failed", "Interrupted when the studio restarted."
            self.items[seq.id] = seq

    def _save(self) -> None:
        tmp = self.index.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(s) for s in self.items.values()]))
        tmp.replace(self.index)

    # -- queries -----------------------------------------------------------
    def dir(self, seq_id: str) -> Path:
        return self.root / seq_id

    def list(self) -> list[Sequence]:
        return sorted(self.items.values(), key=lambda s: s.created_at, reverse=True)

    def images_today(self) -> int:
        today = date.today()
        return sum(1 for s in self.items.values() for t in s.billed if datetime.fromtimestamp(t).date() == today)

    def capabilities(self) -> dict:
        return {
            "blender": bool(self.blender_python),
            "finish": bool(flux_deployment(self.settings)),
            "example": json.loads(EXAMPLE.read_text()),
            "limits": {"shots": MAX_SHOTS, "seconds_per_shot": 6, "fps": PREVIS_FPS, "resolution": PREVIS_RESOLUTION},
        }

    def media(self, seq_id: str, name: str) -> Optional[Path]:
        """Map a public file name to a file on disk; only known names are served."""
        if seq_id not in self.items:
            return None
        base = self.dir(seq_id)
        if name in ("animatic.mp4", "scene.blend"):
            path = base / ("previs/scene.blend" if name == "scene.blend" else name)
        elif name == "final.mp4":
            path = base / "final" / name
        elif m := re.fullmatch(r"still_([A-Za-z0-9]{1,4})\.png", name):
            shot_dir = base / "previs" / f"shot_{m[1]}"
            try:
                path = shot_dir / json.loads((shot_dir / "layout.json").read_text())["key_frame"]
            except (OSError, ValueError, KeyError):
                return None
        elif m := re.fullmatch(r"key_([A-Za-z0-9]{1,4})\.png", name):
            path = base / "final" / f"shot_{m[1]}_key.png"
        else:
            return None
        return path if path.is_file() else None

    # -- commands ----------------------------------------------------------
    def create(self, spec: Spec) -> Sequence:
        now = time.time()
        seq = Sequence(id=uuid.uuid4().hex[:12], title=spec.title, spec=spec.normalised(), created_at=now, updated_at=now)
        self.items[seq.id] = seq
        self.dir(seq.id).mkdir()
        self._save()
        return seq

    def update(self, seq_id: str, spec: Spec) -> Sequence:
        seq = self._idle(seq_id)
        new = spec.normalised()
        if new != seq.spec:  # outputs no longer match the staging
            shutil.rmtree(self.dir(seq_id), ignore_errors=True)
            self.dir(seq_id).mkdir()
            seq.has_stills = seq.has_animatic = seq.has_final = False
            seq.stage = seq.message = seq.error = ""
            seq.status, seq.progress = "idle", 0.0
        seq.spec, seq.title, seq.updated_at = new, spec.title, time.time()
        self._save()
        return seq

    def _idle(self, seq_id: str) -> Sequence:
        seq = self.items.get(seq_id)
        if seq is None:
            raise KeyError(seq_id)
        if seq.status == "running":
            raise StudioError("This sequence is busy. Wait for it to finish or cancel it.")
        return seq

    def run(self, seq_id: str, stage: str) -> Sequence:
        seq = self._idle(seq_id)
        if stage in ("stills", "animatic") and not self.blender_python:
            raise StudioError("Blender is not installed on this server.")
        if stage == "final":
            if not flux_deployment(self.settings):
                raise StudioError("Finishing needs a FLUX.2-pro deployment.")
            if not seq.has_stills:
                raise StudioError("Check the framing first; finishing uses those frames.")
            needed = missing_key_frames(seq.spec, self.dir(seq_id) / "final")
            limit = self.settings.daily_clip_limit
            if limit and self.usage_today() + needed > limit:
                raise StudioError(f"This needs {needed} Azure images, which would pass today's limit of {limit}.")
        seq.status, seq.stage, seq.progress, seq.error = "running", stage, 0.0, ""
        seq.message = "Waiting for a free slot"
        seq.updated_at = time.time()
        self._save()
        self.tasks[seq_id] = asyncio.create_task(self._run(seq, stage))
        return seq

    async def cancel(self, seq_id: str) -> None:
        task = self.tasks.pop(seq_id, None)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def delete(self, seq_id: str) -> bool:
        if seq_id not in self.items:
            return False
        await self.cancel(seq_id)
        del self.items[seq_id]
        self._save()
        shutil.rmtree(self.dir(seq_id), ignore_errors=True)
        return True

    async def close(self) -> None:
        for seq_id in list(self.tasks):
            await self.cancel(seq_id)

    # -- work --------------------------------------------------------------
    async def _run(self, seq: Sequence, stage: str) -> None:
        def progress(fraction: float, text: str) -> None:
            seq.progress, seq.message = round(fraction, 3), text

        base = self.dir(seq.id)
        try:
            async with self.slot:
                if stage == "stills":
                    await self._blender(seq, base, stills=True, progress=progress)
                    seq.has_stills = True
                elif stage == "animatic":
                    await self._blender(seq, base, stills=False, progress=lambda f, t: progress(f * 0.92, t))
                    seq.has_stills = True
                    progress(0.94, "Cutting the animatic")
                    await asyncio.to_thread(animatic.build, seq.spec, base / "previs", base / "animatic.mp4")
                    seq.has_animatic = True
                else:
                    def billed() -> None:
                        seq.billed.append(time.time())
                        self._save()

                    await finish(seq.spec, base / "previs", base / "final", self.settings, progress, billed)
                    seq.has_final = True
            seq.status, seq.progress, seq.message = "idle", 1.0, "Done"
        except asyncio.CancelledError:
            seq.status, seq.message = "idle", "Cancelled"
            raise
        except (ProviderError, StudioError) as exc:
            seq.status, seq.error = "failed", str(exc)
        except Exception as exc:
            log.exception("Sequence %s failed", seq.id)
            seq.status, seq.error = "failed", f"Unexpected error: {exc.__class__.__name__}: {exc}"
        finally:
            self.tasks.pop(seq.id, None)
            if seq.id in self.items:
                seq.updated_at = time.time()
                self._save()

    async def _blender(self, seq: Sequence, base: Path, stills: bool, progress) -> None:
        spec_file = base / "spec.json"
        spec_file.write_text(json.dumps(seq.spec))
        out = base / "previs"
        shots = seq.spec["shots"]
        expected = len(shots) if stills else sum(s["seconds"] * PREVIS_FPS for s in shots)
        started = time.time()
        cmd = [self.blender_python, str(STAGE_SCRIPT), str(spec_file), str(out), "--samples", str(PREVIS_SAMPLES)]
        if stills:
            cmd.append("--still")
        progress(0.0, "Starting Blender")
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)

        async def watch() -> None:
            while True:
                await asyncio.sleep(1.5)
                done = sum(1 for p in out.glob("shot_*/frame_*.png") if p.stat().st_mtime >= started)
                noun = "framing check" if stills else "previs frame"
                progress(min(done / expected, 0.99), f"Rendering {noun} {min(done + 1, expected)} of {expected}")

        watcher = asyncio.create_task(watch())
        try:
            _, err = await asyncio.wait_for(proc.communicate(), RENDER_TIMEOUT)
        except (asyncio.CancelledError, asyncio.TimeoutError) as exc:
            proc.kill()
            await proc.wait()
            if isinstance(exc, asyncio.TimeoutError):
                raise StudioError("The render took longer than an hour and was stopped.") from exc
            raise
        finally:
            watcher.cancel()
        if proc.returncode != 0:
            tail = err.decode(errors="replace").strip().splitlines()[-1:] or ["no output"]
            raise StudioError(f"Blender could not render this sequence: {tail[0][:300]}")
