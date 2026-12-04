#!/usr/bin/env bash
set -euo pipefail
umask 077
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SESSION="ai-news-daily"
export PYTHONUNBUFFERED=1
mkdir -p "$ROOT/data"

running() {
    screen -ls "$SESSION" 2>/dev/null | grep -Eq "[0-9]+\.${SESSION}[[:space:]]"
}

start_service() {
    if running; then return; fi
    screen -U -L -Logfile "$ROOT/data/scheduler.log" -dmS "$SESSION" /usr/bin/env -i HOME="$HOME" USER="$(id -un)" PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 PYTHONUNBUFFERED=1 "$ROOT/run.sh" watch
    sleep 0.5
    screen -S "$SESSION" -X logfile flush 1
    echo "已启动 screen 会话：$SESSION"
}

case "${1:-status}" in
    start)
        rm -f "$ROOT/data/service.disabled"
        start_service
        ;;
    ensure)
        if [[ ! -f "$ROOT/data/service.disabled" ]]; then start_service; fi
        ;;
    stop)
        touch "$ROOT/data/service.disabled"
        if running; then screen -S "$SESSION" -X quit; fi
        echo "已停止调度；再次执行 service.sh start 才会恢复。"
        ;;
    status)
        if running; then echo "screen 会话运行中：$SESSION"; else echo "screen 会话未运行：$SESSION"; fi
        if [[ -f "$ROOT/data/service.disabled" ]]; then echo "自动保活已停用"; fi
        if [[ -f "$ROOT/data/scheduler-status.json" ]]; then cat "$ROOT/data/scheduler-status.json"; fi
        ;;
    logs)
        tail -n 50 "$ROOT/data/scheduler.log"
        ;;
    attach)
        exec screen -r "$SESSION"
        ;;
    *)
        echo "用法：$0 start|stop|status|logs|attach" >&2
        exit 2
        ;;
esac
