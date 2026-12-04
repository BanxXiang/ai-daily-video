import json
import os
from pathlib import Path
import sys

import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel

from .core import WorkflowError, digest, executable, load_config, local_path, save_json
from .editorial import segments, spoken_text
from .media import run_command


def main():
    config = load_config()
    directory = Path(sys.argv[1]).resolve()
    script_value = json.loads((directory / "script.json").read_text())
    lines = segments(script_value)
    options = {"temperature": 0.9, "top_p": 1.0, "top_k": 50, "subtalker_temperature": 0.9, "subtalker_top_p": 1.0, "subtalker_top_k": 50, "repetition_penalty": 1.05, "max_new_tokens": 3600}
    identity = {key: config[key] for key in ("speaker", "voice_instruct", "tts_model", "tts_seed")}
    fingerprint = digest({"engine": "qwen", "mode": "continuous", "attempts": 2, "lines": lines, **identity, **options})
    audio_dir = directory / "audio"
    audio_dir.mkdir(exist_ok=True)
    wav = audio_dir / f"{fingerprint}.wav"
    os.environ["HF_HUB_OFFLINE"] = "1"
    if not wav.exists():
        model = Qwen3TTSModel.from_pretrained(str(local_path(config, config["tts_model"])), device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa", local_files_only=True)
        print(f"整期连续配音：{len(lines)} 句，固定音色 {config['speaker']}", flush=True)
        samples_per_code = model.model.speech_tokenizer.get_decode_upsample_rate()
        for attempt in range(2):
            torch.manual_seed(config["tts_seed"] + attempt)
            text = "\n\n".join("".join(spoken_text(sentence) for sentence in section["sentences"]) for section in script_value["sections"])
            waveforms, sample_rate = model.generate_custom_voice(text=text, language="Chinese", speaker=config["speaker"], instruct=config["voice_instruct"], non_streaming_mode=True, **options)
            if len(waveforms[0]) < (options["max_new_tokens"] - 2) * samples_per_code:
                print(f"配音自然结束，seed={config['tts_seed'] + attempt}", flush=True)
                break
            print("模型达到生成上限，丢弃异常音频并整期重试。", flush=True)
        else:
            raise WorkflowError("配音达到生成上限，未自然结束；请缩短稿件或语气指令后重试", "tts_failed")
        temporary = wav.with_suffix(".tmp.wav")
        sf.write(temporary, waveforms[0], sample_rate)
        temporary.replace(wav)
    if config["tts_speed"] != 1:
        original = wav
        fingerprint = digest({"source": fingerprint, "tts_speed": config["tts_speed"]})
        wav = audio_dir / f"{fingerprint}.wav"
        if not wav.exists():
            temporary = wav.with_suffix(".tmp.wav")
            run_command([executable(config, config["ffmpeg"]), "-v", "error", "-y", "-i", original, "-af", f"atempo={config['tts_speed']}", "-c:a", "pcm_s16le", temporary])
            temporary.replace(wav)
    info = sf.info(wav)
    if info.duration <= 0:
        raise RuntimeError("整期配音为空")
    save_json(directory / "speech.json", {"file": str(wav), "fingerprint": fingerprint, "duration": info.duration, "sample_rate": info.samplerate, "segments": lines, "engine": "qwen", "tts_speed": config["tts_speed"], **identity})
    print(f"本地{config['speaker']}配音，速度{config['tts_speed']}倍，{info.duration:.2f}秒", flush=True)


if __name__ == "__main__":
    main()
