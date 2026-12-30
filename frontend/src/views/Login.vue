<script setup lang="ts">
import type { FormInstance, FormRules, InputInstance } from 'element-plus'
import { ArrowRight, BookOpen, Check, EyeOff, HardDrive, KeyRound, Lock, MonitorDown, ReceiptText, Server, ShieldCheck, Sparkle, Undo2, User, Wrench } from '@lucide/vue'
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { authApi } from '@/api/auth'
import { getDesktopDownloadUrl } from '@/api/desktopDownload'
import { ApiError } from '@/api/http'
import SiLogo from '@/components/brand/SiLogo.vue'
import { platform } from '@/platform'
import { useAuthStore } from '@/stores/auth'
import { loginTarget } from '@/utils/permissions'
import { useFx } from '@/utils/motion'
import { toast } from '@/utils/toast'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const fx = useFx()
const usernameRef = ref<InputInstance>()
const passwordRef = ref<InputInstance>()
const newRef = ref<InputInstance>()
const formRef = ref<FormInstance>()
const form = reactive({ username: '', password: '' })
const remember = ref(false)
const keepLogin = ref(true)
const canToggleKeepLogin = ref(false)
const submitting = ref(false)

// 仅 3.9.1 及以上桌面客户端支持取消「保持登录」，旧版 3.9.0 沿用始终保持登录的原行为。
function supportsKeepLoginToggle(version?: string | null): boolean {
  if (!version) return false
  const parts = version.trim().split('.').map(part => Number.parseInt(part, 10))
  if (parts.length < 3 || parts.some(n => Number.isNaN(n))) return false
  const [major, minor, patch] = parts
  return major > 3 || (major === 3 && (minor > 9 || (minor === 9 && patch >= 1)))
}
const errorText = ref('')
const desktopDownloadUrl = ref<string | null>(null)
const companyLogoReady = ref(false)
const companyLogoUrl = '/branding/company-logo.png'
const USERNAME_KEY = 'si.login.username'

try {
  const username = localStorage.getItem(USERNAME_KEY)
  if (username) {
    form.username = username
    remember.value = true
  }
} catch {
  // 本地存储不可用时按未记住处理，不影响登录。
}
// 记住密码（V321Q-50）：密码只交给浏览器自带的密码管理器保存，本系统不把密码写进本地存储。
// 需要 Edge / Chrome，且页面证书受信任（导入根证书后）；不满足时只记住用户名。
type PasswordCredentialCtor = new (data: { id: string; password: string }) => Credential
const PasswordCred = (window as unknown as { PasswordCredential?: PasswordCredentialCtor }).PasswordCredential
// 根证书下载页由 Caddy 在 http 的 /cert/ 提供（SPEC 20.4）
const certUrl = `http://${location.hostname}/cert/`

/**
 * 首次改密并进登录卡（澄明二版 6.3，V36Q-11）：首次登录须改密时，登录成功的同一张卡切到第二步，
 * 不进入主框架。已登录但须改密的会话（例如在第二步刷新）由路由守卫送回这里。
 */
const step = computed<1 | 2>(() => auth.isLoggedIn && auth.mustChangePassword ? 2 : 1)
const loginMode = ref<'password' | 'recovery'>('password')

/* ---- 本人受控账号恢复（PRD-A02 / P1-12） ---- */
const recRef = ref<FormInstance>()
const recForm = reactive({ username: '', code: '', next: '', again: '' })
const recErr = ref('')
const recovering = ref(false)
function openRecoveryMode() {
  recForm.username = form.username.trim()
  recForm.code = ''
  recForm.next = ''
  recForm.again = ''
  recErr.value = ''
  errorText.value = ''
  loginMode.value = 'recovery'
}
function backToPasswordLogin() {
  recForm.code = ''
  recForm.next = ''
  recForm.again = ''
  recErr.value = ''
  loginMode.value = 'password'
}
function checkRecAgain(_r: unknown, v: string, cb: (e?: Error) => void) {
  cb(v === recForm.next ? undefined : new Error('两次输入的密码不一致'))
}
const recRules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  code: [{ required: true, message: '请输入本人离线应急恢复码', trigger: 'blur' }],
  next: [{ required: true, message: '请输入新密码', trigger: 'blur' }, { validator: checkNext, trigger: 'blur' }],
  again: [{ required: true, message: '请再次输入新密码', trigger: 'blur' }, { validator: checkRecAgain, trigger: 'blur' }],
}
function onRecInput(field: 'username' | 'code' | 'next' | 'again', value: string) {
  recErr.value = ''
  if (value) recRef.value?.clearValidate(field)
}
async function submitRecovery() {
  recErr.value = ''
  if (!recRef.value || !(await recRef.value.validate().catch(() => false))) return
  recovering.value = true
  try {
    await authApi.recoverLogin(recForm.username.trim(), recForm.code.trim(), recForm.next)
    await auth.refresh(false)
    recForm.code = ''
    recForm.next = ''
    recForm.again = ''
    toast('密码已重设，旧设备上的登录已全部退出')
    await router.replace(safeRedirect())
  } catch (e) {
    recErr.value = e instanceof ApiError ? e.message : '账号恢复失败，请核对恢复码与审批状态后重试'
  } finally {
    recovering.value = false
  }
}

onMounted(async () => {
  if (platform.isDesktop) {
    void platform.app.getAppInfo().then(info => {
      canToggleKeepLogin.value = supportsKeepLoginToggle(info?.version)
    }).catch(() => {
      canToggleKeepLogin.value = false
    })
  } else {
    void getDesktopDownloadUrl().then(url => { desktopDownloadUrl.value = url }).catch(() => {
      // 下载元数据不可用时不展示失效链接，登录可继续使用。
    })
  }
  if (step.value === 2) { void nextTick(() => newRef.value?.focus()); return }
  if (remember.value) passwordRef.value?.focus()
  else usernameRef.value?.focus()
  if (platform.isDesktop || !remember.value || !PasswordCred) return
  try {
    const saved = await navigator.credentials.get({ password: true, mediation: 'optional' } as CredentialRequestOptions) as (Credential & { password?: string }) | null
    if (saved?.password && !form.password) { form.username = saved.id; form.password = saved.password }
  } catch {
    // 浏览器不提供已保存的密码时照常手动输入。
  }
})

const rules: FormRules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
}

function onFieldInput(field: 'username' | 'password', value: string) {
  errorText.value = ''
  if (value) formRef.value?.clearValidate(field)
}

function safeRedirect(): string {
  return loginTarget(router, route.query.redirect, auth.can)
}

async function submit() {
  errorText.value = ''
  if (!formRef.value || !(await formRef.value.validate().catch(() => false))) return
  submitting.value = true
  try {
    const username = form.username.trim()
    await auth.login(username, form.password, canToggleKeepLogin.value ? keepLogin.value : true)
    // 须改密时不把初始密码交给浏览器保存：第二步保存的才是要记住的密码
    if (!platform.isDesktop && remember.value && PasswordCred && !auth.mustChangePassword) {
      try { await navigator.credentials.store(new PasswordCred({ id: username, password: form.password })) } catch { /* 浏览器拒绝保存时只记住用户名 */ }
    }
    // 仅在登录成功后保存或删除用户名，失败时不改变已记住的值。
    try {
      if (remember.value) localStorage.setItem(USERNAME_KEY, username)
      else localStorage.removeItem(USERNAME_KEY)
    } catch {
      // 存储失败不影响会话，也不保存密码或其他认证数据。
    }
    if (!auth.mustChangePassword) await router.replace(safeRedirect())
  } catch (e) {
    errorText.value = e instanceof ApiError ? e.message : '登录失败，请稍后重试'
  } finally {
    form.password = ''
    submitting.value = false
  }
}

/* ---- 第二步：设置新密码 ---- */
const pwdRef = ref<FormInstance>()
const pwd = reactive({ next: '', again: '' })
const pwdErr = reactive({ next: '', again: '' })
const saving = ref(false)
// 规则以后端为准（SPEC 6.6）：至少 8 位，同时含英文字母和数字，不超过 128 位；这里先查一遍，免得白跑一趟
function checkNext(_r: unknown, v: string, cb: (e?: Error) => void) {
  if (v.length < 8) return cb(new Error('至少 8 位'))
  if (v.length > 128) return cb(new Error('不能超过 128 位'))
  if (!/[A-Za-z]/.test(v) || !/\d/.test(v)) return cb(new Error('须同时包含字母和数字'))
  cb()
}
function checkAgain(_r: unknown, v: string, cb: (e?: Error) => void) { cb(v === pwd.next ? undefined : new Error('两次输入的密码不一致')) }
const pwdRules: FormRules = {
  next: [{ required: true, message: '请输入新密码', trigger: 'blur' }, { validator: checkNext, trigger: 'blur' }],
  again: [{ required: true, message: '请再次输入新密码', trigger: 'blur' }, { validator: checkAgain, trigger: 'blur' }],
}
function onPwdInput(field: 'next' | 'again', value: string) {
  pwdErr[field] = ''
  if (value) pwdRef.value?.clearValidate(field)
}
watch(step, s => {
  pwd.next = ''; pwd.again = ''; pwdErr.next = ''; pwdErr.again = ''
  if (s === 2) void nextTick(() => newRef.value?.focus())
  else void nextTick(() => (form.username ? passwordRef : usernameRef).value?.focus())
})
async function savePassword() {
  pwdErr.next = ''; pwdErr.again = ''
  if (!pwdRef.value || !(await pwdRef.value.validate().catch(() => false))) return
  saving.value = true
  const username = auth.user?.username ?? ''
  try {
    await auth.changePassword('', pwd.next)
    // 浏览器密码管理器：表单里的隐藏用户名 + new-password 两个框已能让它提示更新；支持凭据接口的再明确交一次
    if (!platform.isDesktop && PasswordCred && username) {
      try { await navigator.credentials.store(new PasswordCred({ id: username, password: pwd.next })) } catch { /* 浏览器不保存时照常进入 */ }
    }
    pwd.next = ''; pwd.again = ''
    toast('密码已更新，其他设备上的登录已退出')
    await router.replace(safeRedirect())
  } catch (e) {
    // 后端的错误落在对应字段下方：新旧相同、强度不够写在新密码下，其余（网络等）也写在新密码下
    pwdErr.next = e instanceof ApiError ? e.message : '保存失败，请稍后重试'
  } finally {
    saving.value = false
  }
}
async function quit() {
  await auth.logout()
}

function openServerSettings() {
  void platform.app.openServerSettings().catch(() => {
    toast('无法打开服务器设置窗口')
  })
}

/* ---- 品牌区开场往返线：纸 → 遮住 → 星点 → 还原，约 2.6 秒走完定格 ---- */
const STOPS = [
  { x: 70, zone: 'l', icon: HardDrive, title: '原件不出内网', sub: '公司服务器读取' },
  { x: 210, zone: 'l', icon: EyeOff, title: '名称发出前遮住', sub: '换成代号再发送' },
  { x: 350, zone: 'm', icon: Sparkle, title: '模型只见代号', sub: '经网关复检后发出' },
  { x: 490, zone: 'l', icon: Undo2, title: '回公司服务器还原', sub: '换回真实名称' },
] as const
const tripAria = STOPS.map((s, i) => `第 ${i + 1} 站 ${s.title}`).join('，')
</script>

<template>
  <div class="login-page">
    <div class="login-shell">
      <section class="brand-area" aria-label="商衡SI">
        <div class="si-glow" aria-hidden="true"><i /><i /><i /></div>
        <div class="brand-copy">
          <div class="brand-lockup">
            <SiLogo size="hero" intro class="brand-mark" />
            <span v-show="companyLogoReady" class="company-logo">
              <img :src="companyLogoUrl" alt="公司标志" @load="companyLogoReady = true" @error="companyLogoReady = false">
            </span>
          </div>
          <h2>商务文件的安全初审助手</h2>
          <p class="brand-description">原件不出公司内网。公司服务器遮住真实名称，外部 AI 只接收脱敏内容，结果回到公司服务器还原。</p>
          <!-- 衡线标志的横线伸出纸边，延长成这条往返线：标志开场后 0.6 秒开始走 -->
          <div class="lb-trip" role="img" :aria-label="`一次往返：${tripAria}`">
            <svg viewBox="0 0 560 64" aria-hidden="true">
              <defs>
                <linearGradient id="lt-grad" x1="70" x2="490" gradientUnits="userSpaceOnUse">
                  <stop offset="0" class="g-l" /><stop offset=".5" class="g-l" /><stop offset=".55" class="g-m" />
                  <stop offset=".78" class="g-m" /><stop offset=".9" class="g-l" />
                </linearGradient>
              </defs>
              <path class="lt-base" d="M10 32H550" />
              <path class="lt-run" d="M70 32H490" stroke="url(#lt-grad)" />
              <g v-for="(s, i) in STOPS" :key="i" class="lt-stop" :class="`z-${s.zone}`" :style="{ '--i': i }">
                <circle :cx="s.x" cy="32" r="13" class="lt-n" />
                <component :is="s.icon" :x="s.x - 7" y="25" :size="14" :stroke-width="2.25" class="lt-ic" />
              </g>
            </svg>
            <div class="lt-labels">
              <div v-for="(s, i) in STOPS" :key="i" :style="{ '--i': i }"><b>{{ s.title }}</b><span>{{ s.sub }}</span></div>
            </div>
          </div>
        </div>
        <footer><span>商衡SI<template v-if="auth.version && auth.version !== 'dev'"> · 服务器 V{{ auth.version }}</template></span><span>仅限公司内网使用</span></footer>
      </section>
      <div class="login-pane">
        <div class="brand-lockup pane-brand">
          <SiLogo size="greet" />
          <span v-show="companyLogoReady" class="company-logo">
            <img :src="companyLogoUrl" alt="公司标志" @load="companyLogoReady = true" @error="companyLogoReady = false">
          </span>
        </div>
        <section class="login-form si-card" :aria-labelledby="step === 1 ? (loginMode === 'recovery' ? 'recovery-title' : 'login-title') : 'pwd-title'">
          <Transition :name="fx === 'full' ? 'card-slide' : fx === 'lite' ? 'card-fade' : ''" mode="out-in">
            <div v-if="step === 1 && loginMode === 'password'" key="s1" class="step">
              <h1 id="login-title">登录</h1>
              <p class="subtitle">请使用内部分发的账号登录</p>
              <p v-if="auth.sessionNotice" class="session-notice" role="status">{{ auth.sessionNotice }}</p>
              <el-form ref="formRef" :model="form" :rules="rules" label-position="top" @submit.prevent="submit">
                <el-form-item label="用户名" prop="username">
                  <el-input ref="usernameRef" v-model="form.username" aria-label="用户名" autocomplete="username" @input="onFieldInput('username', $event)"><template #prefix><User :size="16" :stroke-width="1.75" /></template></el-input>
                </el-form-item>
                <el-form-item label="密码" prop="password" :error="errorText">
                  <el-input ref="passwordRef" v-model="form.password" aria-label="密码" type="password" show-password autocomplete="current-password" @input="onFieldInput('password', $event)"><template #prefix><Lock :size="16" :stroke-width="1.75" /></template></el-input>
                </el-form-item>
                <div v-if="platform.isDesktop && canToggleKeepLogin" class="remember-row">
                  <el-checkbox v-model="keepLogin">保持登录</el-checkbox>
                  <span class="hint">下次打开客户端时自动登录</span>
                </div>
                <div v-else-if="!platform.isDesktop" class="remember-row"><el-checkbox v-model="remember">记住账号</el-checkbox><span class="hint">密码由浏览器保存</span></div>
                <el-button type="primary" native-type="submit" :loading="submitting" class="submit">登录</el-button>
              </el-form>
              <p class="recovery-entry">
                忘记密码？<el-button link type="primary" @click="openRecoveryMode">使用本人恢复码找回</el-button>
              </p>
              <div class="toolbox-wrap">
                <a href="/toolbox/" class="toolbox-entry">
                  <span class="toolbox-left">
                    <Wrench :size="16" :stroke-width="1.85" />
                    <span>实用工具箱</span>
                  </span>
                  <span class="toolbox-right">
                    <span class="toolbox-tag">免登录</span>
                    <ArrowRight :size="15" :stroke-width="1.85" />
                  </span>
                </a>
              </div>
              <nav class="login-downloads" aria-label="下载">
                <a v-if="desktopDownloadUrl" :href="desktopDownloadUrl" download><MonitorDown :size="14" :stroke-width="1.75" /><span>下载桌面客户端</span></a>
                <a v-if="!platform.isDesktop" href="/downloads/windows/ShanghengInvoice-x64-ocr-setup.exe" download><ReceiptText :size="14" :stroke-width="1.75" /><span>下载发票管家</span></a>
                <a href="/manual.pdf" download="系统使用说明书.pdf"><BookOpen :size="14" :stroke-width="1.75" /><span>下载使用说明</span></a>
                <a v-if="!platform.isDesktop" :href="certUrl" target="_blank" rel="noopener" class="cert-link"><ShieldCheck :size="14" :stroke-width="1.75" /><span>下载根证书</span></a>
              </nav>
            </div>
            <div v-else-if="step === 1 && loginMode === 'recovery'" key="s-rec" class="step">
              <h1 id="recovery-title">账号恢复</h1>
              <p class="subtitle">须先由管理员发起并经另一名管理员审批通过后，在 15 分钟内凭本人离线恢复码重设密码</p>
              <el-form ref="recRef" :model="recForm" :rules="recRules" label-position="top" @submit.prevent="submitRecovery">
                <el-form-item label="用户名" prop="username">
                  <el-input v-model="recForm.username" aria-label="用户名" autocomplete="username" @input="onRecInput('username', $event)"><template #prefix><User :size="16" :stroke-width="1.75" /></template></el-input>
                </el-form-item>
                <el-form-item label="本人离线恢复码" prop="code" :error="recErr">
                  <el-input v-model="recForm.code" aria-label="本人离线恢复码" autocomplete="off" placeholder="例如 ABCD-EFGH-JKLM" @input="onRecInput('code', $event)"><template #prefix><KeyRound :size="16" :stroke-width="1.75" /></template></el-input>
                </el-form-item>
                <el-form-item label="新密码" prop="next">
                  <el-input v-model="recForm.next" aria-label="新密码" type="password" show-password autocomplete="new-password" maxlength="128" placeholder="至少 8 位，含字母和数字" @input="onRecInput('next', $event)"><template #prefix><Lock :size="16" :stroke-width="1.75" /></template></el-input>
                </el-form-item>
                <el-form-item label="再次输入新密码" prop="again">
                  <el-input v-model="recForm.again" aria-label="再次输入新密码" type="password" show-password autocomplete="new-password" maxlength="128" @input="onRecInput('again', $event)"><template #prefix><Lock :size="16" :stroke-width="1.75" /></template></el-input>
                </el-form-item>
                <el-button type="primary" native-type="submit" :loading="recovering" class="submit">验证并重设密码</el-button>
              </el-form>
              <p class="quit"><el-button link type="primary" :disabled="recovering" @click="backToPasswordLogin">返回密码登录</el-button></p>
            </div>
            <div v-else key="s2" class="step">
              <ol class="steps" aria-label="步骤">
                <li class="done"><span class="sd"><Check :size="11" :stroke-width="3" /></span>登录</li>
                <li class="now" aria-current="step"><span class="sd">2</span>设置新密码</li>
              </ol>
              <h1 id="pwd-title">设置新密码</h1>
              <p class="subtitle">这是初始密码，请换成只有你知道的密码</p>
              <el-form ref="pwdRef" :model="pwd" :rules="pwdRules" label-position="top" @submit.prevent="savePassword">
                <!-- 隐藏的用户名：让浏览器的密码管理器知道这是哪个账号的新密码 -->
                <input class="sr-only" type="text" name="username" autocomplete="username" :value="auth.user?.username ?? ''" readonly tabindex="-1" aria-hidden="true">
                <el-form-item label="新密码" prop="next" :error="pwdErr.next">
                  <el-input ref="newRef" v-model="pwd.next" name="new-password" aria-label="新密码" type="password" show-password autocomplete="new-password" maxlength="128" @input="onPwdInput('next', $event)"><template #prefix><Lock :size="16" :stroke-width="1.75" /></template></el-input>
                  <p class="rule">至少 8 位，同时包含字母和数字，不能与初始密码相同</p>
                </el-form-item>
                <el-form-item label="再次输入" prop="again" :error="pwdErr.again">
                  <el-input v-model="pwd.again" name="confirm-password" aria-label="再次输入新密码" type="password" show-password autocomplete="new-password" maxlength="128" @input="onPwdInput('again', $event)"><template #prefix><Lock :size="16" :stroke-width="1.75" /></template></el-input>
                </el-form-item>
                <el-button type="primary" native-type="submit" :loading="saving" class="submit">保存并进入</el-button>
              </el-form>
              <p class="quit">不是你的账号？<el-button link type="primary" :disabled="saving" @click="quit">退出登录</el-button></p>
            </div>
          </Transition>
        </section>
        <button v-if="platform.isDesktop" type="button" class="server-corner" @click="openServerSettings">
          <Server :size="14" :stroke-width="1.75" />
          <span>服务器设置 / 切换服务器</span>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
:global(body:has(.login-page)) { min-width: 0; }
.login-page { min-height: 100vh; min-height: 100svh; background: var(--si-bg-canvas); }
.login-shell { display: grid; grid-template-columns: 55fr 45fr; min-height: inherit; }
/* 品牌区：深色底，氛围光只在这里（澄明 8.1） */
.brand-area { min-width: 0; box-sizing: border-box; position: relative; display: flex; flex-direction: column; justify-content: center; padding: 64px clamp(40px, 6vw, 120px) 96px; overflow: hidden; background: var(--si-island-bg); color: var(--si-island-ink); }
.brand-copy, footer { position: relative; }
.brand-lockup { display: flex; align-items: center; gap: 24px; max-width: 100%; }
/* 以现场 PNG 的可见标志对齐，裁去透明画布的占位，不修改原图。 */
.company-logo { position: relative; flex: none; height: 84px; aspect-ratio: 1727 / 658; overflow: hidden; }
.company-logo img { position: absolute; left: -11.06%; top: -57.75%; width: 125.71%; height: auto; }
/* 标志 96 加字标“商衡SI”：深色品牌区里字标用浅色，SI 用衡青；字号放大一档略加重，图形与星点不动 */
.brand-copy .brand-mark { flex-direction: row; align-items: center; gap: 20px; margin-bottom: 4px; }
.brand-mark :deep(.wordmark) { color: var(--si-island-ink); font-size: 40px; font-weight: 700; }
.brand-mark :deep(.wordmark em) { color: var(--si-brand-2); }
h2 { font: var(--si-font-display); margin: 32px 0 16px; color: var(--si-island-ink); }
.brand-description { margin: 0; max-width: 560px; font: var(--si-font-reading); font-size: calc(16px * var(--si-fs)); color: color-mix(in srgb, var(--si-island-ink) 70%, transparent); }
footer { position: absolute; bottom: 28px; left: clamp(40px, 6vw, 120px); right: 32px; display: flex; gap: 16px; font: var(--si-font-caption); color: color-mix(in srgb, var(--si-island-ink) 45%, transparent); }

/* 开场往返线：前半青，过“遮住”后变紫，到“还原”前变回青；四个站点落在四列说明的中心 */
.lb-trip { width: 560px; max-width: 100%; margin-top: 48px; }
.lb-trip svg { display: block; width: 100%; height: auto; overflow: visible; }
.g-l { stop-color: var(--si-brand-2); }
.g-m { stop-color: var(--si-ai-2); }
.lt-base { stroke: color-mix(in srgb, var(--si-island-ink) 14%, transparent); stroke-width: 2; }
.lt-run { fill: none; stroke-width: 3; stroke-linecap: round; stroke-dasharray: 420; }
.lt-stop { --zc: var(--si-brand-2); }
.lt-stop.z-m { --zc: var(--si-ai-2); }
.lt-n { fill: var(--si-island-bg); stroke: var(--zc); stroke-width: 2; }
.lt-ic { color: var(--zc); }
.lt-labels { display: grid; grid-template-columns: repeat(4, 1fr); margin-top: 8px; text-align: center; }
.lt-labels b { display: block; font: var(--si-font-label); font-weight: 600; color: var(--si-island-ink); }
.lt-labels span { display: block; margin-top: 2px; font: var(--si-font-meta); color: color-mix(in srgb, var(--si-island-ink) 58%, transparent); }
html[data-fx="full"] .lt-run { animation: lt-draw 2000ms cubic-bezier(.65, 0, .35, 1) 600ms both; }
html[data-fx="full"] .lt-stop { animation: lt-pop var(--si-d3) var(--si-ease-spring) calc(600ms + var(--i) * 660ms) both; transform-box: fill-box; transform-origin: center; }
html[data-fx="full"] .lt-labels > div { animation: lt-rise 400ms var(--si-ease-out) calc(600ms + var(--i) * 660ms) both; }
@keyframes lt-draw { from { stroke-dashoffset: 420; } to { stroke-dashoffset: 0; } }
@keyframes lt-pop { from { opacity: 0; transform: scale(.4); } }
@keyframes lt-rise { from { opacity: 0; transform: translateY(6px); } }

.login-pane { position: relative; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 24px; padding: 40px 24px; box-sizing: border-box; min-width: 0; }
.server-corner { position: absolute; right: 20px; bottom: 16px; display: inline-flex; align-items: center; gap: 6px; padding: 6px 10px; border: 0; border-radius: var(--si-radius-control); background: transparent; color: var(--si-ink-3); font: var(--si-font-meta); cursor: pointer; transition: color var(--si-d1) var(--si-ease-out), background var(--si-d1) var(--si-ease-out); }
.server-corner:hover { color: var(--si-ink-1); background: var(--si-hover); }
.pane-brand { display: none; gap: 16px; }
.pane-brand :deep(.wordmark) { font-size: 26px; font-weight: 700; }
.pane-brand .company-logo { height: 38px; }
.login-form { width: 400px; max-width: 100%; padding: 36px 36px 28px; overflow: hidden; border-radius: var(--si-radius-sheet); box-shadow: var(--si-shadow-2); box-sizing: border-box; }
h1 { font: var(--si-font-title-lg); margin: 0 0 6px; }
.subtitle { color: var(--si-ink-3); margin: 0 0 28px; }
.login-form :deep(.el-input) { --el-input-height: 44px; }
.login-form :deep(.el-form-item) { margin-bottom: 22px; }
.remember-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; column-gap: 8px; margin: -4px 0 20px; }
.submit { width: 100%; height: 44px; }
.recovery-entry { display: flex; align-items: center; justify-content: center; gap: 2px; margin: 14px 0 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.toolbox-wrap { margin-top: 16px; padding-top: 16px; border-top: 1px solid var(--si-hair); }
.toolbox-entry { display: flex; align-items: center; justify-content: space-between; gap: 8px; height: 44px; padding: 0 14px; border: 1px solid var(--si-brand-line); border-radius: var(--si-radius-control); background: var(--si-blue-tint); color: var(--si-blue-ink); font: var(--si-font-body); font-weight: 500; text-decoration: none; box-sizing: border-box; transition: background var(--si-d1) var(--si-ease-out), border-color var(--si-d1) var(--si-ease-out); }
.toolbox-entry:hover { background: color-mix(in srgb, var(--si-blue-tint) 75%, var(--si-brand-line)); border-color: var(--si-brand-2); }
.toolbox-entry:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; }
.toolbox-left, .toolbox-right { display: inline-flex; align-items: center; gap: 8px; }
.toolbox-left svg { color: var(--si-brand); flex: none; }
.toolbox-tag { padding: 1px 8px; border-radius: 999px; border: 1px solid var(--si-brand-line); background: var(--si-surface-1); color: var(--si-blue-ink); font: var(--si-font-badge); font-weight: 500; }
.session-notice { margin: 0 0 16px; padding: 8px 12px; border-radius: var(--si-radius-control); color: var(--si-warn-ink); background: var(--si-warn-soft); font: var(--si-font-body); }
.login-downloads { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 14px; margin-top: 16px; padding-top: 14px; border-top: 1px solid var(--si-hair); }
.login-downloads a { display: inline-flex; align-items: center; gap: 6px; min-height: 28px; padding: 3px 2px; border: 0; border-radius: 0; background: transparent; color: var(--si-ink-2); font: var(--si-font-meta); text-decoration: none; transition: color var(--si-d1) var(--si-ease-out); }
.login-downloads a.cert-link { color: var(--si-blue-ink); font-weight: 500; }
.login-downloads svg { flex: none; color: var(--si-ink-3); }
.login-downloads a.cert-link svg { color: var(--si-blue-ink); }
.login-downloads a:hover { color: var(--si-blue-ink); text-decoration: underline; }
.login-downloads a:hover svg { color: var(--si-blue-ink); }
.login-downloads a:focus-visible { outline: 2px solid var(--si-focus); outline-offset: 2px; border-radius: 2px; }

/* 第二步 */
.steps { display: flex; align-items: center; gap: 0; margin: 0 0 20px; padding: 0; list-style: none; font: var(--si-font-label-sm); color: var(--si-ink-3); }
.steps li { display: flex; align-items: center; gap: 8px; }
.steps li + li::before { content: ""; width: 28px; height: 2px; margin: 0 10px; border-radius: 2px; background: var(--si-trip-l); }
.sd { display: grid; place-items: center; width: 18px; height: 18px; border-radius: 50%; font: var(--si-font-badge); font-weight: 600; }
.steps .done { color: var(--si-ink-2); }
.steps .done .sd { background: var(--si-trip-l); color: var(--si-white); }
.steps .now { color: var(--si-ink-1); font-weight: 600; }
.steps .now .sd { border: 2px solid var(--si-trip-l); color: var(--si-blue-ink); box-sizing: border-box; }
.rule { width: 100%; margin: 6px 0 0; font: var(--si-font-meta); color: var(--si-ink-3); }
/* 字段错误出现时，规则说明让位给错误提示 */
.login-form :deep(.is-error) .rule { display: none; }
.quit { display: flex; align-items: center; justify-content: center; gap: 2px; margin: 18px 0 0; font: var(--si-font-meta); color: var(--si-ink-3); }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }

/* 卡片内容切换：完整档横向平移 320ms，精简档淡入，关闭档直接切换 */
.card-slide-enter-active, .card-slide-leave-active { transition: transform 160ms var(--si-ease-out), opacity 160ms var(--si-ease-out); }
.card-slide-enter-from { transform: translateX(48px); opacity: 0; }
.card-slide-leave-to { transform: translateX(-48px); opacity: 0; }
.card-fade-enter-active, .card-fade-leave-active { transition: opacity 160ms var(--si-ease-out); }
.card-fade-enter-from, .card-fade-leave-to { opacity: 0; }

/* 宽度小于 1280：隐去品牌区，只留标志和登录卡 */
@media (max-width: 1279px) {
  .login-shell { grid-template-columns: 1fr; }
  .brand-area { display: none; }
  .pane-brand { display: flex; }
}
</style>
