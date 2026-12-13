"""Sora video mode: true text-to-video on Azure.

Two API shapes exist on Azure and both are supported:
  videos - Sora 2:          POST /openai/v1/videos
  jobs   - Sora 1 preview:  POST /openai/v1/video/generations/jobs?api-version=preview
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import httpx

from ..config import Settings
from .base import ClipRequest, Progress, Provider, ProviderError, send

SORA2_SIZE = {"16:9": "1280x720", "9:16": "720x1280"}
SORA1_SIZE = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (720, 720)}
POLL_SECONDS = 5.0
TIMEOUT_SECONDS = 20 * 60


class SoraProvider(Provider):
    id = "sora"
    label = "Sora video"
    description = "True text-to-video. Best quality; uses the most credit and needs Sora quota."

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self.transport = transport
        self.poll_seconds = POLL_SECONDS

    def available(self) -> bool:
        return self.s.has_azure and bool(self.s.sora_deployment)

    @property
    def style(self) -> str:
        if self.s.sora_api_style in ("videos", "jobs"):
            return self.s.sora_api_style
        return "videos" if "sora-2" in self.s.sora_deployment.lower() else "jobs"

    async def generate(self, req: ClipRequest, out: Path, progress: Progress) -> None:
        headers = {"api-key": self.s.api_key}
        async with httpx.AsyncClient(timeout=120, headers=headers, transport=self.transport) as client:
            if self.style == "videos":
                content_url, params = await self._run_videos(client, req, progress)
            else:
                content_url, params = await self._run_jobs(client, req, progress)
            progress(0.95, "Downloading")
            resp = await send(client, "GET", content_url, params=params, timeout=600)
            out.write_bytes(resp.content)

    async def _run_videos(self, client, req: ClipRequest, progress: Progress):
        if req.aspect not in SORA2_SIZE:
            raise ProviderError("Sora 2 supports 16:9 and 9:16 only.")
        base = f"{self.s.endpoint}/openai/v1/videos"
        progress(0.02, "Submitting to Sora")
        job = (await send(client, "POST", base, json={
            "model": self.s.sora_deployment,
            "prompt": req.prompt,
            "size": SORA2_SIZE[req.aspect],
            "seconds": str(req.seconds),
        })).json()
        job = await self._poll(client, f"{base}/{job['id']}", None, job, progress, done="completed")
        return f"{base}/{job['id']}/content", None

    async def _run_jobs(self, client, req: ClipRequest, progress: Progress):
        base = f"{self.s.endpoint}/openai/v1/video/generations"
        params = {"api-version": "preview"}
        width, height = SORA1_SIZE[req.aspect]
        progress(0.02, "Submitting to Sora")
        job = (await send(client, "POST", f"{base}/jobs", params=params, json={
            "model": self.s.sora_deployment,
            "prompt": req.prompt,
            "width": width,
            "height": height,
            "n_seconds": req.seconds,
            "n_variants": 1,
        })).json()
        job = await self._poll(client, f"{base}/jobs/{job['id']}", params, job, progress, done="succeeded")
        generations = job.get("generations") or []
        if not generations:
            raise ProviderError("Sora finished but returned no video.")
        return f"{base}/{generations[0]['id']}/content/video", params

    async def _poll(self, client, url, params, job: dict, progress: Progress, done: str) -> dict:
        waited = 0.0
        while True:
            status = job.get("status", "")
            if status == done:
                return job
            if status in ("failed", "cancelled", "canceled"):
                err = job.get("error") or {}
                reason = (err.get("message") if isinstance(err, dict) else str(err)) or job.get("failure_reason") or status
                raise ProviderError(f"Sora could not make this clip: {reason}")
            if waited >= TIMEOUT_SECONDS:
                raise ProviderError("Sora did not finish within 20 minutes.")
            reported = job.get("progress")
            if isinstance(reported, (int, float)):
                fraction = 0.05 + 0.85 * min(max(reported / 100, 0), 1)
            else:  # no progress reported: creep toward 90%
                fraction = 0.05 + 0.85 * (1 - 0.5 ** (waited / 60))
            progress(fraction, "Queued" if status == "queued" else "Rendering")
            await asyncio.sleep(self.poll_seconds)
            waited += self.poll_seconds
            job = (await send(client, "GET", url, params=params)).json()
