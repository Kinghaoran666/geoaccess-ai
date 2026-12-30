# -*- coding: utf-8 -*-
"""
数据服务与检索模块
==================
负责加载区划、设施数据，并提供带校验的检索/分页能力。
所有对外参数都在这里做“类型 + 取值范围”双重校验，
非法输入统一抛出 ParamError，由 Flask 统一种成 JSON 错误响应。
"""


class ParamError(Exception):
    """参数校验失败异常。"""

    def __init__(self, message, field=None):
        super().__init__(message)
        self.message = message
        self.field = field


def _parse_int(value, name, default, lo, hi):
    """把字符串参数转成整数，并限定在 [lo, hi] 区间。"""
    if value is None or value == "":
        return default
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise ParamError("参数 %s 必须为整数" % name, name)
    if v < lo or v > hi:
        raise ParamError("参数 %s 应在 %d~%d 之间" % (name, lo, hi), name)
    return v


class DataStore:
    """设施数据仓库：加载数据 + 检索 + 分页 + 聚合统计。"""

    def __init__(self, cfg, districts, facilities):
        self.cfg = cfg
        self.districts = districts
        self.facilities = facilities
        self.categories = []
        for f in facilities:
            if f["category"] not in self.categories:
                self.categories.append(f["category"])

    # ------------------------------------------------------------------ #
    def search(self, keyword="", category="all", district="all", level="all",
               year=None, page=1, page_size=20, sort="default"):
        """
        关键词检索 + 多维筛选 + 分页。
        keyword 为空时返回全部（批量展示）；否则在名称、子类型、类别、区县中模糊匹配。
        """
        keyword = (keyword or "").strip()
        if len(keyword) > 40:
            raise ParamError("关键词长度不得超过 40 个字符", "keyword")
        page = _parse_int(page, "page", 1, 1, 9999)
        page_size = _parse_int(page_size, "page_size", 20, 1, 100)
        if year not in (None, "", "all"):
            year = _parse_int(year, "year", None, 1990, 2030)
        else:
            year = None

        if category not in ("all", None, "") and category not in self.categories:
            raise ParamError("未知的设施类别：%s" % category, "category")
        valid_districts = [d["name"] for d in self.districts]
        if district not in ("all", None, "") and district not in valid_districts:
            raise ParamError("未知的行政区：%s" % district, "district")

        items = self.facilities
        if category and category != "all":
            items = [f for f in items if f["category"] == category]
        if district and district != "all":
            items = [f for f in items if f["district"] == district]
        if level and level != "all":
            items = [f for f in items if f["level"] == level]
        if year:
            items = [f for f in items if f["year"] <= year]

        if keyword:
            kw = keyword.lower()
            items = [f for f in items
                     if kw in f["name"].lower() or kw in f["sub_type"].lower()
                     or kw in f["category"].lower() or kw in f["district"].lower()]

        if sort == "year":
            items = sorted(items, key=lambda f: (-f["year"], f["name"]))
        elif sort == "name":
            items = sorted(items, key=lambda f: f["name"])
        elif sort == "category":
            items = sorted(items, key=lambda f: (f["category"], f["name"]))

        total = len(items)
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        start = (page - 1) * page_size
        page_items = items[start:start + page_size]

        # 命中集合的类别聚合，便于“批量展示”时给出结构画像
        cat_count = {}
        for f in items:
            cat_count[f["category"]] = cat_count.get(f["category"], 0) + 1

        # 批量展示用的点位：默认全量返回（4236 条在 Canvas 渲染下无压力）。
        # 极端查询（如超大关键词命中）超过 MAP_CAP 时按等距抽样，保证各类别、
        # 各区县都能在图上出现，而不是只画出数据表里靠前的那一片。
        MAP_CAP = 6000
        if total <= MAP_CAP:
            map_items = items
        else:
            stride = max(1, total // MAP_CAP)
            map_items = items[::stride][:MAP_CAP]

        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": pages,
            "items": page_items,
            "map_items": [{
                "id": f["id"], "name": f["name"], "lon": f["lon"], "lat": f["lat"],
                "category": f["category"], "district": f["district"],
                "year": f["year"], "radius": f["radius"],
            } for f in map_items],
            "map_truncated": total > MAP_CAP,
            "aggregate": {
                "by_category": cat_count,
                "districts": len({f["district"] for f in items}),
            },
            "query": {
                "keyword": keyword, "category": category, "district": district,
                "level": level, "year": year, "sort": sort,
            },
        }

    # ------------------------------------------------------------------ #
    def meta(self):
        """系统元信息：城市、类别、行政区、时点、设施总量。"""
        years = [f["year"] for f in self.facilities]
        return {
            "city": self.cfg.get("city"),
            "province": self.cfg.get("province"),
            "adcode": self.cfg.get("adcode"),
            "center": self.cfg.get("center"),
            "zoom": self.cfg.get("zoom", 10),
            "facility_total": len(self.facilities),
            "categories": self.categories,
            "districts": [d["name"] for d in self.districts],
            "year_range": [min(years), max(years)] if years else [2000, 2025],
            "data_note": "设施点位来自高德开放平台 POI（2025 年快照）",
        }
