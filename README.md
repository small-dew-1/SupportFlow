<p align="center"><img src="SupportFlowFrontend/public/supportflow.svg" width="72" alt="SupportFlow 项目标志"></p>

<h1 align="center">SupportFlow</h1>
<p align="center">面向复杂零售客服的多 Agent 工作台</p>
<p align="center"><strong>简体中文</strong> · <a href="README.en.md">English</a></p>

从一句“帮我退货，再查一下重复扣款”开始，系统把订单办理和账务申诉分给对应角色。用户可以检查办理明细、确认操作，再通过订单状态或工单回执核对结果。

**🧭 仓库导航**　[任务规划](agents/task_planner.py) · [零售执行器](retail/runtime.py) · [前端工作台](SupportFlowFrontend/) · [评测结果](evaluation/tau_retail/baselines/full-unified-04/pass1.json)

SupportFlow 是用 Python、FastAPI 和 Vue 构建的多 Agent 客服工作台。用户可以在同一个聊天框里查询订单、确认退换货、登记申诉，也可以同时提出多个诉求。工作台展示每轮的任务分工、工具调用、办理回执和模型用量。

## 💬 从一句话到一次订单变更

首次启动会在空零售库中载入四笔演示订单。打开聊天页，发送“我的邮箱是 ava.moore6020@example.com，请帮我查询订单 #W4817420，我想退其中一件商品”。核对身份和订单后，选定商品与退款方式，检查草稿，再确认办理。后续查询可以看到 SQLite 中更新后的订单状态。

| 环节 | 实现 |
| --- | --- |
| 规划与协作 | TaskPlanner 输出子问题、意图、角色和依赖。编排器校验依赖关系，调度可并行的任务，并把上一步的业务结果交给后续角色。 |
| 工具与 RAG | 角色按权限使用工具和 Skills，例如零售处理角色ReturnsAgent支持取消订单、修改订单地址、支付方式或商品、退货、换货、修改默认地址七类写操作。写入前核验身份和确认范围。申诉工单单独持久化，供人工跟进。RAG 使用 SQLite FTS5 BM25 和 ChromaDB 双路召回，经 RRF 融合和模型重排 |
| 多轮记忆 | Redis 保存近期对话，ChromaDB 保存情景记忆与用户画像，支持长期对话记忆追溯和记忆冲突处理，用户更正事实后仍可追溯旧版本。 |
| 运行观测 | 页面可查看计划角色、执行角色、调用链、耗时和 Token 用量。Monitor 根据近期表现调整路由权重。 |

## 📊 评测结果

### 端到端评测

使用 `deepseek-v4-pro` 通过统一编排入口运行固定版本的 τ²-bench retail。每题一次，每题独立初始化官方数据库。评分核验最终业务状态和题目要求的自然语言断言，114 题均取得有效评分。[官方基准](https://github.com/sierra-research/tau2-bench/tree/fc0055dc4e0a316c3f83133267fbd6faaa770992) 

| 官方划分 | 通过 / 题数 | 单次通过率 |
| --- | ---: | ---: |
| Train | 63 / 74 | 85.14% |
| Test | 34 / 40 | 85.00% |
| **合计** | **97 / 114** | **85.09%** |

详细可见 [评测](evaluation/tau_retail) 

### RAG 检索

在同一份 60 题内部政策题集上，以 54 道可回答题统计前五条结果，另有 6 道诊断题。完整证据命中率表示前五条结果覆盖该题全部必需证据的题目占比。

| 检索方法 | Recall@5 | 完整证据命中率@5 |
| --- | ---: | ---: |
| BM25 | 65.74% | 61.11% |
| 向量检索 | 44.44% | 38.89% |
| 双路召回 + RRF | 70.37% | 66.67% |
| 双路召回 + RRF + LLM 重排 | **93.52%** | **90.74%** |

详细可见 [rag评测](evaluation/rag) 

## 🚀 首次本地启动

准备好支持 Docker Compose 的 Docker Desktop 并启动 Docker 引擎。模型服务需要兼容 Anthropic Messages 协议，并支持工具调用。下列命令使用 PowerShell，从仓库根目录开始。

### 1. 配置模型

在仓库根目录创建本机配置文件。已有 `.env` 时可直接检查配置。

```powershell
if (!(Test-Path .env)) { New-Item -ItemType File .env | Out-Null }
notepad .env
```

在 `.env` 中填写服务商提供的 API 密钥和可用模型 ID。接入第三方兼容服务时，取消最后一行的注释并填写其 Anthropic 兼容接口基础地址。真实密钥仅保存在本机。

```dotenv
ANTHROPIC_API_KEY=你的服务商密钥
ANTHROPIC_MODEL=你的模型ID
# ANTHROPIC_BASE_URL=服务商的兼容接口基础地址
```

### 2. 启动工作台和 Langfuse

在仓库根目录运行以下命令。使用支持 `include` 的 Docker Compose（2.20.3 或更新版本）。首次构建需要联网。已有 `.env.langfuse` 时保留原文件，旧版 `supportflow-observe` 容器请先停止，避免同时读写同一组卷。

```powershell
if (!(Test-Path .env.langfuse)) { python scripts/init_langfuse.py }
docker compose config --quiet
docker compose up -d --build --wait
```

打开 [客服工作台](http://localhost:5174)、[Swagger](http://localhost:8000/docs) 和 [Langfuse](http://localhost:3300)。用 `.env.langfuse` 中的 `LF_EMAIL` 和 `LF_PASSWORD` 登录。默认从源码构建，` /chat` 请求的运行轨迹通过 OTLP 发送到本机 Langfuse。历史评测回填见 [评测说明](evaluation/trace_eval/LANGFUSE.md)。

### 3. 查看状态、停止与重新启动

```powershell
docker compose ps
docker compose logs --tail=100 backend web
docker compose stop
docker compose up -d --wait
```

### 独立启动

以下两组命令分别用于启动和停止单个模块。从联合模式切换前先执行 `docker compose stop`。三个入口共用 `supportflow` 项目，单独启动不会停止其他模块。请勿使用 `--remove-orphans` 或 `down -v`，以免移除其他模块或数据卷。

```powershell
# Backend
docker compose -f docker-compose.backend.yml up -d --build --wait
docker compose -f docker-compose.backend.yml stop

# Langfuse
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d --wait
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml stop
```

后端默认包含 Redis 和 ChromaDB。可选 Prometheus 和 Nginx 分别使用 `--profile monitoring` 和 `--profile gateway`。若要使用本机已有的 `SupportFlowFrontend/dist/index.html`，在 PowerShell 设置 `$env:FRONTEND_SOURCE='dist'`，再运行联合构建命令。更新 dist 后需要重新构建镜像。使用 `Remove-Item Env:FRONTEND_SOURCE` 恢复默认源码构建。

Python 3.12 本机环境使用 `python -m pip install -r requirements.txt`。生产镜像只安装运行依赖，开发镜像包含测试和 DeepEval。τ² 官方 worker 保持独立环境。
