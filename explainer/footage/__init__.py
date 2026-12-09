"""Stock footage (B-roll) for the shots the planner asked for.

Where footage goes is decided by the planner (visuals/planner.py): the visual director may give
a beat a `footage` shot (full-screen B-roll with a query such as "oil tanker at sea") or give a
typographic card a `bg_query` (moving footage, blurred and darkened, behind a number, quote or
line of text). Code caps the share of the runtime and how many footage shots run back to back,
and every footage shot carries a fallback (the map it would otherwise return to, or the spoken
words as kinetic text), so a request nothing good answers costs a picture, never the run.

How a request becomes a clip (resolve()):

1. Search: every available library (Pexels, Pixabay with keys; Wikimedia Commons and NASA
   without) for the query, then the director's alternative query, then the query's two key
   words. Answers are cached on disk.
2. Filter in code: licence allowed (public domain, CC0, CC BY, Pexels/Pixabay licences; share-
   alike only when configured), landscape, at least FOOTAGE_MIN_WIDTH wide, long enough for the
   shot (or for a slow-down to 0.65x), not already used in this video.
3. Rank by metadata: query words in the title/description/tags (title counts double), a named
   place the shot needs, resolution, licence, minus words that mean talking heads, slides,
   animations, maps or old newsreels, minus recent use in other videos.
4. Screen the top FOOTAGE_SCREEN candidates: download a small rendition, sample six frames and
   reject near-black, flat or frozen (slideshow) clips.
5. Look: a vision model sees the sampled frames of all screened candidates side by side with
   the narration line and picks the one that plainly shows the subject and would not mislead
   while that line is spoken, with no burned-in text, logos, watermarks, interviews or graphic
   content, and the frame where the best stretch starts (prompts/footage_check.md). Without a
   vision model the best-ranked clean candidate is used.
6. Cut: the chosen stretch of the 1080p rendition is trimmed, scaled to fill the frame, colour-
   graded for the video's style (blurred for backdrops) and stored in the run folder; credits
   go on screen and into the description.
"""

from __future__ import annotations

import concurrent.futures as cf
import io
import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from explainer import config
from explainer.footage import providers
from explainer.footage.providers import Candidate
from explainer.run_state import log

FOOTAGE_MAX_SECONDS = 7.0       # one clip on screen at most this long (longer shots become a montage)
SLOWEST = 0.65                  # slowest playback rate used to stretch a short clip
SHEET_W, SHEET_H = 320, 180     # sampled frame size on the screening sheet
N_FRAMES = 6

# colour grade per style (ffmpeg filters), so footage sits inside each channel's look
GRADES = {
    "atlas": "eq=contrast=1.05:saturation=0.9",
    "dossier": "eq=contrast=1.1:brightness=-0.03:saturation=0.5,colorbalance=rs=-0.03:bs=0.05:rh=0.02:bh=-0.02",
    "flat": "eq=contrast=1.04:saturation=1.05",
    "paper": "eq=contrast=0.96:saturation=0.65,colorbalance=rs=0.04:bs=-0.04:rm=0.03:bm=-0.03",
}

# words in a clip's metadata that mean it is not B-roll
BAD_TERMS = {
    "abandoned": 2.0, "wreck": 2.0, "shipwreck": 2.5, "stranded": 2.0, "derelict": 2.0, "rusty": 1.0,
    "toy": 2.0, "miniature": 2.0, "scale model": 2.0, "lego": 3.0,
    "interview": 1.0, "speech": 1.0, "speaks": 1.0, "remarks": 1.0, "press": 0.6, "conference": 0.8,
    "briefing": 1.0, "lecture": 1.0, "presentation": 1.0, "talk": 0.6, "podcast": 1.0, "wikimania": 2.0,
    "webinar": 1.0, "hearing": 0.8, "testimony": 1.0, "tutorial": 1.0, "trailer": 1.0, "animation": 1.0,
    "animated": 1.0, "simulation": 0.8, "render": 0.6, "cgi": 1.0, "map": 0.6, "diagram": 1.0, "chart": 1.0,
    "slideshow": 1.5, "screencast": 1.5, "screenshot": 1.5, "gameplay": 2.0, "game": 0.6, "logo": 1.0,
    "intro": 0.6, "subtitles": 1.0, "lyrics": 2.0, "music video": 2.0, "song": 1.0, "weeknummer": 1.2,
    "newsreel": 0.8, "polygoon": 1.2, "wikitongues": 2.0, "speaking": 1.0, "documentary": 0.6, "episode": 0.6,
    "vlog": 1.5, "unboxing": 2.0, "review": 0.6, "funeral": 1.5, "killed": 1.5, "dead": 1.5, "corpse": 3.0,
    "airstrike": 1.0, "explosion": 0.6, "destroys": 0.8, "beheading": 5.0, "execution": 3.0,
}
STOP = {"the", "and", "for", "with", "from", "into", "over", "under", "near", "view", "shot", "footage", "video",
        "clip", "stock", "of", "in", "on", "at", "a", "an", "to", "its", "their", "this", "that"}


@dataclass
class Request:
    shot: int            # index in timeline["shots"]
    kind: str            # "shot" (full-screen) | "backdrop" (blurred behind a card)
    query: str
    alt: str
    place: str
    narration: str
    need: float          # seconds of picture needed
    key: str             # stable id for reusing a choice when the plan is rebuilt


# --------------------------------------------------------------------------------------------
def requests_in(tl: dict) -> list[Request]:
    out = []
    for i, s in enumerate(tl.get("shots", [])):
        need = float(s.get("duration", 4.0)) + 0.6
        if s.get("type") == "footage" and s.get("query"):
            out.append(Request(i, "shot", s["query"], s.get("alt_query") or "", s.get("place") or "",
                               s.get("narration") or "", need,
                               f"shot|{s.get('beat_id')}|{s['query']}|{s.get('part', 0)}"))
        elif s.get("bg_query"):
            out.append(Request(i, "backdrop", s["bg_query"], "", "", s.get("narration") or "", need,
                               f"bg|{s.get('beat_id')}|{s['bg_query']}"))
    return out


def resolve(tl: dict, run_dir: Path, style: str) -> dict:
    """Find, check and cut a clip for every footage request in the timeline (in place). Shots
    nothing good was found for fall back. Returns a summary."""
    reqs = requests_in(tl)
    out_dir = run_dir / "footage"
    out_dir.mkdir(parents=True, exist_ok=True)
    choices_path = out_dir / "choices.json"
    prior = json.loads(choices_path.read_text()) if choices_path.exists() else {}
    choices: dict[str, dict] = {}
    used: set[str] = set()
    provs = providers.active()
    if not reqs:
        tl["footage_credits"] = []
        return {"requests": 0, "found": 0}
    if not provs:
        log("footage: no footage library available; every footage shot falls back")
    log(f"footage: {len(reqs)} requests ({sum(r.kind == 'shot' for r in reqs)} shots, "
        f"{sum(r.kind == 'backdrop' for r in reqs)} backdrops) from {', '.join(p.name for p in provs) or 'none'}")
    # warm the search cache in parallel; selection itself is sequential (no clip twice)
    queries = sorted({q for r in reqs for q in _queries(r)})
    with cf.ThreadPoolExecutor(6) as ex:
        list(ex.map(lambda q: _gather(q, provs), queries))
    recent = _recently_used(run_dir.name)
    found = 0
    for r in reqs:
        shot = tl["shots"][r.shot]
        hit = prior.get(r.key)
        clip = out_dir / f"{'bg' if r.kind == 'backdrop' else 'clip'}_{r.shot:03d}.mp4"
        old = Candidate.from_json(hit["cand"]) if hit else None
        if old and _eligible(old, r, used) and score(old, hit.get("query", r.query), r.place, r.narration) >= 1.0 \
                and _reuse(hit, r, clip, out_dir, style):
            choice = hit
        else:
            choice, rejected = None, set()
            for _attempt in range(2):
                choice = _find(r, provs, used | rejected, recent, out_dir, style)
                if not choice:
                    break
                key = f"{choice['cand']['provider']}:{choice['cand']['id']}"
                if _cut(Candidate.from_json(choice["cand"]), choice["start"], choice["rate"], r, clip, style) \
                        and _confirm(r, choice["query"], clip, out_dir):
                    choice["clip"] = clip.name
                    break
                rejected.add(key)
                clip.unlink(missing_ok=True)
                choice = None
        if choice and (out_dir / choice["clip"]).exists():
            found += 1
            cand = Candidate.from_json(choice["cand"])
            used |= {cand.key, family(cand)}
            choices[r.key] = choice
            _apply(shot, r, cand, choice)
        else:
            _drop(tl, r)
    choices_path.write_text(json.dumps(choices, indent=1))
    _finish(tl)
    credits = []
    seen = set()
    for c in choices.values():
        cand = Candidate.from_json(c["cand"])
        if cand.key not in seen:
            seen.add(cand.key)
            credits.append({"title": cand.title, "author": cand.author, "library": providers.PROVIDER_LABEL.get(cand.provider),
                            "license": cand.license, "license_url": cand.license_url, "url": cand.page_url})
    tl["footage_credits"] = credits
    _remember(run_dir.name, [Candidate.from_json(c["cand"]).key for c in choices.values()])
    log(f"footage: {found}/{len(reqs)} requests filled")
    return {"requests": len(reqs), "found": found}


def strip(tl: dict) -> None:
    """Footage disabled: every footage shot becomes its fallback."""
    for r in requests_in(tl):
        _drop(tl, r)
    _finish(tl)
    tl["footage_credits"] = []


# --------------------------------------------------------------------------------------------
_PREP = re.compile(r"\b(at|in|on|of|under|over|near|through|from|with|during|by|across|along|into|off)\b")


def subject(query: str) -> list[str]:
    """The thing to be seen: content words before the first preposition, at most two
    ("oil tanker at sea night" -> oil, tanker; "container ships busy strait" -> container, ship)."""
    return _tokens(_PREP.split(query.lower(), 1)[0])[:2] or _tokens(query)[:2]


def _queries(r: Request) -> list[str]:
    qs = [r.query]
    if r.alt and r.alt.lower() != r.query.lower():
        qs.append(r.alt)
    short = " ".join(subject(r.query))
    if short and all(short != " ".join(_tokens(q)) for q in qs):
        qs.append(short)        # a broader search that still names the subject, never only its setting
    return qs


def _gather(q: str, provs) -> list[Candidate]:
    out = []
    for p in provs:
        try:
            out += p.search(q)
        except Exception as exc:  # noqa: BLE001 - one library down must not stop the others
            log(f"footage: {p.name} search failed for {q!r}: {providers.redact(exc)}")
    return out


def _tokens(s: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", (s or "").lower()):
        if w in STOP or len(w) < 3:
            continue
        out.append(w[:-1] if w.endswith("s") and len(w) > 3 and not w.endswith(("ss", "us", "is")) else w)
    return out


def score(c: Candidate, query: str, place: str = "", narration: str = "") -> float:
    q = _tokens(query)
    if not q:
        return 0.0
    text = set(_tokens(c.text))
    title = set(_tokens(c.title))
    s = 2.0 * sum(w in text for w in q) / len(q) + sum(w in title for w in q) / len(q)
    low = f" {c.text.lower()} "
    for term, pen in BAD_TERMS.items():
        if re.search(rf"\b{re.escape(term)}", low) and term not in query.lower():
            s -= pen
    years = [int(y) for y in re.findall(r"\b(1[89]\d\d)\b", c.title)]
    if years and min(years) < 1990 and not re.search(r"\b1[89]\d\d\b", narration):
        s -= 1.0        # archive film for a present-day line
    if place and place.lower() not in low:
        s -= 0.8
    if c.width >= 1920:
        s += 0.3
    elif c.width >= 1280:
        s += 0.1
    if c.lic_class in ("pd", "cc0", "pexels", "pixabay"):
        s += 0.1
    return s


SYNTHETIC = re.compile(r"\b(ai[ -]?generated|generated by ai|generative ai|midjourney|stable diffusion|"
                       r"dall-?e|sora|runway gen|3d render|cgi|computer generated)\b", re.I)


def family(c: Candidate) -> str:
    """Clips from one shoot (same library, author and lead tags) count as one clip: libraries list
    near-identical takes under separate ids."""
    return f"fam:{c.provider}|{c.author.lower()}|{'/'.join(sorted(_tokens(c.title)[:3]))}"


def _eligible(c: Candidate, r: Request, used: set[str]) -> bool:
    if c.key in used or family(c) in used or not providers.allowed_license(c):
        return False
    if SYNTHETIC.search(f"{c.title} {c.text}"):
        return False        # synthetic pictures have no place in a news explainer
    if _host(c.preview_url or c.file_url) in _BLOCKED:
        return False
    if c.width and c.height and (c.width < config.FOOTAGE_MIN_WIDTH or c.width / max(c.height, 1) < 1.45):
        return False
    if c.duration and (c.duration < r.need * SLOWEST or c.duration > 3600):
        return False
    if c.size and c.size > config.FOOTAGE_MAX_MB * 1e6:
        return False
    return True


def _find(r: Request, provs, used: set[str], recent: set[str], out_dir: Path, style: str) -> dict | None:
    seen: set[str] = set()
    for q in _queries(r):
        cands = [c for c in _gather(q, provs) if c.key not in seen and _eligible(c, r, used)]
        seen |= {c.key for c in cands}
        ranked = sorted(cands, key=lambda c: -(score(c, q, r.place, r.narration) - (1.0 if c.key in recent else 0.0)))
        subj = set(subject(q))      # every word of it: "oil tanker" must not match olive oil
        ranked = [c for c in ranked if score(c, q, r.place, r.narration) >= 1.0
                  and subj <= set(_tokens(f"{c.title} {c.text}"))]
        screened = []
        for c in ranked:
            if len(screened) >= config.FOOTAGE_SCREEN:
                break
            sc = _screen(c, r)
            if sc:
                screened.append(sc)
        if not screened:
            continue
        pick = _look(r, q, screened, out_dir, style)
        if pick:
            return pick
    log(f"footage: nothing usable for {r.query!r} (shot {r.shot})")
    return None


# -- screening --------------------------------------------------------------------------------
def _clip_cache(c: Candidate) -> Path:
    d = config.CACHE_DIR / "footage" / c.provider / re.sub(r"[^\w.-]", "_", c.id)[:80]
    d.mkdir(parents=True, exist_ok=True)
    return d


_BLOCKED: set[str] = set()      # hosts that refused this client for the rest of the run
_REFUSED: dict[str, int] = {}   # consecutive refusals per host
_LAST_GET: dict[str, float] = {}
REFUSALS_BEFORE_GIVING_UP = 3


def _host(url: str) -> str:
    return (url or "").split("/")[2] if "://" in (url or "") else ""


def _download(url: str, dest: Path) -> Path | None:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    import requests
    host = _host(url)
    for attempt in range(2):
        if host in _BLOCKED:
            return None
        # one request at a time per host, at most one a second (Wikimedia's robot policy asks this)
        wait = 1.0 - (time.time() - _LAST_GET.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        _LAST_GET[host] = time.time()
        try:
            with requests.get(url, stream=True, timeout=60, headers={"User-Agent": providers.user_agent(url)}) as r:
                if r.status_code in (403, 429):
                    if attempt == 0 and r.status_code == 429:
                        # a rate limit: wait as long as the server asks (within reason), then once more
                        try:
                            pause = float(r.headers.get("retry-after") or 10)
                        except ValueError:
                            pause = 10.0
                        time.sleep(min(max(pause, 1.0), 30.0))
                        continue
                    _REFUSED[host] = _REFUSED.get(host, 0) + 1
                    if _REFUSED[host] >= REFUSALS_BEFORE_GIVING_UP:
                        _BLOCKED.add(host)
                        hint = (" Wikimedia asks automated clients to name a contact (WIKIMEDIA_CONTACT: a URL "
                                "or an email address)." if "wikimedia" in host and not config.WIKIMEDIA_CONTACT
                                else " Its limit may be per IP address: a shared or cloud address can be "
                                     "throttled by other clients' traffic.")
                        log(f"footage: {host} refused {_REFUSED[host]} downloads in a row ({r.status_code}); "
                            f"not asking it again in this run.{hint}")
                    return None
                r.raise_for_status()
                _REFUSED[host] = 0
                size = int(r.headers.get("content-length") or 0)
                if size > config.FOOTAGE_MAX_MB * 1e6:
                    return None
                tmp = dest.with_suffix(dest.suffix + ".part")
                got = 0
                with tmp.open("wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        got += len(chunk)
                        if got > config.FOOTAGE_MAX_MB * 1e6:
                            tmp.unlink(missing_ok=True)
                            return None
                        fh.write(chunk)
            tmp.replace(dest)
            return dest
        except Exception as exc:  # noqa: BLE001
            log(f"footage: download failed ({host}): {exc}")
            return None
    return None


def probe(path: Path) -> tuple[float, int, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True)
    try:
        d = json.loads(r.stdout)
        st = (d.get("streams") or [{}])[0]
        return float(d.get("format", {}).get("duration") or 0), int(st.get("width") or 0), int(st.get("height") or 0)
    except (ValueError, KeyError):
        return 0.0, 0, 0


def grab(path: Path, t: float, w: int = SHEET_W, h: int = SHEET_H):
    """One frame at t seconds as a PIL image (w x h, cropped to fill)."""
    from PIL import Image
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.2f}", "-i", str(path), "-frames:v", "1",
                        "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
                        "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    if r.returncode or not r.stdout:
        return None
    return Image.open(io.BytesIO(r.stdout)).convert("RGB")


@dataclass
class Screened:
    cand: Candidate
    preview: Path
    duration: float
    times: list[float]
    frames: list


def _screen(c: Candidate, r: Request) -> Screened | None:
    if not providers.resolve(c) or not _eligible(c, r, set()):
        return None
    ext = re.search(r"\.(webm|mp4|ogv|mov)(?:$|\?)", c.preview_url or "")
    prev = _download(c.preview_url, _clip_cache(c) / f"preview.{ext.group(1) if ext else 'mp4'}")
    if prev is None:
        return None
    dur, w, h = probe(prev)
    if dur < r.need * SLOWEST:
        return None
    lo = min(1.0, dur * 0.05)
    hi = max(lo, dur - lo - 0.3)
    times = [lo + (hi - lo) * k / (N_FRAMES - 1) for k in range(N_FRAMES)]
    frames = [grab(prev, t) for t in times]
    if any(f is None for f in frames):
        return None
    arr = [np.asarray(f.convert("L"), dtype=np.float32) / 255.0 for f in frames]
    dark = sum(too_dark(a) for a in arr)
    flat = sum(a.std() < 0.035 for a in arr)
    still = all(np.abs(a - b).mean() < 0.01 for a, b in zip(arr, arr[1:]))
    if dark > N_FRAMES // 2 or flat > N_FRAMES // 2 or still:
        log(f"footage: rejected {c.key} (dark {dark}, flat {flat}, still {still})")
        return None
    c.duration = dur
    return Screened(c, prev, dur, times, frames)


def _sheet(screened: list[Screened], path: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont
    from explainer.visuals import assets
    head = 34
    W = SHEET_W * N_FRAMES
    img = Image.new("RGB", (W, len(screened) * (SHEET_H + head)), (20, 20, 20))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(str(assets.font("sans")), 18)
    except OSError:
        font = ImageFont.load_default()
    for k, sc in enumerate(screened):
        y = k * (SHEET_H + head)
        c = sc.cand
        d.text((8, y + 7), f"{chr(65 + k)}   {c.title[:110]}   [{c.provider}, {sc.duration:.0f}s]", fill=(255, 220, 0), font=font)
        for j, (f, t) in enumerate(zip(sc.frames, sc.times)):
            img.paste(f, (j * SHEET_W, y + head))
            d.rectangle([j * SHEET_W, y + head, j * SHEET_W + 92, y + head + 24], fill=(0, 0, 0))
            d.text((j * SHEET_W + 5, y + head + 2), f"{j}: {t:.1f}s", fill=(255, 255, 255), font=font)
    img.save(path, quality=88)
    return path


LOOK_SCHEMA = {
    "type": "object",
    "properties": {
        "choice": {"type": "string", "enum": ["A", "B", "C", "D", "E", "none"]},
        "start_frame": {"type": "integer"},
        "shows": {"type": "string", "description": "what the chosen footage shows, in a few words"},
        "place_visible": {"type": "boolean", "description": "the named place is recognisably what is shown"},
        "reason": {"type": "string"},
    },
    "required": ["choice", "start_frame", "shows", "reason"],
}


def _look(r: Request, q: str, screened: list[Screened], out_dir: Path, style: str) -> dict | None:
    from explainer import llm
    sheet = _sheet(screened, out_dir / f"screen_{r.shot:03d}.jpg")
    pick, frame, place_ok, shows = None, 0, False, ""
    if config.FOOTAGE_VERIFY and llm.can_see():
        try:
            res = llm.vision_json(
                "footage_check", LOOK_SCHEMA, [sheet], effort="low",
                narration=r.narration or "(none)", query=q, place=r.place or "(none)",
                purpose="a blurred, darkened moving background behind text" if r.kind == "backdrop" else
                "full-screen B-roll under the narration",
                seconds=round(r.need, 1),
                candidates=[{"letter": chr(65 + k), "title": sc.cand.title, "library": sc.cand.provider,
                             "duration_s": round(sc.duration, 1),
                             "frame_times_s": [round(t, 1) for t in sc.times]} for k, sc in enumerate(screened)])
        except Exception as exc:  # noqa: BLE001 - no verdict: fall back to the metadata ranking
            log(f"footage: visual check failed ({exc}); using the metadata ranking")
            res = None
        if res is not None:
            letter = str(res.get("choice", "none"))
            log(f"footage: shot {r.shot} {q!r}: {letter} - {str(res.get('reason', ''))[:140]}")
            if letter == "none" or ord(letter[0]) - 65 >= len(screened):
                return None
            pick = screened[ord(letter[0]) - 65]
            frame = int(res.get("start_frame") or 0)
            place_ok = bool(res.get("place_visible"))
            shows = str(res.get("shows", ""))
    if pick is None:
        # no vision model: the best-ranked clean clip, starting at its busiest sampled frame
        pick = screened[0]
        arr = [np.asarray(f.convert("L"), dtype=np.float32).std() for f in pick.frames]
        frame = int(np.argmax(arr))
    frame = max(0, min(frame, len(pick.times) - 1))
    start = pick.times[frame]
    usable = pick.duration - 0.2
    rate = 1.0
    if start + r.need > usable:
        start = max(0.0, usable - r.need)
        if usable - start < r.need:
            rate = max(SLOWEST, (usable - start) / r.need)
    return {"cand": pick.cand.to_json(), "start": round(start, 2), "rate": round(rate, 3), "query": q,
            "place_ok": place_ok and bool(r.place), "shows": shows}


CONFIRM_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["ok", "reason"],
}


def too_dark(a: np.ndarray) -> bool:
    """A frame (luma 0..1) with nothing to see. A night skyline is dark on average but full of
    lit windows, so a dark frame passes if at least 1% of it is bright."""
    m = float(a.mean())
    return m < 0.03 or (m < 0.07 and float((a > 0.45).mean()) < 0.01)


def _confirm(r: Request, q: str, clip: Path, out_dir: Path) -> bool:
    """Look again at the stretch actually cut (four frames across it): a good first frame can
    be followed by a cut to a title card or a presenter."""
    from PIL import Image
    from explainer import llm
    dur, _, _ = probe(clip)
    if dur <= 0:
        return False
    frames = [grab(clip, dur * f, 480, 270) for f in (0.08, 0.36, 0.64, 0.92)]
    if any(f is None for f in frames):
        return False
    arr = [np.asarray(f.convert("L"), dtype=np.float32) / 255.0 for f in frames]
    if sum(too_dark(a) or a.std() < 0.035 for a in arr) > 1:
        log(f"footage: cut for shot {r.shot} is too dark or flat; trying another clip")
        return False
    if not (config.FOOTAGE_VERIFY and llm.can_see()):
        return True
    sheet = Image.new("RGB", (480 * 4, 270), (0, 0, 0))
    for k, f in enumerate(frames):
        sheet.paste(f, (480 * k, 0))
    path = out_dir / f"confirm_{r.shot:03d}.jpg"
    sheet.save(path, quality=88)
    try:
        res = llm.vision_json("footage_confirm", CONFIRM_SCHEMA, [path], effort="low", narration=r.narration or "(none)",
                              query=q, purpose="a blurred background behind text" if r.kind == "backdrop" else
                              "full-screen B-roll")
    except Exception as exc:  # noqa: BLE001 - no answer: keep the clip the first look chose
        log(f"footage: confirm check failed ({exc}); keeping the clip")
        return True
    if not res.get("ok"):
        log(f"footage: cut for shot {r.shot} rejected on second look: {str(res.get('reason', ''))[:140]}")
    return bool(res.get("ok"))


# -- cutting ----------------------------------------------------------------------------------
def _cut(c: Candidate, start: float, rate: float, r: Request, out: Path, style: str) -> Path | None:
    cache = _clip_cache(c)
    src = None
    if c.file_url and c.file_url != c.preview_url:
        ext = re.search(r"\.(webm|mp4|ogv|mov)(?:$|\?)", c.file_url)
        src = _download(c.file_url, cache / f"final.{ext.group(1) if ext else 'mp4'}")
    if src is None:
        src = next(iter(cache.glob("preview.*")), None)
    if src is None:
        return None
    W, H = config.WIDTH, config.HEIGHT
    vf = [f"setpts=PTS/{rate:.3f}" if rate < 0.999 else "",
          f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos", f"crop={W}:{H}",
          f"fps={config.FPS}", GRADES.get(style, GRADES["atlas"])]
    if r.kind == "backdrop":
        vf += [f"scale={W // 4}:{H // 4}", "gblur=sigma=4", f"scale={W}:{H}:flags=bicubic"]
    vf.append("format=yuv420p")
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-t", f"{r.need * rate + 0.3:.2f}", "-i", str(src),
           "-an", "-vf", ",".join(x for x in vf if x), "-t", f"{r.need + 0.3:.2f}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-g", str(config.FPS), str(out)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode or not out.exists():
        log(f"footage: cutting {c.key} failed: {res.stderr.strip()[:300]}")
        out.unlink(missing_ok=True)
        return None
    return out


def _reuse(hit: dict, r: Request, clip: Path, out_dir: Path, style: str) -> bool:
    """A choice from an earlier plan of this run: reuse it if its cut is long enough."""
    old = out_dir / hit.get("clip", "")
    if not old.exists():
        return False
    dur, _, _ = probe(old)
    if dur + 0.05 < r.need:
        c = Candidate.from_json(hit["cand"])
        if not _cut(c, hit["start"], hit.get("rate", 1.0), r, clip, style):
            return False
        hit["clip"] = clip.name
        return True
    if old != clip:
        clip.write_bytes(old.read_bytes())
        hit["clip"] = clip.name
    return True


# -- timeline edits ---------------------------------------------------------------------------
def _apply(shot: dict, r: Request, c: Candidate, choice: dict) -> None:
    if r.kind == "backdrop":
        shot["backdrop_clip"] = f"footage/{choice['clip']}"
        shot["backdrop_credit"] = c.credit()
        return
    shot["clip"] = f"footage/{choice['clip']}"
    shot["credit"] = c.credit()
    shot["clip_shows"] = choice.get("shows", "")
    if shot.get("label") and not choice.get("place_ok"):
        shot.pop("label")       # never name a place the picture does not recognisably show


def _drop(tl: dict, r: Request) -> None:
    shot = tl["shots"][r.shot]
    if r.kind == "backdrop":
        shot.pop("bg_query", None)
        return
    fb = shot.get("fallback")
    keep = {k: shot[k] for k in ("start", "duration", "beat_id") if k in shot}
    prev = tl["shots"][r.shot - 1] if r.shot > 0 else {}
    if fb and shot.get("part", 0) and prev.get("from_footage") == fb.get("from_footage"):
        fb = None       # the montage's earlier piece already fell back: it simply continues
    if fb:
        fb = dict(fb)
        fb.update(keep)
        tl["shots"][r.shot] = fb
    else:
        tl["shots"][r.shot] = {"type": "_merge", **keep}


def _finish(tl: dict) -> None:
    """Merge shots that lost their picture into the one before; drop planner-only fields."""
    out = []
    for s in tl["shots"]:
        if s.get("type") == "_merge" and out:
            out[-1]["duration"] = round(float(s["start"]) + float(s["duration"]) - float(out[-1]["start"]), 3)
            continue
        if s.get("type") == "_merge":       # nothing before it to extend (planned shots carry a fallback)
            s = {"type": "title", "text": str(tl.get("title", "")), "start": s["start"], "duration": s["duration"]}
        s.pop("fallback", None)
        out.append(s)
    tl["shots"] = out


# -- usage across videos ----------------------------------------------------------------------
def _usage_path() -> Path:
    return config.CACHE_DIR / "footage" / "used.json"


def _recently_used(run_name: str) -> set[str]:
    p = _usage_path()
    if not p.exists():
        return set()
    try:
        data = json.loads(p.read_text())
    except ValueError:
        return set()
    cutoff = time.time() - config.FOOTAGE_REUSE_DAYS * 86400
    return {k for k, uses in data.items() if any(u["t"] > cutoff and u["run"] != run_name for u in uses)}


def _remember(run_name: str, keys: list[str]) -> None:
    p = _usage_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(p.read_text()) if p.exists() else {}
    except ValueError:
        data = {}
    for k in keys:
        uses = [u for u in data.get(k, []) if u["run"] != run_name]
        uses.append({"run": run_name, "t": time.time()})
        data[k] = uses[-20:]
    p.write_text(json.dumps(data))
