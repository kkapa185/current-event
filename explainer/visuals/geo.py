"""Geography for the map scenes: Natural Earth layers, a gazetteer that turns names from the script
("Iran", "Strait of Hormuz", "Ras Tanura", "Zagros Mountains") into places, the orthographic globe
projection and the camera that flies between places.

Orthographic is used at every zoom: from far away it is the globe seen from space, close in it is
indistinguishable from a regional map, so one camera can fly continuously from one to the other,
which is what makes RealLifeLore and CaspianReport maps feel alive.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from explainer.visuals import assets

EARTH_KM = 6371.0
D2R = math.pi / 180.0


# --------------------------------------------------------------------------------------------
# Layers
# --------------------------------------------------------------------------------------------
@dataclass
class Feature:
    name: str
    props: dict
    rings: list[tuple[int, int]]          # (start, end) slices into Layer.coords
    holes: list[bool]                     # True for interior rings
    bbox: tuple[float, float, float, float]  # lon0, lat0, lon1, lat1
    label: tuple[float, float]


class Layer:
    """All rings of one Natural Earth GeoJSON file in one (N, 2) lon/lat array."""

    def __init__(self, name: str, name_keys: tuple[str, ...] = ("NAME", "name")):
        data = assets.load_geojson(name)
        coords: list[np.ndarray] = []
        self.features: list[Feature] = []
        n = 0
        for f in data["features"]:
            geom = f.get("geometry") or {}
            props = f.get("properties") or {}
            fname = next((str(props[k]) for k in name_keys if props.get(k)), "")
            polys: list = []
            if geom.get("type") == "Polygon":
                polys = [geom["coordinates"]]
            elif geom.get("type") == "MultiPolygon":
                polys = geom["coordinates"]
            elif geom.get("type") == "LineString":
                polys = [[geom["coordinates"]]]
            elif geom.get("type") == "MultiLineString":
                polys = [[line] for line in geom["coordinates"]]
            elif geom.get("type") == "Point":
                lon, lat = geom["coordinates"][:2]
                self.features.append(Feature(fname, props, [], [], (lon, lat, lon, lat), (lon, lat)))
                continue
            rings, holes = [], []
            for poly in polys:
                for i, ring in enumerate(poly):
                    arr = np.asarray(ring, dtype=np.float64)[:, :2]
                    if len(arr) < 2:
                        continue
                    coords.append(arr)
                    rings.append((n, n + len(arr)))
                    holes.append(i > 0)
                    n += len(arr)
            if not rings:
                continue
            allpts = np.concatenate([coords[-k] for k in range(1, len(rings) + 1)])
            bbox = (float(allpts[:, 0].min()), float(allpts[:, 1].min()),
                    float(allpts[:, 0].max()), float(allpts[:, 1].max()))
            lx, ly = props.get("LABEL_X"), props.get("LABEL_Y")
            if lx is None or ly is None:
                # centre of the largest ring (the main landmass, not a far-off island)
                sizes = [e - s for s, e in rings]
                k = len(rings) - sizes.index(max(sizes))
                big = coords[-k]
                lx, ly = float(big[:, 0].mean()), float(big[:, 1].mean())
            self.features.append(Feature(fname, props, rings, holes, bbox, (float(lx), float(ly))))
        self.coords = np.concatenate(coords) if coords else np.zeros((0, 2))
        # unit vectors on the sphere, for fast projection of any camera
        lon, lat = self.coords[:, 0] * D2R, self.coords[:, 1] * D2R
        self.xyz = np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], axis=1)

    def by_name(self) -> dict[str, Feature]:
        return {f.name: f for f in self.features}

    def ring_index(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Per ring: start, end, centre unit vector, angular radius (for fast visibility culling)."""
        if getattr(self, "_ring_index", None) is None:
            starts, ends, centres, radii = [], [], [], []
            for f in self.features:
                for s, e in f.rings:
                    pts = self.xyz[s:e]
                    c = pts.mean(axis=0)
                    c = c / (np.linalg.norm(c) or 1.0)
                    starts.append(s)
                    ends.append(e)
                    centres.append(c)
                    radii.append(float(np.arccos(np.clip(pts @ c, -1, 1)).max()))
            self._ring_index = (np.array(starts), np.array(ends), np.array(centres).reshape(-1, 3),
                                np.array(radii))
        return self._ring_index


@lru_cache(maxsize=None)
def layer(name: str) -> Layer:
    keys = ("NAME", "name", "ADMIN")
    if "admin_1" in name:
        keys = ("name", "name_en", "NAME")
    return Layer(name, keys)


def countries(detail: str = "50m") -> Layer:
    return layer(f"ne_{detail}_admin_0_countries")


# --------------------------------------------------------------------------------------------
# Gazetteer
# --------------------------------------------------------------------------------------------
ALIASES = {
    "us": "united states of america", "usa": "united states of america", "u.s.": "united states of america",
    "united states": "united states of america", "america": "united states of america",
    "uk": "united kingdom", "britain": "united kingdom", "great britain": "united kingdom",
    "england": "united kingdom", "uae": "united arab emirates", "emirates": "united arab emirates",
    "russia": "russia", "russian federation": "russia", "south korea": "south korea",
    "korea": "south korea", "north korea": "north korea", "dprk": "north korea",
    "drc": "dem. rep. congo", "democratic republic of the congo": "dem. rep. congo",
    "congo-kinshasa": "dem. rep. congo", "republic of the congo": "congo", "congo-brazzaville": "congo",
    "ivory coast": "côte d'ivoire", "cote d'ivoire": "côte d'ivoire", "czech republic": "czechia",
    "burma": "myanmar", "persia": "iran", "holland": "netherlands", "the netherlands": "netherlands",
    "taiwan": "taiwan", "palestine": "palestine", "gaza": "gaza strip", "west bank": "west bank",
    "eswatini": "eswatini", "swaziland": "eswatini", "east timor": "timor-leste",
    "bosnia": "bosnia and herz.", "bosnia and herzegovina": "bosnia and herz.",
    "central african republic": "central african rep.", "south sudan": "s. sudan",
    "dominican republic": "dominican rep.", "equatorial guinea": "eq. guinea",
    "solomon islands": "solomon is.", "western sahara": "w. sahara", "north macedonia": "macedonia",
    "hormuz": "strait of hormuz", "the gulf": "persian gulf", "arabian gulf": "persian gulf",
    "bab el-mandeb": "bab-el-mandeb", "bab al-mandab": "bab-el-mandeb", "bab el mandeb": "bab-el-mandeb",
    "suez": "suez canal", "malacca strait": "strait of malacca", "taiwan strait": "taiwan strait",
    "ganga": "ganges", "padma": "ganges", "ganges river": "ganges", "river ganges": "ganges",
    "gerd": "grand ethiopian renaissance dam", "nile river": "nile", "river nile": "nile",
    "brahmaputra river": "brahmaputra", "jamuna": "brahmaputra", "indus river": "indus",
    "mekong river": "mekong", "yangtze river": "chang jiang", "yangtze": "chang jiang",
    "euphrates river": "euphrates", "tigris river": "tigris", "danube river": "danube",
    "dnieper river": "dnieper", "dnipro": "dnieper", "amazon river": "amazon", "colorado river": "colorado",
    "mississippi river": "mississippi",
}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"^the\s+", "", text.strip())
    text = re.sub(r"[^a-z0-9.' -]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Place:
    name: str
    kind: str                     # country | admin1 | city | port | sea | region | point
    lon: float
    lat: float
    bbox: tuple[float, float, float, float] | None = None
    iso2: str | None = None
    iso3: str | None = None
    layer: str | None = None
    feature: Feature | None = field(default=None, repr=False)
    population: float | None = None
    lines: list | None = field(default=None, repr=False)   # rivers: [(n, 2) lon/lat arrays]

    @property
    def lonlat(self) -> tuple[float, float]:
        return self.lon, self.lat


# A few chokepoints and features that matter in geopolitics but are points, not NE polygons.
EXTRA_POINTS = {
    "strait of hormuz": (56.45, 26.57, "sea"),
    "sundarbans": (89.2, 21.95, "point"),
    "bab-el-mandeb": (43.33, 12.58, "sea"),
    "suez canal": (32.35, 30.6, "point"),
    "panama canal": (-79.68, 9.12, "point"),
    "strait of malacca": (100.0, 3.5, "sea"),
    "taiwan strait": (119.5, 24.0, "sea"),
    "bosphorus": (29.05, 41.12, "sea"),
    "strait of gibraltar": (-5.6, 35.95, "sea"),
    "danish straits": (11.0, 55.7, "sea"),
    "english channel": (-1.5, 50.2, "sea"),
    "kerch strait": (36.55, 45.3, "sea"),
    "cape of good hope": (18.47, -34.36, "point"),
    "gaza strip": (34.39, 31.42, "region"),
    "west bank": (35.25, 31.95, "region"),
    "crimea": (34.1, 45.3, "region"),
    "donbas": (38.0, 48.2, "region"),
    "kashmir": (75.0, 34.5, "region"),
    "south china sea": (114.0, 12.0, "sea"),
    "spratly islands": (114.0, 10.0, "region"),
    "golan heights": (35.75, 33.0, "region"),
    "sinai peninsula": (33.8, 29.5, "region"),
    "arabian peninsula": (47.0, 23.0, "region"),
    "horn of africa": (45.0, 8.0, "region"),
    "sahel": (5.0, 15.0, "region"),
    "kharg island": (50.32, 29.25, "point"),
    "ras tanura": (50.16, 26.64, "port"),
    "fujairah": (56.33, 25.12, "port"),
    "jebel ali": (55.03, 25.01, "port"),
    "yanbu": (38.06, 24.09, "port"),
    "jask": (57.77, 25.64, "port"),
    "bandar abbas": (56.27, 27.18, "city"),
    "diego garcia": (72.42, -7.32, "point"),
    "greenland": (-41.0, 74.0, "region"),
    "farakka barrage": (87.92, 24.80, "point"),
    "hardinge bridge": (89.03, 24.07, "point"),
    "three gorges dam": (111.0, 30.82, "point"),
    "grand ethiopian renaissance dam": (35.09, 11.21, "point"),
    "aswan high dam": (32.88, 23.97, "point"),
    "kakhovka dam": (33.37, 46.78, "point"),
    "zaporizhzhia nuclear power plant": (34.59, 47.51, "point"),
}


class Gazetteer:
    def __init__(self) -> None:
        self._index: dict[str, Place] = {}
        self._build()

    def _add(self, key: str, place: Place, overwrite: bool = False) -> None:
        k = norm(key)
        if k and (overwrite or k not in self._index):
            self._index[k] = place

    def _build(self) -> None:
        for f in countries("50m").features:
            p = f.props
            iso2 = p.get("ISO_A2_EH") if p.get("ISO_A2_EH") not in (None, "-99") else p.get("ISO_A2")
            iso3 = p.get("ADM0_A3") or p.get("ISO_A3")
            place = Place(f.name, "country", f.label[0], f.label[1], f.bbox,
                          iso2=None if iso2 in (None, "-99") else str(iso2),
                          iso3=iso3, layer="admin_0", feature=f, population=p.get("POP_EST"))
            for key in ("NAME", "NAME_LONG", "ADMIN", "FORMAL_EN", "NAME_ALT", "NAME_SORT", "BRK_NAME",
                        "NAME_CIAWF", "GEOUNIT", "SUBUNIT", "ISO_A3", "ADM0_A3"):
                if p.get(key):
                    self._add(str(p[key]), place, overwrite=key in ("NAME", "ADMIN"))
        self._rivers()
        for name, (lon, lat, kind) in EXTRA_POINTS.items():
            self._add(name, Place(name.title(), kind, lon, lat, None), overwrite=True)
        for f in layer("ne_10m_geography_marine_polys").features:
            if f.name:
                self._add(f.name, Place(f.name.title() if f.name.isupper() else f.name, "sea",
                                        f.label[0], f.label[1], f.bbox, layer="marine", feature=f))
        for f in layer("ne_10m_geography_regions_points").features:
            if f.name:
                self._add(f.name, Place(f.name, "point", f.label[0], f.label[1]))
        for f in layer("ne_10m_ports").features:
            if f.name:
                self._add(f.name, Place(f.name, "port", f.label[0], f.label[1]))
        # cities last, biggest first, so "Sydney" is the Australian one
        cities = sorted(layer("ne_10m_populated_places_simple").features,
                        key=lambda f: -(f.props.get("pop_max") or 0))
        for f in cities:
            p = f.props
            place = Place(f.name, "city", float(p.get("longitude", f.label[0])), float(p.get("latitude", f.label[1])),
                          iso2=p.get("iso_a2"), population=p.get("pop_max"))
            self._add(f.name, place)
            if p.get("nameascii"):
                self._add(p["nameascii"], place)
            if p.get("adm0name"):
                self._add(f"{f.name}, {p['adm0name']}", place)

    def _rivers(self) -> None:
        """Rivers by name (all segments of a name together); not overwriting countries."""
        try:
            lay = layer("ne_50m_rivers_lake_centerlines")
        except Exception:  # noqa: BLE001 - rivers are optional
            return
        groups: dict[str, list[np.ndarray]] = {}
        for f in lay.features:
            if f.name:
                groups.setdefault(f.name, []).extend(lay.coords[s:e] for s, e in f.rings)
        for name, lines in groups.items():
            allpts = np.concatenate(lines)
            longest = max(lines, key=len)
            mid = longest[len(longest) // 2]
            bbox = (float(allpts[:, 0].min()), float(allpts[:, 1].min()),
                    float(allpts[:, 0].max()), float(allpts[:, 1].max()))
            place = Place(name, "river", float(mid[0]), float(mid[1]), bbox, layer="rivers", lines=lines)
            self._add(name, place)
            self._add(f"{name} river", place)

    def resolve(self, name: str, lonlat: list | tuple | None = None) -> Place | None:
        """Find a place by name. `lonlat` (from the planner) is used when the name is unknown."""
        if not name and lonlat:
            return Place("", "point", float(lonlat[0]), float(lonlat[1]))
        k = norm(name)
        k = ALIASES.get(k, k)
        hit = self._index.get(k)
        if hit is None:
            for variant in (k.replace("saint ", "st. "), k.replace("st. ", "saint "), k.rstrip("s"),
                            re.sub(r"^(port of|city of|province of|region of) ", "", k)):
                hit = self._index.get(ALIASES.get(variant, variant))
                if hit:
                    break
        if hit is None and lonlat:
            return Place(name, "point", float(lonlat[0]), float(lonlat[1]))
        return hit

    def admin1(self, name: str) -> Place | None:
        """Provinces/states/divisions. The 50m layer (large countries) is tried first; the 10m
        layer (every country, ~40 MB) is loaded on first miss and skipped if it is unavailable."""
        k = norm(name)
        k = re.sub(r"\s+(state|province|division|governorate|oblast|prefecture|region)$", "", k)
        if not k:
            return None
        for lname in ("ne_50m_admin_1_states_provinces", "ne_10m_admin_1_states_provinces"):
            idx = self._admin1_index(lname)
            if k in idx:
                f = idx[k]
                return Place(f.name, "admin1", f.label[0], f.label[1], f.bbox, layer=lname, feature=f)
        return None

    def _admin1_index(self, lname: str) -> dict:
        cache = self.__dict__.setdefault("_a1", {})
        if lname not in cache:
            idx: dict = {}
            try:
                for f in layer(lname).features:
                    for key in (f.name, f.props.get("name_en"), f.props.get("name_alt")):
                        for alt in str(key or "").split("|"):
                            if alt and norm(alt) not in idx:
                                idx[norm(alt)] = f
            except Exception:  # noqa: BLE001 - provinces are optional
                pass
            cache[lname] = idx
        return cache[lname]


@lru_cache(maxsize=1)
def gazetteer() -> Gazetteer:
    return Gazetteer()


# --------------------------------------------------------------------------------------------
# Projection and camera
# --------------------------------------------------------------------------------------------
def lonlat_to_xyz(lon: float, lat: float) -> np.ndarray:
    lo, la = lon * D2R, lat * D2R
    return np.array([math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)])


def xyz_to_lonlat(v: np.ndarray) -> tuple[float, float]:
    v = v / np.linalg.norm(v)
    return math.degrees(math.atan2(v[1], v[0])), math.degrees(math.asin(max(-1.0, min(1.0, v[2]))))


def great_circle_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    va, vb = lonlat_to_xyz(*a), lonlat_to_xyz(*b)
    return EARTH_KM * math.acos(max(-1.0, min(1.0, float(va @ vb))))


def slerp_points(a: tuple[float, float], b: tuple[float, float], n: int = 64) -> np.ndarray:
    """n lon/lat points along the great circle from a to b."""
    va, vb = lonlat_to_xyz(*a), lonlat_to_xyz(*b)
    omega = math.acos(max(-1.0, min(1.0, float(va @ vb))))
    if omega < 1e-9:
        return np.array([a] * n, dtype=float)
    ts = np.linspace(0, 1, n)
    pts = (np.sin((1 - ts) * omega)[:, None] * va + np.sin(ts * omega)[:, None] * vb) / math.sin(omega)
    lon = np.degrees(np.arctan2(pts[:, 1], pts[:, 0]))
    lat = np.degrees(np.arcsin(np.clip(pts[:, 2], -1, 1)))
    return np.stack([lon, lat], axis=1)


@dataclass
class Camera:
    lon: float
    lat: float
    radius: float  # globe radius in output pixels (zoom)
    tilt: float = 0.0  # unused placeholder for future perspective views

    @property
    def span_km(self) -> float:
        return 1920 / self.radius * EARTH_KM  # approx width of view at 1080p


class Ortho:
    """Orthographic projection for a camera and an output size."""

    def __init__(self, cam: Camera, width: int, height: int):
        self.cam, self.w, self.h = cam, width, height
        self.cx, self.cy, self.R = width / 2.0, height / 2.0, cam.radius
        lo, la = cam.lon * D2R, cam.lat * D2R
        # rotation: world xyz -> camera frame (x right, y up, z towards viewer)
        self.east = np.array([-math.sin(lo), math.cos(lo), 0.0])
        self.north = np.array([-math.sin(la) * math.cos(lo), -math.sin(la) * math.sin(lo), math.cos(la)])
        self.out = np.array([math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)])

    def project_xyz(self, xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        x = xyz @ self.east
        y = xyz @ self.north
        z = xyz @ self.out
        return self.cx + self.R * x, self.cy - self.R * y, z

    def project(self, lon, lat):
        lon = np.asarray(lon, dtype=float) * D2R
        lat = np.asarray(lat, dtype=float) * D2R
        xyz = np.stack([np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], axis=-1)
        return self.project_xyz(xyz)

    def point(self, lon: float, lat: float) -> tuple[float, float, bool]:
        x, y, z = self.project([lon], [lat])
        return float(x[0]), float(y[0]), bool(z[0] > 0)

    def inverse_grid(self, gw: int, gh: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """lon, lat (degrees) and validity for a gw x gh grid covering the output frame."""
        xs = (np.arange(gw) + 0.5) * (self.w / gw)
        ys = (np.arange(gh) + 0.5) * (self.h / gh)
        u = (xs[None, :] - self.cx) / self.R
        v = (self.cy - ys[:, None]) / self.R
        rho2 = u * u + v * v
        valid = rho2 < 1.0
        z = np.sqrt(np.clip(1.0 - rho2, 0.0, 1.0))
        # world vector = u*east + v*north + z*out
        X = u * self.east[0] + v * self.north[0] + z * self.out[0]
        Y = u * self.east[1] + v * self.north[1] + z * self.out[1]
        Z = v * self.north[2] + z * self.out[2]
        lon = np.degrees(np.arctan2(Y, X))
        lat = np.degrees(np.arcsin(np.clip(Z, -1.0, 1.0)))
        return lon, lat, valid

    def km_to_px(self, km: float) -> float:
        return self.R * km / EARTH_KM


def fit_camera(points: list[tuple[float, float]], width: int, height: int, *, fill: float = 0.62,
               min_span_km: float = 250.0, max_radius: float | None = None) -> Camera:
    """A camera centred on the points that shows them all, using `fill` of the frame."""
    if not points:
        return Camera(20.0, 20.0, height * 0.42)
    vecs = np.array([lonlat_to_xyz(lo, la) for lo, la in points])
    centre = vecs.mean(axis=0)
    if np.linalg.norm(centre) < 1e-6:
        centre = vecs[0]
    lon, lat = xyz_to_lonlat(centre)
    probe = Ortho(Camera(lon, lat, 1.0), width, height)
    x, y, z = probe.project_xyz(vecs)
    if np.any(z < 0.05):  # points around the globe: show the whole globe
        return Camera(lon, lat, height * 0.42)
    dx = np.max(np.abs(x - probe.cx)) + 1e-9
    dy = np.max(np.abs(y - probe.cy)) + 1e-9
    radius = min(fill * width / 2 / dx, fill * height / 2 / dy)
    max_r = max_radius or (width / (min_span_km / EARTH_KM))
    radius = float(np.clip(radius, height * 0.42, max_r))
    return Camera(lon, lat, radius)


def interpolate_camera(a: Camera, b: Camera, t: float) -> Camera:
    """Fly from a to b (t in 0..1, already eased): great-circle pan with a zoom-out arc when the
    two views are far apart, so the viewer keeps their bearings."""
    va, vb = lonlat_to_xyz(a.lon, a.lat), lonlat_to_xyz(b.lon, b.lat)
    omega = math.acos(max(-1.0, min(1.0, float(va @ vb))))
    if omega < 1e-7:
        v = va
    else:
        v = (math.sin((1 - t) * omega) * va + math.sin(t * omega) * vb) / math.sin(omega)
    lon, lat = xyz_to_lonlat(v)
    la, lb = math.log(a.radius), math.log(b.radius)
    log_r = la + (lb - la) * t
    # zoom out mid-flight in proportion to how far the camera travels relative to the view
    travel_px = omega * min(a.radius, b.radius)
    if travel_px > 400:
        dip = min(math.log(travel_px / 400.0) * 0.9, max(la, lb) - math.log(420.0))
        log_r -= max(dip, 0.0) * math.sin(math.pi * t)
    return Camera(lon, lat, math.exp(log_r))
