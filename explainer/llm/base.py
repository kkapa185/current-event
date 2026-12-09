"""The provider interface every LLM backend implements."""

from __future__ import annotations

from typing import Any


class ProviderError(RuntimeError):
    """The provider could not answer (unavailable, quota, refusal, bad output)."""


class Provider:
    name = "base"
    can_search = False  # True when the provider can search and read the web by itself

    def available(self) -> bool:
        raise NotImplementedError

    def text(self, system: str, user: str, *, max_tokens: int = 32000, effort: str | None = None) -> str:
        raise NotImplementedError

    def json(self, system: str, user: str, schema: dict, *, max_tokens: int = 32000,
             effort: str | None = None) -> Any:
        raise NotImplementedError

    def research(self, system: str, user: str, schema: dict, *, max_searches: int = 30,
                 effort: str | None = None) -> Any:
        """Search the web as needed and answer with JSON matching `schema`."""
        raise ProviderError(f"{self.name} cannot search the web")

    can_see = False  # True when the provider can look at images

    def vision_json(self, system: str, user: str, images: list, schema: dict, *,
                    effort: str | None = None) -> Any:
        """Look at the image files `images` (paths) and answer with JSON matching `schema`."""
        raise ProviderError(f"{self.name} cannot look at images")
