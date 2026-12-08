"""Outline and script.

The structure is CaspianReport's (thesis cold open -> central question -> how the system works
-> dated events -> each actor's logic -> comparison -> structural insight -> outlook -> one-line
close), told with Wendover's paradox hooks and PolyMatter's dry asides, and written to be
*shown*: every beat says where we are and what we should see, the way RealLifeLore narrates a
map. See prompts/_style.md for the full style bible distilled from the channel analysis.

Beats are 1-3 sentences (about 6-20 s of audio): the unit of narration, of fact citation and of
visual planning."""

from __future__ import annotations

import re

from explainer import config, llm
from explainer.run_state import log

OUTLINE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "title_options": {"type": "array", "items": {"type": "string"}},
        "subtitle": {"type": "string"},
        "thumbnail_text": {"type": "string"},
        "thumbnail_place": {"type": "string"},
        "hook": {"type": "string"},
        "central_question": {"type": "string"},
        "thesis": {"type": "string"},
        "chapters": {"type": "array", "items": {"type": "object", "properties": {
            "number": {"type": "integer"}, "title": {"type": "string"}, "purpose": {"type": "string"},
            "fact_ids": {"type": "array", "items": {"type": "string"}},
            "visual_ideas": {"type": "string"}, "target_words": {"type": "integer"}},
            "required": ["number", "title", "purpose", "fact_ids", "target_words"]}},
        "ending_insight": {"type": "string"},
        "outro_line": {"type": "string"},
    },
    "required": ["title", "title_options", "thumbnail_text", "hook", "central_question", "thesis", "chapters",
                 "ending_insight", "outro_line"],
}

BEAT = {"type": "object", "properties": {
    "id": {"type": "string"}, "chapter": {"type": "integer"}, "narration": {"type": "string"},
    "fact_ids": {"type": "array", "items": {"type": "string"}},
    "visual_intent": {"type": "string"}},
    "required": ["id", "chapter", "narration", "fact_ids", "visual_intent"]}
SCRIPT_SCHEMA = {"type": "object", "properties": {"beats": {"type": "array", "items": BEAT}}, "required": ["beats"]}


def compact_dossier(d: dict, max_facts: int = 260) -> dict:
    """The dossier as the writer and critic see it: facts with ids and the publishers behind
    them (so "according to Mongabay" can be written and checked), no bulky fields."""
    src = {s["id"]: s for s in d.get("sources", [])}

    def pubs(f: dict) -> list[str]:
        return sorted({src[s].get("publisher") or src[s].get("domain", "") for s in f.get("source_ids", [])
                       if s in src})
    return {
        "summary": d.get("summary", ""),
        "facts": [{"id": f["id"], "claim": f["claim"], "kind": f.get("kind"), "as_of": f.get("as_of", ""),
                   "n_sources": f.get("independent_sources", 1), "publishers": pubs(f)}
                  for f in d.get("facts", [])][:max_facts],
        "actors": d.get("actors", []),
        "places": [{"name": p["name"], "why": p.get("why", "")} for p in d.get("places", [])],
        "timeline": [{"id": e.get("id"), "date": e["date"], "event": e["event"]} for e in d.get("timeline", [])],
        "datasets": [{"id": x["id"], "title": x["title"], "kind": x["kind"], "unit": x.get("unit", "")}
                     for x in d.get("datasets", [])],
        "quotes": [{"id": q["id"], "who": q["who"], "text": q["text"]} for q in d.get("quotes", [])],
        "perspectives": d.get("perspectives", []),
    }


def outline(dossier: dict, topic: str, angle: str, minutes: float, style: str) -> dict:
    words = int(minutes * config.NARRATION_WPM)
    res = llm.json("outline", OUTLINE_SCHEMA, effort="high", topic=topic, angle=angle, minutes=minutes,
                   target_words=words, style=style, dossier=compact_dossier(dossier))
    res["chapters"] = sorted(res["chapters"], key=lambda c: c["number"])
    for i, c in enumerate(res["chapters"], 1):
        c["number"] = i
    return res


def write(dossier: dict, outl: dict, minutes: float, style: str) -> dict:
    words = int(minutes * config.NARRATION_WPM)
    res = llm.json("script", SCRIPT_SCHEMA, effort="high", outline=outl, target_words=words, style=style,
                   dossier=compact_dossier(dossier), sign_off=config.SIGN_OFF, channel=config.CHANNEL_NAME)
    return normalize(res, dossier)


def normalize(script: dict, dossier: dict) -> dict:
    """Clean beats in code: split overlong beats at sentence ends, renumber ids, drop unknown
    fact ids, tidy whitespace/typography that TTS mispronounces."""
    known = {f["id"] for f in dossier.get("facts", [])}
    beats = []
    for b in script.get("beats", []):
        text = tidy(b.get("narration", ""))
        if not text:
            continue
        parts = split_long(text, 55)
        for k, p in enumerate(parts):
            beats.append({"chapter": int(b.get("chapter", 0)), "narration": p,
                          "fact_ids": [i for i in b.get("fact_ids", []) if i in known],
                          "visual_intent": b.get("visual_intent", "") if k == 0 else "continue: " + b.get("visual_intent", "")})
    for i, b in enumerate(beats, 1):
        b["id"] = f"b{i:03d}"
    n = sum(len(b["narration"].split()) for b in beats)
    log(f"script: {len(beats)} beats, {n} words")
    return {"beats": beats, "words": n}


def tidy(s: str) -> str:
    s = (s or "").replace("—", ", ").replace("–", "-").replace("…", "...").replace("“", '"').replace("”", '"')
    s = s.replace("‘", "'").replace("’", "'")
    s = re.sub(r"\s+,", ",", s)
    s = re.sub(r",\s*,", ",", s)
    return re.sub(r"\s+", " ", s).strip()


def split_long(text: str, max_words: int) -> list[str]:
    if len(text.split()) <= max_words:
        return [text]
    sents = re.split(r"(?<=[.?!])\s+(?=[A-Z\"'])", text)
    out, cur = [], []
    for s in sents:
        if cur and len(" ".join(cur + [s]).split()) > max_words:
            out.append(" ".join(cur))
            cur = []
        cur.append(s)
    if cur:
        out.append(" ".join(cur))
    return out
