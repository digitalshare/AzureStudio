"""AzureStudio web server."""
from __future__ import annotations

import hashlib
import hmac
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import Settings, load_settings
from .providers import ClipRequest, Provider, build_providers
from .providers.base import ProviderError
from .sequences import Sequences, Spec
from .studio import Studio, StudioError
from .writer import Writer

STATIC = Path(__file__).parent / "static"
VERSION_FILE = Path(__file__).parent.parent / "VERSION"  # written by infra/deploy-vm.sh
COOKIE = "studio_session"
SESSION_SECONDS = 30 * 24 * 3600
OPEN_PATHS = {"/api/login", "/api/logout", "/api/session"}
MAX_FAILED_LOGINS_PER_MINUTE = 5
MAX_DRAFTS_PER_DAY = 100


class Login(BaseModel):
    password: str = Field(max_length=200)


class NewClip(BaseModel):
    prompt: str = Field(min_length=3, max_length=2000)
    provider: str
    aspect: Literal["16:9", "9:16", "1:1"] = "16:9"
    seconds: Literal[4, 8, 12] = 4
    motion: Literal["zoom-in", "zoom-out", "pan-right", "pan-left"] = "zoom-in"


class RunStage(BaseModel):
    stage: Literal["stills", "animatic", "final"]


class Idea(BaseModel):
    idea: str = Field(min_length=3, max_length=1000)


def create_app(settings: Settings | None = None, providers: dict[str, Provider] | None = None,
               writer: Writer | None = None) -> FastAPI:
    settings = settings or load_settings()
    providers = providers or build_providers(settings)
    writer = writer or Writer(settings)
    drafts = {"day": "", "count": 0}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.studio = Studio(
            settings.data_dir, providers, settings.daily_clip_limit, settings.max_concurrent)
        studio = app.state.studio
        app.state.sequences = Sequences(settings, lambda: studio.azure_clips_today() + app.state.sequences.images_today())
        studio.extra_usage = app.state.sequences.images_today
        yield
        await app.state.sequences.close()
        await studio.close()

    app = FastAPI(title="AzureStudio", lifespan=lifespan)

    def studio() -> Studio:
        return app.state.studio

    # -- sign-in (only when STUDIO_PASSWORD is set) --------------------------
    session_token = hmac.new(settings.password.encode(), b"azurestudio-session-v1", hashlib.sha256).hexdigest()
    failed_logins: list[float] = []

    def signed_in(request: Request) -> bool:
        return not settings.password or hmac.compare_digest(request.cookies.get(COOKIE, ""), session_token)

    @app.middleware("http")
    async def require_sign_in(request: Request, call_next):
        path = request.url.path
        if path.startswith(("/api/", "/media/")) and path not in OPEN_PATHS and not signed_in(request):
            return JSONResponse({"detail": "Sign in required."}, status_code=401)
        return await call_next(request)

    version = VERSION_FILE.read_text().strip() if VERSION_FILE.exists() else "dev"

    @app.get("/api/session")
    def session(request: Request):
        return {"password_required": bool(settings.password), "signed_in": signed_in(request), "version": version}

    @app.post("/api/login", status_code=204)
    def login(body: Login, request: Request, response: Response):
        now = time.time()
        failed_logins[:] = [t for t in failed_logins if now - t < 60]
        if len(failed_logins) >= MAX_FAILED_LOGINS_PER_MINUTE:
            raise HTTPException(429, "Too many attempts. Wait a minute and try again.")
        if not settings.password or not hmac.compare_digest(body.password.encode(), settings.password.encode()):
            failed_logins.append(now)
            raise HTTPException(401, "Wrong password.")
        response.set_cookie(
            COOKIE, session_token, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
            secure=request.url.scheme == "https",
        )

    @app.post("/api/logout", status_code=204)
    def logout(response: Response):
        response.delete_cookie(COOKIE)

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
            "password_required": bool(settings.password),
            "daily_limit": settings.daily_clip_limit,
            "used_today": s.azure_clips_today() + s.extra_usage(),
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

    # -- sequences (Blender previs) ------------------------------------------
    def sequences() -> Sequences:
        return app.state.sequences

    def guarded(fn):
        try:
            return asdict(fn())
        except KeyError:
            raise HTTPException(404, "No such sequence.") from None
        except StudioError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/previs")
    def previs_capabilities():
        return {**sequences().capabilities(), "draft": writer.available()}

    @app.post("/api/draft")
    async def draft_shot_list(body: Idea):
        """A shot list drafted from an idea. Nothing is saved: the editor shows it for review."""
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if drafts["day"] != today:
            drafts.update(day=today, count=0)
        if drafts["count"] >= MAX_DRAFTS_PER_DAY:
            raise HTTPException(429, f"Daily limit of {MAX_DRAFTS_PER_DAY} drafts reached.")
        drafts["count"] += 1
        try:
            return await writer.draft(body.idea.strip())
        except StudioError as exc:
            raise HTTPException(400, str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.get("/api/sequences")
    def list_sequences():
        return [asdict(s) for s in sequences().list()]

    @app.post("/api/sequences", status_code=201)
    async def new_sequence(spec: Spec):
        return asdict(sequences().create(spec))

    @app.put("/api/sequences/{seq_id}")
    async def update_sequence(seq_id: str, spec: Spec):
        return guarded(lambda: sequences().update(seq_id, spec))

    @app.post("/api/sequences/{seq_id}/run")
    async def run_sequence(seq_id: str, body: RunStage):
        return guarded(lambda: sequences().run(seq_id, body.stage))

    @app.post("/api/sequences/{seq_id}/cancel", status_code=204)
    async def cancel_sequence(seq_id: str):
        await sequences().cancel(seq_id)

    @app.delete("/api/sequences/{seq_id}", status_code=204)
    async def delete_sequence(seq_id: str):
        if not await sequences().delete(seq_id):
            raise HTTPException(404, "No such sequence.")

    @app.get("/media/sequences/{seq_id}/{name}")
    def sequence_media(seq_id: str, name: str, download: bool = False):
        path = sequences().media(seq_id, name)
        if path is None:
            raise HTTPException(404, "Not found.")
        return FileResponse(path, filename=f"{seq_id}-{name}" if download else None,
                            headers={"Cache-Control": "private, no-cache"})

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app


app = create_app()
