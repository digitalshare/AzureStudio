"""AzureStudio web server."""
from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings, load_settings
from .providers import ClipRequest, Provider, build_providers
from .studio import Studio, StudioError

STATIC = Path(__file__).parent / "static"


class NewClip(BaseModel):
    prompt: str = Field(min_length=3, max_length=2000)
    provider: str
    aspect: Literal["16:9", "9:16", "1:1"] = "16:9"
    seconds: Literal[4, 8, 12] = 4
    motion: Literal["zoom-in", "zoom-out", "pan-right", "pan-left"] = "zoom-in"


def create_app(settings: Settings | None = None, providers: dict[str, Provider] | None = None) -> FastAPI:
    settings = settings or load_settings()
    providers = providers or build_providers(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.studio = Studio(settings.data_dir, providers, settings.daily_clip_limit)
        yield
        await app.state.studio.close()

    app = FastAPI(title="AzureStudio", lifespan=lifespan)

    def studio() -> Studio:
        return app.state.studio

    @app.get("/api/config")
    def config():
        s = studio()
        return {
            "providers": [
                {"id": p.id, "label": p.label, "description": p.description,
                 "available": p.available(), "uses_azure": p.uses_azure}
                for p in providers.values()
            ],
            "azure_configured": settings.has_azure,
            "daily_limit": settings.daily_clip_limit,
            "used_today": s.azure_clips_today(),
        }

    @app.get("/api/clips")
    def list_clips():
        return [asdict(c) for c in studio().list()]

    @app.post("/api/clips", status_code=201)
    async def new_clip(body: NewClip):
        req = ClipRequest(body.prompt.strip(), body.aspect, body.seconds, body.motion)
        try:
            return asdict(studio().create(body.provider, req))
        except StudioError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete("/api/clips/{clip_id}", status_code=204)
    async def delete_clip(clip_id: str):
        if not await studio().delete(clip_id):
            raise HTTPException(404, "No such clip.")

    @app.get("/media/{clip_id}.mp4")
    def media(clip_id: str, download: bool = False):
        s = studio()
        clip = s.clips.get(clip_id)
        if clip is None or clip.status != "done":
            raise HTTPException(404, "No such clip.")
        name = f"azurestudio-{clip_id}.mp4" if download else None
        return FileResponse(s.video_path(clip_id), media_type="video/mp4", filename=name)

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app


app = create_app()
