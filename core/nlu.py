# -*- coding: utf-8 -*-
"""
AI 智能问答与研判报告模块
=========================
本系统不依赖外部大模型 API，而是内置一套“时空统计 + 规则推理 + 模板生成”的
轻量智能引擎，离线即可运行，保证课堂演示稳定：

1. 意图识别：用关键词/同义词词典 + 正则抽取区县、类别、半径、年份等实体；
2. 事实检索：把实体带入分析引擎，实时计算覆盖率、盲区、热点等指标；
3. 自然语言生成：把结构化指标组织成有结论、有数据、有建议的中文回答；
4. 研判报告：按“总体态势—分区差异—覆盖盲区—空间集聚—半径敏感性—优化建议”
   六段式自动成文，可直接用于汇报。

若后续接入大模型，只需把 answer() 中的规则生成替换为 LLM 调用即可，
其余检索与分析链路无需改动。
"""
import re

from core.analysis import CATEGORIES, DEFAULT_RADIUS

# 类别同义词：覆盖学生提问时的多种口语表达
CATEGORY_SYNONYMS = {
    "医疗卫生": ["医疗", "医院", "卫生", "看病", "诊所", "卫生院"],
    "基础教育": ["教育", "学校", "小学", "中学", "上学", "学位"],
    "文化服务": ["文化", "图书馆", "阅览", "文化站"],
    "体育健身": ["体育", "健身", "运动", "球场"],
    "公园绿地": ["公园", "绿地", "休闲", "游园"],
}


def pct(x):
    """把 0~1 的比例格式化为百分比文本。"""
    return "%.1f%%" % (x * 100)


class ChatEngine:
    """自然语言问答引擎。"""

    # 离线引擎只依赖分析结果与检索库，不联网也能给出结构化回答
    def __init__(self, analysis, store, districts):
        self.analysis = analysis
        self.store = store
        self.district_names = [d["name"] for d in districts]
        # 去掉“区/县”后缀做别名，便于“海州”“东海”这类简称匹配
        self.district_alias = {n.replace("区", "").replace("县", ""): n for n in self.district_names}

    # ------------------------------------------------------------------ #
    # 实体抽取
    # ------------------------------------------------------------------ #
    def extract_district(self, q):
        for full in sorted(self.district_names, key=len, reverse=True):
            if full in q:
                return full
        for short, full in self.district_alias.items():
            if short in q:
                return full
        return None

    # 从问句里识别设施类别关键词
    def extract_category(self, q):
        for cat, words in CATEGORY_SYNONYMS.items():
            if cat in q or any(w in q for w in words):
                return cat
        return None

    def extract_radius(self, q):
        """抽取用户口述的服务半径，统一换算成米。"""
        m = re.search(r"(\d+(?:\.\d+)?)\s*(公里|千米|km|KM)", q)
        if m:
            return int(float(m.group(1)) * 1000)
        m = re.search(r"(\d+)\s*米", q)
        if m:
            return int(m.group(1))
        return None

    # 抽取年份（保留兼容，当前界面不再暴露该维度）
    def extract_year(self, q):
        m = re.search(r"(19|20)\d{2}\s*年?", q)
        return int(m.group(0).replace("年", "")) if m else None

    def extract_keyword(self, q):
        """抽取检索关键词：去掉疑问词、类别词与区县名，保留核心名词。"""
        k = q
        stop_words = ["帮我", "帮我找", "查找", "查询", "搜索", "检索", "列出", "有哪些", "有哪几个",
                      "请", "一下", "的", "吗", "？", "?", "全部", "所有", "附近", "相关",
                      "找", "查", "有多少个", "多少个", "有多少", "多少"]
        # 长词优先替换，避免“帮我找”先被“帮我”截断后残留“找”
        for w in sorted(stop_words, key=len, reverse=True):
            k = k.replace(w, "")
        for cat, words in CATEGORY_SYNONYMS.items():
            k = k.replace(cat, "")
            for w in words:
                k = k.replace(w, "")
        for name in self.district_names:
            k = k.replace(name, "")
        for s in self.district_alias:
            k = k.replace(s, "")
        return k.strip()

    # ------------------------------------------------------------------ #
    # 意图识别
    # ------------------------------------------------------------------ #
    def detect_intent(self, q):
        rules = [
            ("help", ["你是谁", "能做什么", "怎么用", "帮助", "功能"]),
            ("ranking", ["排名", "最好", "最差", "最高", "最低", "哪个区", "哪些区", "差异", "对比"]),
            ("gaps", ["盲区", "空白", "缺口", "薄弱", "未覆盖", "没有覆盖", "覆盖不到"]),
            ("hotspot", ["热点", "聚集", "集聚", "密集", "扎堆"]),
            ("sensitivity", ["半径", "敏感性", "覆盖范围", "设多", "多宽", "趋势", "变化"]),
            ("search", ["找", "检索", "搜索", "列出", "有哪些", "查询", "筛选"]),
            ("count", ["多少", "几个", "数量", "统计", "总数"]),
            ("advice", ["建议", "优化", "怎么改", "如何提高", "规划", "补点"]),
        ]
        for intent, words in rules:
            if any(w in q for w in words):
                return intent
        return "overview"

    # ------------------------------------------------------------------ #
    # 主入口
    # ------------------------------------------------------------------ #
    def answer(self, question, ctx=None):
        q = (question or "").strip()
        if not q:
            return {"answer": "请输入你的问题，例如“哪个区医疗覆盖最差”。", "intent": "empty",
                    "actions": [], "suggestions": self._suggestions()}
        if len(q) > 120:
            return {"answer": "问题过长，请精简到 120 字以内再提问。", "intent": "invalid",
                    "actions": [], "suggestions": self._suggestions()}

        ctx = ctx or {}
        district = self.extract_district(q)
        category = self.extract_category(q) or ctx.get("category") or "all"
        radius = self.extract_radius(q) or ctx.get("radius")
        year = self.extract_year(q) or ctx.get("year")
        intent = self.detect_intent(q)

        # 若问题里点名了某个区县，但意图是排名/盲区，仍按“全区视角”回答，再补充该区县数据
        s = self.analysis.summary(category, radius, year)
        actions = []
        if category != "all":
            actions.append({"type": "filter", "category": category})
        if radius:
            actions.append({"type": "radius", "radius": radius})
        if year:
            actions.append({"type": "year", "year": year})

        if intent == "help":
            return self._help(actions)

        if intent == "ranking":
            return self._ranking(s, category, actions, focus=district)

        if intent == "gaps":
            return self._gaps(s, actions, focus=district)

        if intent == "hotspot":
            return self._hotspot(s, actions)

        if intent == "sensitivity":
            return self._sensitivity(s, actions)

        if intent == "search":
            return self._search(q, category, district, year, actions)

        if intent == "count":
            return self._count(s, category, district, actions)

        if intent == "advice":
            return self._advice(s, actions)

        # 默认：总体研判（若指定了区县或类别，则给对应切片）
        return self._overview(s, category, district, actions)

    # ------------------------------------------------------------------ #
    # 各意图的应答模板
    # ------------------------------------------------------------------ #
    def _suggestions(self):
        return ["哪个区覆盖最差？", "还有哪些覆盖盲区？", "医疗设施 1.5 公里能覆盖多少人？", "设施热点集中在哪里？"]

    # 兜底帮助：列出能回答的问题类型
    def _help(self, actions):
        text = (
            "我是本平台的智能分析助手，直接对接后端的时空分析引擎，可以回答四类问题：\n\n"
            "1. 覆盖水平：某某类别设施的服务半径覆盖了多大面积、多少人口；\n"
            "2. 分区差异：哪个区县覆盖最好、哪个最差，差距有多大；\n"
            "3. 盲区与热点：成片盲区在哪、设施在哪些地方过度集聚；\n"
            "4. 检索统计：某个关键词/类别/区县有多少设施、具体有哪些。\n\n"
            "你也可以在问题里直接带上服务半径（如“1.5 公里”），我会按你的口径实时重算；"
            "问“半径设多大合适”，我会用 500–3000 米六档做敏感性对比。"
        )
        return {"answer": text, "intent": "help", "actions": actions, "suggestions": self._suggestions()}

    # 分区排名回答：按覆盖率降序点名，并指出最差区县
    def _ranking(self, s, category, actions, focus=None):
        ds = s["districts"]
        best, worst = ds[0], ds[-1]
        label = "全部类别" if category == "all" else category
        text = (
            "按%s设施的服务半径测算，全市格网覆盖率为 %s（覆盖面积 %.0f km²，覆盖常住人口约 %.1f 万人）。\n\n"
            "分区看，%s最好，覆盖率 %s；%s最差，仅 %s，两者相差 %.1f 个百分点。\n\n"
            "完整排名：%s。"
        ) % (
            label, pct(s["ratio"]), s["total_area"] * s["ratio"], s["covered_pop"],
            best["name"], pct(best["ratio"]), worst["name"], pct(worst["ratio"]),
            (best["ratio"] - worst["ratio"]) * 100,
            " > ".join("%s(%s)" % (d["name"], pct(d["ratio"])) for d in ds),
        )
        if focus:
            fd = next((d for d in ds if d["name"] == focus), None)
            if fd:
                rank = ds.index(fd) + 1
                text += "\n\n你关注的%s当前排名第 %d，覆盖率 %s，设施 %d 个。" % (
                    fd["name"], rank, pct(fd["ratio"]), fd["count"])
                actions.append({"type": "focus", "district": fd["name"]})
        return {"answer": text, "intent": "ranking", "actions": actions, "suggestions": self._suggestions()}

    # 盲区回答：片数、总面积、最大片与涉及区县
    def _gaps(self, s, actions, focus=None):
        patches = s["gap_patches"]
        actions.append({"type": "layer", "layer": "gaps"})
        head = "当前口径下，未被服务半径覆盖的面积约 %.0f km²，占全市 %.1f%%。" % (
            s["gap_area"], s["gap_percent"] * 100)
        if patches:
            detail = "面积最大的几片盲区是：%s。" % "；".join(
                "%s（约 %.1f km²，中心 %.3f, %.3f）" % (p["district"], p["area"], p["lon"], p["lat"])
                for p in patches)
        else:
            detail = "未识别到成片盲区，说明点位分布较均衡。"
        tail = (
            "\n\n盲区主要集中在远郊和城区边缘的连片区域，通常与设施密度低、路网稀疏有关；"
            "建议优先在面积最大的盲区补设社区级设施，而不是继续加密已经过密的中心城区。"
        )
        if focus:
            fd = next((d for d in s["districts"] if d["name"] == focus), None)
            if fd:
                tail += "\n\n%s 的覆盖率是 %s，%s。" % (
                    focus, pct(fd["ratio"]),
                    "高于全市平均" if fd["ratio"] > s["ratio"] else "低于全市平均")
                actions.append({"type": "focus", "district": focus})
        return {"answer": head + "\n\n" + detail + tail, "intent": "gaps", "actions": actions,
                "suggestions": self._suggestions()}

    # 热点回答：热点格网数量与主要集聚区
    def _hotspot(self, s, actions):
        actions.append({"type": "layer", "layer": "hotspot"})
        top = s["clusters"][0] if s["clusters"] else None
        text = (
            "对设施点做 2 km 带宽核密度估计，全市有 %d 个格网落在“热点/次热”区间，"
            "占区内格网的 %.1f%%。"
        ) % (s["hot_cells"], s["hot_cells"] / max(1, sum(s["levels"].values())) * 100)
        if top:
            text += "\n\n最显著的集聚簇位于%s附近（%.3f, %.3f），共 %d 个设施，主导类别是%s。" % (
                top["district"], top["lon"], top["lat"], top["count"], top["main_category"])
        if s["clusters"][1:]:
            text += "\n其他集聚区：%s。" % "；".join(
                "%s（%d 个）" % (c["district"], c["count"]) for c in s["clusters"][1:4])
        text += (
            "\n\n热点过度集中意味着中心城区设施“叠床架屋”，而外围仍存在盲区，"
            "属于典型的总量够、结构不均衡，优化方向应以“疏解 + 补点”并举。"
        )
        return {"answer": text, "intent": "hotspot", "actions": actions, "suggestions": self._suggestions()}

    def _sensitivity(self, s, actions):
        """半径敏感性回答：统一半径从 500 m 放宽到 3000 m 的覆盖率变化。"""
        sens = s["sensitivity"]
        actions.append({"type": "layer", "layer": "none"})
        first, last = sens[0], sens[-1]
        steps = "；".join("%d m %s" % (t["radius"], pct(t["ratio"])) for t in sens)
        text = (
            "把统一服务半径从 %d 米放宽到 %d 米，面积覆盖率由 %s 升到 %s，"
            "人口覆盖率由 %s 升到 %s，累计提高 %.1f 个百分点。\n\n分档看：%s。\n\n"
            "曲线越靠左越陡，说明覆盖率主要由设施密度决定；越靠右越平，说明再放宽半径的边际收益在变小。"
            "据此可以把半径口径的选择说清楚：半径不是越大越好，要落在曲线开始变平的拐点附近。"
        ) % (
            first["radius"], last["radius"], pct(first["ratio"]), pct(last["ratio"]),
            pct(first["pop_ratio"]), pct(last["pop_ratio"]),
            (last["ratio"] - first["ratio"]) * 100, steps,
        )
        return {"answer": text, "intent": "sensitivity", "actions": actions, "suggestions": self._suggestions()}

    # 设施举例回答：命中数与若干具体点位
    def _search(self, q, category, district, year, actions):
        keyword = self.extract_keyword(q) or None
        res = self.store.search(keyword=keyword or "", category=category,
                                district=district or "all", year=year,
                                page=1, page_size=10)
        if res["total"] == 0:
            text = "没有检索到符合条件的设施。可以换个关键词，或去掉部分筛选条件再试。"
            intent = "search_empty"
        else:
            names = "、".join(it["name"] for it in res["items"][:8])
            text = (
                "共检索到 %d 个设施，覆盖 %d 个区县。前 %d 个结果：%s%s。\n\n"
                "已在地图上批量展示命中点位，列表按分页呈现，可继续翻页查看。"
            ) % (res["total"], res["aggregate"]["districts"], min(8, res["total"]), names,
                 "等" if res["total"] > 8 else "")
            intent = "search"
        if keyword:
            actions.append({"type": "search", "keyword": keyword})
        if district:
            actions.append({"type": "focus", "district": district})
        return {"answer": text, "intent": intent, "actions": actions,
                "suggestions": ["这些设施都在哪些区？", "半径设多大合适", "离覆盖盲区最近的设施有哪些"]}

    # 计数回答：某类别 / 某区县的设施数量
    def _count(self, s, category, district, actions):
        label = "设施" if category == "all" else category + "设施"
        scope = district or "全市"
        if district:
            fd = next((d for d in s["districts"] if d["name"] == district), None)
            actions.append({"type": "focus", "district": district})
            if fd:
                text = "%s共有 %s %d 个，占全市 %d 个的 %.1f%%；该类设施的服务半径覆盖率为 %s。" % (
                    scope, label, fd["count"], s["facility_count"],
                    fd["count"] / max(1, s["facility_count"]) * 100, pct(fd["ratio"]))
            else:
                text = "未找到 %s 的数据。" % scope
        else:
            text = "全市现有%s %d 个，服务半径覆盖率 %s，覆盖人口约 %.1f 万人（占常住人口 %s）。" % (
                label, s["facility_count"], pct(s["ratio"]), s["covered_pop"], pct(s["pop_ratio"]))
            if s["breakdown"]:
                text += "\n\n分类别看：%s。" % "；".join(
                    "%s %d 个（覆盖 %s）" % (b["category"], b["count"], pct(b["ratio"]))
                    for b in s["breakdown"])
        return {"answer": text, "intent": "count", "actions": actions, "suggestions": self._suggestions()}

    # 建议回答：把盲区、供需缺口与补点结论组织成可执行建议
    def _advice(self, s, actions):
        worst = s["worst"]
        patches = s["gap_patches"]
        recs = []
        if s["ratio"] < 0.6:
            recs.append("全市覆盖率不足 60%，属于供给总量偏紧，建议按“每万人设施数”核定新增指标。")
        recs.append("优先补点区域：%s（覆盖 %s），该处连片盲区面积最大。" % (worst["name"], pct(worst["ratio"])))
        if patches:
            recs.append("重点盲区：%s 周边约 %.1f km² 无设施覆盖，可作为近期选址首选。" % (
                patches[0]["district"], patches[0]["area"]))
        if s["hot_cells"]:
            recs.append("中心城区已出现明显热点（%d 个热点格网），新增点位应向外围疏解，避免重复建设。" % s["hot_cells"])
        recs.append("对半径偏小的类别（如基础教育 800 m）可采用“小规模、多点位”布局，比扩建大型设施更快提升覆盖率。")
        text = "基于当前测算结果，给出四条优化建议：\n\n" + "\n".join(
            "%d. %s" % (i + 1, r) for i, r in enumerate(recs))
        return {"answer": text, "intent": "advice", "actions": actions, "suggestions": self._suggestions()}

    # 总体态势回答：覆盖率、盲区、热点三句话
    def _overview(self, s, category, district, actions):
        label = "全部类别" if category == "all" else category
        policy = s.get("radius_policy") or {}
        radius_text = ("统一半径 %d 米" % policy.get("uniform")) if policy.get("policy") == "uniform" \
            else "按设施类型默认半径"
        text = (
            "当前口径（%s，%s）下：全市服务半径覆盖率 %s，覆盖面积约 %.0f km²，"
            "覆盖常住人口 %.1f 万人（人口覆盖率 %s）；设施共 %d 个。\n\n"
            "分区差异明显，%s 最高（%s），%s 最低（%s）；仍有 %.0f km² 的连片盲区。"
        ) % (
            label, radius_text,
            pct(s["ratio"]), s["total_area"] * s["ratio"], s["covered_pop"], pct(s["pop_ratio"]),
            s["facility_count"], s["best"]["name"], pct(s["best"]["ratio"]),
            s["worst"]["name"], pct(s["worst"]["ratio"]), s["gap_area"],
        )
        if district:
            fd = next((d for d in s["districts"] if d["name"] == district), None)
            if fd:
                text += "\n\n%s：覆盖率 %s，设施 %d 个，人口覆盖率 %s。" % (
                    district, pct(fd["ratio"]), fd["count"], pct(fd["pop_ratio"]))
                actions.append({"type": "focus", "district": district})
        return {"answer": text, "intent": "overview", "actions": actions, "suggestions": self._suggestions()}


# ---------------------------------------------------------------------- #
# 六段式研判报告
# ---------------------------------------------------------------------- #
def build_report(analysis, category="all", radius=None, year=None):
    """生成结构化研判报告，返回 {headline, sections:[{title, text, tag}]}。"""
    s = analysis.summary(category, radius, year)
    label = "全部类别" if category == "all" else category
    ds = s["districts"]
    best, worst = ds[0], ds[-1]

    sections = []

    sections.append({
        "title": "总体态势",
        "tag": "覆盖水平",
        "text": (
            "以%s设施为对象，按默认服务半径生成直线缓冲区，全市格网覆盖率为 %s，"
            "覆盖面积约 %.0f km²（研究区总面积 %.0f km²），覆盖常住人口约 %.1f 万人，"
            "人口加权覆盖率 %s。设施总量 %d 个，平均每个设施服务约 %.1f km²。"
        ) % (label, pct(s["ratio"]), s["total_area"] * s["ratio"], s["total_area"],
             s["covered_pop"], pct(s["pop_ratio"]), s["facility_count"],
             s["total_area"] / max(1, s["facility_count"])),
    })

    sections.append({
        "title": "分区差异",
        "tag": "空间分异",
        "text": (
            "各区县覆盖率从 %s 的 %s 到 %s 的 %s，极差 %.1f 个百分点，空间分异显著。"
            "中心城区（%s）设施密度高、覆盖充分；外围区县（%s、%s）覆盖率低于全市均值，"
            "是可达性短板所在。按人口加权后，%s 的人口覆盖率仅 %s，说明低密度地区居民"
            "实际享受的服务更少。"
        ) % (
            best["name"], pct(best["ratio"]), worst["name"], pct(worst["ratio"]),
            (best["ratio"] - worst["ratio"]) * 100,
            "、".join(d["name"] for d in ds[:2]),
            ds[-2]["name"] if len(ds) > 1 else worst["name"],
            worst["name"],
            worst["name"], pct(worst["pop_ratio"]),
        ),
    })

    patches = s["gap_patches"]
    if patches:
        gap_text = (
            "全市未被覆盖面积约 %.0f km²，占研究区 %.1f%%，共识别出成片盲区若干处。"
            "面积最大的三片分别是：%s。这些盲区多位于区县交界、沿海滩涂与远郊乡镇，"
            "设施可达性最弱。"
        ) % (
            s["gap_area"], s["gap_percent"] * 100,
            "；".join(("%s为主、跨区县连片约 %.1f km²" % (p["district"], p["area"]))
                      if p.get("cross") else ("%s约 %.1f km²" % (p["district"], p["area"]))
                      for p in patches),
        )
    else:
        gap_text = "本次测算未识别到成片盲区，设施分布相对均衡。"

    热点文案 = "核密度估计（带宽 2 km）显示，%d 个格网处于热点或次热区间，热点主要集中在%s。" % (
        s["hot_cells"], "、".join(c["district"] for c in s["clusters"][:2]) or "中心城区")
    if s["clusters"]:
        top = s["clusters"][0]
        热点文案 += "最强集聚簇位于%s（%.3f, %.3f），包含 %d 个设施，主导类别为%s；设施在中心城区高度叠合，而外围仍有盲区，呈“中心过密、外围不足”的结构。" % (
            top["district"], top["lon"], top["lat"], top["count"], top["main_category"])

    sections.append({"title": "覆盖盲区", "tag": "薄弱环节", "text": gap_text})
    sections.append({"title": "空间集聚", "tag": "热点识别", "text": 热点文案})

    sens = s["sensitivity"]
    sup = s.get("supply") or {}
    sit = s.get("siting") or {}
    sup_city = sup.get("city") or {}
    sections.append({
        "title": "半径敏感性与步行达标率",
        "tag": "口径稳健性",
        "text": (
            "设施点位来自高德 POI 2025 年快照，不含竣工年份，故不做建设时序，改看“半径设多大”的影响。"
            "统一半径由 %d 米放宽到 %d 米时，面积覆盖率从 %s 升到 %s、人口覆盖率从 %s 升到 %s，"
            "共提高 %.1f 个百分点，而且到 %d 米仍未收敛（最后一段 2000→3000 米仍提高 %.1f 个百分点）。"
            "这说明覆盖率很大程度上由“半径口径”决定：把半径放大，指标会好看，但居民实际步行可达性并没有改善。"
            "因此本平台另设一套更严格的口径——统一按 1 km 步行圈（约步行 15 分钟）判定达标："
            "全市仅 %s 的常住人口在步行圈内，每万人设施 %.2f 处，距 80%% 达标线尚缺 %.1f 万人。"
        ) % (
            sens[0]["radius"], sens[-1]["radius"],
            pct(sens[0]["ratio"]), pct(sens[-1]["ratio"]),
            pct(sens[0]["pop_ratio"]), pct(sens[-1]["pop_ratio"]),
            (sens[-1]["ratio"] - sens[0]["ratio"]) * 100,
            sens[-1]["radius"],
            (sens[-1]["ratio"] - sens[-2]["ratio"]) * 100,
            pct(sup_city.get("pop_ratio", 0)), sup_city.get("per_wan", 0.0),
            sup_city.get("gap_pop", 0.0),
        ),
    })

    picks = sit.get("picks") or []
    recs = [
        "补点优先序：%s > %s > 其他外围区县，按盲区面积与人口规模排序投放新增设施。" % (
            worst["name"], ds[-2]["name"] if len(ds) > 1 else worst["name"]),
        "对连片盲区（%s 约 %.1f km²）开展选址论证，优先布局社区级医疗、小学与社区公园。" % (
            patches[0]["district"] if patches else worst["name"],
            patches[0]["area"] if patches else 0.0),
        "中心城区热点格网（%d 个）不再新增同类大型设施，转而以“微更新、嵌入式”方式补短板。" % s["hot_cells"],
    ]
    if picks:
        recs.append(
            "用贪心最大覆盖在 1 km 步行口径下选出 %d 个首选点位（%s 等），可新增覆盖 %.1f 万人，"
            "人口达标率由 %s 提升到 %s；因盲区人口稀疏，单点收益有限，宜与“设施提级、延长服务时间”组合使用。" % (
                len(picks), "、".join(p["district"] for p in picks[:2]), sit.get("gain_pop", 0.0),
                pct(sit["before"]["pop_ratio"]), pct(sit["after"]["pop_ratio"])))
    recs.append("建立年度监测机制，用覆盖率、步行达标率、盲区面积三项指标考核各区县设施配置。")
    sections.append({
        "title": "优化建议",
        "tag": "决策支持",
        "text": "\n".join("%d. %s" % (i + 1, r) for i, r in enumerate(recs)),
    })

    headline = "全市覆盖率 %s，%s 最高、%s 最低，盲区 %.0f km²，热点集中在中心城区。" % (
        pct(s["ratio"]), best["name"], worst["name"], s["gap_area"])

    return {
        "headline": headline,
        "category": category,
        "radius": radius,
        "year": year,
        "sections": sections,
        "generated_by": "内置时空统计 + 规则推理引擎（离线运行）",
    }
