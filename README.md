# current-event: autonomous explainer videos

Give it a topic, or nothing at all, and it researches the story on the web, writes a script,
cross-checks every claim against its sources, narrates it, plans and renders the visuals (3D-globe
maps with terrain, flights, highlights, arrows, routes; stat cards; charts; quotes; timelines;
headlines), scores and mixes the sound, and packages a finished 1080p video with captions,
chapters, a source list and a thumbnail, ready for (optional) upload.

The look and the writing follow what CaspianReport, RealLifeLore, Wendover Productions,
PolyMatter and Vox do well. [docs/STYLE_ANALYSIS.md](docs/STYLE_ANALYSIS.md) covers what was
measured and what was taken from each channel, and [docs/ALGORITHM.md](docs/ALGORITHM.md)
describes the pipeline step by step.

```
discover → research → outline → script → fact-check gate → TTS (word timings) → shot planning
        → stock footage (search, vision check, cut, grade) → layout check (overlaps, glyphs)
        → music/SFX → render (parallel cairo → x264) → mix (EBU R128) → mux + captions
        → title/description/sources/thumbnail → audit gate → upload (optional)
```

## Quick start

Requirements: Python ≥ 3.10, ffmpeg, and one LLM provider that can search the web. The default
is the `claude` CLI (Claude Code, logged in), which needs no API key. Alternatives are an
Anthropic API key or Gemini keys; see `.env.example`.

```bash
python -m venv .venv && . .venv/bin/activate
```

```bash
pip install -e '.[dev]'
```

```bash
explainer prefetch          # maps, fonts, relief rasters, TTS model (~600 MB, once)
```

```bash
explainer auto              # choose today's story and make the video, no input needed
```

```bash
explainer make "The Ganges Water Treaty" --angle "why a 30-year-old treaty decides Bangladesh's dry season" --style dossier --minutes 8
```

Each run lives in `runs/<date>_<slug>/`: `dossier.json` (sources, facts with verbatim quotes),
`outline.json`, `script.json`, `factcheck_report.json`, `timeline.json` (every shot),
`video.mp4`, `captions.srt`, `metadata.json`, `description.txt`, `thumbnail.jpg`,
`review_sheet.jpg` and `run.log`.

```bash
explainer status runs/2026-12-08_...        # stage ledger
```

```bash
explainer resume runs/2026-12-08_... --from plan   # redo from a stage (e.g. after editing script.json)
```

```bash
explainer still runs/2026-12-08_... 42.5    # one frame of the timeline as PNG
```

Use `--preview` to render at 960×540 and 15 fps for a fast look, and `--no-llm-visuals` for
rule-based shot planning only.

## Running unattended

`scripts/daily.sh` is the cron entry point. It finishes today's interrupted run or starts a new
`auto` run, and holds a lock so runs never overlap:

```bash
17 6,12 * * * /path/to/current-event/scripts/daily.sh >> /path/to/current-event/runs/cron.log 2>&1
```

Nothing asks for input. Two gates stop a bad video instead:
- **Fact-check gate.** Every figure must match a cited fact. Numbers, dates, superlatives and
  attributions need two independent publishers. Unsupported claims are cut or attributed, and
  blocking issues stop the run.
- **Audit gate.** Checks duration, loudness, black frames, metadata and the fact-check result.

Fact-checking saves its progress after every round. `explainer resume <run>` on a run stopped
by the fact-check gate continues from the edited script and the problems found last, and
`daily` gives such a run one more attempt on its own. `--from factcheck` starts over from the
draft.

If the Claude subscription's usage window runs out mid-run, the CLI provider waits for the reset
and continues. Uploading is off by default. With `PUBLISH_ENABLED=1` (after
`explainer youtube-auth`), videos are uploaded private or scheduled and flagged as synthetic
media.

## Layout

```
explainer/
  pipeline.py          stages, ledger, auto/daily modes
  cli.py
  llm/                 provider chain: claude CLI, Anthropic API, Gemini, OpenAI-compatible
  prompts/             all prompts (style bible, fact rules, research, outline, script,
                       claims, corroborate, critic, editor, visual director, metadata)
  research/            discover.py (topic choice), dossier.py (multi-pass research + merge)
  script/              writer.py (outline, beats), factcheck.py (cross-referencing loop)
  audio/               tts.py (Kokoro, word timestamps), music.py (generated score + SFX), mix.py
  visuals/
    geo.py             gazetteer (Natural Earth + chokepoints), orthographic camera, flights
    basemap.py         terrain/ocean rasters, mip-mapped hillshade
    theme.py           atlas (RLL/Wendover), dossier (CaspianReport), flat (PolyMatter), paper (Vox)
    planner.py         narration + word timings → timed, validated shot list (with footage budget)
    layout_check.py    renders sample frames, finds text overlaps/off-screen/missing glyphs, fixes them
    text.py            font rendering; every string is cleaned against the font's character map
    render.py          parallel frame rendering, transitions, encoding, mux
    scenes/            map, title/chapter/stat/text/quote/list/compare/timeline/headlines, charts, footage
  footage/             stock footage: providers (Commons, NASA, Pexels, Pixabay), search, vision check, cut
  publish/             metadata + captions, thumbnail, YouTube upload
docs/                  ALGORITHM.md, STYLE_ANALYSIS.md
tests/                 deterministic tests (no network)
```

## Notes and limits

- Maps use Natural Earth vectors and rasters and ETOPO1 relief (public domain). Fonts come from
  Google Fonts (OFL), flags from flag-icons (MIT), and the voice is Kokoro-82M (Apache-2.0). The
  music is generated per video, so there are no licensing questions. Put licensed tracks in
  `MUSIC_DIR` to use those instead.
- Stock footage comes only from free sources whose licence allows reuse: Wikimedia Commons
  (public domain, CC0, CC BY) and NASA work without keys; free `PEXELS_API_KEY` and
  `PIXABAY_API_KEY` add two large b-roll libraries. Every clip is credited on screen and in the
  description, and labelled as illustrative. `FOOTAGE_ENABLED=0` turns it off; a shot whose
  search fails falls back to the map or kinetic text. Wikimedia asks automated clients for a
  contact in the User-Agent: set `WIKIMEDIA_CONTACT` to your own URL or e-mail.
- The voice is synthetic, and the description says so.
- Research quality depends on the provider's web access. The fact-check gate is strict by design,
  so expect some runs to stop rather than publish something weak.
