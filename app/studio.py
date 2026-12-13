"""Clip store and background rendering."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from .providers import ClipRequest, Provider, ProviderError

log = logging.getLogger("azurestudio")


class StudioError(Exception):
    """A request the studio refuses; the message is shown to the user."""


@dataclass
class Clip:
    id: str
    prompt: str
    provider: str
    aspect: str
    seconds: int
    motion: str
    status: str = "queued"  # queued | running | done | failed
    progress: float = 0.0
    stage: str = "Queued"
    error: str = ""
    created_at: float = 0.0
    finished_at: float = 0.0


class Studio:
    def __init__(self, data_dir: Path, providers: dict[str, Provider], daily_limit: int = 0,
                 max_concurrent: int = 2):
        self.extra_usage = lambda: 0  # Azure images used elsewhere in the studio today
        self.providers = providers
        self.daily_limit = daily_limit
        self.video_dir = data_dir / "videos"
        self.video_dir.mkdir(parents=True, exist_ok=True)
        self.index = data_dir / "clips.json"
        self.clips: dict[str, Clip] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.slots = asyncio.Semaphore(max_concurrent)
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
            clip = Clip(**row)
            if clip.status in ("queued", "running"):
                clip.status, clip.error = "failed", "Interrupted when the studio restarted."
            self.clips[clip.id] = clip

    def _save(self) -> None:
        tmp = self.index.with_suffix(".tmp")
        tmp.write_text(json.dumps([asdict(c) for c in self.clips.values()], indent=1))
        tmp.replace(self.index)

    # -- queries -----------------------------------------------------------
    def video_path(self, clip_id: str) -> Path:
        return self.video_dir / f"{clip_id}.mp4"

    def list(self) -> list[Clip]:
        return sorted(self.clips.values(), key=lambda c: c.created_at, reverse=True)

    def azure_clips_today(self) -> int:
        today = date.today()
        return sum(
            1 for c in self.clips.values()
            if self.providers[c.provider].uses_azure
            and datetime.fromtimestamp(c.created_at).date() == today
        )

    # -- commands ----------------------------------------------------------
    def create(self, provider_id: str, req: ClipRequest) -> Clip:
        provider = self.providers.get(provider_id)
        if provider is None or not provider.available():
            raise StudioError("That generation mode is not configured.")
        if provider.uses_azure and self.daily_limit and self.azure_clips_today() + self.extra_usage() >= self.daily_limit:
            raise StudioError(
                f"Daily limit of {self.daily_limit} Azure clips reached. "
                "Raise DAILY_CLIP_LIMIT in .env to continue."
            )
        clip = Clip(
            id=uuid.uuid4().hex[:12], prompt=req.prompt, provider=provider_id,
            aspect=req.aspect, seconds=req.seconds, motion=req.motion, created_at=time.time(),
        )
        self.clips[clip.id] = clip
        self._save()
        self.tasks[clip.id] = asyncio.create_task(self._render(clip, provider, req))
        return clip

    async def delete(self, clip_id: str) -> bool:
        if clip_id not in self.clips:
            return False
        task = self.tasks.pop(clip_id, None)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        del self.clips[clip_id]
        self._save()
        for path in self.video_dir.glob(f"{clip_id}.*"):
            path.unlink(missing_ok=True)
        return True

    async def close(self) -> None:
        tasks = [t for t in self.tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _render(self, clip: Clip, provider: Provider, req: ClipRequest) -> None:
        def progress(fraction: float, stage: str) -> None:
            clip.progress, clip.stage = round(fraction, 3), stage

        final = self.video_path(clip.id)
        partial = self.video_dir / f"{clip.id}.part.mp4"
        try:
            async with self.slots:
                clip.status = "running"
                await provider.generate(req, partial, progress)
            partial.replace(final)
            clip.status, clip.progress, clip.stage = "done", 1.0, "Done"
        except asyncio.CancelledError:
            raise
        except ProviderError as exc:
            clip.status, clip.error = "failed", str(exc)
        except Exception as exc:
            log.exception("Clip %s failed", clip.id)
            clip.status, clip.error = "failed", f"Unexpected error: {exc.__class__.__name__}: {exc}"
        finally:
            partial.unlink(missing_ok=True)
            self.tasks.pop(clip.id, None)
            if clip.id in self.clips:
                clip.finished_at = time.time()
                self._save()
