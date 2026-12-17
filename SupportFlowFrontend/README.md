# SupportFlow 客服工作台

Vue 前端通过同源路径 `/api/python` 访问 Python 客服服务。对话追踪会展示子任务、依赖关系、计划与执行角色、办理状态和工单回执。知识库、运行监控、Skills 和评测使用同一连接。

## 本机部署

在仓库根目录执行 `docker compose up -d --build --wait`，启动工作台、后端和 Langfuse。首次启动及 dist 打包方式见[根目录说明](../README.md)。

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

构建输出位于 `dist/`。
