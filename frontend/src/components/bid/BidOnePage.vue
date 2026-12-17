<script setup lang="ts">
import { computed } from 'vue'
import { Lock, Printer } from '@lucide/vue'
import type { BidCheck, BidProject } from '@/api/bid'
import { bidderCoverageGap } from './bidCoverage'

const props=defineProps<{modelValue:boolean;project:BidProject;check?:BidCheck;canPrint:boolean}>()
const emit=defineEmits<{'update:modelValue':[shown:boolean]}>()
const c=computed(()=>props.check?.conclusion)
const rows=computed(()=>props.project.bidders.map(b=>{
  const findings=(c.value?.findings??[]).filter(f=>f.kind!=='clue'&&!f.dismissed&&f.review_state!=='dismissed'&&f.bidder_ids.includes(b.id))
  const covered=!bidderCoverageGap(props.project,c.value,b.id)
  const summary=c.value?.bidder_summaries[b.id]
  return {b,severe:findings.filter(f=>f.level==='severe').length,hint:findings.filter(f=>f.level!=='severe').length,
    covered,checked:!!summary && summary.state==='complete',checkCount:summary?.checks.filter(r=>r.state==='clear'||r.state==='has_findings').length??0}
}))
const gapCount=computed(()=>rows.value.filter(r=>!r.covered).length)
const scope=computed(()=>{
  const cross=c.value?.collusion
  if(cross?.coverage==='complete' && ['found','none'].includes(cross.state)) return '跨家仅按本次已比对材料汇报。'
  if(cross?.coverage==='partial') return '跨家比对仅覆盖部分材料，未比对材料不在结论内。'
  return '跨家比对覆盖范围待核实；不据此排除线索。'
})
function print() { if (props.canPrint) window.print() }
</script>
<template>
  <el-dialog :model-value="modelValue" title="一页纸初审速览" class="bid-v40-overview" append-to-body destroy-on-close
    width="min(930px, 94vw)" @update:model-value="emit('update:modelValue',$event)">
    <main class="overview-paper" aria-label="一页纸初审速览内容">
      <header><div><h2>{{ project.title }}</h2><p>开标日 {{ project.opening_date }} · {{ project.bidders.length }} 家投标人</p></div>
        <span v-if="project.policy==='local_only'"><Lock :size="14" />本机核查</span></header>
      <aside role="note"><b>覆盖盲区</b> · {{ gapCount ? gapCount+' 家存在未覆盖材料或覆盖信息不足。' : '未列出具体未读材料，不代替完整性确认。' }} {{ scope }}</aside>
      <div class="quick-table">
        <table><thead><tr><th>投标人</th><th>严重线索</th><th>人工提示</th><th>材料覆盖</th><th>核查状态</th></tr></thead>
          <tbody><tr v-for="r in rows" :key="r.b.id"><th scope="row">{{ r.b.code }} {{ r.b.short||r.b.name }}</th><td>{{ c ? r.severe : '未取得结果' }}</td><td>{{ c ? r.hint : '未取得结果' }}</td>
            <td>{{ r.covered?'见本次检查范围':'含未覆盖页或范围待核实' }}</td>
            <td>{{ r.checked ? (r.covered ? '已读项 ✓' : '已读项 ✓（含未覆盖页）') : (r.checkCount ? '部分检查有记录，仍待核' : '待核原件') }}</td></tr></tbody>
        </table>
      </div>
      <p class="note">仅供标书初审核对，不作否决、串通认定或中标推荐。以招标文件、投标原件与人工复核为准。</p>
    </main>
    <template #footer><el-button @click="emit('update:modelValue',false)">返回</el-button><el-button type="primary" :disabled="!canPrint" @click="print"><Printer :size="14"/>横向 A4 打印</el-button></template>
  </el-dialog>
</template>
<style scoped>
.overview-paper {color:var(--si-ink-1);background:var(--si-surface-1);}
header {display:flex;justify-content:space-between;align-items:center;gap:8px;}
header span{display:inline-flex;align-items:center;gap:4px;color:var(--si-blue-ink);}
h2{font:var(--si-font-h2);margin:0;}p{margin:4px 0;}
aside{background:var(--si-warn-soft);color:var(--si-warn-ink);border:1px solid var(--si-hair);border-radius:var(--si-radius-control);padding:8px 10px;margin:10px 0;}
.quick-table{overflow:auto;}table{width:100%;border-collapse:collapse;}
th,td{text-align:start;padding:7px 9px;border-bottom:1px solid var(--si-hair);}
thead th{background:var(--si-surface-2);}.note{color:var(--si-ink-3);}
</style>
<style>
@media print{
  @page bid-v40-wide {size:A4 landscape;margin:12mm;}
  body:has(.bid-v40-overview) {overflow:visible!important;}
  body:has(.bid-v40-overview) #app {display:none!important;}
  body:has(.bid-v40-overview) .el-overlay:not(:has(.bid-v40-overview)){display:none!important;}
  .el-overlay:has(.bid-v40-overview),.el-overlay-dialog:has(.bid-v40-overview),.bid-v40-overview {position:static!important;overflow:visible!important;max-height:none!important;width:auto!important;margin:0!important;padding:0!important;background:none!important;box-shadow:none!important;}
  .bid-v40-overview .el-dialog__header,.bid-v40-overview .el-dialog__footer {display:none!important;}
  .bid-v40-overview .overview-paper {page:bid-v40-wide;--si-surface-1:Canvas;--si-ink-1:CanvasText;--si-ink-3:CanvasText;--si-warn-ink:CanvasText;--si-warn-soft:Canvas;--si-hair:CanvasText;--si-surface-2:Canvas;}
  .bid-v40-overview thead {display:table-header-group;} .bid-v40-overview tr,.bid-v40-overview aside {break-inside:avoid;}
}
</style>
