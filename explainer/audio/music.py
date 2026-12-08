"""Background score and sound design, generated (no licensing questions, no downloads).

The reference channels sit narration over unobtrusive ambient electronica: sustained minor-key
pads, a soft sub pulse, a sparse plucked arpeggio, swells into chapter changes. This module writes
that from the video's timeline:

* key and progression are chosen from a seed (the topic) so every video sounds different;
* sections follow chapters: a sparse intro under the cold open, fuller body sections, a lift on
  each chapter card, and a resolving outro;
* everything goes through a long, dark convolution reverb and gentle stereo detune.

If MUSIC_DIR holds licensed tracks, one of them is used instead (looped/crossfaded).

SFX are the small cues these channels use under motion: a whoosh for camera flights and
transitions, a soft pop for pins, a low hit on chapter cards, ticks under counting numbers."""

from __future__ import annotations

import hashlib
import random
from pathlib import Path

import numpy as np
import soundfile as sf

from explainer import config

SR = 48000

# minor-key progressions in scale degrees (semitones from the tonic) for chord roots, with quality
PROGRESSIONS = [
    [(0, "m"), (8, "M"), (3, "M"), (10, "M")],       # i  VI  III VII
    [(0, "m"), (5, "m"), (8, "M"), (7, "m")],        # i  iv  VI  v
    [(0, "m"), (8, "M"), (5, "m"), (10, "M")],       # i  VI  iv  VII
    [(0, "m"), (3, "M"), (10, "M"), (8, "M")],       # i  III VII VI
    [(0, "m9"), (8, "M7"), (3, "M7"), (7, "m7")],
]
QUALITIES = {"m": [0, 3, 7, 12], "M": [0, 4, 7, 12], "m9": [0, 3, 7, 14], "M7": [0, 4, 11, 16], "m7": [0, 3, 10, 15]}


def _hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def _saw(freq: float, n: int, phase: float = 0.0, harmonics: int = 14) -> np.ndarray:
    t = np.arange(n) / SR
    out = np.zeros(n, np.float32)
    for k in range(1, harmonics + 1):
        if freq * k > SR / 2.4:
            break
        out += (np.sin(2 * np.pi * freq * k * t + phase * k) / k).astype(np.float32)
    return out


def _lowpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    """One-pole lowpass, applied twice (12 dB/oct), vectorised via an IIR on the FFT."""
    a = np.exp(-2 * np.pi * cutoff / SR)
    n = len(x)
    f = np.fft.rfftfreq(n * 2, 1 / SR)
    h = (1 - a) / (1 - a * np.exp(-2j * np.pi * f / SR))
    X = np.fft.rfft(x, n * 2)
    return np.fft.irfft(X * h * h, n * 2)[:n].astype(np.float32)


def _env(n: int, attack: float, release: float) -> np.ndarray:
    e = np.ones(n, np.float32)
    a, r = int(attack * SR), int(release * SR)
    if a:
        e[:a] = np.linspace(0, 1, a) ** 2
    if r:
        e[-r:] *= np.linspace(1, 0, r) ** 2
    return e


def _reverb_ir(seconds: float = 3.2, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    ir = rng.normal(0, 1, (2, n)).astype(np.float32) * np.exp(-t / (seconds / 6.5))
    ir = np.stack([_lowpass(ch, 3500) for ch in ir])
    ir[:, : int(0.012 * SR)] *= np.linspace(0, 1, int(0.012 * SR))
    return ir / np.sqrt((ir ** 2).sum(axis=1, keepdims=True))


def _convolve(x: np.ndarray, ir: np.ndarray) -> np.ndarray:
    n = len(x) + len(ir) - 1
    size = 1 << (n - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)[: len(x)].astype(np.float32)


def generate(duration: float, sections: list[dict], seed_text: str, out: Path) -> Path:
    """sections: [{start, end, energy 0..1, kind: intro|body|lift|outro}] covering the video."""
    rng = random.Random(int(hashlib.sha1(seed_text.encode()).hexdigest()[:8], 16))
    tonic = 45 + rng.choice([0, 2, 3, 5, 7, -2])   # around A2
    prog = rng.choice(PROGRESSIONS)
    bpm = rng.choice([72, 76, 80, 84, 90])
    beat = 60.0 / bpm
    chord_len = beat * 8                               # two bars per chord
    n_total = int((duration + 4.0) * SR)
    L = np.zeros(n_total, np.float32)
    R = np.zeros(n_total, np.float32)

    def energy_at(t: float) -> float:
        for s in sections:
            if s["start"] <= t < s["end"]:
                return float(s.get("energy", 0.6))
        return 0.4

    # pads
    n_chords = int(np.ceil((duration + 4.0) / chord_len))
    xfade = 1.2
    for c in range(n_chords):
        root, q = prog[c % len(prog)]
        t0 = c * chord_len
        n = int((chord_len + xfade) * SR)
        s0 = int(t0 * SR)
        n = min(n, n_total - s0)
        if n <= 0:
            break
        e = energy_at(t0 + chord_len / 2)
        pad_l = np.zeros(n, np.float32)
        pad_r = np.zeros(n, np.float32)
        for iv in QUALITIES[q]:
            f = _hz(tonic + 12 + root + iv)
            pad_l += _saw(f * 0.998, n, rng.random() * 6)
            pad_r += _saw(f * 1.002, n, rng.random() * 6)
        cutoff = 500 + 1400 * e
        env = _env(n, xfade, xfade)
        L[s0:s0 + n] += _lowpass(pad_l, cutoff) * env * 0.05
        R[s0:s0 + n] += _lowpass(pad_r, cutoff) * env * 0.05
        # sub bass, soft pulse on each beat when energy is up
        t = np.arange(n) / SR
        sub = np.sin(2 * np.pi * _hz(tonic - 12 + root) * t).astype(np.float32)
        pulse = 0.55 + 0.45 * np.exp(-((t % beat) / (beat * 0.35)))
        amp = 0.09 * (0.4 + 0.6 * e)
        L[s0:s0 + n] += sub * pulse * env * amp
        R[s0:s0 + n] += sub * pulse * env * amp
        # plucked arpeggio (eighth notes) only in fuller sections
        if e >= 0.55:
            tones = [tonic + 24 + root + iv for iv in QUALITIES[q][:3]] + [tonic + 36 + root]
            pattern = rng.choice([[0, 1, 2, 3, 2, 1, 0, 2], [0, 2, 1, 3, 0, 2, 1, 3], [0, 1, 2, 1, 3, 2, 1, 2]])
            step = beat / 2
            for k in range(int(chord_len / step)):
                if rng.random() < 0.18:
                    continue
                ns = int(0.9 * SR)
                st = s0 + int(k * step * SR)
                if st + ns > n_total:
                    break
                f = _hz(tones[pattern[k % len(pattern)]])
                tt = np.arange(ns) / SR
                note = (np.sin(2 * np.pi * f * tt) + 0.25 * np.sin(4 * np.pi * f * tt)) * np.exp(-tt * 5.5)
                pan = 0.5 + 0.35 * np.sin(k * 0.7)
                vel = 0.028 * (0.7 + 0.3 * rng.random()) * e
                L[st:st + ns] += (note * vel * (1 - pan)).astype(np.float32)
                R[st:st + ns] += (note * vel * pan).astype(np.float32)
    # lifts: reverse-swell noise into each chapter card
    noise_rng = np.random.default_rng(3)
    for s in sections:
        if s.get("kind") != "lift":
            continue
        ns = int(2.0 * SR)
        en = int(s["start"] * SR)
        st = max(0, en - ns)
        nz = noise_rng.normal(0, 1, en - st).astype(np.float32)
        nz = _lowpass(nz, 2500) * (np.linspace(0, 1, en - st) ** 3) * 0.05
        L[st:en] += nz
        R[st:en] += nz
    # air
    coarse = noise_rng.normal(0, 1, n_total // 40 + 2).astype(np.float32)   # ~1.2 kHz-rate noise,
    air = np.interp(np.arange(n_total) / 40, np.arange(len(coarse)), coarse).astype(np.float32) * 0.006
    L += air
    R += air[::-1]
    # reverb
    ir = _reverb_ir(seed=rng.randint(0, 999))
    wetL, wetR = _convolve(L, ir[0]), _convolve(R, ir[1])
    L = L * 0.55 + wetL * 0.75
    R = R * 0.55 + wetR * 0.75
    # fade in/out over the video
    n = int(duration * SR)
    mix = np.stack([L[:n], R[:n]], axis=1)
    fade_in, fade_out = int(1.5 * SR), int(4.0 * SR)
    mix[:fade_in] *= np.linspace(0, 1, fade_in)[:, None]
    mix[-fade_out:] *= np.linspace(1, 0, fade_out)[:, None] ** 1.5
    mix /= max(np.abs(mix).max(), 1e-6) / 0.8
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), mix, SR, subtype="PCM_16")
    return out


def licensed_track(duration: float, seed_text: str, out: Path) -> Path | None:
    """Use a track from MUSIC_DIR if one is configured; looped with crossfades to length."""
    d = Path(config.MUSIC_DIR) if config.MUSIC_DIR else None
    if not d or not d.is_dir():
        return None
    files = sorted(p for p in d.iterdir() if p.suffix.lower() in (".wav", ".flac", ".ogg", ".mp3"))
    if not files:
        return None
    pick = files[int(hashlib.sha1(seed_text.encode()).hexdigest(), 16) % len(files)]
    import subprocess
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(pick), "-t",
                    f"{duration:.2f}", "-ar", str(SR), "-ac", "2", "-af", f"afade=t=out:st={max(0, duration - 4):.2f}:d=4",
                    str(out)], check=True)
    return out


# --------------------------------------------------------------------------------------------
# sound effects
# --------------------------------------------------------------------------------------------
def _noise(n: int, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).normal(0, 1, n).astype(np.float32)


def whoosh(seconds: float = 0.9, seed: int = 0) -> np.ndarray:
    n = int(seconds * SR)
    t = np.linspace(0, 1, n)
    env = np.sin(np.pi * t) ** 2.2
    x = _noise(n, seed)
    # sweep a band from low to high by blending two lowpassed copies
    lo, hi = _lowpass(x, 400), _lowpass(x, 3200) - _lowpass(x, 700)
    out = (lo * (1 - t) + hi * t) * env
    return out / max(np.abs(out).max(), 1e-6) * 0.5


def pop(seed: int = 0) -> np.ndarray:
    n = int(0.12 * SR)
    t = np.arange(n) / SR
    f = 900 * np.exp(-t * 18) + 380
    ph = 2 * np.pi * np.cumsum(f) / SR
    return (np.sin(ph) * np.exp(-t * 38) * 0.45).astype(np.float32)


def tick(seed: int = 0) -> np.ndarray:
    n = int(0.03 * SR)
    t = np.arange(n) / SR
    return (np.sin(2 * np.pi * 2400 * t) * np.exp(-t * 220) * 0.25).astype(np.float32)


def hit(seed: int = 0) -> np.ndarray:
    n = int(1.6 * SR)
    t = np.arange(n) / SR
    f = 120 * np.exp(-t * 6) + 42
    body = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 3.2)
    nz = _lowpass(_noise(n, seed), 1800) * np.exp(-t * 14) * 0.6
    out = body + nz
    return (out / max(np.abs(out).max(), 1e-6) * 0.6).astype(np.float32)


SFX = {"whoosh": whoosh, "pop": pop, "tick": tick, "hit": hit}


def sfx_track(duration: float, events: list[dict], out: Path) -> Path:
    """events: [{t, kind, gain_db}] -> stereo wav."""
    n = int(duration * SR) + SR
    L = np.zeros(n, np.float32)
    R = np.zeros(n, np.float32)
    cache: dict = {}
    for i, ev in enumerate(events):
        kind = ev.get("kind")
        if kind not in SFX:
            continue
        key = (kind, i % 4)
        if key not in cache:
            cache[key] = SFX[kind](seed=i % 4)
        snd = cache[key] * (10 ** (float(ev.get("gain_db", 0)) / 20))
        st = int(max(0.0, float(ev["t"])) * SR)
        en = min(n, st + len(snd))
        pan = float(ev.get("pan", 0.5))
        L[st:en] += snd[: en - st] * (1 - pan) * 1.4
        R[st:en] += snd[: en - st] * pan * 1.4
    mix = np.stack([L[: int(duration * SR)], R[: int(duration * SR)]], axis=1)
    sf.write(str(out), np.clip(mix, -1, 1), SR, subtype="PCM_16")
    return out
