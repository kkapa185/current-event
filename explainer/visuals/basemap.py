"""The terrain under every map: shaded-relief land and seafloor-shaded ocean, sampled for any
camera.

Prepared once (cached as .npy, memory-mapped by every render worker):
* shade: hillshade detail from Natural Earth's 10800x5400 shaded relief, as a mip pyramid
  (128 = flat), so close zooms keep mountain texture and far zooms do not shimmer;
* land_rgb: hypsometric land colour (green lowlands, brown mountains, white ice) from ETOPO1,
  blurred so the shading comes only from `shade`, spread into the sea so coasts never fringe;
* ocean_lum: seafloor brightness from ETOPO1 (shelves light, trenches dark), mapped per theme
  through a colour ramp at render time;
* a land mask used only during preparation.

At render time the ocean is painted everywhere and the land is painted through a clip of the
vector coastline, so coasts stay sharp at any zoom while the raster stays soft.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from explainer.visuals import assets, geo

Image.MAX_IMAGE_PIXELS = None
PREP_VERSION = "v2"


def _box_blur(a: np.ndarray, r: int, axis: int) -> np.ndarray:
    if r <= 0:
        return a
    c = np.cumsum(a, axis=axis, dtype=np.float64)
    n = a.shape[axis]
    idx_hi = np.clip(np.arange(n) + r, 0, n - 1)
    idx_lo = np.clip(np.arange(n) - r - 1, -1, n - 1)
    hi = np.take(c, idx_hi, axis=axis)
    lo = np.where(
        (idx_lo >= 0).reshape([-1 if i == axis else 1 for i in range(a.ndim)]),
        np.take(c, np.clip(idx_lo, 0, n - 1), axis=axis), 0.0)
    width = (idx_hi - idx_lo).reshape([-1 if i == axis else 1 for i in range(a.ndim)])
    return (hi - lo) / width


def blur(a: np.ndarray, r: int, passes: int = 3) -> np.ndarray:
    out = a.astype(np.float64)
    for _ in range(passes):
        out = _box_blur(_box_blur(out, r, 0), r, 1)
    return out


def _fill_outside(img: np.ndarray, mask: np.ndarray, radii=(2, 6, 18, 54)) -> np.ndarray:
    """Spread `img` values from where mask is True into where it is False (normalised blur)."""
    out = img.astype(np.float64).copy()
    m = mask.astype(np.float64)
    known = mask.copy()
    for r in radii:
        if known.all():
            break
        num = blur(out * known[..., None] if out.ndim == 3 else out * known, r, 2)
        den = blur(known.astype(np.float64), r, 2)
        den3 = den[..., None] if out.ndim == 3 else den
        fill = num / np.maximum(den3, 1e-6)
        newly = (~known) & (den > 0.02)
        if out.ndim == 3:
            out[newly] = fill[newly]
        else:
            out[newly] = fill[newly]
        known = known | newly
    del m
    return out


def land_mask(width: int, height: int) -> np.ndarray:
    """Land (True) for an equirectangular grid, rasterised from Natural Earth countries."""
    lay = geo.countries("50m")
    img = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(img)
    sx, sy = width / 360.0, height / 180.0
    for f in lay.features:
        for (s, e), hole in zip(f.rings, f.holes):
            pts = lay.coords[s:e]
            xy = [((lo + 180.0) * sx, (90.0 - la) * sy) for lo, la in pts]
            if len(xy) >= 3:
                draw.polygon(xy, fill=0 if hole else 255)
    # Antarctica's ice shelf and lakes are fine as land/water from NE; Caspian stays water.
    return np.asarray(img) > 127


def _prep_dir() -> Path:
    return assets.cache_path("raster", f"prep_{PREP_VERSION}", "x").parent


def prepare(force: bool = False) -> None:
    d = _prep_dir()
    if not force and (d / "done").exists():
        return
    rasters = assets.relief_rasters()
    # hillshade detail pyramid
    sr = np.asarray(Image.open(rasters["shadedrelief.jpg"]).convert("L"), dtype=np.float32)
    base = blur(sr, 10, 2)
    shade = np.clip(128.0 * sr / np.maximum(base, 1.0), 0, 255).astype(np.uint8)
    level = shade
    for i in range(4):
        np.save(d / f"shade_{i}.npy", level)
        level = np.asarray(Image.fromarray(level).resize((level.shape[1] // 2, level.shape[0] // 2),
                                                         Image.BOX))
    # etopo: land colour and ocean brightness
    et = np.asarray(Image.open(rasters["etopo1.jpg"]).convert("RGB"), dtype=np.float32)
    h, w = et.shape[:2]
    mask = land_mask(w, h)
    np.save(d / "landmask.npy", mask)
    land_col = blur(et, 3, 2)
    land_col = _fill_outside(land_col, mask)
    land_small = np.asarray(Image.fromarray(np.clip(land_col, 0, 255).astype(np.uint8)).resize(
        (w // 2, h // 2), Image.BOX))
    np.save(d / "land_rgb.npy", land_small)
    lum = et @ np.array([0.30, 0.55, 0.15], dtype=np.float32)
    ocean = _fill_outside(lum, ~mask)
    np.save(d / "ocean_lum.npy", np.clip(ocean, 0, 255).astype(np.uint8))
    bm = np.asarray(Image.open(rasters["bmng.jpg"]).convert("RGB"))
    np.save(d / "bluemarble.npy", bm)
    (d / "done").write_text(PREP_VERSION)


@lru_cache(maxsize=None)
def _arr(name: str) -> np.ndarray:
    prepare()
    # loaded into RAM: gathers from a memory map are several times slower
    return np.ascontiguousarray(np.load(_prep_dir() / f"{name}.npy"))


def sample(arr: np.ndarray, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
    """Bilinear sample of an equirectangular raster at lon/lat (degrees)."""
    h, w = arr.shape[:2]
    fx = (lon + 180.0) / 360.0 * w - 0.5
    fy = (90.0 - lat) / 180.0 * h - 0.5
    x0 = np.floor(fx).astype(np.int64)
    y0 = np.floor(fy).astype(np.int64)
    tx = (fx - x0).astype(np.float32)
    ty = (fy - y0).astype(np.float32)
    x0w, x1w = x0 % w, (x0 + 1) % w
    y0c, y1c = np.clip(y0, 0, h - 1) * w, np.clip(y0 + 1, 0, h - 1) * w
    flat = arr.reshape(h * w, -1) if arr.ndim == 3 else arr.reshape(h * w)
    if arr.ndim == 3:
        tx, ty = tx[..., None], ty[..., None]
    a = np.take(flat, y0c + x0w, axis=0).astype(np.float32)
    b = np.take(flat, y0c + x1w, axis=0).astype(np.float32)
    c = np.take(flat, y1c + x0w, axis=0).astype(np.float32)
    d = np.take(flat, y1c + x1w, axis=0).astype(np.float32)
    top = a + (b - a) * tx
    return top + ((c + (d - c) * tx) - top) * ty


def _ramp(stops: list[tuple[float, tuple[int, int, int]]]) -> np.ndarray:
    xs = np.array([s for s, _ in stops]) * 255.0
    cols = np.array([c for _, c in stops], dtype=np.float32)
    lut = np.zeros((256, 3), np.float32)
    for ch in range(3):
        lut[:, ch] = np.interp(np.arange(256), xs, cols[:, ch])
    return lut


def render(ortho: geo.Ortho, theme: dict, gw: int, gh: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(ocean_rgb, land_rgb, valid) arrays of shape (gh, gw, ...) for this projection.
    Pixels off the globe are marked invalid (space)."""
    lon, lat, valid = ortho.inverse_grid(gw, gh)
    style = theme["map"]
    # ocean
    lut = _ramp(style["ocean_ramp"])
    olum = sample(_arr("ocean_lum"), lon, lat)
    ocean = lut[np.clip(olum, 0, 255).astype(np.uint8)]
    # land
    if style.get("land_source") == "bluemarble":
        land = sample(_arr("bluemarble"), lon, lat)
        ocean = land.copy()
    else:
        # pick the shade mip level whose texel size best matches the output pixel size
        texels_per_px = (10800 / (2 * math.pi)) / (ortho.R * gw / ortho.w)
        lvl = int(np.clip(math.floor(math.log2(max(texels_per_px, 1.0))), 0, 3))
        shade = sample(_arr(f"shade_{lvl}"), lon, lat) / 128.0
        strength = style.get("relief", 1.0)
        shade = 1.0 + (shade - 1.0) * strength
        if style.get("land_source") == "hypsometric":
            col = sample(_arr("land_rgb"), lon, lat)
            sat = style.get("land_saturation", 1.0)
            grey = col.mean(axis=-1, keepdims=True)
            col = grey + (col - grey) * sat
            col = col * style.get("land_brightness", 1.0)
        else:
            col = np.empty(lon.shape + (3,), np.float32)
            col[...] = np.array(style["land_color"], np.float32)
        land = col * shade[..., None]
    return np.clip(ocean, 0, 255), np.clip(land, 0, 255), valid
