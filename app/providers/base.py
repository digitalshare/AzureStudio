"""Shared types for clip providers."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

Progress = Callable[[float, str], None]


class ProviderError(Exception):
    """A failure whose message is safe and useful to show to the user."""


@dataclass(frozen=True)
class ClipRequest:
    prompt: str
    aspect: str  # "16:9" | "9:16" | "1:1"
    seconds: int  # 4 | 8 | 12
    motion: str  # "zoom-in" | "zoom-out" | "pan-right" | "pan-left"


class Provider:
    id: str = ""
    label: str = ""
    description: str = ""
    uses_azure: bool = True

    def available(self) -> bool:
        raise NotImplementedError

    async def generate(self, req: ClipRequest, out: Path, progress: Progress) -> None:
        """Write an MP4 for `req` to `out`, reporting progress in 0..1."""
        raise NotImplementedError


def azure_error(resp: httpx.Response) -> ProviderError:
    """Turn an Azure error response into a readable message."""
    detail = ""
    try:
        body = resp.json()
        err = body.get("error", body) if isinstance(body, dict) else {}
        if isinstance(err, dict):
            detail = err.get("message") or err.get("code") or ""
        elif isinstance(err, str):
            detail = err
    except ValueError:
        detail = resp.text[:300]
    hint = {
        401: "Check AZURE_OPENAI_API_KEY.",
        403: "Your subscription may not have access to this model.",
        404: "Check AZURE_OPENAI_ENDPOINT and the deployment name.",
        429: "Rate limit or quota reached; trial subscriptions have small quotas.",
    }.get(resp.status_code, "")
    text = f"Azure returned {resp.status_code}"
    if detail:
        text += f": {detail}"
    if hint:
        text += f" ({hint})"
    return ProviderError(text)


async def send(client: httpx.AsyncClient, method: str, url: str, **kwargs) -> httpx.Response:
    """Send a request, waiting out 429s a few times; raise ProviderError on failure."""
    for attempt in range(4):
        try:
            resp = await client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Could not reach Azure: {exc.__class__.__name__}: {exc}") from exc
        if resp.status_code == 429 and attempt < 3:
            try:
                wait = float(resp.headers.get("retry-after", ""))
            except ValueError:
                wait = 5.0 * (attempt + 1)
            await asyncio.sleep(min(wait, 60.0))
            continue
        if resp.status_code >= 400:
            raise azure_error(resp)
        return resp
    raise AssertionError("unreachable")
