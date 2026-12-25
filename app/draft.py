"""Turn a draft written in film terms into a shot list Blender can stage.

A language model is good at deciding *what* a film shows (a wide shot from the
left, a slow crane up on the lighthouse) and poor at the 3D arithmetic behind
it. So the model writes a Draft: set pieces placed roughly, often on top of one
another, and shots described by subject, shot size, angle, side and camera move.
compile_draft() works out every position, lens and camera path from that.
"""
from __future__ import annotations

import math
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

Vec = tuple[float, float, float]

# ---------------------------------------------------------------- the draft --

PIECE_TYPES = ("cliff", "box", "rock", "tower", "cylinder", "house", "tree", "figure")


class Piece(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(min_length=1, max_length=40)
    type: Literal["cliff", "box", "rock", "tower", "cylinder", "house", "tree", "figure"]
    label: str = Field(min_length=1, max_length=80)
    at: Optional[tuple[float, float]] = None  # ground position (x, y), metres
    on: Optional[str] = None  # id of a cliff or box to stand on
    offset: tuple[float, float] = (0.0, 0.0)  # from the centre of what it stands on
    size: Optional[float | tuple[float, float, float]] = None
    radius: Optional[float] = Field(default=None, gt=0, le=100)
    height: Optional[float] = Field(default=None, gt=0, le=300)
    color: Optional[tuple[float, float, float]] = None

    @model_validator(mode="after")
    def check(self):
        if (self.at is None) == (self.on is None):
            raise ValueError(f"piece '{self.id}' needs exactly one of 'at' or 'on'")
        needs = {
            "cliff": ("size",), "box": ("size",), "house": ("size",), "rock": ("size",),
            "tower": ("radius", "height"), "cylinder": ("radius", "height"),
            "tree": ("height",), "figure": ("height",),
        }[self.type]
        for name in needs:
            if getattr(self, name) is None:
                raise ValueError(f"piece '{self.id}' ({self.type}) needs '{name}'")
        if self.type in ("cliff", "box", "house") and not isinstance(self.size, tuple):
            raise ValueError(f"piece '{self.id}' needs 'size' as [width, depth, height]")
        if self.type == "rock" and isinstance(self.size, tuple):
            raise ValueError(f"piece '{self.id}' (rock) needs 'size' as one number (its radius)")
        return self


class DraftShot(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(min_length=1, max_length=80)
    seconds: int = Field(ge=1, le=6)
    subject: str
    size: Literal["extreme-wide", "wide", "medium", "close"]
    angle: Literal["eye", "low", "high", "aerial"] = "eye"
    camera_from: Literal["south", "south-east", "east", "north-east", "north", "north-west", "west", "south-west"] = "south"
    move: Literal["static", "push-in", "pull-out", "crane-up", "crane-down",
                  "truck-left", "truck-right", "orbit-left", "orbit-right"] = "static"
    lens: Optional[float] = Field(default=None, ge=14, le=135)
    prompt: str = Field(min_length=10, max_length=600)


class Draft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(min_length=1, max_length=80)
    base: Literal["sea", "ground"]
    base_color: Optional[tuple[float, float, float]] = None
    time_of_day: Literal["dawn", "day", "golden-hour", "dusk", "night", "overcast"]
    set: list[Piece] = Field(min_length=1, max_length=30)
    shots: list[DraftShot] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def check(self):
        ids = [p.id for p in self.set]
        if len(set(ids)) != len(ids):
            raise ValueError("set piece ids must be unique")
        by_id = {p.id: p for p in self.set}
        for p in self.set:
            if p.on is not None:
                support = by_id.get(p.on)
                if support is None:
                    raise ValueError(f"piece '{p.id}' stands on unknown piece '{p.on}'")
                if support.type not in ("cliff", "box"):
                    raise ValueError(f"piece '{p.id}' can only stand on a cliff or box, not a {support.type}")
        for shot in self.shots:
            if shot.subject not in by_id:
                raise ValueError(f"shot '{shot.name}' has unknown subject '{shot.subject}'")
        return self


# --------------------------------------------------------------- the presets --

LIGHT = {
    "dawn": dict(sun_elevation=8, sun_azimuth=100, sun_strength=2.5, sky=[0.35, 0.42, 0.6], horizon=[1.0, 0.7, 0.55]),
    "day": dict(sun_elevation=55, sun_azimuth=200, sun_strength=4.0, sky=[0.25, 0.45, 0.85], horizon=[0.75, 0.85, 0.95]),
    "golden-hour": dict(sun_elevation=12, sun_azimuth=250, sun_strength=3.5, sky=[0.3, 0.4, 0.65], horizon=[1.0, 0.65, 0.3]),
    "dusk": dict(sun_elevation=6, sun_azimuth=250, sun_strength=3.0, sky=[0.16, 0.22, 0.42], horizon=[0.95, 0.45, 0.2]),
    "night": dict(sun_elevation=30, sun_azimuth=300, sun_strength=0.35, sky=[0.02, 0.03, 0.07], horizon=[0.25, 0.3, 0.45]),
    "overcast": dict(sun_elevation=40, sun_azimuth=200, sun_strength=1.2, sky=[0.55, 0.58, 0.62], horizon=[0.7, 0.72, 0.75]),
}
COLOR = {
    "sea": [0.05, 0.12, 0.2], "ground": [0.25, 0.3, 0.18], "cliff": [0.22, 0.2, 0.17], "box": [0.5, 0.5, 0.52],
    "rock": [0.15, 0.14, 0.13], "tower": [0.9, 0.88, 0.82], "cylinder": [0.6, 0.6, 0.6],
    "house": [0.8, 0.78, 0.72], "tree": [0.12, 0.3, 0.12], "figure": [0.7, 0.15, 0.1],
}
LENS = {"extreme-wide": 20, "wide": 24, "medium": 35, "close": 50}
FILL = {"extreme-wide": 0.22, "wide": 0.5, "medium": 0.7, "close": 1.3}  # subject size / frame size
ELEVATION = {"eye": 3, "low": -12, "high": 25, "aerial": 50}  # degrees above the subject
COMPASS = {  # where the camera stands, as an angle from east (+x); north is +y
    "east": 0, "north-east": 45, "north": 90, "north-west": 135,
    "west": 180, "south-west": -135, "south": -90, "south-east": -45,
}
MOTION = {  # the 2D move used when a finished key frame is animated
    "static": "zoom-in", "push-in": "zoom-in", "pull-out": "zoom-out", "crane-up": "zoom-in",
    "crane-down": "zoom-out", "truck-left": "pan-left", "truck-right": "pan-right",
    "orbit-left": "pan-left", "orbit-right": "pan-right",
}
MIN_CAMERA_HEIGHT = 1.2
SENSOR = 36.0  # Blender's default sensor width, mm; frames are 16:9


# ---------------------------------------------------------- the compilation --

def _r(v: float) -> float:
    return round(v, 2)


def _vec(v) -> list[float]:
    return [_r(c) for c in v]


def _place(pieces: list[Piece]) -> dict[str, dict]:
    """Absolute base position, footprint and height of every piece."""
    by_id = {p.id: p for p in pieces}
    placed: dict[str, dict] = {}

    def resolve(p: Piece, depth: int = 0) -> dict:
        if p.id in placed:
            return placed[p.id]
        if depth > len(pieces):
            raise ValueError(f"pieces stand on each other in a loop at '{p.id}'")
        if p.on is not None:
            support = resolve(by_id[p.on], depth + 1)
            sx, sy, _ = support["box"]
            dx = max(-sx / 2, min(sx / 2, p.offset[0]))
            dy = max(-sy / 2, min(sy / 2, p.offset[1]))
            base = (support["base"][0] + dx, support["base"][1] + dy, support["base"][2] + support["box"][2])
        else:
            base = (p.at[0], p.at[1], 0.0)
        if p.type in ("cliff", "box", "house"):
            w, d, h = p.size
            box = (w, d, h * (1.6 if p.type == "house" else 1.0))
        elif p.type == "rock":
            box = (p.size * 2, p.size * 2, p.size * 1.25)
        elif p.type == "tower":
            box = (p.radius * 2, p.radius * 2, p.height + 3.3)  # gallery, lantern and cap
        elif p.type == "cylinder":
            box = (p.radius * 2, p.radius * 2, p.height)
        elif p.type == "tree":
            box = (p.height * 0.56, p.height * 0.56, p.height)
        else:  # figure
            box = (p.height * 0.3, p.height * 0.3, p.height)
        placed[p.id] = {"piece": p, "base": base, "box": box}
        return placed[p.id]

    for p in pieces:
        resolve(p)
    # A piece's group is itself plus everything standing on it, so framing a
    # cliff also frames the lighthouse on top of it.
    for info in placed.values():
        (x, y, z), (w, d, h) = info["base"], info["box"]
        info["bounds"] = [x - w / 2, y - d / 2, z, x + w / 2, y + d / 2, z + h]
    for info in placed.values():
        support = info["piece"].on
        while support is not None:
            group, own = placed[support]["bounds"], info["bounds"]
            placed[support]["bounds"] = [min(group[i], own[i]) for i in range(3)] + [max(group[i], own[i]) for i in range(3, 6)]
            support = by_id[support].on
    return placed


def _set_item(info: dict) -> dict:
    p: Piece = info["piece"]
    item: dict = {"type": p.type, "label": p.label, "at": _vec(info["base"]), "color": list(p.color or COLOR[p.type])}
    if p.type in ("cliff", "box", "house"):
        item["size"] = _vec(p.size)
    elif p.type == "rock":
        item["size"] = _r(p.size)
    if p.type in ("tower", "cylinder"):
        item["radius"], item["height"] = _r(p.radius), _r(p.height)
    if p.type in ("tree", "figure"):
        item["height"] = _r(p.height)
    if p.type == "tower":
        item["lamp"] = [1.0, 0.62, 0.2]
    if p.type == "house":
        item["roof"] = [0.35, 0.12, 0.1]
    if p.type in ("cliff", "rock"):
        item["seed"] = sum(map(ord, p.id)) % 1000
    return item


def _inside(point, solids) -> Optional[dict]:
    for s in solids:
        (bx, by, bz), (w, d, h) = s["base"], s["box"]
        margin = 1.0
        if abs(point[0] - bx) < w / 2 + margin and abs(point[1] - by) < d / 2 + margin and bz - margin < point[2] < bz + h + margin:
            return s
    return None


def _camera(shot: DraftShot, subject: dict, solids: list[dict]) -> dict:
    """Camera start, end and look-at points for one shot."""
    p: Piece = subject["piece"]
    lens = shot.lens or LENS[shot.size]
    if shot.size == "close" and p.type in ("tower", "figure", "tree"):
        (bx, by, bz), (w, d, h) = subject["base"], subject["box"]
        target = (bx, by, bz + h * 0.85)  # the lantern, the face, the crown
        w, h = w * 1.5, h * 0.35
    else:
        x0, y0, z0, x1, y1, z1 = subject["bounds"]
        w, d, h = x1 - x0, y1 - y0, z1 - z0
        target = ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)
    half_h = math.atan(SENSOR / 2 / lens)
    half_v = math.atan(SENSOR * 9 / 16 / 2 / lens)
    fill = FILL[shot.size]
    distance = max(max(w, d) / (fill * 2 * math.tan(half_h)), h / (fill * 2 * math.tan(half_v)), 4.0)
    az = math.radians(COMPASS[shot.camera_from])
    el = math.radians(ELEVATION[shot.angle])

    def at(dist: float, azimuth: float, lift: float = 0.0, slide: float = 0.0):
        right = (-math.sin(azimuth), math.cos(azimuth))
        x = target[0] + dist * math.cos(el) * math.cos(azimuth) + slide * right[0]
        y = target[1] + dist * math.cos(el) * math.sin(azimuth) + slide * right[1]
        z = max(MIN_CAMERA_HEIGHT, target[2] + dist * math.sin(el) + lift)
        return [x, y, z]

    move, look_end = shot.move, list(target)
    if move == "push-in":
        start, end = at(distance * 1.3, az), at(distance * 0.8, az)
    elif move == "pull-out":
        start, end = at(distance * 0.8, az), at(distance * 1.3, az)
    elif move in ("crane-up", "crane-down"):
        low, high = at(distance, az, lift=-0.3 * distance), at(distance, az, lift=0.35 * distance)
        start, end = (low, high) if move == "crane-up" else (high, low)
        look_end[2] += 0.1 * h if move == "crane-up" else -0.1 * h
    elif move in ("truck-left", "truck-right"):
        sign = 1 if move == "truck-right" else -1
        start, end = at(distance, az, slide=-0.2 * distance * sign), at(distance, az, slide=0.2 * distance * sign)
    elif move in ("orbit-left", "orbit-right"):
        sign = 1 if move == "orbit-right" else -1
        start, end = at(distance, az - sign * math.radians(15)), at(distance, az + sign * math.radians(15))
    else:
        start = end = at(distance, az)

    # Back the camera out of any solid set piece it would start or end inside.
    for point in (start, end):
        for _ in range(12):
            hit = _inside(point, [s for s in solids if s is not subject])
            if hit is None:
                break
            point[0] += (point[0] - target[0]) * 0.15
            point[1] += (point[1] - target[1]) * 0.15
            point[2] = max(point[2], hit["base"][2] + hit["box"][2] + 1.5)

    return {"lens": _r(lens), "from": _vec(start), "to": _vec(end), "look_from": _vec(target), "look_to": _vec(look_end)}


def compile_draft(draft: Draft) -> dict:
    """The full shot list (title, light, set, shots) for a Draft."""
    placed = _place(draft.set)
    base = {"type": draft.base, "size": 800, "color": list(draft.base_color or COLOR[draft.base])}
    items = [base] + [_set_item(info) for info in placed.values()]
    solids = [info for info in placed.values() if info["piece"].type in ("cliff", "box", "house")]
    shots = []
    for n, shot in enumerate(draft.shots, 1):
        camera = _camera(shot, placed[shot.subject], solids)
        shots.append({
            "id": f"{n:02d}", "name": shot.name, "seconds": shot.seconds, **camera,
            "prompt": shot.prompt, "motion": MOTION[shot.move],
        })
    return {"title": draft.title, "light": dict(LIGHT[draft.time_of_day]), "set": items, "shots": shots}
