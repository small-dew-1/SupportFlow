<template>
  <div class="request-inspector">
    <section class="inspector-section">
      <div class="inspector-section-heading">
        <h3>请求追踪</h3>
        <span class="state-label">
          <i :class="{ working: busy, complete: lastResponse && !busy }"></i>
          {{ busy ? '处理中' : lastResponse ? statusLabel(lastResponse.status) : '待开始' }}
        </span>
      </div>
      <p class="inspector-intro">{{ busy ? '正在等待服务返回处理结果。' : lastResponse ? '本次请求的处理路径与路由结果。' : '发送一条消息，查看 Agent 的处理过程。' }}</p>
      <ol class="trace-steps" :class="{ complete: lastResponse && !busy }">
        <li>
          <span class="trace-step-icon">
            <AppIcon name="search" />
          </span>
          <div>
            <strong>任务规划</strong>
            <p>{{ lastResponse ? planningLabel(lastResponse) : '等待任务计划' }}</p>
          </div>
        </li>
        <li>
          <span class="trace-step-icon">
            <AppIcon name="book" />
          </span>
          <div>
            <strong>知识检索</strong>
            <p>{{ lastResponse ? lastResponse.knowledgeUsed ? '已使用知识库' : '未使用知识库' : '查找相关业务知识' }}</p>
          </div>
        </li>
        <li>
          <span class="trace-step-icon">
            <AppIcon name="route" />
          </span>
          <div>
            <strong>Agent 路由</strong>
            <p>{{ lastResponse ? lastResponse.primaryAgent || lastResponse.agentType || '未返回 Agent' : '分配给合适的 Agent' }}</p>
          </div>
        </li>
        <li>
          <span class="trace-step-icon">
            <AppIcon name="chat" />
          </span>
          <div>
            <strong>生成回复</strong>
            <p>{{ busy ? '等待回复' : lastResponse ? lastResponse.escalated ? '建议人工核验' : statusLabel(lastResponse.status) : '等待新的请求' }}</p>
          </div>
        </li>
      </ol>
      <ol v-if="lastResponse?.tasks?.length" class="task-results" aria-label="子任务执行结果">
        <li v-for="task in lastResponse.tasks" :key="task.task_id">
          <strong>{{ task.task_id }} · {{ task.question }}</strong>
          <small>{{ statusLabel(task.status) }} · 计划角色 {{ task.agent }}<template v-if="task.executed_agent"> · 执行角色 {{ task.executed_agent }}</template></small>
          <small v-if="task.depends_on?.length">依赖 {{ task.depends_on.map(d => d.task_id).join('、') }}</small>
          <small v-if="task.error_code">原因 {{ task.error_code }}</small>
        </li>
      </ol>
      <p v-if="lastResponse?.orderReturn" class="routing-note">退货回执 · {{ lastResponse.orderReturn.draft_id }} · {{ ticketStates[lastResponse.orderReturn.status] || lastResponse.orderReturn.status }}</p>
      <p v-if="lastResponse?.ticket" class="routing-note">工单回执 · {{ lastResponse.ticket.ticket_no || lastResponse.ticket.draft_id }} · {{ ticketStates[lastResponse.ticket.status] || lastResponse.ticket.status }}</p>
      <p v-if="lastResponse?.status === 'failed'" class="routing-note">{{ lastResponse.errorCode }} · {{ lastResponse.retryable ? '可以重试这条消息' : '请先核验办理结果' }}</p>
      <div class="request-metrics">
        <div>
          <span>响应耗时</span>
          <strong>
            {{ lastResponse ? lastResponse.latencyMs : '—' }}
            <small v-if="lastResponse"> ms</small>
          </strong>
        </div>
        <div>
          <span>路由置信度</span>
          <strong>{{ lastResponse ? formatPercent(lastResponse.routingConfidence) : '—' }}</strong>
        </div>
      </div>
      <p v-if="lastResponse?.routingReason" class="routing-note">{{ lastResponse.routingReason }}</p>
      <details v-if="lastTrace?.trace" class="inspector-tools">
        <summary>
          <span>工具调用</span>
          <span class="count-tag">{{ lastTrace.trace.toolCalls?.length || 0 }}</span>
          <AppIcon name="chevron" />
        </summary>
        <div v-for="(call, index) in lastTrace.trace.toolCalls" :key="index" class="trace-call-item">
          <div class="trace-call-meta">
            <strong>{{ call.tool_name }}</strong>
            <span>{{ call.latency_ms ?? '—' }} ms</span>
          </div>
          <pre>{{ formatJson(call.input || {}) }}</pre>
        </div>
        <p v-if="!lastTrace.trace.toolCalls?.length" class="muted">{{ lastTrace.trace.toolsUsed?.length ? lastTrace.trace.toolsUsed.join(' · ') : '本次没有记录到工具输入。' }}</p>
      </details>
    </section>
    <section class="inspector-section">
      <div class="inspector-section-heading">
        <h3>运行状态</h3>
        <button class="icon-button" @click="$emit('refresh')" aria-label="刷新运行状态" title="刷新运行状态">
          <AppIcon name="refresh" />
        </button>
      </div>
      <div class="runtime-metrics">
        <div>
          <span>请求</span>
          <strong>{{ monitorData.loaded ? totalRequests : '—' }}</strong>
        </div>
        <div>
          <span>Agent</span>
          <strong>{{ monitorData.loaded ? agentCount : '—' }}</strong>
        </div>
        <div>
          <span>告警</span>
          <strong :class="{ danger: activeAlerts.length }">{{ monitorData.loaded ? activeAlerts.length : '—' }}</strong>
        </div>
      </div>
      <p v-if="activeAlerts.length" class="alert-note">
        <AppIcon name="alert" />
        {{ activeAlerts[0].detail || activeAlerts[0].title }}
      </p>
      <p v-else class="runtime-note">{{ monitorData.loaded ? '当前没有活跃告警' : '连接服务后查看运行状态' }}</p>
    </section>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import AppIcon from './AppIcon.vue'

const props = defineProps({
  lastResponse: { type: Object, default: null },
  lastTrace: { type: Object, default: null },
  busy: { type: Boolean, default: false },
  monitorData: { type: Object, required: true }
})
defineEmits(['refresh'])
const activeAlerts = computed(() => props.monitorData.active_alerts || [])
const agentCount = computed(() => Object.keys(props.monitorData.agent_stats || {}).length)
const totalRequests = computed(() => Object.values(props.monitorData.agent_stats || {}).reduce((sum, item) => sum + Number(item.total || 0), 0))
const states = { success: '已完成', partial: '部分完成', failed: '失败', blocked: '前置条件未满足', clarify: '待澄清' }
const ticketStates = { 'return requested': '已申请退货', draft: '等待确认', pending_review: '待核查', cancelled: '已取消' }
function statusLabel(status) { return states[status] || status || '已返回' }
function planningLabel(response) {
  if (response.routingReason === 'return_command') return '订单退货指令'
  if (!response.tasks.length) return response.routingReason === 'ticket_command' ? '工单指令' : '无子任务记录'
  const sources = { llm: '模型规划', llm_assisted: '辅助识别', fallback: '降级识别', critical: '紧急升级', provided: '指定意图' }
  return `${sources[response.planningSource] || response.planningSource || '任务计划'} · ${response.tasks.length} 项`
}
function formatPercent(value) {
  const number = Number(value || 0)
  return `${(number <= 1 ? number * 100 : number).toFixed(1)}%`
}
function formatJson(value) { return JSON.stringify(value ?? {}, null, 2) }
</script>
