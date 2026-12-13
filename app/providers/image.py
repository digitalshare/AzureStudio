"""Animated image mode: Azure image generation + local pan/zoom."""
from __future__ import annotations

import base64
from pathlib import Path

import httpx

from ..config import Settings
from .animate import animate_image
from .base import ClipRequest, Progress, Provider, ProviderError, send

GPT_IMAGE_SIZE = {"16:9": "1536x1024", "9:16": "1024x1536", "1:1": "1024x1024"}
DALLE_SIZE = {"16:9": "1792x1024", "9:16": "1024x1792", "1:1": "1024x1024"}
FLUX_SIZE = {"16:9": (1536, 864), "9:16": (864, 1536), "1:1": (1024, 1024)}
# FLUX models are served on a Black Forest Labs route rather than the OpenAI one.
FLUX_ROUTE = {
    "flux.2-pro": "flux-2-pro",
    "flux.2-flex": "flux-2-flex",
    "flux-1.1-pro": "flux-pro-1.1",
    "flux.1-kontext-pro": "flux-kontext-pro",
}


class AnimatedImageProvider(Provider):
    id = "image"
    label = "Animated image"
    description = "One AI image, brought to life with camera motion. Cheapest on trial credit."

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self.transport = transport

    def available(self) -> bool:
        return self.s.has_azure and bool(self.s.image_deployment)

    async def generate(self, req: ClipRequest, out: Path, progress: Progress) -> None:
        progress(0.05, "Generating image")
        prompt = f"Cinematic film still, {req.prompt}"
        name = self.s.image_deployment.lower()
        if name.startswith("flux"):
            if name not in FLUX_ROUTE:
                raise ProviderError(f"Unknown FLUX model '{self.s.image_deployment}'. Name the deployment after its model.")
            width, height = FLUX_SIZE[req.aspect]
            url = f"{self.s.endpoint}/providers/blackforestlabs/v1/{FLUX_ROUTE[name]}"
            params = {"api-version": "preview"}
            body: dict = {"prompt": prompt, "width": width, "height": height,
                          "output_format": "png", "model": self.s.image_deployment}
        else:
            dalle = "dall-e" in name
            url = f"{self.s.endpoint}/openai/deployments/{self.s.image_deployment}/images/generations"
            params = {"api-version": self.s.image_api_version}
            body = {"prompt": prompt, "n": 1, "size": (DALLE_SIZE if dalle else GPT_IMAGE_SIZE)[req.aspect]}
            if dalle:
                body["response_format"] = "b64_json"
            else:
                body["quality"] = self.s.image_quality
        async with httpx.AsyncClient(timeout=300, transport=self.transport) as client:
            resp = await send(
                client, "POST", url,
                params=params,
                headers={"api-key": self.s.api_key},
                json=body,
            )
            try:
                item = resp.json()["data"][0]
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise ProviderError("Azure returned no image.") from exc
            if item.get("b64_json"):
                data = base64.b64decode(item["b64_json"])
            elif item.get("url"):
                data = (await send(client, "GET", item["url"])).content
            else:
                raise ProviderError("Azure returned no image.")

        image = out.with_suffix(".png")
        image.write_bytes(data)
        try:
            progress(0.7, "Animating")
            await animate_image(image, out, req.aspect, req.seconds, req.motion)
        finally:
            image.unlink(missing_ok=True)
