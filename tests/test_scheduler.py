from argparse import Namespace
from datetime import datetime, timedelta
from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from ai_daily.core import Store, WorkflowError, lock
from ai_daily.scheduler import next_action, watch
from ai_daily.__main__ import execute, schedule


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for name in ("data", "runs", "assets"):
            (self.root / name).mkdir()
        self.store = Store(self.root)
        self.current = datetime(2026, 12, 2, 19, tzinfo=ZoneInfo("Asia/Shanghai"))
        self.config = {"root": self.root, "timezone": "Asia/Shanghai", "daily_time": "19:00", "publish": True}

    def tearDown(self):
        self.store.db.close()
        self.temp.cleanup()

    def run_state(self, state, minutes_ago=20, publish=True):
        run = self.store.create("2026-12-02", self.current, publish=publish)
        self.store.db.execute("UPDATE runs SET state=?,updated=? WHERE id=?", (state, (self.current - timedelta(minutes=minutes_ago)).isoformat(), run["id"]))
        self.store.db.commit()
        return run["id"]

    def test_today_is_not_started_before_scheduled_time(self):
        self.assertIsNone(next_action(self.config, self.store, self.current - timedelta(minutes=1)))
        self.assertEqual(next_action(self.config, self.store, self.current), ("run", None))

    def test_existing_early_task_is_not_resumed_or_published_before_schedule(self):
        before = self.current - timedelta(hours=1)
        for state in ('pending', 'running', 'waiting_gpu', 'ready', 'failed'):
            self.run_state(state, minutes_ago=120)
            self.assertIsNone(next_action(self.config, self.store, before), state)

    def test_missed_hour_is_caught_up_later_the_same_day(self):
        self.assertEqual(next_action(self.config, self.store, self.current + timedelta(hours=3)), ("run", None))

    def test_start_time_uses_local_timezone_and_minutes(self):
        config = {**self.config, "daily_time": "18:30"}
        current = self.current.replace(hour=18, minute=29)
        self.assertIsNone(next_action(config, self.store, current))
        self.assertEqual(next_action(config, self.store, current + timedelta(minutes=1)), ("run", None))

    def test_transient_failures_resume_after_cooldown(self):
        run_id = self.run_state("tts_failed", minutes_ago=1)
        self.assertIsNone(next_action(self.config, self.store, self.current))
        self.assertEqual(next_action(self.config, self.store, self.current + timedelta(minutes=10)), ("resume", run_id))

    def test_login_verification_and_uncertain_submission_are_not_reposted(self):
        for state in ("needs_login", "needs_verification", "needs_config", "needs_ui_update", "rejected"):
            self.run_state(state)
            self.assertIsNone(next_action(self.config, self.store, self.current))
        run_id = self.run_state("submission_unknown")
        self.assertEqual(next_action(self.config, self.store, self.current), ("review", run_id))

    def test_ready_video_only_publishes_when_requested_and_enabled(self):
        run_id = self.run_state("ready", publish=False)
        self.assertIsNone(next_action(self.config, self.store, self.current))
        self.store.db.execute("UPDATE runs SET publish_requested=1 WHERE id=?", (run_id,))
        self.store.db.commit()
        self.assertIsNone(next_action({**self.config, "publish": False}, self.store, self.current))
        self.assertEqual(next_action(self.config, self.store, self.current), ("publish", run_id))

    def test_published_day_is_not_produced_again(self):
        self.run_state("published")
        self.assertIsNone(next_action(self.config, self.store, self.current + timedelta(hours=1)))

    def test_manual_version_published_today_prevents_default_duplicate(self):
        run = self.store.create("2026-12-02", self.current, version="v2", publish=True)
        self.store.submission(run["id"], {"bvid": "BVAlreadyPosted", "status": "published"})
        self.store.update(run["id"], "published")
        self.assertIsNone(next_action(self.config, self.store, self.current))

    def test_old_failed_daily_is_not_backfilled_but_review_continues(self):
        run = self.store.create("2026-12-01", self.current - timedelta(days=1), publish=True)
        before = self.current - timedelta(hours=1)
        self.store.update(run["id"], "failed")
        self.assertIsNone(next_action(self.config, self.store, before))
        self.store.db.execute("UPDATE runs SET state='reviewing',updated=NULL WHERE id=?", (run["id"],))
        self.store.db.commit()
        self.assertEqual(next_action(self.config, self.store, before), ("review", run["id"]))

    def test_tick_after_missed_hour_runs_normal_pipeline(self):
        args = Namespace(command="tick")
        with patch("ai_daily.__main__.now", return_value=self.current + timedelta(hours=1)), patch("ai_daily.__main__.produce") as produce:
            execute(self.config, self.store, args)
        self.assertTrue(produce.call_args.args[2]["publish_requested"])
        self.assertTrue(produce.call_args.args[3])

    def test_watch_keeps_heartbeat_while_one_worker_is_running(self):
        process = MagicMock()
        process.pid = 1234567
        process.poll.return_value = None
        with patch("ai_daily.scheduler.signal.signal"), patch("ai_daily.scheduler.time.sleep", side_effect=[None, KeyboardInterrupt]), patch("ai_daily.scheduler.time.monotonic", return_value=0), patch("ai_daily.scheduler.subprocess.Popen", return_value=process) as spawn, patch("ai_daily.scheduler.save_json") as save, patch("ai_daily.scheduler.os.killpg") as kill:
            with self.assertRaises(KeyboardInterrupt):
                watch(self.config, self.store)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual([call.args[1]["state"] for call in save.call_args_list], ["running", "running", "stopped"])
        kill.assert_called_once_with(process.pid, signal.SIGINT)

    def test_second_watch_cannot_start_another_worker(self):
        with lock(self.root / "data/scheduler.lock"), patch("ai_daily.scheduler.subprocess.Popen") as spawn:
            with self.assertRaises(WorkflowError):
                watch(self.config, self.store)
        spawn.assert_not_called()

    def test_install_replaces_old_tick_and_preserves_unrelated_cron(self):
        existing = "1 2 * * * /bin/true # unrelated\n0 * * * * /old/run.sh tick # ai-daily-video\n"
        with patch("ai_daily.__main__.shutil.which", return_value="/usr/bin/crontab"), patch("ai_daily.__main__.subprocess.run") as command:
            command.return_value.returncode = 0
            command.return_value.stdout = existing
            schedule(self.config, True)
        installed = command.call_args.kwargs["input"]
        self.assertIn("# unrelated", installed)
        self.assertNotIn("/old/run.sh", installed)
        self.assertIn("@reboot", installed)
        self.assertIn("*/5 * * * *", installed)
        self.assertEqual(installed.count("service.sh ensure"), 2)


if __name__ == "__main__":
    unittest.main()
