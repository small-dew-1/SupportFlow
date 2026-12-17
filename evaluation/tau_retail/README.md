# SupportFlow 零售事务与 τ² 评测

## 范围

本模块使用英文文本 retail，固定 Sierra τ² 提交 `fc0055dc4e0a316c3f83133267fbd6faaa770992`。该版本包含 74 道训练题和 40 道测试题。SupportFlow 的聊天 API 和评测共享 `retail.runtime.RetailRuntime`。评测直接驱动此服务，每个任务和 trial 独立初始化 SQLite，不需要 Redis、Chroma 或在线 Web 服务。

零售会话支持身份核验、订单/账户/商品查询、取消、订单地址/支付/商品变更、退货、换货及默认地址变更。写工具先准备明细，后续用户确认后事务提交。操作回执记录在 SQLite；申诉工单走原客服入口。

## 数据与环境

以下 PowerShell 命令在 SupportFlow **Python 后端目录**执行。准备 Python 3.12、Git、uv 和一个独立虚拟环境，官方数据保存在项目外。Windows 检出时保留官方文件的 LF 换行以便验证哈希。

```powershell
git -c core.autocrlf=false clone https://github.com/sierra-research/tau2-bench.git ../tau2-official
git -C ../tau2-official -c core.autocrlf=false checkout fc0055dc4e0a316c3f83133267fbd6faaa770992
uv venv --python 3.12 .venv-tau
$py = (Resolve-Path .venv-tau/Scripts/python.exe).Path
uv pip install --python $py ../tau2-official anthropic==0.40.0 jsonschema python-dotenv
$env:TAU2_DATA_DIR = (Resolve-Path ../tau2-official/data).Path
$data = Join-Path $env:TAU2_DATA_DIR 'tau2/domains/retail'
```

在后端 `.env` 配置 `ANTHROPIC_MODEL`、`ANTHROPIC_API_KEY` 和所用服务的 `ANTHROPIC_BASE_URL`。真实评测会调用模型，当前配置由同一供应商负责 Agent、模拟用户和适用题目的自然语言评判。

## 验证与运行

```powershell
& $py -m evaluation.tau_retail.contracts --retail-data $data
& $py -m evaluation.tau_retail --data $env:TAU2_DATA_DIR --split train --only 73 --return-only --out data/eval/tau/pilot
& $py -m evaluation.tau_retail --data $env:TAU2_DATA_DIR --split test --trials 1 --jobs 4 --out data/eval/tau/test01
```

第一条将七种写操作的最终业务状态逐项与官方工具比较。第二条限制 Agent 只办理退货，验证一条训练任务的完整链路。第三条运行整个固定测试划分。相同配置和代码可在原输出目录续跑；`--retry-invalid` 只重试无有效记录的试验，并保留旧记录。更改代码、任务集或模型时使用新目录。单次 trial 的结果只能报告为该次通过率。

每个运行目录保存清单和汇总。每个 trial 包含对话、工具事件、SQLite、最终快照和官方评估明细。评估器使用真实快照作为预测状态，调用官方参考动作生成目标状态，由官方 evaluator 比较。另行检查任务指定的自然语言断言。没有断言的任务标记为 `NOT_APPLICABLE`。参考动作自身的工具报错保留在 `official.json`；解读时结合任务核对。通过要求正常终止且得分为 1，分母保留全部计划试验。模拟对话、数据库和 API 凭据勿提交到 Git。

### 合并训练与测试划分的单次试验

以下命令用相同代码与配置分别初始化 114 个独立任务，并在同一次运行中统计原始 74 道训练题与 40 道测试题。

```powershell
& $py -m evaluation.tau_retail --data $env:TAU2_DATA_DIR --split base --trials 1 --jobs 6 --out data/eval/tau/base01
& $py -m evaluation.retail_score --run data/eval/tau/base01 --splits "$data/split_tasks.json"
```

`pass1.json` 包含分组分母、有效评分数、通过数和各题结果。比较配置时应使用完整的同版本运行。已经参与排错的题目应注明为开发回归数据。

## 本地使用真实业务入口

默认零售库位于 `data/retail/supportflow.sqlite`（Compose 容器内 /app/data/retail/supportflow.sqlite）。空库首次启动自动导入四笔官方格式订单；已有演示库或完整官方库保留业务状态。试用退货可用 ava.moore6020@example.com / #W4817420 或 omar.khan3563@example.com / #W6304490，两笔均已送达。完整评测使用每题独立导入的官方库。手动试用完整官方种子时，显式导入独立数据库，再在后端服务环境设置 `SUPPORTFLOW_RETAIL_DB` 为该文件路径。容器部署需使用容器内可写的持久卷路径，宿主机与容器路径分别设置。

```powershell
& $py -m retail import --seed "$data/db.json" --db data/retail/official-demo.sqlite
& $py -m retail export --db data/retail/official-demo.sqlite --out data/retail/export.json
```

导出目标需为新文件。前端与 Swagger 共用 `POST /chat`，省略 domain 即可自动规划。具体退换货由 ReturnsAgent 使用零售执行器办理，其他咨询按原角色分发。Compose 默认启用四单演示库。本机运行请在 .env 设置 SUPPORTFLOW_RETAIL_DB=data/retail/supportflow.sqlite。评测默认验证零售执行器；添加 `--entry orchestrator` 走任务规划与角色分发，使用独立会话历史、工单及零售库，跳过 HTTP、Redis 和远端 RAG/MCP。零售接口先按邮箱或姓名加邮编核验，跨轮沿用相同 `user_id` 与 `conv_id`，每条新消息使用新的 `client_request_id`，网络重试复用原编号。生产 Bearer 账户的 `user_id` 应对应绑定的零售账户。设置 `SUPPORTFLOW_RETAIL_LANGUAGE=en` 可使用英文操作预览，默认中文。

业务语义依据 [Sierra τ² retail](https://github.com/sierra-research/tau2-bench/tree/fc0055dc4e0a316c3f83133267fbd6faaa770992)。事务存储、业务语义和官方评测桥适配自 [OrderWeave](https://github.com/zaughterCoding/OrderWeave)，许可证位于 `retail/ORDERWEAVE-LICENSE` 和 `knowledge/retail/LICENSE`。



## 统一入口优化记录

上一轮统一编排基线通过 35/114。任务 2、3 的商品目录问题曾先后交给多个角色；任务 16 的取消及退货诉求从订单客服切换到通用客服；任务 0 的后续付款讨论也曾离开零售会话。针对这些轨迹做了以下修改。

1. 在配置官方零售库的请求上，由 TaskPlanner 对明确零售事务创建单个 retail_service 子任务，交给 ReturnsAgent。保留用户原始的数量、价格和操作顺序约束。混合投诉、登录问题等留给通用规划器拆分。
2. 角色名称沿用 returns；API 与评测使用相同的七种官方写工具。SQLite 的身份核验、草稿、展示、确认和事务提交守卫继续生效。
3. 支付方式、商品规格、身份信息等承接性回复可恢复零售角色。单一零售任务保留原始问题；混合任务向执行器传递子任务范围。新主题仍可重新分派。
4. 通过 /chat 测试验证退货办理后切换 TechnicalAgent，并检查投诉、工单、技术和政策问题会回到完整规划器。

复测使用固定官方版本、同一份 base 划分和每题一次的新运行。带上 `--entry orchestrator`，再用 `evaluation.retail_score` 核对每题评分。此前的 97/114 使用独立 RetailRuntime 入口。

第一轮修改后，统一入口通过 91/114（79.82%）。进一步按失败轨迹修改了以下三点：

- 购物目录查询和描述已购商品的问法也可生成零售任务。承接上轮的支付与额度约束继续由零售角色处理。技术、投诉、政策等信号仍优先回到完整规划器。
- 给已核验用户的详情返回附加本人订单索引，以商品、状态和既有地址定位订单。写操作继续使用事务时的状态校验。提示词明确原地址与原支付方式应从来源订单复制，必选规格或价格限制无匹配时须明示。
- 纯交易中的紧迫用语保留为优先级，避免将仍可办理的业务整段替换成人工升级回复；显式要求人工仍可由角色执行转人工工具。

最终实测（deepseek-v4-pro，每题一次）：相同 114 题由 35/114（30.70%）提升至 98/114（85.96%），其中原 train 为 63/74（85.14%），原 test 为 35/40（87.50%）。114 题均取得有效评分且正常终止。任务已用于开发回归，结果不能代表未见任务的泛化率。

## 网页评测中心

按根目录 README 初始化配置后，在仓库根目录执行 `docker compose up -d --build --wait`。默认后端构建目标 evaluation-web 将固定版本的官方数据和独立 Python worker 打入镜像。仅需要轻量服务时可设置 SUPPORTFLOW_BACKEND_TARGET=production；该模式若要启用 Retail 网页评测，需要另外提供 TAU2_DATA_DIR 与 SUPPORTFLOW_TAU_PYTHON。本机 Python 部署时这两个变量分别指向官方 data 目录和安装了固定版本 tau2 的 Python 可执行文件。

评测中心支持 RAG 的划分、方法与候选数，以及 Retail 的训练题 73、40 题测试、74 题训练或全部 114 题。Retail 使用统一编排入口。启用鉴权的部署须使用管理令牌。运行目录默认在 data/eval/web，日志按运行编号保存；服务重启会终止进行中的网页任务，磁盘报告保留。浏览器按供应商用量和本地填写的模型单价估算人民币费用。
