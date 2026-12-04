"""A deterministic, original instrumental bed; no downloaded recordings."""

import math
from pathlib import Path
import wave

import numpy as np

from .core import digest, save_json

RATE = 48000
VERSION = 1


def compose(directory, duration):
    identity = {"version": VERSION, "duration": duration, "bpm": 100, "rate": RATE}
    path = Path(directory) / f"music-{digest(identity)[:16]}.wav"
    if path.exists():
        return path
    beat = 0.6
    bar_length = beat * 4
    chords = [(45, 57, 60, 64, 71), (41, 57, 60, 64, 69), (48, 55, 59, 62, 67), (43, 55, 59, 62, 69)]
    rng = np.random.default_rng(2048)
    temporary = path.with_suffix(".tmp.wav")
    with wave.open(str(temporary), "wb") as stream:
        stream.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
        for bar in range(math.ceil(duration / bar_length)):
            count = min(round(bar_length * RATE), round(duration * RATE) - bar * round(bar_length * RATE))
            audio = np.zeros((count, 2), np.float32)
            chord = chords[(bar // 2) % len(chords)]

            def note(midi, start, length, gain, pan=0.0, bass=False):
                offset = round(start * RATE)
                size = min(round(length * RATE), count - offset)
                if size <= 0:
                    return
                t = np.arange(size, dtype=np.float32) / RATE
                frequency = 440 * 2 ** ((midi - 69) / 12)
                envelope = np.minimum(t / 0.018, 1) * np.minimum((size / RATE - t) / 0.08, 1)
                envelope *= np.exp(-t * (2.4 if bass else 1.8))
                sound = np.sin(2 * np.pi * frequency * t) + 0.18 * np.sin(4 * np.pi * frequency * t)
                if not bass:
                    sound += 0.07 * np.sin(2 * np.pi * frequency * 3.003 * t)
                audio[offset:offset + size] += (sound * envelope * gain)[:, None] * np.array([1 - pan, 1 + pan], np.float32)

            for position in range(4):
                note(chord[0] + (12 if position == 3 else 0), position * beat, 0.44, 0.16, bass=True)
            for position in range(8):
                note(chord[1 + (position * 3 + bar // 4) % 4] + 12, position * beat / 2, 0.65, 0.065, pan=(-0.3 if position % 2 else 0.3))
            for midi in chord[1:4]:
                note(midi, 0, bar_length, 0.045, pan=0.12 if midi % 2 else -0.12)
            for position in (0, 2):
                offset = round(position * beat * RATE)
                size = min(round(0.18 * RATE), count - offset)
                if size > 0:
                    t = np.arange(size, dtype=np.float32) / RATE
                    kick = 0.22 * np.sin(2 * np.pi * (45 * t + 22 * (1 - np.exp(-t * 30)) / 30)) * np.exp(-t * 24)
                    audio[offset:offset + size] += kick[:, None]
            for position in (1, 3):
                offset = round(position * beat * RATE)
                size = min(round(0.085 * RATE), count - offset)
                if size > 0:
                    t = np.arange(size, dtype=np.float32) / RATE
                    noise = rng.normal(0, 1, size).astype(np.float32)
                    clap = np.convolve(noise, np.ones(5, np.float32) / 5, mode="same") * np.exp(-t * 65) * 0.09
                    audio[offset:offset + size] += clap[:, None]
            for position in range(8):
                offset = round((position + 0.5) * beat / 2 * RATE)
                size = min(1200, count - offset)
                if size > 0:
                    noise = rng.normal(0, 1, size).astype(np.float32)
                    hat = np.diff(noise, prepend=noise[0]) * np.exp(-np.arange(size) / 180) * 0.018
                    audio[offset:offset + size] += hat[:, None]
            absolute = bar * bar_length + np.arange(count) / RATE
            fade = np.minimum(absolute / 1.8, 1) * np.minimum((duration - absolute) / 3, 1)
            audio *= fade[:, None]
            stream.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    temporary.replace(path)
    save_json(Path(directory) / "music.json", {**identity, "file": str(path), "source": "original procedural composition", "recording_samples": False})
    return path
