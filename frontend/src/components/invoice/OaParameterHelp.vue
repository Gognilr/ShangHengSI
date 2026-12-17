<script setup lang="ts">
defineProps<{ label: string; hint?: string }>()
const descriptions: Record<string, string> = {
  '服务器名称': '给这台 OA 起一个容易区分的名称。多台服务器时，按此名称选择报销流程所属的服务器。',
  'OA 基础地址': '填商衡服务器能访问的 OA 入口地址，包含协议、主机、端口和 /seeyon。去掉后面的页面路径和查询参数。使用 HTTP 需单独确认内网传输。',
  'REST 账号': '由 OA 管理员分配的只读接口账号。请核对报销流程、文档目录和发票附件的读取权限。',
  'REST 密码': '填专用接口账号的密码。已有密码不会回显，保留原密码时留空。请勿填写个人 OA 密码。',
  '绑定人员': '填被授权读取预归档目录和发票附件的 OA 人员登录名。请核对该人员在 OA 内可见的范围，勿填姓名或人员数字 ID。',
  '启用连接': '允许已配置的流程使用这台服务器。还需启用流程、开放后台同步并恢复对应的同步任务。',
  '所属 OA 服务器': '选择报销模板实际所在的 OA 连接。不同服务器可能存在相同的模板编号，保存前请核对。',
  '公司名称': '填写报销归属公司的统一名称。同一家公司的新旧流程使用相同名称，便于合并查看覆盖范围。',
  '流程名称': '选填，建议写明用途和版本，便于区分同一公司的多套报销流程。',
  'OA 模板编号': '在 OA 模板管理中查看报销流程的模板编号，供查询已结束流程使用。支持 1 至 20 位字母、数字或下划线。请和下方的内部模板 ID 分开填写。',
  '启用来源': '允许同步此报销模板。停用后保留已收录的历史，重新启用后请到同步页恢复任务。',
  '预归档目录 ID': '可先点“自动识别配置”。手填时，在 OA 文档中心找到流程发起时就能看到报销单的文件夹，打开文件夹属性，复制底部的 ID。请选文件夹本身，单张表单链接中的 docId 和 affairId 都不能填在这里。',
  'OA 内部模板 ID': '可自动识别，也可手填后点“只读验证”。手填时打开该模板的一张在途单，在浏览器开发者工具的“网络”中筛选 baseInfo，查看响应的 data.businessData.summary.templateId，与同层 template.id 核对。只复制数字及可能的负号，勿复制整段响应。每张单据的 summary.id 由系统自动取得。',
  '已支付标记': '填写 OA 支付情况字段中明确表示已登记支付的值，多项用顿号隔开。OA 登记只作为查重依据。',
  '未确认支付标记': '填写 OA 中待支付、未支付等实际显示值，用顿号隔开，不能与已支付标记重复。在途单尚未填支付情况时按未确认处理。',
  '待验流程': '选择已获授权的报销模板。常规诊断检查已结束样本，不能证明预归档目录已经可读。',
  '样本起始日': '选取一段包含已结束报销流程的日期范围，供诊断查找样本。不会修改历史同步起始日。',
  '样本结束日': '填写查询样本的截止日期，不能早于样本起始日。',
  'OA 数字流程 ID': '仅在手动指定诊断样本时使用，对应单据的 summary.id。日常在途监控会自动取得，无需逐单填写。',
  '申报编号': '填报销单编号控件的显示名，留空使用默认值。请勿填某张单据的编号。',
  '申报日期': '填记录报销发起日期的控件显示名，用于核对收票和申报时间。',
  '支付情况': '填财务登记支付状态的控件显示名，具体取值在支付标记中配置。',
  '支付时间': '填登记支付日期或时间的控件显示名，供复查支付先后顺序。',
  '电子发票附件': '填电子发票上传控件的唯一显示名，系统按该控件关联附件。请勿填附件文件名。',
}
</script>

<template>
  <span>{{ label }}</span>
  <el-popover trigger="click" placement="top-start" :width="320" :title="label" :content="hint || descriptions[label]">
    <template #reference>
      <button type="button" class="help" :aria-label="label + (hint ? '说明' : '填写说明')" @click.stop.prevent>?</button>
    </template>
  </el-popover>
</template>

<style scoped>
.help {
  margin-inline-start: 4px;
  align-self: center;
  width: 22px;
  height: 22px;
  flex: none;
  border-radius: 50%;
  border: 1px solid var(--si-hair-strong);
  background: var(--si-surface-2);
  color: var(--si-ink-2);
  font-size: calc(14px * var(--si-fs));
  cursor: pointer;
}
.help:hover, .help:focus-visible { outline: 2px solid var(--si-ink-2); }
</style>
