import unittest

from ai_daily.align_worker import caption_manifest, sentence_manifest
from ai_daily.media import wrap_subtitle
from ai_daily.core import WorkflowError


class AlignmentTests(unittest.TestCase):
    def test_sentence_boundaries_share_one_unmodified_audio_source(self):
        speech = {"file": "one-voice.wav", "duration": 4.0, "sample_rate": 24000, "segments": [{"section": 0, "text": "你好。"}, {"section": 1, "text": "再见。"}]}
        words = [{"start_time": 0.1, "end_time": 0.8}, {"start_time": 0.8, "end_time": 1.5}, {"start_time": 2.0, "end_time": 2.6}, {"start_time": 2.6, "end_time": 3.5}]
        value = sentence_manifest(speech, words, [2, 2])
        self.assertEqual({item["file"] for item in value}, {"one-voice.wav"})
        self.assertEqual(value[0]["start"], 0)
        self.assertEqual(value[0]["end"], value[1]["start"])
        self.assertEqual(value[-1]["end"], 4.0)
        self.assertEqual(value[1]["speech_start"], 2.0)

    def test_missing_alignment_does_not_fabricate_subtitle_timestamps(self):
        with self.assertRaises(WorkflowError):
            sentence_manifest({"duration": 3}, [], [2])

    def test_long_narration_uses_short_word_aligned_captions(self):
        text = "先读取Git diff并筛选变更文件，再让Agent按照规则检查具体的问题，最后输出带有行号的结果，方便团队逐项复核。"
        tokens = [*"先读取", "Git", "diff", *"并筛选变更文件再让", "Agent", *"按照规则检查具体的问题最后输出带有行号的结果方便团队逐项复核"]
        words = [{"text": word, "start_time": i * 0.2, "end_time": (i + 1) * 0.2} for i, word in enumerate(tokens)]
        speech = {"segments": [{"text": text}], "duration": len(tokens) * 0.2}
        captions = caption_manifest(speech, words, [len(tokens)])
        self.assertGreater(len(captions), 1)
        self.assertEqual("".join(c["text"] for c in captions), text)
        self.assertTrue(all(len(wrap_subtitle(c["text"]).splitlines()) <= 2 for c in captions))
        self.assertEqual(captions[0]["speech_start"], 0)
        self.assertEqual(captions[-1]["speech_end"], speech["duration"])


if __name__ == "__main__":
    unittest.main()
