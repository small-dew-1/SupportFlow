<p align="center"><img src="SupportFlowFrontend/public/supportflow.svg" width="72" alt="SupportFlow logo"></p>

<h1 align="center">SupportFlow</h1>
<p align="center">A multi-agent workspace for complex retail support requests</p>
<p align="center"><a href="README.md">简体中文</a> · <strong>English</strong></p>

“I'd like to return an item and find out why I was charged twice.” SupportFlow routes the return and the billing dispute to their respective agents. The customer can review the proposed changes, confirm the return, and follow up using the order status or support ticket receipt.

**🧭 Explore the repository**　[Task planner](agents/task_planner.py) · [Retail runtime](retail/runtime.py) · [Frontend](SupportFlowFrontend/) · [Evaluation results](evaluation/tau_retail/baselines/full-unified-04/pass1.json)

Built with Python, FastAPI, and Vue, SupportFlow handles order inquiries, returns, exchanges, and complaints in a single chat. Customers can raise several issues in one message. For each turn, the workspace shows which agent handled each task, which tools it called, any transaction receipts, and model usage.

## 💬 From a chat message to an order update

On first startup, SupportFlow loads four demo orders into an empty retail database. Open the chat and try “My email is ava.moore6020@example.com. Please look up order #W4817420. I'd like to return one of the items.” After verifying your identity and order, choose the item and refund method, review the draft, and confirm the return. Look up the order again to see its updated status in SQLite.

| Component | How it works |
| --- | --- |
| Planning and coordination | TaskPlanner breaks a request into subtasks and assigns each an intent, a role, and dependencies. The orchestrator validates dependencies, runs independent tasks in parallel, and passes earlier results to downstream agents. |
| Tools and retrieval | Each role uses the tools and Skills it is authorized to access. ReturnsAgent supports seven operations. It can cancel an order, change its address, payment method, or items, process a return or exchange, and update the customer's default address. Before writing, it verifies the customer's identity and checks which changes they confirmed. Complaints are stored as separate tickets for human follow-up. For policy questions, SQLite FTS5 BM25 and ChromaDB retrieve candidates, reciprocal rank fusion (RRF) combines the rankings, and a language model reranks the results. |
| Conversation memory | Redis stores recent turns. ChromaDB stores episodic memories and user profiles. When a customer corrects an earlier statement, the system retains the previous version so agents can trace what changed over a long conversation. |
| Observability | The workspace shows planned and executing roles, call traces, latency, and token usage. The monitor adjusts routing weights based on recent performance. |

## 📊 Evaluation results

### End-to-end retail tasks

We ran `deepseek-v4-pro` through the shared orchestration entry point on a pinned version of τ²-bench retail. Each task ran once against a fresh copy of the official database. The evaluator checked the final business state and each task's applicable natural-language assertions. All 114 tasks received a valid score. [Official benchmark](https://github.com/sierra-research/tau2-bench/tree/fc0055dc4e0a316c3f83133267fbd6faaa770992)

| Official split | Passed / total | Single-trial pass rate |
| --- | ---: | ---: |
| Train | 63 / 74 | 85.14% |
| Test | 34 / 40 | 85.00% |
| **Overall** | **97 / 114** | **85.09%** |

[Retail evaluation details](evaluation/tau_retail/)

### RAG retrieval

The internal policy dataset contains 60 questions. The top-five metrics below cover the 54 answerable questions. The remaining six are diagnostic cases. Complete evidence hit rate measures the share of questions for which the top five results contain **all** required evidence.

| Retrieval method | Recall@5 | Complete evidence hit rate@5 |
| --- | ---: | ---: |
| BM25 | 65.74% | 61.11% |
| Vector search | 44.44% | 38.89% |
| Hybrid retrieval + RRF | 70.37% | 66.67% |
| Hybrid retrieval + RRF + LLM reranking | **93.52%** | **90.74%** |

[RAG evaluation details](evaluation/rag/)

## 🚀 Run locally

Start Docker Desktop with Docker Compose and make sure the Docker engine is running. Your model provider must support the Anthropic Messages API and tool calling. Run the following PowerShell commands from the repository root.

### 1. Configure the model

Create or open your local `.env` file.

```powershell
if (!(Test-Path .env)) { New-Item -ItemType File .env | Out-Null }
notepad .env
```

Enter your provider's API key and model ID. For a compatible third-party provider, uncomment the last line and set its Anthropic-compatible base URL. Keep real credentials on your machine.

```dotenv
ANTHROPIC_API_KEY=your-provider-api-key
ANTHROPIC_MODEL=your-model-id
# ANTHROPIC_BASE_URL=your-provider-base-url
```

### 2. Start the workbench and Langfuse

Run from the repository root with Docker Compose 2.20.3 or newer. The first build requires internet access. Keep existing `.env.langfuse` credentials. Stop legacy `supportflow-observe` containers first to avoid concurrent access to shared volumes.

```powershell
if (!(Test-Path .env.langfuse)) { python scripts/init_langfuse.py }
docker compose config --quiet
docker compose up -d --build --wait
```

Open the [workbench](http://localhost:5174), [Swagger](http://localhost:8000/docs), and [Langfuse](http://localhost:3300). Sign in using `LF_EMAIL` and `LF_PASSWORD` from `.env.langfuse`. The default build uses frontend source and exports `/chat` traces over OTLP. See [evaluation instructions](evaluation/trace_eval/LANGFUSE.md) for historical runs.

### 3. Check, stop and restart

```powershell
docker compose ps
docker compose logs --tail=100 backend web
docker compose stop
docker compose up -d --wait
```

### Standalone services

Each pair of commands starts and stops one module. Run `docker compose stop` first when switching from the full stack. All three entry points share project `supportflow`. Avoid `--remove-orphans` and `down -v` to preserve other services and data.

```powershell
# Backend
docker compose -f docker-compose.backend.yml up -d --build --wait
docker compose -f docker-compose.backend.yml stop

# Langfuse
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d --wait
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml stop
```

The backend includes Redis and ChromaDB. Use profiles `monitoring` and `gateway` for Prometheus and Nginx. To package an existing `SupportFlowFrontend/dist/index.html`, set `$env:FRONTEND_SOURCE='dist'` in PowerShell before building. Rebuild after changes. Use `Remove-Item Env:FRONTEND_SOURCE` to restore source builds.

For local Python 3.12 use `python -m pip install -r requirements.txt`. Production images install runtime packages only. The development image includes testing and DeepEval. The official τ² worker retains its isolated environment.
