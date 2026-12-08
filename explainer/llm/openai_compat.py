"""Any OpenAI-style chat completions endpoint (Groq, a local server, ...), text only."""

from __future__ import annotations

from typing import Any

import requests

from explainer import config
from explainer.llm.base import Provider, ProviderError
from explainer.llm.jsonutil import extract_json


class OpenAICompat(Provider):
    name = "openai_compat"

    def available(self) -> bool:
        return bool(config.OPENAI_COMPAT_BASE_URL and config.OPENAI_COMPAT_MODEL)

    def _call(self, system: str, user: str, *, json_mode: bool, max_tokens: int) -> str:
        body: dict[str, Any] = {
            "model": config.OPENAI_COMPAT_MODEL,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {config.OPENAI_COMPAT_API_KEY}"} if config.OPENAI_COMPAT_API_KEY else {}
        try:
            r = requests.post(config.OPENAI_COMPAT_BASE_URL.rstrip("/") + "/chat/completions",
                              json=body, headers=headers, timeout=600)
        except requests.RequestException as exc:
            raise ProviderError(f"openai_compat: {exc}") from exc
        if r.status_code != 200:
            raise ProviderError(f"openai_compat HTTP {r.status_code}: {r.text[:300]}")
        return r.json()["choices"][0]["message"]["content"]

    def text(self, system: str, user: str, *, max_tokens: int = 8000, effort: str | None = None) -> str:
        return self._call(system, user, json_mode=False, max_tokens=max_tokens)

    def json(self, system: str, user: str, schema: dict, *, max_tokens: int = 8000,
             effort: str | None = None) -> Any:
        prompt = f"{user}\n\nAnswer with JSON matching this schema:\n{schema}"
        return extract_json(self._call(system, prompt, json_mode=True, max_tokens=max_tokens))
