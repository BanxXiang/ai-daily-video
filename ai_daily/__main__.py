import argparse
from contextlib import nullcontext
from datetime import datetime, time as clock_time
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

from playwright.sync_api import sync_playwright

from .core import Store, WorkflowError, aligner_ready, digest, executable, load_config, local_path, lock, model_ready, now, save_json
from .editorial import EDITORIAL_VERSION, add_opening, post_metadata, script, select, verify
from .gpu import acquire, devices
from .media import STYLE_VERSION, check, render
from .publish import login, publish, update
from .scheduler import next_action, watch
from .news import collect
from .weights import download as download_model


def stage(config, store, run, name, inputs, action, outputs=()):
    directory = store.directory(run["id"])
    stamp = directory / f".{name}.json"
    artifact = directory / f"{name}.json"
    fingerprint = digest(inputs)
    if stamp.exists() and artifact.exists() and json.loads(stamp.read_text())["digest"] == fingerprint and all((directory / p).exists() for p in outputs):
        cached = json.loads(artifact.read_text())
        if name != "audio" or all(Path(segment["file"]).is_file() for segment in cached):
            return cached
    print(f"[{run['id']}] {name}", flush=True)
    store.update(run["id"], "running", name)
    value = action()
    save_json(artifact, value)
    save_json(stamp, {"digest": fingerprint, "completed_at": now(config).isoformat()})
    return value


def synthesize(config, directory):
    if config["tts_backend"] not in ("edge", "qwen"):
        raise WorkflowError("tts_backend 请选择 edge 或 qwen", "needs_config")
    if config["tts_backend"] == "qwen" and not model_ready(config):
        raise WorkflowError("缺少配音权重，请执行 download-model", "needs_model")
    if not aligner_ready(config):
        raise WorkflowError("缺少字幕对齐权重，请执行 download-model", "needs_aligner")
    needs_gpu = config["tts_backend"] == "qwen" or config["aligner_device"] != "cpu"
    manager = acquire(config, minimum_mib=8192 if config["tts_backend"] == "qwen" else 4096) if needs_gpu else nullcontext(os.environ.copy())
    with manager as env:
        with (directory / "tts.log").open("a") as log:
            worker = "ai_daily.edge_worker" if config["tts_backend"] == "edge" else "ai_daily.tts_worker"
            result = subprocess.run([sys.executable, "-m", worker, str(directory)], env=env, stdout=log, stderr=log, cwd=config["root"])
        if result.returncode:
            raise WorkflowError("配音进程失败，请查看 tts.log；未完成的音频不会进入成片", "tts_failed")
        aligner_python = local_path(config, config["aligner_python"])
        with (directory / "align.log").open("a") as log:
            result = subprocess.run([str(aligner_python), "-m", "ai_daily.align_worker", str(directory)], env=env, stdout=log, stderr=log, cwd=config["root"])
        if result.returncode:
            raise WorkflowError("字幕对齐失败，请查看 align.log；整期配音已保留", "alignment_failed")
    return json.loads((directory / "audio.json").read_text())


def produce(config, store, run, should_publish):
    directory = store.directory(run["id"])
    editorial_settings = {k: config[k] for k in ("deepseek_model", "deepseek_url", "news_count", "exclude_days", "news_window_hours", "news_fallback_hours", "source_domains", "feeds")}
    candidates = stage(config, store, run, "candidates", {"cutoff": run["cutoff"], **editorial_settings}, lambda: collect(config, store, run, directory))
    stories = stage(config, store, run, "stories", {"version": EDITORIAL_VERSION, "candidates": candidates, **editorial_settings}, lambda: select(config, directory, candidates))
    script_inputs = {"version": EDITORIAL_VERSION, "stories": stories, "channel": config["channel"], "opening_line": config["opening_line"], **editorial_settings}
    script_value = stage(config, store, run, "script", script_inputs, lambda: script(config, directory, stories))
    script_value = post_metadata(config, add_opening(config, script_value), stories, run["date"])
    save_json(directory / "script.json", script_value)
    checked = stage(config, store, run, "fact-check", {"script": script_value, "stories": stories}, lambda: verify(config, directory, stories, script_value, run["date"]))
    script_value, stories = checked["script"], checked["stories"]
    script_inputs["stories"] = stories
    save_json(directory / "script.json", script_value)
    save_json(directory / "stories.json", stories)
    save_json(directory / ".script.json", {"digest": digest(script_inputs), "completed_at": now(config).isoformat()})
    save_json(directory / ".fact-check.json", {"digest": digest({"script": script_value, "stories": stories}), "completed_at": now(config).isoformat()})
    audio_settings = {"mode": "continuous", "captions": 2, **{k: config[k] for k in ("tts_backend", "speaker", "voice_rate", "voice_pitch", "voice_instruct", "tts_model", "tts_seed", "tts_speed", "aligner_model")}}
    audio = stage(config, store, run, "audio", {"script": script_value, **audio_settings}, lambda: synthesize(config, directory))
    duration = audio[-1]["end"]
    if not 120 <= duration <= 240:
        adjustment_file = directory / "adjustment.json"
        adjustment = json.loads(adjustment_file.read_text()) if adjustment_file.exists() else {}
        if adjustment.get("input") != digest(script_inputs):
            # Write the revised script before recording the adjustment so an interruption is recoverable.
            revised = script(config, directory, stories, f"上一版配音实际{duration:.1f}秒。请将总字数调整为上一版约{180/duration:.2f}倍，目标180秒。")
            save_json(adjustment_file, {"input": digest(script_inputs), "script": revised})
        revised = post_metadata(config, add_opening(config, json.loads(adjustment_file.read_text())["script"]), stories, run["date"])
        save_json(directory / "script.json", revised)
        checked = stage(config, store, run, "fact-check", {"script": revised, "stories": stories}, lambda: verify(config, directory, stories, revised, run["date"]))
        script_value, stories = checked["script"], checked["stories"]
        script_inputs["stories"] = stories
        save_json(directory / "script.json", script_value)
        save_json(directory / "stories.json", stories)
        save_json(directory / ".fact-check.json", {"digest": digest({"script": script_value, "stories": stories}), "completed_at": now(config).isoformat()})
        # Retain the revised script as the cached result of this stage.
        save_json(directory / ".script.json", {"digest": digest(script_inputs), "completed_at": now(config).isoformat()})
        audio = stage(config, store, run, "audio", {"script": script_value, **audio_settings}, lambda: synthesize(config, directory))
    (directory / "narration.txt").write_text("\n\n".join("".join(s["sentences"]) for s in script_value["sections"]))
    save_json(directory / "post.json", {k: script_value[k] for k in ("title", "description", "tags")})
    (directory / "description.txt").write_text(script_value["description"])
    result = stage(config, store, run, "render", {"style": STYLE_VERSION, "script": script_value, "stories": stories, "audio": audio, "channel": config["channel"], "font": config["font"], "music": config["music"], "music_db": config["music_db"], "music_file": config["music_file"]}, lambda: render(config, run, directory, script_value, stories), outputs=("video.mp4", "cover.png", "subtitles.srt"))
    check(config, directory)
    store.mark_featured(run["id"], stories)
    store.update(run["id"], "ready", "render")
    print(f"成片：{directory / 'video.mp4'}，{result['duration']:.1f} 秒", flush=True)
    if not result["target_duration_met"]:
        print("提示：本期实际时长不在 2～4 分钟范围；保留自然语速。", flush=True)
    if should_publish:
        result = publish(config, store, run["id"], directory)
        store.update(run["id"], result["status"], "publish")
        print(json.dumps(result, ensure_ascii=False), flush=True)


def doctor(config):
    checks = {}
    checks["deepseek_key"] = bool(os.environ.get("DEEPSEEK_API_KEY"))
    for name in ("ffmpeg", "ffprobe"):
        checks[name] = shutil.which(executable(config, config[name])) is not None
    if checks["ffmpeg"]:
        encoder_info = subprocess.run([executable(config, config["ffmpeg"]), "-hide_banner", "-encoders"], capture_output=True, text=True, check=True).stdout
        filter_info = subprocess.run([executable(config, config["ffmpeg"]), "-hide_banner", "-filters"], capture_output=True, text=True, check=True).stdout
        checks["h264_encoder"] = config["video_encoder"] in encoder_info
        checks["ffmpeg_filters"] = all(name in filter_info for name in ("subtitles", "sidechaincompress", "loudnorm", "overlay"))
    checks["font"] = local_path(config, config["font"]).is_file()
    checks["aligner_python"] = local_path(config, config["aligner_python"]).is_file()
    checks["tts_backend"] = config["tts_backend"]
    checks["tts_model"] = config["tts_backend"] != "qwen" or model_ready(config)
    checks["aligner_model"] = aligner_ready(config)
    checks["bilibili_account"] = (config["root"] / "data/account.json").exists()
    try:
        checks["gpus"] = devices()
    except WorkflowError as exc:
        checks["gpu_error"] = str(exc)
    with sync_playwright() as playwright:
        checks["chromium"] = Path(playwright.chromium.executable_path).exists()
    for package in ("qwen-tts", "edge-tts", "torch", "transformers", "playwright"):
        try:
            checks[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            checks[package] = None
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    required = ["deepseek_key", "ffmpeg", "ffprobe", "h264_encoder", "ffmpeg_filters", "font", "tts_model", "aligner_model", "aligner_python", "chromium"]
    required.append("qwen-tts" if config["tts_backend"] == "qwen" else "edge-tts")
    if config["tts_backend"] == "qwen" or config["aligner_device"] != "cpu":
        required.append("gpus")
    return 0 if all(checks.get(k) for k in required) else 2


def schedule(config, install):
    cron = shutil.which("crontab")
    if not cron:
        raise WorkflowError("没有找到 crontab")
    root = config["root"]
    ensure = f"{shlex.quote(str(root / 'service.sh'))} ensure >> {shlex.quote(str(root / 'data/supervisor.log'))} 2>&1 # ai-daily-video"
    entries = [f"@reboot {ensure}", f"*/5 * * * * {ensure}"]
    if not install:
        print("\n".join(entries))
        return
    result = subprocess.run([cron, "-l"], text=True, capture_output=True)
    if result.returncode not in (0, 1):
        raise WorkflowError("无法读取现有 crontab")
    lines = [v for v in result.stdout.splitlines() if not v.endswith("# ai-daily-video")]
    lines.extend(entries)
    subprocess.run([cron, "-"], input="\n".join(lines) + "\n", text=True, check=True)
    print(f"已安装 screen 开机启动与每5分钟保活；项目每天 {config['daily_time']}（{config['timezone']}）开始制作。执行 service.sh start 可立即启动常驻调度。")


def sample(config, store, full=False):
    fixture = json.loads((config["root"] / "examples/sample.json").read_text())
    current = now(config)
    run = store.create(current.date().isoformat(), current, "v2" if full else "v1", kind="sample")
    directory = store.directory(run["id"])
    stories = fixture["stories"]
    value = {k: fixture[k] for k in ("title", "description", "sections")}
    if not full:
        value["sections"] = [value["sections"][0]]
    value["tags"] = config["tags"]
    value = post_metadata(config, add_opening(config, value), stories, run["date"])
    save_json(directory / "stories.json", stories)
    save_json(directory / "script.json", value)
    stage(config, store, run, "audio", {"mode": "continuous", "script": value, **{k: config[k] for k in ("tts_backend", "speaker", "voice_rate", "voice_pitch", "voice_instruct", "tts_model", "tts_seed", "tts_speed", "aligner_model")}}, lambda: synthesize(config, directory))
    result = render(config, run, directory, value, stories)
    (directory / "narration.txt").write_text("\n\n".join("".join(s["sentences"]) for s in value["sections"]))
    (directory / "description.txt").write_text(value["description"])
    save_json(directory / "post.json", {k: value[k] for k in ("title", "description", "tags")})
    store.update(run["id"], "ready", "render")
    print(f"演示样片（虚构资讯，不会投稿）：{directory / 'video.mp4'}，{result['duration']:.1f}秒")


def parser():
    p = argparse.ArgumentParser(description="AI 资讯日报")
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor")
    commands.add_parser("download-model")
    commands.add_parser("tick")
    commands.add_parser("watch")
    commands.add_parser("status")
    sample_parser = commands.add_parser("sample")
    sample_parser.add_argument("--full", action="store_true")
    login_parser = commands.add_parser("login")
    login_parser.add_argument("--debug", action="store_true")
    login_parser.add_argument("--timeout", type=int, default=600)
    run = commands.add_parser("run")
    run.add_argument("--date", help="日报日期 YYYY-MM-DD；历史日期以当天23:59:59为采集截止时间")
    run.add_argument("--version", default="v1")
    run.add_argument("--no-publish", action="store_true")
    for command in ("resume", "publish", "review", "update"):
        sub = commands.add_parser(command)
        sub.add_argument("run_id")
        if command == "resume":
            sub.add_argument("--no-publish", action="store_true")
    reconcile = commands.add_parser("reconcile")
    reconcile.add_argument("run_id")
    decision = reconcile.add_mutually_exclusive_group(required=True)
    decision.add_argument("--bvid")
    decision.add_argument("--confirmed-not-submitted", action="store_true")
    scheduler = commands.add_parser("schedule")
    scheduler.add_argument("--install", action="store_true")
    return p


def execute(config, store, args):
    if args.command == "run":
        current = now(config)
        day = args.date or current.date().isoformat()
        target = datetime.strptime(day, "%Y-%m-%d").date()
        if target > current.date():
            raise WorkflowError("不能制作未来日期的日报")
        cutoff = current if target == current.date() else datetime.combine(target, clock_time.max, current.tzinfo)
        run = store.create(day, cutoff, args.version, publish=config["publish"] and not args.no_publish)
        if not run["submission"] and not (store.directory(run["id"]) / ".candidates.json").exists():
            store.db.execute("UPDATE runs SET cutoff=? WHERE id=?", (cutoff.isoformat(), run["id"]))
            run = store.get(run["id"])
        store.db.execute("UPDATE runs SET publish_requested=? WHERE id=?", (int(config["publish"] and not args.no_publish), run["id"]))
        store.db.commit()
        if run["submission"] and any(json.loads(run["submission"]).get(k) for k in ("bvid", "aid")):
            print("该任务已经投稿，可用 review 查询审核状态")
            return
        produce(config, store, run, config["publish"] and not args.no_publish)
    elif args.command == "resume":
        run = store.get(args.run_id)
        if run["submission"] and json.loads(run["submission"]):
            if args.no_publish:
                print("该任务已有投稿记录，保留原成片；可用 review 查询稿件状态")
                return
            result = publish(config, store, run["id"], store.directory(run["id"]))
            store.update(run["id"], result["status"], "publish")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        produce(config, store, run, bool(run["publish_requested"]) and not args.no_publish)
    elif args.command in ("publish", "review", "update"):
        directory = store.directory(args.run_id)
        if args.command != "review":
            check(config, directory)
        result = update(config, store, args.run_id, directory) if args.command == "update" else publish(config, store, args.run_id, directory, status_only=args.command == "review")
        store.update(args.run_id, result["status"], "publish")
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "reconcile":
        run = store.get(args.run_id)
        previous = json.loads(run["submission"]) if run["submission"] else {}
        if previous.get("bvid") or previous.get("aid"):
            raise WorkflowError("已记录稿件标识的任务不能清除投稿记录")
        if args.bvid:
            if not re.fullmatch(r"BV[A-Za-z0-9]+", args.bvid):
                raise WorkflowError("BV号格式不正确")
            store.submission(args.run_id, {"bvid": args.bvid, "status": "submitted"})
            store.update(args.run_id, "submitted", "publish")
        else:
            store.submission(args.run_id, {})
            store.update(args.run_id, "ready", "render")
    elif args.command == "tick":
        current = now(config)
        action = next_action(config, store, current)
        if action:
            args.command, args.run_id = action
            if args.command == "run":
                args.date, args.version, args.no_publish = None, "v1", False
            elif args.command == "resume":
                args.no_publish = not config["publish"]
            print(f"[{current.isoformat()}] 调度：{args.command} {args.run_id or current.date().isoformat()}", flush=True)
            execute(config, store, args)
        else:
            print(f"[{current.isoformat()}] 调度正常，暂无待执行任务；每日开始时间 {config['daily_time']}（{config['timezone']}）。", flush=True)


def main():
    os.umask(0o077)
    config = load_config()
    args = parser().parse_args()
    store = Store(config["root"])
    try:
        if args.command == "doctor":
            return doctor(config)
        if args.command == "login":
            login(config, args.timeout, args.debug)
        elif args.command == "download-model":
            download_model(config)
        elif args.command == "schedule":
            schedule(config, args.install)
        elif args.command == "watch":
            watch(config, store)
        elif args.command == "status":
            rows = store.db.execute("SELECT id,state,stage,error,submission,updated FROM runs ORDER BY id DESC LIMIT 10").fetchall()
            print(json.dumps([dict(row) for row in rows], ensure_ascii=False, indent=2))
        elif args.command == "sample":
            args.run_id = f"sample-{now(config).date().isoformat()}-{'v2' if args.full else 'v1'}"
            with lock(config["root"] / "data/pipeline.lock"):
                sample(config, store, args.full)
        else:
            with lock(config["root"] / "data/pipeline.lock"):
                execute(config, store, args)
    except WorkflowError as exc:
        run_id = getattr(args, "run_id", None)
        if not run_id and args.command == "run":
            run_id = f"daily-{args.date or now(config).date().isoformat()}-{args.version}"
        if run_id:
            try:
                previous = store.get(run_id)
                store.update(run_id, exc.state, previous["stage"], str(exc))
            except WorkflowError:
                pass
        print(f"{exc.state}: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已取消当前操作，已保存的进度保留。", file=sys.stderr)
        return 130
    finally:
        store.db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
