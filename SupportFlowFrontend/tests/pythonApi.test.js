import test from 'node:test'
import assert from 'node:assert/strict'
import { clearChatAttempts, createInitialSettings, requestChat, saveSettings } from '../src/lib/backends.js'

function storage() {
  const entries = new Map()
  return { getItem: key => entries.get(key) || null, setItem: (key, value) => entries.set(key, value) }
}
function setup(t, replies) {
  clearChatAttempts()
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push({ url, headers: init.headers, body: JSON.parse(init.body) })
    const reply = replies.shift()
    if (reply instanceof Error) throw reply
    return Response.json(reply.body, { status: reply.http || 200 })
  })
  return calls
}
const settings = { userId: 'test', endpoint: '/api/python', pythonToken: 'test-token', conversationId: 'c1' }
const base = { conv_id: 'c1', request_id: 'r1', response: '收到', status: 'success' }

test('Python 子任务、部分完成状态和工单回执传到展示层', async t => {
  const tasks = [{ task_id: 't1', status: 'success' }, { task_id: 't2', status: 'blocked',
    depends_on: [{ task_id: 't1', required_facts: ['ticket_no'] }] }]
  const ticket = { draft_id: 'D-test', status: 'draft' }
  const calls = setup(t, [{ body: { ...base, status: 'partial', ticket, task_results: tasks, planning_source: 'llm' } }])
  const result = await requestChat(settings, '登记并排查')
  assert.equal(calls[0].url, '/api/python/chat')
  assert.equal(calls[0].headers.get('Authorization'), 'Bearer test-token')
  assert.equal(calls[0].body.conv_id, 'c1')
  assert.ok(calls[0].body.client_request_id)
  assert.equal(result.planningSource, 'llm')
  assert.equal(result.status, 'partial')
  assert.deepEqual(result.ticket, ticket)
  assert.deepEqual(result.tasks, tasks)
})

test('退货回执独立于人工申诉工单', async t => {
  const orderReturn = { draft_id: 'R-test', status: 'return requested' }
  setup(t, [{ body: { ...base, ticket: null, order_return: orderReturn } }])
  const result = await requestChat(settings, '确认退货')
  assert.equal(result.ticket, null)
  assert.deepEqual(result.orderReturn, orderReturn)
})

test('网络超时和结构化 503 后复用请求号，成功后的新请求使用新编号', async t => {
  const calls = setup(t, [new TypeError('network'), { http: 503, body: { ...base, status: 'failed',
    error_code: 'task_failed', retryable: true, response: '请重试' } }, { body: base }, { body: base }])
  await assert.rejects(requestChat(settings, '请登记'), /network/)
  const failed = await requestChat(settings, '请登记')
  assert.equal(failed.status, 'failed')
  assert.equal(failed.retryable, true)
  assert.equal(failed.response, '请重试')
  await requestChat(settings, '请登记')
  await requestChat(settings, '请登记')
  const ids = calls.map(c => c.body.client_request_id)
  assert.equal(ids[0], ids[1])
  assert.equal(ids[1], ids[2])
  assert.notEqual(ids[2], ids[3])
})

test('无权访问时显示后端提供的错误详情', async t => {
  setup(t, [{ http: 403, body: { detail: '需要管理员权限' } }])
  await assert.rejects(requestChat(settings, 'test'), /403 需要管理员权限/)
})

test('旧 Python 设置迁移，访问凭证仅保留在内存', t => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  Object.defineProperty(globalThis, 'localStorage', { value: storage(), configurable: true })
  t.after(() => { if (previous) Object.defineProperty(globalThis, 'localStorage', previous); else delete globalThis.localStorage })
  localStorage.setItem('echomind.frontend.settings', JSON.stringify({ backend: 'python',
    endpoints: { python: '/local' }, userId: 'alice', conversationId: 'prior', pythonToken: 'old' }))
  const initial = createInitialSettings()
  assert.deepEqual(initial, { endpoint: '/local', userId: 'alice', conversationId: 'prior', pythonToken: '' })
  saveSettings({ ...initial, pythonToken: 'sensitive' })
  assert.ok(!localStorage.getItem('supportflow.frontend.settings').includes('sensitive'))
})
