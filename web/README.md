# Snapmaker Orca 性能看板 — 静态展示服务器部署说明

本目录（`web/`）可直接作为任意纯静态 HTTP 服务器（Nginx / Caddy / IIS / GitHub Pages / 内网文件服务）的站点根目录，**无需后端程序或数据库**。

## 1. 目录结构

```text
web/
├── index.html                           # 固定展示页（HTTP 下自动 fetch 外置 JSON，双击本地打开自动回退内联数据）
├── README.md                            # 本部署说明
└── data/
    ├── perf_store_basic/                # 基本模型矩阵（13 样本：P_cube~P_torus、M8 STEP、M1~M7、MB_P1S）
    │   ├── schema.json                  # Schema v2.0 固定 30 槽位与 36 字段模板定义
    │   ├── perf_history.json            # 默认首页加载的数据源（./data/perf_store_basic/perf_history.json）
    │   └── builds/                      # 单版本明细 JSON
    │       ├── 250-196-e0de1f5.json
    │       └── 250-197-afbd2c2.json
    └── perf_store/                      # 100 模型全量数据（可在顶部下拉框一键切换）
        ├── schema.json
        ├── perf_history.json
        └── builds/
            ├── portable_bd7057c.json
            ├── 250-196-e0de1f5.json
            └── 250-197-afbd2c2.json
```

## 2. 访问方式与 URL 参数

- **默认入口**：访问 `http://<server>/`，页面在 HTTP(S) 协议下自动 `fetch('./data/perf_store_basic/perf_history.json')`。
- **顶部切换数据集**：页面右上角提供下拉框，可在「基本模型 (13)」与「全量模型 (100)」之间无刷新切换。
- **指定自定义 JSON**：支持通过 URL 查询参数直达任意相对路径或同源 JSON，例如：
  - `http://<server>/?data=./data/perf_store/perf_history.json`
  - `http://<server>/?data=./data/perf_store_basic/perf_history.json`
- **本地离线打开**：直接双击 `web/index.html`（`file://` 协议）时自动使用内联快照，不受浏览器 CORS 限制。

## 3. 日常仅更新 JSON（不动 `index.html`）

测试机或 CI 跑出新版本后，只需更新 JSON 文件并同步到服务器的 `web/data/` 目录，刷新网页即生效：

```powershell
# 1. 将新版本写入对应 JSON 库（以基本模型库为例）
python scripts/perf_store.py --store-dir data/perf_store_basic add-build --build-id <new_id> --from <run.json>
python scripts/perf_store.py --store-dir data/perf_store_basic validate

# 2. 同步到 web/ 目录（也可仅复制 perf_history.json 与新增的 builds/<new_id>.json 到服务器）
python scripts/build_perf_dashboard.py --export-web web
```

## 4. GitHub Pages 在线演示与本地/Nginx 部署

### 4.1 GitHub Pages（已配置自动部署）
仓库已内置 [.github/workflows/pages.yml](../.github/workflows/pages.yml) 与 `web/.nojekyll`，每次推送 `web/**` 到 `main` 自动发布：

1. 打开仓库设置：`https://github.com/ix-prism/orca-performance-test/settings/pages`
2. **Build and deployment → Source** 选择 **`GitHub Actions`** 并保存；
3. 等待 Actions 中的 **Deploy Performance Dashboard to GitHub Pages** 跑完（约 20 秒），即可访问在线演示：
   - 默认首页（基本模型 13 样本）：`https://ix-prism.github.io/orca-performance-test/`
   - 全量 100 模型直达：`https://ix-prism.github.io/orca-performance-test/?data=./data/perf_store/perf_history.json`

### 4.2 本地试跑与 Nginx 参考配置

本地 1 秒启动静态预览：

```powershell
python -m http.server 8080 --directory web
# 浏览器打开 http://127.0.0.1:8080/
```

Nginx 生产配置参考（开启 gzip 压缩，对 JSON 禁用强缓存确保刷新即见新数据）：

```nginx
server {
    listen 80;
    server_name orca-perf.internal;
    root /var/www/orca-perf;
    index index.html;

    gzip on;
    gzip_types application/json text/html text/css application/javascript;

    location /data/ {
        add_header Cache-Control "no-cache";
    }
}
```
