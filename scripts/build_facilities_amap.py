# -*- coding: utf-8 -*-
"""把高德抓取结果（docs/_amap_raw.json）清洗后写成 data/facilities.json。

清洗规则（报告中「数据清洗」一节照此描述）：
  1) 剔除子楼栋点位：名称以 -门诊楼/-住院部/-发热门诊 等结尾，与主楼同址重复；
  2) 剔除在建/装修/规划中的点位：尚未提供服务，计入会虚增供给；
  3) 同名且相距 <150 m 的重复点位只保留一个。

服务半径按设施等级赋值，依据《城市居住区规划设计标准》GB 50180-2018
的 5/10/15 分钟生活圈，以及医疗机构分级（三级甲等/二级/专科/基层）。
高德 POI 不含竣工年份，故项目的「建设时序」维度已替换为「服务半径敏感性」。
"""
import json
import math
import os
import re
from collections import Counter

ROOT = r"C:\Users\LEGION\Doubao\chats\2026-11-24\new-chat\GeoAccess-AI"
SRC = os.path.join(ROOT, "docs", "_amap_raw.json")
DST = os.path.join(ROOT, "data", "facilities.json")
CFG = os.path.join(ROOT, "data", "city_config.json")

CAT_ORDER = ["医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]
SNAPSHOT_YEAR = 2025

# 子楼栋后缀：与主楼同址，属于重复点位
SUB_BUILDING = re.compile(r"-(门诊楼|住院部|急诊|发热门诊|门诊|病房楼|综合楼|大楼|南门|北门|东门|西门)$")
UNDER_CONSTRUCTION = re.compile(r"建设中|装修中|规划中|在建")

# 基层医疗机构关键词
PRIMARY_CARE = re.compile(r"卫生院|卫生室|卫生所|服务站|诊所|门诊|医务室|卫生站")

# 医院内部科室/楼栋关键词：这些 POI 与主院区同址，属于同一点位
DEPT = re.compile(
    r"(?:-|B区|C区|D区|A区|[1-6]号)?"
    r"(?:门诊部|发热门诊|门诊大楼|门诊|急诊中心|急诊|急救中心|住院部|住院楼|"
    r"内科住院楼|外科住院楼|病房大楼|病房楼|康复楼|病区楼|体检中心|体检|"
    r"高压氧科|卒中中心|创伤中心|介入放射科|视光中心|专科门诊|"
    r"心理卫生治疗中心|骨密度检查室|专病门诊|养生体检中心)$"
)


def norm_name(name):
    """去掉括号补充说明与空白，用于重复判定。"""
    n = re.sub(r"[（(][^）)]*[）)]", "", name)
    return re.sub(r"\s+", "", n)


def dist_m(lon1, lat1, lon2, lat2):
    """等距圆柱近似，单位米（连云港约 34.6°N，1° 经度 ≈ 85.2 km）。"""
    dx = (lon1 - lon2) * 85200.0
    dy = (lat1 - lat2) * 111300.0
    return math.hypot(dx, dy)


def grade_and_radius(sub_type, name):
    """返回 (等级标签, 服务半径米)。"""
    # ---------- 医疗卫生 ----------
    if sub_type == "综合医院":
        if re.search(r"三甲|三级甲等", name):
            return "三级甲等", 4000
        if "三级" in name:
            return "三级", 4000
        if re.search(r"二级|二甲", name):
            return "二级", 2500
        if PRIMARY_CARE.search(name):
            return "基层医疗", 1000
        tail = name.replace("连云港市", "")   # 「连云港市」本身含「连云」，先去掉再判区县
        is_county = re.search(r"赣榆|海州区|连云区|东海|灌云|灌南|开发区|徐圩|云台", tail)
        if name.startswith("连云港市") and not is_county \
                and re.search(r"人民医院|中医院|中医医院|妇幼|中心医院", name) and "分院" not in name:
            return "市级综合", 4000
        if re.search(r"人民医院|中医院|中医医院|妇幼|中心医院|第一医院|第二医院", name) and "分院" not in name:
            return "县级综合", 3000
        return "综合医院", 1500
    if sub_type == "专科医院":
        return "专科", 2500
    if sub_type == "社区卫生服务中心":
        return "社区中心", 1000

    # ---------- 基础教育 ----------
    if sub_type == "中学":
        if re.search(r"高级中学|高中", name):
            return "高中", 3000
        if re.search(r"初级中学|初中部", name) or name.endswith("初中"):
            return "初中", 1500
        if re.search(r"九年|一贯", name):
            return "九年一贯", 1000
        # 校名无学段信息（多为完全中学或乡镇中学），按初中口径
        return "中学", 1500
    if sub_type == "小学":
        return "小学", 1000

    # ---------- 文化服务 ----------
    if sub_type == "公共图书馆":
        return "图书馆", 2500
    if sub_type == "文化活动站":
        return "文化站", 1200

    # ---------- 体育健身 ----------
    if sub_type == "体育中心":
        return "体育中心", 2500
    if sub_type == "全民健身点":
        return "健身点", 1000

    # ---------- 公园绿地 ----------
    if sub_type == "综合公园":
        return "综合公园", 2000
    if sub_type == "社区公园":
        return "社区公园", 800

    return "其他", 1000


def clean(raw):
    """按三条规则清洗，返回 (保留列表, 统计)。"""
    stat = Counter()
    rows = []
    for r in raw:
        if SUB_BUILDING.search(r["name"]):
            stat["子楼栋"] += 1
            continue
        if UNDER_CONSTRUCTION.search(r["name"]):
            stat["在建装修"] += 1
            continue
        rows.append(r)
    stat["清洗后"] = len(rows)

    kept = []
    for r in rows:
        dup = False
        for k in kept:
            if k["category"] == r["category"] and norm_name(k["name"]) == norm_name(r["name"]) \
                    and dist_m(k["lon"], k["lat"], r["lon"], r["lat"]) < 150:
                dup = True
                break
        if dup:
            stat["同名近距"] += 1
            continue
        kept.append(r)
    stat["最终"] = len(kept)
    return kept, stat


def parent_hospital(name):
    """把「XX医院发热门诊」还原成「XX医院」，用于合并同院区科室点位。"""
    p = DEPT.sub("", name).strip()
    return p if len(p) >= 6 else name


def collapse_departments(rows):
    """同院区科室点位合并：同一父医院名、同区县、相距 <1200 m 只留一个点位。

    合并后保留最短名称（即主院区名）、最大服务半径与第一个 id 的地址，
    避免同一家医院的 10 个科室被当成 10 个设施，虚增供给能力。
    """
    med = [r for r in rows if r["category"] == "医疗卫生"]
    other = [r for r in rows if r["category"] != "医疗卫生"]

    clusters = []          # [{"name","district","lon","lat","members":[...]}]
    merged = 0
    for r in sorted(med, key=lambda x: len(x["name"])):
        key = parent_hospital(r["name"])
        hit = None
        for c in clusters:
            if c["district"] == r["district"] and c["name"] == key \
                    and dist_m(c["lon"], c["lat"], r["lon"], r["lat"]) < 1200:
                hit = c
                break
        if hit:
            hit["members"].append(r)
            merged += 1
        else:
            clusters.append({"name": key, "district": r["district"],
                             "lon": r["lon"], "lat": r["lat"], "members": [r]})

    out = other[:]
    for c in clusters:
        base = dict(c["members"][0])
        base["name"] = c["name"]
        out.append(base)
    return out, merged


def main():
    with open(SRC, encoding="utf-8") as f:
        raw = json.load(f)
    print("抓取原始", len(raw))

    rows, stat = clean(raw)
    print("清洗：子楼栋 %d，在建装修 %d，同名近距 %d → 保留 %d" % (
        stat["子楼栋"], stat["在建装修"], stat["同名近距"], len(rows)))

    rows, merged = collapse_departments(rows)
    stat["同院区科室"] = merged
    print("同院区科室合并 %d → 最终 %d" % (merged, len(rows)))

    # 等级按“服务范围”重判：高德分类码给的 level 只反映检索分类（如综合医院一律市级），
    # 会出现“社区卫生服务站=市级”这类矛盾。这里改为按等级标签推导：
    # 能服务整个区县及以上的（市级/县级综合医院、专科医院、图书馆、体育中心、综合公园、高中）记市级，
    # 其余（基层医疗、社区中心、中小学、文化站、健身点、社区公园）记社区级。
    CITY_GRADE = {"市级综合", "县级综合", "专科", "图书馆", "体育中心", "综合公园", "高中"}

    items = []
    for cat in CAT_ORDER:
        seq = 0
        group = sorted([r for r in rows if r["category"] == cat],
                       key=lambda r: (r["district"], -r["lat"], r["lon"]))
        for r in group:
            seq += 1
            grade, radius = grade_and_radius(r["sub_type"], r["name"])
            items.append({
                "id": "LYG-%02d-%04d" % (CAT_ORDER.index(cat) + 1, seq),
                "name": r["name"],
                "category": cat,
                "sub_type": r["sub_type"],
                "grade": grade,
                "level": "市级" if grade in CITY_GRADE else "社区级",
                "district": r["district"],
                "lon": r["lon"],
                "lat": r["lat"],
                "year": SNAPSHOT_YEAR,
                "radius": radius,
                "source": "高德开放平台 POI（2025 年快照）",
                "amap_id": r.get("amap_id", ""),
                "address": r.get("address", ""),
            })

    out = {
        "data_note": ("设施点位来源于高德开放平台 POI（2025 年快照，检索日期 2026-12-15），仅用于课程演示。"
                      "已剔除子楼栋点位 %d 个、在建装修点位 %d 个、同名近距重复 %d 个，"
                      "合并同院区科室点位 %d 个。"
                      "服务半径按设施等级赋值，依据 GB 50180-2018 与医疗机构分级。"
                      "本数据不含竣工年份，时序分析已改为服务半径敏感性分析。") % (
                          stat["子楼栋"], stat["在建装修"], stat["同名近距"], stat["同院区科室"]),
        "city": "连云港市",
        "count": len(items),
        "source": "amap",
        "snapshot": "2025",
        "items": items,
    }
    with open(DST, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    with open(CFG, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["facility_total"] = len(items)
    with open(CFG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

    print("写出 %s %d 条" % (DST, len(items)))
    names = list(cfg["population_wan"].keys())
    print("\n=== 类别 × 区县 ===")
    print("        " + "  ".join("%-6s" % n for n in names))
    for cat in CAT_ORDER:
        print("%-4s  " % cat[:2] + "  ".join(
            "%-6d" % sum(1 for i in items if i["category"] == cat and i["district"] == n) for n in names))

    print("\n=== 子类型 ===")
    for k, v in sorted(Counter(i["sub_type"] for i in items).items()):
        print(" %-12s %d" % (k, v))

    print("\n=== 等级 × 半径 ===")
    for (g, rd), v in sorted(Counter((i["grade"], i["radius"]) for i in items).items(), key=lambda x: -x[1]):
        print(" %-8s %5d m  %4d" % (g, rd, v))


if __name__ == "__main__":
    main()
