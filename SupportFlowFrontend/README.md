# SupportFlow 客服工作台

Vue 前端通过同源路径 `/api/python` 访问 Python 客服服务。对话追踪会展示子任务、依赖关系、计划与执行角色、办理状态和工单回执。知识库、运行监控、Skills 和评测使用同一连接。

## 本机部署

保留同级的 `./SupportFlow` Python 项目及其 `.env`。在本目录执行以下命令，使用随项目提供的 `dist` 启动前端、Python API、Redis 和 ChromaDB。

```powershell
docker compose up -d --wait frontend
```

打开 [SupportFlow 工作台](http://127.0.0.1:5174/) 或 [Python API 文档](http://127.0.0.1:8000/docs)。连接设置可修改 API 地址、用户 ID 和会话 ID。启用后端鉴权时填写服务签发的 Bearer Token，该值仅保留在当前页面内存中。

```powershell
docker compose stop frontend echomind redis chromadb
```

## 本地开发和构建

使用 Node 22.12 或更新版本，在本目录执行：

```powershell
npm ci
npm test
npm run dev
```

开发地址为 `http://127.0.0.1:5173`，Vite 默认代理到 `http://127.0.0.1:8000`。可用 `VITE_PYTHON_API_URL` 覆盖代理目标。

```powershell
npm run build
```

构建输出位于 `dist/`。使用预构建部署时，刷新浏览器即可加载更新。若需要用 Docker 从源代码构建，在 Python 后端目录执行 `docker compose -f docker-compose.yml -f docker-compose.web.yml up -d --build frontend`。
