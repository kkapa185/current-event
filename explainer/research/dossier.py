"""Research: a topic -> a sourced dossier.

Several web-research passes, each with its own brief, so no single answer has to hold the whole
story (CaspianReport-style depth comes from breadth of sources):

1. core        - what happened, background, the system/mechanism, key actors, timeline
2. numbers     - the figures that matter, with units, dates and the datasets for charts
3. perspectives- each actor's stated position and interests, official quotes, counter-arguments
4. gaps        - only if the dossier is thin: targeted follow-ups on what is missing

Every fact carries the ids of the sources it came from and a verbatim snippet from one of them.
Passes are merged (sources deduplicated by URL, ids renumbered), then checked in code: facts
without a live source id are dropped, numbers are normalised, and the dossier reports how many
independent publishers stand behind each fact (used later by the fact-checker)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from explainer import config, llm
from explainer.run_state import log

SOURCE = {"type": "object", "properties": {
    "id": {"type": "string"}, "url": {"type": "string"}, "title": {"type": "string"},
    "publisher": {"type": "string"}, "date": {"type": "string"},
    "type": {"type": "string", "enum": ["news", "government", "intergovernmental", "academic", "data", "ngo",
                                        "company", "think_tank", "reference", "other"]}},
    "required": ["id", "url", "title", "publisher"]}
FACT = {"type": "object", "properties": {
    "id": {"type": "string"}, "claim": {"type": "string"},
    "kind": {"type": "string", "enum": ["number", "date", "event", "quote", "attribution", "context",
                                        "superlative", "geography"]},
    "value": {"type": "string"}, "unit": {"type": "string"}, "as_of": {"type": "string"},
    "source_ids": {"type": "array", "items": {"type": "string"}},
    "quote": {"type": "string", "description": "verbatim snippet from the first source supporting the claim"}},
    "required": ["id", "claim", "kind", "source_ids", "quote"]}
DATASET = {"type": "object", "properties": {
    "id": {"type": "string"}, "title": {"type": "string"}, "kind": {"type": "string", "enum": ["bars", "line"]},
    "unit": {"type": "string"}, "subtitle": {"type": "string"},
    "items": {"type": "array", "items": {"type": "object", "properties": {
        "label": {"type": "string"}, "value": {"type": "number"}}, "required": ["label", "value"]}},
    "series": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}}},
        "required": ["name", "points"]}},
    "source_ids": {"type": "array", "items": {"type": "string"}}},
    "required": ["id", "title", "kind", "unit", "source_ids"]}
DOSSIER_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "sources": {"type": "array", "items": SOURCE},
        "facts": {"type": "array", "items": FACT},
        "actors": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "type": {"type": "string"}, "role": {"type": "string"},
            "interests": {"type": "string"}}, "required": ["name", "role"]}},
        "places": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "kind": {"type": "string"}, "why": {"type": "string"},
            "lonlat": {"type": "array", "items": {"type": "number"}}}, "required": ["name", "kind", "why"]}},
        "timeline": {"type": "array", "items": {"type": "object", "properties": {
            "date": {"type": "string"}, "event": {"type": "string"}, "short": {"type": "string"},
            "source_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["date", "event", "source_ids"]}},
        "datasets": {"type": "array", "items": DATASET},
        "quotes": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "text": {"type": "string"}, "who": {"type": "string"}, "role": {"type": "string"},
            "date": {"type": "string"}, "source_ids": {"type": "array", "items": {"type": "string"}}},
            "required": ["id", "text", "who", "source_ids"]}},
        "perspectives": {"type": "array", "items": {"type": "object", "properties": {
            "actor": {"type": "string"}, "view": {"type": "string"},
            "source_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["actor", "view"]}},
        "open_questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "sources", "facts"],
}

PASSES = ["research_core", "research_numbers", "research_perspectives"]


# --------------------------------------------------------------------------------------------
def domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    host = re.sub(r"^(www|m|amp|edition|en)\.", "", host)
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "gov", "ac", "net", "edu") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _norm_url(u: str) -> str:
    u = (u or "").strip()
    u = re.sub(r"[?#].*$", "", u)
    return u.rstrip("/").lower().replace("http://", "https://").replace("://www.", "://")


def merge(parts: list[dict]) -> dict:
    """Merge research passes into one dossier with global ids."""
    out: dict[str, Any] = {"summary": "", "sources": [], "facts": [], "actors": [], "places": [], "timeline": [],
                           "datasets": [], "quotes": [], "perspectives": [], "open_questions": []}
    by_url: dict[str, str] = {}
    counters = {"S": 0, "F": 0, "D": 0, "Q": 0, "E": 0}

    def nid(prefix: str) -> str:
        counters[prefix] += 1
        return f"{prefix}{counters[prefix]}"

    for part in parts:
        smap: dict[str, str] = {}
        for s in part.get("sources", []):
            key = _norm_url(s.get("url", ""))
            if not key.startswith("http"):
                continue
            if key in by_url:
                smap[s["id"]] = by_url[key]
                continue
            gid = nid("S")
            by_url[key] = gid
            smap[s["id"]] = gid
            out["sources"].append({**s, "id": gid, "domain": domain(s["url"])})

        def ids(lst):
            return [smap[i] for i in (lst or []) if i in smap]

        for f in part.get("facts", []):
            sids = ids(f.get("source_ids"))
            if not sids:
                continue
            out["facts"].append({**f, "id": nid("F"), "source_ids": sids})
        for d in part.get("datasets", []):
            sids = ids(d.get("source_ids"))
            if not sids:
                continue
            out["datasets"].append({**d, "id": nid("D"), "source_ids": sids})
        for q in part.get("quotes", []):
            sids = ids(q.get("source_ids"))
            if not sids:
                continue
            out["quotes"].append({**q, "id": nid("Q"), "source_ids": sids})
        for e in part.get("timeline", []):
            sids = ids(e.get("source_ids"))
            if sids:
                out["timeline"].append({**e, "id": nid("E"), "source_ids": sids})
        for p in part.get("perspectives", []):
            out["perspectives"].append({**p, "source_ids": ids(p.get("source_ids"))})
        for key in ("actors", "places"):
            seen = {x["name"].lower() for x in out[key]}
            for x in part.get(key, []):
                if x.get("name") and x["name"].lower() not in seen:
                    out[key].append(x)
                    seen.add(x["name"].lower())
        out["open_questions"] += part.get("open_questions", [])
        if part.get("summary") and len(part["summary"]) > len(out["summary"]):
            out["summary"] = part["summary"]
    out["timeline"].sort(key=lambda e: _date_key(e.get("date", "")))
    return annotate(out)


def _date_key(d: str) -> tuple:
    m = re.search(r"(\d{4})", d or "")
    y = int(m.group(1)) if m else 9999
    months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    mo = next((i + 1 for i, mm in enumerate(months) if mm in (d or "").lower()), 0)
    day = re.search(r"\b(\d{1,2})\b", re.sub(r"\d{4}", "", d or ""))
    return (y, mo, int(day.group(1)) if day else 0)


def derive_facts(d: dict) -> int:
    """Quotes, stakeholder views and dated events are sourced too, but the writer cites and the
    fact-checker verifies *facts*. Give each sourced quote/view/event a fact of its own (once),
    so "Ashok Swain calls it political" is checkable instead of looking invented."""
    have = {f.get("derived_from") for f in d["facts"] if f.get("derived_from")}
    n = max([int(m.group(1)) for f in d["facts"] if (m := re.fullmatch(r"F(\d+)", f.get("id", "")))] or [0])
    added = 0

    def add(key: str, claim: str, kind: str, quote: str, source_ids: list, as_of: str = "") -> None:
        nonlocal n, added
        if key in have or not source_ids or not claim.strip():
            return
        n += 1
        added += 1
        d["facts"].append({"id": f"F{n}", "claim": claim, "kind": kind, "quote": quote,
                           "source_ids": list(source_ids), "as_of": as_of, "derived_from": key})
    for q in d.get("quotes", []):
        add(q.get("id", ""), f'{q.get("who", "Someone")} said: "{q.get("text", "")}"', "attribution",
            q.get("text", ""), q.get("source_ids", []), q.get("date", ""))
    for i, v in enumerate(d.get("perspectives", []), 1):
        add(f"P{i}", f'View of {v.get("actor", "a party")}: {v.get("view", "")}', "opinion",
            v.get("view", ""), v.get("source_ids", []))
    for e in d.get("timeline", []):
        if e.get("id"):
            add(e["id"], f'{e.get("date", "")}: {e.get("event", "")}', "date", e.get("event", ""),
                e.get("source_ids", []), e.get("date", ""))
    return added


def annotate(d: dict) -> dict:
    """Derived facts, per-fact independent-publisher counts and dossier stats (consumed by the
    writer and the fact-checker)."""
    derive_facts(d)
    src = {s["id"]: s for s in d["sources"]}
    for f in d["facts"]:
        doms = {src[i]["domain"] for i in f["source_ids"] if i in src}
        f["independent_sources"] = len(doms)
    d["stats"] = {
        "sources": len(d["sources"]),
        "publishers": len({s["domain"] for s in d["sources"]}),
        "facts": len(d["facts"]),
        "facts_multi_sourced": sum(1 for f in d["facts"] if f["independent_sources"] >= 2),
        "datasets": len(d["datasets"]),
        "quotes": len(d["quotes"]),
        "timeline": len(d["timeline"]),
    }
    return d


def build(topic: str, angle: str = "", today: str = "") -> dict:
    """Run the research passes; follow up on gaps once if the dossier is thin."""
    if not llm.can_research():
        raise llm.ProviderError("no web-capable LLM provider for research (claude CLI, Anthropic or Gemini key)")
    parts = []
    for name in PASSES:
        log(f"research: pass {name}")
        try:
            parts.append(llm.research(name, DOSSIER_SCHEMA, max_searches=25, effort="high",
                                      topic=topic, angle=angle or "(choose the most explanatory angle)", today=today))
        except llm.ProviderError as e:
            log(f"research: pass {name} failed: {e}")
    if not parts:
        raise llm.ProviderError("all research passes failed")
    dossier = merge(parts)
    st = dossier["stats"]
    if st["sources"] < config.RESEARCH_MIN_SOURCES or st["facts"] < config.RESEARCH_MIN_FACTS:
        log(f"research: thin dossier {st}; running gap pass")
        gaps = {"have": [f["claim"] for f in dossier["facts"]][:80], "questions": dossier["open_questions"][:10]}
        try:
            parts.append(llm.research("research_gaps", DOSSIER_SCHEMA, max_searches=20, effort="high",
                                      topic=topic, angle=angle, today=today, known=gaps))
            dossier = merge(parts)
        except llm.ProviderError as e:
            log(f"research: gap pass failed: {e}")
    dossier["topic"], dossier["angle"] = topic, angle
    log(f"research: {dossier['stats']}")
    return dossier
