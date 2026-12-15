# -*- coding: utf-8 -*-
"""用新数据跑一遍分析，打印关键数字（不启服务）。"""
import json, os, sys
ROOT = r"C:\Users\LEGION\Doubao\chats\2026-11-24\new-chat\GeoAccess-AI"
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from core.analysis import AnalysisEngine, CATEGORIES
from core.geo import load_districts

cfg = json.load(open("data/city_config.json", encoding="utf-8"))
districts = load_districts("data/lianyungang_districts.geojson")
fac = json.load(open("data/facilities.json", encoding="utf-8"))["items"]

eng = AnalysisEngine(districts, fac, cfg)
r = eng.run("all", None, None)
cov = r["coverage"]
print("设施", r["facility_total"])
print("面积覆盖率 %.2f%%  人口覆盖率 %.2f%%" % (cov["ratio"] * 100, cov["pop_ratio"] * 100))
print("覆盖面积 %.1f km² / 总 %.1f km²" % (cov["covered_area"], cov["total_area"]))
print("覆盖人口 %.1f 万 / 总 %.1f 万" % (cov["covered_pop"], cov["total_pop"]))
print("盲区 %.1f km² 占 %.1f%%  片数 %d  最大片 %.1f km²" % (
    cov["uncovered_area"], 100 - cov["ratio"] * 100,
    len(r["gaps"]["patches"]) if isinstance(r["gaps"], dict) else -1,
    max([g["area"] for g in r["gaps"]["patches"]]) if isinstance(r["gaps"], dict) and r["gaps"]["patches"] else 0))
print("\n分区：")
for d in sorted(r["districts"], key=lambda x: -x["ratio"]):
    print("  %-4s 面积 %5.1f%%  人口 %5.1f%%  (%d 个设施)" % (
        d["name"], d["ratio"] * 100, d.get("pop_ratio", 0) * 100, d.get("count", 0)))
print("\n分类别：")
for c in CATEGORIES:
    s = eng.run(c, None, None)
    cc = s["coverage"]
    print("  %-5s 面积 %5.2f%%  人口 %5.2f%%  设施 %d" % (
        c, cc["ratio"] * 100, cc["pop_ratio"] * 100, s["meta"]["facility_count"]))
print("\n热点格网", len(r["hotspots"]["cells"]) if isinstance(r["hotspots"], dict) and "cells" in r["hotspots"] else r["hotspots"])
print("聚类", r["clusters"])

