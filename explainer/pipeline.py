"""The whole production as resumable stages. Each stage reads earlier artifacts from the run
folder and writes its own; the ledger (state.json) records what is done, so a crashed or
interrupted run continues where it stopped (`explainer resume <run>`), and any stage can be
redone (`--from script`).

    discover -> research -> outline -> script -> factcheck -> tts -> plan -> footage -> layout
             -> music -> render -> mix -> assemble -> package -> audit -> publish
"""

from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

from explainer import config
from explainer.run_state import RunDir, log, set_current

STAGES = ["research", "outline", "script", "factcheck", "tts", "plan", "footage", "layout", "music", "render", "mix",
          "assemble", "package", "audit", "publish"]


class GateFailed(RuntimeError):
    """A quality gate refused to let the run continue (fact-check, audit)."""


# --------------------------------------------------------------------------------------------
def stage_research(run: RunDir) -> None:
    from explainer.research import dossier
    st = run.state
    d = dossier.build(st["topic"], st.get("angle", ""), today=st.get("as_of", dt.date.today().isoformat()))
    run.save("dossier", d)


def stage_outline(run: RunDir) -> None:
    from explainer.script import writer
    st = run.state
    o = writer.outline(run.load("dossier"), st["topic"], st.get("angle", ""), st.get("minutes", config.TARGET_MINUTES),
                       st["style"])
    run.save("outline", o)


def stage_script(run: RunDir) -> None:
    from explainer.script import writer
    st = run.state
    s = writer.write(run.load("dossier"), run.load("outline"), st.get("minutes", config.TARGET_MINUTES), st["style"])
    run.save("script_draft", s)


def stage_factcheck(run: RunDir) -> None:
    """Fact-check the draft. Running the stage again after a failed gate or a crash (plain
    `resume`, or `daily` once) continues from the checkpointed script and the last round's
    problems; `resume --from factcheck` starts over from script_draft.json."""
    from explainer.script import factcheck
    d = run.load("dossier")
    prior = run.load("factcheck_report", None) if getattr(run, "resumed", False) else None
    if prior is not None and (prior.get("passed") or not prior.get("rounds")):
        prior = None
    start = run.load("script") if prior and run.file("script.json").exists() else run.load("script_draft")
    run.state["factcheck_attempts"] = int(run.state.get("factcheck_attempts", 0)) + 1 if prior else 1

    def checkpoint(script: dict, report: dict) -> None:
        run.save("dossier", d)      # corroboration may have added sources
        run.save("script", script)
        run.save("factcheck_report", {**report, "passed": False, "in_progress": True})

    script, report = factcheck.run(start, d, run.state["topic"], prior=prior, on_round=checkpoint)
    run.save("dossier", d)
    run.save("script", script)
    run.save("factcheck_report", report)
    if not report["passed"] and not run.state.get("force"):
        raise GateFailed("fact-check gate: blocking issues remain (see factcheck_report.json); "
                         "fix the dossier/script or rerun with --force")


def stage_tts(run: RunDir) -> None:
    from explainer.audio import tts
    script = run.load("script")
    audio = run.load("audio", {}) or {}
    import soundfile as sf
    for b in script["beats"]:
        wav = run.file(f"audio/{b['id']}.wav")
        if b["id"] in audio and audio[b["id"]].get("text") == b["narration"] and wav.exists():
            continue
        words = tts.synthesize(b["narration"], wav)
        info = sf.info(str(wav))
        audio[b["id"]] = {"wav": str(wav), "duration": round(info.frames / info.samplerate, 3),
                          "words": [w.to_json() for w in words], "text": b["narration"]}
        run.save("audio", audio)
    total = sum(a["duration"] for k, a in audio.items() if any(b["id"] == k for b in script["beats"]))
    log(f"tts: narration {total / 60:.1f} min")


def stage_plan(run: RunDir) -> None:
    from explainer.visuals.planner import Planner
    p = Planner(dossier=run.load("dossier"), outline=run.load("outline"), script=run.load("script"),
                audio=run.load("audio"), style=run.state["style"])
    old = run.load("timeline") or {}
    tl = p.build(use_llm=not run.state.get("no_llm_visuals"), cached_direction=old.get("direction"))
    tl["run_dir"] = str(run.path)
    run.save("timeline_plan", tl)       # as planned: footage and layout start from this copy
    run.save("timeline", tl)
    log(f"plan: {len(tl['shots'])} shots over {tl['duration']:.0f}s; {len(tl['warnings'])} warnings")


def stage_footage(run: RunDir) -> None:
    """Find, check and cut the stock footage the plan asks for (footage/__init__.py)."""
    from explainer import footage
    # start from the plan, not from an earlier footage/layout pass: those replace shots in place,
    # so `resume --from footage` (e.g. after adding a footage library) gets every request again
    tl = run.load("timeline_plan", None) or run.load("timeline")
    if config.FOOTAGE_ENABLED and not run.state.get("no_footage"):
        res = footage.resolve(tl, run.path, run.state["style"])
        run.mark("footage", "running", **res)
    else:
        footage.strip(tl)
    run.save("timeline", tl)


def stage_layout(run: RunDir) -> None:
    """Draw sample frames of every shot and make sure no text overlaps other text, leaves the
    frame or contains a character the font cannot draw; fixes what it can (visuals/layout_check)."""
    from explainer.visuals import layout_check
    tl = run.load("timeline")
    report = layout_check.check_and_fix(tl)
    run.save("timeline", tl)
    run.save("layout_report", report)
    log(f"layout: {report['frames']} frames checked; {len(report['fixed'])} fixed; "
        f"{len(report['remaining'])} problems left")


def stage_music(run: RunDir) -> None:
    from explainer.audio import music
    tl = run.load("timeline")
    if config.MUSIC_ENABLED:
        out = run.file("audio/music.wav")
        if not music.licensed_track(tl["duration"], run.state["topic"], out):
            music.generate(tl["duration"], tl["music"], run.state["topic"], out)
    if config.SFX_ENABLED:
        music.sfx_track(tl["duration"], tl["sfx"], run.file("audio/sfx.wav"))


def stage_render(run: RunDir) -> None:
    from explainer.visuals import render
    tl = run.load("timeline")
    out = run.file("video_silent.mp4")
    render.render(tl, out, preview=bool(run.state.get("preview")))


def stage_mix(run: RunDir) -> None:
    from explainer.audio import mix
    tl = run.load("timeline")
    clips = [(v["start"], Path(v["wav"])) for v in tl["voice"]]
    music_wav = run.file("audio/music.wav")
    sfx_wav = run.file("audio/sfx.wav")
    res = mix.build(tl["duration"], clips, music_wav if music_wav.exists() else None,
                    sfx_wav if sfx_wav.exists() else None, run.file("audio/final.wav"), run.file("audio"))
    run.mark("mix", "running", loudness=res["final"])


def stage_assemble(run: RunDir) -> None:
    from explainer.publish import metadata
    from explainer.visuals import render
    tl = run.load("timeline")
    metadata.srt(tl["words"], run.file("captions.srt"))
    render.mux(run.file("video_silent.mp4"), run.file("audio/final.wav"), run.file("video.mp4"),
               run.file("captions.srt"))


def stage_package(run: RunDir) -> None:
    from explainer.publish import metadata, thumbnail
    o, tl = run.load("outline"), run.load("timeline")
    meta = metadata.build(o, tl, run.load("dossier"), run.load("script"))
    run.save("metadata", meta)
    run.file("description.txt").write_text(meta["description"])
    shown = _most_shown(tl)
    thumbnail.make(run.file("thumbnail.jpg"), place=o.get("thumbnail_place") or run.state["topic"],
                   words=o.get("thumbnail_text") or o["title"], style=run.state["style"],
                   extra_places=shown + [run.state["topic"]],
                   subject=next(iter(shown), None))
    _review_sheet(run, tl)


def _most_shown(tl: dict) -> list[str]:
    """Countries/provinces the video's maps highlight, most screen time first."""
    secs: dict[str, float] = {}
    for s in tl.get("shots", []):
        for h in s.get("highlight", []) if s.get("type") == "map" else []:
            secs[h["name"]] = secs.get(h["name"], 0.0) + float(s.get("duration", 0))
    return sorted(secs, key=lambda k: -secs[k])


def _review_sheet(run: RunDir, tl: dict) -> None:
    """Contact sheet of frames from the finished video, for a quick human look."""
    video = run.file("video.mp4")
    if not video.exists():
        return
    times = [tl["duration"] * k / 13 for k in range(1, 13)]
    tmp = run.file("review")
    tmp.mkdir(exist_ok=True)
    for k, t in enumerate(times):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=480:-1", str(tmp / f"f{k:02d}.jpg")], check=False)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp / "f%02d.jpg"), "-vf", "tile=4x3",
                    str(run.file("review_sheet.jpg"))], check=False)
    shutil.rmtree(tmp, ignore_errors=True)


def stage_audit(run: RunDir) -> None:
    """Final checks before anything is published."""
    from explainer.audio import mix
    from explainer.visuals import render
    problems = []
    video = run.file("video.mp4")
    if not video.exists():
        raise GateFailed("audit: no video")
    tl = run.load("timeline")
    dur = render.probe_duration(video)
    if abs(dur - tl["duration"]) > 1.0:
        problems.append(f"duration {dur:.1f}s vs timeline {tl['duration']:.1f}s")
    loud = mix.loudness(run.file("audio/final.wav"))
    if loud and abs(float(loud["input_i"]) - config.FINAL_LUFS) > 1.5:
        problems.append(f"loudness {loud['input_i']} LUFS")
    # black or frozen frames
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(video), "-vf", "blackdetect=d=0.5:pic_th=0.98",
                        "-an", "-f", "null", "-"], capture_output=True, text=True)
    if "black_start" in r.stderr:
        problems.append("black frames detected")
    fc = run.load("factcheck_report", {})
    if not fc.get("passed") and not run.state.get("force"):
        problems.append("fact-check did not pass")
    meta = run.load("metadata", {})
    if not meta.get("title") or len(meta.get("title", "")) > 100:
        problems.append("bad title")
    # every footage clip on screen is credited in the description (licence attribution)
    desc = run.file("description.txt").read_text() if run.file("description.txt").exists() else ""
    for c in tl.get("footage_credits", []):
        if c.get("url") and c["url"] not in desc:
            problems.append(f"footage credit missing from the description: {c['url']}")
    for s in tl.get("shots", []):
        for key in ("clip", "backdrop_clip"):
            if s.get(key) and not (run.path / s[key]).exists():
                problems.append(f"missing footage file {s[key]}")
    # text: nothing the fonts cannot draw, no overlaps left by the layout stage
    lay = run.load("layout_report", {}) or {}
    if lay.get("remaining"):
        problems.append(f"{len(lay['remaining'])} text layout problems (layout_report.json)")
    from explainer.visuals import text as text_mod
    for name, body in (("title", meta.get("title", "")), ("description", meta.get("description", "")),
                       ("captions", run.file("captions.srt").read_text() if run.file("captions.srt").exists() else "")):
        bad = text_mod.unsafe_chars(body)
        if bad:
            problems.append(f"undrawable characters in {name}: {sorted(set(bad))!r}")
    tl_warn = tl.get("warnings", [])
    run.save("audit", {"duration": dur, "loudness": loud, "problems": problems, "planner_warnings": tl_warn,
                       "layout": {k: lay.get(k) for k in ("frames", "fixed", "remaining")}})
    if problems:
        raise GateFailed("audit: " + "; ".join(problems))


def stage_publish(run: RunDir) -> None:
    if not (config.PUBLISH_ENABLED or run.state.get("publish")):
        log("publish: disabled (set PUBLISH_ENABLED=1 or pass --publish)")
        return
    from explainer.publish import youtube
    vid = youtube.upload(run.file("video.mp4"), run.load("metadata"), run.file("thumbnail.jpg"),
                         run.file("captions.srt"))
    run.mark("publish", "running", video_id=vid)


STAGE_FUNCS = {name: globals()[f"stage_{name}"] for name in STAGES}


# --------------------------------------------------------------------------------------------
def run_stages(run: RunDir, until: str | None = None) -> RunDir:
    set_current(run)
    try:
        for name in STAGES:
            if run.done(name):
                continue
            log(f"== {name}")
            run.resumed = name in run.state["stages"]   # ran before (failed, gated or crashed)
            run.mark(name, "running")
            try:
                STAGE_FUNCS[name](run)
            except Exception as exc:
                run.mark(name, "failed", error=str(exc)[:500], gate=isinstance(exc, GateFailed))
                run.log_exception(name, exc)
                raise
            run.mark(name, "done")
            if until and name == until:
                break
        if run.done("audit"):
            from explainer.research import discover
            discover.remember(run.state["topic"], run.state.get("angle", ""), run.path.name)
        return run
    finally:
        set_current(None)


def new_run(topic: str, *, angle: str = "", style: str | None = None, minutes: float | None = None,
            **flags) -> RunDir:
    return RunDir.create(topic, style or config.DEFAULT_STYLE,
                         {"angle": angle, "minutes": minutes or config.TARGET_MINUTES, **flags})


def auto(**flags) -> RunDir:
    """No-input mode: pick today's topic, then make the video end to end."""
    from explainer.research import discover
    today = dt.date.today().isoformat()
    choice = discover.pick(today)
    run = new_run(choice["topic"], angle=choice.get("angle", ""), style=flags.pop("style", None) or choice.get("style"),
                  discovered=choice, **flags)
    return run_stages(run)


def daily(**flags) -> RunDir:
    """Cron entry point: finish today's interrupted run if there is one, else start a new one.
    A run stopped by the fact-check gate gets one more fact-check attempt (continuing from its
    edits); after that, and for the audit gate, it is left for a human."""
    today = dt.date.today().isoformat()
    runs = sorted(p for p in config.RUNS_DIR.glob(f"{today}_*") if (p / "state.json").exists())
    for p in reversed(runs):
        run = RunDir(p)
        stages = run.state.get("stages", {})
        if run.done("audit"):
            log(f"daily: {p.name} already finished today")
            return run
        gated = [k for k, v in stages.items() if v.get("gate") and v.get("status") == "failed"]
        if gated and not (gated == ["factcheck"] and int(run.state.get("factcheck_attempts", 1)) < 2):
            continue
        log(f"daily: resuming {p.name}")
        return run_stages(run)
    return auto(**flags)


def load_run(name_or_path: str) -> RunDir:
    p = Path(name_or_path)
    if not p.exists():
        p = config.RUNS_DIR / name_or_path
    if not (p / "state.json").exists():
        raise FileNotFoundError(f"no run at {p}")
    return RunDir(p)


def summary(run: RunDir) -> str:
    st = run.state
    rows = [f"{k:10s} {v.get('status')}" for k, v in st.get("stages", {}).items()]
    return f"{run.path}\n  topic: {st.get('topic')}\n  style: {st.get('style')}\n  " + "\n  ".join(rows)


def as_json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)
