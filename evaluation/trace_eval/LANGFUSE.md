# τ² 多轮语义评测与 Langfuse

在仓库根目录使用独立的 Python 3.12 环境安装 requirements-semantic.txt。当前组合为 DeepEval 4.3.7、Anthropic 0.40.0。项目 .env 的 ANTHROPIC_API_KEY 需要是 DeepSeek 官方密钥。只使用沙箱对话，语义评审会把用户及助手发言、政策、工具摘要交给官方 DeepSeek API。请勿将真实用户数据直接发给评审。

## 本机服务

仅首次创建凭证时运行 python scripts/init_langfuse.py。已有 .env.langfuse 时跳过。它独立于业务 .env，禁止提交或分享。

```powershell
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml ps
```

打开 http://localhost:3300，以 .env.langfuse 中 LF_EMAIL 和 LF_PASSWORD 登录 Retail 项目。Traces 页按运行目录名标签过滤。建议用官方分、coverage 和 grounding 交叉筛选，在时间线上展开 turn、agent、tool、llm。成本用 agent_cny、benchmark_cny 和 semantic_cny 三项自定义分数，benchmark 已包含 agent。服务自带的美元估价不用于本实验。停用时使用同一 compose 命令的 stop 子命令。

## 执行顺序

先在原 τ² 环境以 --entry orchestrator --split base --trials 1 --trace --pricing config/model_pricing.json 生成完整轨迹。评测根目录名必须唯一。保持 TRACE_LANGFUSE_ENABLED=false，批量回填可避免同时通过 OTLP 重复采集。运行结束后切换到语义评测环境。

```powershell
$run = 'data/eval/tau/full-trace-1217'
python -m evaluation.trace_eval score --run-id $run --pricing config/model_pricing.json --offline
python -m evaluation.trace_eval semantic --run $run --jobs 5
python -m evaluation.trace_eval analysis --run $run --splits "$env:TAU2_DATA_DIR/tau2/domains/retail/split_tasks.json"
python -m evaluation.trace_eval publish --run $run
python -m evaluation.trace_eval verify --run $run
```

score、analysis 与 verify 不调用模型。semantic 按完整会话分别执行两次 ConversationalGEval，单独计费，不受原 τ² --max-cost 控制。先用 --only 0,9 做小样本。评分已存在时跳过，输入、模型、评分步骤、价格或政策变化时要求新运行目录。每项保留中文理由及 Token 台账。分值为人工设计的 0–10 量表除以 10，0.8 为本次建议的复核阈值，未经人工标注校准。工具证据保留核心状态和最多 1600 字符的片段，不宜单独判定精确交易参数。

publish 只访问 127.0.0.1:3300，使用稳定标识，支持 --only 0。上传节点元数据和 Judge 理由，不上传完整对话。理由可能提到测试商品、订单等细节。入库存在短暂延迟。verify 使用标签分页逐条核对三个数量。原始评测数据及报告放在被 Git 忽略的 data/eval 目录。

若官方 Judge 连接出错，且 trial 1 有完整快照与用户 STOP 标记，可在原 τ² 环境对受信任的本地实验执行 python -m evaluation.trace_eval.retry_judge --run $run --data $env:TAU2_DATA_DIR --case 68。仅用于整批结束后恢复单次 NL 评分故障，会另行计费，保留原试验备份并更新结果和汇总。原有失败节点缺失 usage 时，费用只汇总已知值。

当前统一编排评测使用独立的历史及 SQLite。没有经过 HTTP、Redis、线上记忆或远端 RAG/MCP，单轮耗时不等于生产接口响应时间。

