"""Settings, read from the environment (and a local .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    endpoint: str
    api_key: str
    image_deployment: str
    image_api_version: str
    image_quality: str
    sora_deployment: str
    sora_api_style: str
    daily_clip_limit: int
    data_dir: Path
    password: str = ""
    max_concurrent: int = 2
    blender_python: str = ""
    chat_deployment: str = ""

    @property
    def has_azure(self) -> bool:
        return bool(self.endpoint and self.api_key)


def load_settings() -> Settings:
    env = os.environ.get
    return Settings(
        endpoint=env("AZURE_OPENAI_ENDPOINT", "").strip().rstrip("/"),
        api_key=env("AZURE_OPENAI_API_KEY", "").strip(),
        image_deployment=env("AZURE_IMAGE_DEPLOYMENT", "").strip(),
        image_api_version=env("AZURE_IMAGE_API_VERSION", "2025-04-01-preview").strip(),
        image_quality=env("AZURE_IMAGE_QUALITY", "medium").strip(),
        sora_deployment=env("AZURE_SORA_DEPLOYMENT", "").strip(),
        sora_api_style=env("AZURE_SORA_API_STYLE", "auto").strip().lower(),
        daily_clip_limit=int(env("DAILY_CLIP_LIMIT", "20") or 0),
        data_dir=Path(env("DATA_DIR", "data")),
        password=env("STUDIO_PASSWORD", ""),
        blender_python=env("BLENDER_PYTHON", "").strip(),
        chat_deployment=env("AZURE_CHAT_DEPLOYMENT", "").strip(),
        max_concurrent=max(1, int(env("MAX_CONCURRENT_CLIPS", "2") or 2)),
    )
