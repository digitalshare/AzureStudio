from __future__ import annotations

from ..config import Settings
from .base import ClipRequest, Provider, ProviderError
from .demo import DemoProvider
from .image import AnimatedImageProvider
from .sora import SoraProvider

__all__ = ["ClipRequest", "Provider", "ProviderError", "build_providers"]


def build_providers(settings: Settings) -> dict[str, Provider]:
    providers = [AnimatedImageProvider(settings), SoraProvider(settings), DemoProvider()]
    return {p.id: p for p in providers}
