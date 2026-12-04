import asyncio
import json
from pathlib import Path
import sys
import wave

import edge_tts

from .core import digest, executable, load_config, save_json
from .editorial import segments, spoken_text
from .media import run_command


def main():
    config = load_config()
    directory = Path(sys.argv[1]).resolve()
    lines = segments(json.loads((directory / "script.json").read_text()))
    identity = {key: config[key] for key in ("speaker", "voice_rate", "voice_pitch")}
    fingerprint = digest({"engine": "edge", "lines": lines, **identity})
    audio_dir = directory / "audio"
    audio_dir.mkdir(exist_ok=True)
    wav = audio_dir / f"{fingerprint}.wav"
    if not wav.exists():
        mp3 = audio_dir / f"{fingerprint}.tmp.mp3"
        text = "\n".join(spoken_text(line["text"]) for line in lines)
        speech = edge_tts.Communicate(text, config["speaker"], rate=config["voice_rate"], pitch=config["voice_pitch"])
        asyncio.run(speech.save(str(mp3)))
        temporary = wav.with_suffix(".tmp.wav")
        run_command([executable(config, config["ffmpeg"]), "-v", "error", "-y", "-i", mp3, "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", temporary])
        temporary.replace(wav)
        mp3.unlink()
    with wave.open(str(wav), "rb") as stream:
        sample_rate = stream.getframerate()
        duration = stream.getnframes() / sample_rate
    save_json(directory / "speech.json", {"file": str(wav), "fingerprint": fingerprint, "duration": duration, "sample_rate": sample_rate, "segments": lines, "engine": "edge", **identity})
    print(f"整期{config['speaker']}配音，语速{config['voice_rate']}，{duration:.2f}秒", flush=True)


if __name__ == "__main__":
    main()
