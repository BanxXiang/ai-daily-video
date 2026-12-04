import json
from io import BytesIO
import re
import sys
import time
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, Error as BrowserError, TimeoutError as BrowserTimeout
import qrcode

from .core import WorkflowError, lock, save_json

UPLOAD = "https://member.bilibili.com/platform/upload/video/frame"
MANAGE = "https://member.bilibili.com/platform/upload-manager/article"


def save_browser_state(page, directory, label):
    try:
        (directory / f"{label}.html").write_text(page.content())
        page.screenshot(path=str(directory / f"{label}.png"), full_page=False, timeout=5000)
    except BrowserError:
        (directory / f"{label}.txt").write_text("页面正在跳转或已关闭，未获取完整诊断截图。")


def require_login(page, context, config):
    uid = login_identity(context)
    if not uid or "passport.bilibili" in page.url or page.get_by_text("扫码登录", exact=True).count():
        raise WorkflowError("B站登录已失效，请执行 login 后 resume", "needs_login")
    account_path = config["root"] / "data/account.json"
    if not account_path.exists() or json.loads(account_path.read_text())["uid"] != uid:
        raise WorkflowError("B站账号尚未绑定或已改变，请执行 login", "needs_login")
    return uid


def challenge(page):
    return any(page.locator(selector).count() and page.locator(selector).first.is_visible() for selector in (".base-verify", ".geetest_panel", ".geetest_holder", ".bili-validate-container", ".bili-captcha"))


def context_for(playwright, config, debug=False):
    args = ["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=9223"] if debug else []
    return playwright.chromium.launch_persistent_context(str(config["root"] / "data/browser"), headless=True, viewport={"width": 1440, "height": 1000}, args=args)


def login_identity(context):
    response = context.request.get("https://api.bilibili.com/x/web-interface/nav", timeout=30000)
    value = response.json()
    if value.get("code") == 0 and value.get("data", {}).get("isLogin"):
        return str(value["data"]["mid"])
    return None


def new_qrcode(context, directory):
    value = context.request.get("https://passport.bilibili.com/x/passport-login/web/qrcode/generate", timeout=30000).json()
    if value.get("code") != 0:
        raise WorkflowError(f"B站二维码申请失败，代码 {value.get('code')}", "needs_login")
    data = value["data"]
    code = qrcode.QRCode(border=4, box_size=10)
    code.add_data(data["url"])
    code.make(fit=True)
    output = BytesIO()
    code.make_image(fill_color="black", back_color="white").save(output, format="PNG")
    image_dir = directory / "login"
    image_dir.mkdir(mode=0o700, exist_ok=True)
    path = image_dir / f"qr-{time.time_ns()}.png"
    path.write_bytes(output.getvalue())
    temporary = directory / "login.tmp.png"
    temporary.write_bytes(output.getvalue())
    temporary.replace(directory / "login.png")
    save_json(directory / "login-status.json", {"state": "waiting_scan", "image": str(path), "expires_in": 180})
    print(f"新二维码（约180秒有效，请打开最新文件）：{path}", flush=True)
    if sys.stdout.isatty():
        code.print_ascii(invert=True)
    return data["qrcode_key"]


def login(config, timeout=600, debug=False):
    directory = config["root"] / "data"
    with lock(directory / "browser.lock"), sync_playwright() as playwright:
        context = context_for(playwright, config, debug)
        try:
            uid = login_identity(context)
            if uid and not debug:
                save_json(directory / "account.json", {"uid": uid, "category": config["category"]})
                print("已有登录状态有效，账号已绑定。", flush=True)
                return
            if debug:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(UPLOAD, wait_until="domcontentloaded")
                print("通过 SSH 转发 9223 端口，再在本地 chrome://inspect 连接 localhost:9223 完成登录或验证。", flush=True)
                input("上传验证需在远程页面选择待投稿视频；完成验证后回到终端按回车：")
                uid = login_identity(context)
                if not uid or challenge(page):
                    raise WorkflowError("登录或验证尚未完成，请再次执行 login --debug", "needs_verification")
                save_json(directory / "account.json", {"uid": uid, "category": config["category"]})
                print("登录与验证状态已保存，可 resume。", flush=True)
                return
            key = new_qrcode(context, directory)
            deadline = time.monotonic() + timeout
            last_status = None
            while time.monotonic() < deadline:
                value = context.request.get("https://passport.bilibili.com/x/passport-login/web/qrcode/poll", params={"qrcode_key": key}, timeout=30000).json()
                if value.get("code") != 0:
                    raise WorkflowError(f"B站二维码轮询失败，代码 {value.get('code')}", "needs_login")
                status = value["data"]["code"]
                if status == 86038:
                    print("二维码已过期，正在生成新的二维码。", flush=True)
                    key = new_qrcode(context, directory)
                    last_status = None
                elif status == 86090:
                    if status != last_status:
                        print("已扫码，请在手机上确认登录；当前二维码保持不变。", flush=True)
                        save_json(directory / "login-status.json", {"state": "waiting_confirmation"})
                    last_status = status
                elif status == 0:
                    uid = login_identity(context)
                    if not uid:
                        raise WorkflowError("扫码已确认但登录状态未建立，请执行 login --debug 完成验证", "needs_verification")
                elif status != 86101:
                    raise WorkflowError(f"B站登录返回代码 {status}，请重新登录", "needs_login")
                if uid:
                    save_json(directory / "account.json", {"uid": uid, "category": config["category"]})
                    save_json(directory / "login-status.json", {"state": "authenticated"})
                    print("B站登录成功，账号和浏览器会话已保存。", flush=True)
                    return
                time.sleep(3)
            raise WorkflowError("扫码登录超时，可重新执行 login", "needs_login")
        finally:
            context.close()


def visible(locator, label):
    for i in range(locator.count()):
        item = locator.nth(i)
        if item.is_visible():
            return item
    raise WorkflowError(f"投稿页面找不到{label}，请检查保存的页面截图", "needs_ui_update")


def field(page, selectors, label):
    page.locator(", ".join(selector + ":visible" for selector in selectors)).first.wait_for(state="visible", timeout=120000)
    for selector in selectors:
        found = page.locator(selector)
        if found.count():
            return visible(found, label)
    raise WorkflowError(f"投稿页面找不到{label}", "needs_ui_update")


def fill_submission(page, directory, script_value, config, replace_video=False):
    if replace_video:
        page.get_by_text("更换视频", exact=True).click()
        confirmation = page.locator(".bcc-dialog__wrap:visible").filter(has_text="更换视频后将产生以下影响")
        confirmation.wait_for(state="visible", timeout=10000)
        with page.expect_file_chooser() as chooser:
            confirmation.get_by_role("button", name="确定", exact=True).click()
        chooser.value.set_files(str(directory / "video.mp4"))
    else:
        upload_new_video(page, directory)
    field(page, ["input[placeholder*='稿件标题']"], "标题框")
    page.wait_for_timeout(1500)
    if challenge(page):
        raise WorkflowError("B站上传要求短信或交互验证，请 login --debug 处理后 resume", "needs_verification")
    prepare_metadata(page, directory, script_value, config)
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        if challenge(page):
            raise WorkflowError("B站上传要求验证，请 login --debug 处理后 resume", "needs_verification")
        status = page.locator(".task-status, .file-item-content-status-text").all_text_contents()
        if status and all(text.strip() == "上传完成" for text in status):
            return
        if any("失败" in text for text in status):
            raise WorkflowError("B站视频上传失败，请检查保存的页面后 resume", "needs_ui_update")
        page.wait_for_timeout(1000)
    raise WorkflowError("B站视频上传超时，可 resume 重试", "needs_ui_update")


def upload_new_video(page, directory):
    files = page.locator("input[type=file]")
    if not files.count():
        raise WorkflowError("投稿页没有上传控件", "needs_ui_update")
    video_input = None
    for i in range(files.count()):
        accept = files.nth(i).get_attribute("accept") or ""
        if "video" in accept or "mp4" in accept:
            video_input = files.nth(i)
            break
    if video_input is None:
        raise WorkflowError("投稿页没有视频上传控件", "needs_ui_update")
    video_input.set_input_files(str(directory / "video.mp4"))


def prepare_metadata(page, directory, script_value, config):
    title = field(page, ["input[placeholder*='稿件标题']", "input[placeholder*='输入标题']", ".video-title input", ".title-input input"], "标题框")
    title.wait_for(state="visible", timeout=120000)
    title.fill(script_value["title"])
    description = field(page, [".ql-editor[contenteditable=true]", ".desc-wrp [contenteditable=true]", "textarea[placeholder*='简介']"], "简介框")
    description.fill(script_value["description"])
    tag = field(page, ["input[placeholder*='标签']", ".tag-input input"], "标签框")
    tag_container = tag.locator("xpath=../..")
    current_tags = [text.strip() for text in tag_container.locator(".tag-pre-wrp .label-item-v2-content").all_text_contents()]
    if current_tags != script_value["tags"]:
        defaults = tag_container.locator(".tag-pre-wrp .close")
        while defaults.count():
            defaults.first.click()
        for text in script_value["tags"]:
            tag.fill(text)
            tag.press("Enter")
            tag_container.get_by_text(text, exact=True).wait_for(state="visible", timeout=10000)
    selected = field(page, [".select-item-cont"], "分区选择")
    if selected.inner_text().strip() != config["category"]:
        field(page, [".select-item-cont", ".category-select", "[class*='partition']"], "分区选择").click()
        category = page.get_by_text(config["category"], exact=True)
        visible(category, f"分区 {config['category']}").click()
    statement = page.locator("input[placeholder*='创作声明']")
    if statement.input_value() != "含AI生成内容":
        statement.click()
        page.get_by_text("含AI生成内容", exact=True).click()
    page.locator(".cover-main .cover-img, .cover-main .cover-empty").hover()
    field(page, [".cover-main .add-text", ".cover-main .edit-text"], "封面按钮").click()
    upload_cover = page.locator("input[type=file][accept*='image'], input[type=file][accept*='.png']")
    upload_cover.first.wait_for(state="attached", timeout=30000)
    upload_cover.first.set_input_files(str(directory / "cover.png"))
    page.get_by_text("完成", exact=True).click()
    page.wait_for_function("""() => {
        const visible = selector => Array.from(document.querySelectorAll(selector)).some(e => e.getClientRects().length);
        return visible('.videoup-confirm-modal') || !visible('.cover-editor-content');
    }""", timeout=30000)
    sync_cover = page.get_by_role("button", name="确认同步")
    if sync_cover.is_visible():
        sync_cover.click()
        page.get_by_text("完成", exact=True).click()
    page.locator(".cover-editor-content:visible").wait_for(state="hidden", timeout=30000)
    page.locator(".cover-main .cover-img").wait_for(state="visible", timeout=30000)


def find_submission(page, title):
    page.goto(MANAGE, wait_until="domcontentloaded")
    page.wait_for_timeout(5000)
    titles = page.get_by_text(title, exact=True)
    if titles.count() == 0:
        return None
    if titles.count() > 1:
        raise WorkflowError("发现多个同名稿件，请人工核对", "submission_unknown")
    row = titles.first.locator("xpath=ancestor::*[contains(@class,'article-card') or contains(@class,'article-item')][1]")
    if not row.count():
        row = titles.first.locator("xpath=..")
    links = row.locator("a[href*='BV']")
    for i in range(links.count()):
        match = re.search(r"BV[A-Za-z0-9]+", links.nth(i).get_attribute("href") or "")
        if match:
            text = row.inner_text()
            state = "rejected" if "未通过" in text or "不通过" in text else "reviewing" if "审核中" in text else "published" if "已发布" in text or "已通过" in text else "submitted"
            if state == "submitted":
                try:
                    value = page.request.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": match.group()}, timeout=30000).json()
                    if value.get("code") == 0 and value.get("data", {}).get("state") == 0:
                        state = "published"
                except (BrowserError, ValueError):
                    pass
            return {"bvid": match.group(), "status": state, "url": f"https://www.bilibili.com/video/{match.group()}"}
    return {"status": "submission_unknown", "title_found": True}


def playback_quality(request, bvid):
    value = request.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid}, timeout=30000).json()
    if value.get("code") != 0:
        raise WorkflowError(f"B站稿件信息查询返回代码 {value.get('code')}")
    video = value["data"]
    value = request.get("https://api.bilibili.com/x/player/playurl", params={"bvid": bvid, "cid": video["cid"], "qn": 120, "fnval": 4048, "fourk": 1}, headers={"Referer": f"https://www.bilibili.com/video/{bvid}"}, timeout=30000).json()
    if value.get("code") != 0:
        raise WorkflowError(f"B站播放清晰度查询返回代码 {value.get('code')}")
    data = value["data"]
    return {"bvid": bvid, "cid": video["cid"], "source_dimensions": video["dimension"], "available_qualities": data.get("accept_description", []), "has_4k": 120 in data.get("accept_quality", []), "streams": [{key: stream.get(key) for key in ("id", "width", "height", "codecs")} for stream in (data.get("dash") or {}).get("video", [])]}


def update(config, store, run_id, directory):
    run = store.get(run_id)
    existing = json.loads(run["submission"]) if run["submission"] else {}
    if not existing.get("bvid"):
        raise WorkflowError("任务没有已投稿的BV号，请先 publish")
    script_value = json.loads((directory / "script.json").read_text())
    with lock(config["root"] / "data/browser.lock"), sync_playwright() as playwright:
        context = context_for(playwright, config)
        page = context.new_page()
        try:
            page.goto(UPLOAD + "?type=edit&bvid=" + existing["bvid"], wait_until="domcontentloaded")
            page.wait_for_function("() => document.querySelector('input[placeholder*=\"稿件标题\"]')?.value.length > 0", timeout=60000)
            page.wait_for_timeout(1500)
            require_login(page, context, config)
            fill_submission(page, directory, script_value, config, replace_video=True)
            save_browser_state(page, directory, "before-update")
            with page.expect_response(lambda response: urlparse(response.url).hostname == "member.bilibili.com" and "/x/vu/web/edit" in urlparse(response.url).path, timeout=120000) as response:
                visible(page.locator(".submit-add"), "投稿按钮").click()
            value = response.value.json()
            if value.get("code") != 0:
                raise WorkflowError(f"B站更新返回代码 {value.get('code')}，请检查编辑页面", "needs_ui_update")
            result = {**existing, "status": "submitted", "updated": True}
            store.submission(run_id, result)
            save_json(directory / "update.json", result)
            return result
        except WorkflowError:
            save_browser_state(page, directory, "update-error")
            raise
        except BrowserError as exc:
            (directory / "update-error.txt").write_text(str(exc))
            save_browser_state(page, directory, "update-error")
            raise WorkflowError("更新稿件页面操作失败，请查看 update-error.png/html", "needs_ui_update") from None
        finally:
            context.close()


def publish(config, store, run_id, directory, status_only=False):
    if run_id.startswith("sample-"):
        raise WorkflowError("演示样片包含虚构新闻，不允许投稿")
    run = store.get(run_id)
    existing = json.loads(run["submission"]) if run["submission"] else None
    if existing and (existing.get("bvid") or existing.get("aid")) and not status_only:
        return existing
    script_value = json.loads((directory / "script.json").read_text())
    with lock(config["root"] / "data/browser.lock"), sync_playwright() as playwright:
        context = context_for(playwright, config)
        page = context.new_page()
        sent = run["state"] in ("submitting", "submission_unknown")
        try:
            page.goto(UPLOAD, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            require_login(page, context, config)
            if challenge(page):
                raise WorkflowError("B站要求验证，请 login --debug 处理后 resume", "needs_verification")
            if sent or existing or status_only:
                found = find_submission(page, script_value["title"])
                if found and (found.get("bvid") or found.get("aid")):
                    if found.get("bvid") and found["status"] == "published":
                        try:
                            found["playback"] = playback_quality(context.request, found["bvid"])
                        except (BrowserError, ValueError, WorkflowError) as exc:
                            found["playback"] = {"error": f"清晰度查询失败（{type(exc).__name__}），可稍后 review 重查"}
                        save_json(directory / "playback.json", found["playback"])
                    store.submission(run_id, found)
                    return found
                if status_only and existing:
                    return existing
                raise WorkflowError("无法确认先前是否已提交，请在创作中心核对后 reconcile", "submission_unknown")
            captured = {}

            def on_response(response):
                parsed = urlparse(response.url)
                if parsed.hostname == "member.bilibili.com" and re.search(r"/(?:x/vu/web/add|arcopen/fn/archive/add)", parsed.path):
                    try:
                        value = response.json()
                    except (ValueError, BrowserTimeout):
                        return
                    if value.get("code") == 0:
                        data = value.get("data") or {}
                        captured.update({k: data[k] for k in ("aid", "bvid") if data.get(k)})
                    else:
                        captured["error_code"] = value.get("code")

            page.on("response", on_response)
            fill_submission(page, directory, script_value, config)
            if challenge(page):
                raise WorkflowError("B站要求验证，请 login --debug 处理后 resume", "needs_verification")
            save_browser_state(page, directory, "before-submit")
            submit = visible(page.locator(".submit-add"), "投稿按钮")
            store.update(run_id, "submitting", "publish")
            store.submission(run_id, {"status": "submitting"})
            sent = True
            submit.click()
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if captured.get("bvid") or captured.get("aid"):
                    result = {**captured, "status": "submitted"}
                    store.submission(run_id, result)
                    save_json(directory / "submission.json", result)
                    return result
                if captured.get("error_code") is not None:
                    raise WorkflowError(f"B站提交返回代码 {captured['error_code']}，需核对后恢复", "submission_unknown")
                if challenge(page):
                    raise WorkflowError("提交时遇到验证，请先核对创作中心", "submission_unknown")
                page.wait_for_timeout(1000)
            result = find_submission(page, script_value["title"])
            if result and result.get("bvid"):
                store.submission(run_id, result)
                return result
            raise WorkflowError("提交后未确认稿件标识，请核对创作中心", "submission_unknown")
        except WorkflowError:
            save_browser_state(page, directory, "publish-error")
            raise
        except Exception:
            save_browser_state(page, directory, "publish-error")
            raise WorkflowError("投稿页面操作失败，查看 publish-error.png/html", "submission_unknown" if sent else "needs_ui_update") from None
        finally:
            context.close()
