<script setup lang="ts">
import SiBadge from '@/components/ui/SiBadge.vue'
import SiNotice from '@/components/ui/SiNotice.vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'
import { authApi, type RecoveryCodeStatus } from '@/api/auth'
import { ApiError } from '@/api/http'
import { useAuthStore } from '@/stores/auth'
import { formatDateTimeMinute } from '@/utils/time'

/**
 * 主动修改密码与本人离线应急恢复码管理对话框（SPEC 6.6、PRD-A02）。
 * 首次登录后的强制改密在登录卡第二步（澄明二版 6.3），不走这里。
 */
const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()

const auth = useAuthStore()
const activeTab = ref<'password' | 'recovery'>('password')
const formRef = ref<FormInstance>()
const submitting = ref(false)
const errorText = ref('')
const form = reactive({ oldPassword: '', newPassword: '', confirm: '' })

// 本人离线应急恢复码（仅存内存，关闭即清空，绝不写入 localStorage）
const recoveryStatus = ref<RecoveryCodeStatus | null>(null)
const recoveryLoading = ref(false)
const recoveryPassword = ref('')
const recoveryGenerating = ref(false)
const recoveryError = ref('')
const generatedCodes = ref<string[]>([])

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

// 新密码至少 8 位，须同时包含字母和数字；上限 128 位（open_questions Q-27）
function validateNew(_rule: unknown, value: string, callback: (e?: Error) => void) {
  if (value.length < 8) return callback(new Error('新密码至少 8 位'))
  if (value.length > 128) return callback(new Error('新密码不能超过 128 位'))
  if (!/[A-Za-z]/.test(value) || !/\d/.test(value)) {
    return callback(new Error('新密码须同时包含字母和数字'))
  }
  callback()
}

function validateConfirm(_rule: unknown, value: string, callback: (e?: Error) => void) {
  callback(value === form.newPassword ? undefined : new Error('两次输入的新密码不一致'))
}

const rules = computed<FormRules>(() => ({
  oldPassword: [{ required: true, message: '请输入原密码', trigger: 'blur' }],
  newPassword: [{ required: true, validator: validateNew, trigger: 'blur' }],
  confirm: [{ required: true, validator: validateConfirm, trigger: 'blur' }],
}))

function onFieldInput(field: 'oldPassword' | 'newPassword' | 'confirm') {
  errorText.value = ''
  formRef.value?.clearValidate(field)
}

async function loadRecoveryStatus() {
  recoveryLoading.value = true
  recoveryError.value = ''
  try {
    recoveryStatus.value = await authApi.recoveryCodeStatus()
  } catch (e) {
    recoveryError.value = e instanceof ApiError ? e.message : '读取恢复码状态失败'
  } finally {
    recoveryLoading.value = false
  }
}

// 每次打开清空上次输入与一次性明文恢复码
watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      activeTab.value = 'password'
      form.oldPassword = ''
      form.newPassword = ''
      form.confirm = ''
      errorText.value = ''
      recoveryPassword.value = ''
      recoveryError.value = ''
      generatedCodes.value = []
      formRef.value?.clearValidate()
      void loadRecoveryStatus()
    } else {
      recoveryPassword.value = ''
      generatedCodes.value = []
    }
  },
)

async function submit() {
  errorText.value = ''
  if (!formRef.value || !(await formRef.value.validate().catch(() => false))) return
  submitting.value = true
  try {
    await auth.changePassword(form.oldPassword, form.newPassword)
    ElMessage.success('密码已修改，其他设备上的登录已全部退出')
    visible.value = false
  } catch (e) {
    errorText.value = e instanceof ApiError ? e.message : '修改失败，请稍后重试'
  } finally {
    submitting.value = false
  }
}

async function generateCodes() {
  recoveryError.value = ''
  if (!recoveryPassword.value) {
    recoveryError.value = '请输入当前密码以确认本人身份'
    return
  }
  recoveryGenerating.value = true
  try {
    const res = await authApi.regenerateRecoveryCodes(recoveryPassword.value)
    generatedCodes.value = res.codes
    recoveryPassword.value = ''
    recoveryStatus.value = { configured: true, remaining: res.codes.length, created_at: res.created_at }
    ElMessage.success('已生成 6 组一次性离线恢复码，请妥善离线保管')
  } catch (e) {
    recoveryError.value = e instanceof ApiError ? e.message : '生成失败，请稍后重试'
  } finally {
    recoveryGenerating.value = false
  }
}

async function copyCodes() {
  if (!generatedCodes.value.length) return
  try {
    await navigator.clipboard.writeText(generatedCodes.value.join('\n'))
    ElMessage.success('恢复码已复制到剪贴板，请离线保存')
  } catch {
    ElMessage.warning('未能自动复制，请手动记录上方恢复码')
  }
}
</script>

<template>
  <el-dialog
    v-model="visible"
    title="账号安全"
    width="min(520px, 96vw)"
    :close-on-click-modal="false"
    destroy-on-close
  >
    <el-tabs v-model="activeTab" class="security-tabs">
      <el-tab-pane label="修改密码" name="password">
        <el-form ref="formRef" :model="form" :rules="rules" label-width="96px" @submit.prevent="submit">
          <el-form-item label="原密码" prop="oldPassword">
            <el-input v-model="form.oldPassword" type="password" show-password autocomplete="current-password" @input="onFieldInput('oldPassword')" />
          </el-form-item>
          <el-form-item label="新密码" prop="newPassword">
            <el-input
              v-model="form.newPassword"
              type="password"
              show-password
              autocomplete="new-password"
              placeholder="至少 8 位，含字母和数字"
              @input="onFieldInput('newPassword')"
            />
          </el-form-item>
          <el-form-item label="确认新密码" prop="confirm">
            <el-input v-model="form.confirm" type="password" show-password autocomplete="new-password" @input="onFieldInput('confirm')" />
          </el-form-item>
          <SiNotice v-if="errorText" type="error" :closable="false" :title="errorText" />
        </el-form>
      </el-tab-pane>

      <el-tab-pane label="应急恢复码" name="recovery">
        <div class="recovery-panel">
          <p class="recovery-desc">
            用于忘记密码时的本人独立核验。管理员无法代设密码或查看恢复码；若未设置恢复码，管理员只能冻结账号并转线下核验。
          </p>
          <div v-if="recoveryStatus && !recoveryLoading" class="recovery-state">
            <SiBadge :tone="recoveryStatus.configured ? 'ok' : 'warn'" dot>
              {{ recoveryStatus.configured ? `已配置 · 剩余 ${recoveryStatus.remaining} 组` : '尚未配置' }}
            </SiBadge>
            <span v-if="recoveryStatus.created_at" class="recovery-time">
              最近签发：{{ formatDateTimeMinute(recoveryStatus.created_at) }}
            </span>
          </div>

          <el-form label-position="top" class="recovery-form" @submit.prevent="generateCodes">
            <el-form-item label="验证当前密码">
              <el-input
                v-model="recoveryPassword"
                type="password"
                show-password
                autocomplete="current-password"
                placeholder="输入当前登录密码后生成新恢复码"
                @input="recoveryError = ''"
              />
            </el-form-item>
            <div class="recovery-actions">
              <el-button type="primary" :loading="recoveryGenerating" @click="generateCodes">
                {{ recoveryStatus?.configured ? '重新生成 6 组恢复码（作废旧码）' : '生成 6 组离线恢复码' }}
              </el-button>
            </div>
          </el-form>

          <SiNotice v-if="recoveryError" type="error" :closable="false" :title="recoveryError" />

          <div v-if="generatedCodes.length" class="codes-box">
            <div class="codes-head">
              <strong>请立即离线保存，关闭后将不再显示明文</strong>
              <el-button size="small" @click="copyCodes">复制全部</el-button>
            </div>
            <ul class="codes-grid">
              <li v-for="code in generatedCodes" :key="code">{{ code }}</li>
            </ul>
          </div>
        </div>
      </el-tab-pane>
    </el-tabs>

    <template #footer>
      <el-button @click="visible = false">{{ activeTab === 'password' ? '取消' : '关闭' }}</el-button>
      <el-button v-if="activeTab === 'password'" type="primary" :loading="submitting" @click="submit">确定</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.security-tabs :deep(.el-tabs__header) { margin-bottom: 16px; }
.recovery-panel { display: grid; gap: 12px; }
.recovery-desc { margin: 0; color: var(--si-ink-2); font: var(--si-font-body); }
.recovery-state { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.recovery-time { color: var(--si-ink-3); font: var(--si-font-meta); font-variant-numeric: tabular-nums; }
.recovery-form :deep(.el-form-item) { margin-bottom: 12px; }
.recovery-actions { display: flex; justify-content: flex-start; }
.codes-box { padding: 12px 14px; border-radius: var(--si-radius-control); background: var(--si-zone-l); border: 1px solid var(--si-brand-line); display: grid; gap: 10px; }
.codes-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; color: var(--si-ink-1); font: var(--si-font-meta); }
.codes-grid { margin: 0; padding: 0; list-style: none; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
.codes-grid li { padding: 6px 10px; border-radius: var(--si-radius-sm); background: var(--si-surface-1); border: 1px solid var(--si-hair); text-align: center; color: var(--si-ink-1); font-family: var(--si-font-mono, ui-monospace, monospace); font-size: calc(14px * var(--si-fs)); font-weight: 600; letter-spacing: 0.04em; }
</style>
