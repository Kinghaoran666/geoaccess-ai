# -*- coding: utf-8 -*-
"""
地理基础计算模块
================
职责：
1. 读取行政区划 GeoJSON（矢量数据服务的数据源）；
2. 构建规则地理格网（本研究采用 0.01°×0.01°，在连云港纬度带约 0.92~1.11 km 的格网，
   作为可达性统计与热点分析的基本空间单元）；
3. 提供距离计算、点在多边形判断、面积计算等基础算子。

设计说明：为避免引入重型 GIS 依赖（GDAL / GeoPandas），
本模块用 NumPy 做矢量化的距离运算，用 PIL 的栅格化能力把矢量边界“烧录”成
格网索引图，既保证精度又让系统可以零配置部署。
"""
import json
import math

import numpy as np
from PIL import Image, ImageDraw

KM_PER_DEG_LAT = 110.574  # 每纬度约 110.574 km


def km_per_deg_lon(lat):
    """当前纬度下，每经度对应的公里数。"""
    return 111.320 * math.cos(math.radians(lat))


def load_districts(path):
    """
    读取区划 GeoJSON，统一为内部结构。
    返回: [{adcode, name, center, polys, bbox}]
    其中 polys 为多边形列表，每个多边形 = [外环, 内环1, 内环2, ...]，
    环为 [(lon, lat), ...]。
    """
    with open(path, "r", encoding="utf-8") as f:
        gj = json.load(f)

    districts = []
    for feat in gj.get("features", []):
        prop = feat.get("properties", {})
        geom = feat.get("geometry") or {}
        if geom.get("type") == "MultiPolygon":
            polys = geom["coordinates"]
        elif geom.get("type") == "Polygon":
            polys = [geom["coordinates"]]
        else:
            continue

        xs = [pt[0] for poly in polys for pt in poly[0]]
        ys = [pt[1] for poly in polys for pt in poly[0]]
        districts.append({
            "adcode": str(prop.get("adcode", "")),
            "name": prop.get("name", ""),
            "center": prop.get("center") or [float(np.mean(xs)), float(np.mean(ys))],
            "polys": polys,
            "bbox": [min(xs), min(ys), max(xs), max(ys)],
        })
    return districts


def point_in_ring(x, y, ring):
    """射线法：判断点是否在单个闭合环内。"""
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def point_in_polygons(x, y, polys):
    """判断点是否落在多边形组内（外环内、且不在任一内环内）。"""
    for poly in polys:
        if point_in_ring(x, y, poly[0]) and all(not point_in_ring(x, y, h) for h in poly[1:]):
            return True
    return False


def build_grid(districts, step=0.01):
    """
    构建覆盖全研究区的规则格网，并用栅格化方式判定每个格网归属哪个区。

    返回 dict:
      lons, lats: 格网中心经纬度（一维，长度 nx / ny）
      shape: (ny, nx)
      district_idx: (ny, nx) int 数组，-1 表示区外，其余为 districts 下标
      mask: 区内格网的布尔掩码（一维展开）
      cell_area: 每个区内格网的面积（km²，一维）
    """
    lon0 = min(d["bbox"][0] for d in districts)
    lon1 = max(d["bbox"][2] for d in districts)
    lat0 = min(d["bbox"][1] for d in districts)
    lat1 = max(d["bbox"][3] for d in districts)

    nx = int(math.ceil((lon1 - lon0) / step)) + 1
    ny = int(math.ceil((lat1 - lat0) / step)) + 1

    # PIL 用 L 模式（0~255）逐区填充，像素值 = 区下标 + 1，0 表示区外
    img = Image.new("L", (nx, ny), 0)
    draw = ImageDraw.Draw(img)
    for idx, d in enumerate(districts):
        for poly in d["polys"]:
            pts = [((x - lon0) / step, (lat1 - y) / step) for x, y in poly[0]]
            if len(pts) >= 3:
                draw.polygon(pts, fill=idx + 1)

    arr = np.array(img, dtype=np.int16) - 1  # 还原为 0 基下标，-1 为区外

    lons = lon0 + (np.arange(nx) + 0.5) * step
    lats = lat1 - (np.arange(ny) + 0.5) * step

    district_idx = arr.ravel()
    inside = district_idx >= 0
    # 注意：ravel 是行优先（按纬度逐行扫描），因此经度按行平铺、纬度逐行重复
    lon_flat = np.tile(lons, ny)
    lat_flat = np.repeat(lats, nx)

    # 格网面积：经向 × 纬向，随纬度变化
    area = (step * KM_PER_DEG_LAT) * (step * 111.320 * np.cos(np.radians(lat_flat)))

    return {
        "lons": lons,
        "lats": lats,
        "step": step,
        "shape": (ny, nx),
        "district_idx": district_idx,
        "mask": inside,
        "lon": lon_flat,
        "lat": lat_flat,
        "area": area,
        "bbox": [lon0, lat0, lon1, lat1],
    }


def min_distance_km(grid, f_lons, f_lats):
    """
    计算每个格网中心到最近设施点的直线距离（km）。
    采用逐点更新最小值的方式，空间复杂度 O(格网数)，避免构造“格网×设施”大矩阵。
    """
    lon = grid["lon"]
    lat = grid["lat"]
    best = np.full(lon.shape, np.inf, dtype=np.float64)

    if len(f_lons) == 0:
        return best

    cos_lat = np.cos(np.radians(lat))
    for flon, flat in zip(f_lons, f_lats):
        dx = (lon - flon) * cos_lat * 111.320
        dy = (lat - flat) * KM_PER_DEG_LAT
        d = np.sqrt(dx * dx + dy * dy)
        np.minimum(best, d, out=best)
    return best


def polygon_area_km2(polys):
    """用球面近似（按平均纬度缩放经度）计算多边形组面积，单位 km²。"""
    total = 0.0
    for poly in polys:
        ring = poly[0]
        if len(ring) < 3:
            continue
        lat_mean = np.mean([p[1] for p in ring])
        kx = km_per_deg_lon(lat_mean)
        ky = KM_PER_DEG_LAT
        s = 0.0
        for i in range(len(ring) - 1):
            x1, y1 = ring[i][0] * kx, ring[i][1] * ky
            x2, y2 = ring[i + 1][0] * kx, ring[i + 1][1] * ky
            s += x1 * y2 - x2 * y1
        total += abs(s) / 2.0
    return total


def to_geojson(districts, extra_props=None):
    """把内部区划结构转回标准 GeoJSON FeatureCollection（供矢量服务接口输出）。"""
    features = []
    for idx, d in enumerate(districts):
        polys = [[[[x, y] for x, y in ring] for ring in poly] for poly in d["polys"]]
        geom = {"type": "MultiPolygon", "coordinates": polys}
        props = {
            "adcode": d["adcode"],
            "name": d["name"],
            "center": d["center"],
        }
        if extra_props:
            props.update(extra_props(idx, d))
        features.append({"type": "Feature", "properties": props, "geometry": geom})
    return {"type": "FeatureCollection", "features": features}
