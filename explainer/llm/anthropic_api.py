"""Claude through the Anthropic Python SDK, with the server-side web search and web fetch tools
for research. Credentials: ANTHROPIC_API_KEY, or a profile from `ant auth login`."""

from __future__ import annotations

import os
from typing import Any

from explainer import config
from explainer.llm.base import Provider, ProviderError
from explainer.llm.jsonutil import extract_json, strictify

# On a refusal the API re-runs the request on a fallback model it picks (opt-in, beta).
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicAPI(Provider):
    name = "anthropic"
    can_search = True
    can_see = True

    def __init__(self) -> None:
        self._client = None

    def available(self) -> bool:
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return False
        has_env = any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"))
        return has_env or os.path.isdir(os.path.expanduser("~/.config/anthropic"))

    @property
    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic(max_retries=3)
        return self._client

    def _create(self, *, system: str, messages: list, max_tokens: int, effort: str | None,
                tools: list | None = None, fmt: dict | None = None):
        import anthropic
        output_config: dict[str, Any] = {"effort": effort or config.ANTHROPIC_EFFORT}
        if fmt is not None:
            output_config["format"] = fmt
        kwargs: dict[str, Any] = dict(
            model=config.ANTHROPIC_MODEL, max_tokens=max_tokens, system=system,
            messages=messages, thinking={"type": "adaptive"}, output_config=output_config,
            betas=[_FALLBACK_BETA], extra_body={"fallbacks": "default"},
        )
        if tools:
            kwargs["tools"] = tools
        try:
            with self.client.beta.messages.stream(**kwargs) as stream:
                msg = stream.get_final_message()
        except anthropic.BadRequestError as exc:
            raise ProviderError(f"anthropic bad request: {exc.message}") from exc
        except anthropic.AuthenticationError as exc:
            raise ProviderError("anthropic authentication failed") from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError("anthropic rate limited") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"anthropic API error {exc.status_code}") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError("anthropic connection error") from exc
        if msg.stop_reason == "refusal":
            raise ProviderError("anthropic refused the request")
        return msg

    @staticmethod
    def _text_of(msg) -> str:
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()

    def text(self, system: str, user: str, *, max_tokens: int = 32000, effort: str | None = None) -> str:
        msg = self._create(system=system, messages=[{"role": "user", "content": user}],
                           max_tokens=max_tokens, effort=effort)
        return self._text_of(msg)

    def json(self, system: str, user: str, schema: dict, *, max_tokens: int = 32000,
             effort: str | None = None) -> Any:
        messages = [{"role": "user", "content": user}]
        try:
            msg = self._create(system=system, messages=messages, max_tokens=max_tokens, effort=effort,
                               fmt={"type": "json_schema", "schema": strictify(schema)})
        except ProviderError as exc:
            if "bad request" not in str(exc):
                raise
            # Schema the structured-output endpoint will not take: ask for JSON in the prompt.
            msg = self._create(system=system + "\n\nAnswer with one JSON object only.",
                               messages=messages, max_tokens=max_tokens, effort=effort)
        return extract_json(self._text_of(msg))

    def research(self, system: str, user: str, schema: dict, *, max_searches: int = 30,
                 effort: str | None = None) -> Any:
        tools = [
            {"type": "web_search_20260318", "name": "web_search", "max_uses": max_searches},
            {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": max_searches},
        ]
        messages: list[dict] = [{"role": "user", "content": (
            f"{user}\n\nEnd with the JSON answer in a ```json fenced block, matching this schema:\n"
            f"{schema}"
        )}]
        msg = self._create(system=system, messages=messages, max_tokens=64000, effort=effort, tools=tools)
        for _ in range(8):  # resume long server-tool turns
            if msg.stop_reason != "pause_turn":
                break
            messages.append({"role": "assistant", "content": msg.content})
            msg = self._create(system=system, messages=messages, max_tokens=64000, effort=effort, tools=tools)
        if msg.stop_reason == "pause_turn":
            raise ProviderError("research turn still paused after 8 resumes")
        return extract_json(self._text_of(msg))

    def vision_json(self, system: str, user: str, images: list, schema: dict, *,
                    effort: str | None = None) -> Any:
        import base64
        content: list[dict] = []
        for p in images:
            ext = str(p).lower().rsplit(".", 1)[-1]
            mt = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg")
            with open(p, "rb") as fh:
                content.append({"type": "image", "source": {"type": "base64", "media_type": mt,
                                                            "data": base64.b64encode(fh.read()).decode()}})
        content.append({"type": "text", "text": user})
        msg = self._create(system=system, messages=[{"role": "user", "content": content}], max_tokens=8000,
                           effort=effort, fmt={"type": "json_schema", "schema": strictify(schema)})
        return extract_json(self._text_of(msg))
