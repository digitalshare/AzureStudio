import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.draft import Draft, compile_draft
from app.main import create_app
from app.providers.base import ProviderError
from app.sequences import Spec
from app.writer import Writer

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"draft_{name}.json").read_text())


def settings(tmp_path: Path, **over) -> Settings:
    base = dict(
        endpoint="https://res.example", api_key="k", image_deployment="FLUX.2-pro",
        image_api_version="preview", image_quality="low", sora_deployment="", sora_api_style="auto",
        daily_clip_limit=0, data_dir=tmp_path, chat_deployment="gpt-5.4-mini",
    )
    return Settings(**{**base, **over})


def chat_reply(content: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


@pytest.mark.parametrize("name", ["lighthouse", "cabin"])
def test_examples_compile_to_valid_shot_lists(name):
    spec = compile_draft(Draft.model_validate(load(name)))
    Spec.model_validate(spec)
    assert len(spec["shots"]) == 3
    assert spec["set"][0]["type"] in ("sea", "ground")


def test_pieces_stand_on_what_they_are_on():
    spec = compile_draft(Draft.model_validate(load("lighthouse")))
    tower = next(i for i in spec["set"] if i["type"] == "tower")
    assert tower["at"] == [4.0, 2.0, 16.0]  # cliff top, at the offset


def test_wide_shot_of_a_cliff_frames_what_stands_on_it():
    spec = compile_draft(Draft.model_validate(load("lighthouse")))
    first = spec["shots"][0]
    # Looks at the middle of the cliff plus the lighthouse, not just the rock.
    assert first["look_from"][2] > 8


def test_cameras_stay_out_of_solid_pieces_and_above_ground():
    draft = load("cabin")
    # A traveller pressed against the cabin wall, seen from the cabin's side.
    draft["set"][-1]["at"] = [0, 3.6]
    draft["shots"][1].update(subject="traveller", size="close", camera_from="south")
    spec = compile_draft(Draft.model_validate(draft))
    cabin = next(i for i in spec["set"] if i["type"] == "house")
    for shot in spec["shots"]:
        for point in (shot["from"], shot["to"]):
            assert point[2] >= 1.2
            inside = (abs(point[0] - cabin["at"][0]) < cabin["size"][0] / 2
                      and abs(point[1] - cabin["at"][1]) < cabin["size"][1] / 2
                      and point[2] < cabin["size"][2] * 1.6)
            assert not inside, shot


def test_camera_from_names_the_side_the_camera_stands_on():
    draft = load("cabin")
    draft["shots"][2].update(camera_from="east", move="static", angle="eye")
    shot = compile_draft(Draft.model_validate(draft))["shots"][2]
    assert shot["from"][0] > 5 and abs(shot["from"][1]) < 1


@pytest.mark.parametrize("change, message", [
    (lambda d: d["shots"][0].update(subject="moon"), "unknown subject"),
    (lambda d: d["set"][1].update(on="rock1"), "only stand on a cliff or box"),
    (lambda d: d["set"][1].update(at=[1, 1]), "exactly one of"),
    (lambda d: d["set"].append(dict(d["set"][0])), "unique"),
])
def test_bad_drafts_are_explained(change, message):
    draft = load("lighthouse")
    change(draft)
    with pytest.raises(ValidationError, match=message):
        Draft.model_validate(draft)


async def test_writer_returns_a_checked_shot_list(tmp_path):
    seen = []

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        seen.append(body)
        assert request.url.path == "/openai/v1/chat/completions"
        assert request.headers["api-key"] == "k"
        return httpx.Response(200, json=chat_reply("```json\n" + json.dumps(load("cabin")) + "\n```"))

    spec = await Writer(settings(tmp_path), httpx.MockTransport(handler)).draft("a cabin in the woods")
    assert spec["title"] == "Cabin in the pines"
    assert seen[0]["model"] == "gpt-5.4-mini"
    assert seen[0]["response_format"] == {"type": "json_object"}
    assert "a cabin in the woods" in seen[0]["messages"][-1]["content"]


async def test_writer_sends_problems_back_for_a_fix(tmp_path):
    bad = load("cabin")
    bad["shots"][0]["subject"] = "barn"
    replies = iter([json.dumps(bad), json.dumps(load("cabin"))])
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=chat_reply(next(replies)))

    spec = await Writer(settings(tmp_path), httpx.MockTransport(handler)).draft("cabin")
    assert spec["title"] == "Cabin in the pines"
    assert len(seen) == 2
    assert "unknown subject 'barn'" in seen[1]["messages"][-1]["content"]


async def test_writer_retries_without_optional_settings_on_400(tmp_path):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "unsupported parameter"}})
        return httpx.Response(200, json=chat_reply(json.dumps(load("cabin"))))

    await Writer(settings(tmp_path), httpx.MockTransport(handler)).draft("cabin")
    assert "response_format" not in seen[-1] and "reasoning_effort" not in seen[-1]


async def test_writer_gives_up_after_three_bad_drafts(tmp_path):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=chat_reply("no json here")))
    with pytest.raises(ProviderError, match="no JSON object"):
        await Writer(settings(tmp_path), transport).draft("cabin")


def test_draft_route(tmp_path):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=chat_reply(json.dumps(load("cabin")))))
    app = create_app(settings(tmp_path), writer=Writer(settings(tmp_path), transport))
    with TestClient(app) as client:
        assert client.get("/api/previs").json()["draft"] is True
        res = client.post("/api/draft", json={"idea": "a cabin at night"})
        assert res.status_code == 200
        assert client.post("/api/sequences", json=res.json()).status_code == 201
        assert client.post("/api/draft", json={"idea": "x"}).status_code == 422


def test_draft_route_without_a_chat_model(tmp_path):
    app = create_app(settings(tmp_path, chat_deployment=""))
    with TestClient(app) as client:
        assert client.get("/api/previs").json()["draft"] is False
        res = client.post("/api/draft", json={"idea": "a cabin at night"})
        assert res.status_code == 400 and "add-chat-model.sh" in res.json()["detail"]
