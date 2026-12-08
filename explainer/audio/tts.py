"""Narration with word timestamps.

Kokoro-82M (ONNX, timestamped export) predicts a duration for every phoneme token, so each word's
start and end come out of the same forward pass that makes the audio: no forced aligner needed.
Every visual cue in the video is anchored to these word times.

Text handling:
* the script's display words are kept (captions and cues refer to them);
* each word is rewritten into speakable form ("$4.2 billion" -> "four point two billion dollars",
  "20%" -> "twenty percent") and phonemized on its own, so token spans map back to words exactly;
* long beats are synthesized sentence by sentence (the model takes at most 510 phonemes).

Backends: kokoro (default) or command (any CLI that writes a wav; word times are then spread by
syllable count)."""

from __future__ import annotations

import re
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import soundfile as sf

from explainer import config
from explainer.run_state import log
from explainer.visuals import assets

SR = 24000
HOP_SECONDS = 600 / SR  # one predicted duration unit = one 600-sample frame


@dataclass
class Word:
    text: str
    start: float
    end: float

    def to_json(self) -> list:
        return [self.text, round(self.start, 3), round(self.end, 3)]


# --------------------------------------------------------------------------------------------
# speakable text
# --------------------------------------------------------------------------------------------
_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen " \
        "sixteen seventeen eighteen nineteen".split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_SCALE_WORDS = {"k": "thousand", "m": "million", "mn": "million", "b": "billion", "bn": "billion",
                "t": "trillion", "tn": "trillion"}
_UNITS = {"km": "kilometres", "km²": "square kilometres", "sq km": "square kilometres", "mi": "miles",
          "kg": "kilograms", "mt": "million tonnes", "bpd": "barrels per day", "mb/d": "million barrels per day",
          "gw": "gigawatts", "mw": "megawatts", "twh": "terawatt hours", "m": "metres", "ft": "feet",
          "°c": "degrees Celsius", "°f": "degrees Fahrenheit", "lng": "L N G"}
_CURRENCY = {"$": "dollars", "€": "euros", "£": "pounds", "¥": "yen", "₹": "rupees"}
_ORD = {"1": "first", "2": "second", "3": "third", "5": "fifth", "8": "eighth", "9": "ninth", "12": "twelfth"}


def int_words(n: int) -> str:
    if n < 0:
        return "minus " + int_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _ONES[n // 100] + " hundred" + (" and " + int_words(n % 100) if n % 100 else "")
    for div, word in ((10 ** 12, "trillion"), (10 ** 9, "billion"), (10 ** 6, "million"), (1000, "thousand")):
        if n >= div:
            rest = n % div
            tail = "" if not rest else (" and " if rest < 100 else " ") + int_words(rest)
            return int_words(n // div) + " " + word + tail
    return str(n)


def year_words(y: int) -> str:
    if 2000 <= y <= 2009:
        return int_words(y)
    hi, lo = divmod(y, 100)
    if lo == 0:
        return int_words(hi) + " hundred"
    return int_words(hi) + " " + ("oh-" + _ONES[lo] if lo < 10 else int_words(lo))


def number_words(raw: str) -> str:
    raw = raw.replace(",", "")
    if "." in raw:
        a, b = raw.split(".", 1)
        b = b.rstrip("0")                     # "6.40 million" is said "six point four million"
        if not b:
            return int_words(int(a or 0))
        return int_words(int(a or 0)) + " point " + " ".join(_ONES[int(c)] for c in b if c.isdigit())
    return int_words(int(raw))


_ROMAN = re.compile(r"^(?P<r>X{0,3}(?:IX|IV|V?I{0,3}))(?P<tail>[.,;:!?)']*)$")
_ROMAN_CARDINAL = {"article", "chapter", "part", "section", "annexure", "annex", "phase", "clause",
                   "schedule", "title", "war", "act", "round", "stage", "volume", "book", "class", "type"}
_ORDINALS = ["", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth",
             "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth",
             "seventeenth", "eighteenth", "nineteenth", "twentieth"]


def roman_value(s: str) -> int:
    vals = {"I": 1, "V": 5, "X": 10}
    total = 0
    for i, c in enumerate(s):
        v = vals[c]
        total += -v if i + 1 < len(s) and vals[s[i + 1]] > v else v
    return total


def _special(word: str, prev: str) -> str | None:
    """Forms the number reader does not cover: ranges, ratios, Roman numerals, numeric compounds."""
    m = re.fullmatch(r"(?P<lead>[\"'(]*)(?P<a>\d{4})[-\u2013](?P<b>\d{2}|\d{4})(?P<tail>[\"').,;:!?]*)", word)
    if m:                                           # 1999-2003, 2025-26
        b = m.group("b")
        bw = year_words(int(b)) if len(b) == 4 else int_words(int(b))
        return f"{m.group('lead')}{year_words(int(m.group('a')))} to {bw}{m.group('tail')}"
    m = re.fullmatch(r"(?P<a>\d+):(?P<b>\d+)(?P<tail>[.,;:!?)]*)", word)
    if m:                                           # 50:50, 3:1
        a, b = int(m.group("a")), int(m.group("b"))
        said = f"{int_words(a)}-{int_words(b)}" if a == b else f"{int_words(a)} to {int_words(b)}"
        return said + m.group("tail")
    m = re.fullmatch(r"(?P<lead>[\"'(]*)(?P<n>\d+)-(?P<rest>[A-Za-z][\w-]*)(?P<tail>[\"').,;:!?]*)", word)
    if m:                                           # 30-year, 10-day
        return f"{m.group('lead')}{int_words(int(m.group('n')))}-{m.group('rest')}{m.group('tail')}"
    m = _ROMAN.match(word)
    if m and len(m.group("r")) >= 1 and word[:1] in "IVX" and prev:
        pv = prev.lower().strip(".,;:!?'\"")
        n = roman_value(m.group("r"))
        if not 0 < n <= 20:
            return None
        if pv in _ROMAN_CARDINAL and (len(m.group("r")) > 1 or pv != "act"):
            return int_words(n) + m.group("tail")
        if prev[:1].isupper() and pv not in ("i",) and len(m.group("r")) > 1:
            return "the " + _ORDINALS[n] + m.group("tail")     # Charles III, Louis XIV
    return None


_TOKEN = re.compile(
    r"^(?P<lead>[\"'(\[]*)(?P<cur>[$€£¥₹])?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<suf>%|s|st|nd|rd|th|k|m|mn|b|bn|t|tn)?"
    r"(?P<tail>[\"')\].,;:!?]*)$", re.I)


def speakable_word(word: str, next_word: str = "") -> str:
    """One display word -> what the narrator should say. Leaves ordinary words untouched."""
    m = _TOKEN.match(word)
    if not m:
        w = word.replace("&", "and").replace("%", " percent")
        lw = w.lower().strip(".,;:!?")
        if lw in _UNITS:
            return _UNITS[lw] + w[len(lw):] if w.lower().startswith(lw) else _UNITS[lw]
        return w
    cur, num, suf, tail = m.group("cur"), m.group("num"), (m.group("suf") or "").lower(), m.group("tail")
    nxt = next_word.lower().strip(".,;:!?")
    plain = num.replace(",", "")
    if not cur and not suf and re.fullmatch(r"1[1-9]\d\d|20\d\d", plain):
        spoken = year_words(int(plain))
    elif suf == "s" and re.fullmatch(r"\d{4}", plain):
        y = year_words(int(plain))
        spoken = (y[:-1] + "ies") if y.endswith("y") else y + "s"
    elif suf in ("st", "nd", "rd", "th"):
        n = int(plain)
        base = int_words(n)
        last = plain[-1] if not plain.endswith(("11", "12", "13")) else plain[-2:]
        if last in _ORD:
            head = base.rsplit(" ", 1)[0] + " " if " " in base else ""
            head = base[: -len(int_words(int(last)))] if base.endswith(int_words(int(last))) else head
            spoken = head + _ORD[last]
        elif base.endswith("y"):
            spoken = base[:-1] + "ieth"
        else:
            spoken = base + "th"
    else:
        spoken = number_words(num)
        if suf in _SCALE_WORDS:
            spoken += " " + _SCALE_WORDS[suf]
        if suf == "%":
            spoken += " percent"
    if cur:
        scale_next = nxt in ("thousand", "million", "billion", "trillion")
        if not scale_next:
            spoken += " " + _CURRENCY[cur]
        else:
            spoken += " \u0000" + _CURRENCY[cur]   # placed after the next (scale) word
    return m.group("lead") + spoken + tail


def speakable(words: list[str]) -> list[str]:
    out: list[str] = []
    carry = ""
    for i, w in enumerate(words):
        sp = _special(w, words[i - 1] if i else "")
        if sp is None:
            sp = speakable_word(w, words[i + 1] if i + 1 < len(words) else "")
        if "\u0000" in sp:
            sp, carry = sp.split(" \u0000")
        elif carry:
            m = re.match(r"^(\w+)(.*)$", sp)
            sp = (m.group(1) + " " + carry + m.group(2)) if m else sp + " " + carry
            carry = ""
        out.append(sp)
    return out


# --------------------------------------------------------------------------------------------
# kokoro
# --------------------------------------------------------------------------------------------
class Kokoro:
    def __init__(self, voice: str | None = None, speed: float | None = None):
        import onnxruntime as ort
        from kokoro_onnx.tokenizer import Tokenizer
        files = assets.kokoro_files()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, min(8, config.RENDER_WORKERS))
        self.sess = ort.InferenceSession(str(files["model"]), opts, providers=["CPUExecutionProvider"])
        self.tok = Tokenizer()
        self.voice_name = voice or config.TTS_VOICE
        self.voice = self._load_voice(self.voice_name)
        self.speed = float(speed or config.TTS_SPEED)
        self.lang = "en-gb" if self.voice_name.startswith("b") else "en-us"

    @staticmethod
    def _load_voice(name: str) -> np.ndarray:
        """A voice is one or more names blended: 'am_michael' or 'am_michael:0.7,bm_george:0.3'."""
        total, acc = 0.0, None
        for part in name.split(","):
            nm, _, w = part.partition(":")
            wt = float(w or 1.0)
            v = np.fromfile(assets.kokoro_voice(nm.strip()), dtype=np.float32).reshape(-1, 1, 256)
            acc = v * wt if acc is None else acc + v * wt
            total += wt
        return acc / total

    @lru_cache(maxsize=4096)
    def phonemes(self, chunk: str) -> str:
        return self.tok.phonemize(chunk, lang=self.lang)

    def _sentence(self, words: list[str]) -> tuple[np.ndarray, list[Word]]:
        spoken = speakable(words)
        groups: list[list[int]] = []
        tokens: list[int] = []
        space = self.tok.vocab.get(" ")
        for i, sp in enumerate(spoken):
            ph = self.phonemes(sp)
            ids = self.tok.tokenize(ph, limit=None)
            start = len(tokens)
            tokens.extend(ids)
            groups.append(list(range(start, len(tokens))))
            if i < len(spoken) - 1 and space is not None:
                tokens.append(space)
        if len(tokens) > 500:
            raise ValueError("sentence too long for one pass")
        style = self.voice[min(len(tokens), len(self.voice)) - 1]
        audio, dur = self.sess.run(None, {
            "input_ids": np.array([[0, *tokens, 0]], dtype=np.int64),
            "style": style.astype(np.float32),
            "speed": np.array([self.speed], dtype=np.float32),
        })
        audio = np.asarray(audio).ravel().astype(np.float32)
        dur = np.asarray(dur).ravel().astype(np.float64)
        # durations[0] is the BOS pad; token k sits at index k + 1
        scale = (len(audio) / SR) / max(dur.sum(), 1e-6)
        edges = np.concatenate([[0.0], np.cumsum(dur)]) * scale
        out = []
        for w, g in zip(words, groups):
            if not g:  # nothing pronounceable (e.g. a dash): zero-length word at the current time
                t = out[-1].end if out else float(edges[1])
                out.append(Word(w, t, t))
                continue
            out.append(Word(w, float(edges[g[0] + 1]), float(edges[g[-1] + 2])))
        return audio, out

    def synth(self, text: str) -> tuple[np.ndarray, list[Word]]:
        words_all = text.split()
        sentences = split_sentences(words_all)
        pieces, timeline, t = [], [], 0.0
        for k, sent in enumerate(sentences):
            for chunk in _chunk_for_model(sent, self):
                audio, words = self._sentence(chunk)
                audio = trim_silence(audio)
                pieces.append(audio)
                for w in words:
                    timeline.append(Word(w.text, t + w.start, t + w.end))
                t += len(audio) / SR
            pause = sentence_pause(sent[-1]) if k < len(sentences) - 1 else 0.0
            if pause:
                pieces.append(np.zeros(int(pause * SR), np.float32))
                t += pause
        audio = np.concatenate(pieces) if pieces else np.zeros(1, np.float32)
        return audio, _monotonic(timeline, len(audio) / SR)


def split_sentences(words: list[str]) -> list[list[str]]:
    out, cur = [], []
    for w in words:
        cur.append(w)
        if re.search(r"[.!?][\"')\]]*$", w) and not re.fullmatch(r"(?:[A-Z]\.)+|Mr\.|Mrs\.|Dr\.|St\.|vs\.|U\.S\.|e\.g\.|i\.e\.", w):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def _chunk_for_model(words: list[str], k: Kokoro, limit: int = 380) -> list[list[str]]:
    """Split a long sentence at commas/semicolons so each chunk fits the model."""
    total = sum(len(k.phonemes(s)) + 1 for s in speakable(words))
    if total <= limit:
        return [words]
    chunks, cur, n = [], [], 0
    for w, s in zip(words, speakable(words)):
        cur.append(w)
        n += len(k.phonemes(s)) + 1
        if (n > limit * 0.6 and re.search(r"[,;:]$", w)) or n > limit:
            chunks.append(cur)
            cur, n = [], 0
    if cur:
        chunks.append(cur)
    return chunks


def sentence_pause(last_word: str) -> float:
    if last_word.endswith("?"):
        return 0.32
    if last_word.endswith(("!", ":")):
        return 0.26
    return 0.22


def trim_silence(audio: np.ndarray, thresh: float = 0.004, keep: float = 0.04) -> np.ndarray:
    """Trim trailing silence only (leading frames carry the first word's timing)."""
    env = np.abs(audio)
    idx = np.nonzero(env > thresh)[0]
    if not len(idx):
        return audio
    end = min(len(audio), idx[-1] + int(keep * SR))
    return audio[:end]


def _monotonic(words: list[Word], total: float) -> list[Word]:
    last = 0.0
    for w in words:
        w.start = min(max(w.start, last), total)
        w.end = min(max(w.end, w.start + 0.04), total)
        last = w.start
    return words


# --------------------------------------------------------------------------------------------
# command backend (e.g. piper, a cloud TTS wrapper): wav out, timings estimated
# --------------------------------------------------------------------------------------------
def _syllables(word: str) -> int:
    return max(1, len(re.findall(r"[aeiouy]+", word.lower())))


def command_synth(text: str) -> tuple[np.ndarray, list[Word]]:
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "out.wav"
        spoken = " ".join(speakable(text.split()))
        cmd = config.TTS_COMMAND.format(out=shlex.quote(str(out)))
        subprocess.run(cmd, shell=True, input=spoken.encode(), check=True, timeout=600)
        audio, sr = sf.read(str(out), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != SR:
        x = np.linspace(0, len(audio) - 1, int(len(audio) * SR / sr))
        audio = np.interp(x, np.arange(len(audio)), audio).astype(np.float32)
    words = text.split()
    weights = np.array([_syllables(s) + 0.6 for s in speakable(words)], float)
    total = len(audio) / SR
    edges = np.concatenate([[0], np.cumsum(weights)]) / weights.sum() * total
    return audio, [Word(w, edges[i], edges[i + 1]) for i, w in enumerate(words)]


# --------------------------------------------------------------------------------------------
_engine: Kokoro | None = None


def synthesize(text: str, out_wav: Path) -> list[Word]:
    """Write narration for `text` to out_wav (24 kHz mono) and return word timings."""
    global _engine
    text = " ".join(text.split())
    if config.TTS_BACKEND == "command" and config.TTS_COMMAND:
        audio, words = command_synth(text)
    else:
        if _engine is None:
            _engine = Kokoro()
        audio, words = _engine.synth(text)
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    if peak > 0.95:
        audio = audio * (0.95 / peak)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), audio, SR, subtype="PCM_16")
    log(f"tts: {len(words)} words, {len(audio) / SR:.1f}s -> {out_wav.name}")
    return words
