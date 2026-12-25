"""Draft a shot list from a short idea with a chat model on Azure."""
from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
from pydantic import ValidationError

from .config import Settings
from .draft import Draft, compile_draft
from .providers.base import ProviderError, send
from .sequences import Spec
from .studio import StudioError

EXAMPLE = (Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "draft_lighthouse.json")
ATTEMPTS = 3

INSTRUCTIONS = """You are the director of photography for a short film studio. Turn the user's idea into a
draft for a short sequence of shots. The studio builds the set from simple 3D shapes, works out
every camera position itself, renders a previs, and then an image model paints each shot from
its prompt. Reply with one JSON object only, no other text.

THE DRAFT
{
  "title": short title,
  "base": "sea" or "ground" (the flat surface everything stands on, at height 0),
  "base_color": optional [r, g, b], each 0..1,
  "time_of_day": "dawn" | "day" | "golden-hour" | "dusk" | "night" | "overcast",
  "set": [ pieces ],
  "shots": [ shots ]
}

SET PIECES (metres; x points east, y points north, z up)
Each piece: {"id": short unique id, "type": ..., "label": what it really is, in a few words,
  then EITHER "at": [x, y] to stand on the base, OR "on": id of a cliff or box to stand on top of it,
  with optional "offset": [dx, dy] from that piece's centre; plus the size fields of its type and an
  optional "color": [r, g, b]}
  cliff     raised rocky block. "size": [width, depth, height]. Also hills, plateaus, rooftops.
  box       plain block. "size": [width, depth, height]. Buildings, walls, cars, crates, tables.
  house     block with a pitched roof. "size": [width, depth, wall height]. Cottages, cabins, barns.
  tower     tall white tower with a glowing lantern on top. "radius", "height". Lighthouses, beacons.
  cylinder  plain upright cylinder. "radius", "height". Silos, columns, tanks, chimneys, tree stumps.
  tree      conifer. "height".
  rock      boulder. "size": its radius.
  figure    standing person. "height" (about 1.8).
Only these types exist: represent anything else with the closest shape and say what it really is in
"label" (for example a box labelled "red double-decker bus"). Labels are shown to the image model,
so make them concrete. Use realistic sizes. Keep the action within about 60 m of [0, 0], put the
main subject near [0, 0], and leave space between pieces. Use 3 to 15 pieces.

SHOTS
Each shot: {
  "name": a few words,
  "seconds": 1 to 6,
  "subject": id of the set piece the shot is about (a cliff or box includes what stands on it),
  "size": "extreme-wide" | "wide" | "medium" | "close",
  "angle": "eye" | "low" | "high" | "aerial",
  "camera_from": the compass side of the subject where the camera stands, looking at it:
     "south" | "south-east" | "east" | "north-east" | "north" | "north-west" | "west" | "south-west"
     (a camera south of a subject sees whatever lies north of it in the background),
  "move": "static" | "push-in" | "pull-out" | "crane-up" | "crane-down" | "truck-left" |
          "truck-right" | "orbit-left" | "orbit-right",
  "lens": optional focal length in mm (14 to 135); leave it out to match the shot size,
  "prompt": one or two vivid sentences for the image model describing exactly what this frame
     shows: subject, setting, light, mood, camera angle. Keep the world, time of day and style
     consistent across shots.
}
Use 2 to 6 shots, at most 8, and vary the shot sizes like an editor would. Default to 3 to 4
seconds a shot.

EXAMPLE, for "a lighthouse on a sea cliff at dusk":
"""


def _example() -> str:
    try:
        return json.dumps(json.loads(EXAMPLE.read_text()), separators=(",", ":"))
    except (OSError, ValueError):
        return "{}"


def _problems(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        lines = []
        for err in exc.errors()[:8]:
            where = ".".join(str(p) for p in err["loc"])
            lines.append(f"- {where}: {err['msg'].removeprefix('Value error, ')}" if where else f"- {err['msg']}")
        return "\n".join(lines)
    return f"- {exc}"


def _json_object(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("the reply contained no JSON object")
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"the JSON is malformed ({exc.msg} at character {exc.pos})") from exc
    if not isinstance(data, dict):
        raise ValueError("the reply must be a JSON object")
    return data


class Writer:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self.transport = transport

    def available(self) -> bool:
        return self.s.has_azure and bool(self.s.chat_deployment)

    async def _chat(self, client: httpx.AsyncClient, messages: list[dict]) -> str:
        model = self.s.chat_deployment
        body: dict = {"model": model, "messages": messages, "response_format": {"type": "json_object"}}
        if re.match(r"(gpt-5|o\d)", model, re.I):
            body["reasoning_effort"] = "low"
        url = f"{self.s.endpoint}/openai/v1/chat/completions"
        try:
            resp = await send(client, "POST", url, json=body)
        except ProviderError as exc:
            # Not every model takes the optional settings; retry with just the essentials.
            if "returned 400" not in str(exc):
                raise
            resp = await send(client, "POST", url, json={"model": model, "messages": messages})
        try:
            content = resp.json()["choices"][0]["message"].get("content")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError("The chat model returned an unexpected reply.") from exc
        if not content:
            raise ProviderError("The chat model returned an empty reply (it may have declined the idea).")
        return content

    async def draft(self, idea: str) -> dict:
        """A validated shot list (title, light, set, shots) for the idea."""
        if not self.available():
            raise StudioError("Drafting needs a chat model. Run infra/add-chat-model.sh to deploy one.")
        messages = [
            {"role": "system", "content": INSTRUCTIONS + _example()},
            {"role": "user", "content": f"Idea: {idea}"},
        ]
        last = ""
        async with httpx.AsyncClient(timeout=180, headers={"api-key": self.s.api_key}, transport=self.transport) as client:
            for _ in range(ATTEMPTS):
                reply = await self._chat(client, messages)
                try:
                    spec = compile_draft(Draft.model_validate(_json_object(reply)))
                    Spec.model_validate(spec)
                    return spec
                except ValueError as exc:  # includes pydantic's ValidationError
                    last = _problems(exc)
                    messages += [
                        {"role": "assistant", "content": reply},
                        {"role": "user", "content": f"That draft has problems:\n{last}\nReply with the corrected JSON object only."},
                    ]
        raise ProviderError(f"The chat model could not produce a usable shot list. Last problems:\n{last}")
