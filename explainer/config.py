"""Every tunable setting, read once from the environment (and an optional .env file).

Values are plain module attributes so any module can `from explainer import config` and read
`config.FPS`. `.env` in the repo root (or the file named by EXPLAINER_ENV_FILE) is loaded first
without overriding variables that are already set; `EXPLAINER_ENV_FILE=/dev/null` gives pure
defaults (tests use that).
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_env_file() -> None:
    path = Path(os.environ.get("EXPLAINER_ENV_FILE", REPO_ROOT / ".env"))
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_env_file()


def _str(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str, default: str) -> list[str]:
    return [p.strip() for p in os.environ.get(name, default).split(",") if p.strip()]


# --- locations -------------------------------------------------------------------------------
RUNS_DIR = Path(_str("EXPLAINER_RUNS_DIR", str(REPO_ROOT / "runs")))
CACHE_DIR = Path(_str("EXPLAINER_CACHE_DIR", str(Path.home() / ".cache" / "explainer")))
HISTORY_FILE = Path(_str("EXPLAINER_HISTORY_FILE", str(RUNS_DIR / "history.json")))

# --- LLM providers ---------------------------------------------------------------------------
# Order of the text-generation chain. Each entry is tried in turn when the previous one is
# unavailable or fails: claude_cli (the `claude` command, no key needed when logged in),
# anthropic (SDK; ANTHROPIC_API_KEY or `ant auth login`), gemini (GEMINI_API_KEYS), openai_compat
# (any OpenAI-style endpoint such as Groq: OPENAI_COMPAT_BASE_URL + OPENAI_COMPAT_API_KEY).
LLM_CHAIN = _list("LLM_CHAIN", "claude_cli,anthropic,gemini,openai_compat")
# Research needs a model that can search the web itself; the first available of these is used,
# else the open-sources researcher (Wikipedia, news RSS, GDELT) feeds a text-only model.
RESEARCH_CHAIN = _list("RESEARCH_CHAIN", "claude_cli,anthropic,gemini,open")

CLAUDE_CLI_BIN = _str("CLAUDE_CLI_BIN", "claude")
CLAUDE_CLI_MODEL = _str("CLAUDE_CLI_MODEL", "opus")
CLAUDE_CLI_EFFORT = _str("CLAUDE_CLI_EFFORT", "high")
CLAUDE_CLI_TIMEOUT = _int("CLAUDE_CLI_TIMEOUT", 1800)
CLAUDE_CLI_MAX_LIMIT_WAIT = _int("CLAUDE_CLI_MAX_LIMIT_WAIT", 6 * 3600)  # seconds to wait for a usage-window reset

ANTHROPIC_MODEL = _str("ANTHROPIC_MODEL", "claude-opus-5-5")
ANTHROPIC_EFFORT = _str("ANTHROPIC_EFFORT", "high")

GEMINI_API_KEYS = _list("GEMINI_API_KEYS", os.environ.get("GEMINI_API_KEY", ""))
GEMINI_MODEL = _str("GEMINI_MODEL", "gemini-2.5-pro")

OPENAI_COMPAT_BASE_URL = _str("OPENAI_COMPAT_BASE_URL", "")
OPENAI_COMPAT_API_KEY = _str("OPENAI_COMPAT_API_KEY", "")
OPENAI_COMPAT_MODEL = _str("OPENAI_COMPAT_MODEL", "")

# --- research and fact-checking --------------------------------------------------------------
RESEARCH_MIN_SOURCES = _int("RESEARCH_MIN_SOURCES", 12)
RESEARCH_MIN_FACTS = _int("RESEARCH_MIN_FACTS", 40)
# A claim with a number, date, superlative or attribution needs this many independent
# publishers (registrable domains, syndicated copies counted once) before it may be narrated.
CORROBORATION_MIN_SOURCES = _int("CORROBORATION_MIN_SOURCES", 2)
FACTCHECK_MAX_ROUNDS = _int("FACTCHECK_MAX_ROUNDS", 4)
# Relative tolerance when a narrated number is a rounding of the sourced one (e.g. 20.9 -> 21).
NUMBER_TOLERANCE = _float("NUMBER_TOLERANCE", 0.051)

# --- script ----------------------------------------------------------------------------------
TARGET_MINUTES = _float("TARGET_MINUTES", 10.0)
NARRATION_WPM = _int("NARRATION_WPM", 155)
DEFAULT_STYLE = _str("EXPLAINER_STYLE", "atlas")  # atlas | dossier | flat | paper
CHANNEL_NAME = _str("CHANNEL_NAME", "Current Event")
SIGN_OFF = _str("SIGN_OFF", "")

# --- video -----------------------------------------------------------------------------------
WIDTH = _int("VIDEO_WIDTH", 1920)
HEIGHT = _int("VIDEO_HEIGHT", 1080)
FPS = _int("VIDEO_FPS", 30)
RENDER_WORKERS = _int("RENDER_WORKERS", max(1, (os.cpu_count() or 2)))
X264_PRESET = _str("X264_PRESET", "medium")
X264_CRF = _int("X264_CRF", 18)
# The relief texture is sampled at this fraction of the frame size and upscaled; vector
# overlays and text are always drawn at full resolution.
BASEMAP_SCALE = _float("BASEMAP_SCALE", 0.5)
MAX_SHOT_SECONDS = _float("MAX_SHOT_SECONDS", 7.5)
BEAT_GAP_SECONDS = _float("BEAT_GAP_SECONDS", 0.30)
CHAPTER_CARD_SECONDS = _float("CHAPTER_CARD_SECONDS", 2.4)
FILM_GRAIN = _bool("FILM_GRAIN", True)

# --- stock footage (B-roll) --------------------------------------------------------------------
FOOTAGE_ENABLED = _bool("FOOTAGE_ENABLED", True)
# Libraries tried in order; pexels/pixabay are skipped without a (free) key. Commons and NASA
# need none. Hosts: api.pexels.com videos.pexels.com | pixabay.com cdn.pixabay.com |
# commons.wikimedia.org upload.wikimedia.org | images-api.nasa.gov images-assets.nasa.gov
FOOTAGE_PROVIDERS = _list("FOOTAGE_PROVIDERS", "pexels,pixabay,commons,nasa")
PEXELS_API_KEY = _str("PEXELS_API_KEY", "")
PIXABAY_API_KEY = _str("PIXABAY_API_KEY", "")
# Licence classes a clip may have. Add cc-by-sa only if the finished video may itself be
# released under CC BY-SA (share-alike applies to adaptations).
FOOTAGE_LICENSES = _list("FOOTAGE_LICENSES", "pd,cc0,cc-by,ogl,pexels,pixabay")
FOOTAGE_SHARE = _float("FOOTAGE_SHARE", -1.0)        # target share of the runtime (<0: the style's default)
FOOTAGE_MAX_SHARE = _float("FOOTAGE_MAX_SHARE", 0.40)
FOOTAGE_MIN_WIDTH = _int("FOOTAGE_MIN_WIDTH", 1280)
FOOTAGE_MAX_MB = _int("FOOTAGE_MAX_MB", 300)          # largest file downloaded for one clip
FOOTAGE_SCREEN = _int("FOOTAGE_SCREEN", 3)            # candidates screened (frames sampled) per request
FOOTAGE_VERIFY = _bool("FOOTAGE_VERIFY", True)        # a vision model checks the sampled frames
FOOTAGE_SEARCH_CACHE_DAYS = _int("FOOTAGE_SEARCH_CACHE_DAYS", 14)
FOOTAGE_REUSE_DAYS = _int("FOOTAGE_REUSE_DAYS", 60)   # avoid clips used by videos in this window
FOOTAGE_USER_AGENT = _str("FOOTAGE_USER_AGENT", "explainer-footage/0.1 (automated documentary pipeline)")
# Wikimedia's robot policy wants automated clients to name a contact (URL or email); it is added
# to the User-Agent of requests to Wikimedia hosts only. Without one, Commons refuses video files.
WIKIMEDIA_CONTACT = _str("WIKIMEDIA_CONTACT", "https://github.com/kkapa185/current-event")

# --- audio -----------------------------------------------------------------------------------
TTS_BACKEND = _str("TTS_BACKEND", "kokoro")  # kokoro | command
TTS_VOICE = _str("TTS_VOICE", "am_michael")
TTS_SPEED = _float("TTS_SPEED", 1.08)
# For TTS_BACKEND=command: a shell command reading text on stdin and writing a WAV to $OUT_WAV
# (for example yt_steam's narration worker). Word timings are then estimated.
TTS_COMMAND = _str("TTS_COMMAND", "")
KOKORO_REPO = _str("KOKORO_REPO", "onnx-community/Kokoro-82M-v1.0-ONNX-timestamped")
KOKORO_MODEL_FILE = _str("KOKORO_MODEL_FILE", "onnx/model.onnx")
VOICE_LUFS = _float("VOICE_LUFS", -16.0)
MUSIC_ENABLED = _bool("MUSIC_ENABLED", True)
MUSIC_DIR = _str("MUSIC_DIR", "")  # optional folder of licensed tracks; else generated
MUSIC_GAIN_DB = _float("MUSIC_GAIN_DB", -25.0)
SFX_ENABLED = _bool("SFX_ENABLED", True)
FINAL_LUFS = _float("FINAL_LUFS", -14.0)

# --- autonomy and publishing -----------------------------------------------------------------
DISCOVER_FEEDS = _list(
    "DISCOVER_FEEDS",
    "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-US&gl=US&ceid=US:en,"
    "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en,"
    "https://feeds.bbci.co.uk/news/world/rss.xml",
)
TOPIC_REPEAT_DAYS = _int("TOPIC_REPEAT_DAYS", 45)
PUBLISH_ENABLED = _bool("PUBLISH_ENABLED", False)
YOUTUBE_CLIENT_SECRETS = _str("YOUTUBE_CLIENT_SECRETS", str(REPO_ROOT / "config" / "secrets" / "client_secret.json"))
YOUTUBE_TOKEN_FILE = _str("YOUTUBE_TOKEN_FILE", str(REPO_ROOT / "config" / "secrets" / "youtube_token.json"))
YOUTUBE_PRIVACY = _str("YOUTUBE_PRIVACY", "private")
YOUTUBE_PUBLISH_DELAY_HOURS = _float("YOUTUBE_PUBLISH_DELAY_HOURS", 0.0)
YOUTUBE_CATEGORY_ID = _str("YOUTUBE_CATEGORY_ID", "27")  # Education
