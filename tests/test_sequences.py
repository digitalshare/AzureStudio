import copy
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

EXAMPLE = json.loads((Path(__file__).parent.parent / "previs" / "lighthouse.json").read_text())
BLENDER = os.environ.get("BLENDER_PYTHON", "")


def settings(tmp_path, **over) -> Settings:
    base = dict(
        endpoint="", api_key="", image_deployment="", image_api_version="x", image_quality="low",
        sora_deployment="", sora_api_style="auto", daily_clip_limit=0, data_dir=tmp_path,
        blender_python=BLENDER or "/nonexistent/python",
    )
    return Settings(**{**base, **over})


def small_spec():
    spec = copy.deepcopy(EXAMPLE)
    spec["shots"] = spec["shots"][:1]
    spec["shots"][0]["seconds"] = 1
    return spec


def wait_idle(client, seq_id, timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        seq = next(s for s in client.get("/api/sequences").json() if s["id"] == seq_id)
        if seq["status"] != "running":
            return seq
        time.sleep(0.5)
    raise AssertionError("sequence did not finish")


def test_spec_is_validated_and_normalised(tmp_path):
    with TestClient(create_app(settings(tmp_path, blender_python="/nonexistent/python"))) as client:
        caps = client.get("/api/previs").json()
        assert caps["blender"] is False and caps["finish"] is False

        created = client.post("/api/sequences", json=EXAMPLE)
        assert created.status_code == 201
        spec = created.json()["spec"]
        assert spec["fps"] == 8 and spec["resolution"] == [480, 270]  # fixed by the server

        def rejected(change):
            bad = copy.deepcopy(EXAMPLE)
            change(bad)
            return client.post("/api/sequences", json=bad).status_code == 422

        assert rejected(lambda s: s["shots"][0].update(id="../x"))
        assert rejected(lambda s: s["shots"][0].update(seconds=600))
        assert rejected(lambda s: s["shots"].extend(s["shots"] * 3))
        assert rejected(lambda s: s["shots"][1].update(id=s["shots"][0]["id"]))
        assert rejected(lambda s: s["set"][1].pop("size"))
        assert rejected(lambda s: s["set"][0].update(type="script"))
        assert rejected(lambda s: s.update(resolution=[8000, 8000], extra=1))

        seq_id = created.json()["id"]
        assert client.post(f"/api/sequences/{seq_id}/run", json={"stage": "stills"}).status_code == 400  # no Blender
        assert client.post(f"/api/sequences/{seq_id}/run", json={"stage": "final"}).status_code == 400  # no FLUX
        assert client.get(f"/media/sequences/{seq_id}/final.mp4").status_code == 404
        assert client.get(f"/media/sequences/{seq_id}/..%2Fspec.json").status_code == 404
        assert client.delete(f"/api/sequences/{seq_id}").status_code == 204
        assert client.get("/api/sequences").json() == []


def test_sequences_require_sign_in(tmp_path):
    with TestClient(create_app(settings(tmp_path, password="pw"))) as client:
        assert client.get("/api/sequences").status_code == 401
        assert client.get("/api/previs").status_code == 401
        assert client.get("/media/sequences/abc/final.mp4").status_code == 401


@pytest.mark.skipif(not BLENDER, reason="set BLENDER_PYTHON to a Python with bpy to run Blender tests")
def test_framing_check_and_animatic_with_blender(tmp_path):
    with TestClient(create_app(settings(tmp_path))) as client:
        assert client.get("/api/previs").json()["blender"] is True
        seq_id = client.post("/api/sequences", json=small_spec()).json()["id"]

        assert client.post(f"/api/sequences/{seq_id}/run", json={"stage": "stills"}).status_code == 200
        seq = wait_idle(client, seq_id)
        assert seq["status"] == "idle" and seq["has_stills"], seq["error"]
        still = client.get(f"/media/sequences/{seq_id}/still_01.png")
        assert still.status_code == 200 and still.content[:4] == b"\x89PNG"

        assert client.post(f"/api/sequences/{seq_id}/run", json={"stage": "animatic"}).status_code == 200
        seq = wait_idle(client, seq_id)
        assert seq["has_animatic"], seq["error"]
        video = client.get(f"/media/sequences/{seq_id}/animatic.mp4")
        assert video.status_code == 200 and video.content[4:8] == b"ftyp"

        # Editing the shot list clears renders made from the old staging.
        changed = small_spec()
        changed["shots"][0]["lens"] = 35
        updated = client.put(f"/api/sequences/{seq_id}", json=changed).json()
        assert not updated["has_stills"] and not updated["has_animatic"]
        assert client.get(f"/media/sequences/{seq_id}/animatic.mp4").status_code == 404
