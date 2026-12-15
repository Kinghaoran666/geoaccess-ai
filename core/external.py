# -*- coding: utf-8 -*-
"""
外部地理信息服务 API 客户端
============================
课程要求“调取或构建 AI+地理信息服务”，本模块负责“调取”部分：
  1. Nominatim 地理编码（OpenStreetMap 官方服务）—— 地址 → 经纬度；
  2. OSRM 路径规划（Open Source Routing Machine 公共实例）—— 实际路网驾车距离与时间；
  3. terrestris OSM-WMS —— OGC WMS 的 GetCapabilities，用于叠加外部地图服务。

设计要点：
  * 所有请求带 User-Agent（Nominatim 使用条款要求），超时 8 秒，失败抛出 ExternalError；
  * 结果做 60 秒内存缓存，避免重复点击把公共实例打爆；
  * 每次调用记录服务名、URL、HTTP 状态、耗时、响应字节数，供前端“调用日志”展示，
    也便于文档中给出真实的请求与响应证据；
  * 外部服务不可用时只影响本模块，覆盖分析、检索等本地能力不受影响。
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

UA = "GeoAccessAI/1.0 (Lianyungang course project)"
NOMINATIM = "https://nominatim.openstreetmap.org"
OSRM = "https://router.project-osrm.org"
OSM_WMS = "https://ows.terrestris.de/osm/service"
CACHE_TTL = 60


class ExternalError(Exception):
    """外部服务调用失败（网络不可达、超时、返回异常）。"""

    def __init__(self, message, service=""):
        super().__init__(message)
        self.message = message
        self.service = service


def system_proxy():
    """读取 Windows 系统代理（教学机常需经本机代理访问境外服务）。

    非 Windows 环境回退到 HTTPS_PROXY 环境变量；未配置代理返回 None。
    """
    if os.name != "nt":
        return os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
        server, _ = winreg.QueryValueEx(key, "ProxyServer")
        winreg.CloseKey(key)
        if not enabled or not server:
            return None
        if "=" in server:
            parts = dict(p.split("=", 1) for p in server.split(";") if "=" in p)
            server = parts.get("https") or parts.get("http") or ""
        if not server:
            return None
        return server if server.startswith("http") else "http://" + server
    except (OSError, ValueError):
        return None


def open_url(req, timeout=8):
    """优先走系统代理，失败再直连，返回可用的 HTTP 响应对象。

    顺序很重要：部分网络下直连会一直等到超时，先走代理可把一次请求
    从十几秒降到 0.4 秒左右。
    """
    proxy = system_proxy()
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        try:
            return opener.open(req, timeout=timeout)
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
    return urllib.request.urlopen(req, timeout=timeout)


class ExternalService:
    def __init__(self, log_size=40):
        self.calls = deque(maxlen=log_size)
        self._cache = {}
        self._lock = threading.Lock()

    # ------------------------------ 基础请求 ------------------------------ #
    def _get(self, service, url, params=None, timeout=8, accept="application/json"):
        query = ("?" + urllib.parse.urlencode(params, safe=",;")) if params else ""
        full = url + query
        now = time.time()
        with self._lock:
            hit = self._cache.get(full)
            if hit and now - hit[0] < CACHE_TTL:
                return hit[1], hit[2], True

        started = time.time()
        record = {"service": service, "url": full,
                  "time": time.strftime("%H:%M:%S"), "cached": False}
        try:
            req = urllib.request.Request(full, headers={"User-Agent": UA, "Accept": accept})
            with open_url(req, timeout) as resp:
                status = resp.status
                body = resp.read()
            cost = int((time.time() - started) * 1000)
            record.update({"status": status, "ms": cost, "bytes": len(body)})
        except urllib.error.HTTPError as e:
            record.update({"status": e.code, "ms": int((time.time() - started) * 1000),
                           "bytes": 0, "error": "HTTP %d" % e.code})
            self._push(record)
            raise ExternalError("外部服务返回 HTTP %d（%s）" % (e.code, service), service)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            record.update({"status": 0, "ms": int((time.time() - started) * 1000),
                           "bytes": 0, "error": str(getattr(e, "reason", e))[:120]})
            self._push(record)
            raise ExternalError("无法连接外部服务（%s），请检查网络后重试" % service, service)

        self._push(record)
        with self._lock:
            self._cache[full] = (now, body, record)
        return body, record, False

    def _push(self, record):
        with self._lock:
            self.calls.appendleft(record)

    def record_call(self, service, url, status, ms, size=0, extra=None, error=""):
        """供其他模块（如大模型客户端）写入同一条调用日志。"""
        record = {"service": service, "url": url, "time": time.strftime("%H:%M:%S"),
                  "status": status, "ms": ms, "bytes": size, "cached": False}
        if error:
            record["error"] = error
        if extra:
            record.update(extra)
        self._push(record)
        return record

    # ------------------------------ 1. 地理编码 ------------------------------ #
    def geocode(self, keyword, limit=5):
        body, record, cached = self._get(
            "Nominatim 地理编码", NOMINATIM + "/search",
            {"q": keyword, "format": "jsonv2", "limit": limit, "addressdetails": 1,
             "accept-language": "zh-CN", "countrycodes": "cn"})
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ExternalError("外部服务返回内容无法解析", "Nominatim 地理编码")
        items = []
        for row in data[:limit]:
            items.append({
                "name": (row.get("name") or keyword).strip(),
                "address": row.get("display_name", ""),
                "lon": float(row["lon"]), "lat": float(row["lat"]),
                "type": row.get("type", ""),
                "category": row.get("category", ""),
            })
        record = dict(record, cached=cached)
        return {"query": keyword, "count": len(items), "items": items, "call": record}

    # ------------------------------ 2. 路网路径 ------------------------------ #
    def route(self, origin, dest, profile="driving"):
        lon1, lat1 = origin
        lon2, lat2 = dest
        url = "%s/route/v1/%s/%.6f,%.6f;%.6f,%.6f" % (OSRM, profile, lon1, lat1, lon2, lat2)
        body, record, cached = self._get(
            "OSRM 路径规划", url,
            {"overview": "full", "geometries": "geojson", "steps": "false", "alternatives": "false"})
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ExternalError("外部服务返回内容无法解析", "OSRM 路径规划")
        if data.get("code") != "Ok" or not data.get("routes"):
            raise ExternalError("未能规划出路线：%s" % data.get("code", "未知原因"), "OSRM 路径规划")
        r = data["routes"][0]
        return {
            "distance_m": round(r["distance"], 1),
            "distance_km": round(r["distance"] / 1000.0, 2),
            "duration_s": round(r["duration"], 1),
            "duration_min": round(r["duration"] / 60.0, 1),
            "geometry": r["geometry"],
            "origin": {"lon": lon1, "lat": lat1},
            "dest": {"lon": lon2, "lat": lat2},
            "call": dict(record, cached=cached),
        }

    # ------------------------------ 3. WMS 能力 ------------------------------ #
    def wms_layers(self):
        body, record, cached = self._get(
            "OGC WMS GetCapabilities", OSM_WMS,
            {"service": "WMS", "version": "1.3.0", "request": "GetCapabilities"},
            accept="application/xml")
        text = body.decode("utf-8", "ignore")
        blocks = re.findall(r"<(?:w:)?Layer\b[^>]*>(.*?)</(?:w:)?Layer>", text, re.S)
        layers, titles = [], []
        for block in blocks:
            name = re.search(r"<(?:w:)?Name>(.*?)</(?:w:)?Name>", block, re.S)
            title = re.search(r"<(?:w:)?Title>(.*?)</(?:w:)?Title>", block, re.S)
            if not name:
                continue
            layers.append({"name": name.group(1).strip(),
                           "title": (title.group(1).strip() if title else name.group(1).strip())})
            titles.append(layers[-1]["title"])
            if len(layers) >= 12:
                break
        return {"service": "terrestris OSM-WMS", "version": "1.3.0",
                "count": len(layers), "layers": layers, "call": dict(record, cached=cached)}

    # ------------------------------ 调用日志 ------------------------------ #
    def recent(self, limit=10):
        with self._lock:
            return list(self.calls)[:max(1, min(limit, len(self.calls) or 1))] if self.calls else []
