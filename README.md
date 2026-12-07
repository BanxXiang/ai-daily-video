# AI 日报 · AI 新闻视频工作流

每天从 **AI 官方公告与研究者原文**发现模型、产品、开发生态、研究和行业动态，自动制作带有来源链接的新闻视频，并上传 B站。这里的内容是 **AI 资讯，不是 GitHub 项目排名**；开源项目栏目请看独立的 [GitHub 日报](https://github.com/BanxXiang/github-daily-video)。

**默认本地 Qwen 女声配音、本地字幕对齐、原生 4K 渲染、本地配乐。** 日常流程由项目自身的 Python 程序执行，不需要 Codex、其他 Agent 或 ComfyUI。

![4K 新闻卡片预览](assets/preview.png)

[试听本地 Serena 女声](assets/serena-demo.mp3)

## 用到了哪些 AI

| AI | 运行位置 | 负责什么 |
| --- | --- | --- |
| **Qwen3-TTS-12Hz-1.7B-CustomVoice** | **本机 NVIDIA GPU** | 默认固定 Serena 中文女声，以明亮、有活力且适度兴奋的语气整期连续生成，减少逐句音色变化；通过指令控制表达，默认保持音高加速至 **1.30 倍** |
| **Qwen3-ForcedAligner-0.6B-hf** | **本机 GPU / CPU** | 将已知新闻稿与实际配音对齐，生成词级时间戳、短字幕和画面时间轴 |
| **DeepSeek**（默认 `deepseek-flash`） | 在线 API | 搜索资讯，整理和选择不同事件，编写新闻稿，再以思考模式将稿件与原文做 AI 事实核对 |

配音与对齐权重下载后从本地加载，日常配音不发送文本到在线语音服务。**本地配音失败会停下并保留进度，不会自动切换为在线女声。** 音乐由程序在本机合成；画面由 Chromium 绘制，FFmpeg 负责字幕、配乐压低、响度与视频编码，不调用文生视频模型。

搜索、写稿和 AI 事实核对需要 DeepSeek API；采集原文和 B站投稿需要联网。本地模型能力指声音、对齐和音视频制作，不表示整条流程完全离线。

## 工作流

```mermaid
flowchart TD
    A[每天20:00 / 手动触发] --> B[官方RSS + DeepSeek搜索]
    B --> C[抓取可信原文与发布时间]
    C --> D[24小时优先 / 不足时72小时内补充]
    D --> E[排除已播链接与事件 → 精选约5条]
    E --> F[总览 → 分条新闻 → 总结]
    F --> G[DeepSeek把事实与稿件和原文核对]
    G --> H[本地Qwen3-TTS整期女声 → 1.30倍速]
    H --> I[本地ForcedAligner对齐字幕]
    I --> J[原生4K卡片 + 配乐 + 字幕 + 封面]
    J --> K[格式与时间轴校验]
    K --> L[本地保存 / Playwright投稿B站]
    L --> M[审核查询 + 实际4K播放档位检查]
```

1. **资讯来源。** 默认包括 OpenAI、Anthropic、Google、Qwen、DeepSeek、NVIDIA、Microsoft、Mistral 等已配置的信源；以官方 RSS 和 DeepSeek 搜索发现原文，直接抓取正文。仅请求 `source_domains` 配置的 HTTPS 站点，跳转也检查信源；不抓 GitHub Star、仓库排名或参考博主的稿件。
2. **时效与去重。** 优先过去24小时，最多补充过去72小时内的消息；无法核实发布时间、时间超窗、未来日期、正文不足的候选会跳过。原文 `datePublished` 与 RSS `published` 用于发布时间，不能用网页修改日期假装新发布。保留原始日期和采集时间，近期补充在卡片中标注。最近7天已播链接和事件记录用于去重。
3. **编辑。** 默认选3～5条不同事件，每条保留标题、分类、发布状态、3项具体事实和影响说明。依次播报要闻、模型发布、产品应用、开发生态、技术研究或行业动态；区分已发布、公开预览、研究成果和官方预告。片头先概览，再逐条说明变化与细节，最后总结，目标2～4分钟。
4. **原文核对。** DeepSeek 使用思考模式，将标题、卡片要点和最终稿与抓取原文比对，特别核对估算前提、比较基线、行动主体、预告与演示性质，发现实质不一致时依据原文最多自动修订两次，每次均再次核对；仍未通过则停止在 `needs_editorial_review`，不继续配音投稿。检查结果和原文保存在任务目录，AI 核对不等于独立人工核实。
5. **本地制作。** 固定开场「大家好，我是陪你一起看ai世界的绊象」。本地 Serena 整期配音，保持音高加速后再对齐字幕。浅色背景、橙色标题、顶部分类导航、事实卡片与底部章节导航；卡片、封面、视频均原生 **3840×2160**，输出 **30fps H.264/AAC**。统一混音，说话时压低背景音乐。
6. **发布与恢复。** 标题采用 `本期内容标题【AI 日报 YYYY-MM-DD】`，内容在前、日期在后；突出具体变化，允许适度感叹和悬念，标题同样经过原文事实核对。简介逐条列出消息原文完整 `https://` 链接与发布日期。保存已投稿 BV/稿件编号，结果不明时先核对，避免重复投稿。`review` 保存平台实际提供的清晰度为 `playback.json`，源文件4K不等于平台已生成4K档位。登录、验证码、稿件核对问题需处理后恢复。

主要代码：[信源采集](ai_daily/news.py) · [选题、写稿与事实核对](ai_daily/editorial.py) · [本地配音](ai_daily/tts_worker.py) · [字幕对齐](ai_daily/align_worker.py) · [4K制作](ai_daily/media.py) · [投稿](ai_daily/publish.py) · [定时调度](ai_daily/scheduler.py)。

## 克隆与安装

建议 Ubuntu24.04、Python3.12、NVIDIA RTX3090/4090 24GB 与匹配驱动。自动等待满足条件的空闲 GPU，字幕对齐可单独使用 CPU。

```bash
git clone https://github.com/BanxXiang/ai-daily-video.git
cd ai-daily-video
sudo apt update
sudo apt install python3-venv ffmpeg curl sox screen cron
bash install_environment.sh
# 如果提示缺少浏览器系统库：
.venv/bin/python -m playwright install-deps chromium
```

安装器只在项目内创建环境，不改 ComfyUI。默认 PyTorch2.9.1 / CUDA13.0，需要兼容驱动；可用 `TORCH_INDEX_URL` 改变包源。Qwen 配音环境使用 Transformers4.57.3，对齐环境使用 Transformers5.22.2，分开运行。

填写 `.secrets.env`：

```dotenv
DEEPSEEK_API_KEY=你的DeepSeek密钥
```

DeepSeek 账号需支持 `/v1/tools/search` 与对话接口。本项目的日常资讯采集**不需要 GitHub Token**。

```bash
cp config.local.toml.example config.local.toml
./run.sh download-model       # 显式下载配音及对齐模型，校验SHA256
./run.sh doctor
./run.sh sample               # 简短虚构样片，无需联网采集，不可投稿
./run.sh sample --full        # 完整虚构样片，用于确认排版和声音
./run.sh run --no-publish     # 使用真实当天资料制作正式日报
./run.sh run --date 2026-12-03  # 显式补做历史日报；是否投稿取决于publish配置
```

结果在 `runs/任务编号/`：`stories.json`、`script.json`、`narration.txt`、`video.mp4`、`cover.png`、`subtitles.srt`、`validation.json`、原始搜索及 AI 返回。`source-diagnostics.json` 记录跳过或失败的信源。演示样片包含虚构消息，程序拒绝投稿。

## 本机配置

`config.local.toml` 覆盖公共默认配置，例如：

```toml
channel = "AI 日报"
daily_time = "20:00"
news_count = 5
news_window_hours = 24
news_fallback_hours = 72
tts_backend = "qwen"
speaker = "Serena"
tts_speed = 1.30
voice_instruct = "用明亮、好听的女声播报科技资讯，带一点兴奋和期待感；语气有活力，重点词适度强调，句间有自然起伏，语速轻快、吐字清晰，热情但不喊叫，不用广告腔。"
aligner_device = "cpu"
music = true
publish = false
```

扩展 `source_domains` 和 `feeds` 可增加可信信源。`speaker` 与 `tts_seed` 固定声音，`voice_instruct` 控制语气，`tts_speed` 保持音高调整速度；只改速度时复用原始音轨。密钥、模型、浏览器会话和机器专用配置不进 Git。

## 投稿与每天自动运行

```bash
./run.sh login
./run.sh publish daily-YYYY-MM-DD-v1
./run.sh review daily-YYYY-MM-DD-v1
./run.sh update daily-YYYY-MM-DD-v1   # 在原BV替换已重新制作的视频
```

首次扫码登录，会话留在本机 `data/browser`；如需短信或交互验证，运行 `./run.sh login --debug`，通过 SSH 转发 `-L 9223:127.0.0.1:9223` 后在本机 Chrome 的 `chrome://inspect` 完成。正式合集需账号的创作权益满足平台要求，未开通不影响投稿。

将本机 `publish` 改成 `true`：

```bash
sudo systemctl enable --now cron
./run.sh schedule --install
./service.sh start
./service.sh status
./service.sh logs
```

默认北京时间20:00开始制作，完成后投稿，公开时间取决于制作与审核。screen 会话 `ai-news-daily` 常驻，每分钟检查、每30秒写心跳；cron负责开机恢复与每5分钟保活。错过当天触发会补跑，临时失败间隔10分钟重试，审核间隔5分钟查询，旧日期的失败日报不自动补发。`service.sh stop` 停用保活，直到再次 `start`。

与「GitHub 日报」在同一机器、同一账号并行部署时，应让本机的 `data/browser` 与 `data/browser.lock` 指向同一登录目录和锁，`gpu_lock_dir` 指向同一个GPU锁目录。两者的任务数据库、运行产物、服务、日志与定时配置分别保存；公共仓库默认独立登录、默认不投稿。

`run --date YYYY-MM-DD` 可手动补做历史日报，按该日北京时间23:59:59截断发布时间，排除之后发布或明确修改的原文；这是事后采集，不是网页历史快照。历史任务不会被每日调度自动创建。当前日期的自动制作与重试均等到配置的开始时间，已投稿稿件仍可提前查询审核。

`resume 任务编号` 复用已完成阶段。提交结果不明时先核对创作中心，再 `reconcile 任务编号 --bvid BV实际稿件号`；仅确认从未提交后才用 `--confirmed-not-submitted`。事实核对未通过的稿件不会自动投稿。

## 可选在线配音

仅明确选择在线模式时安装 `.venv/bin/python -m pip install -e ".[online]"`，设置 `tts_backend = "edge"`、`speaker = "zh-CN-XiaoxiaoNeural"`。默认本地模式不会调用或自动回退到微软在线语音。

## 开发验证

```bash
.venv/bin/python -m unittest discover -s tests -v
```

测试覆盖信源边界与跳转、发布时间、RSS/Atom、重复事件、事实核对拦截、样片禁投、本地配音与时间轴、真实4K混音渲染、定时补跑及投稿去重；不需要下载模型或真实投稿。

代码采用MIT许可证，模型和字体遵循各自许可。视频版式参考分条新闻播报的通用结构，节目名称、稿件和素材由本项目独立生成。
