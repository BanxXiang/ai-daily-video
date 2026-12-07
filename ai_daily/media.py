import html
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess

from playwright.sync_api import sync_playwright

from .core import WorkflowError, digest, executable, local_path, save_json
from .music import compose

FPS = 30
STYLE_VERSION = 2
WIDTH, HEIGHT = 3840, 2160
H264 = ("-c:v", "libopenh264", "-b:v", "12M", "-maxrate", "20M", "-bufsize", "24M")


def h264(config):
    codec = config.get("video_encoder", "libopenh264")
    if codec == "libx264":
        return ("-c:v", codec, "-preset", "fast", "-crf", "20")
    if codec == "libopenh264":
        return H264
    raise WorkflowError("video_encoder 请选择 libx264 或 libopenh264", "needs_config")


def run_command(args, log=None):
    if log:
        with log.open("a") as stream:
            result = subprocess.run([str(x) for x in args], stdout=stream, stderr=stream)
    else:
        result = subprocess.run([str(x) for x in args], capture_output=True, text=True)
    if result.returncode:
        raise WorkflowError(f"{Path(str(args[0])).name} 执行失败" + (f"，查看 {log.name}" if log else f"：{result.stderr[-1200:]}"))


def probe(config, path):
    result = subprocess.run([executable(config, config["ffprobe"]), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def timestamp(seconds):
    milliseconds = round(seconds * 1000)
    hours, milliseconds = divmod(milliseconds, 3600000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def wrap_subtitle(text, width=24):
    text = re.sub(r"\s+", " ", text).strip()
    lines, line, units = [], "", 0
    tokens = re.findall(r"[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*|.", text)
    for token in tokens:
        maximum = max(1, int(width / 0.55))
        parts = [token[i:i + maximum] for i in range(0, len(token), maximum)] if token.isascii() else [token]
        for part in parts:
            weight = sum(0.55 if char.isascii() else 1 for char in part)
            if line and units + weight > width and part not in "，。！？；：、）】》":
                lines.append(line.rstrip())
                line, units = "", 0
            if not line and part.isspace():
                continue
            line += part
            units += weight
    if line:
        lines.append(line)
    if len(lines) == 2 and sum(0.55 if c.isascii() else 1 for c in lines[1]) < width / 3:
        candidates = []
        for i in range(1, len(tokens)):
            left, right = "".join(tokens[:i]).rstrip(), "".join(tokens[i:]).lstrip()
            if not left or not right or right[0] in "，。！？；：、）】》" or left[-1] in "（【《":
                continue
            first = sum(0.55 if c.isascii() else 1 for c in left)
            second = sum(0.55 if c.isascii() else 1 for c in right)
            if max(first, second) <= width:
                candidates.append((abs(first - second), left, right))
        if candidates:
            _, first, second = min(candidates)
            lines = [first, second]
    return "\n".join(lines)


def srt(manifest, captions=None):
    blocks = []
    for i, segment in enumerate(captions if captions is not None else manifest):
        blocks.append(f"{i+1}\n{timestamp(segment['speech_start'])} --> {timestamp(segment['speech_end'])}\n{wrap_subtitle(segment['text'])}\n")
    return "\n".join(blocks), math.ceil(manifest[-1]["end"] * FPS) / FPS


def card_html(config, day, heading, points, story=None, cover=False, stories=(), active=0, mode='overview'):
    esc = html.escape
    categories = ['要闻', '模型发布', '产品应用', '开发生态', '技术研究', '行业动态']
    selected = story['category'] if story else '要闻'
    tabs = ''.join(f"<span class='category {'on' if category == selected else ''}'>{category}</span>" for category in categories)
    nav = ''.join(f"<span class='chapter {'current' if story and s['id'] == story['id'] else ''}'><b>{i+1:02}</b>{esc(s['headline'][:11])}</span>" for i,s in enumerate(stories))
    if story:
        number = next((i+1 for i,s in enumerate(stories) if s['id']==story['id']), 1)
        window = '24小时内' if story.get('within_24h', True) else '近72小时补充'
        if active == 0:
            details = list(zip(['发生了什么', '关键细节', '可用性与影响'], story['facts']))
        else:
            details = [('变化摘要', story['summary']), ('为什么值得关注', story['why_it_matters']), ('进展与时间', f"{story['status']}。原文发布时间：{story['published_at'][:10]}。{window}。")]
        cards = ''.join(f"<article class='fact'><span class='fact-number'>{i+1:02}</span><h2>{esc(title)}</h2><p>{esc(text)}</p></article>" for i,(title,text) in enumerate(details))
        content = f"<div class='kicker'>NEWS {number:02} / {esc(story['category'])}<span>{esc(story['status'])} · {window}</span></div><h1>{esc(story['headline'])}</h1><div class='facts'>{cards}</div><div class='context'><b>一句话看懂</b>{esc(story['why_it_matters'])}</div><div class='source'>原文来源：{esc(story['source'])}　/　发布 {esc(story['published_at'][:10])}　/　完整链接见简介</div>"
    else:
        recap = mode == 'recap'
        title = '今天的 AI，重点看这些。' if not recap else '本期回顾，把变化连起来。'
        if cover:
            title = 'AI 日报 · 每日关键进展'
        tiles = []
        for i,s in enumerate(stories):
            text = points[i] if i < len(points) else s['summary']
            tiles.append(f"<article class='headline'><span class='news-no'>{i+1:02}</span><span class='badge'>{esc(s['category'])}</span><h2>{esc(s['headline'])}</h2><p>{esc(text)}</p></article>")
        content = f"<div class='kicker'>{'THE RECAP / 本期回顾' if recap else 'THE BRIEFING / 本期速览'}<span>{len(stories)} 条精选 · 来源可查</span></div><h1>{title}</h1><div class='headlines'>{''.join(tiles)}</div>"
    css = """
    *{box-sizing:border-box}body{margin:0;width:1920px;height:1080px;overflow:hidden;background:#faf8f2;color:#252a2d;font-family:Daily,sans-serif}
    header{position:absolute;left:68px;right:68px;top:36px;height:66px;display:flex;align-items:center;gap:16px;border-bottom:1px solid #dadad1;padding-bottom:20px}.brand{font-size:32px;font-weight:700}.brand:before{content:'●';color:#d7653d;margin-right:13px}.edition{font-size:14px;letter-spacing:3px;color:#8b8b81;margin-left:18px}.date{margin-left:auto;font-size:27px;font-variant-numeric:tabular-nums}
    .categories{position:absolute;left:68px;right:68px;top:121px;display:flex;background:#eeeee5;height:53px;border:1px solid #dedfd5}.category{flex:1;text-align:center;font-size:21px;line-height:51px;color:#69716a;border-right:1px solid #d8ddd3}.category.on{color:#fff;background:#cc6747;font-weight:700}
    main{position:absolute;left:90px;right:90px;top:195px}.kicker{display:flex;justify-content:space-between;font-size:19px;letter-spacing:2px;color:#aa583c}.kicker span{font-size:18px;color:#7e857b;letter-spacing:1px}h1{font-size:56px;line-height:1.15;color:#c95f3c;letter-spacing:-1px;margin:23px 0 28px;height:130px;display:flex;align-items:center;text-wrap:balance;overflow:hidden}
    .facts{display:grid;grid-template-columns:repeat(3,1fr);gap:26px}.fact{background:#fff;border:1px solid #daddd5;border-radius:17px;padding:29px 30px;height:300px;box-shadow:0 9px 20px #252a2d06}.fact-number{display:inline-grid;place-items:center;width:35px;height:35px;border-radius:7px;background:#f8e9e1;color:#c76745;font-size:19px;font-weight:700}.fact h2{display:inline;margin-left:12px;font-size:29px;color:#415b60;line-height:1.4}.fact p{font-size:28px;line-height:1.47;margin:19px 0 0;overflow-wrap:anywhere}
    .context{display:flex;align-items:center;gap:24px;margin-top:28px;background:#f0eee4;border-left:5px solid #d57550;padding:20px 25px;font-size:25px;line-height:1.4}.context b{font-size:20px;color:#b46847;white-space:nowrap}.source{font-size:18px;color:#8a8d82;margin-top:19px;overflow:hidden;white-space:nowrap}
    .headlines{display:grid;grid-template-columns:repeat(3,1fr);gap:20px}.headline{position:relative;border:1px solid #daddd5;border-radius:12px;background:#fff;padding:18px 24px;height:215px;box-shadow:0 7px 17px #252a2d05}.news-no{font-size:27px;font-weight:700;color:#c76745}.badge{margin-left:16px;font-size:17px;padding:4px 9px;color:#69796b;background:#edf1e8;border-radius:4px}.headline h2{font-size:27px;line-height:1.3;margin:13px 0 12px;height:70px;overflow:hidden}.headline p{font-size:22px;line-height:1.45;color:#7a8175;margin:0;height:62px;overflow:hidden}
    .caption-band{position:absolute;left:90px;right:90px;top:863px;height:135px;border-radius:11px;background:#2f3533}.voice-label{position:absolute;left:24px;top:12px;font-size:12px;letter-spacing:3px;color:#9ba79d}.cover-line{font-size:35px;color:#faf8f2;padding:44px 30px}.cover-line span{float:right;color:#a4aea1;font-size:23px}
    footer{position:absolute;left:68px;right:68px;bottom:17px;display:flex;gap:10px;align-items:center;height:40px}.chapter{flex:1;font-size:16px;line-height:32px;text-align:center;background:#eceee4;border-radius:3px;white-space:nowrap;overflow:hidden;color:#7c8376}.chapter b{font-size:13px;margin-right:7px;color:#a2aa95}.chapter.current{color:#bd6542;border-bottom:3px solid #cc6747;background:#f5ece2}
    """
    band = "<div class='cover-line'>模型 · 产品 · 研究 · 行业<span>绊象 / 每日精选</span></div>" if cover else "<span class='voice-label'>BANXIANG / AI NEWS</span>"
    font = f"@font-face{{font-family:Daily;src:url('{local_path(config, config['font']).as_uri()}')}}"
    return f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><style>{font}{css}</style><header><span class='brand'>{esc(config['channel'])}</span><span class='edition'>THE AI BRIEFING</span><span class='date'>{esc(day)}</span></header><div class='categories'>{tabs}</div><main>{content}</main><div class='caption-band'>{band}</div><footer>{nav}</footer></html>"


def render_cards(config, run, directory, script_value, stories):
    card_dir = directory / 'cards'
    card_dir.mkdir(exist_ok=True)
    by_id = {s['id']: s for s in stories}
    counts = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={'width':1920,'height':1080}, device_scale_factor=WIDTH/1920)
            page.route('http://**/*',lambda route:route.abort())
            page.route('https://**/*',lambda route:route.abort())
            for i,section in enumerate(script_value['sections']):
                story = by_id.get(section['story'])
                counts[i] = 2 if story else 1
                for j in range(counts[i]):
                    value = card_html(config,run['date'],section['heading'],section['points'],story,stories=stories,active=j,mode='recap' if i==len(script_value['sections'])-1 else 'overview')
                    path = card_dir/f'{i}-{j}.html'
                    path.write_text(value)
                    page.goto(path.as_uri())
                    page.evaluate('document.fonts.ready')
                    page.screenshot(path=str(path.with_suffix('.png')))
            (directory/'cover.html').write_text(card_html(config,run['date'],script_value.get('title','AI日报'),script_value['sections'][0]['points'],cover=True,stories=stories))
            page.goto((directory/'cover.html').as_uri())
            page.evaluate('document.fonts.ready')
            page.screenshot(path=str(directory/'cover.png'))
        finally:
            browser.close()
    return counts



def concat_file(path, files):
    path.write_text("".join("file '" + str(p.resolve()).replace("'", "'\\''") + "'\n" for p in files))


def filter_path(path):
    return str(path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "'\\''")


def render(config, run, directory, script_value, stories):
    manifest = json.loads((directory / "audio.json").read_text())
    caption_file = directory / "captions.json"
    captions = json.loads(caption_file.read_text()) if caption_file.exists() else None
    subtitle, duration = srt(manifest, captions)
    (directory / "subtitles.srt").write_text(subtitle)
    card_counts = render_cards(config, run, directory, script_value, stories)
    ffmpeg = executable(config, config["ffmpeg"])
    log = directory / "render.log"
    clip_dir = directory / "clips"
    clip_dir.mkdir(exist_ok=True)
    videos, timeline, section_counts = [], [], {}
    start_frame = 0
    padding, bar_y, bar_height = round(WIDTH * 76 / 1920), round(HEIGHT * 1030 / 1080), round(HEIGHT * 4 / 1080)
    bar_width = WIDTH - 2 * padding
    for i, segment in enumerate(manifest):
        section = segment["section"]
        number = section_counts.get(section, 0)
        section_counts[section] = number + 1
        step = min(card_counts[section] - 1, number)
        image = directory / "cards" / f"{section}-{step}.png"
        end_frame = round(segment["end"] * FPS) if i < len(manifest) - 1 else math.ceil(segment["end"] * FPS)
        frames = end_frame - start_frame
        if frames <= 0:
            raise WorkflowError("字幕边界无法形成有效视频帧，请检查对齐结果")
        seconds = frames / FPS
        signature = digest({"style": STYLE_VERSION, "card": hashlib.sha256(image.read_bytes()).hexdigest(), "duration": duration, "start": start_frame, "frames": frames, "encoding": h264(config)})
        video = clip_dir / f"{signature}.mp4"
        if not video.exists():
            composition = f"[0:v]format=yuv420p,drawbox=x={padding}:y={bar_y}:w={bar_width}:h={bar_height}:color=0xd9dfd1:t=fill[base];color=c=0xf46b45:s={bar_width}x{bar_height}:r=30[bar];[base][bar]overlay=x='{padding}-{bar_width}+{bar_width}*(t+{start_frame / FPS})/{duration}':y={bar_y}:eval=frame,drawbox=x=0:y={bar_y}:w={padding}:h={bar_height}:color=0xf3f1eb:t=fill[v]"
            temp = video.with_suffix(".tmp.mp4")
            run_command([ffmpeg, "-hide_banner", "-y", "-framerate", FPS, "-loop", "1", "-i", image, "-filter_complex", composition, "-map", "[v]", "-frames:v", frames, "-r", FPS, "-an", *h264(config), "-pix_fmt", "yuv420p", "-threads", "4", temp], log)
            temp.replace(video)
        videos.append(video)
        timeline.append({"start": start_frame / FPS, "duration": seconds, "text": segment["text"], "card": str(image), "speech_start": segment["speech_start"], "speech_end": segment["speech_end"]})
        start_frame = end_frame
    concat_file(directory / "video.concat", videos)
    run_command([ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", directory / "video.concat", "-c", "copy", directory / "picture.mp4"], log)
    audio_files = {segment["file"] for segment in manifest}
    if len(audio_files) != 1:
        raise WorkflowError("新版视频需要整期连续配音，请重新生成 audio 阶段")
    font_dir = local_path(config, config["font"]).parent
    subtitles = f"subtitles=filename='{filter_path(directory / 'subtitles.srt')}':fontsdir='{filter_path(font_dir)}':force_style='FontName=Noto Sans CJK SC,FontSize=18,Outline=0.8,Shadow=0,MarginV=25'"
    output = directory / "video.tmp.mp4"
    inputs = ["-i", directory / "picture.mp4", "-i", next(iter(audio_files))]
    mixing = "[1:a]loudnorm=I=-16:TP=-2:LRA=9,aresample=48000,aformat=channel_layouts=stereo,apad[voice]"
    if config.get("music", True):
        music_file = local_path(config, config["music_file"]) if config.get("music_file") else compose(directory, duration)
        inputs += ["-stream_loop", "-1", "-i", music_file]
        mixing += f";[voice]asplit[main][key];[2:a]loudnorm=I=-18:TP=-3:LRA=7,aresample=48000,aformat=channel_layouts=stereo,volume={config.get('music_db', -14)}dB,afade=t=in:d=1.8,afade=t=out:st={max(0, duration - 3)}:d=3[bed];[bed][key]sidechaincompress=threshold=0.06:ratio=3:attack=20:release=450[ducked];[main][ducked]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.891[a]"
    else:
        mixing += ";[voice]anull[a]"
    run_command([ffmpeg, "-hide_banner", "-y", *inputs, "-map", "0:v:0", "-map", "[a]", "-vf", subtitles, "-filter_complex", mixing, *h264(config), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", "-threads", "4", "-t", f"{duration:.9f}", output], log)
    output.replace(directory / "video.mp4")
    save_json(directory / "timeline.json", timeline)
    return check(config, directory)

def check(config, directory):
    info = probe(config, directory / "video.mp4")
    videos = [s for s in info["streams"] if s["codec_type"] == "video"]
    audios = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if not videos or not audios:
        raise WorkflowError("成片缺少视频或音轨")
    video, audio = videos[0], audios[0]
    if (video["width"], video["height"], video["pix_fmt"], video["codec_name"]) != (WIDTH, HEIGHT, "yuv420p", "h264"):
        raise WorkflowError("成片画面格式不符合 3840×2160 H.264 约定")
    if video["r_frame_rate"] != "30/1" or audio["codec_name"] != "aac" or audio["sample_rate"] != "48000":
        raise WorkflowError("成片帧率或音频格式不正确")
    if abs(float(video["duration"]) - float(audio["duration"])) > 0.25:
        raise WorkflowError("音视频时长差超过 0.25 秒")
    timeline = json.loads((directory / "timeline.json").read_text())
    expected = timeline[-1]["start"] + timeline[-1]["duration"]
    if abs(float(info["format"]["duration"]) - expected) > 0.25:
        raise WorkflowError("成片时长与字幕时间轴不一致")
    result = {"duration": float(info["format"]["duration"]), "target_duration_met": 120 <= expected <= 240, "width": WIDTH, "height": HEIGHT, "audio_video_delta": abs(float(video["duration"]) - float(audio["duration"]))}
    save_json(directory / "validation.json", result)
    return result
