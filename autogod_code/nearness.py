"""Was that them, or the room? (with /voice on, a TV or a roommate counted as them being here, and
presence is what lets auto mode use the desktop unasked). They talk into a headset, so their voice is much louder than
anything else the mic hears: an utterance is judged against the level they normally talks at. No voice print: a voice as
loud as their at the mic passes. Keeps one number per mic, never sound or words."""
from __future__ import annotations

import json
import logging

import numpy as np

from .config import HOME

log = logging.getLogger("autogod.nearness")

FRAME = 640          # bytes: 20 ms of s16le 16 kHz
FLOOR = -45.0        # dBFS: quieter than this is never them
FIRST = -36.0        # ...and before their level is known, this loud is needed
MARGIN = 10.0        # dB under their usual level that still counts as them
FAR = 18.0           # dB under it that is clearly somebody else: not even "stop the task" is taken from it
RISE = 3.0           # dB at most that one shout moves their usual level


def level(audio: bytes) -> float | None:
    """How loud the talking in it is, in dBFS: the 80th percentile of the 20 ms frames that are talking at all, those
    within 20 dB of the fourth loudest, so one bump of the mic doesn't count. The pauses around the words don't either:
    with them in it "stop" and "pause it" were 15 dB under a whole sentence, and taken for the TV. None for
    too little to tell."""
    n = len(audio) // FRAME * FRAME
    if n < 5 * FRAME:
        return None
    x = np.frombuffer(audio[:n], "<i2").astype(np.float32).reshape(-1, FRAME // 2) / 32768.0
    rms = np.sqrt(np.mean(np.square(x), axis=1))
    talk = rms[rms >= np.sort(rms)[-4] / 10]
    return float(20 * np.log10(max(float(np.percentile(talk, 80)), 1e-6)))


class Nearness:
    def __init__(self, mic: str = "", path=None):
        self.path, self.mic = path or HOME / "voice_level.json", mic or "default"
        try:
            self.usual: float | None = float(json.loads(self.path.read_text("utf-8"))[self.mic])
        except (OSError, ValueError, KeyError, TypeError):
            self.usual = None

    def verdict(self, db: float | None) -> str:
        """"them", "unsure" or "room"."""
        if db is None:
            return "unsure"
        if db < FLOOR or (self.usual is not None and db < self.usual - FAR):
            return "room"
        return "him" if db >= (FIRST if self.usual is None else self.usual - MARGIN) else "unsure"

    def is_him(self, db: float | None, here: bool) -> bool:
        """here: they typed, clicked or was heard in the last minutes. Then only what is clearly the room isn't them: one
        loud evening put their usual level at -15.5, and leaning back made them the television."""
        v = self.verdict(db)
        return v == "him" or here and v == "unsure" and self.usual is not None       # not before their level is known

    def hear(self, audio: bytes, here: bool = False) -> str:
        """The verdict on a finished utterance. Only their own move the usual level: a TV can't talk it down."""
        db = level(audio)
        v = self.verdict(db)
        if db is not None and self.is_him(db, here):
            v = "him"
        log.info("voice level %s, usual %s: %s", db and round(db, 1), self.usual and round(self.usual, 1), v)
        if v == "him":
            if self.usual is None:
                self.usual = db
            else:
                self.usual += min(RISE, db - self.usual) if db > self.usual else 0.2 * (db - self.usual)
            self._save()
        return v

    def _save(self) -> None:
        try:
            try:
                all_ = dict(json.loads(self.path.read_text("utf-8")))
            except (OSError, ValueError, TypeError):
                all_ = {}
            all_[self.mic] = round(self.usual, 1)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(all_), "utf-8")
        except OSError as e:
            log.warning("voice level not saved: %s", e)
