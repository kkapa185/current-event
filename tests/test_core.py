"""Fast tests for the deterministic parts (no LLM, no network).

Tests that need cached map data (Natural Earth) skip when it is not on disk yet;
run `explainer prefetch` once to enable them."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("EXPLAINER_ENV_FILE", "/dev/null")

from explainer.audio.tts import int_words, speakable, split_sentences, year_words  # noqa: E402
from explainer.llm.jsonutil import extract_json, strictify, validate  # noqa: E402
from explainer.publish.metadata import srt, ts  # noqa: E402
from explainer.research.dossier import domain, merge  # noqa: E402
from explainer.script.factcheck import _match, check_numbers, numbers_in  # noqa: E402
from explainer.script.writer import split_long, tidy  # noqa: E402
from explainer.visuals.scenes.base import balance_lines  # noqa: E402
from explainer.visuals.scenes.cards import format_number, parse_number  # noqa: E402
from explainer.visuals.scenes.charts import compact, nice_ticks  # noqa: E402

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "mini_run.json").read_text())


# -- llm json ------------------------------------------------------------------------------------
def test_extract_json_from_fenced_and_truncated():
    assert extract_json('Here:\n```json\n{"a": [1, 2,]}\n```') == {"a": [1, 2]}
    assert extract_json('noise {"a": {"b": 1}} trailing') == {"a": {"b": 1}}


def test_validate_and_strictify():
    schema = {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "string"}},
              "required": ["x"]}
    assert validate({"x": 1}, schema) == []
    assert validate({"y": "a"}, schema)
    strict = strictify(schema)
    assert strict["additionalProperties"] is False
    assert set(strict["required"]) == {"x", "y"}


# -- speech --------------------------------------------------------------------------------------
def test_numbers_become_speech():
    assert int_words(2440) == "two thousand four hundred and forty"
    assert year_words(1979) == "nineteen seventy-nine"
    assert year_words(2008) == "two thousand and eight"
    out = speakable("In 1984 exports fell 20% to $4.2 billion, the 3rd drop".split())
    assert out[1] == "nineteen eighty-four"
    assert out[4] == "twenty percent"
    assert out[6] == "four point two"
    assert out[7] == "billion dollars,"
    assert out[9] == "third"


def test_speech_keeps_pauses_and_reads_special_forms():
    said = " ".join(speakable("In 2003, flows fell to 75,000, then rose.".split()))
    assert "three, flows" in said and "thousand, then" in said       # commas survive for pauses
    said = " ".join(speakable("Article XII sets a 30-year term, split 50:50 in 2025-26 at 6.40 cusecs".split()))
    assert "Article twelve" in said and "thirty-year" in said and "fifty-fifty" in said
    assert "twenty twenty-five to twenty-six" in said and "six point four cusecs" in said
    assert " ".join(speakable("King Charles III and I agree".split())) == "King Charles the third and I agree"


def test_split_sentences_keeps_abbreviations():
    s = split_sentences("The U.S. Navy sailed. Iran answered! Why?".split())
    assert [" ".join(x) for x in s] == ["The U.S. Navy sailed.", "Iran answered!", "Why?"]


# -- fact-check numbers --------------------------------------------------------------------------
def test_numbers_in_understands_scale_and_percent():
    vals = numbers_in("about 20.9 million barrels, 20% of demand, in 2023")
    assert (20.9e6, "num") in [(v, k) for v, k, _ in vals]
    assert (20.0, "pct") in [(v, k) for v, k, _ in vals]
    assert (2023.0, "year") in [(v, k) for v, k, _ in vals]
    vals = numbers_in("from 1999 to 2003, and 75,000, then 1,500.")
    assert [(v, k) for v, k, _ in vals] == [(1999.0, "year"), (2003.0, "year"), (75000.0, "num"), (1500.0, "num")]
    assert (2024.0, "year") in [(v, k) for v, k, _ in numbers_in("subsidy for FY2024-25")]


def test_match_tolerance_and_scale():
    pool = numbers_in("averaged 20.9 million barrels per day")
    assert _match(21e6, "num", pool)            # rounding within tolerance
    assert not _match(25e6, "num", pool)
    assert _match(20.9, "num", pool)             # "20.9" vs "20.9 million" (scale word elsewhere)


def test_check_numbers_flags_unsupported_figure():
    d = FIXTURE["dossier"]
    ok = {"narration": "In 2023, about 20.9 million barrels a day passed through.", "fact_ids": ["F1"]}
    bad = {"narration": "In 2023, about 30 million barrels a day passed through.", "fact_ids": ["F1"]}
    assert check_numbers(ok, d) == []
    assert check_numbers(bad, d)


# -- research merge ------------------------------------------------------------------------------
def test_domain_and_merge_dedupes_sources():
    assert domain("https://www.bbc.co.uk/news/x") == "bbc.co.uk"
    assert domain("https://edition.cnn.com/a") == "cnn.com"
    p1 = {"summary": "a", "sources": [{"id": "S1", "url": "https://www.eia.gov/x", "title": "t", "publisher": "EIA"}],
          "facts": [{"id": "F1", "claim": "c1", "kind": "number", "source_ids": ["S1"], "quote": "q"},
                    {"id": "F2", "claim": "orphan", "kind": "context", "source_ids": ["S9"], "quote": "q"}]}
    p2 = {"summary": "longer summary", "sources": [{"id": "S1", "url": "https://eia.gov/x/", "title": "t", "publisher": "EIA"},
                                                   {"id": "S2", "url": "https://reuters.com/y", "title": "u", "publisher": "Reuters"}],
          "facts": [{"id": "F1", "claim": "c2", "kind": "number", "source_ids": ["S1", "S2"], "quote": "q"}]}
    d = merge([p1, p2])
    assert len(d["sources"]) == 2
    assert [f["claim"] for f in d["facts"]] == ["c1", "c2"]
    assert d["facts"][1]["independent_sources"] == 2
    assert d["summary"] == "longer summary"


# -- script ---------------------------------------------------------------------------------------
def test_tidy_and_split_long():
    assert tidy("A — B “C”") == 'A , B "C"'.replace(" ,", ",")
    long = "One two three four five. " * 6
    parts = split_long(long.strip(), 12)
    assert all(len(p.split()) <= 12 for p in parts)


# -- visuals helpers -------------------------------------------------------------------------------
def test_number_formatting():
    p = parse_number("$4.2 trillion")
    assert p == ("$", 4.2, " trillion", 1, False)
    assert format_number(*p[:1], 2.1, p[2], p[3], p[4]) == "$2.1 trillion"
    assert parse_number("81,000")[4] is True
    assert compact(12_500_000) == "12.5M"
    assert compact(0.5, "%") == "0.5%"
    assert nice_ticks(0, 97)[-1] >= 97


def test_balance_lines():
    lines = balance_lines("20% OF THE WORLD'S OIL".split(), 20)
    assert len(lines) == 2 and lines[1] != ["OIL"]


def test_srt_and_timestamps(tmp_path):
    words = [["Hello", 0.0, 0.4], ["world.", 0.45, 0.9], ["Next", 2.0, 2.3], ["line", 2.35, 2.7]]
    out = tmp_path / "c.srt"
    srt(words, out)
    txt = out.read_text()
    assert "00:00:00,000 --> " in txt and "Next line" in txt
    assert ts(65) == "1:05" and ts(3725) == "1:02:05"


# -- planner (needs cached Natural Earth data) -----------------------------------------------------
def _have_geo() -> bool:
    from explainer.visuals import assets
    return assets.cache_path("ne", "ne_50m_admin_0_countries.geojson").exists() or any(
        assets.cache_path("x").parent.parent.glob("**/ne_50m_admin_0_countries*"))


@pytest.mark.skipif(not _have_geo(), reason="map data not cached (run `explainer prefetch`)")
def test_planner_rules_only_builds_contiguous_timeline():
    from explainer.visuals.planner import Planner, find_cue
    words = [["The", 0.0, 0.1], ["Strait", 0.1, 0.4], ["of", 0.4, 0.5], ["Hormuz", 0.5, 0.9],
             ["separates", 0.9, 1.3], ["Iran", 1.3, 1.6], ["from", 1.6, 1.8], ["Oman.", 1.8, 2.3]]
    assert find_cue(words, "separates Iran", 0) == 4
    audio = {}
    for b in FIXTURE["script"]["beats"]:
        n = len(b["narration"].split())
        audio[b["id"]] = {"wav": "x.wav", "duration": n * 0.4,
                          "words": [[w, i * 0.4, i * 0.4 + 0.35] for i, w in enumerate(b["narration"].split())]}
    p = Planner(dossier=FIXTURE["dossier"], outline=FIXTURE["outline"], script=FIXTURE["script"], audio=audio,
                style="atlas")
    tl = p.build(use_llm=False)
    shots = tl["shots"]
    assert shots[0]["start"] == pytest.approx(0.25)
    for a, b in zip(shots, shots[1:]):
        assert a["start"] + a["duration"] == pytest.approx(b["start"], abs=1e-3)
    assert shots[-1]["start"] + shots[-1]["duration"] == pytest.approx(tl["duration"], abs=1e-3)
    maps = [s for s in shots if s["type"] == "map"]
    assert maps and "camera_from" in maps[0]            # first map dives in from the globe
    assert any(s["type"] == "chapter" for s in shots)
    assert all(s["duration"] > 0 for s in shots)


@pytest.mark.skipif(not _have_geo(), reason="map data not cached (run `explainer prefetch`)")
def test_gazetteer_rivers_and_chokepoints():
    from explainer.visuals import geo
    g = geo.gazetteer()
    river = g.resolve("Padma")
    assert river is not None and river.kind == "river" and river.lines
    assert g.resolve("Strait of Hormuz").kind == "sea"
    assert g.resolve("UAE").iso3 == "ARE"


@pytest.mark.skipif(not _have_geo(), reason="map data not cached (run `explainer prefetch`)")
def test_resolve_messy_place_names():
    from explainer.visuals import geo
    from explainer.visuals.planner import resolve_name
    g = geo.gazetteer()
    assert resolve_name(g, "Kolkata (Syama Prasad Mookerjee Port)").kind == "city"
    assert resolve_name(g, "West Bengal").kind == "admin1"
    buxar = resolve_name(g, "Buxar, Bihar", [83.98, 25.57])
    assert buxar.name == "Buxar" and buxar.kind == "point"
    assert resolve_name(g, "Murshidabad district") is None


def test_quotes_views_and_events_become_citable_facts():
    from explainer.research.dossier import annotate
    d = {"sources": [{"id": "S1", "domain": "x.org"}], "facts": [{"id": "F1", "claim": "c", "source_ids": ["S1"]}],
         "quotes": [{"id": "Q1", "who": "A. Analyst", "text": "political, not hydrological", "source_ids": ["S1"]}],
         "perspectives": [{"actor": "Dhaka", "view": "wants a guarantee", "source_ids": ["S1"]}],
         "timeline": [{"id": "E1", "date": "1996", "event": "treaty signed", "source_ids": ["S1"]},
                      {"id": "E2", "date": "1997", "event": "unsourced"}],
         "datasets": []}
    annotate(d)
    claims = [f["claim"] for f in d["facts"]]
    assert len(claims) == 4 and 'A. Analyst said: "political, not hydrological"' in claims
    annotate(d)
    assert len(d["facts"]) == 4                     # idempotent
