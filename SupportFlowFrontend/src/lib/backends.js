import { pollEvaluation } from './evaluationJobs.js'

const settingsKey = 'supportflow.frontend.settings'
const attempts = new Map()

export function createInitialSettings() {
  let saved = {}
  try {
    const current = localStorage.getItem(settingsKey)
    if (current) {
      saved = JSON.parse(current) || {}
    } else {
      // 首次升级仅继承原 Python 连接，不带入其他服务的会话或凭证。
      const old = JSON.parse(localStorage.getItem('echomind.frontend.settings') || '{}')
      saved = { endpoint: old.endpoints?.python, userId: old.userId,
        conversationId: old.backend === 'python' ? old.conversationId : '' }
    }
  } catch { /* 存储不可用时使用默认连接。 */ }
  return {
    endpoint: saved.endpoint || globalThis.window?.__SUPPORTFLOW_CONFIG__?.pythonApiUrl || '/api/python',
    userId: saved.userId || 'u1001', conversationId: saved.conversationId || '', pythonToken: ''
  }
}

export function saveSettings({ endpoint, userId, conversationId }) {
  localStorage.setItem(settingsKey, JSON.stringify({ endpoint, userId, conversationId }))
}

export function requestHealth(settings) { return request(settings, '/health') }
export function requestMonitor(settings) { return request(settings, '/monitor') }
export function requestSkills(settings) { return request(settings, '/skills') }
export function reloadSkills(settings) { return request(settings, '/skills/reload', { method: 'POST' }) }
export function requestKnowledgeStats(settings) { return request(settings, '/knowledge/stats') }

export async function runEvaluation(settings, body = null, options = {}) {
  const taskKey = `supportflow.eval:${settings.endpoint}:${settings.userId}`
  const oldKey = `echomind.eval:python:${settings.endpoint}:${settings.userId}`
  const saved = sessionStorage.getItem(taskKey) || sessionStorage.getItem(oldKey)
  const initial = saved ? { job_id: saved, status: 'queued', completed: 0, total: 0 }
    : await request(settings, '/eval/run', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: body ? JSON.stringify(body) : undefined
      })
  if (!initial.job_id) throw new Error('评测服务未返回任务编号')
  sessionStorage.setItem(taskKey, initial.job_id)
  sessionStorage.removeItem(oldKey)
  try {
    const result = await pollEvaluation(initial, id => request(settings, `/eval/jobs/${encodeURIComponent(id)}`), options)
    if (result) sessionStorage.removeItem(taskKey)
    return result
  } catch (error) {
    if (error.terminal || error.status === 404) sessionStorage.removeItem(taskKey)
    throw error
  }
}

export function requestSearch(settings, query, topK = 5, scope = 'retail') {
  return request(settings, `/search?${new URLSearchParams({ query, top_k: String(topK), scope })}`, { method: 'POST' })
}

export function clearChatAttempts() { attempts.clear() }

export async function requestChat(settings, message) {
  const key = JSON.stringify([settings.endpoint, settings.userId, settings.conversationId, message])
  // 网络中断或办理结果未知时，用同一请求号查询后端回执，避免重复办理。
  if (!attempts.has(key)) {
    if (attempts.size >= 100) attempts.delete(attempts.keys().next().value)
    attempts.set(key, crypto.randomUUID())
  }
  const body = { message, user_id: settings.userId || 'anonymous',
    conv_id: settings.conversationId || undefined, client_request_id: attempts.get(key) }
  let raw
  try {
    raw = await request(settings, '/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    })
  } catch (error) {
    // FastAPI 的失败回执以 HTTP 503 返回，仍包含用户可读的回复和任务状态。
    if (error.status !== 503 || error.data?.status !== 'failed' || !error.data.request_id) throw error
    raw = error.data
  }
  if (raw.status !== 'failed') attempts.delete(key)
  return {
    conversationId: raw.conv_id, requestId: raw.request_id, response: raw.response,
    status: raw.status, retryable: raw.retryable, errorCode: raw.error_code,
    intent: raw.intent, agentType: raw.agent_type, primaryAgent: raw.primary_agent,
    routingReason: raw.routing_reason, routingConfidence: raw.routing_confidence,
    planningSource: raw.planning_source, tasks: raw.task_results || [], performance: raw.performance, retailOperation: raw.retail_operation, ticket: raw.ticket, orderReturn: raw.order_return,
    latencyMs: raw.latency_ms, knowledgeUsed: raw.knowledge_used, escalated: raw.escalated,
    toolsUsed: raw.tools_used || []
  }
}

export async function requestToolTrace(settings, requestId) {
  if (!requestId) return null
  const raw = await request(settings, `/trace/tool/${encodeURIComponent(requestId)}`)
  if (!raw.found) return null
  return { trace: { toolsUsed: raw.trace?.tools_used || [], toolCalls: raw.trace?.tool_calls || [] } }
}

export function addKnowledge(settings, documents) {
  return request(settings, '/knowledge/add', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ documents }) })
}

export function uploadKnowledge(settings, file) {
  const form = new FormData()
  form.append('file', file)
  return request(settings, '/knowledge/upload', { method: 'POST', body: form })
}

async function request(settings, path, options = {}) {
  const headers = new Headers(options.headers)
  if (settings.pythonToken) headers.set('Authorization', `Bearer ${settings.pythonToken}`)
  const response = await fetch(settings.endpoint.replace(/\/+$/, '') + path, {
    ...options, headers, signal: AbortSignal.timeout(path === '/chat' ? 190000 : 20000)
  })
  const text = await response.text()
  let data
  try { data = JSON.parse(text) } catch { data = text }
  if (!response.ok) {
    const detail = data?.response || data?.detail || text || response.statusText
    const error = new Error(`${response.status} ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`)
    error.status = response.status
    error.data = data
    throw error
  }
  return data
}


export function submitBenchmark(settings, body) {
  return request(settings, '/eval/bench', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
}
export function benchmarkStatus(settings, id) {
  return request(settings, '/eval/bench/' + encodeURIComponent(id))
}
