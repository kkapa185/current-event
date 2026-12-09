"""Scene registry: shot['type'] -> Scene class."""

from __future__ import annotations

from explainer.visuals.scenes.base import Ctx, Scene
from explainer.visuals.scenes.cards import (ChapterScene, CompareScene, HeadlinesScene, ListScene,
                                            QuoteScene, StatScene, TextScene, TimelineScene, TitleScene)
from explainer.visuals.scenes.charts import BarsScene, LineScene, WaffleScene
from explainer.visuals.scenes.footage import FootageScene
from explainer.visuals.scenes.map_scene import MapScene

SCENES: dict[str, type[Scene]] = {
    "map": MapScene,
    "footage": FootageScene,
    "title": TitleScene,
    "chapter": ChapterScene,
    "stat": StatScene,
    "text": TextScene,
    "quote": QuoteScene,
    "list": ListScene,
    "compare": CompareScene,
    "timeline": TimelineScene,
    "headlines": HeadlinesScene,
    "bars": BarsScene,
    "line": LineScene,
    "share": WaffleScene,
}


def make(shot: dict, ctx: Ctx) -> Scene:
    cls = SCENES.get(shot.get("type", "text"), TextScene)
    return cls(shot, ctx)
