"""From narrated script to a timed shot list.

The algorithm (docs/ALGORITHM.md has the long version):

1. Layout. Beats are laid end to end on the clock from their TTS durations: cold open, title
   card, then per chapter a chapter card followed by its beats, then the outro. Every word of
   narration has an absolute time.
2. Direction. A visual director (LLM, prompt `visual_director`) gets one chapter at a time:
   the narration, the places/datasets/quotes/events available in the research dossier and the
   style guide, and returns shots per beat. Each shot and each element inside it is anchored to
   a cue: a short exact quote from the narration.
3. Resolution (code, never trusted to the LLM): cues -> seconds via word timings; place names
   -> coordinates/polygons via the gazetteer (unknown places are dropped, not guessed); cameras
   -> fitted to what the shot shows; charts/quotes/headlines -> copied from the dossier by id so
   on-screen data is exactly the researched data; numbers on cards must occur in the narration.
4. Continuity. A map shot starts from the previous map camera and flies (great-circle with a
   zoom-out arc) to its own; the very first map zooms in from the globe. Shots longer than
   MAX_SHOT_SECONDS are split, the continuation pushing in, so the picture changes every few
   seconds as in the reference channels. Too-short shots are merged.
5. Fallback. If the director fails for a beat, rules build shots from what the narration names:
   places -> map with highlights, numbers -> stat card, otherwise kinetic text.

Outputs timeline.json (for the renderer), plus SFX events, music sections and captions."""

from __future__ import annotations

import math
import re
from typing import Any

from explainer import config, llm
from explainer.run_state import log
from explainer.visuals import geo, theme as themes
from explainer.visuals.scenes.map_scene import end_camera

TITLE_SECONDS = 3.2
OUTRO_SECONDS = 5.0
MIN_SHOT = 1.6
# a card held longer than this (x1.3) cuts back to the map for the rest of its time
STATIC_MAX = {"stat": 6.5, "text": 6.0, "quote": 9.0, "bars": 9.0, "line": 10.0, "share": 8.0,
              "compare": 9.0, "list": 9.0, "timeline": 11.0, "headlines": 8.0}
MIN_BY_TYPE = {"map": 2.2, "stat": 2.2, "text": 1.6, "quote": 3.5, "list": 3.0, "compare": 3.5, "timeline": 3.5,
               "headlines": 3.0, "bars": 3.5, "line": 4.0, "share": 3.0, "footage": 2.5}
SHOT_TYPES = ["map", "footage", "stat", "text", "quote", "list", "compare", "timeline", "headlines", "bars", "line",
              "share"]
CARD_TYPES = {"stat", "text", "quote", "list", "compare", "timeline", "headlines", "bars", "line", "share"}
# share of the runtime given to stock footage, by style (CaspianReport cuts to footage most)
FOOTAGE_SHARE_BY_STYLE = {"atlas": 0.20, "dossier": 0.30, "flat": 0.12, "paper": 0.20}
FOOTAGE_PIECE = 6.0          # a longer footage shot becomes a montage of clips about this long
MAX_FOOTAGE_RUN = 2          # footage shots in a row before the picture must return to graphics

# --------------------------------------------------------------------------------------------
# schema for the director
# --------------------------------------------------------------------------------------------
_CUE = {"type": "string", "description": "1-5 consecutive words copied exactly from this beat's narration"}
_PLACE_LIST = {"type": "array", "items": {"type": "string"}}
SHOT_SCHEMA = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": SHOT_TYPES},
        "cue": _CUE,
        "transition": {"type": "string", "enum": ["cut", "fade", "push", "wipe", "zoom"]},
        "focus": _PLACE_LIST,
        "zoom": {"type": "string", "enum": ["world", "continent", "region", "country", "city"]},
        "highlight": {"type": "array", "items": {"type": "object", "properties": {
            "place": {"type": "string", "description": "a country, province or river"}, "cue": _CUE,
            "color": {"type": "string"}, "label": {"type": "boolean"}},
            "required": ["place", "cue"]}},
        "route": {"type": "array", "items": {"type": "object", "properties": {
            "waypoints": _PLACE_LIST, "cue": _CUE, "style": {"type": "string", "enum": ["solid", "dashed"]},
            "label": {"type": "string"}, "color": {"type": "string"},
            "mover": {"type": "string", "enum": ["ship", "plane", "none"]}}, "required": ["waypoints", "cue"]}},
        "arrow": {"type": "array", "items": {"type": "object", "properties": {
            "from": {"type": "string"}, "to": {"type": "string"}, "cue": _CUE, "label": {"type": "string"},
            "color": {"type": "string"}}, "required": ["from", "to", "cue"]}},
        "ring": {"type": "array", "items": {"type": "object", "properties": {
            "center": {"type": "string"}, "radius_km": {"type": "number"}, "cue": _CUE, "label": {"type": "string"}},
            "required": ["center", "radius_km", "cue"]}},
        "pin": {"type": "array", "items": {"type": "object", "properties": {
            "place": {"type": "string"}, "cue": _CUE, "label": {"type": "string"},
            "icon": {"type": "string", "enum": ["dot", "star", "x", "square"]}}, "required": ["place", "cue"]}},
        "labels": {"type": "array", "items": {"type": "object", "properties": {
            "place": {"type": "string"}, "text": {"type": "string"}, "cue": _CUE}, "required": ["place", "cue"]}},
        "caption": {"type": "object", "properties": {"text": {"type": "string"}, "highlight": {"type": "string"},
                                                     "cue": _CUE}, "required": ["text"]},
        "text": {"type": "string"}, "highlight": {"type": "string"},
        "value": {"type": "string"}, "label": {"type": "string"}, "sub": {"type": "string"},
        "quote_id": {"type": "string"},
        "title": {"type": "string"},
        "items": {"type": "array", "items": {"type": "string"}},
        "left": {"type": "object", "properties": {"name": {"type": "string"}, "rows": {
            "type": "array", "items": {"type": "array", "items": {"type": "string"}}}}, "required": ["name"]},
        "right": {"type": "object", "properties": {"name": {"type": "string"}, "rows": {
            "type": "array", "items": {"type": "array", "items": {"type": "string"}}}}, "required": ["name"]},
        "event_ids": {"type": "array", "items": {"type": "string"}},
        "dataset_id": {"type": "string"},
        "source_ids": {"type": "array", "items": {"type": "string"}},
        "query": {"type": "string", "description": "footage: 2-5 words naming what the camera sees"},
        "alt_query": {"type": "string", "description": "footage: a broader second query"},
        "place": {"type": "string", "description": "footage: a place the picture must show (rarely)"},
        "bg_footage": {"type": "string", "description": "cards: footage query for a blurred moving background"},
    },
    "required": ["type", "cue"],
}
DIRECTOR_SCHEMA = {
    "type": "object",
    "properties": {"beats": {"type": "array", "items": {"type": "object", "properties": {
        "beat_id": {"type": "string"}, "shots": {"type": "array", "items": SHOT_SCHEMA}},
        "required": ["beat_id", "shots"]}}},
    "required": ["beats"],
}


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------
def _norm_word(w: str) -> str:
    return re.sub(r"[^\w%$.]", "", w.lower()).strip(".")


def find_cue(words: list[list], cue: str | None, start_idx: int = 0) -> int | None:
    """Index of the first word of `cue` in words (list of [text, start, end]) at/after start_idx."""
    if not cue:
        return None
    target = [_norm_word(w) for w in str(cue).split() if _norm_word(w)]
    if not target:
        return None
    seq = [_norm_word(w[0]) for w in words]
    for lo in (start_idx, 0):
        for n in range(len(target), 0, -1):
            sub = target[:n]
            for i in range(lo, len(seq) - n + 1):
                if seq[i:i + n] == sub:
                    return i
            if n <= max(1, len(target) // 2):
                break
    return None


def place_points(p: geo.Place) -> list[tuple[float, float]]:
    """Points that should be in frame to show place p."""
    if p.bbox and p.kind in ("country", "admin1", "sea", "region", "river"):
        x0, y0, x1, y1 = p.bbox
        if x1 - x0 < 150:
            return [(x0, y0), (x1, y1), (x0, y1), (x1, y0)]
    return [p.lonlat]


ZOOM_SPAN = {"world": 14000.0, "continent": 5500.0, "region": 2200.0, "country": 700.0, "city": 140.0}


def camera_for(points: list[tuple[float, float]], zoom: str | None, W: int, H: int) -> geo.Camera:
    if zoom == "world" or not points:
        lon, lat = points[0] if points else (20.0, 20.0)
        return geo.Camera(lon, max(-40.0, min(50.0, lat)), H * 0.42)
    span = ZOOM_SPAN.get(zoom or "", 250.0)
    cam = geo.fit_camera(points, W, H, min_span_km=span if zoom != "country" else 250.0)
    if zoom in ("continent", "region"):
        max_r = W / (span / geo.EARTH_KM)
        cam = geo.Camera(cam.lon, cam.lat, min(cam.radius, max_r))
    return cam


def _cam_dict(c: geo.Camera) -> dict:
    return {"lon": round(c.lon, 4), "lat": round(c.lat, 4), "radius": round(c.radius, 2)}


def _same_view(a: geo.Camera, b: geo.Camera) -> bool:
    km = geo.great_circle_km((a.lon, a.lat), (b.lon, b.lat))
    view_km = 1920 / max(a.radius, 1) * geo.EARTH_KM
    return km < view_km * 0.08 and 0.85 < a.radius / b.radius < 1.18


NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(s: str) -> set[str]:
    return {n.replace(",", "") for n in NUM_RE.findall(s or "")}


# --------------------------------------------------------------------------------------------
def resolve_name(gaz, name: str, lonlat=None) -> geo.Place | None:
    """Resolve the messy place names research produces ("Kolkata (Syama Prasad Mookerjee Port)",
    "Buxar, Bihar", "Farakka Feeder Canal / Jangipur Barrage", "Rajshahi Division"): exact name;
    without the parenthesis (a state/province first if the name says so); as a state/province;
    each part of a composite name (only a nearby city or point if the dossier gave coordinates);
    else a point at the dossier's coordinates, labelled with the first part of the name."""
    p = gaz.resolve(name)
    if p:
        return p
    clean = re.sub(r"\s*\([^)]*\)", "", name).strip() or name
    admin = re.search(r"\s+(district|division|state|province|region|governorate)$", clean, flags=re.I)
    base = clean[:admin.start()].strip() if admin else clean
    p = (gaz.admin1(base) or gaz.resolve(base)) if admin else gaz.resolve(clean)
    if p:
        return p
    p = gaz.admin1(base)
    if p:
        return p
    parts = [x for x in re.split(r"\s*(?:/|,|;|\u2013|\u2014| - | and )\s*", base) if x]
    if len(parts) > 1:
        for part in parts:
            hit = gaz.resolve(part) or gaz.admin1(part)
            if hit is None:
                continue
            if not lonlat:
                return hit
            if hit.kind in ("city", "point", "port") and geo.great_circle_km(hit.lonlat, tuple(lonlat)) < 75:
                return hit
    if lonlat:
        return geo.Place(parts[0] if parts else base, "point", float(lonlat[0]), float(lonlat[1]))
    return None


class Planner:
    def __init__(self, *, dossier: dict, outline: dict, script: dict, audio: dict, style: str,
                 width: int | None = None, height: int | None = None):
        self.dossier, self.outline, self.script, self.audio = dossier, outline, script, audio
        self.style = style
        self.theme = themes.get(style)
        self.W, self.H = width or config.WIDTH, height or config.HEIGHT
        self.gaz = geo.gazetteer()
        self.places_cache: dict[str, geo.Place | None] = {}
        self.quotes = {q["id"]: q for q in dossier.get("quotes", [])}
        self.datasets = {d["id"]: d for d in dossier.get("datasets", [])}
        self.events = {e.get("id") or f"E{i + 1}": e for i, e in enumerate(dossier.get("timeline", []))}
        self.sources = {s["id"]: s for s in dossier.get("sources", [])}
        self.dossier_places = {p["name"]: p for p in dossier.get("places", []) if p.get("name")}
        self.warnings: list[str] = []

    # -- places ---------------------------------------------------------------------------
    def place(self, name: str | None) -> geo.Place | None:
        if not name:
            return None
        if name in self.places_cache:
            return self.places_cache[name]
        hint = self.dossier_places.get(name, {})
        lonlat = hint.get("lonlat") if isinstance(hint.get("lonlat"), (list, tuple)) and len(hint.get("lonlat")) == 2 else None
        p = resolve_name(self.gaz, name, lonlat)
        if p is None:
            self.warnings.append(f"unknown place: {name}")
        self.places_cache[name] = p
        return p

    def country(self, name: str | None) -> geo.Place | None:
        """A country for a flag (bar labels, comparison sides); no warning when it is not one."""
        p = self.gaz.resolve(name or "") if name else None
        return p if p is not None and p.kind == "country" else None

    # -- layout ---------------------------------------------------------------------------
    def layout(self) -> dict:
        """Absolute times for every beat (and title/chapter/outro cards)."""
        beats = self.script["beats"]
        chapters = {c["number"]: c for c in self.outline.get("chapters", [])}
        t = 0.25
        items: list[dict] = []
        cur_ch = None
        title_done = False
        for b in beats:
            ch = int(b.get("chapter", 0))
            if ch != cur_ch:
                if ch >= 1 and not title_done:
                    items.append({"kind": "title", "start": t, "duration": TITLE_SECONDS})
                    t += TITLE_SECONDS
                    title_done = True
                if ch >= 1:
                    info = chapters.get(ch, {"number": ch, "title": b.get("chapter_title", "")})
                    items.append({"kind": "chapter", "start": t, "duration": config.CHAPTER_CARD_SECONDS,
                                  "number": ch, "title": info.get("title", "")})
                    t += config.CHAPTER_CARD_SECONDS
                cur_ch = ch
            a = self.audio[b["id"]]
            items.append({"kind": "beat", "beat": b, "start": t, "duration": a["duration"], "words": a["words"],
                          "wav": a["wav"]})
            t += a["duration"] + config.BEAT_GAP_SECONDS
        items.append({"kind": "outro", "start": t, "duration": OUTRO_SECONDS})
        t += OUTRO_SECONDS
        return {"items": items, "duration": t}

    # -- direction ------------------------------------------------------------------------
    def direct(self, lay: dict, cached: dict | None = None) -> dict[str, list[dict]]:
        """Ask the director for shots, one chapter per call. Returns beat_id -> raw shots.
        `cached` (a previous timeline's "direction") is reused for chapters whose narration is
        unchanged, so re-planning after a planner fix costs no LLM call."""
        by_ch: dict[int, list[dict]] = {}
        for it in lay["items"]:
            if it["kind"] == "beat":
                by_ch.setdefault(int(it["beat"].get("chapter", 0)), []).append(it)
        out: dict[str, list[dict]] = {}
        self.raw_direction = out
        texts = (cached or {}).get("_narration", {})
        for ch in list(by_ch):
            its = by_ch[ch]
            if cached and all(texts.get(it["beat"]["id"]) == it["beat"]["narration"] and it["beat"]["id"] in cached
                              for it in its):
                for it in its:
                    out[it["beat"]["id"]] = cached[it["beat"]["id"]]
                del by_ch[ch]
        if cached and not by_ch:
            log("planner: reusing the director's shots for every chapter")
        context = self._director_context()
        prev_summary = "This is the start of the video."
        for ch, its in sorted(by_ch.items()):
            beats_view = [{"beat_id": it["beat"]["id"], "seconds": round(it["duration"], 1),
                           "narration": it["beat"]["narration"],
                           "visual_intent": it["beat"].get("visual_intent", ""),
                           "fact_ids": it["beat"].get("fact_ids", [])} for it in its]
            try:
                res = llm.json("visual_director", DIRECTOR_SCHEMA, effort="medium",
                               style=self.style, style_guide=STYLE_GUIDES.get(self.style, ""),
                               footage_rules=self.footage_rules(),
                               chapter=ch, beats=beats_view, previous=prev_summary,
                               max_shot_seconds=config.MAX_SHOT_SECONDS, **context)
                for bb in res.get("beats", []):
                    out[str(bb.get("beat_id"))] = bb.get("shots") or []
                last = [s for it in its for s in out.get(it["beat"]["id"], [])][-3:]
                prev_summary = "Previous shots (end of last chapter): " + "; ".join(
                    f"{s.get('type')} {s.get('focus') or s.get('text') or s.get('value') or ''}" for s in last)
            except Exception as e:  # noqa: BLE001 - any failure falls back to rules for this chapter
                self.warnings.append(f"director failed for chapter {ch}: {e}")
                log(f"planner: director failed for chapter {ch} ({e}); using rules")
        return out

    def footage_share(self) -> float:
        if not config.FOOTAGE_ENABLED:
            return 0.0
        return config.FOOTAGE_SHARE if config.FOOTAGE_SHARE >= 0 else FOOTAGE_SHARE_BY_STYLE.get(self.style, 0.2)

    def footage_rules(self) -> str:
        share = self.footage_share()
        if share <= 0:
            return "Stock footage is not available for this video: never use footage shots or bg_footage."
        return FOOTAGE_RULES.replace("{share}", str(int(round(share * 100))))

    def _director_context(self) -> dict:
        d = self.dossier
        places = []
        for p in d.get("places", []):
            gp = self.place(p.get("name"))
            if gp:
                places.append({"name": p["name"], "kind": gp.kind, "why": p.get("why", "")})
        return {
            "places": places,
            "datasets": [{"id": x["id"], "title": x.get("title"), "kind": x.get("kind"), "unit": x.get("unit"),
                          "n": len(x.get("items") or x.get("series") or [])} for x in d.get("datasets", [])],
            "quotes": [{"id": q["id"], "who": q.get("who"), "text": q.get("text")} for q in d.get("quotes", [])],
            "events": [{"id": k, "date": e.get("date"), "event": e.get("event")} for k, e in self.events.items()],
            "headline_sources": [{"id": s["id"], "publisher": s.get("publisher"), "title": s.get("title"),
                                  "date": s.get("date")} for s in d.get("sources", [])
                                 if s.get("type") == "news" and s.get("title")][:30],
        }

    # -- resolution -----------------------------------------------------------------------
    def build(self, use_llm: bool = True, cached_direction: dict | None = None) -> dict:
        self._ds_used: set[str] = set()
        lay = self.layout()
        directed = self.direct(lay, cached_direction) if use_llm else {}
        self.raw_direction = dict(getattr(self, "raw_direction", {}) or {})
        self.raw_direction["_narration"] = {it["beat"]["id"]: it["beat"]["narration"]
                                            for it in lay["items"] if it["kind"] == "beat"}
        shots: list[dict] = []
        sfx: list[dict] = []
        chapters_tl: list[dict] = []
        last_map_cam: geo.Camera | None = None
        for it in lay["items"]:
            if it["kind"] == "title":
                shots.append({"type": "title", "start": it["start"], "duration": it["duration"],
                              "text": self.outline.get("title", ""), "subtitle": self.outline.get("subtitle", ""),
                              "transition": {"type": "fade", "duration": 0.4},
                              "backdrop": _cam_dict(last_map_cam) if last_map_cam else None})
                sfx.append({"t": it["start"], "kind": "hit", "gain_db": -2})
                continue
            if it["kind"] == "chapter":
                shots.append({"type": "chapter", "start": it["start"], "duration": it["duration"],
                              "number": it["number"], "title": it["title"],
                              "transition": {"type": "wipe", "duration": 0.45},
                              "backdrop": _cam_dict(last_map_cam) if last_map_cam else None})
                if chapters_tl:
                    chapters_tl[-1]["end"] = it["start"]
                chapters_tl.append({"number": it["number"], "title": it["title"], "start": it["start"]})
                sfx.append({"t": it["start"], "kind": "whoosh", "gain_db": -4})
                sfx.append({"t": it["start"] + 0.25, "kind": "hit", "gain_db": -3})
                continue
            if it["kind"] == "outro":
                shots.append({"type": "title", "start": it["start"], "duration": it["duration"],
                              "text": config.CHANNEL_NAME, "subtitle": self.outline.get("outro_line", ""),
                              "transition": {"type": "fade", "duration": 0.6},
                              "backdrop": _cam_dict(last_map_cam) if last_map_cam else None})
                continue
            beat_shots = self._resolve_beat(it, directed.get(it["beat"]["id"]), last_map_cam)
            for s in beat_shots:
                if s["type"] == "map":
                    last_map_cam = end_camera(s)
                elif "backdrop" not in s and last_map_cam is not None:
                    s["backdrop"] = _cam_dict(last_map_cam)
            shots.extend(beat_shots)
        if chapters_tl:
            chapters_tl[-1]["end"] = lay["duration"] - OUTRO_SECONDS
        shots = self._fix_continuity(shots, lay["duration"])
        sfx += self._sfx_for(shots)
        return {
            "width": self.W, "height": self.H, "fps": config.FPS, "style": self.style,
            "duration": round(lay["duration"], 3), "shots": shots, "chapters": chapters_tl,
            "voice": [{"start": it["start"], "wav": it["wav"], "beat_id": it["beat"]["id"]}
                      for it in lay["items"] if it["kind"] == "beat"],
            "words": [[w[0], round(it["start"] + w[1], 3), round(it["start"] + w[2], 3)]
                      for it in lay["items"] if it["kind"] == "beat" for w in it["words"]],
            "sfx": sorted(sfx, key=lambda e: e["t"]),
            "music": self._music_sections(lay),
            "warnings": self.warnings,
            "direction": getattr(self, "raw_direction", {}),
        }

    def _resolve_beat(self, it: dict, raw: list[dict] | None, last_cam: geo.Camera | None) -> list[dict]:
        words = it["words"]
        beat_start, beat_dur = it["start"], it["duration"] + config.BEAT_GAP_SECONDS
        raw = [s for s in (raw or []) if isinstance(s, dict) and s.get("type") in SHOT_TYPES]
        resolved: list[tuple[float, dict]] = []
        idx = 0
        for k, s in enumerate(raw):
            wi = find_cue(words, s.get("cue"), idx)
            if wi is None:
                wi = 0 if k == 0 else None
            if wi is None:
                # spread unanchored shots evenly in the remaining time
                t_rel = beat_dur * k / max(len(raw), 1)
            else:
                idx = wi
                t_rel = max(0.0, words[wi][1] - 0.2) if k else 0.0
            shot = self._resolve_shot(s, words)
            if shot is not None:
                resolved.append((t_rel, shot))
        if not resolved:
            resolved = [(s.pop("_t", 0.0), s) for s in self._fallback(it)]
        resolved.sort(key=lambda x: x[0])
        resolved[0] = (0.0, resolved[0][1])
        # every shot gets at least its type's minimum screen time: a shot cued too soon after
        # the previous one is delayed; shots that no longer fit in the beat are dropped
        merged: list[tuple[float, dict]] = []
        for t_rel, shot in resolved:
            if merged:
                pt, ps = merged[-1]
                t_rel = max(t_rel, pt + MIN_BY_TYPE.get(ps["type"], MIN_SHOT))
            merged.append((t_rel, shot))
        while len(merged) > 1:
            t_last, last = merged[-1]
            need = MIN_BY_TYPE.get(last["type"], MIN_SHOT) * 0.8
            if beat_dur - t_last >= need:
                break
            # pull the last shot earlier if the one before can spare the time, else drop it
            t_prev, prev = merged[-2]
            t_new = beat_dur - need
            if t_new - t_prev >= MIN_BY_TYPE.get(prev["type"], MIN_SHOT):
                merged[-1] = (t_new, last)
                break
            merged.pop()
        out = []
        for k, (t_rel, shot) in enumerate(merged):
            end = merged[k + 1][0] if k + 1 < len(merged) else beat_dur
            shot["start"] = round(beat_start + t_rel, 3)
            shot["duration"] = round(end - t_rel, 3)
            shot["beat_id"] = it["beat"]["id"]
            self._localize_times(shot, words, t_rel)
            if shot["type"] == "footage":
                fb = self._spoken_card(words, t_rel, end)
                if fb:
                    shot["fallback_text"] = fb
            out.append(shot)
        return out

    def _spoken_card(self, words: list[list], t0: float, t1: float) -> dict | None:
        """Kinetic text of the words spoken between t0 and t1 (a footage shot's fallback)."""
        idx = [i for i, w in enumerate(words) if t0 - 0.05 <= w[1] < t1]
        if not idx:
            return None
        sel = idx[:9]
        fb = {"type": "text", "text": " ".join(words[i][0] for i in sel).strip(), "highlight": "", "_word_idx": sel}
        self._localize_times(fb, words, t0)
        return fb

    def _localize_times(self, shot: dict, words: list[list], t_shot: float) -> None:
        """Turn element cues (word indices) into seconds from the shot start."""
        def at_for(el: dict, default: float) -> float:
            wi = el.pop("_wi", None)
            if wi is None:
                return default
            return round(max(0.15, words[wi][1] - t_shot - 0.1), 3)

        dflt = 0.4
        for key in ("highlight", "river", "route", "arrow", "ring", "pin", "label", "measure") if shot["type"] == "map" else ():
            for j, el in enumerate(shot.get(key, []) or []):
                el["at"] = at_for(el, dflt + 0.35 * j)
        cap = shot.get("caption")
        if cap:
            cap["at"] = at_for(cap, 0.5)
        if shot["type"] == "text":
            # kinetic text: each displayed word appears when it is spoken
            times, tw = [], shot.get("_word_idx") or []
            for wi in tw:
                times.append(round(max(0.05, words[wi][1] - t_shot - 0.05), 3) if wi is not None else None)
            if times and all(x is not None for x in times):
                shot["word_times"] = times
            shot.pop("_word_idx", None)
        if shot["type"] == "stat":
            # the picture may lead the voice a little, never trail an empty card
            shot["at"] = min(at_for(shot, 0.25), 0.9) if "_wi" in shot else 0.25
        if shot["type"] in ("list", "timeline"):
            key = "items" if shot["type"] == "list" else "events"
            prev = 0.0
            for j, el in enumerate(shot.get(key, []) or []):
                if isinstance(el, dict):
                    el["at"] = max(at_for(el, prev + 0.6), prev + 0.35)
                    prev = el["at"]

    def _resolve_shot(self, s: dict, words: list[list]) -> dict | None:
        typ = s["type"]
        narration = " ".join(w[0] for w in words)
        self._narr = narration
        th = self.theme
        if typ == "map":
            return self._resolve_map(s, words)
        if typ == "footage":
            q = _clean_query(s.get("query"))
            if not q or not config.FOOTAGE_ENABLED:
                return None
            out = {"type": "footage", "query": q, "alt_query": _clean_query(s.get("alt_query")), "narration": narration}
            if s.get("place"):
                out["place"] = str(s["place"]).strip()[:60]
                out["label"] = str(s.get("label") or s["place"]).strip()[:48]
            cap = s.get("caption")
            if isinstance(cap, str):
                cap = {"text": cap}
            if isinstance(cap, dict) and cap.get("text"):
                wi = find_cue(words, cap.get("cue"), 0)
                out["caption"] = {"text": str(cap["text"])[:60], "highlight": cap.get("highlight") or "",
                                  **({"_wi": wi} if wi is not None else {})}
            return self._common(s, out)
        if typ == "stat":
            val = str(s.get("value") or "").strip()
            if not val or not _numbers(val) or not _numbers(val) <= _numbers(narration):
                self.warnings.append(f"stat dropped (value not in narration): {val!r}")
                return None
            out = {"type": "stat", "value": val, "label": _card_label(s.get("label") or ""),
                   "sub": _card_label(s.get("sub") or "", 70)}
            wi = None
            for n in _numbers(val):
                wi = next((i for i, w in enumerate(words) if n in _numbers(w[0])), None)
                if wi is not None:
                    break
            if wi is not None:
                out["_wi"] = wi
            return self._common(s, out)
        if typ == "text":
            txt = str(s.get("text") or "").strip()
            if not txt:
                return None
            # display only what is said: map each display word to a narration word
            idx, start = [], 0
            for w in txt.split():
                j = next((i for i in range(start, len(words)) if _norm_word(words[i][0]) == _norm_word(w)), None)
                idx.append(j)
                if j is not None:
                    start = j + 1
            if sum(1 for j in idx if j is not None) < 0.7 * len(idx):
                self.warnings.append(f"text card not from narration, dropped: {txt[:60]!r}")
                return None
            return self._common(s, {"type": "text", "text": txt, "highlight": s.get("highlight") or "",
                                    "_word_idx": idx})
        if typ == "quote":
            q = self.quotes.get(str(s.get("quote_id")))
            if not q:
                return None
            hl = s.get("highlight") or ""
            if hl and hl.lower() not in q["text"].lower():
                hl = ""
            return self._common(s, {"type": "quote", "text": q["text"], "who": _no_notes(q.get("who", "")),
                                    "role": _no_notes(q.get("role", "")), "date": q.get("date", ""), "highlight": hl,
                                    "source": self._source_note(q.get("source_ids") or [q.get("source_id")])})
        if typ == "list":
            items = [str(x) for x in (s.get("items") or []) if str(x).strip()][:6]
            if len(items) < 2:
                return None
            out_items = []
            for j, x in enumerate(items):
                el = {"text": x}
                wi = find_cue(words, x, 0)
                if wi is not None:
                    el["_wi"] = wi
                out_items.append(el)
            return self._common(s, {"type": "list", "title": s.get("title") or "", "items": out_items})
        if typ == "compare":
            sides = []
            for side in (s.get("left"), s.get("right")):
                if not side or not side.get("name"):
                    return None
                p = self.country(side["name"])
                rows = [[str(r[0]), str(r[1])] for r in (side.get("rows") or []) if isinstance(r, list) and len(r) >= 2][:3]
                for r in rows:
                    if _numbers(r[1]) and not _numbers(r[1]) <= self._dossier_numbers():
                        self.warnings.append(f"compare row not in dossier: {r}")
                        return None
                sides.append({"name": side["name"], "iso2": (p.iso2.lower() if p and p.iso2 else None), "rows": rows})
            return self._common(s, {"type": "compare", "left": sides[0], "right": sides[1]})
        if typ == "timeline":
            evs = [self.events[e] for e in (s.get("event_ids") or []) if e in self.events][:6]
            if len(evs) < 2:
                return None
            events = []
            for e in evs:
                el = {"date": _short_date(e.get("date", "")), "label": e.get("short") or _shorten(e.get("event", ""), 40)}
                wi = find_cue(words, el["date"], 0)
                if wi is not None:
                    el["_wi"] = wi
                events.append(el)
            return self._common(s, {"type": "timeline", "events": events})
        if typ == "headlines":
            items = []
            for sid in (s.get("source_ids") or [])[:3]:
                src = self.sources.get(sid)
                if src and src.get("title"):
                    items.append({"outlet": src.get("publisher", ""), "date": src.get("date", ""),
                                  "headline": src["title"], "highlight": True})
            if not items:
                return None
            return self._common(s, {"type": "headlines", "items": items})
        if typ in ("bars", "line", "share"):
            if typ == "share":
                val = str(s.get("value") or "")
                if "%" not in val or not _numbers(val) <= _numbers(narration):
                    return None
                return self._common(s, {"type": "share", "value": val, "label": s.get("label") or ""})
            ds = self.datasets.get(str(s.get("dataset_id")))
            if not ds:
                return None
            used = self.__dict__.setdefault("_ds_used", set())
            if str(s.get("dataset_id")) in used:
                return None         # one chart per dataset: a repeat says nothing new
            out = {"type": typ, "title": ds.get("title", ""),
                   "subtitle": _plain_subtitle(ds.get("subtitle") or ds.get("unit_label", "")),
                   "unit": ds.get("unit", ""), "source": self._source_note(ds.get("source_ids", []))}
            if typ == "bars":
                items = ds.get("items") or []
                if len(items) < 2:
                    return None
                out["items"] = []
                for x in items[:10]:
                    p = self.country(x.get("label"))
                    out["items"].append({"label": x["label"], "value": float(x["value"]),
                                         **({"iso2": p.iso2.lower()} if p and p.iso2 and p.kind == "country" else {})})
                out["highlight"] = s.get("highlight") or ""
            else:
                series = ds.get("series") or []
                if not series or not _year_axis(series):
                    return None     # an x axis of indices ("month 0, 2, 5") means nothing on screen
                out["series"] = [{"name": sr.get("name", ""), "points": sr["points"]} for sr in series[:3]]
                out["annotations"] = ds.get("annotations", [])[:2]
            used.add(str(s.get("dataset_id")))
            return self._common(s, out)
        return None

    def _common(self, s: dict, out: dict) -> dict:
        tr = s.get("transition") or "cut"
        if tr != "cut":
            out["transition"] = {"type": tr, "duration": 0.45}
        if out.get("type") in CARD_TYPES and s.get("bg_footage") and self.footage_share() > 0:
            q = _clean_query(s.get("bg_footage"))
            if q:
                out["bg_query"] = q
                out.setdefault("narration", getattr(self, "_narr", ""))
        return out

    def _dossier_numbers(self) -> set[str]:
        if not hasattr(self, "_dnums"):
            nums: set[str] = set()
            for f in self.dossier.get("facts", []):
                nums |= _numbers(f.get("claim", "")) | _numbers(str(f.get("value", "")))
            self._dnums = nums
        return self._dnums

    def _source_note(self, ids: list) -> str:
        pubs = []
        for i in ids or []:
            src = self.sources.get(i)
            if src and src.get("publisher") and src["publisher"] not in pubs:
                pubs.append(src["publisher"])
        return ", ".join(pubs[:3])

    @staticmethod
    def _els(s: dict, key: str, field: str = "place") -> list[dict]:
        """Elements of a shot, tolerating bare strings where an object was expected."""
        out = []
        val = s.get(key) or []
        if isinstance(val, (str, dict)):
            val = [val]
        for el in val:
            if isinstance(el, str):
                el = {field: el}
            if isinstance(el, dict):
                out.append(el)
        return out

    def _resolve_map(self, s: dict, words: list[list]) -> dict | None:
        th = self.theme
        pts: list[tuple[float, float]] = []
        out: dict[str, Any] = {"type": "map"}

        def color(c, default="accent"):
            return list(themes.color(th, c, default))

        def cue_wi(el):
            wi = find_cue(words, el.get("cue"), 0)
            return {"_wi": wi} if wi is not None else {}

        hl = []
        for j, h in enumerate(self._els(s, "highlight", "place")):
            p = self.place(h.get("place"))
            if p and p.kind == "river":
                out.setdefault("river", []).append({"name": p.name, "label": bool(h.get("label", True)),
                                                    **({"color": color(h.get("color"))} if h.get("color") else {}),
                                                    **cue_wi(h)})
                pts += place_points(p)
                continue
            if not p or p.kind not in ("country", "admin1"):
                continue
            entry = {"name": p.name, "iso3": p.iso3, "color": color(h.get("color"), "accent" if j == 0 else f"p{j}"),
                     "label": bool(h.get("label", True)), **cue_wi(h)}
            if p.kind == "admin1":
                entry.update({"layer": "admin1", "layer_name": p.layer})
            hl.append(entry)
            pts += place_points(p)
        out["highlight"] = hl
        routes = []
        for r in self._els(s, "route", "waypoints"):
            wps = [self.place(n) for n in r.get("waypoints") or []]
            wps = [p for p in wps if p]
            if len(wps) < 2:
                continue
            routes.append({"points": [list(p.lonlat) for p in wps], "style": r.get("style") or "dashed",
                           "label": r.get("label") or "", "color": color(r.get("color"), "accent2"),
                           "mover": None if r.get("mover") in (None, "none") else r.get("mover"),
                           "dur": 2.2, **cue_wi(r)})
            pts += [p.lonlat for p in wps]
        out["route"] = routes
        arrows = []
        for a in self._els(s, "arrow", "from"):
            pa, pb = self.place(a.get("from")), self.place(a.get("to"))
            if not pa or not pb:
                continue
            arrows.append({"from": list(pa.lonlat), "to": list(pb.lonlat), "label": a.get("label") or "",
                           "color": color(a.get("color"), "accent"), "dur": 1.1, **cue_wi(a)})
            pts += [pa.lonlat, pb.lonlat]
        out["arrow"] = arrows
        rings = []
        for r in self._els(s, "ring", "center"):
            p = self.place(r.get("center"))
            try:
                rk = float(r.get("radius_km"))
            except (TypeError, ValueError):
                continue
            if not p or not (5 <= rk <= 5000):
                continue
            rings.append({"center": list(p.lonlat), "radius_km": rk, "label": r.get("label") or f"{int(rk):,} km",
                          **cue_wi(r)})
            pts.append(p.lonlat)
            # make sure the whole ring fits
            dlat = rk / 111.0
            pts += [(p.lon, p.lat + dlat), (p.lon, p.lat - dlat)]
        out["ring"] = rings
        pins = []
        for pn in self._els(s, "pin", "place"):
            p = self.place(pn.get("place"))
            if not p:
                continue
            pins.append({"lonlat": list(p.lonlat), "label": pn.get("label") or p.name, "icon": pn.get("icon") or "dot",
                         "pulse": True, **cue_wi(pn)})
            pts.append(p.lonlat)
        out["pin"] = pins
        labels = []
        for lb in self._els(s, "labels", "place"):
            p = self.place(lb.get("place"))
            if not p:
                continue
            kind = "sea" if p.kind == "sea" else ("country" if p.kind == "country" else "city")
            labels.append({"text": lb.get("text") or p.name, "lonlat": list(p.lonlat), "kind": kind, **cue_wi(lb)})
            pts.append(p.lonlat)
        out["label"] = labels
        focus = [self.place(n) for n in s.get("focus") or []]
        focus = [p for p in focus if p]
        fpts = [pt for p in focus for pt in place_points(p)]
        cam_pts = fpts or pts
        if not cam_pts:
            return None
        cam = camera_for(cam_pts, s.get("zoom"), self.W, self.H)
        out["camera"] = _cam_dict(cam)
        cap = s.get("caption")
        if isinstance(cap, str):
            cap = {"text": cap}
        if isinstance(cap, dict) and cap.get("text"):
            out["caption"] = {"text": str(cap["text"])[:60], "highlight": cap.get("highlight") or "", **cue_wi(cap)}
        return self._common(s, out)

    # -- continuity -----------------------------------------------------------------------
    def _fix_continuity(self, shots: list[dict], total: float) -> list[dict]:
        out: list[dict] = []
        prev_cam: geo.Camera | None = None
        last_map: dict | None = None
        first_map = True
        for s in shots:
            if s["type"] == "map":
                cam = geo.Camera(**s["camera"])
                if first_map:
                    # open on the globe and dive in (the RealLifeLore/Wendover establishing move)
                    globe = geo.Camera(cam.lon - 25, max(-30.0, min(45.0, cam.lat - 5)), self.H * 0.42)
                    s["camera_from"] = _cam_dict(globe)
                    s["fly"] = min(3.0, max(1.8, s["duration"] * 0.45))
                    first_map = False
                elif prev_cam is not None and not _same_view(prev_cam, cam):
                    km = geo.great_circle_km((prev_cam.lon, prev_cam.lat), (cam.lon, cam.lat))
                    s["camera_from"] = _cam_dict(prev_cam)
                    s["fly"] = round(min(2.6, 1.1 + km / 5000.0 + abs(math.log(cam.radius / prev_cam.radius)) * 0.35), 2)
                    s.pop("transition", None)   # the flight is the transition
                elif prev_cam is not None:
                    s["camera"] = _cam_dict(prev_cam)
                    s.pop("transition", None)
                # push elements after the flight
                fly = float(s.get("fly", 0))
                for key in ("highlight", "river", "route", "arrow", "ring", "pin", "label"):
                    for el in s.get(key, []) or []:
                        el["at"] = max(float(el.get("at", 0.4)), fly * 0.85 if key != "highlight" else fly * 0.6)
                if s.get("caption"):
                    s["caption"]["at"] = max(float(s["caption"].get("at", 0.5)), fly * 0.7)
                prev_cam = end_camera(s)
                # split long shots: continuation pushes in on the latest element
                pieces = self._split_map(s)
                if len(pieces) > 1:
                    prev_cam = end_camera(pieces[-1])
                out.extend(pieces)
                last_map = pieces[-1]
                continue
            if s["type"] == "footage":
                for piece in self._split_footage(s):
                    bd = piece.pop("backdrop", None)
                    if last_map is not None and prev_cam is not None:
                        piece["fallback"] = self._back_to_map(last_map, prev_cam, float(piece["start"]),
                                                              float(piece["duration"]))
                    elif piece.get("fallback_text"):
                        piece["fallback"] = dict(piece["fallback_text"], **({"backdrop": bd} if bd else {}))
                    if piece.get("fallback"):
                        piece["fallback"]["from_footage"] = f"{piece.get('beat_id')}|{piece['query']}"
                    piece.pop("fallback_text", None)
                    out.append(piece)
                continue
            limit = STATIC_MAX.get(s["type"])
            if limit and last_map is not None and prev_cam is not None and float(s["duration"]) > limit * 1.3:
                # a card held too long: cut back to the map we were on (RealLifeLore returns to the
                # map between graphics), everything already drawn, the camera easing in
                back = self._back_to_map(last_map, prev_cam, float(s["start"]) + limit,
                                         float(s["duration"]) - limit)
                s["duration"] = round(limit, 3)
                out.extend([s, back])
                prev_cam = end_camera(back)
                last_map = back
                continue
            out.append(s)
        # sanity: contiguous, non-overlapping, covering the whole video
        for a, b in zip(out, out[1:]):
            a["duration"] = round(max(0.2, float(b["start"]) - float(a["start"])), 3)
        if out:
            out[-1]["duration"] = round(total - float(out[-1]["start"]), 3)
        return self._footage_budget(out, total)

    def _split_footage(self, s: dict) -> list[dict]:
        """A long footage shot becomes a montage: several clips of the same subject, each a few
        seconds, as editors cut B-roll (the footage stage picks a different clip for each)."""
        dur = float(s["duration"])
        if dur <= FOOTAGE_PIECE * 1.4:
            return [s]
        n = int(math.ceil(dur / FOOTAGE_PIECE))
        part = dur / n
        pieces = []
        for k in range(n):
            p = {kk: vv for kk, vv in s.items() if kk not in ("caption", "fallback_text", "transition") or k == 0}
            p["start"] = round(float(s["start"]) + part * k, 3)
            p["duration"] = round(part, 3)
            p["part"] = k
            if k:
                p.pop("label", None)
                fb = s.get("fallback_text")
                if fb:
                    # the same spoken words, already on screen where they were said before this piece
                    p["fallback_text"] = dict(fb, word_times=[round(w - part * k, 3) for w in fb.get("word_times", [])])
            pieces.append(p)
        return pieces

    def _footage_budget(self, shots: list[dict], total: float) -> list[dict]:
        """Keep footage to its share of the runtime and at most MAX_FOOTAGE_RUN shots in a row;
        shots over the limit take their fallback (the map or the spoken words)."""
        def is_f(i: int) -> bool:
            return 0 <= i < len(shots) and shots[i]["type"] == "footage"

        def demote(i: int) -> None:
            s = shots[i]
            fb = s.get("fallback")
            if fb:
                fb = dict(fb, start=s["start"], duration=s["duration"], beat_id=s.get("beat_id"))
                shots[i] = fb
            else:
                shots[i] = {"type": "text", "text": "", "start": s["start"], "duration": s["duration"]}
                if i > 0:   # nothing to show instead: the previous picture holds
                    shots[i - 1]["duration"] = round(float(shots[i - 1]["duration"]) + float(s["duration"]), 3)
                    shots[i]["_drop"] = True

        run = 0
        for i in range(len(shots)):
            run = run + 1 if is_f(i) else 0
            if run > MAX_FOOTAGE_RUN:
                demote(i)
                run = 0
        limit = max(config.FOOTAGE_MAX_SHARE, self.footage_share()) * total
        foot = [i for i in range(len(shots)) if is_f(i)]
        used = sum(float(shots[i]["duration"]) for i in foot)
        # demote the footage shots that sit in runs first, then the latest ones
        for i in sorted(foot, key=lambda i: (-(is_f(i - 1) + is_f(i + 1)), -i)):
            if used <= limit:
                break
            used -= float(shots[i]["duration"])
            demote(i)
        out = [s for s in shots if not s.get("_drop")]
        n_f = sum(s["type"] == "footage" for s in out)
        if n_f:
            share = sum(float(s["duration"]) for s in out if s["type"] == "footage") / max(total, 1)
            log(f"planner: {n_f} footage shots, {share:.0%} of the runtime")
        return out

    def _back_to_map(self, m: dict, cam: geo.Camera, start: float, dur: float) -> dict:
        return back_to_map(m, cam, start, dur, self.W)

    def _split_map(self, s: dict) -> list[dict]:
        dur = float(s["duration"])
        limit = config.MAX_SHOT_SECONDS
        if dur <= limit * 1.25:
            return [s]
        n = int(math.ceil(dur / limit))
        part = dur / n
        pieces = []
        base = dict(s)
        base["duration"] = round(part, 3)
        pieces.append(base)
        cam = end_camera(base)
        for k in range(1, n):
            nxt = {kk: vv for kk, vv in s.items() if kk not in ("camera_from", "fly", "transition")}
            t_off = part * k
            # elements already on screen stay (fully drawn); later ones keep their cue time
            for key in ("highlight", "river", "route", "arrow", "ring", "pin", "label"):
                els = []
                for el in s.get(key, []) or []:
                    e2 = dict(el)
                    e2["at"] = round(float(el.get("at", 0)) - t_off, 3)
                    if e2["at"] < 0:
                        e2["at"] = -10.0
                    els.append(e2)
                nxt[key] = els
            if s.get("caption"):
                c2 = dict(s["caption"])
                c2["at"] = -10.0 if float(c2.get("at", 0)) - t_off < 0 else float(c2["at"]) - t_off
                nxt["caption"] = c2
            target = self._push_target(nxt) or (cam.lon, cam.lat)
            zoom = 1.35 if k % 2 else 1 / 1.2
            nc = geo.Camera(cam.lon + (target[0] - cam.lon) * 0.5, cam.lat + (target[1] - cam.lat) * 0.5,
                            min(cam.radius * zoom, self.W / (90 / geo.EARTH_KM)))
            nxt["camera_from"] = _cam_dict(cam)
            nxt["camera"] = _cam_dict(nc)
            nxt["fly"] = 1.4
            nxt["start"] = round(float(s["start"]) + t_off, 3)
            nxt["duration"] = round(part, 3)
            nxt["continuation"] = True
            pieces.append(nxt)
            cam = end_camera(nxt)
        return pieces

    @staticmethod
    def _push_target(shot: dict) -> tuple[float, float] | None:
        for key in ("pin", "ring", "arrow", "route"):
            els = shot.get(key) or []
            if els:
                el = els[-1]
                if key == "pin":
                    return tuple(el["lonlat"])
                if key == "ring":
                    return tuple(el["center"])
                if key == "arrow":
                    return tuple(el["to"])
                pts = el["points"]
                return tuple(pts[len(pts) // 2])
        return None

    # -- fallback -------------------------------------------------------------------------
    def _fallback(self, it: dict) -> list[dict]:
        words = it["words"]
        narration = it["beat"]["narration"]
        names = []
        toks = [re.sub(r"[^\w'-]", "", w[0]) for w in words]
        i = 0
        while i < len(toks):
            hit = None
            for n in (4, 3, 2, 1):
                cand = " ".join(toks[i:i + n])
                if not cand or not cand[0].isupper():
                    continue
                p = self.gaz.resolve(cand)
                if p and p.kind in ("country", "sea", "city", "point", "region", "admin1", "river"):
                    hit = (cand, p, n)
                    break
            if hit:
                names.append((i, hit[0], hit[1]))
                i += hit[2]
            else:
                i += 1
        shots = []
        if names:
            raw = {"type": "map", "cue": words[0][0],
                   "highlight": [{"place": nm, "cue": words[i][0]} for i, nm, p in names
                                 if p.kind in ("country", "river")][:4],
                   "pin": [{"place": nm, "cue": words[i][0]} for i, nm, p in names if p.kind in ("city", "point")][:3],
                   "labels": [{"place": nm, "cue": words[i][0]} for i, nm, p in names if p.kind == "sea"][:2]}
            m = self._resolve_map(raw, words)
            if m:
                shots.append(m)
        nums = [w for w in words if NUM_RE.search(w[0]) and not re.fullmatch(r"1[89]\d\d|20\d\d[.,]?", w[0])]
        if nums and (not shots or it["duration"] > 6):
            w = nums[0]
            k = words.index(w)
            val = " ".join(x[0] for x in words[k:k + 2]).rstrip(".,;:")
            if not re.search(r"(million|billion|trillion|thousand|percent|%)", val, re.I):
                val = w[0].rstrip(".,;:")
            label = " ".join(x[0] for x in words[k + 2:k + 9]).rstrip(".,;:")
            shots.append({"type": "stat", "value": val, "label": label, "_wi": k})
        if not shots and self.footage_share() > 0:
            q = suggest_query(narration)
            if q:
                shots.append({"type": "footage", "query": q, "alt_query": " ".join(q.split()[:2]),
                              "narration": narration})
        if not shots:
            sent = re.split(r"(?<=[.?!])\s+", narration)
            best = max(sent, key=lambda x: (x.endswith("?"), -abs(len(x.split()) - 10)))
            st = self._resolve_shot({"type": "text", "cue": best.split()[0], "text": best}, words)
            shots.append(st or {"type": "text", "text": best})
        # the second shot (a number) comes in when the number is spoken
        if len(shots) > 1:
            wi = shots[1].get("_wi")
            t1 = max(0.0, words[wi][1] - 0.3) if wi is not None else it["duration"] / 2
            if t1 >= MIN_SHOT and it["duration"] - t1 >= MIN_SHOT:
                shots[1]["_t"] = t1
                return shots[:2]
        return shots[:1]

    # -- sound ----------------------------------------------------------------------------
    def _sfx_for(self, shots: list[dict]) -> list[dict]:
        ev = []
        for s in shots:
            t0 = float(s["start"])
            if s["type"] == "map":
                if s.get("camera_from") and not s.get("continuation"):
                    ev.append({"t": t0, "kind": "whoosh", "gain_db": -8})
                for p in s.get("pin", []) or []:
                    if float(p.get("at", 0)) >= 0:
                        ev.append({"t": t0 + float(p["at"]), "kind": "pop", "gain_db": -10})
            elif s["type"] == "stat":
                at = float(s.get("at", 0.25))
                for k in range(8):
                    ev.append({"t": t0 + at + k * 0.09 * (1 + k * 0.25), "kind": "tick", "gain_db": -14 - k})
            tr = (s.get("transition") or {}).get("type")
            if tr in ("push", "wipe", "zoom"):
                ev.append({"t": t0 - 0.1, "kind": "whoosh", "gain_db": -10})
        return ev

    def _music_sections(self, lay: dict) -> list[dict]:
        secs = []
        energy = 0.35
        last = 0.0
        for it in lay["items"]:
            if it["kind"] in ("chapter", "title"):
                secs.append({"start": last, "end": it["start"], "energy": energy, "kind": "body" if last else "intro"})
                secs.append({"start": it["start"], "end": it["start"] + it["duration"], "energy": 0.8, "kind": "lift"})
                last = it["start"] + it["duration"]
                energy = 0.75 if energy < 0.6 else 0.58
            if it["kind"] == "outro":
                secs.append({"start": last, "end": it["start"], "energy": energy, "kind": "body"})
                secs.append({"start": it["start"], "end": it["start"] + it["duration"], "energy": 0.4, "kind": "outro"})
        return secs


_NOTE_WORDS = r"believed|not confirmed|unconfirmed|unverified|unclear|uncertain|possibly|probably|presumably|" \
              r"likely|retrieved|according to the dossier|name not|not named|unnamed in|identity"


def _no_notes(s: str) -> str:
    """Research notes are not for the screen: "Malaysia's Defence Minister (believed to be X; name
    not confirmed in retrieved text)" -> "Malaysia's Defence Minister"."""
    s = re.sub(rf"\s*[\(\[][^\)\]]*\b(?:{_NOTE_WORDS})\b[^\)\]]*[\)\]]", "", str(s or ""), flags=re.I)
    return re.sub(r"\s{2,}", " ", s).strip(" ,;")


def _year_axis(series: list) -> bool:
    """Line charts plot time: x values must be years (fractions for quarters or months)."""
    try:
        xs = [float(p[0]) for sr in series for p in sr.get("points", [])]
    except (TypeError, ValueError, IndexError):
        return False
    return bool(xs) and all(1800 <= x <= 2100 for x in xs)


def _plain_subtitle(sub: str) -> str:
    """Drop notes about how the data is encoded ("(x = year + quarter offset: 2025.25=2Q25 ...)"):
    the axis labels say it for the viewer."""
    sub = re.sub(r"\s*\((?:x|y)\s*=[^)]*\)", "", str(sub or ""))
    sub = re.sub(r"\s*\([^)]*\b\d{4}\.\d+\s*=[^)]*\)", "", sub)
    return re.sub(r"\s+([;,.])", r"\1", sub).strip(" ;,")


def back_to_map(m: dict, cam: geo.Camera, start: float, dur: float, W: int) -> dict:
    """The map shot `m` again, everything already drawn, the camera easing in from `cam`: what
    the picture returns to after a card is held too long, or instead of a missing picture."""
    back = {k: v for k, v in m.items() if k not in ("camera_from", "fly", "transition", "caption", "suppress")}
    for key in ("highlight", "river", "route", "arrow", "ring", "pin", "label"):
        back[key] = [dict(el, at=-10.0) for el in m.get(key, []) or []]
    target = Planner._push_target(back) or (cam.lon, cam.lat)
    nc = geo.Camera(cam.lon + (target[0] - cam.lon) * 0.3, cam.lat + (target[1] - cam.lat) * 0.3,
                    min(cam.radius * 1.15, W / (90 / geo.EARTH_KM)))
    back.update({"start": round(start, 3), "duration": round(dur, 3), "camera_from": _cam_dict(cam),
                 "camera": _cam_dict(nc), "fly": round(min(dur, 6.0), 2), "continuation": True,
                 "transition": {"type": "fade", "duration": 0.3}})
    return back


def _clean_query(q) -> str:
    q = re.sub(r"[^\w\s'-]", " ", str(q or "")).strip()
    return " ".join(q.split()[:6])


# rule fallback: words in the narration -> a stock footage query
_LEXICON = [
    (r"\btankers?\b|\bcrude\b|\boil shipments?\b", "oil tanker at sea"),
    (r"\blng\b|liquefied natural gas", "lng tanker ship"),
    (r"\bcontainer|\bports?\b|\bharbou?rs?\b|\bshipping\b", "container port cranes"),
    (r"\bships?\b|\bvessels?\b|\bfreighters?\b", "cargo ship at sea"),
    (r"\brefiner(y|ies)\b|\bpetrochemical", "oil refinery"),
    (r"\bpipelines?\b", "oil pipeline"),
    (r"\bnav(y|al)\b|\bwarships?\b|\bdestroyers?\b|\bfleet\b", "navy warship at sea"),
    (r"\btroops\b|\bsoldiers\b|\barmy\b|\bmilitary exercises?\b", "military exercise"),
    (r"\bfactor(y|ies)\b|\bmanufactur|\bassembly line", "factory production line"),
    (r"\bfarm(s|ers?|land)?\b|\bcrops?\b|\bharvest|\brice\b|\bwheat\b|\birrigat", "farmers in field"),
    (r"\bdams?\b|\bbarrages?\b|\breservoirs?\b", "dam water spillway"),
    (r"\brivers?\b|\bdelta\b", "river aerial"),
    (r"\bfish(ing|ermen)\b", "fishing boats"),
    (r"\bcoal\b|\bmines?\b|\bmining\b", "coal mine"),
    (r"\belectricity\b|\bpower (grid|plant)s?\b|\bpower lines?\b", "power lines"),
    (r"\bairports?\b|\bairlines?\b|\bflights?\b|\baircraft\b", "airplane takeoff"),
    (r"\brail(way)?s?\b|\btrains?\b", "freight train"),
    (r"\btrucks?\b|\bhighways?\b|\broads?\b", "highway traffic"),
    (r"\bcit(y|ies)\b|\burban\b|\bskyline", "city skyline aerial"),
    (r"\btrade\b|\bexports?\b|\bimports?\b|\bgoods\b", "container ship"),
]


def suggest_query(narration: str) -> str:
    for pat, q in _LEXICON:
        if re.search(pat, narration or "", re.I):
            return q
    return ""


FOOTAGE_RULES = """10. Stock footage. A "footage" shot puts real stock video (B-roll) on screen, as news and
   documentary channels cut to it. Use it for the physical side of the story: ships, ports,
   pipelines, refineries, factories, farms, rivers, cities, people at work, aircraft, trains,
   military hardware in general. Aim for about {share}% of the runtime as footage, in shots of
   3-6 s, spread through the video (the cold open is a good place); never more than two footage
   shots in a row. Not for read-out numbers (stat cards), geography (maps), quotes or timelines.
   - query: 2-5 plain words naming what the camera sees, generic and concrete: "oil tanker at
     sea", "container port cranes", "rice farmers in paddy", "city skyline night". No names of
     people, dates or events. A place name only when the picture must show that place
     ("Singapore skyline"); then also set place to that name.
   - alt_query: a broader second query ("tanker ship").
   - caption: optional, as on maps (2-6 words, one highlight word).
   - Footage is illustrative: never make it look like a record of a specific event, person or
     date the narration mentions.
   Cards (stat, text, quote, list, compare, timeline, headlines, bars, line, share) may also set
   bg_footage: a footage query for a blurred, darkened moving background behind the card instead
   of the map, e.g. "oil refinery night" behind a number about oil; use it on about one card in
   three."""


def _short_date(d: str) -> str:
    m = re.search(r"(1[5-9]\d\d|20\d\d)", d or "")
    if not m:
        return d[:12]
    months = re.search(r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*", d or "")
    return f"{months.group(1)} {m.group(1)}" if months else m.group(1)


def _card_label(s: str, n: int = 64) -> str:
    """Card text is read in a second: drop parentheticals, keep it short (cut at a comma when
    one is near the limit, else at a word)."""
    s = re.sub(r"\s*\([^)]*\)", "", s or "").strip().rstrip(".")
    if len(s) <= n:
        return s
    head = s[:n]
    if "," in head and head.rindex(",") > n * 0.45:
        return head[:head.rindex(",")].strip()
    return _shorten(s, n)


def _shorten(s: str, n: int) -> str:
    s = s.strip().rstrip(".")
    if len(s) <= n:
        return s
    cut = s[:n].rsplit(" ", 1)[0]
    return cut + "…"


# --------------------------------------------------------------------------------------------
# what the director is told about each style (distilled from the channel analysis)
# --------------------------------------------------------------------------------------------
STYLE_GUIDES = {
    "atlas": (
        "RealLifeLore / Wendover look. The map is the protagonist: most shots are maps on hypsometric "
        "terrain. Establish with a wide view, then fly in. Colour the subject country red, rivals in "
        "palette colours. Use fat curved arrows for movement and pressure, dashed routes for shipping/"
        "supply lines, rings for ranges, pins for cities and facilities, a black caption box with ONE "
        "yellow keyword for the key number or idea of the beat. Cut to stat cards for big numbers, to bar "
        "charts for rankings, to stock footage (Wendover style) for the vehicles, infrastructure and places "
        "being described. Keep 4-7 s per shot."),
    "dossier": (
        "CaspianReport look. Sober, dark, analytical. Maps are muted with a coordinate HUD; red highlights "
        "for the actor being discussed. Favour maps for geography, timelines for history, quote cards for "
        "official statements, compare cards for actor-vs-actor capability, headlines for recent events, and "
        "cut away to dark-graded stock footage of the ships, ports, plants and cities the story is about. "
        "Captions are short analytical labels. Fewer gimmicks, steady pacing, 5-7 s per shot."),
    "flat": (
        "PolyMatter look. Flat bold blue world, no terrain. Heavy use of kinetic text for the witty lines, "
        "stat cards for numbers, bar/line charts for data, list cards for enumerations, compare cards for "
        "contrasts. Maps are simple: highlight + label. Brisk: 3-6 s per shot."),
    "paper": (
        "Vox look. Cream paper, highlighter yellow. Explain with quote cards (highlight the key phrase), "
        "headline stacks for the news hook, line charts with annotations for trends, simple maps for place. "
        "Kinetic text for the central question. 4-7 s per shot."),
}
