# -*- coding: utf-8 -*-
"""高德 POI 抓取（按分类码精确检索，避免关键词模糊匹配污染）。
用法：python scripts/fetch_amap_facilities.py <AMAP_WEB_KEY>
输出：docs/_amap_raw.json
"""
import json, os, sys, time
from collections import Counter
import urllib.parse, urllib.request

ROOT = r"C:\Users\LEGION\Doubao\chats\2026-11-24\new-chat\GeoAccess-AI"
DISTRICTS = {
    "连云区": "320703", "海州区": "320706", "赣榆区": "320707",
    "东海县": "320722", "灌云县": "320723", "灌南县": "320724",
}

# (查询分类码, 类别, 子类型, 半径, 等级)
TYPES = [
    ("090100", "医疗卫生", "综合医院", 3000, "市级"),
    ("090200", "医疗卫生", "专科医院", 2500, "市级"),
    ("090300", "医疗卫生", "社区卫生服务中心", 1000, "社区级"),
    ("141202", "基础教育", "中学", 1500, "社区级"),
    ("141203", "基础教育", "小学", 1000, "社区级"),
    ("140500", "文化服务", "公共图书馆", 2500, "市级"),
    ("140400", "文化服务", "文化活动站", 1200, "社区级"),
    ("140100", "文化服务", "文化活动站", 1200, "社区级"),
    ("140200", "文化服务", "文化活动站", 1200, "社区级"),
    ("080101", "体育健身", "体育中心", 2500, "市级"),
    ("080102", "体育健身", "体育中心", 2500, "市级"),
    ("080103", "体育健身", "体育中心", 2500, "市级"),
    ("080104", "体育健身", "全民健身点", 1000, "社区级"),
    ("080100", "体育健身", "全民健身点", 1000, "社区级"),
    ("110101", "公园绿地", "社区公园", 800, "社区级"),
    ("110102", "公园绿地", "综合公园", 2000, "市级"),
    ("110103", "公园绿地", "综合公园", 2000, "市级"),
    ("110105", "公园绿地", "社区公园", 800, "社区级"),
]


def http_json(url):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "geoaccess-coursework/1.0")
    for i in range(6):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                d = json.loads(r.read().decode("utf-8"))
            if str(d.get("status")) == "1":
                return d
            inf = d.get("info", "")
            print("  api:", inf, d.get("infocode"), file=sys.stderr)
            time.sleep(2 + 2 * i)
        except Exception as e:
            print("  net:", type(e).__name__, e, file=sys.stderr)
            time.sleep(2 + i)
    return {"pois": []}


def main():
    if len(sys.argv) < 2:
        print("用法：python scripts/fetch_amap_facilities.py <AMAP_WEB_KEY>")
        return 1
    key = sys.argv[1].strip()
    rows, seen = [], set()
    calls = 0
    for code, cat, sub, rad, lvl in TYPES:
        for dname, adcode in DISTRICTS.items():
            page = 1
            while page <= 40:
                q = urllib.parse.urlencode({
                    "key": key, "types": code, "city": adcode, "citylimit": "true",
                    "offset": 25, "page": page, "extensions": "base", "output": "JSON",
                })
                d = http_json("https://restapi.amap.com/v3/place/text?" + q)
                calls += 1
                pois = d.get("pois") or []
                if not pois:
                    break
                for p in pois:
                    pid = p.get("id")
                    if not pid or pid in seen:
                        continue
                    loc = (p.get("location") or "").split(",")
                    if len(loc) != 2:
                        continue
                    seen.add(pid)
                    name = (p.get("name") or "").strip()
                    s, r, l = sub, rad, lvl
                    if code == "110101" and any(k in name for k in ("综合", "森林", "湿地", "国家", "地质", "风景区")):
                        s, r, l = "综合公园", 2000, "市级"
                    rows.append({
                        "name": name, "category": cat, "sub_type": s, "level": l,
                        "district": dname,
                        "lon": round(float(loc[0]), 6), "lat": round(float(loc[1]), 6),
                        "typecode": p.get("typecode", ""), "amap_id": pid,
                        "address": p.get("address", ""),
                    })
                if len(pois) < 25:
                    break
                page += 1
                time.sleep(0.25)
            time.sleep(0.15)

    names = list(DISTRICTS.keys())
    print("\n调用 %d 次，去重 %d 条" % (calls, len(rows)))
    print("\n=== 区县 × 类别 ===")
    print("        " + "  ".join("%-6s" % n for n in names))
    for cat in ["医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]:
        print("%-4s  " % cat[:2] + "  ".join(
            "%-6d" % sum(1 for r in rows if r["category"] == cat and r["district"] == n) for n in names))
    print("\n=== 子类型 ===")
    for k, v in sorted(Counter(r["sub_type"] for r in rows).items()):
        print(" %-12s %d" % (k, v))
    out = os.path.join(ROOT, "docs", "_amap_raw.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    print("\n已保存", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
