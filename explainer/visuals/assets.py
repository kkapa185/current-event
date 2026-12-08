"""Downloads and caches every external asset the renderer uses. All are public domain or open
licensed, so finished videos carry no third-party copyright:

* Natural Earth vector data (public domain): countries, provinces, lakes, rivers, cities, ports,
  seas and physical regions.
* Natural Earth shaded relief and NASA Blue Marble rasters (public domain), taken from the
  `basemap-data` wheel on PyPI.
* Google Fonts (SIL Open Font License).
* National flags (public domain) from the country-flags repository.
* The Kokoro-82M voice model (Apache 2.0) from Hugging Face.
"""

from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path

import requests

from explainer import config

NE_BASE = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson"
FONT_BASE = "https://raw.githubusercontent.com/google/fonts/main/ofl"
FLAG_BASE = "https://raw.githubusercontent.com/lipis/flag-icons/main/flags/4x3"
HF_BASE = "https://huggingface.co"

FONTS = {
    "display": "anton/Anton-Regular.ttf",          # heavy condensed caps: captions, thumbnails
    "sans": "inter/Inter[opsz,wght].ttf",          # labels and body text
    "condensed": "oswald/Oswald[wght].ttf",        # map labels, chart labels
    "serif": "playfairdisplay/PlayfairDisplay[wght].ttf",  # quotes (paper style)
    "mono": "jetbrainsmono/JetBrainsMono[wght].ttf",       # coordinates, HUD
}

_lock = threading.Lock()


def cache_path(*parts: str) -> Path:
    p = config.CACHE_DIR.joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _download(url: str, dest: Path, timeout: int = 300) -> Path:
    with _lock:
        if dest.exists() and dest.stat().st_size > 0:
            return dest
        r = requests.get(url, timeout=timeout, stream=True)
        r.raise_for_status()
        tmp = dest.with_suffix(dest.suffix + ".part")
        with tmp.open("wb") as fh:
            for chunk in r.iter_content(1 << 20):
                fh.write(chunk)
        expected = int(r.headers.get("content-length") or 0)
        if expected and "gzip" not in r.headers.get("content-encoding", "") and tmp.stat().st_size != expected:
            tmp.unlink(missing_ok=True)
            raise IOError(f"incomplete download of {url}")
        tmp.replace(dest)
        return dest


def natural_earth(name: str) -> Path:
    """Path to a Natural Earth GeoJSON layer, e.g. 'ne_50m_admin_0_countries'."""
    return _download(f"{NE_BASE}/{name}.geojson", cache_path("ne", f"{name}.geojson"))


def load_geojson(name: str) -> dict:
    return json.loads(natural_earth(name).read_text(encoding="utf-8"))


def font(role: str) -> Path:
    rel = FONTS[role]
    return _download(f"{FONT_BASE}/{rel}", cache_path("fonts", Path(rel).name))


def flag(iso2: str) -> Path | None:
    """A 4:3 PNG of a national flag (rasterised from the flag-icons SVG), or None."""
    iso2 = iso2.lower()
    if len(iso2) != 2 or not iso2.isalpha():
        return None
    png = cache_path("flags", f"{iso2}.png")
    if png.exists():
        return png
    try:
        import cairosvg
        svg = _download(f"{FLAG_BASE}/{iso2}.svg", cache_path("flags", f"{iso2}.svg"), timeout=60)
        cairosvg.svg2png(bytestring=svg.read_bytes(), write_to=str(png), output_width=640)
        return png
    except (ImportError, requests.RequestException, IOError, ValueError):
        return None


def relief_rasters() -> dict[str, Path]:
    """Extract shadedrelief.jpg (10800x5400) and bmng.jpg (5400x2700) from basemap-data."""
    out = {name: cache_path("raster", name) for name in ("shadedrelief.jpg", "bmng.jpg", "etopo1.jpg")}
    if all(p.exists() for p in out.values()):
        return out
    meta = requests.get("https://pypi.org/pypi/basemap-data/json", timeout=60).json()
    wheel = next(u for u in meta["urls"] if u["filename"].endswith(".whl"))
    whl = _download(wheel["url"], cache_path("raster", wheel["filename"]), timeout=900)
    with zipfile.ZipFile(whl) as z:
        for name, dest in out.items():
            dest.write_bytes(z.read(f"mpl_toolkits/basemap_data/{name}"))
    whl.unlink(missing_ok=True)
    return out


def kokoro_files() -> dict[str, Path]:
    """The timestamped Kokoro ONNX model (returns per-phoneme durations) and its tokenizer."""
    repo = config.KOKORO_REPO
    files = {"model": config.KOKORO_MODEL_FILE, "tokenizer": "tokenizer.json"}
    return {k: _download(f"{HF_BASE}/{repo}/resolve/main/{v}", cache_path("kokoro", repo.replace("/", "__"), v),
                         timeout=1800) for k, v in files.items()}


def kokoro_voice(voice: str) -> Path:
    repo = config.KOKORO_REPO
    return _download(f"{HF_BASE}/{repo}/resolve/main/voices/{voice}.bin",
                     cache_path("kokoro", repo.replace("/", "__"), "voices", f"{voice}.bin"))


def prefetch_all() -> None:
    """Fetch everything a build needs (first run on a new machine)."""
    for layer in ("ne_110m_admin_0_countries", "ne_50m_admin_0_countries", "ne_10m_admin_0_countries",
                  "ne_50m_lakes", "ne_50m_rivers_lake_centerlines", "ne_10m_populated_places_simple",
                  "ne_10m_geography_marine_polys", "ne_10m_geography_regions_points",
                  "ne_10m_ports", "ne_50m_admin_1_states_provinces", "ne_10m_admin_1_states_provinces"):
        natural_earth(layer)
    for role in FONTS:
        font(role)
    relief_rasters()


def read_bytes_url(url: str, timeout: int = 60) -> bytes:
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    return r.content


def image_from_url(url: str):
    from PIL import Image
    return Image.open(io.BytesIO(read_bytes_url(url)))
