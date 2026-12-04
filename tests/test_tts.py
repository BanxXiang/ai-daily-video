import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from ai_daily.core import executable, load_config, save_json
from ai_daily.tts_worker import main


class LocalVoiceTests(unittest.TestCase):
    def test_speed_change_preserves_pitch_and_reuses_model_audio(self):
        config = load_config()
        config["ffmpeg"] = shutil.which(executable(config, config["ffmpeg"])) or executable(config, config["ffmpeg"])
        if not Path(config["ffmpeg"]).exists():
            self.skipTest("需要FFmpeg验证配音速度")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            config.update(root=directory, tts_speed=1.06)
            save_json(directory / "script.json", {"sections": [{"story": None, "sentences": ["固定音色配音测试。"]}]})
            rate = 24000
            waveform = 0.2 * np.sin(2 * np.pi * 440 * np.arange(2 * rate) / rate)
            with patch("ai_daily.tts_worker.load_config", return_value=config), patch("ai_daily.tts_worker.sys.argv", ["tts_worker", str(directory)]), patch("ai_daily.tts_worker.Qwen3TTSModel.from_pretrained") as loader:
                model = loader.return_value
                model.model.speech_tokenizer.get_decode_upsample_rate.return_value = 1920
                model.generate_custom_voice.return_value = ([waveform], rate)
                main()
                first = json.loads((directory / "speech.json").read_text())
                self.assertAlmostEqual(first["duration"], 2 / 1.06, delta=0.04)
                samples, actual_rate = sf.read(first["file"])
                self.assertEqual(actual_rate, rate)
                samples = samples[rate // 4:-rate // 4]
                peak = np.fft.rfftfreq(len(samples), 1 / rate)[np.argmax(np.abs(np.fft.rfft(samples)))]
                self.assertAlmostEqual(peak, 440, delta=3)
                config["tts_speed"] = 1.12
                main()
                faster = json.loads((directory / "speech.json").read_text())
                self.assertNotEqual(first["file"], faster["file"])
                self.assertAlmostEqual(faster["duration"], 2 / 1.12, delta=0.04)
                config["tts_speed"] = 1.0
                main()
                original = json.loads((directory / "speech.json").read_text())
                self.assertAlmostEqual(original["duration"], 2, delta=0.001)
                self.assertEqual(original["tts_speed"], 1.0)
                model.generate_custom_voice.assert_called_once()
                loader.assert_called_once()


if __name__ == "__main__":
    unittest.main()
