from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
from http.client import HTTPException
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, build_opener

from .core import WorkflowError, local_path, lock, save_json
from .sources import request_json

REPO = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
ALIGNER_REPO = "Qwen/Qwen3-ForcedAligner-0.6B-hf"
CHUNK = 4 * 1024 * 1024


def sha256(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for data in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            hasher.update(data)
    return hasher.hexdigest()


def fetch_range(task):
    repo, info, partial, marker, start, end = task
    if marker.exists():
        return end - start + 1
    name = quote(info["Path"])
    routes = [f"https://modelscope.cn/models/{repo}/resolve/master/{name}", f"https://huggingface.co/{repo}/resolve/main/{name}", f"https://hf-mirror.com/{repo}/resolve/main/{name}"]
    preferred = (start // CHUNK) % len(routes)
    for attempt in range(6):
        try:
            url = routes[(preferred + attempt) % len(routes)]
            opener = build_opener()
            request = Request(url, headers={"Range": f"bytes={start}-{end}", "User-Agent": "ai-daily-video/0.1"})
            with opener.open(request, timeout=45) as response, partial.open("r+b", buffering=0) as output:
                expected = f"bytes {start}-{end}/{info['Size']}"
                if response.status != 206 or response.headers.get("Content-Range") != expected:
                    raise WorkflowError("模型源没有返回请求的文件分段")
                output.seek(start)
                remaining = end - start + 1
                while remaining:
                    data = response.read(min(1024 * 1024, remaining))
                    if not data:
                        raise WorkflowError("模型分段下载不完整")
                    output.write(data)
                    remaining -= len(data)
            marker.touch()
            return end - start + 1
        except (HTTPError, URLError, TimeoutError, ConnectionError, HTTPException, WorkflowError):
            if attempt == 5:
                raise WorkflowError(f"配音权重下载失败：{info['Path']} 的 {start} 分段") from None
            time.sleep(2 ** attempt)


def download_checkpoint(repo, root):
    root.mkdir(parents=True, exist_ok=True)
    metadata = request_json(f"https://modelscope.cn/api/v1/models/{repo}/repo/files?Recursive=true")
    files = [f for f in metadata["Data"]["Files"] if f.get("Type") == "blob" and f["Path"] not in ("README.md", ".gitattributes")]
    save_json(root / "download-manifest.json", files)
    for info in files:
        target = (root / info["Path"]).resolve()
        if not target.is_relative_to(root.resolve()):
            raise WorkflowError("模型文件路径超出下载目录")
        if target.is_file() and target.stat().st_size == info["Size"] and sha256(target) == info["Sha256"]:
            print("已校验：", info["Path"], flush=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        marker_dir = root / ".chunks" / info["Sha256"]
        marker_dir.mkdir(parents=True, exist_ok=True)
        with partial.open("ab") as output:
            output.truncate(info["Size"])
        if info["Size"] < CHUNK:
            opener = build_opener()
            with opener.open(f"https://modelscope.cn/models/{repo}/resolve/master/{quote(info['Path'])}", timeout=60) as response:
                partial.write_bytes(response.read())
        else:
            tasks = [(repo, info, partial, marker_dir / str(start), start, min(start + CHUNK, info["Size"]) - 1) for start in range(0, info["Size"], CHUNK)]
            completed = 0
            with ThreadPoolExecutor(max_workers=64) as pool:
                futures = [pool.submit(fetch_range, task) for task in tasks]
                for future in as_completed(futures):
                    count = future.result()
                    completed += count
                    if completed // (128 * 1024 * 1024) != (completed - count) // (128 * 1024 * 1024):
                        print(f"{info['Path']}：{completed / 1e9:.2f}/{info['Size'] / 1e9:.2f} GB", flush=True)
        if partial.stat().st_size != info["Size"] or sha256(partial) != info["Sha256"]:
            for marker in marker_dir.iterdir():
                marker.unlink()
            raise WorkflowError(f"SHA256 校验失败：{info['Path']}，下次运行将重新下载分段")
        partial.replace(target)
        print("SHA256 通过：", info["Path"], flush=True)
    print(f"模型就绪：{root}")


def download(config):
    with lock(config["root"] / "data/download.lock"):
        models = [(ALIGNER_REPO, "aligner_model")]
        if config["tts_backend"] == "qwen":
            models.insert(0, (REPO, "tts_model"))
        for repo, key in models:
            download_checkpoint(repo, local_path(config, config[key]))
