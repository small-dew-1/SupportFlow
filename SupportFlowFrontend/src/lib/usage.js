export const tokenFields = [
  ['input_tokens', '输入'], ['output_tokens', '输出'],
  ['cache_read_input_tokens', '缓存读取'], ['cache_creation_input_tokens', '缓存写入']
]

// 按每次模型调用分别计价，缺失的用量或费率不作为零费用处理。
export function estimateCost(calls, rates) {
  if (!calls?.length) return null
  let total = 0
  for (const call of calls) {
    if (call.input_tokens == null || call.output_tokens == null) return null
    for (const [key] of tokenFields) {
      const count = call[key] ?? 0
      if (!count) continue
      const rate = rates[call.model]?.[key]
      if (rate == null || rate === '' || !Number.isFinite(Number(rate)) || Number(rate) < 0) return null
      total += count * Number(rate) / 1e6
    }
  }
  return total
}