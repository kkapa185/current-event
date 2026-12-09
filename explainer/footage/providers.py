"""Free stock-footage libraries. Each provider turns a query into candidates that carry
everything needed to judge, download and credit a clip.

* Wikimedia Commons: no key. Public-domain (US government, NASA, VOA...), CC0 and CC BY clips,
  served with ready-made 480p/720p/1080p transcodes, so screening downloads stay small.
* NASA Image and Video Library: no key. Public domain (NASA media guidelines: no endorsement,
  no NASA insignia as a logo).
* Pexels (PEXELS_API_KEY) and Pixabay (PIXABAY_API_KEY): free keys, the deepest libraries of
  modern generic B-roll; both licences allow use in videos without attribution (credited anyway).

Search answers are cached on disk, so re-planning a video costs no requests."""

from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

from explainer import config
from explainer.run_state import log


@dataclass
class Candidate:
    provider: str
    id: str
    title: str
    text: str = ""            # title + description + tags/categories (for matching)
    page_url: str = ""
    file_url: str = ""        # rendition used for the final cut (<= 1080p when offered)
    preview_url: str = ""     # small rendition for screening
    width: int = 0
    height: int = 0
    duration: float = 0.0
    license: str = ""         # short licence name as the library gives it
    license_url: str = ""
    author: str = ""
    size: int = 0             # bytes of file_url when known
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.id}"

    @property
    def lic_class(self) -> str:
        return license_class(self.license, self.provider)

    def credit(self) -> str:
        """'Author / Library (licence)', without repeats: 'NASA', 'J. Doe / Wikimedia Commons (CC BY 4.0)'."""
        lib = PROVIDER_LABEL.get(self.provider, self.provider)
        who = self.author.strip()
        if who.lower() == lib.lower():
            who = ""
        lic = "" if self.lic_class in ("pexels", "pixabay") or self.provider == "nasa" else self.license
        parts = [p for p in (who, lib) if p]
        return " / ".join(parts) + (f" ({lic})" if lic else "")

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "Candidate":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


PROVIDER_LABEL = {"commons": "Wikimedia Commons", "nasa": "NASA", "pexels": "Pexels", "pixabay": "Pixabay"}


def license_class(lic: str, provider: str = "") -> str:
    """pd | cc0 | cc-by | cc-by-sa | ogl | pexels | pixabay | other"""
    if provider in ("pexels", "pixabay"):
        return provider
    if provider == "nasa":
        return "pd"
    s = (lic or "").lower().replace("-", " ")
    if "public domain" in s or s.startswith("pd") or "pdm" in s:
        return "pd"
    if "cc0" in s or "cc zero" in s:
        return "cc0"
    if "nc" in s.split() or "nd" in s.split():
        return "other"
    if s.startswith("cc by sa"):
        return "cc-by-sa"
    if s.startswith("cc by"):
        return "cc-by"
    if s.startswith("ogl"):
        return "ogl"
    return "other"


def allowed_license(c: Candidate) -> bool:
    return c.lic_class in config.FOOTAGE_LICENSES


# --------------------------------------------------------------------------------------------
def user_agent(url: str) -> str:
    """The User-Agent for a request: Wikimedia hosts also get the configured contact."""
    host = url.split("/")[2] if "://" in url else url
    if host.endswith("wikimedia.org") and config.WIKIMEDIA_CONTACT:
        import requests as _rq
        return f"explainer-footage/0.1 ({config.WIKIMEDIA_CONTACT}) python-requests/{_rq.__version__}"
    return config.FOOTAGE_USER_AGENT


_HOST_LOCKS: dict[str, threading.Lock] = {}
_HOST_LAST: dict[str, float] = {}
_POLITE = {"commons.wikimedia.org": 1.0, "pixabay.com": 0.7}   # seconds between API calls (Wikimedia etiquette; Pixabay allows 100/min)


def redact(x) -> str:
    """Error text without API keys (Pixabay's key is a URL parameter, and errors quote the URL)."""
    return re.sub(r"((?:api_)?key=)[^&\s]+", r"\1***", str(x))


def _get_json(url: str, params: dict | None = None, headers: dict | None = None, tries: int = 3) -> dict:
    host = url.split("/")[2]
    lock = _HOST_LOCKS.setdefault(host, threading.Lock())
    with lock:                                  # one request at a time per host
        return _get_json_locked(host, url, params, headers, tries)


def _get_json_locked(host: str, url: str, params: dict | None, headers: dict | None, tries: int) -> dict:
    for k in range(tries):
        gap = _POLITE.get(host, 0.0) - (time.time() - _HOST_LAST.get(host, 0.0))
        if gap > 0:
            time.sleep(gap)
        _HOST_LAST[host] = time.time()
        try:
            r = requests.get(url, params=params, headers={"User-Agent": user_agent(url), **(headers or {})}, timeout=40)
            if r.status_code == 429 and k + 1 < tries:
                ra = r.headers.get("retry-after", "")
                time.sleep(min(60.0, float(ra)) if ra.isdigit() else 10.0 * (k + 1))
                continue
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            if k + 1 >= tries:
                raise
            log(f"footage: {url.split('/')[2]} request failed ({redact(exc)}); retrying")
            time.sleep(2 * (k + 1))
    return {}


def _cached(provider: str, query: str, fetch) -> list[dict]:
    key = hashlib.sha1(f"{provider}|{query}".encode()).hexdigest()[:16]
    path = config.CACHE_DIR / "footage" / "search" / provider / f"{key}.json"
    if path.exists() and time.time() - path.stat().st_mtime < config.FOOTAGE_SEARCH_CACHE_DAYS * 86400:
        try:
            return json.loads(path.read_text())
        except ValueError:
            pass
    items = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items))
    return items


def _strip_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


# --------------------------------------------------------------------------------------------
class Commons:
    name = "commons"
    API = "https://commons.wikimedia.org/w/api.php"

    def available(self) -> bool:
        return True

    def search(self, query: str, n: int = 20) -> list[Candidate]:
        def fetch() -> list[dict]:
            data = _get_json(self.API, {
                "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
                "gsrsearch": f"{query} filetype:video", "gsrlimit": n, "prop": "videoinfo",
                "viprop": "url|size|mime|extmetadata|derivatives"})
            pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
            return [c.to_json() for c in (self._cand(p) for p in pages) if c]
        return [Candidate.from_json(d) for d in _cached(self.name, query, fetch)]

    @staticmethod
    def _cand(p: dict) -> Candidate | None:
        vi = (p.get("videoinfo") or [None])[0]
        if not vi:
            return None
        em = vi.get("extmetadata", {})

        def meta(k: str) -> str:
            return _strip_html(str((em.get(k) or {}).get("value", "")))

        title = re.sub(r"^File:", "", p.get("title", ""))
        title = re.sub(r"\.(webm|ogv|ogg|mpg|mpeg|mp4|mov)$", "", title, flags=re.I)
        derivs = [d for d in vi.get("derivatives", []) if "webm" in d.get("type", "") and d.get("width")]
        derivs.sort(key=lambda d: int(d.get("height") or 0))
        w, h = int(vi.get("width") or 0), int(vi.get("height") or 0)
        final = next((d for d in reversed(derivs) if int(d["height"]) <= 1080), None)
        preview = next((d for d in derivs if int(d["height"]) >= 360), final)
        file_url = final["src"] if final else vi.get("url", "")
        if final is None and int(vi.get("size") or 0) > config.FOOTAGE_MAX_MB * 1e6:
            return None
        fw, fh = (int(final["width"]), int(final["height"])) if final else (w, h)
        author = meta("Artist")
        author = re.sub(r"^(https?://\S+)$", "", author)[:60]
        return Candidate(
            provider="commons", id=str(p.get("pageid")), title=title,
            text=" ".join([title, meta("ImageDescription")[:400], meta("Categories").replace("|", " ")]),
            page_url=vi.get("descriptionurl", ""), file_url=file_url,
            preview_url=preview["src"] if preview else file_url,
            width=fw, height=fh, duration=float(vi.get("duration") or 0),
            license=meta("LicenseShortName"), license_url=meta("LicenseUrl"), author=author,
            size=int(vi.get("size") or 0) if final is None else 0)


class NASA:
    name = "nasa"
    API = "https://images-api.nasa.gov/search"

    def available(self) -> bool:
        return True

    def search(self, query: str, n: int = 20) -> list[Candidate]:
        def fetch() -> list[dict]:
            data = _get_json(self.API, {"q": query, "media_type": "video", "page_size": n})
            out = []
            for it in data.get("collection", {}).get("items", [])[:n]:
                d = (it.get("data") or [{}])[0]
                nid = d.get("nasa_id")
                if not nid:
                    continue
                out.append(Candidate(
                    provider="nasa", id=str(nid), title=str(d.get("title", ""))[:120],
                    text=" ".join([str(d.get("title", "")), str(d.get("description", ""))[:400],
                                   " ".join(d.get("keywords") or [])]),
                    page_url=f"https://images.nasa.gov/details/{requests.utils.quote(str(nid))}",
                    license="Public domain (NASA)", author="NASA",
                    extra={"collection": it.get("href", "")}).to_json())
            return out
        return [Candidate.from_json(d) for d in _cached(self.name, query, fetch)]

    @staticmethod
    def resolve(c: Candidate) -> bool:
        """Fill renditions and size from the item's collection and metadata (lazy: two requests)."""
        if c.file_url:
            return True
        try:
            files = _get_json(c.extra["collection"].replace("http://", "https://"))
            meta_url = next((u for u in files if u.endswith("metadata.json")), None)
            meta = _get_json(meta_url.replace("http://", "https://")) if meta_url else {}
        except (requests.RequestException, ValueError, KeyError):
            return False
        mp4 = {re.search(r"~(\w+)\.mp4$", u).group(1): u.replace("http://", "https://")
               for u in files if re.search(r"~\w+\.mp4$", u)}
        c.file_url = mp4.get("large") or mp4.get("orig") or ""
        c.preview_url = mp4.get("mobile") or mp4.get("small") or mp4.get("medium") or c.file_url
        try:
            c.width = int(str(meta.get("QuickTime:ImageWidth") or meta.get("Track1:ImageWidth") or 0))
            c.height = int(str(meta.get("QuickTime:ImageHeight") or meta.get("Track1:ImageHeight") or 0))
            dur = str(meta.get("QuickTime:Duration") or meta.get("Composite:Duration") or "0")
            c.duration = _seconds(dur)
        except ValueError:
            pass
        return bool(c.file_url)


def _seconds(s: str) -> float:
    s = s.strip().split(" ")[0]
    if ":" in s:
        parts = [float(x) for x in s.split(":")]
        return sum(v * 60 ** i for i, v in enumerate(reversed(parts)))
    try:
        return float(s)
    except ValueError:
        return 0.0


class Pexels:
    name = "pexels"
    API = "https://api.pexels.com/v1/videos/search"

    def available(self) -> bool:
        return bool(config.PEXELS_API_KEY)

    def search(self, query: str, n: int = 20) -> list[Candidate]:
        def fetch() -> list[dict]:
            data = _get_json(self.API, {"query": query, "per_page": n, "orientation": "landscape"},
                             headers={"Authorization": config.PEXELS_API_KEY})
            out = []
            for v in data.get("videos", []):
                files = sorted((f for f in v.get("video_files", []) if f.get("width") and "mp4" in str(f.get("file_type"))),
                               key=lambda f: int(f["width"]))
                final = next((f for f in reversed(files) if int(f["width"]) <= 1920), None)
                prev = next((f for f in files if int(f["width"]) >= 640), final)
                if not final:
                    continue
                slug = re.sub(r"-\d+/?$", "", str(v.get("url", "")).rstrip("/").split("/")[-1]).replace("-", " ")
                out.append(Candidate(
                    provider="pexels", id=str(v.get("id")), title=slug[:120], text=slug,
                    page_url=v.get("url", ""), file_url=final["link"], preview_url=prev["link"],
                    width=int(final["width"]), height=int(final["height"]), duration=float(v.get("duration") or 0),
                    license="Pexels License", license_url="https://www.pexels.com/license/",
                    author=str((v.get("user") or {}).get("name", ""))[:60]).to_json())
            return out
        return [Candidate.from_json(d) for d in _cached(self.name, query, fetch)]


class Pixabay:
    name = "pixabay"
    API = "https://pixabay.com/api/videos/"

    def available(self) -> bool:
        return bool(config.PIXABAY_API_KEY)

    def search(self, query: str, n: int = 20) -> list[Candidate]:
        def fetch() -> list[dict]:
            data = _get_json(self.API, {"key": config.PIXABAY_API_KEY, "q": query[:100], "per_page": max(3, n),
                                        "safesearch": "true"})
            out = []
            for v in data.get("hits", []):
                vids = v.get("videos") or {}
                final = next((vids[k] for k in ("large", "medium") if (vids.get(k) or {}).get("url")
                              and int(vids[k].get("width") or 0) <= 1920), None)
                prev = next((vids[k] for k in ("small", "tiny", "medium") if (vids.get(k) or {}).get("url")), final)
                if not final:
                    continue
                out.append(Candidate(
                    provider="pixabay", id=str(v.get("id")), title=str(v.get("tags", ""))[:120],
                    text=str(v.get("tags", "")), page_url=v.get("pageURL", ""), file_url=final["url"],
                    preview_url=prev["url"], width=int(final.get("width") or 0), height=int(final.get("height") or 0),
                    duration=float(v.get("duration") or 0), license="Pixabay Content License",
                    license_url="https://pixabay.com/service/license-summary/", author=str(v.get("user", ""))[:60],
                    size=int(final.get("size") or 0)).to_json())
            return out
        return [Candidate.from_json(d) for d in _cached(self.name, query, fetch)]


PROVIDERS = {"pexels": Pexels(), "pixabay": Pixabay(), "commons": Commons(), "nasa": NASA()}


def active() -> list:
    return [PROVIDERS[n] for n in config.FOOTAGE_PROVIDERS if n in PROVIDERS and PROVIDERS[n].available()]


def resolve(c: Candidate) -> bool:
    if c.provider == "nasa":
        return NASA.resolve(c)
    return bool(c.file_url)
