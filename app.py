# -*- coding: utf-8 -*-
"""
GeoAccess AI · 连云港市公共服务设施可达性与覆盖分析平台
======================================================
Flask 应用入口：统一注册页面路由、数据服务接口、分析接口与异常处理。

接口一览：
  GET  /                             主界面（地图分析工作台）
  GET  /api/health                   服务健康检查
  GET  /api/meta                     系统元信息（城市、类别、区县、数据快照说明）
  GET  /api/facilities               设施检索 + 分页 + 批量展示坐标
  GET  /api/analysis                 可达性/盲区/热点/聚类/半径敏感性分析
  GET  /api/nearby                   身边设施查询（按类别 + 15 分钟步行圈判定）
  GET  /api/supply                   供需平衡与 15 分钟步行达标率（分区县）
  GET  /api/siting                   盲区补点选址（贪心最大覆盖）
  GET  /api/layers/districts         行政区划矢量图层
  GET  /api/services                 已发布的地理信息服务目录
  GET  /api/services/districts.geojson   行政区划矢量服务（GeoJSON）
  GET  /api/services/facilities.geojson  设施点位服务（GeoJSON，支持 bbox/类别/区县）
  GET  /api/services/coverage.geojson    覆盖格网服务（GeoJSON）
  POST /api/ai/chat                  自然语言问答
  GET  /api/ai/report                智能研判报告
  GET  /api/geo/geocode              调用 Nominatim 地理编码（地址 → 坐标）
  GET  /api/geo/route                调用 OSRM 路网驾车路径（距离 / 时间 / 几何）
  GET  /api/geo/wms                  读取 terrestris OSM-WMS 的 GetCapabilities
  GET  /api/ext/calls                最近的外部 API 调用日志

异常处理约定：所有 /api 接口失败时统一返回
  {"error": {"code": 400/404/500, "message": "...", "field": "..."}}
前端据此弹出可读的提示，而不是白屏。
"""
import json
import logging
import os
import socket
import time

from flask import Flask, Response, jsonify, render_template, request

from core.agent import LLMAgent
from core.analysis import CAT_COLORS, CATEGORIES, DEFAULT_RADIUS, EPOCHS, AnalysisEngine
from core.external import ExternalError, ExternalService
from core.geo import load_districts, polygon_area_km2, to_geojson
from core.llm import LLMClient, LLMError
from core.nlu import ChatEngine, build_report
from core.store import DataStore, ParamError

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(os.path.join(LOG_DIR, "app.log"), encoding="utf-8"),
              logging.StreamHandler()],
)

APP_START = time.time()


def load_city():
    """加载城市配置、区划边界与设施点数据，返回 (cfg, districts, facilities)。"""
    with open(os.path.join(BASE_DIR, "data", "city_config.json"), "r", encoding="utf-8") as f:
        cfg = json.load(f)
    districts = load_districts(os.path.join(BASE_DIR, cfg["geo"]))
    with open(os.path.join(BASE_DIR, cfg["facilities"]), "r", encoding="utf-8") as f:
        payload = json.load(f)
    facilities = payload["items"]
    # 把数据说明（来源、清洗记录、快照年份）带进配置，分析结果的 meta 里会原样返回，
    # 前端与报告据此标注数据口径，避免把 POI 快照说成逐年统计
    cfg["facility_note"] = payload.get("data_note", "")
    cfg["facility_source"] = payload.get("source", "")
    cfg["facility_snapshot"] = payload.get("snapshot", "")
    logging.info("加载完成：%s，%d 个区县，%d 个设施点",
                 cfg["city"], len(districts), len(facilities))
    return cfg, districts, facilities


# create_app()：应用工厂。加载数据 → 建检索/分析/问答/大模型/外部服务五个组件 →
#  注册路由与异常处理 → 返回 Flask app（serve.py 用 Waitress 跑它）。
def create_app():
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config["JSON_AS_ASCII"] = False
    app.json.ensure_ascii = False  # 保证中文在 JSON 中按原样输出

    cfg, districts, facilities = load_city()
    store = DataStore(cfg, districts, facilities)
    engine = AnalysisEngine(districts, facilities, cfg)
    chat = ChatEngine(engine, store, districts)
    external = ExternalService()
    llm = LLMClient(logger=external)
    agent = LLMAgent(engine, store, [d["name"] for d in districts], llm, external)

    # ------------------------------ 参数校验 ------------------------------ #
    def category_arg(raw):
        v = (raw or "all").strip()
        if v != "all" and v not in CATEGORIES:
            raise ParamError("类别参数非法，可选值：all、%s" % "、".join(CATEGORIES), "category")
        return v

    def radius_arg(raw):
        if raw in (None, "", "null", "all"):
            return None
        try:
            v = int(float(raw))
        except (TypeError, ValueError):
            raise ParamError("服务半径必须为数字（米）", "radius")
        if v < 300 or v > 5000:
            raise ParamError("服务半径应在 300~5000 米之间", "radius")
        return v

    def year_arg(raw):
        if raw in (None, "", "null", "all"):
            return None
        try:
            v = int(float(raw))
        except (TypeError, ValueError):
            raise ParamError("年份必须为整数", "year")
        if v < 1990 or v > 2030:
            raise ParamError("年份应在 1990~2030 之间", "year")
        return v

    # ------------------------------ 页面与元信息 ------------------------------ #
    @app.route("/")
    # GET /  —  渲染单页工作台
    def index():
        return render_template("index.html", city=cfg.get("city", ""))

    @app.route("/api/health")
    # GET /api/health  —  健康检查：服务状态、运行时长、数据规模，供部署探活
    def health():
        return jsonify({
            "status": "ok",
            "service": "GeoAccess AI",
            "city": cfg.get("city"),
            "uptime_seconds": int(time.time() - APP_START),
            "facility_total": len(facilities),
            "district_total": len(districts),
            "version": "1.0.0",
        })

    @app.route("/api/meta")
    # GET /api/meta  —  元信息：区县、五类设施的默认半径与配色、数据快照说明、大模型状态
    def meta():
        data = store.meta()
        data.update({
            "categories_meta": [
                {"name": c, "radius": DEFAULT_RADIUS[c], "color": CAT_COLORS[c]} for c in CATEGORIES
            ],
            "epochs": EPOCHS,
            "data_note": cfg.get("facility_note", ""),
            "data_source": cfg.get("facility_source", ""),
            "data_snapshot": cfg.get("facility_snapshot", ""),
            "default_radius": DEFAULT_RADIUS,
            "llm": llm.status(),
        })
        return jsonify(data)

    # ------------------------------ 检索与分页 ------------------------------ #
    @app.route("/api/facilities")
    # GET /api/facilities  —  关键词/类别/区县/等级筛选 + 分页；
    #  同时返回全部命中点位坐标，供地图批量展示（单页 20 条不足以渲染）
    def facilities_api():
        keyword = request.args.get("keyword", "", type=str)
        category = category_arg(request.args.get("category"))
        district = request.args.get("district", "all")
        level = request.args.get("level", "all")
        year = year_arg(request.args.get("year"))
        page = request.args.get("page", 1)
        page_size = request.args.get("page_size", 20)
        sort = request.args.get("sort", "default")
        data = store.search(keyword, category, district, level, year, page, page_size, sort)
        # 批量展示需要“全部命中点位”的坐标，单页数据不足以支撑地图渲染
        data["categories_meta"] = [{"name": c, "color": CAT_COLORS[c]} for c in CATEGORIES]
        return jsonify(data)

    # ------------------------------ 分析接口 ------------------------------ #
    @app.route("/api/analysis")
    # GET /api/analysis  —  一次算全：覆盖率、分区差异、盲区、热点、聚类、半径敏感性
    def analysis_api():
        category = category_arg(request.args.get("category"))
        radius = radius_arg(request.args.get("radius"))
        year = year_arg(request.args.get("year"))
        if category == "all" and radius:
            # 全部类别时各类半径不同，单一半径无意义，这里忽略并提示
            radius = None
        data = engine.run(category, radius, year)
        return jsonify(data)

    # ------------------------------ 身边设施 ------------------------------ #
    @app.route("/api/siting")
    # GET /api/siting  —  盲区补点选址：返回 k 个备选点与补点前后人口覆盖率
    def siting_api():
        """盲区补点选址：贪心最大覆盖，返回 Top-k 备选点位与累计覆盖提升。"""
        k = request.args.get("k", 5, type=int)
        if not (1 <= k <= 20):
            raise ParamError("补点数量 k 应在 1~20 之间", "k")
        radius = request.args.get("radius", 1000, type=int)
        if not (300 <= radius <= 3000):
            raise ParamError("服务半径应在 300~3000 米之间", "radius")
        return jsonify(engine.siting(k, radius))

    @app.route("/api/supply")
    # GET /api/supply  —  供需平衡：分区县每万人设施数、15 分钟步行达标率、缺口人口
    def supply_api():
        """供需平衡：区县每万人设施数 + 15 分钟步行达标率 + 缺口人口。"""
        walk = request.args.get("walk", 1000, type=int)
        if not (300 <= walk <= 3000):
            raise ParamError("步行半径应在 300~3000 米之间", "walk")
        target = request.args.get("target", 0.8, type=float)
        if not (0.3 <= target <= 0.99):
            raise ParamError("达标线应在 0.3~0.99 之间（人口覆盖率）", "target")
        return jsonify(engine.supply(walk, target))

    @app.route("/api/nearby")
    # GET /api/nearby  —  身边设施：给定坐标按五类返回周边设施，并判定步行圈是否配齐
    def nearby_api():
        """给定坐标，按类别返回周边设施，并判断 15 分钟步行圈是否配齐。"""
        lon = request.args.get("lon", type=float)
        lat = request.args.get("lat", type=float)
        if lon is None or lat is None:
            raise ParamError("lon 与 lat 为必填参数（十进制经纬度）", "lon")
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise ParamError("经纬度超出合法范围（lon -180~180，lat -90~90）", "lon")
        radius = request.args.get("radius", 1500, type=int)
        if not (300 <= radius <= 5000):
            raise ParamError("搜索半径应在 300~5000 米之间", "radius")
        # 先用外接矩形快速拦截明显无关的坐标，再用区县边界精确判定是否落在研究区内
        if not (117.0 <= lon <= 121.5 and 33.0 <= lat <= 36.5):
            raise ParamError("该坐标不在连云港市研究区内", "lon")
        result = engine.nearby(lon, lat, radius)
        if result["loc"]["district"] == "研究区外":
            raise ParamError("该坐标不在连云港市研究区内（研究区为连云港市 6 个区县）", "lon")
        return jsonify(result)

    # ------------------------------ 图层服务 ------------------------------ #
    def _district_props(idx, d):
        return {
            "area": round(polygon_area_km2(d["polys"]), 1),
            "pop": round(float(cfg.get("population_wan", {}).get(d["name"], 0.0)), 1),
        }

    @app.route("/api/layers/districts")
    # GET /api/layers/districts  —  区县边界 GeoJSON，浏览器缓存 10 分钟
    def layer_districts():
        gj = to_geojson(districts, _district_props)
        resp = jsonify(gj)
        resp.headers["Cache-Control"] = "public, max-age=600"
        return resp

    # ------------------------------ 服务目录（发布） ------------------------------ #
    @app.route("/api/services")
    # GET /api/services  —  服务目录：11 项服务，URL 按当前访问域名拼出，
    #  本地访问给 127.0.0.1、公网访问给 onrender 域名，部署后无需改代码
    def services():
        base = request.host_url.rstrip("/")
        items = [
            {"id": "districts", "name": "行政区划矢量服务", "type": "GeoJSON · 矢量",
             "url": base + "/api/services/districts.geojson",
             "desc": "连云港市 %d 个区县边界，含面积与常住人口属性" % len(districts)},
            {"id": "facilities", "name": "公共服务设施点位服务", "type": "GeoJSON · 矢量",
             "url": base + "/api/services/facilities.geojson",
             "desc": "支持 bbox、category、district 参数过滤，可直接被 GIS 客户端加载"},
            {"id": "coverage", "name": "服务半径覆盖格网服务", "type": "GeoJSON · 栅格化",
             "url": base + "/api/services/coverage.geojson",
             "desc": "0.01° 格网（约 1 km）覆盖强度，支持 category / radius 参数"},
            {"id": "analysis", "name": "可达性分析接口", "type": "JSON · 分析",
             "url": base + "/api/analysis?category=all",
             "desc": "覆盖率、分区差异、盲区、热点、聚类、服务半径敏感性"},
            {"id": "nearby", "name": "身边设施查询（15 分钟生活圈）", "type": "JSON · 分析",
             "url": base + "/api/nearby?lon=119.16&lat=34.60&radius=1500",
             "desc": "按五类返回周边设施与最近距离，判定 1 km 步行圈内是否配齐"},
            {"id": "ai", "name": "大模型智能问答（Function Calling）", "type": "JSON · LLM",
             "url": base + "/api/ai/chat",
             "desc": "POST {question,...}，调用 OpenAI 兼容大模型并驱动本地分析工具"},
            {"id": "llm", "name": "大模型服务状态", "type": "JSON · LLM",
             "url": base + "/api/llm/status",
             "desc": "当前供应商、模型、Key 配置与运行模式（llm / offline）"},
            {"id": "health", "name": "服务健康检查", "type": "JSON · 运维",
             "url": base + "/api/health", "desc": "服务状态、运行时长与数据规模"},
            {"id": "geocode", "name": "地址检索服务（外部 API 代理）", "type": "JSON · Nominatim",
             "url": base + "/api/geo/geocode?q=海州区朝阳东路",
             "desc": "代理调用 OpenStreetMap Nominatim 地理编码，地址转经纬度"},
            {"id": "route", "name": "路网驾车可达服务（外部 API 代理）", "type": "JSON · OSRM",
             "url": base + "/api/geo/route?from=119.16,34.60&to=119.22,34.65",
             "desc": "代理调用 OSRM 公共实例，返回实际路网距离、时间与路线几何"},
            {"id": "wms", "name": "WMS 地图服务能力", "type": "XML · OGC WMS",
             "url": base + "/api/geo/wms",
             "desc": "读取 terrestris OSM-WMS 的 GetCapabilities，可叠加到地图"},
        ]
        return jsonify({"city": cfg.get("city"), "count": len(items), "services": items})

    @app.route("/api/services/districts.geojson")
    # GeoJSON 服务：区县矢量（CORS 开放，可被 QGIS / ArcGIS 直接加载）
    def service_districts():
        resp = jsonify(to_geojson(districts, _district_props))
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Cache-Control"] = "public, max-age=300"
        return resp

    @app.route("/api/services/facilities.geojson")
    # GeoJSON 服务：设施点位，支持 bbox / category / district / year 过滤
    def service_facilities():
        bbox = request.args.get("bbox")
        category = category_arg(request.args.get("category"))
        district = request.args.get("district", "all")
        year = year_arg(request.args.get("year"))

        items = facilities
        if category != "all":
            items = [f for f in items if f["category"] == category]
        if district != "all":
            items = [f for f in items if f["district"] == district]
        if year:
            items = [f for f in items if f["year"] <= year]
        if bbox:
            try:
                minx, miny, maxx, maxy = [float(v) for v in bbox.split(",")]
            except ValueError:
                raise ParamError("bbox 格式应为 minx,miny,maxx,maxy", "bbox")
            items = [f for f in items if minx <= f["lon"] <= maxx and miny <= f["lat"] <= maxy]

        features = [{
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [f["lon"], f["lat"]]},
            "properties": {k: f[k] for k in ("id", "name", "category", "sub_type", "level", "district", "year", "radius")},
        } for f in items]

        resp = jsonify({"type": "FeatureCollection",
                        "features": features,
                        "numberReturned": len(features)})
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    @app.route("/api/services/coverage.geojson")
    # GeoJSON 服务：覆盖格网（0.02° 粗格网，属性为覆盖强度），避免一次下发 7000+ 格网
    def service_coverage():
        category = category_arg(request.args.get("category"))
        radius = radius_arg(request.args.get("radius"))
        year = year_arg(request.args.get("year"))
        cells = engine.coarse_cells(category, radius, year)
        block = 0.02
        features = []
        for c in cells:
            half = block / 2
            features.append({
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [[
                    [c["lon"] - half, c["lat"] - half], [c["lon"] + half, c["lat"] - half],
                    [c["lon"] + half, c["lat"] + half], [c["lon"] - half, c["lat"] + half],
                    [c["lon"] - half, c["lat"] - half],
                ]]},
                "properties": {"coverage_ratio": c["ratio"], "area_km2": c["area"]},
            })
        resp = jsonify({"type": "FeatureCollection", "features": features})
        resp.headers["Access-Control-Allow-Origin"] = "*"
        return resp

    # ------------------------------ 智能问答与报告 ------------------------------ #
    @app.route("/api/ai/chat", methods=["POST"])
    # POST /api/ai/chat  —  问答入口：先走大模型 + Function Calling，失败回落离线规则引擎，
    #  两条路径返回结构一致，前端不需要区分
    def ai_chat():
        payload = request.get_json(silent=True) or {}
        question = payload.get("question", "")
        if not isinstance(question, str):
            raise ParamError("question 必须为字符串", "question")
        if not question.strip():
            # 空问题不消耗大模型额度，直接给引导
            data = chat.answer("", {})
            data["mode"] = "offline"
            return jsonify(data)
        ctx = {
            "category": category_arg(payload.get("category")),
            "radius": radius_arg(payload.get("radius")),
            "year": year_arg(payload.get("year")) or 2025,
        }
        error = ""
        try:
            data = agent.ask(question, ctx)          # 先走大模型 + 工具调用
        except LLMError as e:
            error = e.message
            app.logger.warning("大模型问答失败，回落离线引擎：%s", e.message)
            data = None
        if data:
            data["suggestions"] = chat._suggestions()
            data.setdefault("intent", "llm")
            return jsonify(data)

        data = chat.answer(question, ctx)            # 离线规则引擎兜底
        data["mode"] = "offline"
        if error:
            data["llm_error"] = error
        return jsonify(data)

    @app.route("/api/ai/report")
    # GET /api/ai/report  —  六段式研判报告：大模型成文，异常时回落模板，保证始终有输出
    def ai_report():
        category = category_arg(request.args.get("category"))
        radius = radius_arg(request.args.get("radius"))
        year = year_arg(request.args.get("year"))
        if category == "all" and radius:
            radius = None
        error = ""
        data = None
        try:
            data = agent.report(category, radius, year)   # 大模型依据分析结果成文
        except Exception as e:  # 大模型异常不应拖垮报告
            error = getattr(e, "message", str(e))
            app.logger.warning("大模型报告失败，回落模板：%s", error)
        if not data:
            data = build_report(engine, category, radius, year)
            data["mode"] = "offline"
            if error:
                data["llm_error"] = error
        data.update({"category": category, "radius": radius, "year": year or 2025})
        return jsonify(data)

    @app.route("/api/llm/status")
    # GET /api/llm/status  —  大模型当前供应商、模型名与运行模式（llm / offline）
    def llm_status():
        return jsonify(llm.status())

    @app.route("/api/llm/config", methods=["POST"])
    # POST /api/llm/config  —  运行期写入大模型配置，仅限本机操作，公网部署时禁止修改
    def llm_config():
        """运行时写入大模型配置（仅保存在本机 data/llm_config.json）。"""
        is_local = request.remote_addr in ("127.0.0.1", "::1", "localhost")
        if os.environ.get("RENDER") or (os.environ.get("LLM_API_KEY") and not is_local):
            return jsonify({"error": {
                "code": 403,
                "message": "公网部署模式禁止在线修改大模型配置，请在部署平台环境变量中管理",
            }}), 403
        payload = request.get_json(silent=True) or {}
        new_base = (payload.get("base_url") or "").strip() if isinstance(payload.get("base_url"), str) else ""
        new_key = (payload.get("api_key") or "").strip() if isinstance(payload.get("api_key"), str) else ""
        # 修改 base_url 时如未同时传入新 api_key，清空原 Key，避免把旧 Key 发往新地址
        if new_base and new_base != llm.config.get("base_url") and not new_key:
            llm.config["api_key"] = ""
        for key in ("api_key", "base_url", "model", "provider"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                llm.config[key] = value.strip()
        if "enabled" in payload:
            llm.config["enabled"] = bool(payload["enabled"])
        save = {k: llm.config[k] for k in
                ("enabled", "provider", "base_url", "model", "api_key", "temperature", "max_tokens", "timeout")}
        with open(os.path.join(BASE_DIR, "data", "llm_config.json"), "w", encoding="utf-8") as f:
            json.dump(save, f, ensure_ascii=False, indent=2)
        app.logger.info("大模型配置已更新：provider=%s model=%s enabled=%s",
                        llm.config.get("provider"), llm.config.get("model"), llm.available)
        return jsonify(llm.status())

    # ------------------------------ 外部地理信息服务 API ------------------------------ #
    @app.route("/api/geo/geocode")
    # GET /api/geo/geocode  —  代理 Nominatim：地址 → 候选经纬度
    def geo_geocode():
        keyword = (request.args.get("q") or "").strip()
        if len(keyword) < 2:
            raise ParamError("地址关键词至少 2 个字符", "q")
        try:
            limit = int(request.args.get("limit", "5"))
        except (TypeError, ValueError):
            raise ParamError("limit 必须为整数", "limit")
        if limit < 1 or limit > 10:
            raise ParamError("limit 应在 1~10 之间", "limit")
        try:
            return jsonify(external.geocode(keyword, limit))
        except ExternalError as e:
            return jsonify({"error": {"code": 502, "message": e.message, "service": e.service}}), 502

    @app.route("/api/geo/route")
    # GET /api/geo/route  —  代理 OSRM：起终点 → 路网距离、耗时与轨迹坐标
    def geo_route():
        def point(raw, field):
            parts = (raw or "").split(",")
            if len(parts) != 2:
                raise ParamError("%s 需为“经度,纬度”" % field, field)
            try:
                lon, lat = float(parts[0]), float(parts[1])
            except ValueError:
                raise ParamError("%s 的经纬度必须为数字" % field, field)
            if not (117.0 <= lon <= 121.0 and 33.0 <= lat <= 36.0):
                raise ParamError("%s 坐标超出研究区范围（连云港及周边）" % field, field)
            return lon, lat

        origin = point(request.args.get("from"), "from")
        dest = point(request.args.get("to"), "to")
        try:
            return jsonify(external.route(origin, dest))
        except ExternalError as e:
            return jsonify({"error": {"code": 502, "message": e.message, "service": e.service}}), 502

    @app.route("/api/geo/wms")
    # GET /api/geo/wms  —  读取 OSM-WMS 的 GetCapabilities 图层清单
    def geo_wms():
        try:
            return jsonify(external.wms_layers())
        except ExternalError as e:
            return jsonify({"error": {"code": 502, "message": e.message, "service": e.service}}), 502

    @app.route("/api/ext/calls")
    # GET /api/ext/calls  —  最近的外部 API / 大模型调用日志（状态码、耗时、token）
    def ext_calls():
        try:
            limit = int(request.args.get("limit", "10"))
        except (TypeError, ValueError):
            raise ParamError("limit 必须为整数", "limit")
        return jsonify({"count": len(external.calls), "calls": external.recent(max(1, min(limit, 20)))})

    # ------------------------------ 异常处理 ------------------------------ #
    @app.errorhandler(ParamError)
    # 统一异常处理：参数错误 → 400，并带上出错字段，前端可定位到具体输入框
    def handle_param_error(e):
        app.logger.warning("参数校验失败：%s (%s)", e.message, e.field)
        return jsonify({"error": {"code": 400, "message": e.message, "field": e.field}}), 400

    @app.errorhandler(404)
    # 404：未匹配路由也返回 JSON，避免前端拿到 HTML 错误页解析失败
    def handle_404(e):
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": 404, "message": "接口不存在：%s" % request.path}}), 404
        return render_template("index.html", city=cfg.get("city", "")), 200

    @app.errorhandler(405)
    # 405：方法不允许，提示正确的请求动词
    def handle_405(e):
        return jsonify({"error": {"code": 405, "message": "请求方法不被允许"}}), 405

    @app.errorhandler(Exception)
    # 500：兜底异常，记录堆栈但只把可读信息返给前端
    def handle_500(e):
        app.logger.exception("未捕获异常：%s", e)
        if request.path.startswith("/api/"):
            return jsonify({"error": {"code": 500, "message": "服务内部错误，请稍后重试"}}), 500
        return "服务内部错误", 500

    @app.after_request
    # 响应后处理：统一 CORS 头、JSON 编码与访问日志
    def after_request(resp):
        resp.headers.setdefault("X-Service", "GeoAccess-AI")
        return resp

    # 把引擎挂到 app 上，供调试或其他模块复用
    app.extensions["engine"] = engine
    app.extensions["store"] = store
    return app


def local_ip():
    """获取本机局域网 IP，用于在控制台打印可访问的服务地址。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


if __name__ == "__main__":
    application = create_app()
    port = int(os.environ.get("PORT", "5000"))
    print("=" * 62)
    print(" GeoAccess AI · 连云港市公共服务设施可达性智能分析平台")
    print(" 本机访问：http://127.0.0.1:%d" % port)
    print(" 局域网访问：http://%s:%d" % (local_ip(), port))
    print("=" * 62)
    application.run(host="0.0.0.0", port=port, debug=False, threaded=True)
