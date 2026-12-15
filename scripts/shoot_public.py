# -*- coding: utf-8 -*-
"""对公网地址截图，验证部署后的首屏（含冷启动遮罩与主界面）。

用法：python scripts/shoot_public.py
输出：docs/ui-12-public.png（公网首屏）、docs/_public_boot.png（唤醒瞬间，若抓到）
"""
import os

from playwright.sync_api import sync_playwright

BASE = "https://geoaccess-ai.onrender.com"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1680, "height": 960})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE, wait_until="commit", timeout=120000)
    page.wait_for_timeout(1500)
    page.screenshot(path=os.path.join(DOCS, "_public_boot.png"))
    page.wait_for_function("document.querySelector('#bootVeil').classList.contains('hidden')", timeout=150000)
    # 免费实例刚唤醒时首帧分析可能要十几秒，等 KPI 真正填上再截图，避免留下面板全是“—”的图
    page.wait_for_function(
        "['#kpiCoverage','#kpiPop','#kpiGap','#kpiHot'].every("
        "s => { const t = document.querySelector(s).textContent.trim(); return t && t !== '—'; })",
        timeout=150000,
    )
    page.wait_for_timeout(2000)
    page.screenshot(path=os.path.join(DOCS, "ui-12-public.png"))
    print("facility:", page.inner_text("#pillFacility"), "| service:", page.inner_text("#pillService"))
    print("kpi:", page.inner_text("#kpiCoverage"), page.inner_text("#kpiPop"), page.inner_text("#kpiGapFoot"))
    print("errors:", errors or "none")
    browser.close()
