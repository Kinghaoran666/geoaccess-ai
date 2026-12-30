# GeoAccess AI · 连云港市公共服务设施可达性与覆盖分析平台

《地理信息服务》课程期末大作业（实验五）成品：一套自建的轻量地理信息服务平台 + 大模型智能分析，
主题为**公共服务设施可达性与覆盖分析**，研究区为**连云港市**（6 个区县，7839.1 km²，常住人口 451 万）。

- **数据是真的**：4236 个设施点来自高德开放平台 POI（医疗、基础教育、文化、体育、公园五类），
  2025 年快照，经清洗（剔子楼栋 / 在建 / 同名近距 / 合并同院区科室）后入库；
  区县边界来自 DataV.GeoAtlas（adcode 320700）。
- **AI 是真的**：调用阿里云百炼 `qwen-plus`（OpenAI 兼容协议 + Function Calling），
  模型只能通过工具取数，数字由 Python 算完回填，避免"模型编数据"；未配置 Key 时自动降级为离线规则引擎。
- **公网可访问**：<https://geoaccess-ai.onrender.com>（Render 免费实例，休眠后首访需 30–60 秒唤醒，
  页面自带唤醒进度提示）。

## 一、快速启动（本地）

```powershell
cd GeoAccess-AI
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
python serve.py
```

浏览器打开 <http://127.0.0.1:5000>；同一局域网可用控制台打印的 `http://<本机IP>:5000`。
Windows 也可双击 `启动系统.bat`。停止服务按 `Ctrl+C`。

Leaflet、ECharts 已本地化到 `static/vendor/`，断网、切"无底图"仍可完成全部空间分析与图表；
AI 问答与外部地理服务（Nominatim / OSRM / OSM-WMS）需要联网，失败时页面会给出可读提示而非白屏。

### 配置大模型（二选一）

1. 页面上配置：右侧「AI 问答」→ 点"配置"，填 Base URL、模型名、API Key 保存；
2. 改文件 / 环境变量：编辑 `data/llm_config.json`（仅本机，勿提交），或设
   `LLM_API_KEY / LLM_BASE_URL / LLM_MODEL`（Render 上即用环境变量注入，仓库内不含任何 Key）。

默认：`https://dashscope.aliyuncs.com/compatible-mode/v1`，模型 `qwen-plus`。
换 DeepSeek / 火山方舟只需改 `base_url` 与 `model`，代码不动。

## 二、四项"产品化"能力

普通的覆盖率计算只能说明"哪里没覆盖"，这套系统继续往前做了四件事，让它接近可用产品：

| 能力 | 做法 | 界面入口 |
| --- | --- | --- |
| ① 盲区补点选址 | 在未覆盖格网上做贪心最大覆盖（KD 树找半径内未覆盖人口最多的位置，选中即标记，迭代 k 次），并给出"建议建设类型"（周边最稀疏的类别） | 「盲区补点建议」卡 → 生成 |
| ② 按国标分级半径 | 不再全用 1000 m，按 GB 50180—2018 等规范给每类设施配半径（综合医院 3000 / 社区医疗 1000 / 中学 1500 / 小学 1000 / 图书馆 2500 / 文化站 1200 / 体育中心 2500 / 健身点 1000 / 综合公园 2000 / 社区公园 800 m），也可统一半径做敏感性对比 | 左侧「统一服务半径」滑块 |
| ③ 供需比与 15 分钟步行达标率 | 统一按 1 km（约 15 分钟步行）生成覆盖掩膜，分区县算人口覆盖率、每万人设施数、缺口人口，按 85% / 70% / 50% 四档分级，达标线默认 80% | 右侧「15 分钟步行达标率」卡 + 图层「达标率分级」 |
| ④ 身边设施查询 | 浏览器定位（或地图中心）→ 按五类返回 1.5 km 内设施数与最近距离，判断 1 km 步行圈内五类是否配齐，缺哪类直接点名 | 地图右上「身边设施」按钮 |

此外还有：覆盖盲区连通域识别、KDE 热点、DBSCAN 聚类、半径敏感性曲线、
批量检索分页、AI 问答（可联动地图）、六段式研判报告、11 个 GeoJSON/JSON 服务发布。

### 界面上的两处工程细节

- **手机可用**：宽度 ≤ 820 px 时三栏自动改为「地图满屏 + 底部四个按钮」，
  筛选、研判、结果分别从底部抽屉弹出；点位半径、盲区格网与服务圈的填充随缩放自适应，
  底图瓦片失败会换 CDN 子域重试，不在地图上留灰块。
- **分析可复现**：类别、区县、等级、半径、关键词、图层、底图与地图视野都写进地址栏 hash，
  点地图左下角「复制视图链接」即可把当前视图发给别人（例：`/#c=医疗卫生&d=赣榆区&ly=district,facilities,gaps&z=12`），
  对方打开看到同一张图，报告里的结论因此可逐条复核。

## 三、目录结构

```
GeoAccess-AI/
├─ app.py                  Flask 路由、参数校验、统一异常、CORS、服务目录（21 个接口）
├─ serve.py                Waitress 生产发布（0.0.0.0:5000，自动取 PORT 环境变量）
├─ requirements.txt        Flask / NumPy / SciPy / Pillow / Waitress
├─ Procfile / render.yaml  Render 部署描述
├─ 启动系统.bat
├─ core/
│  ├─ geo.py               区划加载、PIL 栅格化建格网、点在多边形、面积/距离工具
│  ├─ analysis.py          覆盖统计、盲区连通域、KDE 热点、DBSCAN、半径敏感性、供需/达标率、补点选址、身边设施
│  ├─ store.py             检索、分页、排序、聚合（DataStore / ParamError）
│  ├─ nlu.py               离线兜底：中文实体抽取、意图识别、模板回答与报告
│  ├─ llm.py               大模型客户端（OpenAI 兼容，含耗时与 token 统计）
│  ├─ agent.py             Agent 编排：8 个分析工具 + 1 个地图联动工具（Function Calling，最多 3 轮）
│  └─ external.py          Nominatim / OSRM / OSM-WMS 代理与调用日志
├─ data/
│  ├─ city_config.json     城市配置（名称 / adcode / 中心点 / 区县人口 / 数据说明）
│  ├─ lianyungang_districts.geojson   6 个区县真实边界
│  ├─ facilities.json      4236 个设施点（高德 POI，2025 快照）
│  └─ llm_config.json      本机大模型配置（含 Key，已在 .gitignore 中）
├─ templates/index.html    单页工作台（研判 / 问答 / API / 服务发布）
├─ static/css/app.css      深海军蓝 + 浅色卡片主题，含冷启动遮罩与响应式断点
├─ static/js/app.js        地图分层、检索表格、KPI/图表、问答、报告、API 页、身边设施
├─ static/vendor/          leaflet.css / leaflet.js / echarts.min.js（本地化，断网可用）
├─ scripts/
│  ├─ fetch_amap_facilities.py   高德 POI 抓取（按 types 分类码，非模糊关键词）
│  ├─ build_facilities_amap.py   清洗与入库（4336 → 4236），生成 facilities.json
│  ├─ quick_stats.py             一键复现报告里的全部数字
│  ├─ selftest.py                40 项接口自检（含大模型与外部 API）
│  ├─ test_agent.py              工具调用回路单测（假 LLM，不烧 token）
│  ├─ shoot.py / shoot_*.py      Playwright 截图（docs/ui-*.png，含冷启动与公网首屏）
│  ├─ check_comments.py          统计注释占比（源代码评分自查，当前 12.4%）
│  ├─ deploy_github.py           用 Contents API 把站点文件同步到 GitHub（Render 自动重建）
│  ├─ draw_arch.py               架构图（PIL）
│  └─ build_doc5.py              按实验四模板生成《实验五》报告
└─ docs/
   ├─ 实验五_AI+GIS软件设计报告.docx   最终交付文档（32 页）
   ├─ 公网访问二维码.png               扫码直达公网地址
   ├─ architecture.png                 四层架构图
   └─ ui-00…ui-11.png                  界面截图（含冷启动、达标率、补点、身边设施）
```

## 四、主要接口（21 个）

| 接口 | 说明 |
| --- | --- |
| `GET /` | 单页工作台 |
| `GET /api/health` | 健康检查（状态、运行时长、数据规模），部署探活用 |
| `GET /api/meta` | 元信息：区县、五类设施默认半径与配色、数据快照说明、大模型状态 |
| `GET /api/facilities` | 设施检索：`keyword` `category` `district` `level` `page` `page_size` `sort` |
| `GET /api/analysis` | 覆盖分析：`category` `radius`(300–5000) `year`，返回覆盖率/分区/盲区/热点/聚类/敏感性 |
| `GET /api/supply` | 供需与达标率：`walk`(300–3000) `target`(0.3–0.99) |
| `GET /api/siting` | 盲区补点选址：`k`(1–20) `radius`(300–3000) |
| `GET /api/nearby` | 身边设施：`lon` `lat` `radius`(300–5000)，研究区外坐标返回 400 |
| `GET /api/layers/districts` | 区县边界 GeoJSON（含覆盖率属性） |
| `GET /api/services` | 服务目录（11 个在线服务地址，按访问域名自动拼 URL） |
| `GET /api/services/districts.geojson` | 区县矢量服务（CORS 开放） |
| `GET /api/services/facilities.geojson` | 设施点位服务，支持 `bbox` `category` `district` `year` |
| `GET /api/services/coverage.geojson` | 覆盖格网服务（0.02° 粗格网） |
| `POST /api/ai/chat` | 大模型问答：`question` `category` `radius`，返回 answer + 工具痕迹 + 地图动作 |
| `GET /api/ai/report` | 六段式研判报告（大模型成文，失败回落模板） |
| `GET /api/llm/status`、`POST /api/llm/config` | 大模型状态 / 运行期写入配置 |
| `GET /api/geo/geocode` | 代理 Nominatim：`q` `limit`，地址 → 经纬度 |
| `GET /api/geo/route` | 代理 OSRM：`from` `to`（经度,纬度），返回距离/时间/轨迹 |
| `GET /api/geo/wms` | 读取 terrestris OSM-WMS 的 GetCapabilities |
| `GET /api/ext/calls` | 最近的外部 API / 大模型调用日志（状态码、耗时、token） |

所有 `/api` 接口失败时统一返回 `{"error": {"code": 400/404/405/500, "message": "...", "field": "..."}}`，
前端据此高亮对应输入框并弹出提示。

## 五、AI 部分怎么"真的调用大模型"

1. `core/llm.py` 按 OpenAI `/chat/completions` 协议发请求，记录耗时与 token；
2. `core/agent.py` 把分析能力包成 9 个工具：`get_summary`、`rank_districts`、`list_gaps`、
   `search_facilities`、`get_sensitivity`、`get_supply`、`nearby`、`get_clusters` 等，另加 `set_view` 联动地图；
3. 模型先选工具 → Python 执行并回填结果 → 最多 3 轮 → 模型组织中文回答；
   数字只能来自工具返回，从机制上避免"模型编数"；
4. 报告接口把同一份事实交给模型按六段写（总体态势 / 分区差异 / 覆盖盲区 / 空间集聚 / 半径敏感性与步行达标率 / 优化建议），
   提示词禁止自行做加减与虚构地名；异常时回落 `core/nlu.py` 模板；
5. 未配置 Key、网络异常时自动降级为离线规则引擎，页面显示"离线"及原因。

自检：

```powershell
python scripts/selftest.py    # 需先启动 serve.py，覆盖 40 项（含大模型与外部 API）
python scripts/test_agent.py  # 工具调用回路单测，不消耗真实 token
python scripts/quick_stats.py # 复现报告里的全部数字
```

## 六、主要结果（真实数据口径）

- 格网：0.01° 规则格网，市内 7731 个格网，合计 7839.1 km²；人口按到区县中心距离指数衰减分配（总 451 万）
- **面积覆盖率 54.2%、人口覆盖率 66.7%**（覆盖 4251.1 km² / 301.0 万人）
- **盲区 3588.0 km²（45.8%），8 片**，最大一片 2724.3 km²（东海 39.9%、灌云 25.7%、连云 13.7%）
- 分区面积覆盖率：海州 70.3% > 赣榆 62.3% > 灌南 55.2% > 灌云 50.6% > 东海 48.9% > 连云 44.3%
- 分类别人口覆盖率：医疗 54.2% > 基础教育 43.4% > 体育 25.7% > 文化 18.6% > 公园 14.1%
- 半径敏感性（面积 / 人口）：500 m 14.9%/23.7% → 1000 m 39.4%/50.6% → 2000 m 78.3%/86.6% → 3000 m 91.9%/96.5%
- **15 分钟步行（1 km）人口覆盖率 50.6%，每万人 9.39 处，缺口人口 132.5 万；6 个区县均未达 80% 达标线**，
  其中连云区"密度第一、达标最低"（每万人 16.24 处，覆盖率 40.8%）
- **补点**：5 个备选点全部落在海州区，建议类型以文化/体育为主，单点新增 0.52–0.71 万人，
  合计新增 3.1 万人，全市人口覆盖率 50.6% → 51.3%（0.2 秒完成）

## 七、数据来源与清洗

| 环节 | 处理 |
| --- | --- |
| 抓取 | 高德开放平台 Web 服务 API，按 `types` 分类码分页抓取（模糊关键词会严重污染结果，故不用） |
| 原始量 | 4336 条 |
| 清洗 | 剔除子楼栋 18、在建 12、同名近距 2；同院区多科室合并 68 组 → **4236 条** |
| 分级 | 按 POI 类型推导等级：市级 690 / 社区级 3546 |
| 快照 | 高德 POI 无竣工年份，全量 0 条带时间属性，因此**不做逐年时序**，改用"半径敏感性 + 数据快照说明" |
| 边界 | DataV.GeoAtlas `320700_full.json` |
| 外部服务 | Nominatim / OSRM / terrestris OSM-WMS 为公开服务，仅教学演示，遵守各自使用政策 |

## 八、评分点对照

| 评分要求 | 实现位置 |
| --- | --- |
| 至少一种典型地理信息服务数据源可视化 | 区划 GeoJSON + 高德矢量/影像底图 + Esri 影像 + OSM-WMS，可切换叠加 |
| 自设主题 + 智能时空分析 | 覆盖/盲区（格网 + 连通域）、热点（KDE）、聚类（DBSCAN）、半径敏感性、供需达标率、补点选址 |
| 按主题词批量展示与关键词检索 | `/api/facilities` 批量点位 + 五维筛选 + 分页 + 地图定位 |
| 调用 API | 大模型 `qwen-plus`（Function Calling 调 9 个工具）；Nominatim / OSRM / WMS |
| 服务器发布并提供 URL | 本地 Waitress + 公网 Render：`https://geoaccess-ai.onrender.com`，11 个服务地址 |
| 查询分页 | 检索接口与界面均支持 10/20/50 条分页、共 212 页 |
| 异常处理 | 400/404/405/500 统一 JSON、外部服务 502 提示、大模型降级、冷启动唤醒提示 |

## 九、公网部署（Render）

1. 仓库：`https://github.com/Kinghaoran666/geoaccess-ai`（main 分支）；
2. Render：Web Service，Build `pip install -r requirements.txt`，Start `python serve.py`；
3. 环境变量：`LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL`（仓库不含 Key）、`PORT` 由平台注入；
4. **自动部署**：Render 的 Auto-Deploy 设为 `On Commit`，但仓库未安装 GitHub App webhook，
   push 不会自动触发重建，因此 `scripts/deploy_github.py` 在推送成功后主动调用 Render
   Deploy Hook（读环境变量 `RENDER_DEPLOY_HOOK` 或本地 `.render_hook`，该文件已加入
   `.gitignore`）发起一次部署；只想推代码不重建时加 `--no-deploy`；
5. 免费实例 15 分钟无访问会休眠，唤醒约 30–60 秒——前端 `boot()` 带 3 次自动重试与进度条，
   避免访问者误判站点不可用；
6. 域名固定，`docs/公网访问二维码.png` 长期有效。

## 十、已知局限

1. 采用直线缓冲（欧氏距离）而非路网等时圈，未考虑河流、铁路、高速的阻隔；
2. 人口按格网均摊，未做人口密度衰减加权，也没有设施容量（床位数、学位数）约束；
3. 0.01° 格网（约 1 km）对社区级设施偏粗，社区公园 800 m 半径与格网尺度接近；
4. 高德 POI 缺少竣工年份与床位/学位等属性，无法做真实时序与容量供需；
5. 补点选址只做空间最大覆盖，未考虑土地可得性、投资成本与行政辖区均衡。

若要用于真实决策：接入路网做等时圈、接入真实台账与人口栅格、把格网细化到 0.002°，并把补点模型扩展为多目标优化。

## 十一、换成其他城市

1. 准备目标城市的区县边界 GeoJSON（DataV：`https://geo.datav.aliyun.com/areas_v3/bound/<adcode>_full.json`）；
2. 改 `data/city_config.json`：城市名、adcode、中心点、缩放级别、区县人口与权重；
3. 重新抓取设施：改 `scripts/fetch_amap_facilities.py` 里的城市名与分类码，再跑 `build_facilities_amap.py`；
4. 重启服务。分析代码与前端无需改动。
