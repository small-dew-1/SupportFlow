// 每个并发槽独立判断是否过期，变更连接或新开会话会使旧响应失效。
export function createRequestState(settings) {
  let generation = 0
  let sequence = 0
  const latest = new Map()
  return {
    invalidate() { generation += 1 },
    begin(slot) {
      const revision = generation
      const id = ++sequence
      const snapshot = { ...settings }
      latest.set(slot, id)
      return { settings: snapshot,
        isCurrent: () => revision === generation && latest.get(slot) === id && settings.endpoint === snapshot.endpoint }
    }
  }
}
