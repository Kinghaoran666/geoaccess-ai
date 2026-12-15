# -*- coding: utf-8 -*-
"""把当前工作目录的站点文件同步到 GitHub 仓库（Contents API 逐文件 PUT）。

用法：GH_TOKEN=xxx python scripts/deploy_github.py
说明：只同步运行站点所需文件（不含 docs/、data/llm_config.json、tools/）。
      Render 侧的 GitHub webhook 未建立（仓库 hooks 为空），push 本身不会触发重建，
      所以推送成功后本脚本会调用 Render 的 Deploy Hook（环境变量 RENDER_DEPLOY_HOOK
      或本地文件 .render_hook）主动发起一次部署，域名不变。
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
    "scripts/check_kpi.py",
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


def trigger_render():
    """推送完成后调用 Render Deploy Hook，让公网服务立即用新代码重建。"""
    hook = os.environ.get("RENDER_DEPLOY_HOOK", "").strip()
    if not hook:
        path = os.path.join(ROOT, ".render_hook")
        if os.path.exists(path):
            hook = open(path, encoding="utf-8").read().strip()
    if not hook:
        print("未配置 RENDER_DEPLOY_HOOK / .render_hook，跳过自动部署；请到 Render 手动 Deploy")
        return
    req = urllib.request.Request(hook, data=b"{}", method="POST", headers={
        "Content-Type": "application/json",
        "User-Agent": "geoaccess-deploy",
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8", "ignore")
            deploy_id = ""
            try:
                deploy_id = json.loads(body).get("deploy", {}).get("id", "")
            except Exception:
                pass
            print("已触发 Render 部署 %s %s" % (resp.status, deploy_id))
            print("进度：https://dashboard.render.com/web/srv-dcgeatafngtc73e353a0/deploys")
    except Exception as exc:  # 部署触发失败不影响代码已推送的事实
        print("触发 Render 部署失败：%s（可到控制台手动 Deploy）" % exc)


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
    if "--no-deploy" not in sys.argv:
        trigger_render()


if __name__ == "__main__":
    main()
