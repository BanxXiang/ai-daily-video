from datetime import datetime, timedelta
from email.message import Message
import io
import json
import tempfile
from pathlib import Path
import unittest
from argparse import Namespace
from contextlib import nullcontext
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from ai_daily.core import Store, WorkflowError, load_config, lock, save_json
from ai_daily.editorial import add_opening, post_metadata, script, validate_selection, validate_script
from ai_daily.gpu import acquire
from ai_daily.media import card_html, srt, timestamp, wrap_subtitle
from ai_daily.publish import find_submission, playback_quality, publish, update
from ai_daily.sources import request_json
from ai_daily.__main__ import execute, stage, synthesize


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ("data", "runs", "assets"):
            (self.root / name).mkdir()
        self.store = Store(self.root)
        self.cutoff = datetime(2026, 11, 30, 19, tzinfo=ZoneInfo("Asia/Shanghai"))

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def test_http_retry_respects_retry_after(self):
        headers = Message()
        headers["Retry-After"] = "4"
        response = io.BytesIO(b'{"ok": true}')
        with patch("ai_daily.sources.urlopen", side_effect=[HTTPError("https://example.org", 429, "busy", headers, None), response]), patch("ai_daily.sources.time.sleep") as sleep:
            self.assertEqual(request_json("https://example.org"), {"ok": True})
            sleep.assert_called_once_with(4)

    def test_auth_error_is_not_retried_or_logged_with_secrets(self):
        with patch("ai_daily.sources.urlopen", side_effect=HTTPError("https://example.org", 401, "key=secret", Message(), None)), patch("ai_daily.sources.time.sleep") as sleep:
            with self.assertRaises(WorkflowError) as caught:
                request_json("https://example.org", headers={"Authorization": "Bearer secret"})
            self.assertNotIn("secret", str(caught.exception))
            self.assertEqual(caught.exception.state, "needs_config")
            sleep.assert_not_called()

    def test_subtitle_timing_preserves_continuous_audio_without_inserted_pauses(self):
        manifest = [{"text": "第一句", "speech_start": 0.05, "speech_end": 1.01, "end": 1.1}, {"text": "第二句", "speech_start": 1.25, "speech_end": 3.15, "end": 3.3}]
        value, duration = srt(manifest)
        self.assertIn("00:00:00,050 --> 00:00:01,010", value)
        self.assertIn("00:00:01,250 --> 00:00:03,150", value)
        self.assertAlmostEqual(duration, 3.3)
        self.assertEqual(timestamp(3599.9996), "01:00:00,000")

    def test_subtitles_keep_english_words_intact(self):
        value = wrap_subtitle("其中 Reddit、HN、Polymarket 和 GitHub 无需 API Key 即可使用", width=18)
        self.assertIn("API", value)
        self.assertIn("GitHub", value)
        self.assertNotIn("A\nPI", value)

    def test_short_subtitle_tail_is_balanced_without_splitting_english_words(self):
        text = "Live已在Gemini应用上线、Translate在谷歌翻译铺开，"
        lines = wrap_subtitle(text).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual("".join(lines), text)
        self.assertTrue(all(len(line) > 5 for line in lines))
        self.assertIn("Translate", "\n".join(lines))
        self.assertTrue(all(line[0] not in "，。！？；：、）】》" for line in lines))

    def test_card_escapes_external_text(self):
        value = card_html({"channel": '<script>alert(1)</script>', "root": self.root, "font": "font.otf"}, "2026-11-30", "标题", [])
        self.assertNotIn("<script>", value)
        self.assertNotIn('<img src="https://evil.org">', value)
        self.assertIn("&lt;script&gt;", value)

    def test_task_idempotency_and_path_boundary(self):
        first = self.store.create("2026-11-30", self.cutoff)
        second = self.store.create("2026-11-30", self.cutoff + timedelta(hours=1))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["cutoff"], second["cutoff"])
        with self.assertRaises(WorkflowError):
            self.store.directory("../../etc")
        with self.assertRaises(WorkflowError):
            self.store.create("2026-11-30", self.cutoff, "../../bad")

    def test_already_submitted_never_opens_browser(self):
        run = self.store.create("2026-11-30", self.cutoff)
        self.store.submission(run["id"], {"bvid": "BVTest123", "status": "submitted"})
        with patch("ai_daily.publish.sync_playwright") as browser:
            result = publish({"root": self.root}, self.store, run["id"], self.root)
            self.assertEqual(result["bvid"], "BVTest123")
            browser.assert_not_called()

    def test_update_requires_existing_video_and_never_creates_new_submission(self):
        run = self.store.create("2026-11-30", self.cutoff)
        with patch("ai_daily.publish.sync_playwright") as browser:
            with self.assertRaisesRegex(WorkflowError, "没有已投稿的BV号"):
                update({"root": self.root}, self.store, run["id"], self.root)
        browser.assert_not_called()

    def test_review_does_not_require_old_video_to_match_new_render_format(self):
        run = self.store.create("2026-11-30", self.cutoff)
        args = Namespace(command="review", run_id=run["id"])
        with patch("ai_daily.__main__.check") as check, patch("ai_daily.__main__.publish", return_value={"bvid": "BVTest123", "status": "published"}):
            execute({"root": self.root}, self.store, args)
        check.assert_not_called()

    def test_published_card_without_status_label_uses_video_api(self):
        page = MagicMock()
        titles = page.get_by_text.return_value
        titles.count.return_value = 1
        row = titles.first.locator.return_value
        row.count.return_value = 1
        row.inner_text.return_value = "测试日报\n2026年12月01日 18:06:42\n编辑\n数据"
        links = row.locator.return_value
        links.count.return_value = 1
        links.nth.return_value.get_attribute.return_value = "https://www.bilibili.com/video/BV1931vzDE5s"
        page.request.get.return_value.json.return_value = {"code": 0, "data": {"state": 0}}
        result = find_submission(page, "测试日报")
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["bvid"], "BV1931vzDE5s")

    def test_source_resolution_is_not_evidence_of_a_4k_playback_option(self):
        request = MagicMock()
        source = {"code": 0, "data": {"cid": 123, "dimension": {"width": 3840, "height": 2160}}}
        request.get.return_value.json.side_effect = [source, {"code": 0, "data": {"accept_quality": [80, 64], "accept_description": ["1080P", "720P"]}}]
        result = playback_quality(request, "BVTest123")
        self.assertEqual(result["source_dimensions"]["height"], 2160)
        self.assertFalse(result["has_4k"])

    def test_4k_option_is_reported_even_if_current_account_only_receives_1080p(self):
        request = MagicMock()
        request.get.return_value.json.side_effect = [
            {"code": 0, "data": {"cid": 123, "dimension": {"width": 3840, "height": 2160}}},
            {"code": 0, "data": {"quality": 80, "accept_quality": [120, 80], "accept_description": ["4K", "1080P"], "dash": {"video": [{"id": 80, "width": 1920, "height": 1080, "baseUrl": "private-cdn-url"}]}}},
        ]
        result = playback_quality(request, "BVTest123")
        self.assertTrue(result["has_4k"])
        self.assertEqual(result["streams"][0]["height"], 1080)
        self.assertNotIn("private-cdn-url", json.dumps(result))

    def test_uncertain_submission_never_clicks_submit_again(self):
        run = self.store.create("2026-11-30", self.cutoff)
        directory = self.store.directory(run["id"])
        save_json(directory / "script.json", {"title": "测试日报"})
        self.store.submission(run["id"], {"status": "submitting"})
        # Even if another pipeline stage changed the display state, the durable marker protects the submission.
        self.store.update(run["id"], "ready", "render")
        with patch("ai_daily.publish.sync_playwright"), patch("ai_daily.publish.context_for"), patch("ai_daily.publish.require_login"), patch("ai_daily.publish.challenge", return_value=False), patch("ai_daily.publish.find_submission", return_value=None), patch("ai_daily.publish.save_browser_state"), patch("ai_daily.publish.fill_submission") as fill:
            with self.assertRaises(WorkflowError) as caught:
                publish({"root": self.root}, self.store, run["id"], directory)
            self.assertEqual(caught.exception.state, "submission_unknown")
            fill.assert_not_called()

    def test_resume_with_submission_record_preserves_original_artifacts(self):
        run = self.store.create("2026-11-30", self.cutoff)
        self.store.submission(run["id"], {"status": "submitting"})
        args = Namespace(command="resume", run_id=run["id"], no_publish=False)
        with patch("ai_daily.__main__.produce") as produce, patch("ai_daily.__main__.publish", return_value={"bvid": "BVTest123", "status": "submitted"}) as uploader:
            execute({"root": self.root}, self.store, args)
            produce.assert_not_called()
            uploader.assert_called_once()

    def test_explicit_retry_refreshes_cutoff_until_collection_is_completed(self):
        run = self.store.create("2026-11-30", self.cutoff)
        config = {"root": self.root, "publish": False}
        args = Namespace(command="run", date="2026-11-30", version="v1", no_publish=True)
        later = self.cutoff + timedelta(hours=2)
        with patch("ai_daily.__main__.now", return_value=later), patch("ai_daily.__main__.produce"):
            execute(config, self.store, args)
        self.assertEqual(self.store.get(run["id"])["cutoff"], later.isoformat())
        save_json(self.store.directory(run["id"]) / ".candidates.json", {"digest": "completed"})
        with patch("ai_daily.__main__.now", return_value=later + timedelta(hours=1)), patch("ai_daily.__main__.produce"):
            execute(config, self.store, args)
        self.assertEqual(self.store.get(run["id"])["cutoff"], later.isoformat())

    def test_historical_daily_uses_the_requested_days_end_and_keeps_its_title_date(self):
        config = {"root": self.root, "publish": True}
        args = Namespace(command="run", date="2026-11-29", version="v1", no_publish=False)
        with patch("ai_daily.__main__.now", return_value=self.cutoff), patch("ai_daily.__main__.produce") as produce:
            execute(config, self.store, args)
        run = self.store.get("daily-2026-11-29-v1")
        self.assertEqual(datetime.fromisoformat(run['cutoff']), self.cutoff.replace(day=29,hour=23,minute=59,second=59,microsecond=999999))
        self.assertEqual(run['date'], '2026-11-29')
        self.assertTrue(produce.call_args.args[-1])

    def test_future_daily_is_rejected_before_creating_or_collecting(self):
        config = {"root": self.root, "publish": False}
        args = Namespace(command="run", date="2026-12-01", version="v1", no_publish=True)
        with patch("ai_daily.__main__.now", return_value=self.cutoff), patch("ai_daily.__main__.produce") as produce:
            with self.assertRaisesRegex(WorkflowError, '未来日期'):
                execute(config, self.store, args)
        produce.assert_not_called()

    def test_missing_audio_is_regenerated_and_config_change_invalidates_cache(self):
        run = self.store.create("2026-11-30", self.cutoff)
        config = {"root": self.root, "timezone": "Asia/Shanghai"}
        wav = self.root / "voice.wav"
        calls = []

        def action():
            calls.append(True)
            wav.write_bytes(b"test audio")
            return [{"file": str(wav)}]

        stage(config, self.store, run, "audio", {"voice": "A"}, action)
        stage(config, self.store, run, "audio", {"voice": "A"}, action)
        self.assertEqual(len(calls), 1)
        wav.unlink()
        stage(config, self.store, run, "audio", {"voice": "A"}, action)
        stage(config, self.store, run, "audio", {"voice": "B"}, action)
        self.assertEqual(len(calls), 3)

    def test_gpu_requires_stable_eligible_card(self):
        config = {"root": self.root, "gpu_names": ["RTX 4090"], "gpu_wait_seconds": 0}
        idle = {"index": 2, "uuid": "GPU-test", "name": "NVIDIA RTX 4090", "free_mib": 24000, "util": 0}
        with patch("ai_daily.gpu.devices", return_value=[idle]), patch("ai_daily.gpu.time.sleep"):
            with acquire(config) as env:
                self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "GPU-test")
        with patch("ai_daily.gpu.devices", return_value=[{**idle, "util": 100}]), patch("ai_daily.gpu.time.sleep"):
            with self.assertRaises(WorkflowError) as caught:
                with acquire(config):
                    pass
            self.assertEqual(caught.exception.state, "waiting_gpu")

    def test_online_voice_and_cpu_alignment_do_not_acquire_gpu(self):
        config = {"root": self.root, "tts_backend": "edge", "aligner_device": "cpu", "aligner_python": "python"}
        save_json(self.root / "audio.json", [{"file": "continuous.wav"}])
        with patch("ai_daily.__main__.aligner_ready", return_value=True), patch("ai_daily.__main__.acquire") as gpu, patch("ai_daily.__main__.subprocess.run") as worker:
            worker.return_value.returncode = 0
            result = synthesize(config, self.root)
        gpu.assert_not_called()
        self.assertEqual(worker.call_count, 2)
        self.assertEqual(result[0]["file"], "continuous.wav")

    def test_local_voice_failure_never_falls_back_to_online_service(self):
        config = {"root": self.root, "tts_backend": "qwen", "aligner_device": "cpu", "aligner_python": "python"}
        with patch("ai_daily.__main__.model_ready", return_value=True), patch("ai_daily.__main__.aligner_ready", return_value=True), patch("ai_daily.__main__.acquire", return_value=nullcontext({})), patch("ai_daily.__main__.subprocess.run") as worker:
            worker.return_value.returncode = 1
            with self.assertRaises(WorkflowError) as error:
                synthesize(config, self.root)
        self.assertEqual(error.exception.state, "tts_failed")
        self.assertEqual(worker.call_count, 1)
        self.assertIn("ai_daily.tts_worker", worker.call_args.args[0])

    def test_second_process_cannot_take_same_pipeline_lock(self):
        path = self.root / "data/pipeline.lock"
        with lock(path):
            with self.assertRaises(WorkflowError):
                with lock(path):
                    pass


if __name__ == "__main__":
    unittest.main()
