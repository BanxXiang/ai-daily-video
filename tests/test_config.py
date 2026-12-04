from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_daily.core import executable, load_config
from ai_daily.weights import ALIGNER_REPO, REPO, download


class ConfigTests(unittest.TestCase):
    def test_machine_overrides_leave_portable_defaults_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "config.toml").write_text('publish = false\nffmpeg = "ffmpeg"\n')
            (root / "config.local.toml").write_text('publish = true\nfont = "fonts/cjk.otf"\n')
            config = load_config(root)
            self.assertTrue(config["publish"])
            self.assertIn("publish = false", (root / "config.toml").read_text())
            self.assertEqual(executable(config, config["ffmpeg"]), "ffmpeg")
            self.assertEqual(executable(config, ".tools/bin/ffmpeg"), str(root / ".tools/bin/ffmpeg"))

    def test_online_voice_downloads_only_the_alignment_model(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = {"root": root, "tts_backend": "edge", "aligner_model": "models/aligner"}
            with patch("ai_daily.weights.download_checkpoint") as checkpoint:
                download(config)
            checkpoint.assert_called_once_with(ALIGNER_REPO, root / "models/aligner")

    def test_local_voice_downloads_speech_and_alignment_weights(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = {"root": root, "tts_backend": "qwen", "tts_model": "models/speech", "aligner_model": "models/aligner"}
            with patch("ai_daily.weights.download_checkpoint") as checkpoint:
                download(config)
            self.assertEqual(checkpoint.call_args_list[0].args, (REPO, root / "models/speech"))
            self.assertEqual(checkpoint.call_args_list[1].args, (ALIGNER_REPO, root / "models/aligner"))
