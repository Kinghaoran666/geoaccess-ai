# -*- coding: utf-8 -*-
"""把当前工作目录的站点文件同步到 GitHub 仓库（Contents API 逐文件 PUT）。

用法：TOKEN=xxx python scripts/_deploy.py
说明：只同步运行站点所需文件（不含 docs/、data/llm_config.json、tools/）；
      Render 会在 push 后自动重建，域名不变。
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request

TOKEN = os.environ.get("GH_TOKEN", "")
REPO = "Kinghaoran666/geoaccess-ai"
BRANCH = "main"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FILES = [
    "app.py",
    "serve.py",
    "requirements.txt",
    "Procfile",
    "render.yaml",
    ".gitignore",
    "README.md",
    "core/__init__.py",
    "core/geo.py",
    "core/analysis.py",
    "core/store.py",
    "core/nlu.py",
    "core/llm.py",
    "core/agent.py",
    "core/external.py",
    "data/city_config.json",
    "data/facilities.json",
    "data/lianyungang_districts.geojson",
    "templates/index.html",
    "static/css/app.css",
    "static/js/app.js",
    "static/vendor/leaflet.css",
    "static/vendor/leaflet.js",
    "static/vendor/echarts.min.js",
    "scripts/quick_stats.py",
    "scripts/selftest.py",
    "scripts/build_facilities_amap.py",
    "scripts/fetch_amap_facilities.py",
    "scripts/shoot_boot.py",
    "scripts/shoot_public.py",
    "scripts/deploy_github.py",
    "scripts/check_comments.py",
]


def call(method, url, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + TOKEN,
        "Accept": "application/vnd.github+json",
        "User-Agent": "geoaccess-deploy",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "ignore")
        return exc.code, {"raw": body[:300]}


def main():
    if not TOKEN:
        sys.exit("缺少 GH_TOKEN 环境变量")
    api = "https://api.github.com/repos/%s/contents/" % REPO
    ok = 0
    for rel in FILES:
        path = os.path.join(ROOT, rel.replace("/", os.sep))
        if not os.path.exists(path):
            print("跳过（本地不存在）", rel)
            continue
        content = base64.b64encode(open(path, "rb").read()).decode("ascii")
        status, info = call("GET", api + rel + "?ref=" + BRANCH)
        sha = info.get("sha") if status == 200 else None
        payload = {"message": "更新：" + rel, "content": content, "branch": BRANCH}
        if sha:
            payload["sha"] = sha
        status, info = call("PUT", api + rel, payload)
        if status in (200, 201):
            ok += 1
            print("OK  %-42s %s" % (rel, info.get("commit", {}).get("sha", "")[:8]))
        else:
            print("FAIL %-41s %s %s" % (rel, status, info))
            sys.exit(1)
    print("完成：%d 个文件已提交到 %s" % (ok, REPO))


if __name__ == "__main__":
    main()
