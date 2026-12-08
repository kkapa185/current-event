"""Final soundtrack: narration placed on the timeline, music ducked under the voice, SFX, then
EBU R128 loudness normalisation (two-pass ffmpeg loudnorm) to the YouTube reference level."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

from explainer import config
from explainer.run_state import log

SR = 48000


def _load(path: Path, channels: int = 2) -> np.ndarray:
    a, sr = sf.read(str(path), dtype="float32", always_2d=True)
    if sr != SR:
        n = int(len(a) * SR / sr)
        x = np.linspace(0, len(a) - 1, n)
        a = np.stack([np.interp(x, np.arange(len(a)), a[:, c]) for c in range(a.shape[1])], axis=1).astype(np.float32)
    if a.shape[1] == 1 and channels == 2:
        a = np.repeat(a, 2, axis=1)
    return a


def _db(x: float) -> float:
    return 10 ** (x / 20)


def _rms_env(mono: np.ndarray, win: float = 0.05) -> np.ndarray:
    n = int(win * SR)
    pad = (-len(mono)) % n
    blocks = np.pad(mono, (0, pad)).reshape(-1, n)
    return np.sqrt((blocks ** 2).mean(axis=1) + 1e-12)


def loudness(path: Path) -> dict:
    """Measured integrated loudness / true peak / LRA via ffmpeg loudnorm (first pass)."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                        "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True)
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr, re.S)
    return json.loads(m.group(0)) if m else {}


def normalize(src: Path, dst: Path, target: float, tp: float = -1.5) -> dict:
    m = loudness(src)
    if not m:
        raise RuntimeError("loudness measurement failed")
    af = (f"loudnorm=I={target}:TP={tp}:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
          f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:"
          "linear=true:print_format=summary")
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-af", af,
                    "-ar", str(SR), "-ac", "2", str(dst)], check=True)
    return m


def build(duration: float, voice_clips: list[tuple[float, Path]], music: Path | None, sfx: Path | None,
          out: Path, work: Path) -> dict:
    """voice_clips: (start_seconds, wav) placed on the timeline."""
    n = int(duration * SR)
    voice = np.zeros((n, 2), np.float32)
    for start, wav in voice_clips:
        a = _load(wav)
        st = int(start * SR)
        en = min(n, st + len(a))
        if en > st:
            voice[st:en] += a[: en - st]
    vpath = work / "voice_raw.wav"
    sf.write(str(vpath), voice, SR, subtype="FLOAT")
    vnorm = work / "voice_norm.wav"
    normalize(vpath, vnorm, config.VOICE_LUFS)
    voice = _load(vnorm)[:n]
    if len(voice) < n:
        voice = np.pad(voice, ((0, n - len(voice)), (0, 0)))
    mix = voice.copy()
    if music is not None and music.exists():
        m = _load(music)[:n]
        m = np.pad(m, ((0, max(0, n - len(m))), (0, 0)))
        # sidechain ducking: music sits lower while the narrator speaks
        env = _rms_env(voice.mean(axis=1))
        speaking = (env > _db(-42)).astype(np.float32)
        # attack fast, release slow (one-pole in both directions on the 50 ms grid)
        sm = np.zeros_like(speaking)
        acc = 0.0
        for i, v in enumerate(speaking):
            acc = acc + (v - acc) * (0.6 if v > acc else 0.08)
            sm[i] = acc
        gain_db = config.MUSIC_GAIN_DB + (1 - sm) * 7.0     # +7 dB in the gaps (chapter cards, pauses)
        g = np.repeat(10 ** (gain_db / 20), int(0.05 * SR))[:n]
        g = np.pad(g, (0, max(0, n - len(g))), mode="edge")
        # the music file is peak-normalised; bring it to ~-14 LUFS-ish before applying gain
        mix += m * g[:, None] * 2.2
    if sfx is not None and sfx.exists():
        s = _load(sfx)[:n]
        s = np.pad(s, ((0, max(0, n - len(s))), (0, 0)))
        mix += s * _db(-9)
    pre = work / "mix_pre.wav"
    sf.write(str(pre), mix, SR, subtype="FLOAT")
    m = normalize(pre, out, config.FINAL_LUFS)
    final = loudness(out)
    log(f"mix: voice {config.VOICE_LUFS} LUFS, final {final.get('input_i')} LUFS, TP {final.get('input_tp')}")
    return {"premix": m, "final": final}
