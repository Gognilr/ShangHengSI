<script setup lang="ts">
import { inject, ref, watch } from 'vue'
import BidOriginalSides from './BidOriginalSides.vue'
import { bidApi, type BidCellDetail } from '@/api/bid'
import { ApiError } from '@/api/http'
import { bidResultsKey } from './results'

const props = defineProps<{ requirementId:string; bidderId:string }>()
const emit=defineEmits<{tender:[];files:[id:string]}>()
const ctx = inject(bidResultsKey)!
const data = ref<BidCellDetail>(), error = ref(''), retry = ref(0)
watch(() => [ctx.projectId, props.requirementId, props.bidderId, retry.value] as const, async ([project,rid,bid],_,cleanup) => {
  let active=true; cleanup(() => {active=false})
  data.value=undefined; error.value=''
  try {
    const next=await bidApi.cell(project,rid,bid)
    if (!active) return
    if (String(next.requirement.id)!==rid || String(next.bidder.id)!==bid) {error.value='来源与所选条款或投标人不一致，已停止展示。';return}
    data.value=next
  } catch(e) { if(active) error.value=e instanceof ApiError ? e.message : '原文读取失败' }
}, {immediate:true})
const verdicts:Record<string,string>={yes:'响应',no:'疑似不响应',missing:'本机未找到',unclear:'无法判断',manual:'人工核对'}
</script>

<template>
  <section class="source-review" aria-label="条款双侧原文">
    <p v-if="error" role="alert">{{ error }} <button type="button" class="link" @click="retry++">重新读取</button></p>
    <p v-else-if="!data" role="status">正在读取条款对应的原件…</p>
    <template v-else>
      <div v-if="data.cell" class="verdict"><span class="si-badge" :class="data.cell.source === 'model' ? 'is-ai' : 'is-brand'">{{ data.cell.source === 'model' ? '模型补查 · 请核实' : '本机计算' }}</span><b>{{ verdicts[data.cell.verdict] }}</b><span v-if="data.cell.cite==='unverified'">引文未经核实</span><p v-if="data.cell.reason">{{ data.cell.reason }}</p></div>
      <BidOriginalSides :tender="data.requirement.sources" :bid="data.places" :bidder="data.bidder.name" :bidder-id="bidderId" @tender="emit('tender')" @files="emit('files',$event)" />
    </template>
  </section>
</template>

<style scoped>
.source-review { min-width:0;margin-block:12px; }
.verdict {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:0 0 12px;color:var(--si-ink-2);font:var(--si-font-label);}
.verdict p {flex-basis:100%;margin:0;font:var(--si-font-body);}
button {border:1px solid var(--si-hair);background:var(--si-surface-1);color:var(--si-blue-ink);cursor:pointer;}
</style>
