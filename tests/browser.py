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
    server = uvicorn.Server(
        uvicorn.Config(create_app(cfg, Fake(cfg)), log_level="warning")
    )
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
            expect(page.locator("details[data-provider]")).to_have_count(9)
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
            expect(page.get_by_role("columnheader", name="已耗时")).to_be_visible()
            with page.expect_download() as info:
                page.get_by_text("original.ja.srt", exact=False).click()
            assert "hello" in info.value.path().read_text()
            click("追加翻译")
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
            page.get_by_role("columnheader", name="文件名").click()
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
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
