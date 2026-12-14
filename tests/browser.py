"""Run after building web, from the project root."""

import os
import socket
import tempfile
import threading
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright
from test_service import Fake, create_app, settings, wav

os.environ["HEADLESS_API_KEY"] = "browser-test"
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
            page.get_by_label("服务访问密钥").fill("browser-test")
            page.get_by_text("连接服务").click()
            page.get_by_text("服务已就绪", exact=False).wait_for()
            page.get_by_text("＋ 提交任务").click()
            page.get_by_label("路径").fill(str(root / "inputs" / "demo.wav"))
            page.get_by_text("加入队列").click()
            page.locator(".badge.succeeded").wait_for()
            with page.expect_download() as info:
                page.get_by_text("original.srt", exact=False).click()
            assert "hello" in info.value.path().read_text()
            page.set_viewport_size({"width": 375, "height": 800})
            for title in ["任务列表", "服务设置", "概览"]:
                page.get_by_role("button", name=title, exact=True).click()
                page.wait_for_timeout(350)
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= innerWidth"
                ), title
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
