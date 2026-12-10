<template>
  <section class="benchmark-panel">
    <form class="bench-controls" @submit.prevent="start">
      <label>题集
        <select v-model="split" :disabled="active">
          <option v-for="[id, title] in splits" :key="id" :value="id">{{ title }}</option>
        </select>
      </label>
      <template v-if="kind === 'rag'">
        <label>检索方法<select v-model="method" :disabled="active">
          <option value="bm25">BM25</option><option value="dense">向量检索</option>
          <option value="hybrid">混合检索 · RRF</option><option value="hybrid_rerank">混合检索 + LLM 重排</option>
        </select></label>
        <label>候选数<input type="number" min="5" max="25" v-model.number="candidateK" :disabled="active" required /></label>
      </template>
      <button type="submit" :disabled="active || starting">{{ starting ? '正在提交…' : '运行评测' }}</button>
    </form>
    <p class="muted">{{ kind === 'intent' ? '验证 TaskPlanner 输出的意图集合。完整题集含 135 条简单和 15 条复合诉求，标签完全一致且无需澄清时计为通过。' : kind === 'retail' ? '通过任务规划器与角色分发办理，每题使用独立业务库。运行会产生模型调用费用。' : '按标注的政策条款核验前五条证据。选择 LLM 重排会产生模型调用费用。' }}</p>
    <p v-if="error" role="alert">{{ error }} <button v-if="jobId && !timer" @click="poll">刷新状态</button></p>
    <div v-if="job" aria-live="polite" class="bench-status">
      <strong>{{ labels[job.status] || job.status }}</strong>
      <span v-if="job.total">{{ job.completed }} / {{ job.total }} 题</span>
      <progress v-if="active && job.total" :value="job.completed" :max="job.total"></progress>
      <small v-if="job.error">{{ job.error }}</small>
    </div>
    <template v-if="result">
      <div class="bench-metrics" v-if="kind === 'rag'">
        <div><small>Recall@5</small><strong>{{ pct(result.metrics['recall@5']) }}</strong></div>
        <div><small>完整证据命中率@5</small><strong>{{ pct(result.metrics['complete@5']) }}</strong></div>
        <div><small>中位耗时</small><strong>{{ result.latency_ms }} ms</strong></div>
      </div>
      <template v-else-if="kind === 'intent'">
        <div class="bench-metrics"><div v-for="[key,label] in [['overall','完全匹配率'],['simple','简单意图'],['compound','复合意图']]" :key="key">
          <small>{{ label }}</small><strong>{{ pct(result[key].passed / result[key].total) }}</strong>
          <small>{{ result[key].passed }} / {{ result[key].total }}</small>
        </div></div>
        <details><summary>逐题结果 · 执行错误 {{ result.errors }}</summary>
          <p v-for="row in result.cases" :key="row.id">{{ row.matched ? '通过' : '未通过' }} · {{ row.message }}<br>
            标注 {{ row.expected.join('、') }} · 预测 {{ row.predicted.join('、') || '—' }} {{ row.clarify ? '（需澄清）' : '' }} {{ row.error }}</p>
        </details>
      </template>
      <div class="bench-metrics" v-else>
        <div><small>Pass¹</small><strong>{{ pct(result.pass1) }}</strong></div>
        <div><small>通过 / 总数</small><strong>{{ result.passed }} / {{ result.total }}</strong></div>
        <div><small>有效评分</small><strong>{{ result.valid }}</strong></div>
      </div>
      <p v-if="kind === 'rag'">可回答题 {{ result.metrics.n }} · 诊断题 {{ result.diagnostic }}</p>
      <p v-if="result.failed_ids?.length">未通过题号：{{ result.failed_ids.join('、') }}</p>
      <p v-if="result.invalid_ids?.length">缺少有效评分：{{ result.invalid_ids.join('、') }}</p>
      <small>运行编号 {{ result.run_id }}</small>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { submitBenchmark, benchmarkStatus } from '../lib/backends.js'
const props = defineProps({ kind: String, settings: Object })
const splits = props.kind === 'intent' ? [['pilot','抽样 · 1 条简单 + 1 条复合'], ['all','全部 · 150 条']] : props.kind === 'retail' ? [['pilot','单题验证 · 73'],['train','训练 · 74'],['test','测试 · 40'],['all','全部 · 114']] : [['dev','开发集'],['test','测试集'],['all','全部题目']]
const labels = { running: '运行中', queued: '排队中', completed: '已完成', failed: '运行失败', cancelled: '已取消' }
const split = ref(splits[0][0]), method = ref('hybrid'), candidateK = ref(25)
const job = ref(null), jobId = ref(''), error = ref(''), starting = ref(false), timer = ref(null)
const active = computed(() => !!jobId.value && (!job.value || ['queued','running'].includes(job.value.status)))
const result = computed(() => job.value?.result)
const key = 'supportflow.bench.' + JSON.stringify([props.settings.endpoint, props.settings.userId, props.kind])
let disposed = false
const pct = value => (value * 100).toFixed(2) + '%'
async function poll() {
  timer.value = null
  try {
    const data = await benchmarkStatus(props.settings, jobId.value)
    if (disposed) return
    job.value = data
    error.value = ''
    if (active.value) timer.value = setTimeout(poll, 2000)
  } catch (e) {
    if (disposed) return
    error.value = e.message
    if (e.status === 404) { jobId.value = ''; job.value = null; sessionStorage.removeItem(key) }
  }
}
async function start() {
  starting.value = true; error.value = ''
  try {
    const config = { kind: props.kind, split: split.value, method: method.value, candidate_k: candidateK.value }
    const data = await submitBenchmark(props.settings, config)
    sessionStorage.setItem(key, JSON.stringify({ id: data.job_id, config }))
    if (disposed) return
    job.value = data; jobId.value = data.job_id; await poll()
  } catch (e) { error.value = e.message } finally { starting.value = false }
}
onMounted(() => {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key))
    if (saved?.id) { jobId.value = saved.id; split.value = saved.config.split; method.value = saved.config.method; candidateK.value = saved.config.candidate_k; poll() }
  } catch {}
})
onBeforeUnmount(() => { disposed = true; clearTimeout(timer.value) })
</script>