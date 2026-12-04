#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
umask 077
PYTHON="${PYTHON:-python3}"
"$PYTHON" -c 'import sys; assert sys.version_info >= (3,12), "需要 Python 3.12 或更新版本"'
for program in ffmpeg ffprobe; do
    command -v "$program" >/dev/null || { echo "缺少 $program。Ubuntu/Debian: sudo apt install ffmpeg"; exit 1; }
done
ffmpeg -hide_banner -encoders 2>/dev/null | awk '/libx264/ {found=1} END {exit !found}' || { echo 'FFmpeg 需要 libx264 编码器'; exit 1; }
ffmpeg -hide_banner -filters 2>/dev/null | awk '/ subtitles / {found=1} END {exit !found}' || { echo 'FFmpeg 需要 subtitles/libass 字幕滤镜'; exit 1; }
"$PYTHON" -m venv .venv
.venv/bin/python -m pip install --upgrade pip
TORCH_INDEX_URL="${TORCH_INDEX_URL:-https://download.pytorch.org/whl/cu130}"
.venv/bin/python -m pip install --index-url "$TORCH_INDEX_URL" torch==2.9.1 torchaudio==2.9.1
.venv/bin/python -m pip install -e .
PLAYWRIGHT_BROWSERS_PATH="$ROOT/.cache/ms-playwright" .venv/bin/python -m playwright install chromium
"$PYTHON" -m venv .aligner-venv
.aligner-venv/bin/python -m pip install --index-url "$TORCH_INDEX_URL" torch==2.9.1
.aligner-venv/bin/python -m pip install transformers==5.22.2 numpy scipy
mkdir -p assets/fonts
if [ ! -f assets/fonts/NotoSansCJKsc-Regular.otf ]; then
    curl --fail --location --retry 3 'https://raw.githubusercontent.com/notofonts/noto-cjk/main/Sans/OTF/SimplifiedChinese/NotoSansCJKsc-Regular.otf' -o assets/fonts/NotoSansCJKsc-Regular.otf.tmp
    mv assets/fonts/NotoSansCJKsc-Regular.otf.tmp assets/fonts/NotoSansCJKsc-Regular.otf
fi
if [ ! -f .secrets.env ]; then
    cp secrets.env.example .secrets.env
fi
chmod 600 .secrets.env
.venv/bin/python -m pip check
printf '%s\n' '本地配音环境就绪。填写 .secrets.env，再运行 ./run.sh download-model 下载配音和对齐模型，然后执行 ./run.sh doctor。默认不会投稿。'
