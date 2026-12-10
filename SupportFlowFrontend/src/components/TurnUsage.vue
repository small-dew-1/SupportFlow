<template>
  <details class="turn-usage">
    <summary>{{ summary }} · {{ cost == null ? '费用待估算' : '预计 ¥' + cost.toFixed(6) }}</summary>
    <div v-if="calls.length" class="usage-grid">
      <div v-for="call in calls" :key="call.stage + calls.indexOf(call)">
        <strong>{{ call.model }}</strong> · {{ call.stage }} · {{ call.latency_ms }} ms
        <small>输入 {{ call.input_tokens ?? '—' }} · 输出 {{ call.output_tokens ?? '—' }} · 缓存读取 {{ call.cache_read_input_tokens ?? '—' }}</small>
      </div>
    </div>
    <details v-if="models.length"><summary>设置估算单价（元 / 百万 tokens）</summary>
      <fieldset v-for="model in models" :key="model"><legend>{{ model }}</legend>
        <label v-for="[key, label] of tokenFields" :key="key">{{ label }}
          <input type="number" min="0" step="any" :value="rates[model]?.[key]" @input="setPrice(model, key, $event.target.value)" />
        </label>
      </fieldset>
    </details>
  </details>
</template>
<script>
import { reactive } from 'vue'
const storeKey = 'supportflow.modelPrices.cny'
let saved = {}
try { saved = JSON.parse(localStorage.getItem(storeKey)) || {} } catch {}
const rates = reactive(saved)
function setPrice(model, key, value) {
  rates[model] = { ...rates[model], [key]: value }
  try { localStorage.setItem(storeKey, JSON.stringify(rates)) } catch {}
}
</script>
<script setup>
import { computed } from 'vue'
import { estimateCost, tokenFields } from '../lib/usage.js'
const props = defineProps({ performance: Object })
const calls = computed(() => props.performance?.llm_calls || [])
const models = computed(() => [...new Set(calls.value.map(c => c.model))])
const summary = computed(() => {
  const usage = props.performance?.llm
  if (!usage?.usage_reported_calls) return calls.value.length ? '模型未报告 token 用量' : '本轮无已记录模型调用'
  return '输入 ' + usage.input_tokens + ' · 输出 ' + usage.output_tokens + ' tokens'
})
const cost = computed(() => estimateCost(calls.value, rates))
</script>