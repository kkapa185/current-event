"""Choose today's topic without a human: read world-news feeds, let the editor pick the story
that makes the best explainer (geography, economics, power, a real "why" question), and skip
anything covered recently (history file).

If the feeds cannot be reached, the editor finds candidates itself with web search."""

from __future__ import annotations

import datetime as dt
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

from explainer import config, llm
from explainer.run_state import log

PICK_SCHEMA = {
    "type": "object",
    "properties": {
        "candidates": {"type": "array", "items": {"type": "object", "properties": {
            "topic": {"type": "string"}, "angle": {"type": "string"}, "central_question": {"type": "string"},
            "why_now": {"type": "string"}, "visual_potential": {"type": "integer"},
            "explainer_potential": {"type": "integer"}, "evergreen": {"type": "integer"},
            "style": {"type": "string", "enum": ["atlas", "dossier", "flat", "paper"]},
            "risk": {"type": "string"}}, "required": ["topic", "angle", "central_question", "visual_potential",
                                                      "explainer_potential", "style"]}},
        "choice": {"type": "integer", "description": "index into candidates"},
    },
    "required": ["candidates", "choice"],
}


def fetch_headlines(limit: int = 80) -> list[dict]:
    out = []
    for url in config.DISCOVER_FEEDS:
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 (explainer)"})
            r.raise_for_status()
            root = ET.fromstring(r.content)
        except (requests.RequestException, ET.ParseError) as e:
            log(f"discover: feed failed {url}: {e}")
            continue
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            if title:
                out.append({"title": title, "date": (item.findtext("pubDate") or "").strip(),
                            "source": url.split("/")[2]})
    seen, uniq = set(), []
    for h in out:
        k = re.sub(r"\W+", " ", h["title"].lower())[:80]
        if k not in seen:
            seen.add(k)
            uniq.append(h)
    return uniq[:limit]


def history() -> list[dict]:
    p = Path(config.HISTORY_FILE)
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return []


def remember(topic: str, angle: str, run: str) -> None:
    p = Path(config.HISTORY_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    h = history()
    h.append({"topic": topic, "angle": angle, "run": run, "date": dt.date.today().isoformat()})
    p.write_text(json.dumps(h[-500:], indent=1))


def recent_topics() -> list[str]:
    cutoff = dt.date.today() - dt.timedelta(days=config.TOPIC_REPEAT_DAYS)
    return [h["topic"] for h in history() if h.get("date", "") >= cutoff.isoformat()]


def pick(today: str) -> dict:
    heads = fetch_headlines()
    recent = recent_topics()
    if heads:
        log(f"discover: {len(heads)} headlines")
        res = llm.json("discover", PICK_SCHEMA, effort="high", today=today, headlines=heads, recent=recent)
    else:
        log("discover: no feeds reachable; searching the web for candidates")
        res = llm.research("discover_search", PICK_SCHEMA, max_searches=12, effort="high", today=today,
                           recent=recent)
    cands = res.get("candidates") or []
    if not cands:
        raise llm.ProviderError("discover: no candidates")
    i = res.get("choice", 0)
    i = i if isinstance(i, int) and 0 <= i < len(cands) else 0
    # never repeat a recent topic, whatever the model chose
    low = [r.lower() for r in recent]
    order = [i] + [k for k in range(len(cands)) if k != i]
    for k in order:
        if not any(_similar(cands[k]["topic"].lower(), r) for r in low):
            log(f"discover: chose {cands[k]['topic']!r}")
            return cands[k]
    return cands[i]


def _similar(a: str, b: str) -> bool:
    wa, wb = set(re.findall(r"\w{4,}", a)), set(re.findall(r"\w{4,}", b))
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.6
