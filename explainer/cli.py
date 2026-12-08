"""Command line.

    explainer auto                         # pick today's topic and make the video
    explainer daily                        # cron: resume today's unfinished run, else auto
    explainer make "Strait of Hormuz" --angle "why closing it is harder than it looks" --style dossier
    explainer resume runs/2026-12-08_strait-of-hormuz [--from plan]
    explainer status runs/...              # stage ledger
    explainer still runs/... 42.0          # one frame of the planned timeline as PNG
    explainer prefetch                     # download maps, fonts, rasters, TTS model
    explainer youtube-auth                 # one-time OAuth for uploads
"""

from __future__ import annotations

import argparse
import sys

from explainer import config, pipeline


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="explainer", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--style", choices=["atlas", "dossier", "flat", "paper"])
        p.add_argument("--minutes", type=float)
        p.add_argument("--preview", action="store_true", help="render 960x540 at 15 fps (fast check)")
        p.add_argument("--force", action="store_true", help="continue past a failed fact-check gate")
        p.add_argument("--publish", action="store_true", help="upload to YouTube at the end")
        p.add_argument("--no-llm-visuals", action="store_true", help="rule-based shot planning only")
        p.add_argument("--until", choices=pipeline.STAGES, help="stop after this stage")

    p = sub.add_parser("auto", help="choose a topic and make a video, no input needed")
    common(p)
    p = sub.add_parser("daily", help="cron entry: resume today's unfinished run or start a new one")
    common(p)
    p = sub.add_parser("make", help="make a video about a topic")
    p.add_argument("topic")
    p.add_argument("--angle", default="")
    common(p)
    p = sub.add_parser("resume", help="continue a run")
    p.add_argument("run")
    p.add_argument("--from", dest="from_stage", choices=pipeline.STAGES)
    p.add_argument("--until", choices=pipeline.STAGES)
    p.add_argument("--preview", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--publish", action="store_true")
    p = sub.add_parser("status")
    p.add_argument("run")
    p = sub.add_parser("still")
    p.add_argument("run")
    p.add_argument("t", type=float)
    p.add_argument("--out", default="")
    sub.add_parser("prefetch")
    sub.add_parser("youtube-auth")
    a = ap.parse_args(argv)

    flags = {}
    for k in ("preview", "force", "publish", "no_llm_visuals"):
        if getattr(a, k, False):
            flags[k] = True
    try:
        if a.cmd == "auto":
            run = pipeline.auto(style=a.style, minutes=a.minutes, **flags)
            print(pipeline.summary(run))
        elif a.cmd == "daily":
            run = pipeline.daily(style=a.style, minutes=a.minutes, **flags)
            print(pipeline.summary(run))
        elif a.cmd == "make":
            run = pipeline.new_run(a.topic, angle=a.angle, style=a.style, minutes=a.minutes, **flags)
            pipeline.run_stages(run, until=a.until)
            print(pipeline.summary(run))
        elif a.cmd == "resume":
            run = pipeline.load_run(a.run)
            run.state.update(flags)
            if a.from_stage:
                run.reset_from(a.from_stage, pipeline.STAGES)
            pipeline.run_stages(run, until=a.until)
            print(pipeline.summary(run))
        elif a.cmd == "status":
            print(pipeline.summary(pipeline.load_run(a.run)))
        elif a.cmd == "still":
            from pathlib import Path
            from explainer.visuals import render
            run = pipeline.load_run(a.run)
            out = Path(a.out or run.file(f"still_{a.t:.1f}.png"))
            render.still(run.load("timeline"), a.t, out)
            print(out)
        elif a.cmd == "prefetch":
            from explainer.visuals import assets, basemap
            assets.prefetch_all()
            basemap.prepare()
            print("ok")
        elif a.cmd == "youtube-auth":
            from explainer.publish import youtube
            youtube.authorise()
    except pipeline.GateFailed as e:
        print(f"stopped by quality gate: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
