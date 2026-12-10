# SupportFlow 检索评测

在后端目录使用 Python 3.12 与项目依赖运行。默认检索范围包含固定版本的 27 条 τ² 政策和 2 篇 SupportFlow FAQ。检索在临时目录创建真实 Chroma 和 SQLite FTS5 索引。首次使用默认 embedding 需要模型缓存或可下载模型的网络。评测不读取订单、用户记忆或生产索引。

## 运行与复核

```powershell
python -m evaluation.rag validate
python -m evaluation.rag run --split dev --methods bm25,dense,hybrid --run-id data/eval/rag/dev01
python -m evaluation.rag run --split all --jobs 3 --run-id data/eval/rag/test01
python -m evaluation.rag score --run-id data/eval/rag/test01
python -m evaluation.rag compare --base evaluation/rag/baselines/prior_all --candidate data/eval/rag/test01
```

每次 run 使用新目录。默认四路全跑，重排从项目环境或 .env 读取 ANTHROPIC_MODEL、ANTHROPIC_API_KEY 与可选 ANTHROPIC_BASE_URL。默认合并运行全部 60 题，使用 --split test 可单跑原 40 题。不指定 hybrid_rerank 时无需模型密钥。可用 --dataset 指定其他同格式 JSONL。score 和 compare 完全离线。开发集用于调参，冻结集用于版本比较；修改题集应发布新版本。

## 数据与指标

60 道自建中文问题，其中 20 道开发题、40 道测试题。包含单条款、口语、多证据、易混对照和诊断题。gold_qrels 分数至少 2 记为相关；required_groups 每组至少命中一个条款才算找齐。诊断题记录排名，不计入可答题分母。失败的可答题按其实际返回的证据计分，完全失败计零。该基线衡量检索证据，不能代替最终答案或官方订单任务评分。

predictions.jsonl 保存每题分支排名、实际重排候选、重排 Top-5、成功或回退状态及延迟；cases.jsonl 保存标注快照；manifest.json 固定语料、题集、源码指纹、模型和配置；report.json 包含分题型及逐题指标。新版两路各取最多 32 条，融合后送入重排的上限也是 32 条，Top-10 覆盖指标仍只考察前 10 条。三种本地方法共用同一批实际分支结果，重排使用相同的 RRF 候选。时间为本机指定并发下、索引建好后查询所用时间，包含该阶段的等待。

## 首版基线

冻结集 36 道可答题、4 道诊断题。下表来自 baselines/retail_v1_test/report.json。开发集和一次独立断网重跑的记录也保存在 baselines 下。

| 方法 | Recall@5 | 完整证据@5 | P50 / P95 |
|---|---:|---:|---:|
| BM25 | 63.89% | 21/36 | 9 / 66 ms |
| Chroma 向量 | 40.28% | 13/36 | 90 / 192 ms |
| RRF | 68.06% | 23/36 | 90 / 193 ms |
| RRF + deepseek-v4-pro | 77.78% | 27/36 | 1231 / 1734 ms |

冻结集全部 40 次重排成功。7 道需要 FAQ 的可答题全部找齐；还有 9 道的必要证据在 RRF Top-10 就已缺失。可用 q031（口语询问能否退到另一张银行卡）定位候选缺失。开发集重排完整证据为 13/18，另有 2 道诊断题。断网重跑三种本地方法，冻结集各质量指标差值均为零。真实模型输出和实际延迟可能随运行变化。


## 统一 60 题的候选扩展实验

历史两次运行的原始预测合并于 baselines/prior_all，新版完整运行见 baselines/expanded_v1。两者使用相同题目、金标和 29 条语料。54 道可答题计入检索指标，另外 6 道诊断题计入延迟及回退统计。

| DeepSeek 重排 | Recall@5 | 完整证据@5 | P95 |
|---|---:|---:|---:|
| 原候选前 10 | 76.85% | 40/54 | 1.68 s |
| 候选上限 32 | 100.00% | 54/54 | 2.49 s |

当前知识库规模小于上限，本次每题均有 29 条候选。新版提示词要求覆盖复合问题的各个条件。两项变更同时生效，本实验衡量组合效果。58 次有效模型重排和 2 次回退均计入实际结果。该题集包含开发题，只代表当前语料与问题集上的结果。

## 按次指定候选数

`--candidate-k` 同时控制向量、BM25 的分支召回上限和 RRF 的重排候选上限，当前允许 5 至 32，默认采用生产配置 32。每次使用新的运行目录。

```powershell
python -m evaluation.rag run --split all --candidate-k 20 --jobs 3 --run-id data/eval/rag/k20_run02
python -m evaluation.rag run --split all --candidate-k 25 --jobs 3 --run-id data/eval/rag/k25_run02
```

本次两组结果分别保存在 baselines/candidate_20 与 baselines/candidate_25，包含配置、题集快照、逐题预测和评分报告。
