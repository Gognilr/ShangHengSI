<script setup lang="ts">
import { ref } from 'vue'
import { announcements } from '@/api/announcements'
import { ApiError } from '@/api/http'
import SettingSection from '@/components/SettingSection.vue'
import SiNotice from '@/components/ui/SiNotice.vue'

const open = ref(false)
const title = ref('')
const content = ref('')
const busy = ref(false)
const error = ref('')
const receipt = ref('')
let attempted: { id: string; title: string; message: string } | undefined

async function send() {
  if (!title.value.trim() || !content.value.trim() || busy.value) return
  busy.value = true
  error.value = ''; receipt.value = ''
  try {
    const draft = { title: title.value.trim(), message: content.value.trim() }
    if (!attempted || attempted.title !== draft.title || attempted.message !== draft.message) {
      attempted = { id: crypto.randomUUID(), ...draft }
    }
    const published = await announcements.send(attempted.id, attempted.title, attempted.message)
    attempted = undefined
    receipt.value = `已向全体账号发布「${published.title}」`
    open.value = false
    title.value = ''; content.value = ''
  } catch (e) { error.value = e instanceof ApiError ? e.message : '未收到发布回执，请核对后重试。' }
  finally { busy.value = false }
}
</script>

<template>
  <SettingSection title="管理员通知" description="向全体账号发送通知。在线用户收到弹窗，离线用户下次登录查看。" stacked>
    <template #actions><el-button @click="open = true">发送通知</el-button></template>
    <SiNotice v-if="receipt" type="success" :title="receipt" :closable="false" />
  </SettingSection>
  <el-dialog v-model="open" title="发送全体通知" width="min(500px, calc(100vw - 32px))" align-center append-to-body
             :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy">
    <label class="field">标题<el-input v-model="title" maxlength="80" :disabled="busy" /></label>
    <label class="field">正文<el-input v-model="content" type="textarea" :rows="5" maxlength="2000" :disabled="busy" /></label>
    <SiNotice v-if="error" type="warning" :title="error" :closable="false" />
    <template #footer>
      <el-button :disabled="busy" @click="open = false">取消</el-button>
      <el-button type="primary" :loading="busy" :disabled="!title.trim() || !content.trim()" @click="send">发送给全体账号</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.field { display: grid; gap: 4px; margin-bottom: 14px; }
</style>
