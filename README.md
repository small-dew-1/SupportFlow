# SupportFlow

SupportFlow 是一个面向复杂客服请求的多 Agent 系统，由 Python/FastAPI 后端和 Vue 前端组成。例如，用户同时提出“订单重复扣款，请帮我登记”和“登录提示 401”时，系统可以把请求拆成账务和技术两个子任务，由对应 Agent 处理，再汇总为一条回复。

## 主要功能

- **任务规划与协作**：模型输出结构化子任务、负责角色和依赖关系。独立任务可并行执行，依赖任务可引用上一步得到的工单号等信息。
- **知识库检索**：Chroma 向量检索和 SQLite FTS5 关键词检索并行召回，通过 RRF 合并排名，再用模型重排。前端分别展示向量检索分数和 RRF 融合分。
- **跨轮记忆**：Redis 保存近期对话，Chroma 保存情景记忆和用户画像，可供后续子任务检索。
- **工单办理**：账务 Agent 可以创建工单草稿，用户确认后提交。SQLite 持久化工单，支持后续查询。

## 首次本地启动

准备好支持 Docker Compose 的 Docker Desktop 并启动 Docker 引擎。模型服务需要兼容 Anthropic Messages 协议，并支持工具调用。下列命令使用 PowerShell，从包含两个子目录的仓库根目录开始。

### 1. 配置模型

进入后端目录，创建本机配置文件。已有 `.env` 时可直接检查配置。

```powershell
Set-Location .\SupportFlow
if (!(Test-Path .env)) { New-Item -ItemType File .env | Out-Null }
notepad .env
```

在 `.env` 中填写服务商提供的 API 密钥和可用模型 ID。接入第三方兼容服务时，取消最后一行的注释并填写其 Anthropic 兼容接口基础地址。真实密钥仅保存在本机。

```dotenv
ANTHROPIC_API_KEY=你的服务商密钥
ANTHROPIC_MODEL=你的模型ID
# ANTHROPIC_BASE_URL=服务商的兼容接口基础地址
```

### 2. 从源码构建并启动

在上一步的后端目录中执行。首次构建需要联网下载基础镜像、依赖和知识库向量模型。

```powershell
docker compose -f docker-compose.yml -f docker-compose.web.yml up -d --build --wait frontend
```

这条命令构建前后端源码，并启动前端、Python 后端、Redis 和 Chroma。打开 [客服工作台](http://127.0.0.1:5174/) 即可发送消息，也可访问 [Swagger API 文档](http://127.0.0.1:8000/docs) 或 [健康检查接口](http://127.0.0.1:8000/health)。

### 3. 查看状态与停止服务

在同一后端目录执行：

```powershell
docker compose -f docker-compose.yml -f docker-compose.web.yml ps
docker compose -f docker-compose.yml -f docker-compose.web.yml logs --tail=100 backend
docker compose -f docker-compose.yml -f docker-compose.web.yml stop
```

数据保存在 `supportflow` 项目的 Docker 命名卷中，停止服务后可以复用。再次执行启动命令即可继续使用。

## 已有本地前端构建产物

如果本机已有 `SupportFlowFrontend/dist/index.html`，也可以从**仓库根目录**执行以下命令，使用 Nginx 直接托管现有页面。这是项目提供的另一种启动方式。修改 Vue 源码后需重新生成 `dist`，或使用上面的源码构建命令。

```powershell
Set-Location .\SupportFlowFrontend
docker compose up -d --build --wait frontend
```
