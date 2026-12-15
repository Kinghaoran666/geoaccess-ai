# -*- coding: utf-8 -*-
"""冷启动遮罩与首屏自检：打开页面，先截遮罩，等连通后再截正常界面。

用法：python scripts/shoot_boot.py          # 需要先启动 serve.py（PORT 默认 5002）
输出：docs/ui-00-boot.png（遮罩）、docs/_boot_after.png（连通后）
同时把浏览器 console 的报错打印出来，便于发现前端语法问题。
"""
import os
import sys

from playwright.sync_api import sync_playwright

PORT = os.environ.get("PORT", "5002")
BASE = "http://127.0.0.1:%s" % PORT
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1680, "height": 960})
    errors = []
    page.on("console", lambda m: errors.append("[console.%s] %s" % (m.type, m.text)) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append("[pageerror] %s" % e))
    page.goto(BASE, wait_until="commit")
    page.wait_for_timeout(600)
    page.screenshot(path=os.path.join(DOCS, "ui-00-boot.png"))
    # 等遮罩消失（连通）
    try:
        page.wait_for_selector("#bootVeil.hidden", timeout=30000)
        print("boot veil gone OK")
    except Exception as exc:
        print("boot veil still visible:", exc)
    page.wait_for_timeout(3500)
    page.screenshot(path=os.path.join(DOCS, "_boot_after.png"))
    print("facility pill:", page.inner_text("#pillFacility"))
    print("errors:", errors or "none")
    browser.close()
