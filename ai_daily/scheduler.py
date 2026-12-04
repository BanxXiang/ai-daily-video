from datetime import datetime, time as clock_time, timedelta
import json
import os
import signal
import subprocess
import sys
import time

from .core import lock, now, save_json

RETRY_SECONDS = 600
REVIEW_SECONDS = 300
RETRY_STATES = {"pending", "running", "waiting_gpu", "rate_limited", "failed", "tts_failed", "alignment_failed"}
REVIEW_STATES = {"submitted", "reviewing", "submitting", "submission_unknown"}


def daily_start(config, current):
    return datetime.combine(current.date(), clock_time.fromisoformat(config["daily_time"]), tzinfo=current.tzinfo)


def ready_to_retry(run, current, seconds):
    return not run["updated"] or (current - datetime.fromisoformat(run["updated"])).total_seconds() >= seconds


def next_action(config, store, current):
    run_id = f"daily-{current.date().isoformat()}-v1"
    today = store.db.execute("SELECT * FROM runs WHERE date=? AND id LIKE 'daily-%' ORDER BY id DESC", (current.date().isoformat(),)).fetchall()
    posted = next((row for row in today if row["state"] == "published" or row["state"] in REVIEW_STATES or (row["submission"] and json.loads(row["submission"]))), None)
    if posted is not None:
        if posted["state"] in REVIEW_STATES and ready_to_retry(posted, current, REVIEW_SECONDS):
            return "review", posted["id"]
    else:
        run = next((row for row in today if row["id"] == run_id), None)
        if run is None:
            if current >= daily_start(config, current):
                return "run", None
        else:
            if run["state"] == "ready" and run["publish_requested"] and config["publish"]:
                return "publish", run_id
            if run["state"] in RETRY_STATES and ready_to_retry(run, current, RETRY_SECONDS):
                return "resume", run_id
    rows = store.db.execute("SELECT * FROM runs WHERE id LIKE 'daily-%' AND date<? AND state IN ('submitted','reviewing','submitting','submission_unknown') ORDER BY date DESC", (current.date().isoformat(),)).fetchall()
    for row in rows:
        if ready_to_retry(row, current, REVIEW_SECONDS):
            return "review", row["id"]
    return None


def watch(config, store):
    directory = config["root"] / "data"
    worker = None
    last_exit = None
    next_tick = 0.0
    started = None

    def stop(signum, frame):
        raise KeyboardInterrupt

    with lock(directory / "scheduler.lock"):
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGHUP, stop)
        print(f"常驻调度已启动：{config['timezone']} 每天 {config['daily_time']} 开始制作，每分钟检查。", flush=True)
        try:
            while True:
                current = now(config)
                if worker is not None and worker.poll() is not None:
                    last_exit = worker.returncode
                    worker = None
                if worker is None and time.monotonic() >= next_tick:
                    started = current.isoformat()
                    worker = subprocess.Popen([sys.executable, "-u", "-m", "ai_daily", "tick"], cwd=config["root"], start_new_session=True)
                    next_tick = time.monotonic() + 60
                scheduled = daily_start(config, current)
                if current >= scheduled:
                    scheduled += timedelta(days=1)
                row = store.db.execute("SELECT id,date,state,stage,error,updated FROM runs WHERE id LIKE 'daily-%' ORDER BY date DESC,id DESC LIMIT 1").fetchone()
                save_json(directory / "scheduler-status.json", {
                    "heartbeat_at": current.isoformat(), "pid": os.getpid(),
                    "state": "running", "worker_pid": worker.pid if worker else None,
                    "daily_time": config["daily_time"], "timezone": config["timezone"],
                    "next_daily_start": scheduled.isoformat(), "last_tick_started": started,
                    "last_tick_exit": last_exit, "latest_run": dict(row) if row else None,
                })
                time.sleep(30)
        finally:
            if worker is not None and worker.poll() is None:
                try:
                    os.killpg(worker.pid, signal.SIGINT)
                    try:
                        worker.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        os.killpg(worker.pid, signal.SIGKILL)
                        worker.wait()
                except ProcessLookupError:
                    worker.wait()
            save_json(directory / "scheduler-status.json", {"state": "stopped", "heartbeat_at": now(config).isoformat(), "pid": os.getpid()})
            print("常驻调度已停止，已完成的阶段保留。", flush=True)
