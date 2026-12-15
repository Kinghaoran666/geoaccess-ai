# -*- coding: utf-8 -*-
"""
接口自检脚本
============
用于验证服务端的各个接口（含异常分支）是否按约定返回，
既可以作为开发期回归测试，也可以作为课程演示时的“功能自检”。

用法：
    python serve.py            # 先启动服务
    python scripts/selftest.py # 另开一个终端执行

说明：本脚本只依赖标准库 urllib，避免给项目增加额外依赖。
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:%s" % os.environ.get("PORT", "5000")

OK = []
FAIL = []


def get(path, expect=200, label=None, timeout=20):
    # 路径中的中文按 URL 规范转义（safe 保留已有的 %XX 与分隔符，避免二次编码）
    # timeout 可按接口放宽：大模型成文类接口（报告、问答）单次通常 10~40 秒
    url = BASE + urllib.parse.quote(path, safe="/?&=:,%")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            code = resp.status
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        code = e.code
    except Exception as e:  # 连接失败等
        FAIL.append("%s 连接失败：%s" % (label or path, e))
        return None
    if code != expect:
        FAIL.append("%s 期望 %d 实际 %d：%s" % (label or path, expect, code, body[:120]))
        return None
    try:
        data = json.loads(body)
    except ValueError:
        data = body
    OK.append(label or path)
    return data


def post(path, payload, expect=200, label=None):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            code, body = resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read().decode("utf-8")
    except Exception as e:
        FAIL.append("%s 连接失败：%s" % (label or path, e))
        return None
    if code != expect:
        FAIL.append("%s 期望 %d 实际 %d：%s" % (label or path, expect, code, body[:120]))
        return None
    OK.append(label or path)
    return json.loads(body)


def main():
    # 1. 基础与元信息
    health = get("/api/health", label="健康检查")
    if health:
        assert health["status"] == "ok"
        print("  城市=%s 设施=%d" % (health["city"], health["facility_total"]))
    meta = get("/api/meta", label="元信息")
    if meta:
        print("  类别=%d 区县=%d 数据快照=%s 设施=%d" % (
            len(meta["categories"]), len(meta["districts"]),
            meta.get("data_snapshot", "—"), meta.get("facility_total", 0)))
        assert len(meta["districts"]) == 6

    # 2. 图层与服务发布
    gj = get("/api/layers/districts", label="区划图层")
    if gj:
        assert gj["type"] == "FeatureCollection" and len(gj["features"]) == 6
    svc = get("/api/services", label="服务目录")
    if svc:
        print("  已发布服务 %d 项" % svc["count"])
        assert svc["count"] >= 4
    fgj = get("/api/services/facilities.geojson?bbox=119.0,34.5,119.4,34.8&category=医疗卫生",
              label="设施 GeoJSON 服务")
    if fgj:
        assert fgj["numberReturned"] >= 1
        print("  bbox 内医疗设施=%d" % fgj["numberReturned"])
    cgj = get("/api/services/coverage.geojson?category=基础教育&radius=1200",
              label="覆盖格网服务")
    if cgj:
        assert len(cgj["features"]) > 100
        print("  覆盖格网要素=%d" % len(cgj["features"]))
    get("/api/services/districts.geojson", label="区划 GeoJSON 服务")

    # 3. 检索与分页
    r = get("/api/facilities?page=1&page_size=20", label="检索-全量")
    if r:
        assert r["total"] == health["facility_total"] and len(r["items"]) == 20
        assert r["pages"] >= 20
        print("  总量=%d 页数=%d" % (r["total"], r["pages"]))
    r = get("/api/facilities?keyword=" + urllib.parse.quote("小学") + "&page=3&page_size=10",
            label="检索-关键词+分页")
    if r:
        assert r["page"] == 3 and len(r["items"]) <= 10
        print("  关键词“小学”命中=%d 第3页=%d条" % (r["total"], len(r["items"])))
    r = get("/api/facilities?district=" + urllib.parse.quote("海州区") + "&category="
            + urllib.parse.quote("医疗卫生") + "&level=市级", label="检索-多条件")
    if r:
        print("  海州区市级医疗=%d" % r["total"])
        assert all(i["district"] == "海州区" and i["category"] == "医疗卫生" and i["level"] == "市级"
                   for i in r["items"])
    # 越界页码应自动收敛到最后一页，而不是报错
    r = get("/api/facilities?page=999&page_size=20", label="检索-超界页码")
    if r:
        assert r["page"] == r["pages"]

    # 4. 分析接口
    a = get("/api/analysis?category=all", label="分析-默认")
    if a:
        print("  覆盖率=%.1f%% 人口覆盖率=%.1f%% 盲区=%.0f km² 热点=%d" % (
            a["coverage"]["ratio"] * 100, a["coverage"]["pop_ratio"] * 100,
            a["gaps"]["area"], a["hotspots"]["hot_cells"]))
        assert 0 < a["coverage"]["ratio"] <= 1
        assert len(a["districts"]) == 6
        # 半径敏感性必须有 6 档，且随半径放宽单调不减
        sens = a["sensitivity"]
        assert len(sens) == 6, sens
        assert all(sens[i]["ratio"] <= sens[i + 1]["ratio"] + 1e-9 for i in range(5))
        print("  半径敏感性=%s" % " → ".join("%dm:%.1f%%" % (p["radius"], p["ratio"] * 100) for p in sens[:3]))
    a2 = get("/api/analysis?category=" + urllib.parse.quote("医疗卫生") + "&radius=1500",
             label="分析-单类别+统一半径")
    if a2:
        assert a2["coverage"]["radii"]["policy"] == "uniform"
        print("  医疗统一半径1500m 覆盖率=%.1f%%" % (a2["coverage"]["ratio"] * 100))

    # 4b. 身边设施：五类分组、步行圈判定、研究区外与缺参异常
    nb = get("/api/nearby?lon=119.16&lat=34.60", label="身边设施-海州区中心")
    if nb:
        assert len(nb["groups"]) == 5
        assert nb["loc"]["district"] == "海州区"
        assert all(g["nearest"] >= 0 or g["total"] == 0 for g in nb["groups"])
        print("  步行圈内已覆盖 %d/5 类，缺失：%s" % (
            nb["summary"]["ok_count"], "、".join(nb["summary"]["missing"]) or "无"))
    err = get("/api/nearby?lon=117.9&lat=34.6", expect=400, label="异常-坐标出研究区")
    if err:
        print("  区外提示：%s" % err["error"]["message"])
    err = get("/api/nearby?lat=34.6", expect=400, label="异常-缺经度")

    # 4c. 供需平衡：6 个区县、每万人设施数>0、达标率在 0~1 之间且按达标率降序
    sp = get("/api/supply", label="供需-15 分钟达标率")
    if sp:
        assert len(sp["districts"]) == 6
        assert all(0 <= d["pop_ratio"] <= 1 and d["per_wan"] > 0 for d in sp["districts"])
        assert all(sp["districts"][i]["pop_ratio"] >= sp["districts"][i + 1]["pop_ratio"] for i in range(5))
        print("  全市步行 1km 达标率=%.1f%% 每万人=%.2f 处 最低=%s %.1f%%" % (
            sp["city"]["pop_ratio"] * 100, sp["city"]["per_wan"],
            sp["districts"][-1]["name"], sp["districts"][-1]["pop_ratio"] * 100))

    # 4d. 补点选址：Top-k 逐次收益递减、累计覆盖率单调不减
    st = get("/api/siting?k=5&radius=1000", label="补点-贪心最大覆盖")
    if st:
        assert 1 <= len(st["picks"]) <= 5
        assert st["after"]["pop_ratio"] >= st["before"]["pop_ratio"]
        print("  补 %d 处：人口覆盖率 %.1f%% → %.1f%%（+%.1f 万人）" % (
            len(st["picks"]), st["before"]["pop_ratio"] * 100,
            st["after"]["pop_ratio"] * 100, st["gain_pop"]))
    err = get("/api/siting?k=99", expect=400, label="异常-补点数越界")

    # 5. 异常参数必须返回 400 且带可读信息
    err = get("/api/analysis?category=火星设施", expect=400, label="异常-非法类别")
    if err:
        assert "error" in err and err["error"]["code"] == 400
        print("  非法类别提示：%s" % err["error"]["message"])
    err = get("/api/analysis?category=医疗卫生&radius=99999", expect=400, label="异常-半径越界")
    if err:
        print("  半径越界提示：%s" % err["error"]["message"])
    err = get("/api/facilities?page_size=500", expect=400, label="异常-分页超限")
    if err:
        print("  分页超限提示：%s" % err["error"]["message"])
    err = get("/api/facilities?district=不存在区", expect=400, label="异常-非法区县")
    if err:
        print("  非法区县提示：%s" % err["error"]["message"])
    get("/api/not-exist", expect=404, label="异常-接口不存在")

    # 6. AI 问答：覆盖各类意图
    questions = [
        "哪个区覆盖最差？",
        "还有哪些覆盖盲区？",
        "医疗设施热点集中在哪里？",
        "半径设多大合适？",
        "海州区有多少个医院？",
        "帮我找图书馆",
        "应该怎么优化布点？",
        "你能做什么？",
    ]
    for q in questions:
        res = post("/api/ai/chat", {"question": q}, label="问答：" + q)
        if res:
            assert res["answer"] and len(res["answer"]) > 20
            print("  [%s] %s" % (res["intent"], q))
    # 空问题应给出引导而不是报错
    res = post("/api/ai/chat", {"question": ""}, label="问答-空问题")
    if res:
        assert res["intent"] == "empty"

    # 7. 研判报告
    rep = get("/api/ai/report?category=all", label="研判报告", timeout=120)
    if rep:
        assert len(rep["sections"]) == 6
        print("  报告段落=%d 结论=%s" % (len(rep["sections"]), rep["headline"]))
    rep2 = get("/api/ai/report?category=" + urllib.parse.quote("公园绿地") + "&radius=2000",
               label="研判报告-单类别", timeout=120)
    if rep2:
        assert len(rep2["sections"]) == 6

    # 8. 大模型与外部地理信息服务
    st = get("/api/llm/status", label="大模型状态")
    if st:
        print("  运行模式=%s 供应商=%s 模型=%s" % (st["mode"], st["provider"], st["model"] or "未配置"))
        assert st["mode"] in ("llm", "offline")
    chat_res = post("/api/ai/chat", {"question": "哪个区覆盖最差？"},
                    label="问答-模式标记")
    if chat_res:
        assert chat_res["mode"] in ("llm", "offline")
        print("  问答模式=%s" % chat_res["mode"])
    if rep:
        assert rep.get("mode") in ("llm", "offline")
    calls = get("/api/ext/calls?limit=5", label="外部调用日志")
    if calls:
        assert "calls" in calls
    geo = get("/api/geo/geocode?q=" + urllib.parse.quote("海州区朝阳东路") + "&limit=3",
              label="外部API-地理编码(Nominatim)")
    if geo:
        assert geo["count"] >= 1 and geo["items"][0]["lon"] > 117
        print("  地址解析：%s (%.5f, %.5f)" % (geo["items"][0]["name"],
                                          geo["items"][0]["lon"], geo["items"][0]["lat"]))
    rte = get("/api/geo/route?from=119.16,34.60&to=119.22,34.65", label="外部API-路网(OSRM)")
    if rte:
        assert rte["distance_km"] > 0
        print("  路网驾车：%.2f km / %.1f min" % (rte["distance_km"], rte["duration_min"]))

    print("\n通过 %d 项" % len(OK))
    if FAIL:
        print("失败 %d 项：" % len(FAIL))
        for f in FAIL:
            print("  -", f)
        sys.exit(1)
    print("全部接口自检通过。")


if __name__ == "__main__":
    main()
