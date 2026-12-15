# GeoAccess AI · 公网部署说明（GitHub + Render）

本文件夹是**专门用于部署的精简副本**（约 1.5 MB），已剔除：

- `docs/`（报告、截图，15 MB）
- `tools/`（cloudflared，53 MB，GitHub 单文件上限 25 MB 会直接失败）
- `data/llm_config.json`（**含真实 API Key，绝不能上传**）
- `logs/`、`__pycache__/`

只保留运行必需的：`app.py`、`serve.py`、`core/`、`data/`（分析数据）、`static/`、`templates/`、`requirements.txt`、`Procfile`、`render.yaml`。

---

## 一、上传到 GitHub（网页上传，不用装 git）

1. 注册/登录 https://github.com
2. 右上角 `+` → `New repository`，名字填 `GeoAccess-AI`，选 `Public`，`Create repository`
3. 进入仓库 → `Add file` → `Upload files`
4. **打开本文件夹（deploy\GeoAccess-AI）**，全选其中的文件和文件夹（`core`、`data`、`static`、`templates`、`app.py`、`serve.py`、`requirements.txt`、`Procfile`、`render.yaml`、`.gitignore`），拖进上传区
5. 底部 `Commit changes`

注意：不要拖整个 GeoAccess-AI 主目录，也不要拖 `docs`、`tools`。

## 二、在 Render 建 Web Service

1. 打开 https://render.com → `Get Started` → 用 GitHub 账号登录并授权
2. 右上 `New` → `Web Service` → 选中刚建的仓库 → `Connect`
3. 按下面填写：

| 项目 | 填什么 |
|---|---|
| Name | `geoaccess-ai`（决定网址前缀） |
| Language / Runtime | `Python 3` |
| Branch | `main` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `python serve.py` |
| Instance Type | `Free` |

4. 在 `Environment Variables`（Advanced 里）加三项：

| Key | Value |
|---|---|
| `LLM_API_KEY` | 你的百炼 Key（`sk-ws-...`，只在 Render 后台填，不进仓库） |
| `LLM_BASE_URL` | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| `LLM_MODEL` | `qwen-plus` |

（`PORT` 不用填，Render 会自动注入，`serve.py` 已读取 `PORT` 环境变量。）

5. `Create Web Service` / `Deploy Web Service`，等日志出现 `Your service is live 🎉`

## 三、拿到网址并验证

网址形如 `https://geoaccess-ai.onrender.com`（以控制台显示为准）。逐项检查：

- `/` 首页能打开，地图与图表正常
- `/api/health` 返回 `facility_total: 484`
- `/api/services` 列出 10 项服务
- 右栏「AI 研判」提问，徽标显示“大模型”而非“离线”，说明 Key 生效
- 「API 服务」页做一次地址地理编码，日志出现 200

手机切到 4G/5G、关掉 WiFi 打开同一网址，能打开即说明已真正上公网。

## 四、必须知道的两点

1. **免费实例 15 分钟无访问会休眠**，之后第一次打开要等 30–60 秒唤醒，属正常现象；不是打不开，等一会儿刷新即可。想 24 小时不休眠需付费实例（约 7 美元/月）。
2. **临时文件系统**：`data/llm_config.json`、`logs/` 重启后会重置。因此 Key 一律走环境变量，页面里那个“配置表单”在云端只对当前实例有效，不必再用。

## 五、常见问题

- **部署报 `No module named xxx`**：`requirements.txt` 缺包，补上再 `Manual Deploy`。
- **启动后 502 / 服务反复重启**：看 Logs 里是否有端口写死 5000。`serve.py` 已用 `PORT`，不要改成固定端口。
- **问答显示“离线”**：`LLM_API_KEY` 没填或填错，改完环境变量后需 `Manual Deploy` 重新部署一次。
- **首次分析很慢**：引擎启动会预计算格网与缓冲区，免费实例 CPU 较弱，冷启动 30 秒左右正常，之后有缓存。
- **想改内容**：仓库里改文件并提交，Render 会自动重新部署。
