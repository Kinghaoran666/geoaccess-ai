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
5. 服务半径敏感性：固定设施集合，把统一服务半径从 500 m 扫到 3000 m，
   观察覆盖率随半径的变化，用于回答“半径设多大合适”。
   （原「建设时序演进」维度已取消：高德 POI 不含竣工年份，时间维度不可得）

计算口径说明（写入分析结果，便于前端与文档标注）：
- 距离采用球面近似的欧氏直线距离（未接入路网，属“直线缓冲区”口径）；
- 每区县人口按到区县中心距离指数衰减分配至格网，用于人口加权覆盖率；
- 格网 0.01°×0.01°，在本市纬度带约 0.92~1.11 km。
"""
import math
import threading
from functools import lru_cache

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from core.geo import build_grid, point_in_polygons, polygon_area_km2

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
        self._sens_cache = {}
        self._breakdown_cache = {}
        self._supply_cache = {}
        self._siting_cache = {}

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
                "data_note": self.cfg.get("facility_note") or (self.cfg.get("city", "") + " 设施点位数据"),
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
            "sensitivity": self.sensitivity(category),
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
            # lats 从北到南递减（第 0 行为最北端），行号需从最北边界向下计算
            ci = ((self.grid["lats"][0] + self.step / 2 - self.f_lat[idx]) / self.step).astype(int)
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
        # 用 KD 树按半径查询邻居，避免构造 n×n 距离矩阵占用约 290 MB 内存
        tree = cKDTree(pts)
        neighbors = tree.query_ball_point(pts, r=eps)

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
            seen = set(seeds)
            labels[i] = cluster_id
            k = 0
            while k < len(seeds):
                j = seeds[k]
                if not visited[j]:
                    visited[j] = True
                    if len(neighbors[j]) >= min_samples:
                        for q in neighbors[j]:
                            if q not in seen:
                                seen.add(q)
                                seeds.append(q)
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
            sub_pts = pts[sel]
            center = sub_pts.mean(axis=0)
            rad = float(np.sqrt(((sub_pts - center) ** 2).sum(axis=1)).max()) if len(sub_pts) > 1 else 0.0
            cats = self.f_cat[sub_idx]
            vals, counts = np.unique(cats, return_counts=True)
            out.append({
                "count": int(sel.sum()),
                "lon": round(float(self.f_lon[sub_idx].mean()), 4),
                "lat": round(float(self.f_lat[sub_idx].mean()), 4),
                "radius_km": round(rad, 2),
                "main_category": str(vals[counts.argmax()]),
                "district": self.district_names[int(np.bincount(
                    [self.district_names.index(x) for x in self.f_district[sub_idx]]).argmax())],
            })
        out.sort(key=lambda x: x["count"], reverse=True)
        return out[:15]

    # ------------------------------------------------------------------ #
    # 服务半径敏感性与分类别覆盖
    # ------------------------------------------------------------------ #
    def sensitivity(self, category="all"):
        """服务半径敏感性：统一半径从 500 m 扫到 3000 m，看覆盖率与覆盖人口如何变化。

        固定设施集合、只改统一半径，可以回答两个问题：
        ① 现状半径口径下的覆盖率是否稳定（曲线是否处在陡升段）；
        ② 放宽半径带来的边际收益有多大，即“密度不够，靠半径补”的空间有多少。
        """
        if category in self._sens_cache:
            return self._sens_cache[category]
        idx = self.select(category)
        out = []
        for r in (500, 800, 1000, 1500, 2000, 3000):
            cov = self.coverage_mask(idx, uniform_radius=r)
            area_ratio = float(self.area[cov].sum() / self.total_area) if self.total_area else 0.0
            pop_ratio = float(self.cell_pop[cov].sum() / self.total_pop) if self.total_pop else 0.0
            out.append({
                "radius": r,
                "ratio": round(area_ratio, 4),
                "pop_ratio": round(pop_ratio, 4),
                "count": int(len(idx)),
            })
        self._sens_cache[category] = out
        return out

    # ------------------------------------------------------------------ #
    # 供需平衡与 15 分钟达标率
    # ------------------------------------------------------------------ #
    SUPPLY_TIERS = (
        (0.85, "良好", "#2f9e6e"),
        (0.70, "基本达标", "#8fbf47"),
        (0.50, "不足", "#e8a33d"),
        (0.00, "严重不足", "#d9534f"),
    )

    def supply(self, walk=1000, target=0.8):
        """按区县算“供需比”和“15 分钟步行达标率”。

        口径（写进报告，便于复现）：
        - 达标：格网中心到任一设施直线距离 ≤ walk 米（默认 1000 米，约步行 15 分钟，
          按 4 km/h 计）。这里对所有设施统一用步行半径，不用分级服务半径，
          因为考察的是“居民走得到”，不是“设施按等级该服务多远”。
        - 供需比：每万人设施数 = 设施数 / 常住人口（万人），用于横向比较区县之间
          设施配置的丰裕程度；它不考虑设施规模，只反映“数量供给”。
        - 达标线：人口覆盖率 80%（target），低于即判为未达标，并给出缺口人口。
        """
        key = (walk, target)
        with self._lock:
            if key in self._supply_cache:
                return self._supply_cache[key]

        idx = self.select("all")
        covered = self.coverage_mask(idx, uniform_radius=walk)

        districts = []
        for i, name in enumerate(self.district_names):
            sel = self.didx == i
            pop = self.population[name]
            cov_pop = float(self.cell_pop[sel & covered].sum())
            count = int((self.f_district[idx] == name).sum())
            ratio = (cov_pop / pop) if pop else 0.0
            tier = next((t for t in self.SUPPLY_TIERS if ratio >= t[0]), self.SUPPLY_TIERS[-1])
            districts.append({
                "name": name,
                "count": count,
                "pop": round(pop / 10000, 1),
                "per_wan": round(count / (pop / 10000), 2) if pop else 0.0,
                "pop_ratio": round(ratio, 4),
                "ok": ratio >= target,
                "tier": tier[1],
                "color": tier[2],
                "gap_pop": round(max(0.0, (target - ratio) * pop) / 10000, 1),
            })

        total_pop = self.total_pop
        cov_pop_all = float(self.cell_pop[covered].sum())
        city_ratio = cov_pop_all / total_pop if total_pop else 0.0
        city = {
            "count": int(len(idx)),
            "pop": round(total_pop / 10000, 1),
            "per_wan": round(len(idx) / (total_pop / 10000), 2) if total_pop else 0.0,
            "pop_ratio": round(city_ratio, 4),
            "ok": city_ratio >= target,
            "gap_pop": round(max(0.0, (target - city_ratio) * total_pop) / 10000, 1),
        }

        # 排名：达标率与每万人设施数分别排序，名次给前端直接展示
        by_ratio = sorted(districts, key=lambda d: d["pop_ratio"], reverse=True)
        for pos, d in enumerate(by_ratio, 1):
            d["rank"] = pos
        by_wan = sorted(districts, key=lambda d: d["per_wan"], reverse=True)
        for pos, d in enumerate(by_wan, 1):
            d["rank_per_wan"] = pos

        result = {
            "walk_m": walk,
            "target": target,
            "city": city,
            "districts": by_ratio,
            "tiers": [{"label": t[1], "color": t[2]} for t in self.SUPPLY_TIERS],
        }
        with self._lock:
            if len(self._supply_cache) > 16:
                self._supply_cache.clear()
            self._supply_cache[key] = result
        return result

    # ------------------------------------------------------------------ #
    # 盲区补点选址（贪心最大覆盖）
    # ------------------------------------------------------------------ #
    def siting(self, k=5, radius=1000):
        """在覆盖盲区里挑 k 个备选点位，使“新增覆盖人口”最大。

        算法（贪心最大覆盖，Maximum Coverage 的经典近似）：
        1. 先按 1 km 步行半径算出当前的未覆盖格网；
        2. 每次在候选格网中选一个点，使其半径内未覆盖人口最多；
        3. 选中后把这些格网标记为已覆盖，再重复，直到选满 k 个或收益为 0。
        贪心解至少能达到最优解的 1-1/e（约 63%），对课程作业足够，且可解释。

        同时给每个点位附一个“建议建设类型”：该点周边五类设施中最近距离最大的那一类，
        即最缺的那一类（避免在已有医院 200 m 的地方再建医院）。
        """
        key = ("siting", int(k), int(radius))
        with self._lock:
            if key in self._siting_cache:
                return self._siting_cache[key]

        idx = self.select("all")
        covered = self.coverage_mask(idx, uniform_radius=radius)
        cov = covered.copy()

        # 投影到以研究区中部为基准的平面米制坐标，便于用 KD 树量距离
        lat0 = float(np.mean(self.lat))
        kx = 111320.0 * math.cos(math.radians(lat0))
        ky = 110574.0
        x = self.lon * kx
        y = self.lat * ky

        # 每个格网到五类设施的最短距离，用于给出“最缺哪一类”
        dist_by_cat = {}
        for c in CATEGORIES:
            sel = np.where(self.f_cat == c)[0]
            if len(sel) == 0:
                continue
            tree_c = cKDTree(np.column_stack([self.f_lon[sel] * kx, self.f_lat[sel] * ky]))
            dist_by_cat[c], _ = tree_c.query(np.column_stack([x, y]), k=1)

        before_area = float(self.area[cov].sum() / self.total_area) if self.total_area else 0.0
        before_pop = float(self.cell_pop[cov].sum() / self.total_pop) if self.total_pop else 0.0
        picks = []

        for step in range(int(k)):
            unc = np.where(~cov)[0]
            if len(unc) == 0:
                break
            # 候选点=未覆盖格网；用 KD 树统计每个候选点半径内还有多少未覆盖人口
            tree = cKDTree(np.column_stack([x[unc], y[unc]]))
            cand = unc
            gains = np.zeros(len(cand), dtype=np.float64)
            for j, ci in enumerate(cand):
                nb = tree.query_ball_point([x[ci], y[ci]], r=radius)
                if nb:
                    gains[j] = float(self.cell_pop[unc[nb]].sum())
            best = int(np.argmax(gains))
            if gains[best] <= 0:
                break
            bi = int(cand[best])

            # 标记该点半径内的格网为已覆盖
            d = np.sqrt((x - x[bi]) ** 2 + (y - y[bi]) ** 2)
            cov |= d <= radius

            # 建议建设类型：周边最近距离最大的类别
            suggest = ""
            if dist_by_cat:
                suggest = max(dist_by_cat, key=lambda c: dist_by_cat[c][bi])

            district = "研究区外"
            di = int(self.didx[bi])
            if 0 <= di < len(self.district_names):
                district = self.district_names[di]

            picks.append({
                "rank": step + 1,
                "lon": round(float(self.lon[bi]), 5),
                "lat": round(float(self.lat[bi]), 5),
                "district": district,
                "gain_pop": round(float(gains[best]) / 10000, 2),
                "gain_area": round(float(self.area[d <= radius].sum()), 1),
                "cum_pop_ratio": round(float(self.cell_pop[cov].sum() / self.total_pop), 4),
                "suggest": suggest,
                "nearest_m": dict((c, int(dist_by_cat[c][bi])) for c in dist_by_cat),
            })

        after_pop = float(self.cell_pop[cov].sum() / self.total_pop) if self.total_pop else 0.0
        after_area = float(self.area[cov].sum() / self.total_area) if self.total_area else 0.0
        result = {
            "k": int(k),
            "radius": int(radius),
            "before": {"pop_ratio": round(before_pop, 4), "area_ratio": round(before_area, 4)},
            "after": {"pop_ratio": round(after_pop, 4), "area_ratio": round(after_area, 4)},
            "gain_pop": round(sum(p["gain_pop"] for p in picks), 2),
            "picks": picks,
        }
        with self._lock:
            if len(self._siting_cache) > 16:
                self._siting_cache.clear()
            self._siting_cache[key] = result
        return result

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
    # 身边设施查询（15 分钟生活圈）
    # ------------------------------------------------------------------ #
    def nearby(self, lon, lat, radius=1500, per_category=5, walk_m=1000):
        """查询给定位置周边的设施，按类别分组，并判断 15 分钟步行圈是否配齐。

        参数：
          lon/lat        查询位置（WGS84 经纬度，与设施点同一坐标系）
          radius         搜索半径（米），默认 1500
          per_category   每类返回最近的几个，默认 5
          walk_m         步行 15 分钟的距离阈值（米），默认 1000

        返回：
          loc      所在区县与坐标
          groups   五类设施各自的最近点位、最近距离、是否在步行圈内
          summary  达标计数与一句话结论
        口径说明：距离为直线距离（与覆盖分析一致），未接入路网；
                  “步行 15 分钟 ≈ 1000 米”按 4 km/h 的常规步速折算。
        """
        lon = float(lon)
        lat = float(lat)
        cos_lat = math.cos(math.radians(lat))
        dx = (self.f_lon - lon) * cos_lat * 111.320
        dy = (self.f_lat - lat) * 110.574
        d = np.sqrt(dx * dx + dy * dy) * 1000.0   # 转为米

        # 判断落在哪个区县（射线法，与格网归属判定同一套逻辑）
        district = "研究区外"
        for i, d0 in enumerate(self.districts):
            if point_in_polygons(lon, lat, d0["polys"]):
                district = d0["name"]
                break

        groups = []
        for c in CATEGORIES:
            idx = np.where((self.f_cat == c) & (d <= radius))[0]
            order = idx[np.argsort(d[idx])] if len(idx) else idx
            nearest = float(d[order[0]]) if len(order) else None
            inside = int((d[idx] <= walk_m).sum()) if len(idx) else 0
            groups.append({
                "category": c,
                "color": CAT_COLORS[c],
                "total": int(len(idx)),
                "in_walk": inside,
                "nearest": round(nearest) if nearest is not None else None,
                "ok": bool(inside > 0),
                "items": [{
                    "id": self.facilities[int(k)]["id"],
                    "name": self.facilities[int(k)]["name"],
                    "district": str(self.f_district[int(k)]),
                    "grade": self.facilities[int(k)].get("level", ""),
                    "level": self.facilities[int(k)].get("level", ""),
                    "address": self.facilities[int(k)].get("address", ""),
                    "dist": round(float(d[int(k)])),
                    "lon": round(float(self.f_lon[int(k)]), 4),
                    "lat": round(float(self.f_lat[int(k)]), 4),
                } for k in order[:per_category]],
            })

        ok_count = sum(1 for g in groups if g["ok"])
        missing = [g["category"] for g in groups if not g["ok"]]
        if ok_count == len(CATEGORIES):
            popup = "该位置 15 分钟步行圈内五类设施均已覆盖，最近的%s在 %d 米处。" % (
                min(groups, key=lambda g: g["nearest"] or 1e9)["category"],
                min(g["nearest"] for g in groups if g["nearest"] is not None))
        else:
            popup = "该位置 15 分钟步行圈内缺少%s，最近的%s在 %d 米处。" % (
                "、".join(missing),
                min((g for g in groups if g["nearest"] is not None),
                    key=lambda g: g["nearest"])["category"] if any(g["nearest"] is not None for g in groups) else "设施",
                min((g["nearest"] for g in groups if g["nearest"] is not None), default=0))

        return {
            "loc": {"lon": round(lon, 6), "lat": round(lat, 6),
                    "district": district, "radius": radius, "walk_m": walk_m},
            "groups": groups,
            "summary": {"ok_count": ok_count, "of": len(CATEGORIES),
                        "missing": missing, "popup": popup},
        }

    # ------------------------------------------------------------------ #
    # 供 AI 报告与问答调用的摘要
    # ------------------------------------------------------------------ #
    def summary(self, category="all", radius=None, year=None):
        """返回便于语言化表达的分析摘要（百分比、排名、盲区、热点）。"""
        r = self.run(category, radius, year)
        ds = r["districts"]
        best, worst = ds[0], ds[-1]
        sens = r["sensitivity"]
        # 敏感性增益：统一半径从 500 m 放宽到 3000 m 的覆盖率提升
        gain = (sens[-1]["ratio"] - sens[0]["ratio"]) if sens else 0.0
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
            "sensitivity": sens,
            "gain": round(gain, 4),
            "facility_count": r["meta"]["facility_count"],
            "breakdown": r["breakdown"],
            "supply": self.supply(),
            "siting": self.siting(),
            "radius_policy": r["coverage"]["radii"],
        }
