# -*- coding: utf-8 -*-
"""
AI Agent：大模型 + 工具调用（Function Calling）
=================================================
设计思路：数字不能靠模型“编”，必须由本地分析引擎算出来后喂给它。
因此把分析能力包装成 10 个工具，让大模型自己决定调用哪个：
  get_summary / rank_districts / list_gaps / search_facilities / get_sensitivity / get_clusters / get_supply / nearby / geocode
外加 set_view（不下发执行，只把动作回传给前端联动地图）。

对话流程：system 提示 → 用户问题 → 模型返回 tool_calls → 本地执行 → 结果回填 →
模型生成最终中文回答（带引用到的数字）。最多 3 轮工具调用，避免死循环。
没有配置大模型 Key 时返回 None，由调用方退回 nlu.ChatEngine 的规则引擎。
"""
import json

from core.llm import LLMError

SYSTEM_PROMPT = """你是 GeoAccess AI，连云港市公共服务设施可达性与覆盖分析平台的智能助手。

回答规则：
1. 任何数字都必须来自工具返回结果，禁止编造或凭常识估计；没有调用工具就不要给出具体数值。
2. 先给结论，再给一两句依据，总长 80~150 字，口语化，不要罗列所有字段。
3. 涉及“哪个区/哪里最差、盲区在哪、热点、够不够、趋势、找设施、有多少”时，先调用相应工具再回答。
4. 用户希望在地图上看到结果时，调用 set_view（可同时设置类别、区县、半径、年份）。
5. 数据来自高德开放平台 2025 年 POI 快照（共 4236 处公共服务设施，不含竣工年份），不可编造建设年份或逐年时序。
6. 与本市设施可达性无关的问题，礼貌说明能力范围，并给出一个可问的示例。
7. 不要输出 JSON、表格或 Markdown 代码块，用自然中文段落回答。
8. 不要自行做加减推算或增速计算（如“提升了多少个百分点”），需要对比时直接引用工具返回的原值。
9. 不要虚构乡镇名、街道名或方位（如“西部乡镇”“城郊结合部”）；工具没给的细节就不要写。"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_summary",
            "description": "查询给定类别/年份/半径下的总体覆盖情况：面积覆盖率、人口覆盖率、覆盖面积、盲区面积与占比、热点格网数、设施总数、最好与最差区县。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "设施类别：all、医疗卫生、基础教育、文化服务、体育健身、公园绿地",
                                 "enum": ["all", "医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]},
                    "year": {"type": "integer", "description": "统计年份，如 2025"},
                    "radius": {"type": "integer", "description": "统一服务半径（米），不填则按设施类型默认；范围 300-5000"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "rank_districts",
            "description": "按区县列出面积覆盖率与人口覆盖率并排序，用于回答“哪个区覆盖最好/最差”。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["all", "医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]},
                    "year": {"type": "integer"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_gaps",
            "description": "列出面积最大的连片覆盖盲区，含所属区县与面积。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["all", "医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]},
                    "year": {"type": "integer"},
                    "top": {"type": "integer", "description": "返回前几片，默认 3"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_facilities",
            "description": "按关键词/类别/区县检索设施，返回命中总数与前几条记录（名称、类别、区县、等级、年份、经纬度）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "名称关键词，如“小学”“图书馆”"},
                    "category": {"type": "string", "enum": ["all", "医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]},
                    "district": {"type": "string", "description": "区县名，如 海州区"},
                    "limit": {"type": "integer", "description": "返回条数，默认 5，最大 10"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_supply",
            "description": "查询各区县“供需比”和“15 分钟步行达标率”：每万人设施数、人口覆盖率、是否达到 80% 达标线、缺口人口。用于回答“哪个区配套最缺”“按步行 15 分钟达标吗”。",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "nearby",
            "description": "查询某个坐标周边 15 分钟生活圈内的设施：按五类分组给出最近点位与距离，并判断哪类缺失。用于回答“我附近有什么医院”“这里配套齐不齐”。坐标未知时先向用户询问位置名称，再用 geocode 工具换算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "lon": {"type": "number", "description": "经度，如 119.16"},
                    "lat": {"type": "number", "description": "纬度，如 34.60"},
                    "radius": {"type": "integer", "description": "搜索半径（米），默认 1500"}
                },
                "required": ["lon", "lat"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "geocode",
            "description": "调用地理编码服务将中文地址或地名换算为经纬度（lon/lat），常配合 nearby 工具使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "地址或地名，如“连云港市海州区朝阳东路”"},
                    "limit": {"type": "integer", "description": "返回候选数量，默认 3，最大 5"}
                },
                "required": ["keyword"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_sensitivity",
            "description": "查询服务半径敏感性：统一半径从 500 米扫到 3000 米时，面积覆盖率与人口覆盖率如何变化。用于回答“半径该设多大”“放宽半径能提升多少覆盖”类问题。",
            "parameters": {
                "type": "object",
                "properties": {"category": {"type": "string", "enum": ["all", "医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]}}
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_clusters",
            "description": "查询设施核密度热点与 DBSCAN 集聚簇，含重点簇所属区县、设施数、主导类别。",
            "parameters": {
                "type": "object",
                "properties": {"category": {"type": "string", "enum": ["all", "医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]}}
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_view",
            "description": "把用户想看的条件同步到地图与图表：切换类别、定位区县、调整半径或年份。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["all", "医疗卫生", "基础教育", "文化服务", "体育健身", "公园绿地"]},
                    "district": {"type": "string"},
                    "radius": {"type": "integer"},
                    "year": {"type": "integer"}
                }
            }
        }
    },
]


# LLMAgent：把分析引擎包装成工具交给大模型。模型只负责「选工具 + 组织语言」，
# 所有数字由 Python 算完回填，从机制上避免模型编造数据。
class LLMAgent:
    # 依赖注入：分析引擎、检索库、区县名列表、大模型客户端、外部服务日志
    def __init__(self, engine, store, districts, llm, external=None):
        self.engine = engine
        self.store = store
        self.districts = districts
        self.llm = llm
        self.external = external

    # ------------------------------ 工具实现 ------------------------------ #
    @staticmethod
    # 百分比格式化：None 安全，统一 1 位小数
    def _pct(x):
        return round(float(x or 0) * 100, 1)

    # 工具 get_summary：总体覆盖率 / 盲区 / 热点 / 聚类的一句话事实
    def _summary(self, category="all", year=2025, radius=None):
        s = self.engine.summary(category, radius, year or 2025)
        r = s["radius_policy"]
        policy = ("统一半径 %d 米" % r["uniform"]) if r.get("policy") == "uniform" else "按设施类型默认半径"
        return {
            "category": category, "year": year,
            "radius_policy": policy,
            "area_coverage_pct": self._pct(s["ratio"]),
            "population_coverage_pct": self._pct(s["pop_ratio"]),
            "covered_area_km2": round(s["total_area"] * s["ratio"]),
            "total_area_km2": round(s["total_area"]),
            "covered_population_wan": round(s["covered_pop"], 1),
            "total_population_wan": round(s["total_pop"], 1),
            "gap_area_km2": round(s["gap_area"]),
            "gap_pct": round(s["gap_percent"] * 100, 1),
            "hot_cells": s["hot_cells"],
            "facility_count": s["facility_count"],
            "best_district": {"name": s["best"]["name"], "area_pct": self._pct(s["best"]["ratio"])},
            "worst_district": {"name": s["worst"]["name"], "area_pct": self._pct(s["worst"]["ratio"])},
        }

    # 工具 rank_districts：按面积覆盖率给区县排序
    def _rank(self, category="all", year=2025):
        s = self.engine.summary(category, None, year or 2025)
        return {
            "category": category, "year": year,
            "districts": [{"name": d["name"], "area_pct": self._pct(d["ratio"]),
                           "population_pct": self._pct(d["pop_ratio"])} for d in s["districts"]],
            "note": "按面积覆盖率降序；population_pct 为人口加权覆盖率",
        }

    # 工具 list_gaps：最大几片盲区的面积与涉及区县
    def _gaps(self, category="all", year=2025, top=3):
        s = self.engine.summary(category, None, year or 2025)
        patches = s["gap_patches"][:max(1, min(int(top or 3), 8))]
        return {
            "category": category, "year": year,
            "gap_area_km2": round(s["gap_area"]), "gap_pct": round(s["gap_percent"] * 100, 1),
            "areas": [{"district": p["district"], "area_km2": round(p["area"], 1),
                       "cross_district": p.get("cross", False),
                       "composition": p.get("districts", []),
                       "lon": round(p.get("lon", 0), 4), "lat": round(p.get("lat", 0), 4)} for p in patches],
            "note": "district 指该连片盲区内格网最多的区县；cross_district=true 表示跨多个区县，"
                    "此时面积不等于任一区县自身面积",
        }

    # 工具 search_facilities：检索命中数与前几条具体点位（给模型举例用）
    def _search(self, keyword="", category="all", district="all", limit=5):
        query = {"keyword": keyword, "category": category or "all",
                 "district": district or "all", "year": 2025, "page": 1,
                 "page_size": max(1, min(int(limit or 5), 10))}
        data = self.store.search(**query) if hasattr(self.store, "search") else self.store.query(**query)
        return {
            "keyword": keyword, "category": category, "district": district,
            "total": data["total"],
            "items": [{"name": f["name"], "category": f["category"], "district": f["district"],
                       "level": f.get("level"), "year": f.get("year"),
                       "lon": round(f["lon"], 4), "lat": round(f["lat"], 4)} for f in data["items"]],
        }

    def _sensitivity(self, category="all"):
        """服务半径敏感性：返回 6 档半径下的面积/人口覆盖率与两端差值。"""
        s = self.engine.summary(category, None, 2025)
        return {"category": category,
                "points": [{"radius_m": p["radius"],
                            "area_coverage_pct": self._pct(p["ratio"]),
                            "population_coverage_pct": self._pct(p["pop_ratio"])}
                           for p in s["sensitivity"]],
                "gain_pct_points": round(s["gain"] * 100, 1)}

    def _supply(self):
        """供需平衡：区县每万人设施数与 15 分钟步行达标率，只给模型必要的字段。"""
        s = self.engine.supply()
        return {
            "walk_m": s["walk_m"],
            "target": s["target"],
            "city": s["city"],
            "districts": [{
                "name": d["name"], "count": d["count"], "per_wan": d["per_wan"],
                "population_coverage_pct": round(d["pop_ratio"] * 100, 1),
                "tier": d["tier"], "ok": d["ok"], "gap_pop": d["gap_pop"],
            } for d in s["districts"]],
        }

    def _nearby(self, lon, lat, radius=None):
        """身边设施：把引擎结果压成模型好引用的结构，避免整段点位灌进上下文。"""
        try:
            lon = float(lon)
            lat = float(lat)
        except (TypeError, ValueError):
            return {"error": "需要有效的经纬度（lon/lat），若只有地名请先用 geocode 换算"}
        r = self.engine.nearby(lon, lat, int(radius or 1500))
        if r["loc"]["district"] == "研究区外":
            return {"error": "该坐标不在连云港市研究区内，本项目只覆盖连云港市 6 个区县"}
        return {
            "location": r["loc"],
            "popup": r["summary"]["popup"],
            "ok_count": r["summary"]["ok_count"],
            "missing": r["summary"]["missing"],
            "groups": [{
                "category": g["category"],
                "nearest_m": g["nearest"],
                "count_in_walk": g["in_walk"],
                "total_in_radius": g["total"],
                "ok": g["ok"],
                "nearest_name": g["items"][0]["name"] if g["items"] else None,
            } for g in r["groups"]],
        }

    def _geocode(self, keyword, limit=3):
        """地址地理编码：将地名/地址换算为经纬度，供 nearby 等工具使用。"""
        kw = (keyword or "").strip()
        if len(kw) < 2:
            return {"error": "地址关键词至少 2 个字符"}
        if not self.external:
            return {"error": "外部地理编码服务未启用"}
        try:
            res = self.external.geocode(kw, max(1, min(int(limit or 3), 5)))
        except Exception as e:
            return {"error": getattr(e, "message", str(e))[:160]}
        return {
            "query": kw,
            "count": res.get("count", 0),
            "items": [{
                "name": it.get("name", ""),
                "address": it.get("address", ""),
                "lon": round(float(it["lon"]), 6),
                "lat": round(float(it["lat"]), 6),
            } for it in res.get("items", [])],
        }

    # 工具 get_clusters：DBSCAN 主要簇及其主导类别
    def _clusters(self, category="all"):
        s = self.engine.summary(category, None, 2025)
        return {
            "category": category, "hot_cells": s["hot_cells"],
            "levels": s["levels"] if isinstance(s["levels"], dict) else s["levels"][:6],
            "clusters": [{"district": c["district"], "count": c["count"],
                          "main_category": c.get("main_category"),
                          "lon": round(c["lon"], 4), "lat": round(c["lat"], 4)} for c in s["clusters"]],
        }

    # 工具分发：按函数名调用对应实现；未知工具返回错误对象而不是抛异常，
    #  这样模型能看到错误并自行换一个工具重试。
    def execute(self, name, args):
        args = args or {}
        category = args.get("category") or "all"
        year = int(args.get("year") or 2025)
        radius = args.get("radius")
        if name == "get_summary":
            return self._summary(category, year, int(radius) if radius else None)
        if name == "rank_districts":
            return self._rank(category, year)
        if name == "list_gaps":
            return self._gaps(category, year, args.get("top", 3))
        if name == "search_facilities":
            return self._search(args.get("keyword", ""), category, args.get("district", "all"),
                                args.get("limit", 5))
        if name == "get_sensitivity":
            return self._sensitivity(category)
        if name == "get_supply":
            return self._supply()
        if name == "nearby":
            return self._nearby(args.get("lon"), args.get("lat"), args.get("radius"))
        if name == "geocode":
            return self._geocode(args.get("keyword", ""), args.get("limit", 3))
        if name == "get_clusters":
            return self._clusters(category)
        if name == "set_view":
            actions = []
            if category and category != "all":
                actions.append({"type": "filter", "category": category})
            if args.get("district"):
                actions.append({"type": "focus", "district": args["district"]})
            if radius:
                actions.append({"type": "radius", "radius": int(radius)})
            if args.get("year"):
                actions.append({"type": "year", "year": int(args["year"])})
            return {"ok": True, "actions": actions}
        return {"error": "未知工具：%s" % name}

    # ------------------------------ 对话 ------------------------------ #
    def _system(self, ctx):
        ctx = ctx or {}
        return (SYSTEM_PROMPT + "\n\n当前筛选：类别=%s，半径=%s，年份=%s。城市=连云港市，区县=%s。"
                % (ctx.get("category", "all"),
                   ("统一 %d 米" % ctx["radius"]) if ctx.get("radius") else "按设施类型默认",
                   ctx.get("year", 2025), "、".join(self.districts)))

    # 问答主循环：最多 3 轮 Function Calling，第 3 轮强制收口成文；
    #  配置缺失/网络异常时抛 LLMError，由 app 层回落离线引擎。
    def ask(self, question, ctx=None):
        """返回 {answer, mode, model, tool_calls, actions, usage, ms}；未配置大模型返回 None。"""
        if not self.llm.available:
            return None
        messages = [{"role": "system", "content": self._system(ctx)},
                    {"role": "user", "content": question}]
        actions, trace = [], []
        started = 0.0
        for _ in range(3):
            res = self.llm.chat(messages, tools=TOOLS)
            started += res["ms"]
            msg = res["message"]
            calls = msg.get("tool_calls") or []
            if not calls:
                answer = (msg.get("content") or "").strip()
                if not answer:
                    raise LLMError("大模型返回空回答")
                return {"answer": answer, "mode": "llm", "model": res.get("model"),
                        "tool_calls": trace, "actions": actions,
                        "usage": res.get("usage"), "ms": started}
            messages.append({"role": "assistant", "content": msg.get("content") or "",
                             "tool_calls": calls})
            for call in calls:
                fn = call.get("function", {})
                name = fn.get("name", "")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                try:
                    result = self.execute(name, args)
                except Exception as e:  # 工具内部错误也要回填，避免模型卡住
                    result = {"error": str(e)[:160]}
                if name == "set_view":
                    actions.extend(result.get("actions", []))
                trace.append({"name": name, "args": args})
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "name": name, "content": json.dumps(result, ensure_ascii=False)})

        # 超过 3 轮仍在调工具，强制收尾
        messages.append({"role": "user", "content": "请直接给出最终结论，不要再调用工具。"})
        res = self.llm.chat(messages)
        return {"answer": (res["message"].get("content") or "").strip(), "mode": "llm",
                "model": res.get("model"), "tool_calls": trace, "actions": actions,
                "usage": res.get("usage"), "ms": started + res["ms"]}

    # ------------------------------ 报告 ------------------------------ #
    def report(self, category="all", radius=None, year=2025):
        """用大模型把分析结果写成六段报告；失败返回 None 交给模板版兜底。"""
        if not self.llm.available:
            return None
        facts = {
            "summary": self._summary(category, year, radius),
            "districts": self._rank(category, year),
            "gaps": self._gaps(category, year, 3),
            "clusters": self._clusters(category),
            "radius_sensitivity": self._sensitivity(category),
            "walk_access": self._supply(),
            "siting": self.engine.siting(5, 1000),
        }
        prompt = (
            "下面是 GeoAccess AI 分析引擎算出的连云港市公共服务设施覆盖分析结果（JSON）。\n"
            "请据此写一份中文研判报告，严格返回 JSON 对象：\n"
            '{"headline": "一句话结论（不超过 45 字）", '
            '"sections": [{"title": "总体态势", "tag": "覆盖水平", "text": "..."}, '
            '{"title": "分区差异", "tag": "空间分异", "text": "..."}, '
            '{"title": "覆盖盲区", "tag": "薄弱环节", "text": "..."}, '
            '{"title": "空间集聚", "tag": "热点识别", "text": "..."}, '
            '{"title": "半径敏感性与步行达标率", "tag": "口径稳健性", "text": "..."}, '
            '{"title": "优化建议", "tag": "补点方向", "text": "..."}]}\n'
            "要求：每段 80~130 字；数字只能引用 JSON 中的值，不要自行做加减、增速或占比推算；"
            "“步行达标率”段要用 walk_access 里的 1 km 步行口径数字（全市人口覆盖率、每万人设施数、缺口人口）"
            "并说明它比分级半径口径更严格；"
            "优化建议段要引用 siting.picks 中的具体区县、建议设施类型与新增覆盖人口；"
            "不要写“加快/放缓”“占比过半”这类趋势与比例判断，只用“升至/降至/为”陈述；"
            "盲区若 cross_district=true，要写成“以某区县为主、跨区县连片的盲区”，不能把该面积当作单个区县的面积；"
            "不要写 JSON 中没有的乡镇名、街道名或方位推测；"
            "只陈述分析结果，不要质疑数据来源、样本完整性或统计口径；"
            "建议段要落到具体区县与设施类别；不要输出 JSON 以外的任何内容。\n\n"
            "分析结果：\n" + json.dumps(facts, ensure_ascii=False)
        )
        try:
            res = self.llm.chat(
                [{"role": "system", "content": "你是严谨的城市规划数据分析师，只依据给定数据写作。"},
                 {"role": "user", "content": prompt}],
                temperature=0.2, max_tokens=1200,
                response_format={"type": "json_object"})
        except LLMError:
            try:
                res = self.llm.chat(
                    [{"role": "system", "content": "你是严谨的城市规划数据分析师，只输出 JSON。"},
                     {"role": "user", "content": prompt}], temperature=0.2, max_tokens=1200)
            except LLMError:
                return None
        text = (res["message"].get("content") or "").strip()
        if text.startswith("```"):
            text = text.strip("`")
            text = text.split("\n", 1)[-1] if "\n" in text else text
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            text = text[start:end + 1]
        try:
            data = json.loads(text)
        except ValueError:
            return None
        sections = data.get("sections") or []
        if len(sections) < 5:
            return None
        for s in sections:
            s["title"] = str(s.get("title", ""))[:12]
            s["tag"] = str(s.get("tag", "分析"))[:8]
            s["text"] = str(s.get("text", ""))[:400]
        return {"headline": str(data.get("headline", ""))[:60], "sections": sections,
                "mode": "llm", "model": res.get("model"), "usage": res.get("usage")}
