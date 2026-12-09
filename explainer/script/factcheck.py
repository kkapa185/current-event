"""Cross-referencing gate between the script and production.

Round loop (at most FACTCHECK_MAX_ROUNDS):
1. Claims: the checker (LLM, no web) splits every beat into atomic claims, links each to the
   dossier facts it rests on, and judges support against the facts' verbatim source snippets:
   supported / partial / unsupported / contradicted.
2. Numbers (code): every figure in the narration must equal a figure in the facts the beat cites
   (scale words and rounding words understood, tolerance NUMBER_TOLERANCE). Years must appear in
   a cited fact or the timeline.
3. Corroboration (code + web): numeric, date, superlative and attribution claims stated as
   fact need CORROBORATION_MIN_SOURCES independent publishers. A claim the narration explicitly
   attributes ("according to Mongabay", "one analysis finds", "Dhaka says") needs only a source
   that carries it: what is asserted is that the party said it. Claims short of that are checked
   again with fresh web searches; confirmations add sources, corrections become fixes.
4. Critic (LLM): whole-script review for misleading framing, missing context, one-sidedness,
   stale "current" claims, speculation stated as fact.
5. Editor (LLM): rewrites only the failing beats, using only dossier facts; unsupported claims
   are cut or hedged with the publisher the fact actually comes from, never "fixed" with new
   names, quotes, critics or analysts.
The script passes when a round finds nothing blocking. The report is saved with the run."""

from __future__ import annotations

import re

from explainer import config, llm
from explainer.research import dossier as dossier_mod
from explainer.run_state import log
from explainer.script.writer import SCRIPT_SCHEMA, compact_dossier, normalize

CLAIMS_SCHEMA = {
    "type": "object",
    "properties": {"beats": {"type": "array", "items": {"type": "object", "properties": {
        "beat_id": {"type": "string"},
        "claims": {"type": "array", "items": {"type": "object", "properties": {
            "text": {"type": "string"},
            "kind": {"type": "string", "enum": ["number", "date", "event", "attribution", "superlative", "causal",
                                                "context", "opinion", "framing"]},
            "fact_ids": {"type": "array", "items": {"type": "string"}},
            "attributed_to": {"type": "string"},
            "verdict": {"type": "string", "enum": ["supported", "partial", "unsupported", "contradicted", "not_factual"]},
            "note": {"type": "string"}},
            "required": ["text", "kind", "fact_ids", "attributed_to", "verdict", "note"]}}},
        "required": ["beat_id", "claims"]}}},
    "required": ["beats"],
}
CRITIC_SCHEMA = {
    "type": "object",
    "properties": {"issues": {"type": "array", "items": {"type": "object", "properties": {
        "beat_id": {"type": "string"},
        "severity": {"type": "string", "enum": ["blocking", "should_fix", "minor"]},
        "problem": {"type": "string"}, "suggestion": {"type": "string"}},
        "required": ["beat_id", "severity", "problem", "suggestion"]}},
        "overall": {"type": "string"}},
    "required": ["issues", "overall"],
}
CORROBORATE_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {"type": "array", "items": {"type": "object", "properties": {
            "claim_id": {"type": "string"},
            "status": {"type": "string", "enum": ["confirmed", "corrected", "unconfirmed"]},
            "corrected_claim": {"type": "string"},
            "source_ids": {"type": "array", "items": {"type": "string"}},
            "quote": {"type": "string"}},
            "required": ["claim_id", "status", "source_ids"]}},
        "sources": {"type": "array", "items": dossier_mod.SOURCE},
    },
    "required": ["results", "sources"],
}
NEEDS_CORROBORATION = {"number", "date", "superlative", "attribution"}

_SCALE = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12, "k": 1e3, "m": 1e6, "bn": 1e9,
          "b": 1e9, "tn": 1e12, "t": 1e12, "mn": 1e6}
NUM = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
                 r"(?:\s*(%|percent\b|thousand\b|million\b|billion\b|trillion\b)"
                 r"|(bn|mn|tn|k|m|b|t)\b)?", re.I)


def numbers_in(text: str) -> list[tuple[float, str, str]]:
    """[(value, kind, raw)], kind 'year' | 'pct' | 'num'."""
    out = []
    text = re.sub(r"\b(FY|CY|H[12]|Q[1-4])(?=\d)", r"\1 ", text or "")     # FY2024-25 -> FY 2024-25
    for m in NUM.finditer(text):
        raw, scale = m.group(1), (m.group(2) or m.group(3) or "").lower()
        try:
            v = float(raw.replace(",", ""))
        except ValueError:
            continue
        if scale in ("%", "percent"):
            out.append((v, "pct", m.group(0)))
        elif scale in _SCALE:
            out.append((v * _SCALE[scale], "num", m.group(0)))
        elif re.fullmatch(r"1[5-9]\d\d|20\d\d", raw) and not scale:
            out.append((v, "year", raw))
        else:
            out.append((v, "num", raw))
    return out


def _match(v: float, kind: str, pool: list[tuple[float, str, str]]) -> bool:
    tol = config.NUMBER_TOLERANCE
    for pv, pk, _ in pool:
        if kind == "year" or pk == "year":
            if kind == pk and int(v) == int(pv):
                return True
            continue
        if kind == "pct" and pk != "pct":
            continue
        if pv == 0 and v == 0:
            return True
        if pv and abs(v - pv) / abs(pv) <= tol:
            return True
        # "a fifth" written as 20 against a fact of 0.2, or bpd vs million bpd: try scale shifts
        for f in (1e3, 1e6, 1e9, 100):
            if pv and (abs(v - pv * f) / abs(pv * f) <= tol or abs(v * f - pv) / abs(pv) <= tol):
                return True
    return False


def check_numbers(beat: dict, dossier: dict) -> list[str]:
    facts = {f["id"]: f for f in dossier.get("facts", [])}
    pool = []
    for fid in beat.get("fact_ids", []):
        f = facts.get(fid)
        if f:
            pool += numbers_in(" ".join(str(f.get(k, "")) for k in ("claim", "value", "quote", "as_of")))
    for e in dossier.get("timeline", []):
        pool += [x for x in numbers_in(e.get("date", "")) if x[1] == "year"]
    problems = []
    for v, kind, raw in numbers_in(beat["narration"]):
        if kind == "num" and v <= 10 and float(v).is_integer():
            continue   # "two countries", "3 options": counts, checked by the claim pass
        if not _match(v, kind, pool):
            problems.append(f"'{raw}' does not match any figure in the cited facts {beat.get('fact_ids')}")
    return problems


def _claims(script: dict, dossier: dict) -> dict:
    facts = {f["id"]: f for f in dossier["facts"]}
    srcs = {x["id"]: x for x in dossier.get("sources", [])}

    def publishers(f: dict) -> list[str]:
        # who published each fact, so "according to Reuters" can be checked against it
        return sorted({srcs[i].get("publisher") or srcs[i].get("domain", "") for i in f.get("source_ids", [])
                       if i in srcs} - {""})

    beats_view = []
    for b in script["beats"]:
        cited = [{"id": i, "claim": facts[i]["claim"], "quote": facts[i].get("quote", ""),
                  "as_of": facts[i].get("as_of", ""), "published_by": publishers(facts[i])}
                 for i in b.get("fact_ids", []) if i in facts]
        beats_view.append({"beat_id": b["id"], "narration": b["narration"], "cited_facts": cited})
    out: dict[str, list] = {}
    for k in range(0, len(beats_view), 25):   # chunks keep each call focused
        res = llm.json("claims", CLAIMS_SCHEMA, effort="high", beats=beats_view[k:k + 25],
                       all_facts=[{"id": f["id"], "claim": f["claim"]} for f in dossier["facts"]])
        for bb in res.get("beats", []):
            out[bb["beat_id"]] = bb.get("claims", [])
    return out


def _corroborate(claims: list[dict], dossier: dict, topic: str) -> dict:
    """Independent web check of thinly sourced claims. Returns claim_id -> result."""
    if not claims or not llm.can_research():
        return {}
    res = llm.research("corroborate", CORROBORATE_SCHEMA, max_searches=min(30, 3 * len(claims) + 5),
                       effort="high", topic=topic, claims=claims,
                       existing_publishers=sorted({s["domain"] for s in dossier["sources"]}))
    # fold new sources into the dossier
    by_url = {dossier_mod._norm_url(s["url"]): s["id"] for s in dossier["sources"]}
    smap = {}
    n = len(dossier["sources"])
    for s in res.get("sources", []):
        key = dossier_mod._norm_url(s.get("url", ""))
        if not key.startswith("http"):
            continue
        if key not in by_url:
            n += 1
            gid = f"S{n}"
            dossier["sources"].append({**s, "id": gid, "domain": dossier_mod.domain(s["url"])})
            by_url[key] = gid
        smap[s["id"]] = by_url[key]
    out = {}
    for r in res.get("results", []):
        r["source_ids"] = [smap.get(i, i) for i in r.get("source_ids", []) if smap.get(i, i) in
                           {s["id"] for s in dossier["sources"]}]
        out[r["claim_id"]] = r
    return out


def run(script: dict, dossier: dict, topic: str, run_dir=None, *, prior: dict | None = None,
        on_round=None) -> tuple[dict, dict]:
    """Check -> edit -> check ... `prior` is the report of an earlier attempt that ended on a
    failed gate: its last round's problems are edited first and its rounds are kept, so a resumed
    run continues instead of starting over. `on_round(script, report)` checkpoints each round."""
    dossier_mod.annotate(dossier)           # older dossiers: quotes/views/events become facts
    report = {"rounds": list((prior or {}).get("rounds", []))}
    first = len(report["rounds"]) + 1
    if prior and report["rounds"]:
        pending = report["rounds"][-1].get("problems") or {}
        if pending:
            log(f"factcheck: continuing attempt; editing {len(pending)} beats flagged last time")
            script = _edit(script, pending, dossier)
    src = {s["id"]: s for s in dossier["sources"]}
    for rnd in range(first, first + config.FACTCHECK_MAX_ROUNDS):
        log(f"factcheck: round {rnd}")
        problems: dict[str, list[str]] = {}
        claims = _claims(script, dossier)
        thin = []
        facts = {f["id"]: f for f in dossier["facts"]}
        for b in script["beats"]:
            for p in check_numbers(b, dossier):
                problems.setdefault(b["id"], []).append("NUMBER: " + p)
            for j, c in enumerate(claims.get(b["id"], [])):
                if c["verdict"] in ("unsupported", "contradicted"):
                    problems.setdefault(b["id"], []).append(f"{c['verdict'].upper()}: {c['text']} ({c['note']})")
                if c["kind"] in NEEDS_CORROBORATION and c["verdict"] in ("supported", "partial"):
                    doms = {src[s]["domain"] for fid in c["fact_ids"] if fid in facts
                            for s in facts[fid]["source_ids"] if s in src}
                    if not doms:
                        problems.setdefault(b["id"], []).append(
                            f"UNSUPPORTED: {c['text']} (no cited fact with a source carries it)")
                        continue
                    if (c.get("attributed_to") or "").strip():
                        continue        # attributed: one source that carries it is the evidence
                    if len(doms) < config.CORROBORATION_MIN_SOURCES:
                        thin.append({"claim_id": f"{b['id']}.{j}", "claim": c["text"],
                                     "current_sources": sorted(doms)})
        # independent corroboration of thinly sourced claims
        if thin:
            log(f"factcheck: corroborating {len(thin)} thinly sourced claims")
            try:
                results = _corroborate(thin[:40], dossier, topic)
            except llm.ProviderError as e:
                log(f"factcheck: corroboration failed: {e}")
                results = {}
            src = {s["id"]: s for s in dossier["sources"]}
            for t in thin[:40]:
                r = results.get(t["claim_id"])
                bid = t["claim_id"].split(".")[0]
                if r and r["status"] == "confirmed" and r["source_ids"]:
                    dossier["facts"].append({"id": f"F{len(dossier['facts']) + 1}", "claim": t["claim"],
                                             "kind": "context", "source_ids": r["source_ids"],
                                             "quote": r.get("quote", ""), "corroboration": True})
                    beat = next(b for b in script["beats"] if b["id"] == bid)
                    beat["fact_ids"].append(dossier["facts"][-1]["id"])
                elif r and r["status"] == "corrected":
                    problems.setdefault(bid, []).append(
                        f"CORRECTION: '{t['claim']}' -> '{r.get('corrected_claim', '')}' (sources {r['source_ids']})")
                    if r["source_ids"]:
                        dossier["facts"].append({"id": f"F{len(dossier['facts']) + 1}",
                                                 "claim": r.get("corrected_claim", ""), "kind": "number",
                                                 "source_ids": r["source_ids"], "quote": r.get("quote", ""),
                                                 "corroboration": True})
                else:
                    problems.setdefault(bid, []).append(
                        f"UNCORROBORATED: '{t['claim']}' has only {t['current_sources']} as publishers; "
                        "hedge it with attribution (\"according to ...\") or cut it")
            dossier_mod.annotate(dossier)
        # whole-script critique
        try:
            crit = llm.json("critic", CRITIC_SCHEMA, effort="high", topic=topic,
                            beats=[{"id": b["id"], "chapter": b["chapter"], "narration": b["narration"]}
                                   for b in script["beats"]],
                            dossier=compact_dossier(dossier))
        except llm.ProviderError as e:
            crit = {"issues": [], "overall": f"critic unavailable: {e}"}
        for i in crit.get("issues", []):
            if i["severity"] in ("blocking", "should_fix"):
                problems.setdefault(i["beat_id"], []).append(f"CRITIC ({i['severity']}): {i['problem']} -> {i['suggestion']}")
        blocking = {k: v for k, v in problems.items()
                    if any(p.startswith(("NUMBER", "UNSUPPORTED", "CONTRADICTED", "CORRECTION", "UNCORROBORATED",
                                         "CRITIC (blocking)")) for p in v)}
        report["rounds"].append({"round": rnd, "claims": claims, "problems": problems, "critic": crit,
                                 "blocking_beats": sorted(blocking)})
        log(f"factcheck: round {rnd}: {len(problems)} beats with issues, {len(blocking)} blocking")
        if on_round:
            on_round(script, report)
        if not problems or (not blocking and rnd > 1) or rnd == first + config.FACTCHECK_MAX_ROUNDS - 1:
            # the last round only checks: an unchecked edit must never reach production
            report["passed"] = not blocking
            break
        script = _edit(script, problems, dossier)
    report["passed"] = bool(report.get("passed"))
    return script, report


def _edit(script: dict, problems: dict, dossier: dict) -> dict:
    ids = set(problems)
    facts = {f["id"]: f for f in dossier["facts"]}
    srcs = {s["id"]: s for s in dossier["sources"]}

    def pubs(f: dict) -> list[str]:
        return sorted({srcs[s].get("publisher") or srcs[s].get("domain", "") for s in f.get("source_ids", [])
                       if s in srcs})
    todo = []
    for k, b in enumerate(script["beats"]):
        if b["id"] in ids:
            ctx = [x["narration"] for x in script["beats"][max(0, k - 1):k]] + \
                  [x["narration"] for x in script["beats"][k + 1:k + 2]]
            n = len(b["narration"].split())
            todo.append({"id": b["id"], "chapter": b["chapter"], "narration": b["narration"],
                         "max_words": max(int(n * 1.2), n + 8),
                         "fact_ids": b["fact_ids"], "visual_intent": b.get("visual_intent", ""),
                         "problems": problems[b["id"]], "neighbours": ctx,
                         "cited_facts": [{"id": i, "claim": facts[i]["claim"], "quote": facts[i].get("quote", ""),
                                          "publishers": pubs(facts[i])}
                                         for i in b["fact_ids"] if i in facts]})
    res = llm.json("editor", SCRIPT_SCHEMA, effort="high", beats=todo,
                   facts=[{"id": f["id"], "claim": f["claim"], "n_sources": f.get("independent_sources", 1),
                           "publishers": pubs(f)} for f in dossier["facts"]])
    fixed = {b["id"]: b for b in res.get("beats", [])}
    beats = []
    for b in script["beats"]:
        nb = fixed.get(b["id"])
        if nb is None:
            beats.append(b)
        elif nb.get("narration", "").strip():
            beats.append({**b, "narration": nb["narration"], "fact_ids": nb.get("fact_ids", b["fact_ids"]),
                          "visual_intent": nb.get("visual_intent") or b.get("visual_intent", "")})
        # an empty narration means the editor cut the beat
    return normalize({"beats": beats}, dossier)
