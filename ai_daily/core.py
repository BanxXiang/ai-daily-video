import contextlib
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tomllib
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]


class WorkflowError(RuntimeError):
    def __init__(self, message, state="failed"):
        super().__init__(message)
        self.state = state


def load_config(root=ROOT):
    config = tomllib.loads((root / "config.toml").read_text())
    override = root / "config.local.toml"
    if override.exists():
        config.update(tomllib.loads(override.read_text()))
    for name in ("data", "runs", "assets"):
        (root / name).mkdir(mode=0o700, exist_ok=True)
    secret = root / ".secrets.env"
    if secret.exists():
        for line in secret.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                name, value = line.split("=", 1)
                os.environ.setdefault(name.strip(), value.strip())
    config["root"] = root
    return config


def local_path(config, value):
    path = Path(value).expanduser()
    return path if path.is_absolute() else config["root"] / path


def executable(config, value):
    return str(local_path(config, value)) if "/" in value else value


def model_ready(config):
    root = local_path(config, config["tts_model"])
    return all((root / name).is_file() for name in ("config.json", "model.safetensors", "speech_tokenizer/config.json", "speech_tokenizer/model.safetensors"))


def aligner_ready(config):
    root = local_path(config, config["aligner_model"])
    return all((root / name).is_file() for name in ("config.json", "model.safetensors", "processor_config.json", "tokenizer.json"))


def now(config):
    return datetime.now(ZoneInfo(config["timezone"]))


def save_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    temp.replace(path)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@contextlib.contextmanager
def lock(path, blocking=False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise WorkflowError(f"任务正在运行：{path.name}", "busy") from None
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


class Store:
    def __init__(self, root):
        self.root = root
        self.db = sqlite3.connect(root / "data/state.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, date TEXT NOT NULL, cutoff TEXT NOT NULL,
                state TEXT NOT NULL, stage TEXT, error TEXT, updated TEXT,
                submission TEXT, publish_requested INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS featured (
                run_id TEXT NOT NULL, url TEXT NOT NULL, date TEXT NOT NULL, event_key TEXT NOT NULL,
                PRIMARY KEY (run_id, url)
            );
        """)

    def get(self, run_id):
        row = self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise WorkflowError(f"任务不存在：{run_id}")
        return dict(row)

    def create(self, day, cutoff, version="v1", publish=False, kind="daily"):
        if not re.fullmatch(r"v[1-9]\d*", version):
            raise WorkflowError("版本格式应为 v1、v2 等")
        datetime.strptime(day, "%Y-%m-%d")
        if kind not in ("daily", "sample"):
            raise WorkflowError("未知任务类型")
        run_id = f"{kind}-{day}-{version}"
        self.db.execute("INSERT OR IGNORE INTO runs(id,date,cutoff,state,publish_requested) VALUES(?,?,?,'pending',?)", (run_id, day, cutoff.isoformat(), int(publish)))
        self.db.commit()
        return self.get(run_id)

    def update(self, run_id, state, stage=None, error=None):
        self.db.execute("UPDATE runs SET state=?,stage=?,error=?,updated=? WHERE id=?", (state, stage, error, datetime.now().astimezone().isoformat(), run_id))
        self.db.commit()

    def submission(self, run_id, value):
        self.db.execute("UPDATE runs SET submission=? WHERE id=?", (json.dumps(value, ensure_ascii=False), run_id))
        self.db.commit()

    def recent(self, cutoff, days):
        return {row[0].lower() for row in self.db.execute("SELECT url FROM featured WHERE date>=? AND date<=?", ((cutoff - timedelta(days=days)).date().isoformat(), cutoff.date().isoformat()))}

    def recent_events(self, cutoff, days):
        return [row[0] for row in self.db.execute("SELECT DISTINCT event_key FROM featured WHERE date>=? AND date<=?", ((cutoff - timedelta(days=days)).date().isoformat(), cutoff.date().isoformat()))]

    def mark_featured(self, run_id, stories):
        day = self.get(run_id)["date"]
        self.db.executemany("INSERT OR IGNORE INTO featured VALUES(?,?,?,?)", [(run_id, p["url"].lower(), day, p["event_key"]) for p in stories])
        self.db.commit()

    def directory(self, run_id):
        self.get(run_id)
        directory = self.root / "runs" / run_id
        directory.mkdir(mode=0o700, exist_ok=True)
        return directory
