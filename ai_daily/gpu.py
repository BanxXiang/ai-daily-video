from contextlib import contextmanager
import csv
import io
import os
import subprocess
import time

from .core import WorkflowError, local_path, lock


def devices():
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=index,uuid,name,memory.free,utilization.gpu", "--format=csv,noheader,nounits"], text=True, capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        raise WorkflowError("无法查询 NVIDIA GPU，请检查驱动或运行权限", "needs_gpu") from None
    return [{"index": int(i), "uuid": uuid.strip(), "name": name.strip(), "free_mib": int(free), "util": int(util)} for i, uuid, name, free, util in csv.reader(io.StringIO(result.stdout))]


def eligible(config, rows, minimum_mib):
    return {d["uuid"]: d for d in rows if any(n in d["name"] for n in config["gpu_names"]) and d["free_mib"] >= minimum_mib and d["util"] <= 10}


@contextmanager
def acquire(config, minimum_mib=8192):
    deadline = time.monotonic() + config["gpu_wait_seconds"]
    while True:
        candidates = eligible(config, devices(), minimum_mib)
        for _ in range(2):
            if not candidates:
                break
            time.sleep(2)
            current = eligible(config, devices(), minimum_mib)
            candidates = {uuid: current[uuid] for uuid in candidates.keys() & current.keys()}
        for device in sorted(candidates.values(), key=lambda d: d["free_mib"], reverse=True):
            manager = lock(local_path(config, config.get("gpu_lock_dir", "data")) / f"gpu-{device['uuid']}.lock")
            try:
                manager.__enter__()
            except WorkflowError:
                continue
            try:
                if device["uuid"] not in eligible(config, devices(), minimum_mib):
                    continue
                print(f"GPU {device['index']} {device['name']}，空闲 {device['free_mib']} MiB", flush=True)
                yield {**os.environ, "CUDA_VISIBLE_DEVICES": device["uuid"]}
                return
            finally:
                manager.__exit__(None, None, None)
        if time.monotonic() >= deadline:
            raise WorkflowError("没有满足条件的空闲 GPU，可稍后 resume", "waiting_gpu")
        print("等待空闲 GPU…", flush=True)
        time.sleep(min(60, max(0, deadline - time.monotonic())))
