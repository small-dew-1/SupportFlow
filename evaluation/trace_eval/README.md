# SupportFlow Trace 与离线评测

## 采集

默认不采集。启动后端前在环境中设置以下变量，修改 Docker 环境后需要重新创建后端容器。

```dotenv
TRACE_ENABLED=true
TRACE_LOCAL_ENABLED=true
TRACE_LOCAL_DIR=data/eval/traces
TRACE_LANGFUSE_ENABLED=false
```

每次 /chat 在响应头返回 X-Trace-Id，按请求写入一个 *.spans.jsonl 文件。Compose 的默认位置是 backend-data 卷内的 /app/data/eval/traces。会话及工具参数用 HMAC 摘要关联。跨 worker 或重启保留关联时，使用密钥管理服务为所有实例设置相同的随机 TRACE_HASH_KEY。默认使用进程内随机密钥。Trace 不保存对话正文或工具原始回执。按环境设置磁盘保留期，限制访问，定期归档。

τ² 在原有运行命令后添加 --trace 为每个 trial 保存一个根节点，各轮对应 turn 节点。--pricing 会自动开启采集。完整运行命令见 [零售评测](../tau_retail/README.md)。原有 trajectory.json 和 snapshot.json 仍包含原始测试数据，只在隔离实验环境使用。不要提交到 Git 或上传到观测平台。

## 离线评分

在仓库根目录执行。--run-id 接受实际目录，可以指向 Trace 目录、τ² 运行根目录或单题目录。使用新的 --out 保留之前报告。

```powershell
python -m evaluation.trace_eval replay --run-id data/eval/traces --offline --out data/eval/report01
python -m evaluation.trace_eval score --run-id data/eval/v1 --pricing config/model_pricing.json
python -m evaluation.trace_eval inspect --run-id data/eval/v1 --case-id 0
python -m evaluation.trace_eval compare --base data/eval/v1 --candidate data/eval/v2
```

score 和 replay 使用同一离线评分逻辑。默认报告在运行目录 reports 下，包含 metrics.json、cases.csv、report.md。inspect 打印逐题工具轨迹和证据标识。compare 要求题号、trial 和价格口径一致。修改代码后需要重新执行受影响的用例才能衡量行为变化。

旧版 τ² 读取 trajectory.json、events.json 和 result.json。只有 manifest、summary 或 pass1 不能还原执行轨迹。旧日志的错误回执可能包含未派发请求，故单列 error_results。缺少完整确认记录、费用或耗时的指标显示 unknown 或 null。当前版本优先读取 result.json 指定的 attempt，避免重复计入重试。直接读取在线 Trace 时以会话作为样本，不推测官方成功率。

可通过 --references refs.json 指定按题号映射的局部约束，未指定的工具允许出现。expected_calls 按原始 trajectory.json 成功回执逐个匹配参数子集，同一次调用最多匹配一次。该检查需要原始轨迹。示例仅说明格式。

```json
{
  "0": {
    "required_tools": ["get_order_details"],
    "forbidden_tools": ["cancel_pending_order"],
    "expected_calls": [
      {"name":"return_delivered_order_items","action_status":"executed","arguments":{"order_id":"#1234567"}}
    ],
    "expected_sequence": ["get_order_details", "return_delivered_order_items"]
  }
}
```

repeat_candidates 表示同请求两次写入间相同参数的重复读取，仅作诊断。确认规则核对展示、轮次、审批记录、操作编号、参数摘要及提交事件，不对用户原话做语义判断。issues 和 unknown 不覆盖原始官方分数。ReplayToolDispatcher 和 ReplayMessages 可在单测中分别注入历史工具回执和预先录制的 SDK 回复。前者遇到顺序或参数偏差立即抛出 ReplayMismatch，最后调用 finish 检查剩余步骤。

## 费用口径

复制 config/model_pricing.json 填写模型名称、价格版本及人民币每百万 Token 单价。input_includes_cache 表示供应商输入统计是否已包含缓存读写。未知价格或缺少 usage 时仅汇总已知部分，不将未知记作免费。known_by_stage 按阶段列出已知费用，known_by_purpose 分离 agent、simulator 和 judge。cost_per_success_cny 使用全体任务 Agent 费用除以成功数，要求评分与费用完整。费用依据 SDK 上报用量，不包含未上报重试、基础设施或第三方工具账单。

τ² 命令可加 --pricing config/model_pricing.json --max-cost 10。使用完整非负价格，单次进程内按最高输入价格保守预留，限制通过 create_message 的模型请求并禁用该评测客户端的 SDK 自动重试。budget.json 记录保守结算，重启前请从总预算扣除此前费用。外部向量接口和其他独立客户端不受这个预算限制。

## 可选插件

本地回放无需第三方评测依赖。需要插件时在对应 Python 环境安装 requirements-trace.txt。Langfuse 设置 TRACE_LANGFUSE_ENABLED=true，按平台配置 OTEL_EXPORTER_OTLP_ENDPOINT 与 OTEL_EXPORTER_OTLP_HEADERS，使用 OTLP HTTP 批量上报。详见 [Langfuse OTLP](https://langfuse.com/docs/opentelemetry/get-started)。检查接收端与密钥后再开启。

使用 --deepeval --references refs.json 对包含 expected_sequence 的题增加 DeepEval 工具名评分。强制 --offline 时禁止外部插件。官方业务评分仍以数据库与自然语言断言为准。

## 验证

```powershell
python -m pytest -q tests/test_trace_eval.py
```


### DeepSeek 分时价格

config/model_pricing.json 保存每百万 Token 的人民币高峰单价，按调用开始时间换算北京时间。周一到周五 09:00–12:00、14:00–18:00 使用高峰价，其余时间按半价估算。节假日按 2026、2027 年国务院公布的放假安排排除，跨年或供应商调价后需更新版本及日历。Anthropic 兼容接口的 input_tokens 已排除缓存命中，cache_creation_input_tokens 当前恒为零。cache_write 仅作为预算预留的保守占位。budget.json 的 spent_cny 使用保守上界，离线报告的 total_cost_cny 才是按用量、缓存和时段计算的估算费用。最终请以供应商账单为准。
