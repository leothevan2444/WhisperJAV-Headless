"""Run after building web, from the project root."""

import socket
import tempfile
import threading
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright
from test_service import Fake, create_app, settings, wav

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cfg = settings()
    cfg.storage.data_dir = root / "data"
    cfg.storage.models_dir = root / "models"
    cfg.storage.allowed_input_roots = [root / "inputs"]
    (root / "inputs").mkdir()
    (root / "inputs" / "demo.wav").write_bytes(wav())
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
            docs = browser.new_page()
            docs.goto(page.url + "docs")
            docs.locator(".swagger-ui .opblock").first.wait_for(timeout=12000)
            assert docs.locator(".swagger-ui .opblock").count() >= 15
            docs.locator('a[href="/docs/tasks"]').first.wait_for()
            docs.close()

            def click(name):
                page.get_by_role("button", name=name, exact=True).click()

            def fill(name):
                page.get_by_label(name, exact=True).fill("test password")

            def reveal():
                click("显示")
                value = page.get_by_label("API Key", exact=True).input_value()
                click("隐藏")
                return value

            click("服务设置")
            click("启用鉴权")
            fill("新 Web 密码")
            fill("确认 Web 密码")
            click("确认启用鉴权")
            old = reveal()
            click("关闭窗口")
            click("退出")
            fill("Web 访问密码")
            click("登录")
            click("服务设置")
            assert reveal() == old
            click("重新生成 API Key")
            fill("当前 Web 密码")
            click("确认重新生成 API Key")
            assert reveal() != old
            click("关闭鉴权")
            fill("当前 Web 密码")
            click("确认关闭鉴权")
            page.get_by_text("启用鉴权", exact=True).wait_for()
            click("ASR 引擎选项")
            page.keyboard.press("Escape")
            page.get_by_text("服务已就绪", exact=False).wait_for()
            page.locator("nav").get_by_text("提交任务").click()
            page.get_by_label("路径").fill(str(root / "inputs" / "demo.wav"))
            page.get_by_text("加入队列").click()
            page.locator(".badge.succeeded").wait_for()
            with page.expect_download() as info:
                page.get_by_text("original.srt", exact=False).click()
            assert "hello" in info.value.path().read_text()
            page.set_viewport_size({"width": 375, "height": 800})
            assert page.locator("aside button").evaluate_all(
                "items=>items.every(el=>el.scrollWidth<=el.clientWidth)"
            )
            click("执行记录")
            click("收起")
            click("展开")
            for title in ["服务设置", "提交任务"]:
                click(title)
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
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
