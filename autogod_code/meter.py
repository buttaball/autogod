"""Mic level meter: the chat bar's caret becomes a one-cell audio bar while voice is recording (v1.2).

level(pcm) maps one block of s16le audio to 0..1 on a dB scale (-50 dBFS room noise = 0, -10 dBFS loud = 1).
"""
from __future__ import annotations

import numpy as np

GLYPHS = " ▁▂▃▄▅▆▇█"
FLOOR_DB, CEIL_DB = -50.0, -10.0


def level(pcm: bytes) -> float:
    """0..1 loudness of a block of 16-bit mono audio."""
    if len(pcm) < 2:
        return 0.0
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(x * x)))
    if rms <= 0.0:
        return 0.0
    db = 20.0 * np.log10(rms)
    return max(0.0, min(1.0, (db - FLOOR_DB) / (CEIL_DB - FLOOR_DB)))


def glyph(v: float) -> str:
    return GLYPHS[max(0, min(8, round(v * 8)))]
