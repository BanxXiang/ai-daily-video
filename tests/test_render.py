import json
import math
from pathlib import Path
import struct
import shutil
import subprocess
import tempfile
import unittest
import wave

from ai_daily.core import load_config, executable, save_json
from ai_daily.media import render


class RenderTests(unittest.TestCase):
    def test_real_4k_render_with_music_and_continuous_audio(self):
        config = load_config()
        for key in ("ffmpeg", "ffprobe"):
            config[key] = shutil.which(executable(config, config[key])) or executable(config, config[key])
        if not Path(config["ffmpeg"]).exists():
            self.skipTest("先安装 FFmpeg 后运行成片集成测试")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config["root"] = root
            directory = root / "run"
            directory.mkdir()
            wav = directory / "fixture.wav"
            with wave.open(str(wav), "wb") as stream:
                stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                stream.writeframes(b"".join(struct.pack("<h", round(1000 * math.sin(2 * math.pi * 440 * i / 24000)) if i < 6000 else 0) for i in range(24000)))
            stories = [{"id": "fixture", "headline": "演示新闻卡片", "url": "https://example.com/fixture", "source": "测试信源", "summary": "这是一条用于验证渲染的虚构消息", "facts": ["第一项事实仅用于测试", "第二项事实仅用于测试", "第三项事实仅用于测试"], "category": "模型发布", "status": "公开预览", "published_at": "2026-11-30T19:00:00+08:00", "why_it_matters": "用于验证4K卡片和字幕"}]
            sections = [
                {"story": None, "heading": "部署集成测试", "points": ["画面和字幕"], "sentences": ["第一句测试。"]},
                {"story": "fixture", "heading": "测试", "points": ["变化"], "sentences": ["第二句测试。"]},
            ]
            manifest = [{"section": i, "file": str(wav), "duration": 0.5, "sample_rate": 24000, "text": s["sentences"][0], "start": i * 0.5, "end": (i + 1) * 0.5, "speech_start": i * 0.5 + 0.05, "speech_end": (i + 1) * 0.5 - 0.05} for i, s in enumerate(sections)]
            save_json(directory / "audio.json", manifest)
            result = render(config, {"date": "2026-11-30"}, directory, {"sections": sections}, stories)
            self.assertEqual(result["width"], 3840)
            self.assertEqual(result["height"], 2160)
            for image in [directory / "cards/0-0.png", directory / "cover.png"]:
                width, height = struct.unpack(">II", image.read_bytes()[16:24])
                self.assertEqual((width, height), (3840, 2160), "卡片与封面必须原生绘制为4K")
            self.assertLess(result["audio_video_delta"], 0.1)
            self.assertAlmostEqual(result["duration"], 1.0, delta=0.1)
            self.assertTrue((directory / "cover.png").exists())
            self.assertIn("第二句测试", (directory / "subtitles.srt").read_text())
            self.assertTrue((directory / "music.json").exists())
            decoded = subprocess.run([config["ffmpeg"], "-v", "error", "-ss", "0.6", "-i", str(directory / "video.mp4"), "-t", "0.2", "-f", "s16le", "-ac", "1", "-"], capture_output=True, check=True).stdout
            samples = struct.unpack(f"<{len(decoded)//2}h", decoded)
            self.assertGreater(sum(sample * sample for sample in samples) / len(samples), 10, "没有人声的片段也应该听得到背景音乐")


if __name__ == "__main__":
    unittest.main()
