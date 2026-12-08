# The algorithm: from a topic (or nothing) to a finished video

```
discover ─▶ research ─▶ outline ─▶ script ─▶ factcheck ─▶ tts ─▶ plan ─▶ music ─▶ render ─▶ mix ─▶ assemble ─▶ package ─▶ audit ─▶ publish
 (auto)      dossier      chapters   beats     gate          words  shots   score    frames   LUFS    mp4+srt     meta/thumb   gate     (optional)
```

Every stage reads the artifacts of earlier stages from the run folder (`runs/<date>_<slug>/`)
and writes its own; `state.json` is the ledger. A crash resumes where it stopped; any stage can
be redone with `explainer resume <run> --from <stage>`. Nothing needs a human: `explainer auto`
chooses the topic, and the two gates (fact-check, audit) stop a bad video instead of asking.

## 1. Discover (no-input mode)
Read world/business news feeds; if none are reachable, the editor searches the web itself. An
LLM editor scores 6–10 candidates on explainer potential (a real "why"), visual potential
(places, numbers, actors), evergreen value and risk, picks one with an angle, a central question
and a visual style, and code refuses anything covered in the last `TOPIC_REPEAT_DAYS`.

## 2. Research → dossier
Three independent web-research passes, each with its own brief:
*core* (story, background, geography, mechanism, actors), *numbers* (figures with units and dates,
2–5 chart datasets), *perspectives* (each actor's position and interests, verbatim quotes,
counter-arguments). A *gaps* pass runs if the dossier is thin (`RESEARCH_MIN_SOURCES`,
`RESEARCH_MIN_FACTS`). Every fact carries source ids and a verbatim snippet. Passes are merged in
code: sources deduplicated by URL, ids renumbered, facts without a live source dropped, and each
fact annotated with the number of *independent publishers* (registrable domains) behind it.

## 3. Outline and 4. Script
The outline fixes title, thumbnail words, hook, central question, thesis, 4–7 chapters with
fact ids and word budgets. The script is written as **beats** (1–3 sentences, ≈6–20 s): the unit
of narration, citation and visual planning. Each beat lists the fact ids it relies on and a
one-line visual intent. Style rules (`prompts/_style.md`) come from the channel analysis; code
then splits overlong beats, renumbers, and normalises typography for TTS.

## 5. Fact-check gate (cross-referencing)
Up to `FACTCHECK_MAX_ROUNDS` rounds:
1. **Claims**: an LLM checker with *no web and no memory allowed* splits beats into atomic claims
   and judges each against the cited facts' verbatim snippets (supported / partial / unsupported /
   contradicted).
2. **Numbers in code**: every figure in the narration must match a figure in the cited facts
   (scale words, percentages and rounding understood; tolerance `NUMBER_TOLERANCE`); years must be
   in a cited fact or the timeline.
3. **Corroboration**: number, date, superlative and attribution claims stated as fact need
   `CORROBORATION_MIN_SOURCES` independent publishers. Thin ones get a fresh, independent web check
   that must cite *different* publishers; confirmations add sources, corrections become fixes,
   unconfirmed claims must be attributed or cut. A claim the narration explicitly attributes
   ("according to Mongabay", "one analysis finds") asserts only that the party said it, so one
   source carrying it is enough; vague "experts/critics say" needs a fact showing such people.
   Sourced quotes, stakeholder views and dated events are turned into facts so they can be cited.
4. **Critic**: whole-script review for misleading framing, missing context, one-sidedness, stale
   "current" figures, speculation as fact.
5. **Editor** rewrites only the failing beats from dossier facts: cut, soften, attribute to the
   publisher the fact really comes from, or swap in a listed fact; it may not add names, quotes,
   critics or causes. The last round only checks: an unchecked edit can never reach production.
   If blocking issues remain, the run stops. Every round is checkpointed; resuming continues
   from the edited script and the last problems (cron retries once on its own).

## 6. Narration with word timings
Kokoro-82M (ONNX, timestamped export) predicts a duration per phoneme token, so word start/end
times come from the same pass that makes the audio. Display words are rewritten to speakable form
("$4.2 billion" → "four point two billion dollars") and phonemized one word at a time so token
spans map back to words exactly; sentences are synthesized separately with natural pauses.

## 7. Visual planning: narration → timed shots
1. **Layout** on the clock: cold-open beats, title card, then per chapter a chapter card and its
   beats (gap `BEAT_GAP_SECONDS`), then the outro. Every word now has an absolute time.
2. **Direction** (LLM, one chapter per call): given narration, beat durations, the writer's
   visual intent, the *resolvable* places, dataset/quote/event/source ids and the style guide, the
   director returns shots per beat. Every shot and element is anchored to a **cue**: 1–5 words
   copied from the narration.
3. **Resolution in code** (the LLM is never trusted with coordinates or data):
   cue → word index → seconds; place names → gazetteer (Natural Earth countries, provinces,
   cities, ports, seas, plus straits/chokepoints) or dropped; camera = fit of everything the shot
   shows (zoom hints: world/continent/region/country/city); charts, quotes, headlines and
   timelines are copied from the dossier by id; stat values and kinetic text must occur in the
   narration; compare rows must be dossier numbers.
4. **Timing**: each type has a minimum screen time; a shot cued too soon is delayed, a last shot
   that no longer fits is pulled earlier or dropped; elements appear 0.1 s before their word.
5. **Continuity**: the first map dives in from the globe; each map starts from the previous map
   camera and flies there along a great circle with a zoom-out arc proportional to distance (the
   flight is the transition). Map shots longer than `MAX_SHOT_SECONDS` are split; continuations
   keep earlier elements on screen and push in on the latest one. Cards between maps get the last
   map, blurred and darkened, as backdrop.
6. **Fallback**: if direction fails, rules scan the beat for gazetteer names (→ map with
   highlights/pins/labels) and numbers (→ stat card when spoken), else kinetic text.
7. **Sound cues** come from the shots: whoosh on flights and wipes, pop on pins, ticks under
   counting numbers, a hit on chapter cards; music sections follow chapters (sparse intro, lifts
   into chapter cards, fuller body, quiet outro).

## 8. Rendering
Cairo draws each frame: the map scene composes ocean (ETOPO1 seafloor through a theme colour
ramp) and land (hypsometric colour × hillshade mip level matched to zoom, painted through the
vector coastline clip), lakes and rivers, graticule, dimming, highlights, borders, rings, named
rivers drawn source to mouth, routes with movers, fat arrows, pins, labels, HUD and caption box.
Labels are laid out last: arrows, routes and pin markers register their screen boxes as
obstacles; subject country labels go first (centre, then shifted below/above, nudged in from the
frame edge), then pin names (eight spots around the pin), then arrow/route labels (beside the
line, sliding along it), then everything else (a ring of candidate spots); a label that finds no
clear spot is dropped rather than drawn over another. Text is rasterised
once with real fonts and cached. Transitions (fade, push, wipe, zoom) blend two scenes; global
layers add chapter tag, vignette and grain. The frame range is cut at shot boundaries into chunks;
worker processes (forked after the rasters are loaded, so memory is shared) pipe BGRA frames into
their own x264 encoders; segments are concatenated without re-encoding.

## 9. Audio, assembly, packaging, audit
Voice is placed on the timeline and normalised (`VOICE_LUFS`); the generated score (seeded by
the topic: key, progression, tempo) is ducked under the voice by a side-chain envelope; SFX are
added; the mix is loudness-normalised (two-pass EBU R128) to `FINAL_LUFS`. Captions (SRT) come
from word timings and are muxed as a subtitle track. Packaging writes title, description with
chapter timestamps and the cited sources, tags, an RLL-style thumbnail and a review contact sheet.
The audit checks duration, loudness, black frames, metadata and the fact-check result before the
optional upload (private or scheduled by default).
