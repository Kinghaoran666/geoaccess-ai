# -*- coding: utf-8 -*-
"""检查首屏 KPI 是否真的被数据填满（防止冷启动超时后一直显示“—”）。

用法：python scripts/check_kpi.py [端口，默认 5003]
输出：控制台打印四项 KPI 文本 + 是否出现过错误提示；截图 docs/_kpi_check.png
"""
import os
import sys

from playwright.sync_api import sync_playwright

PORT = sys.argv[1] if len(sys.argv) > 1 else "5003"
BASE = "http://127.0.0.1:%s" % PORT
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_page(viewport={"width": 1680, "height": 960})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE, wait_until="commit", timeout=120000)
    # 等四个 KPI 全部离开占位符“—”
    page.wait_for_function(
        "['#kpiCoverage','#kpiPop','#kpiGap','#kpiHot'].every("
        "s => { const t = document.querySelector(s).textContent.trim(); return t && t !== '—'; })",
        timeout=90000,
    )
    page.wait_for_timeout(1500)
    page.screenshot(path=os.path.join(DOCS, "_kpi_check.png"))
    for sel in ("#kpiCoverage", "#kpiCoverageFoot", "#kpiPop", "#kpiPopFoot",
                "#kpiGap", "#kpiGapFoot", "#kpiHot"):
        print(sel, "=", page.inner_text(sel).replace("\n", " "))
    print("errors:", errors or "none")
    browser.close()
