# -*- coding: utf-8 -*-
"""
可达性分析引擎
==============
核心能力（对应当前主题“公共服务设施可达性与覆盖分析”）：
1. 服务半径可达性分析：以设施点为圆心、按类别服务半径生成缓冲区，
   统计研究区格网的覆盖面积、覆盖人口比例；
2. 覆盖盲区识别：对未被任何缓冲区覆盖的格网做连通域标记，输出成片盲区
   的位置、面积与所属区县；
3. 核密度热点识别：对设施点做 2 km 带宽的核密度估计，按均值±标准差分级
   为“热点 / 次热 / 一般 / 次冷 / 冷点”，刻画设施的空间集聚格局；
4. 设施空间聚类：DBSCAN 识别高密度设施簇，给出簇中心与主导类别；
5. 建设时序演进：按 2000/2010/2015/2020/2025 五个时点，回溯覆盖率与设施数量的变化。

计算口径说明（写入分析结果，便于前端与文档标注）：
- 距离采用球面近似的欧氏直线距离（未接入路网，属“直线缓冲区”口径）；
- 每区县人口在其格网间均摊，用于人口加权覆盖率；
- 格网 0.01°×0.01°，在本市纬度带约 0.92~1.11 km。
"""
import math
import threading
from functools import lru_cache

import numpy as np
from scipy import ndimage

from core.geo import build_grid, polygon_area_km2

# 各类设施的默认服务半径（米，代表值；实际测算按设施子类型的半径，见设施数据）
DEFAULT_RADIUS = {
    "医疗卫生": 1000,
    "基础教育": 1000,
    "文化服务": 1200,
    "体育健身": 1000,
    "公园绿地": 800,
}
CATEGORIES = list(DEFAULT_RADIUS.keys())
CAT_COLORS = {
    "医疗卫生": "#e0533d",
    "基础教育": "#2f7ed8",
    "文化服务": "#8b5cf6",
    "体育健身": "#f2a33c",
    "公园绿地": "#2fa36b",
}
EPOCHS = [2000, 2010, 2015, 2020, 2025]


class AnalysisEngine:
    """分析引擎：进程内单例，内部缓存，避免每次请求重复计算。"""

    def __init__(self, districts, facilities, cfg, step=0.01):
        self.cfg = cfg
        self.districts = districts
        self.facilities = facilities
        self.step = step

        # 设施属性转为 NumPy 数组，后续按条件切片做向量化计算
        self.f_lon = np.array([f["lon"] for f in facilities], dtype=np.float64)
        self.f_lat = np.array([f["lat"] for f in facilities], dtype=np.float64)
        self.f_cat = np.array([f["category"] for f in facilities])
        self.f_district = np.array([f["district"] for f in facilities])
        self.f_year = np.array([f["year"] for f in facilities], dtype=np.int32)
        # 每个设施自带服务半径（按设施子类型设定：市级设施覆盖更大范围）
        self.f_radius = np.array([f.get("radius", 1000) for f in facilities], dtype=np.float64)

        self.grid = build_grid(districts, step=step)
        self.mask = self.grid["mask"]
        self.lon = self.grid["lon"][self.mask]
        self.lat = self.grid["lat"][self.mask]
        self.area = self.grid["area"][self.mask]
        self.didx = self.grid["district_idx"][self.mask]

        self.district_names = [d["name"] for d in districts]
        self.population = {
            d["name"]: float(cfg.get("population_wan", {}).get(d["name"], 0.0)) * 10000
            for d in districts
        }
        # 格网人口：假设人口向区县中心（城区）集聚，用随距离衰减的权重分配，
        # 比“区内均摊”更接近真实的人口分布，人口覆盖率才有参考价值
        self.cell_pop = np.zeros_like(self.area)
        for i, name in enumerate(self.district_names):
            sel = self.didx == i
            if not sel.any():
                continue
            cx, cy = self.districts[i]["center"]
            d_lon = (self.lon[sel] - cx) * 111.320 * np.cos(np.radians(self.lat[sel]))
            d_lat = (self.lat[sel] - cy) * 110.574
            dist = np.sqrt(d_lon ** 2 + d_lat ** 2)
            scale = max(1.0, math.sqrt(self.area[sel].sum() / math.pi) / 3.0)  # 城区衰减尺度
            w = 0.08 + np.exp(-dist / scale)
            self.cell_pop[sel] = self.population[name] * w / w.sum()

        self.total_area = float(self.area.sum())
        self.total_pop = float(sum(self.population.values()))
        self.geo_area = sum(polygon_area_km2(d["polys"]) for d in districts)

        self._lock = threading.Lock()
        self._cache = {}
        self._timeline_cache = {}
        self._breakdown_cache = {}

    # ------------------------------------------------------------------ #
    # 基础统计
    # ------------------------------------------------------------------ #
    def select(self, category="all", year=None):
        """按类别与建设年份筛选设施下标。"""
        sel = np.ones(len(self.facilities), dtype=bool)
        if category and category != "all":
            sel &= self.f_cat == category
        if year:
            sel &= self.f_year <= int(year)
        return np.where(sel)[0]

    def radii_for(self, category, radius=None):
        """返回本次测算的半径口径说明（实际覆盖计算按设施子类型半径）。

        radius 仅在“选定单一类别”时生效，表示把该类设施统一按此半径测算，
        便于做“半径变化对覆盖率影响”的敏感性分析。
        """
        if radius and category != "all":
            return {"policy": "uniform", "uniform": float(radius),
                    "by_category": {category: float(radius)}}
        return {"policy": "per_subtype",
                "by_category": {c: DEFAULT_RADIUS[c] / 1000.0 for c in CATEGORIES}}

    def coverage_mask(self, idx, uniform_radius=None):
        """计算覆盖掩码：被任一设施的服务半径覆盖到的格网即为“可达”。

        用逐点累加的方式实现“多设施缓冲区的并集”，避免重复计算同一设施的距离。
        """
        covered = np.zeros(len(self.lon), dtype=bool)
        if len(idx) == 0:
            return covered

        cos_lat = np.cos(np.radians(self.lat))
        for i in idx:
            dx = (self.lon - self.f_lon[i]) * cos_lat * 111.320
            dy = (self.lat - self.f_lat[i]) * 110.574
            d = np.sqrt(dx * dx + dy * dy)
            r = (uniform_radius / 1000.0) if uniform_radius else (self.f_radius[i] / 1000.0)
            covered |= d <= r
        return covered

    # ------------------------------------------------------------------ #
    # 主分析入口
    # ------------------------------------------------------------------ #
    def run(self, category="all", radius=None, year=None):
        key = (category, radius, year)
        with self._lock:
            if key in self._cache:
                return self._cache[key]

        idx = self.select(category, year)
        policy = self.radii_for(category, radius)
        uniform = radius if (radius and category != "all") else None
        covered = self.coverage_mask(idx, uniform)

        covered_area = float(self.area[covered].sum())
        covered_pop = float(self.cell_pop[covered].sum())
        ratio = covered_area / self.total_area if self.total_area else 0.0
        pop_ratio = covered_pop / self.total_pop if self.total_pop else 0.0

        districts = self._district_stats(idx, covered)
        gaps = self._gaps(covered)
        hotspots = self._hotspots(idx)
        clusters = self._clusters(idx)

        result = {
            "meta": {
                "category": category,
                "radius": radius,
                "year": year,
                "step_deg": self.step,
                "cell_size_km": 1.0,
                "cells_inside": int(self.mask.sum()),
                "facility_count": int(len(idx)),
                "method": "直线缓冲区 + 规则格网统计",
                "data_note": self.cfg.get("city", "") + " 教学示例数据",
            },
            "coverage": {
                "ratio": round(ratio, 4),
                "pop_ratio": round(pop_ratio, 4),
                "covered_area": round(covered_area, 1),
                "total_area": round(self.total_area, 1),
                "covered_pop": round(covered_pop / 10000, 1),
                "total_pop": round(self.total_pop / 10000, 1),
                "uncovered_area": round(self.total_area - covered_area, 1),
                "radii": policy,
            },
            "districts": districts,
            "gaps": gaps,
            "hotspots": hotspots,
            "clusters": clusters,
            "timeline": self.timeline(category),
            "breakdown": self.breakdown(year),
            "facility_total": len(self.facilities),
        }
        with self._lock:
            if len(self._cache) > 64:  # 简易容量控制，避免长跑内存膨胀
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = result
        return result

    # ------------------------------------------------------------------ #
    # 分区统计
    # ------------------------------------------------------------------ #
    def _district_stats(self, idx, covered):
        out = []
        for i, name in enumerate(self.district_names):
            sel = self.didx == i
            area = float(self.area[sel].sum())
            cov_area = float(self.area[sel & covered].sum())
            cov_pop = float(self.cell_pop[sel & covered].sum())
            out.append({
                "name": name,
                "area": round(area, 1),
                "covered_area": round(cov_area, 1),
                "ratio": round(cov_area / area, 4) if area else 0.0,
                "pop": round(self.population[name] / 10000, 1),
                "covered_pop": round(cov_pop / 10000, 1),
                "pop_ratio": round(cov_pop / self.population[name], 4) if self.population[name] else 0.0,
                "count": int((self.f_district[idx] == name).sum()),
            })
        # 覆盖率由高到低排序，便于排名与图表直接使用
        out.sort(key=lambda x: x["ratio"], reverse=True)
        return out

    # ------------------------------------------------------------------ #
    # 覆盖盲区
    # ------------------------------------------------------------------ #
    def _gaps(self, covered):
        """以二维格网做连通域标记，识别成片盲区。

        注意：covered 是按“区内格网”压缩后的一维数组，需先还原到 (ny, nx) 的
        完整格网，才能与格网行列结构对齐做连通域分析。
        """
        ny, nx = self.grid["shape"]
        inside2d = (self.grid["district_idx"] >= 0).reshape(ny, nx)

        covered2d = np.zeros((ny, nx), dtype=bool)
        covered2d[inside2d] = covered

        # 完整的面积栅格与区县索引栅格（区外为 0 / -1）
        area2d = np.zeros((ny, nx), dtype=np.float64)
        area2d[inside2d] = self.area
        didx2d = self.grid["district_idx"].reshape(ny, nx)

        gap2d = inside2d & ~covered2d
        labels, n = ndimage.label(gap2d, structure=np.ones((3, 3), dtype=int))

        patches = []
        if n > 0:
            sizes = ndimage.sum(area2d, labels, range(1, n + 1))
            order = np.argsort(sizes)[::-1][:8]
            for li in order:
                lab = int(li) + 1
                cells = np.argwhere(labels == lab)
                if len(cells) == 0:
                    continue
                cy_i, cx_i = cells.mean(axis=0)
                lon = float(self.grid["lons"][int(round(cx_i))])
                lat = float(self.grid["lats"][int(round(cy_i))])
                di = didx2d[labels == lab]
                di = di[di >= 0]
                # 大盲区往往跨多个区县，只报“面积最大的所属区”会误导，
                # 这里同时给出各区县占比，供文案判断是否属于跨区连片盲区
                counts = np.bincount(di, minlength=len(self.district_names)) if len(di) else []
                total = int(counts.sum()) if len(di) else 0
                shares = []
                if total:
                    for k in np.argsort(counts)[::-1]:
                        if counts[k] == 0:
                            continue
                        shares.append({"name": self.district_names[int(k)],
                                       "share": round(float(counts[k]) / total, 3)})
                dname = shares[0]["name"] if shares else "未知"
                cross = len([s for s in shares if s["share"] >= 0.1]) > 1
                patches.append({
                    "area": round(float(area2d[labels == lab].sum()), 1),
                    "lon": round(lon, 4),
                    "lat": round(lat, 4),
                    "district": dname,
                    "districts": shares[:3],
                    "cross": cross,
                    "cells": int(len(cells)),
                })

        # 为前端渲染准备“粗格网”盲区（0.02°），避免一次返回上万个小矩形
        gap_idx = np.where(~covered)[0]
        cells_out = []
        if len(gap_idx):
            key = (np.floor(self.lon[gap_idx] / 0.02).astype(int) * 100000
                   + np.floor(self.lat[gap_idx] / 0.02).astype(int))
            uniq, inv = np.unique(key, return_inverse=True)
            for k, ui in zip(uniq, range(len(uniq))):
                sel = gap_idx[inv == ui]
                if len(sel) < 2:  # 面积过小的零碎格网不单独绘制
                    continue
                cells_out.append({
                    "lon": round(float(self.lon[sel].mean()), 3),
                    "lat": round(float(self.lat[sel].mean()), 3),
                })
                if len(cells_out) >= 1200:
                    break

        gap_area = float(self.area[~covered].sum())
        return {
            "area": round(gap_area, 1),
            "percent": round(gap_area / self.total_area, 4) if self.total_area else 0.0,
            "patch_count": int(n),
            "patches": patches,
            "cells": cells_out,
        }

    # ------------------------------------------------------------------ #
    # 核密度热点
    # ------------------------------------------------------------------ #
    def _hotspots(self, idx):
        ny, nx = self.grid["shape"]
        cnt = np.zeros((ny, nx), dtype=np.float32)
        if len(idx):
            ci = ((self.f_lat[idx] - (self.grid["lats"][-1] - self.step / 2)) / self.step).astype(int)
            cj = ((self.f_lon[idx] - (self.grid["lons"][0] - self.step / 2)) / self.step).astype(int)
            ci = np.clip(ci, 0, ny - 1)
            cj = np.clip(cj, 0, nx - 1)
            np.add.at(cnt, (ci, cj), 1)

        # 高斯核近似核密度估计：带宽 2 km ≈ 2 个格网
        dens = ndimage.gaussian_filter(cnt, sigma=2.0, mode="constant")
        inside = (self.grid["district_idx"] >= 0).reshape(ny, nx)
        vals = dens[inside]

        mean, sd = float(vals.mean()), float(vals.std() or 1e-9)
        breaks = [mean - 1.5 * sd, mean - 0.5 * sd, mean + 0.5 * sd, mean + 1.5 * sd]

        cells, levels = [], {"热点": 0, "次热": 0, "一般": 0, "次冷": 0, "冷点": 0}
        ys, xs = np.where(inside)
        for y, x in zip(ys, xs):
            v = float(dens[y, x])
            if v >= breaks[3]:
                lv = "热点"
            elif v >= breaks[2]:
                lv = "次热"
            elif v >= breaks[1]:
                lv = "一般"
            elif v >= breaks[0]:
                lv = "次冷"
            else:
                lv = "冷点"
            levels[lv] += 1
            # 仅输出非“一般”格网，降低传输量并突出结构
            if lv != "一般":
                cells.append({"lon": round(float(self.grid["lons"][x]), 3),
                              "lat": round(float(self.grid["lats"][y]), 3),
                              "level": lv,
                              "value": round(v, 3)})
        return {
            "bandwidth_km": 2.0,
            "mean": round(mean, 3),
            "sd": round(sd, 3),
            "breaks": [round(b, 3) for b in breaks],
            "levels": levels,
            "hot_cells": levels["热点"] + levels["次热"],
            "cells": cells,
        }

    # ------------------------------------------------------------------ #
    # DBSCAN 空间聚类
    # ------------------------------------------------------------------ #
    def _clusters(self, idx):
        if len(idx) < 5:
            return []
        # 投影到公里平面
        lat0 = float(self.f_lat[idx].mean())
        kx = 111.320 * math.cos(math.radians(lat0))
        pts = np.column_stack([(self.f_lon[idx] - self.f_lon[idx].mean()) * kx,
                               (self.f_lat[idx] - lat0) * 110.574])

        eps, min_samples = 1.2, 6
        n = len(pts)
        d = np.sqrt(((pts[:, None, :] - pts[None, :, :]) ** 2).sum(axis=2))
        neighbors = [np.where(d[i] <= eps)[0] for i in range(n)]

        labels = np.full(n, -1, dtype=int)
        visited = np.zeros(n, dtype=bool)
        cluster_id = 0
        for i in range(n):
            if visited[i]:
                continue
            visited[i] = True
            if len(neighbors[i]) < min_samples:
                continue
            seeds = list(neighbors[i])
            labels[i] = cluster_id
            k = 0
            while k < len(seeds):
                j = seeds[k]
                if not visited[j]:
                    visited[j] = True
                    if len(neighbors[j]) >= min_samples:
                        seeds.extend([q for q in neighbors[j] if q not in seeds])
                if labels[j] == -1:
                    labels[j] = cluster_id
                k += 1
            cluster_id += 1

        out = []
        for cid in range(cluster_id):
            sel = labels == cid
            if sel.sum() < min_samples:
                continue
            sub_idx = idx[sel]
            cats = self.f_cat[sub_idx]
            vals, counts = np.unique(cats, return_counts=True)
            out.append({
                "count": int(sel.sum()),
                "lon": round(float(self.f_lon[sub_idx].mean()), 4),
                "lat": round(float(self.f_lat[sub_idx].mean()), 4),
                "radius_km": round(float(d[sel][:, sel].max() / 2) if sel.sum() > 1 else 0.0, 2),
                "main_category": str(vals[counts.argmax()]),
                "district": str(np.bincount([self.district_names.index(x) for x in self.f_district[sub_idx]]).argmax()),
            })
        out.sort(key=lambda x: x["count"], reverse=True)
        return out[:15]

    # ------------------------------------------------------------------ #
    # 时序演进与分类别覆盖
    # ------------------------------------------------------------------ #
    def timeline(self, category="all"):
        """给定时点序列内各类别的覆盖率与设施数量。

        注意必须按当前类别统计：若固定用“全部类别”，单类别报告会出现
        “覆盖 9.4% 但时序里 25.1%、设施 484 个”的口径冲突。
        """
        if category in self._timeline_cache:
            return self._timeline_cache[category]
        out = []
        for ep in EPOCHS:
            idx = self.select(category, ep)
            cov = self.coverage_mask(idx)
            out.append({
                "year": ep,
                "ratio": round(float(self.area[cov].sum() / self.total_area), 4),
                "count": int(len(idx)),
            })
        self._timeline_cache[category] = out
        return out

    def breakdown(self, year=None):
        """各类设施在当前时点的覆盖率（用于分类别对比图）。"""
        key = year
        if key in self._breakdown_cache:
            return self._breakdown_cache[key]
        out = []
        for c in CATEGORIES:
            idx = self.select(c, year)
            cov = self.coverage_mask(idx)
            out.append({
                "category": c,
                "ratio": round(float(self.area[cov].sum() / self.total_area), 4),
                "count": int(len(idx)),
                "radius": DEFAULT_RADIUS[c],
                "color": CAT_COLORS[c],
            })
        self._breakdown_cache[key] = out
        return out

    # ------------------------------------------------------------------ #
    # 粗格网覆盖率（用于对外发布的覆盖服务）
    # ------------------------------------------------------------------ #
    def coarse_cells(self, category="all", radius=None, year=None, block=0.02):
        """把 0.01° 精细格网聚合成 0.02° 粗格网，输出每块的平均覆盖率。

        对外发布服务时既保证数据量可控（约千级要素），又能表达覆盖格局。
        """
        cov = self.coverage_mask(self.select(category, year),
                                 radius if (radius and category != "all") else None)
        gx = np.floor(self.lon / block).astype(int)
        gy = np.floor(self.lat / block).astype(int)
        key = gx * 100000 + gy
        uniq, inv = np.unique(key, return_inverse=True)
        out = []
        for k, ui in zip(uniq, range(len(uniq))):
            sel = inv == ui
            area = float(self.area[sel].sum())
            covered = float(self.area[sel & cov].sum())
            out.append({
                "lon": round(float(self.lon[sel].mean()), 4),
                "lat": round(float(self.lat[sel].mean()), 4),
                "area": round(area, 2),
                "ratio": round(covered / area, 3) if area else 0.0,
                "block": block,
            })
        return out

    # ------------------------------------------------------------------ #
    # 供 AI 报告与问答调用的摘要
    # ------------------------------------------------------------------ #
    def summary(self, category="all", radius=None, year=None):
        """返回便于语言化表达的分析摘要（百分比、排名、盲区、热点）。"""
        r = self.run(category, radius, year)
        ds = r["districts"]
        best, worst = ds[0], ds[-1]
        timeline = r["timeline"]
        gain = (timeline[-1]["ratio"] - timeline[0]["ratio"]) if timeline else 0.0
        return {
            "ratio": r["coverage"]["ratio"],
            "pop_ratio": r["coverage"]["pop_ratio"],
            "covered_pop": r["coverage"]["covered_pop"],
            "total_pop": r["coverage"]["total_pop"],
            "total_area": r["coverage"]["total_area"],
            "gap_area": r["gaps"]["area"],
            "gap_percent": r["gaps"]["percent"],
            "gap_patches": r["gaps"]["patches"][:3],
            "hot_cells": r["hotspots"]["hot_cells"],
            "levels": r["hotspots"]["levels"],
            "best": best,
            "worst": worst,
            "districts": ds,
            "clusters": r["clusters"][:3],
            "timeline": timeline,
            "gain": round(gain, 4),
            "facility_count": r["meta"]["facility_count"],
            "breakdown": r["breakdown"],
            "radius_policy": r["coverage"]["radii"],
        }
