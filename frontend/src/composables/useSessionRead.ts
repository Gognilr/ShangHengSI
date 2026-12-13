import { computed, inject, provide, ref, shallowRef, watch, type InjectionKey } from 'vue'
import { assistantApi, type Session } from '@/api/assistant'
import { ApiError } from '@/api/http'

type LocalRead = ReturnType<typeof assistantApi.localFindings>
const sessionRead: InjectionKey<ReturnType<typeof createReader>> = Symbol('sessionRead')

// 一页一份，只有当前材料的校验；结果列表在轮次加载后才挂载，快响应也不能取两遍。
function createReader(owner: () => string | undefined, current: () => Session | null) {
  const scope = computed(() => {
    const session = current()
    if (!session || !owner()) return ''
    return JSON.stringify([owner(), session.id, session.material_version, session.status,
      session.files.map(f => [f.id, f.sha256, f.parse_state, f.confirmed_at])])
  })
  const revision = ref(0)
  const items = shallowRef<Awaited<LocalRead>['items']>([])
  const error = ref('')
  let request: LocalRead | undefined
  function invalidate() {
    request = undefined
    items.value = []
    error.value = ''
    revision.value++
  }
  watch(scope, invalidate, { flush: 'sync' })

  function read(): LocalRead {
    const session = current()
    if (!session || !scope.value) return Promise.reject(new Error('请重新打开会话'))
    if (request) return request
    error.value = ''
    const version = revision.value
    request = assistantApi.localFindings(session.id).then(data => {
      if (version !== revision.value) throw new Error('材料已变化')
      items.value = data.items
      return data
    }).catch(e => {
      if (version === revision.value) {
        request = undefined
        error.value = e instanceof ApiError ? e.message : '本地校验加载失败，请刷新页面'
      }
      throw e
    })
    return request
  }
  return { read, items, error, invalidate, loadKey: computed(() => String(revision.value)) }
}

export function provideSessionRead(owner: () => string | undefined, current: () => Session | null) {
  provide(sessionRead, createReader(owner, current))
}

export function useSessionRead() {
  const reader = inject(sessionRead)
  if (!reader) throw new Error('本地校验需在会话内读取')
  return reader
}
