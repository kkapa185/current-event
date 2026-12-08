"""Gemini over REST, rotating through GEMINI_API_KEYS (the same keys yt_steam uses). Research uses
Google Search grounding."""

from __future__ import annotations

from typing import Any

import requests

from explainer import config
from explainer.llm.base import Provider, ProviderError
from explainer.llm.jsonutil import extract_json

_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiAPI(Provider):
    name = "gemini"
    can_search = True

    def available(self) -> bool:
        return bool(config.GEMINI_API_KEYS)

    def _call(self, system: str, user: str, *, json_mode: bool, search: bool, max_tokens: int) -> str:
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        if json_mode and not search:
            body["generationConfig"]["responseMimeType"] = "application/json"
        if search:
            body["tools"] = [{"google_search": {}}]
        last = "no keys"
        for key in config.GEMINI_API_KEYS:
            try:
                r = requests.post(_URL.format(model=config.GEMINI_MODEL), params={"key": key},
                                  json=body, timeout=600)
            except requests.RequestException as exc:
                last = str(exc)
                continue
            if r.status_code in (429, 403, 503):
                last = f"HTTP {r.status_code}"
                continue
            if r.status_code != 200:
                raise ProviderError(f"gemini HTTP {r.status_code}: {r.text[:300]}")
            data = r.json()
            try:
                parts = data["candidates"][0]["content"]["parts"]
            except (KeyError, IndexError) as exc:
                raise ProviderError(f"gemini empty answer: {str(data)[:300]}") from exc
            return "".join(p.get("text", "") for p in parts)
        raise ProviderError(f"gemini unavailable: {last}")

    def text(self, system: str, user: str, *, max_tokens: int = 32000, effort: str | None = None) -> str:
        return self._call(system, user, json_mode=False, search=False, max_tokens=max_tokens)

    def json(self, system: str, user: str, schema: dict, *, max_tokens: int = 32000,
             effort: str | None = None) -> Any:
        prompt = f"{user}\n\nAnswer with JSON matching this schema:\n{schema}"
        return extract_json(self._call(system, prompt, json_mode=True, search=False, max_tokens=max_tokens))

    def research(self, system: str, user: str, schema: dict, *, max_searches: int = 30,
                 effort: str | None = None) -> Any:
        prompt = f"{user}\n\nEnd with the JSON answer in a ```json block matching this schema:\n{schema}"
        return extract_json(self._call(system, prompt, json_mode=False, search=True, max_tokens=60000))
