import base64
import io
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.providers.base import ClipRequest, ProviderError
from app.providers.demo import DemoProvider
from app.providers.image import AnimatedImageProvider
from app.providers.sora import SoraProvider


def settings(tmp_path: Path, **over) -> Settings:
    base = dict(
        endpoint="https://res.example", api_key="k", image_deployment="gpt-image-1",
        image_api_version="2025-04-01-preview", image_quality="low", sora_deployment="sora-2",
        sora_api_style="auto", daily_clip_limit=0, data_dir=tmp_path,
    )
    return Settings(**{**base, **over})


def wait_for(client, clip_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        clip = next(c for c in client.get("/api/clips").json() if c["id"] == clip_id)
        if clip["status"] in ("done", "failed"):
            return clip
        time.sleep(0.2)
    raise AssertionError("clip did not finish")


def is_mp4(data: bytes) -> bool:
    return data[4:8] == b"ftyp"


def png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (1536, 1024), (30, 60, 120)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def test_demo_clip_end_to_end(tmp_path):
    s = settings(tmp_path, endpoint="", api_key="")
    with TestClient(create_app(s)) as client:
        cfg = client.get("/api/config").json()
        assert {p["id"]: p["available"] for p in cfg["providers"]} == {"image": False, "sora": False, "demo": True}

        assert client.post("/api/clips", json={"prompt": "a lighthouse", "provider": "sora"}).status_code == 400
        assert client.post("/api/clips", json={"prompt": "a lighthouse", "provider": "demo", "seconds": 5}).status_code == 422

        r = client.post("/api/clips", json={"prompt": "a lighthouse at dusk", "provider": "demo", "motion": "pan-left"})
        assert r.status_code == 201
        clip = wait_for(client, r.json()["id"])
        assert clip["status"] == "done", clip["error"]
        video = client.get(f"/media/{clip['id']}.mp4")
        assert video.status_code == 200 and is_mp4(video.content)

        assert client.delete(f"/api/clips/{clip['id']}").status_code == 204
        assert client.get(f"/media/{clip['id']}.mp4").status_code == 404
        assert not list((tmp_path / "videos").iterdir())


def test_clips_survive_restart(tmp_path):
    s = settings(tmp_path, endpoint="", api_key="")
    with TestClient(create_app(s)) as client:
        clip_id = client.post("/api/clips", json={"prompt": "a quiet harbour", "provider": "demo"}).json()["id"]
        wait_for(client, clip_id)
    with TestClient(create_app(s)) as client:
        assert [c["id"] for c in client.get("/api/clips").json()] == [clip_id]
        assert client.get(f"/media/{clip_id}.mp4").status_code == 200


def test_daily_limit_applies_to_azure_modes_only(tmp_path):
    s = settings(tmp_path, daily_clip_limit=1)

    def handler(request):
        return httpx.Response(200, json={"data": [{"b64_json": png_b64()}]})

    providers = {"image": AnimatedImageProvider(s, httpx.MockTransport(handler)), "demo": DemoProvider()}
    with TestClient(create_app(s, providers)) as client:
        first = client.post("/api/clips", json={"prompt": "a red kite", "provider": "image"})
        assert first.status_code == 201
        blocked = client.post("/api/clips", json={"prompt": "a red kite", "provider": "image"})
        assert blocked.status_code == 400 and "Daily limit" in blocked.json()["detail"]
        assert client.post("/api/clips", json={"prompt": "a red kite", "provider": "demo"}).status_code == 201
        assert wait_for(client, first.json()["id"])["status"] == "done"


async def test_image_provider_request_and_error(tmp_path):
    seen = {}

    def ok(request):
        seen["url"], seen["key"], seen["body"] = str(request.url), request.headers["api-key"], json.loads(request.content)
        return httpx.Response(200, json={"data": [{"b64_json": png_b64()}]})

    req = ClipRequest("a fox in snow", "9:16", 4, "zoom-out")
    out = tmp_path / "a.mp4"
    await AnimatedImageProvider(settings(tmp_path), httpx.MockTransport(ok)).generate(req, out, lambda f, s: None)
    assert is_mp4(out.read_bytes())
    assert seen["url"] == "https://res.example/openai/deployments/gpt-image-1/images/generations?api-version=2025-04-01-preview"
    assert seen["key"] == "k" and seen["body"]["size"] == "1024x1536" and seen["body"]["quality"] == "low"

    def denied(request):
        return httpx.Response(403, json={"error": {"code": "x", "message": "Model not enabled"}})

    with pytest.raises(ProviderError, match="403: Model not enabled"):
        await AnimatedImageProvider(settings(tmp_path), httpx.MockTransport(denied)).generate(req, out, lambda f, s: None)


async def test_sora2_flow(tmp_path):
    calls = []

    def handler(request):
        path = request.url.path
        calls.append((request.method, path))
        if request.method == "POST":
            assert json.loads(request.content) == {"model": "sora-2", "prompt": "waves", "size": "1280x720", "seconds": "8"}
            return httpx.Response(200, json={"id": "v1", "status": "queued"})
        if path.endswith("/content"):
            return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42")
        polls = sum(1 for c in calls if c == ("GET", "/openai/v1/videos/v1"))
        return httpx.Response(200, json={"id": "v1", "status": "completed" if polls > 1 else "in_progress", "progress": 50})

    provider = SoraProvider(settings(tmp_path), httpx.MockTransport(handler))
    provider.poll_seconds = 0
    out = tmp_path / "s.mp4"
    stages = []
    await provider.generate(ClipRequest("waves", "16:9", 8, "zoom-in"), out, lambda f, s: stages.append(s))
    assert is_mp4(out.read_bytes())
    assert calls[0] == ("POST", "/openai/v1/videos") and calls[-1] == ("GET", "/openai/v1/videos/v1/content")
    assert "Rendering" in stages

    with pytest.raises(ProviderError, match="16:9 and 9:16"):
        await provider.generate(ClipRequest("waves", "1:1", 8, "zoom-in"), out, lambda f, s: None)


async def test_sora1_jobs_flow_and_failure(tmp_path):
    def handler(request):
        path = request.url.path
        assert request.url.params["api-version"] == "preview"
        if request.method == "POST":
            body = json.loads(request.content)
            assert (body["width"], body["height"], body["n_seconds"]) == (720, 720, 4)
            return httpx.Response(200, json={"id": "j1", "status": "queued"})
        if path.endswith("/jobs/j1"):
            return httpx.Response(200, json={"id": "j1", "status": "succeeded", "generations": [{"id": "g1"}]})
        assert path == "/openai/v1/video/generations/g1/content/video"
        return httpx.Response(200, content=b"\x00\x00\x00\x18ftypmp42")

    s = settings(tmp_path, sora_deployment="sora")
    provider = SoraProvider(s, httpx.MockTransport(handler))
    provider.poll_seconds = 0
    out = tmp_path / "j.mp4"
    await provider.generate(ClipRequest("dunes", "1:1", 4, "zoom-in"), out, lambda f, s: None)
    assert is_mp4(out.read_bytes())

    def failing(request):
        return httpx.Response(200, json={"id": "j1", "status": "failed", "failure_reason": "content_filter"})

    provider = SoraProvider(s, httpx.MockTransport(failing))
    with pytest.raises(ProviderError, match="content_filter"):
        await provider.generate(ClipRequest("dunes", "1:1", 4, "zoom-in"), out, lambda f, s: None)


async def test_flux_uses_black_forest_labs_route(tmp_path):
    seen = {}

    def handler(request):
        seen["url"], seen["body"] = str(request.url), json.loads(request.content)
        return httpx.Response(200, json={"data": [{"b64_json": png_b64()}]})

    s = settings(tmp_path, image_deployment="FLUX.2-pro")
    out = tmp_path / "f.mp4"
    await AnimatedImageProvider(s, httpx.MockTransport(handler)).generate(
        ClipRequest("a fox in snow", "16:9", 4, "zoom-in"), out, lambda f, s: None)
    assert is_mp4(out.read_bytes())
    assert seen["url"] == "https://res.example/providers/blackforestlabs/v1/flux-2-pro?api-version=preview"
    assert (seen["body"]["width"], seen["body"]["height"], seen["body"]["model"]) == (1536, 864, "FLUX.2-pro")


def test_password_protects_api_and_media(tmp_path):
    s = settings(tmp_path, endpoint="", api_key="", password="open sesame")
    with TestClient(create_app(s)) as client:
        assert client.get("/").status_code == 200  # the sign-in page itself is public
        session = client.get("/api/session").json()
        assert (session["password_required"], session["signed_in"], session["version"]) == (True, False, "dev")
        assert client.get("/api/clips").status_code == 401
        assert client.get("/api/config").status_code == 401
        assert client.post("/api/clips", json={"prompt": "a lighthouse", "provider": "demo"}).status_code == 401
        assert client.get("/media/anything.mp4").status_code == 401

        assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
        assert client.get("/api/clips").status_code == 401
        assert client.post("/api/login", json={"password": "open sesame"}).status_code == 204
        assert client.get("/api/session").json()["signed_in"] is True
        clip_id = client.post("/api/clips", json={"prompt": "a lighthouse", "provider": "demo"}).json()["id"]
        assert wait_for(client, clip_id)["status"] == "done"
        assert client.get(f"/media/{clip_id}.mp4").status_code == 200

        client.cookies.set("studio_session", "forged")
        assert client.get("/api/clips").status_code == 401
        client.cookies.clear()
        assert client.get(f"/media/{clip_id}.mp4").status_code == 401


def test_login_attempts_are_throttled(tmp_path):
    s = settings(tmp_path, endpoint="", api_key="", password="open sesame")
    with TestClient(create_app(s)) as client:
        for _ in range(5):
            assert client.post("/api/login", json={"password": "guess"}).status_code == 401
        assert client.post("/api/login", json={"password": "open sesame"}).status_code == 429
