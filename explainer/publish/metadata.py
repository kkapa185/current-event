"""Title, description (summary, chapters with timestamps, sources), tags and SRT captions."""

from __future__ import annotations

from explainer import config, llm
from explainer.visuals import text

META_SCHEMA = {"type": "object", "properties": {
    "title": {"type": "string"}, "description": {"type": "string"},
    "tags": {"type": "array", "items": {"type": "string"}}}, "required": ["title", "description", "tags"]}



def short_title(title, n=60) -> str:
    """Shorten a credit title without cutting a word: stock libraries such as Pixabay have no titles,
    only tag lists ("ship, tanker, port, ..."), so a tag list is cut after a whole tag."""
    t = " ".join(str(title).split())
    if len(t) <= n:
        return t
    cut = t[:n + 1]
    i = cut.rfind(", ")
    if i >= n // 3:
        return cut[:i]
    i = cut.rfind(" ")
    return (cut[:i] if i > 0 else t[:n]).rstrip(",;:- ") + "..."

def ts(seconds: float) -> str:
    s = int(seconds)
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def build(outline: dict, timeline: dict, dossier: dict, script: dict) -> dict:
    try:
        meta = llm.json("metadata", META_SCHEMA, effort="medium", title=outline["title"],
                        central_question=outline.get("central_question", ""), thesis=outline.get("thesis", ""),
                        chapters=[c["title"] for c in outline.get("chapters", [])])
    except llm.ProviderError:
        meta = {"title": outline["title"], "description": outline.get("central_question", ""), "tags": []}
    title = meta["title"] if len(meta["title"]) <= 70 else outline["title"][:70]
    chapters = ["0:00 Introduction"] + [f"{ts(c['start'])} {c['title']}" for c in timeline.get("chapters", [])]
    used = set()
    for b in script["beats"]:
        used |= set(b.get("fact_ids", []))
    facts = {f["id"]: f for f in dossier.get("facts", [])}
    src_ids = []
    for fid in sorted(used, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0):
        for sid in facts.get(fid, {}).get("source_ids", []):
            if sid not in src_ids:
                src_ids.append(sid)
    for d in dossier.get("datasets", []) + dossier.get("quotes", []):
        for sid in d.get("source_ids", []):
            if sid not in src_ids:
                src_ids.append(sid)
    srcs = {s["id"]: s for s in dossier.get("sources", [])}
    lines = []
    for sid in src_ids:
        s = srcs.get(sid)
        if s:
            date = f", {s['date']}" if s.get("date") else ""
            lines.append(f"- {s.get('publisher', '')}: {s.get('title', '')}{date} {s['url']}")
    credits = [f"- {c.get('author') + ', ' if c.get('author') else ''}\"{short_title(c.get('title', ''))}\", "
               f"{c.get('library', '')}, {c.get('license', '')} {c.get('url', '')}".strip()
               for c in timeline.get("footage_credits", [])]
    foot = ("\n\nStock footage (illustrative, not of the events described):\n" + "\n".join(credits)) if credits else ""
    tail = foot + (f"\n\nNarration is synthetic (AI text-to-speech). Research, script and "
                   "visuals were produced by an automated pipeline and fact-checked against the sources above.")
    head = meta["description"].strip() + "\n\nChapters:\n" + "\n".join(chapters) + "\n\nSources:\n"
    # footage credits are licence attribution: the source list gives way first when space runs out
    room = 4900 - len(head) - len(tail)
    kept = []
    for ln in lines[:60]:
        if sum(len(x) + 1 for x in kept) + len(ln) + 1 > room:
            break
        kept.append(ln)
    desc = text.clean(head + "\n".join(kept) + tail)
    if len(desc) > 4990:
        desc = desc[:4990].rsplit("\n", 1)[0]
    title = text.clean(title)
    tags, total = [], 0
    for t in meta.get("tags", []):
        t = text.clean(t).strip().replace("<", "").replace(">", "")
        if t and total + len(t) + 1 < 480:
            tags.append(t)
            total += len(t) + 1
    return {"title": title, "description": desc, "tags": tags, "category_id": config.YOUTUBE_CATEGORY_ID,
            "chapters": chapters, "sources": [srcs[i] for i in src_ids if i in srcs]}


def srt(words: list[list], out_path, max_chars: int = 42, max_secs: float = 5.5) -> None:
    """Subtitles from word timings: up to two lines of max_chars, cut at pauses and punctuation."""
    cues, cur = [], []
    for w in words:
        if cur:
            text_len = len(" ".join(x[0] for x in cur + [w]))
            gap = w[1] - cur[-1][2]
            if text_len > max_chars * 2 or w[2] - cur[0][1] > max_secs or gap > 0.6 or \
                    (cur[-1][0].endswith((".", "?", "!")) and text_len > max_chars * 0.6):
                cues.append(cur)
                cur = []
        cur.append(w)
    if cur:
        cues.append(cur)

    def t(x: float) -> str:
        ms = int(round(x * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"

    out = []
    for i, c in enumerate(cues, 1):
        words_ = [w for w in (text.clean(x[0]).strip() for x in c) if w]
        line = " ".join(words_)
        if len(line) > max_chars and len(words_) > 1:
            best = min(range(1, len(words_)), key=lambda k: abs(len(" ".join(words_[:k])) - len(line) / 2))
            line = " ".join(words_[:best]) + "\n" + " ".join(words_[best:])
        out.append(f"{i}\n{t(c[0][1])} --> {t(c[-1][2] + 0.15)}\n{line}\n")
    with open(out_path, "w") as f:
        f.write("\n".join(out))
