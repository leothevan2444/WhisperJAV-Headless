"""Run after building web, from the project root."""

import socket
import tempfile
import threading
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright
from test_service import Fake, create_app, settings, wav

import backend.runtime

backend.runtime.worker = str(Path(__file__).with_name("fake.py"))
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cfg = settings()
    cfg.storage.data_dir = root / "data"
    cfg.storage.models_dir = root / "models"
    (root / "demo.wav").write_bytes(wav())
    (root / "models" / "ja").mkdir(parents=True)
    for f in ["model.bin", "config.json", "tokenizer.json"]:
        (root / "models" / "ja" / f).touch()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    app = create_app(cfg, Fake(cfg))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.set_default_timeout(12000)
            page.goto("http://127.0.0.1:" + str(sock.getsockname()[1]))
            assert page.title() == "WhisperJAV Headless"
            docs = browser.new_page()
            docs.goto(page.url + "docs")
            docs.locator(".swagger-ui .opblock").first.wait_for(timeout=12000)
            assert docs.locator(".swagger-ui .opblock").count() >= 15
            docs.locator('a[href="/docs/tasks"]').first.wait_for()
            docs.close()
            version = page.request.get(page.url + "openapi.json").json()["info"][
                "version"
            ]
            engine = page.request.get(page.url + "api/v1/capabilities").json()[
                "version"
            ]
            expect(page.locator("header strong small")).to_have_text(
                "Headless v" + version
            )
            upstream = page.locator("footer a.upstream")
            expect(upstream).to_have_text("基于 WhisperJAV " + engine)
            expect(upstream).to_have_attribute(
                "href", "https://github.com/meizhong986/WhisperJAV"
            )
            expect(upstream).to_have_attribute("target", "_blank")
            expect(page.locator("footer")).to_contain_text("未启用鉴权")
            expect(page.locator(".readiness")).to_have_text("服务已就绪")
            footer = page.locator("footer")
            expect(footer).to_contain_text("SSE 已连接")
            # Simulate another client creating and deleting a task without refreshing this panel.
            api = page.url + "api/v1/"
            submitted = page.request.post(
                api + "transcribe",
                multipart={
                    "file": {
                        "name": "external.wav",
                        "mimeType": "audio/wav",
                        "buffer": wav(),
                    }
                },
            )
            assert submitted.status == 202
            expect(page.locator("tbody tr")).to_contain_text(
                "external.wav", timeout=2500
            )
            page.locator(".badge.succeeded").wait_for()
            assert page.request.delete(api + "tasks/" + submitted.json()["id"]).ok
            expect(page.locator("tbody tr")).to_have_count(0, timeout=2500)
            requests = []
            page.on("request", lambda request: requests.append(request.url))
            page.wait_for_timeout(6500)
            assert not [u for u in requests if u.startswith(api + "tasks?")]
            marker = root / "models" / "ja" / "model.bin"
            marker.unlink()
            expect(page.locator(".readiness")).to_have_text("服务未就绪", timeout=8000)
            marker.touch()
            expect(page.locator(".readiness")).to_have_text("服务已就绪", timeout=8000)

            def click(name):
                page.get_by_role("button", name=name, exact=True).click()

            def fill(name):
                page.get_by_label(name, exact=True).fill("test password")

            def reveal(check_timeout=False):
                click("显示 API Key")
                value = page.get_by_label("API Key", exact=True).input_value()
                field = page.locator(".keybox input")
                assert field.evaluate(
                    "el => el.scrollWidth <= el.clientWidth && el.clientWidth < 450"
                )
                click("复制 API Key")
                copied = page.get_by_text("已复制", exact=True)
                expect(copied).to_be_visible()
                if check_timeout:
                    expect(copied).to_have_count(0, timeout=7500)
                    expect(field).to_be_visible()
                page.set_viewport_size({"width": 375, "height": 800})
                assert page.locator(".keybox").evaluate(
                    "el => el.scrollWidth <= el.clientWidth && el.offsetHeight < 40"
                )
                page.set_viewport_size({"width": 1280, "height": 720})
                click("隐藏 API Key")
                expect(field).to_have_count(0)
                return value

            expect(page.locator('nav svg[data-icon="plus"]')).to_be_visible()
            expect(page.locator('nav svg[data-icon="language"]')).to_be_visible()
            click("服务设置")
            assert page.locator("header .logo").evaluate("img => img.naturalWidth > 0")
            expect(page.locator('aside svg[data-icon="signal"]')).to_have_count(1)
            click("启用鉴权")
            fill("新 Web 密码")
            fill("确认 Web 密码")
            click("确认启用鉴权")
            old = reveal(check_timeout=True)
            click("关闭窗口")
            click("退出")
            expect(page.locator(".login h1")).to_have_text("WhisperJAV Headless")
            expect(page.locator(".login h1 + p")).to_have_text("Web UI")
            fill("Web 访问密码")
            click("登录")
            expect(page.locator("footer")).to_contain_text("已登录")
            expect(page.locator("footer [title]")).to_have_count(0)
            click("服务设置")
            assert reveal() == old
            click("服务配置")
            save = page.get_by_role("button", name="保存配置", exact=True)
            expect(page.get_by_label("翻译总超时")).to_have_value("14400")
            expect(page.get_by_label("本地翻译无进展超时")).to_have_value("300")
            page.get_by_label("本地翻译无进展超时").fill("360")
            expect(page.get_by_label("最大连接数")).to_have_value("100")
            page.get_by_label("实时订阅").select_option("关闭")
            save.click()
            expect(footer).to_contain_text("轮询更新")
            page.get_by_label("实时订阅").select_option("开启")
            save.click()
            expect(footer).to_contain_text("SSE 已连接")
            artifacts = page.get_by_label("字幕产物（天）")
            artifacts.fill("91")
            expect(save).to_be_disabled()
            expect(page.get_by_role("alert")).to_contain_text("至少需保留 91 天")
            artifacts.fill("30")
            hours = page.get_by_label("失败临时文件（小时）")
            hours.fill("2161")
            click("转写默认值")
            expect(save).to_be_disabled()
            click("调度与存储")
            hours.fill("2160")
            expect(save).to_be_enabled()
            hours.fill("24")
            page.get_by_label("CPU 最大并发", exact=True).fill("3")
            click("转写默认值")
            page.get_by_label("默认字幕格式").select_option("both")
            click("字幕翻译")
            page.get_by_label("默认目标语言").select_option("french")
            page.locator(".editor .tuning summary").click()
            page.get_by_label("每批最多字幕数", exact=True).fill("21")
            expect(page.locator("details[data-provider]")).to_have_count(10)
            builtin = page.locator("details[data-provider=llama_cpp]")
            builtin.locator("> summary").click()
            expect(builtin).to_contain_text("Hy-MT3-7B-Q4_K_M")
            expect(builtin).to_contain_text("Hy-MT3-1.8B-Q4_K_M")
            expect(builtin.get_by_label("供应商密钥")).to_have_count(0)
            expect(builtin.get_by_label("翻译线程")).to_be_visible()
            builtin.get_by_text("重新扫描").click()
            expect(builtin.get_by_text("测试本地翻译")).to_be_disabled()
            builtin.locator("> summary").click()
            deep = page.locator("details[data-provider=deepseek]")
            deep.locator("> summary").click()
            deep.get_by_label("启用此服务").check()
            expect(page.get_by_label("默认翻译服务")).to_have_value("deepseek")
            deep.get_by_label("启用此服务").uncheck()
            page.get_by_label("新服务名称").fill("local")
            click("添加服务")
            page.get_by_label("新服务名称").fill("local")
            click("添加服务")
            duplicate = page.get_by_text("请输入不重复的服务名称")
            expect(duplicate).to_be_visible()
            click("转写默认值")
            expect(duplicate).to_have_count(0, timeout=1000)
            click("字幕翻译")
            expect(duplicate).to_have_count(0)
            local = page.locator("details[data-provider=local]")
            local.locator("> summary").click()
            local.get_by_label("服务地址").fill("http://localhost:9999/v1")
            local.get_by_label("默认模型").fill("sample")
            local.locator("details summary").click()
            local.get_by_label("额外许可模型（逗号分隔）").fill("other")
            local.get_by_label("供应商密钥").fill("hidden")
            local.get_by_label("启用此服务").check()
            expect(page.get_by_label("默认翻译服务")).to_have_value("local")
            click("保存配置")
            saved = page.get_by_text("配置已保存并生效")
            expect(saved).to_be_visible()
            click("ASR 引擎选项")
            click("服务配置")
            expect(saved).to_have_count(0, timeout=1000)
            page.reload()
            page.get_by_text("CPU 0/3").wait_for()
            click("服务设置")
            click("服务配置")
            expect(page.get_by_label("本地翻译无进展超时")).to_have_value("360")
            assert page.get_by_label("CPU 最大并发", exact=True).input_value() == "3"
            click("字幕翻译")
            assert page.get_by_label("默认目标语言").input_value() == "french"
            expect(page.get_by_role("heading", name="模型供应商")).to_be_visible()
            local.locator("> summary").click()
            actions = local.locator(".buttons button")
            expect(actions).to_have_text(["刷新模型", "测试连接", "移除配置"])
            for width in (375, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                assert actions.evaluate_all("""buttons => {
                    const top = buttons[0].getBoundingClientRect().top;
                    return buttons.every(b => b.getBoundingClientRect().top === top &&
                        b.scrollWidth <= b.clientWidth);
                }""")
            # Playwright dismisses unhandled dialogs, so a confirmation would block the test.
            local.get_by_text("测试连接").click()
            page.get_by_text("local 测试成功", exact=False).wait_for()
            assert local.get_by_label("供应商密钥").input_value() == ""
            assert page.get_by_label("默认翻译服务").input_value() == "local"
            click("访问控制")
            click("重新生成 API Key")
            fill("当前 Web 密码")
            click("确认重新生成 API Key")
            assert reveal() != old
            click("关闭鉴权")
            fill("当前 Web 密码")
            click("确认关闭鉴权")
            page.get_by_text("启用鉴权", exact=True).wait_for()
            click("ASR 引擎选项")
            engines = page.locator(".engines")
            expect(engines.locator(".engine-row")).to_have_count(6)
            assert engines.evaluate("el => el.offsetHeight < 320")
            engines.locator(".engine-row").first.click()
            expect(engines.locator(".model-head").first).to_be_visible()
            engines.locator(".engine-options summary").first.click()
            expect(engines.locator(".option-row").first).to_be_visible()
            page.set_viewport_size({"width": 375, "height": 800})
            assert engines.evaluate("el => el.scrollWidth <= el.clientWidth")
            page.set_viewport_size({"width": 1280, "height": 720})
            page.keyboard.press("Escape")
            page.get_by_text("服务已就绪", exact=False).wait_for()
            page.locator("nav").get_by_text("提交任务").click()
            assert page.get_by_label("字幕格式").input_value() == "both"
            page.get_by_label("音频或视频").set_input_files(str(root / "demo.wav"))
            page.evaluate("""() => {
                const send = window.fetch;
                window.fetch = (url, opts) => {
                    if (opts?.body instanceof FormData) window.fields = [...opts.body.keys()];
                    return send(url, opts);
                };
            }""")
            page.get_by_text("加入队列").click()
            assert page.evaluate("window.fields") == ["file"]
            page.locator(".badge.succeeded").wait_for()
            expect(page.get_by_role("progressbar", name="转写")).to_have_attribute(
                "aria-valuenow", "100"
            )
            expect(page.get_by_role("columnheader")).to_have_text(
                [
                    "名称",
                    "类型",
                    "进度",
                    "状态",
                    "处理阶段",
                    "标签",
                    "已耗时",
                    "预计剩余",
                    "流水线",
                    "模型",
                    "语言",
                    "设备",
                    "优先级",
                    "提交时间",
                ]
            )
            cells = page.locator("tbody tr").first.locator("td")
            expect(cells.nth(0)).to_have_text("demo.wav")
            expect(cells.nth(1)).to_have_text("转写")
            expect(cells.nth(2).get_by_role("progressbar")).to_be_visible()
            expect(cells.nth(3).locator(".badge.succeeded")).to_be_visible()
            expect(cells.nth(4)).to_have_text("处理完成")
            expect(cells.nth(5)).to_have_class("tagCell")
            expect(cells.nth(7)).to_have_text("—")
            expect(page.locator(".details")).to_contain_text("预计完成时间")

            def with_eta(route):
                response = route.fetch()
                data = response.json()
                item = data["items"][0] if "items" in data else data
                item.update(status="running", stage="transcribing")
                item["progress"].update(
                    eta_seconds=120,
                    task_eta_seconds=3661,
                    estimated_completion_at="2026-12-20T01:30:00+00:00",
                )
                route.fulfill(response=response, json=data)

            page.route("**/api/v1/tasks*", with_eta)
            page.route("**/api/v1/tasks/*", with_eta)
            click("刷新")
            expect(cells.nth(7)).to_have_text("01:01:01")
            expect(page.locator(".details")).to_contain_text("约 00:02:00")
            expect(page.locator(".details")).to_contain_text("约 01:01:01")
            page.unroute("**/api/v1/tasks*", with_eta)
            page.unroute("**/api/v1/tasks/*", with_eta)
            click("刷新")
            expect(cells.nth(7)).to_have_text("—")
            name_col = page.locator("th[data-column=name]")
            progress_col = page.locator("th[data-column=progress]")
            name_col.drag_to(progress_col)
            expect(cells.nth(2)).to_have_text("demo.wav")
            expect(cells.nth(1).get_by_role("progressbar")).to_be_visible()
            expect(name_col).to_have_attribute("aria-sort", "none")
            page.reload()
            expect(cells.nth(2)).to_have_text("demo.wav")
            progress_col.click(button="right")
            page.get_by_role("menuitem", name="恢复默认列顺序").click()
            expect(cells.nth(0)).to_have_text("demo.wav")
            row = page.locator("tbody tr").first
            row.click(button="right")
            expect(row).to_have_attribute("aria-selected", "true")
            expect(page.get_by_role("menuitem", name="取消任务")).to_be_disabled()
            with page.expect_download() as info:
                page.get_by_role("menuitem", name="下载 original.ja.srt").click()
            assert "hello" in info.value.path().read_text()
            row.press("Shift+F10")
            page.get_by_role("menuitem", name="编辑标签").click()
            page.get_by_label("任务标签", exact=True).fill("待校对，归档, 待校对")
            click("保存标签")
            expect(page.locator("tbody .tagCell span")).to_have_text(["待校对", "归档"])
            click("编辑标签")
            click("移除标签 归档")
            click("保存标签")
            expect(page.locator("tbody .tagCell span")).to_have_text(["待校对"])
            click("追加翻译")
            expect(page.get_by_label("任务标签", exact=True)).to_have_value("待校对")
            page.get_by_text("自定义翻译参数", exact=False).click()
            assert (
                page.get_by_role("combobox", name="目标语言", exact=True).input_value()
                == "french"
            )
            page.locator(".film-context summary").click()
            page.get_by_label("影片标题").fill("Demo")
            page.locator(".submit .tuning summary").click()
            page.get_by_label("Temperature").fill("0")
            click("加入队列")
            page.get_by_text("translation.fr.srt", exact=False).wait_for()
            expect(page.get_by_role("progressbar", name="翻译")).to_have_attribute(
                "aria-valuenow", "100"
            )
            page.locator("nav").get_by_text("提交任务").click()
            click("字幕翻译")
            page.get_by_text("自定义翻译参数", exact=False).click()
            page.get_by_label("任务标签", exact=True).fill("独立翻译")
            page.get_by_label("字幕源语言").select_option("chinese")
            page.get_by_role("combobox", name="目标语言", exact=True).select_option(
                "korean"
            )
            page.get_by_label("字幕文件", exact=True).set_input_files(
                {
                    "name": "notes.vtt",
                    "mimeType": "text/vtt",
                    "buffer": b"WEBVTT\n\n00:01.000 --> 00:02.000\nHello\n",
                }
            )
            click("加入队列")
            page.locator("tbody tr[aria-selected=true] .badge.succeeded").wait_for()
            page.get_by_text("translation.ko.srt", exact=False).wait_for()
            page.get_by_text("中文 → 韩语", exact=True).first.wait_for()
            rows = page.locator("tbody tr")
            selected = page.locator("tbody tr[aria-selected=true]")
            rows.first.click()
            rows.nth(2).click(modifiers=["Control"])
            expect(selected).to_have_count(2)
            expect(rows.nth(1)).to_have_attribute("aria-selected", "false")
            rows.first.click(modifiers=["Control"])
            expect(selected).to_have_count(1)
            rows.nth(2).click()
            rows.first.click(modifiers=["Shift"])
            expect(selected).to_have_count(3)
            rows.nth(1).click(button="right")
            expect(selected).to_have_count(3)
            expect(page.get_by_role("menuitem", name="编辑标签")).to_be_enabled()
            page.get_by_role("menuitem", name="清理任务").click()
            expect(page.locator("dialog li")).to_have_count(3)
            click("返回")
            rows.first.click()
            rows.first.press("Shift+ArrowDown")
            expect(selected).to_have_count(2)
            page.keyboard.press("Escape")
            expect(selected).to_have_count(0)
            rows.first.click()
            rows.nth(1).click(modifiers=["Control"])
            other = page.locator("tbody tr").filter(has_text="demo.wav")
            other.click(button="right")
            expect(other).to_have_attribute("aria-selected", "true")
            page.get_by_role("menuitem", name="清理任务").click()
            expect(page.locator("dialog")).to_contain_text("demo.wav")
            click("返回")
            other.click(button="right")
            page.keyboard.press("Escape")
            expect(page.get_by_role("menu")).to_have_count(0)
            page.locator("aside button").filter(has_text="独立翻译").click()
            expect(page.locator("tbody tr")).to_have_count(1)
            page.locator("tbody tr").first.click()
            click("编辑标签")
            click("清空标签")
            click("保存标签")
            expect(page.locator("tbody tr")).to_have_count(0)
            page.locator("aside button").filter(has_text="无标签").click()
            expect(page.locator("tbody tr")).to_have_count(1)
            page.locator("aside button").filter(has_text="全部标签").click()
            page.locator("aside button").filter(has_text="翻译任务").click()
            expect(page.locator("tbody tr")).to_have_count(2)
            page.locator("aside button").filter(has_text="转写任务").click()
            expect(page.locator("tbody tr")).to_have_count(1)
            page.locator("tbody tr").first.click()
            page.set_viewport_size({"width": 375, "height": 800})
            expect(page.locator("header strong small")).to_be_visible()
            expect(upstream).to_be_visible()
            assert page.locator("aside button").evaluate_all(
                "items=>items.every(el=>el.scrollWidth<=el.clientWidth)"
            )
            click("执行记录")
            click("收起")
            click("展开")
            for title in ["服务设置", "提交任务"]:
                click(title)
                if title == "服务设置":
                    click("服务配置")
                    for group in ["调度与存储", "转写默认值", "字幕翻译"]:
                        click(group)
                        assert page.locator("dialog .content").evaluate(
                            "el=>el.scrollWidth<=el.clientWidth"
                        )
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                )
                assert page.locator("dialog .content").evaluate(
                    "el=>el.scrollWidth<=el.clientWidth"
                )
                page.keyboard.press("Escape")
            search = page.get_by_label("搜索任务")
            search.fill("no-match")
            page.get_by_text("没有匹配的任务").wait_for()
            search.fill("demo")
            page.get_by_role("columnheader", name="名称").click()
            page.locator("tbody tr").first.click()
            click("任务详情")
            click("清理任务")
            click("返回")
            assert page.locator("tbody tr").count() == 1
            click("清理任务")
            click("确认清理任务")
            page.get_by_text("没有匹配的任务").wait_for()
            page.set_viewport_size({"width": 1280, "height": 720})
            search.fill("")
            page.locator("nav").get_by_text("提交任务").click()
            page.get_by_label("音频或视频").set_input_files(str(root / "demo.wav"))
            page.get_by_label("目标字幕").select_option("原文 + 译文")
            click("加入队列")
            row = page.locator("tbody tr[aria-selected=true]")
            expect(row.get_by_role("progressbar", name="转写")).to_have_attribute(
                "aria-valuenow", "100", timeout=12000
            )
            expect(row.get_by_role("progressbar", name="翻译")).to_have_attribute(
                "aria-valuenow", "100", timeout=12000
            )
            expect(page.get_by_text("已翻译字幕", exact=True)).to_be_visible()
            rows.first.click()
            page.keyboard.press("Control+a")
            expect(selected).to_have_count(3)
            click("清理任务")
            click("确认清理任务")
            expect(rows).to_have_count(0)
            click("调度管理")
            click("暂停调度")
            expect(page.locator("dialog h2").first).to_contain_text("暂停调度")
            page.keyboard.press("Escape")
            page.locator("nav").get_by_text("提交任务").click()
            page.get_by_label("音频或视频").set_input_files(
                [
                    {"name": name, "mimeType": "audio/wav", "buffer": wav()}
                    for name in ["a.wav", "b.wav"]
                ]
            )
            click("加入队列")
            expect(rows).to_have_count(2)
            rows.first.click(button="right")
            page.get_by_role("menuitem", name="暂停任务").click()
            expect(rows.first).to_contain_text("已暂停")
            rows.first.click(button="right")
            page.get_by_role("menuitem", name="恢复任务").click()
            expect(rows.first).not_to_contain_text("已暂停")
            click("调度管理")
            click("恢复调度")
            expect(page.locator("dialog h2").first).to_contain_text("正常调度")
            page.keyboard.press("Escape")
            expect(page.locator("tbody .badge.succeeded")).to_have_count(
                2, timeout=12000
            )
            rows.first.click(button="right")
            page.get_by_role("menuitem", name="修改参数重新提交").click()
            page.get_by_label("字幕格式").select_option("srt")
            click("加入队列")
            expect(rows).to_have_count(3)
            click("服务设置")
            click("Webhook")
            page.get_by_label("目标名称").fill("local")
            page.get_by_label("接收地址").fill("http://127.0.0.1:1/synthetic")
            page.get_by_label("签名密钥").fill("local-test-secret")
            click("保存目标")
            click("local · 停用")
            expect(page.get_by_label("签名密钥")).to_have_value("")
            page.keyboard.press("Escape")
            click("性能统计")
            expect(page.locator("dialog")).to_contain_text("平均转写速度")
            click("全部历史")
            expect(page.locator("dialog")).to_contain_text("峰值并发")
            page.keyboard.press("Escape")
            click("资源监控")
            expect(page.locator("dialog .chart")).to_have_count(3)
            click("近 6 小时")
            expect(page.locator("dialog")).to_contain_text("分钟均值")
            page.set_viewport_size({"width": 375, "height": 800})
            assert page.locator("dialog .content").evaluate(
                "el=>el.scrollWidth<=el.clientWidth"
            )
            page.keyboard.press("Escape")
            page.set_viewport_size({"width": 1280, "height": 720})
            page.locator("nav").get_by_text("提交任务").click()
            page.get_by_label("音频或视频").set_input_files(str(root / "demo.wav"))
            page.get_by_text("高级参数", exact=True).click()
            page.get_by_label("客户端标识", exact=True).fill("slow")
            click("加入队列")
            click("资源占用")
            expect(page.locator(".resourceDetail")).to_contain_text(
                "峰值内存", timeout=10000
            )
            expect(page.locator(".resourceDetail")).to_contain_text("累计 CPU 秒")
            rt = app.state.runtime
            rt.engine.local.status = lambda k: "ready"

            async def mock_load(*args):
                pass

            async def mock_generate(text):
                return "早上好"

            rt.local.ensure = mock_load
            rt.local.generate = mock_generate
            page.reload()
            click("服务设置")
            click("服务配置")
            click("字幕翻译")
            page.get_by_label("默认目标语言").select_option("chinese")
            builtin.locator("> summary").click()
            builtin.get_by_label("启用此服务").check()
            builtin.get_by_label("默认档位").select_option("speed")
            page.get_by_label("默认翻译服务").select_option("llama_cpp")
            save.click()
            expect(saved).to_be_visible()
            builtin.get_by_text("测试本地翻译").click()
            expect(page.get_by_text("llama_cpp 测试成功 · speed")).to_be_visible()
            page.keyboard.press("Escape")
            page.locator("nav").get_by_text("提交任务").click()
            click("字幕翻译")
            page.get_by_text("自定义翻译参数", exact=False).click()
            expect(page.get_by_label("翻译模型")).to_contain_text("速度优先")
            expect(page.locator(".film-context")).to_have_count(0)
            page.get_by_label("翻译模型").select_option("quality")
            page.get_by_label("字幕文件", exact=True).set_input_files(
                {
                    "name": "synthetic.srt",
                    "mimeType": "text/plain",
                    "buffer": "1\n00:00:01,000 --> 00:00:03,000\nおはよう".encode(),
                }
            )
            click("加入队列")
            page.locator("tbody tr[aria-selected=true] .badge.succeeded").wait_for()
            expect(
                page.get_by_text("Hy-MT3-7B-Q4_K_M", exact=False).first
            ).to_be_visible()
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
