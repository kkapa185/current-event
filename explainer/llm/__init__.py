"""LLM access for every stage: a provider chain with fallback, JSON validation and one repair
retry, plus the prompt templates in explainer/prompts/.

    from explainer import llm
    data = llm.json("script", schema, topic=..., dossier=...)      # prompt file prompts/script.md
    data = llm.research("research_agent", schema, topic=...)       # needs a web-capable provider
"""

from __future__ import annotations

import json as _json
import re
from pathlib import Path
from typing import Any

from explainer import config
from explainer.llm.anthropic_api import AnthropicAPI
from explainer.llm.base import Provider, ProviderError
from explainer.llm.claude_cli import ClaudeCLI
from explainer.llm.gemini_api import GeminiAPI
from explainer.llm.jsonutil import extract_json, validate
from explainer.llm.openai_compat import OpenAICompat
from explainer.run_state import log

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

_PROVIDERS: dict[str, Provider] = {
    "claude_cli": ClaudeCLI(),
    "anthropic": AnthropicAPI(),
    "gemini": GeminiAPI(),
    "openai_compat": OpenAICompat(),
}

__all__ = ["text", "json", "research", "vision_json", "render_prompt", "ProviderError", "available_providers",
           "extract_json", "validate"]


def available_providers(chain: list[str] | None = None, *, search: bool = False) -> list[Provider]:
    out = []
    for name in chain or config.LLM_CHAIN:
        p = _PROVIDERS.get(name)
        if p is None or not p.available():
            continue
        if search and not p.can_search:
            continue
        out.append(p)
    return out


def render_prompt(name: str, **vars: Any) -> tuple[str, str]:
    """Load prompts/<name>.md and fill {{var}} placeholders. The file holds a system part and a
    user part separated by a line `=== USER ===`. Non-string values are dumped as JSON."""
    raw = (PROMPTS_DIR / f"{name}.md").read_text()
    raw = re.sub(r"\{\{>\s*(\w+)\s*\}\}", lambda m: (PROMPTS_DIR / f"{m.group(1)}.md").read_text(), raw)

    def fill(m: re.Match) -> str:
        key = m.group(1)
        if key not in vars:
            raise KeyError(f"prompt {name} needs {{{{{key}}}}}")
        val = vars[key]
        return val if isinstance(val, str) else _json.dumps(val, indent=1, ensure_ascii=False)

    raw = re.sub(r"\{\{\s*(\w+)\s*\}\}", fill, raw)
    if "=== USER ===" in raw:
        system, user = raw.split("=== USER ===", 1)
    else:
        system, user = "", raw
    return system.strip(), user.strip()


def _with_chain(what: str, providers: list[Provider], call) -> Any:
    if not providers:
        raise ProviderError(f"no LLM provider available for {what} (chain: {config.LLM_CHAIN})")
    errors = []
    for p in providers:
        try:
            result = call(p)
            log(f"llm: {what} answered by {p.name}")
            return result
        except (ProviderError, ValueError) as exc:
            errors.append(f"{p.name}: {exc}")
            log(f"llm: {what} failed on {p.name}: {exc}")
    raise ProviderError(f"{what}: every provider failed: " + " | ".join(errors))


def text(prompt: str, *, effort: str | None = None, **vars: Any) -> str:
    system, user = render_prompt(prompt, **vars)
    return _with_chain(prompt, available_providers(), lambda p: p.text(system, user, effort=effort))


def json(prompt: str, schema: dict, *, effort: str | None = None, **vars: Any) -> Any:
    system, user = render_prompt(prompt, **vars)

    def call(p: Provider) -> Any:
        data = p.json(system, user, schema, effort=effort)
        errors = validate(data, schema)
        if errors:
            log(f"llm: {prompt} JSON from {p.name} invalid ({errors[:3]}); asking once more")
            fix = (f"{user}\n\nYour previous answer did not match the schema. Problems:\n"
                   + "\n".join(errors[:15]) + "\nAnswer again, complete and valid.")
            data = p.json(system, fix, schema, effort=effort)
            errors = validate(data, schema)
            if errors:
                raise ValueError(f"invalid JSON after retry: {errors[:5]}")
        return data

    return _with_chain(prompt, available_providers(), call)


def research(prompt: str, schema: dict, *, max_searches: int = 30, effort: str | None = None,
             **vars: Any) -> Any:
    """Run a web-searching prompt on the first search-capable provider of RESEARCH_CHAIN."""
    system, user = render_prompt(prompt, **vars)
    providers = available_providers(config.RESEARCH_CHAIN, search=True)

    def call(p: Provider) -> Any:
        data = p.research(system, user, schema, max_searches=max_searches, effort=effort)
        errors = validate(data, schema)
        if errors:
            raise ValueError(f"research JSON invalid: {errors[:5]}")
        return data

    return _with_chain(prompt, providers, call)


def vision_json(prompt: str, schema: dict, images: list, *, effort: str | None = None, **vars: Any) -> Any:
    """Like json(), for a prompt that needs to look at image files (first provider that can see)."""
    system, user = render_prompt(prompt, **vars)
    providers = [p for p in available_providers() if getattr(p, "can_see", False)]

    def call(p: Provider) -> Any:
        data = p.vision_json(system, user, images, schema, effort=effort)
        errors = validate(data, schema)
        if errors:
            raise ValueError(f"invalid JSON: {errors[:5]}")
        return data

    return _with_chain(prompt, providers, call)


def can_see() -> bool:
    return any(getattr(p, "can_see", False) for p in available_providers())


def can_research() -> bool:
    return bool(available_providers(config.RESEARCH_CHAIN, search=True))
