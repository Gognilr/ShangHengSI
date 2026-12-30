import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('../src/api/assist.ts', import.meta.url), 'utf8')
const js = ts.transpile(source, { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS })
const posts = []
const api = {}
new Function('require', 'exports', js)(name => {
  assert.equal(name, './http')
  return { http: { post: (path, body) => posts.push({ path, body }) } }
}, api)

function device() {
  return {
    can_assist: true, device_session_id: 'target-a',
    capabilities: {
      protocol: 2, topology_version: 'a'.repeat(64), modes: ['view_only'], extras: [],
      displays: [{ screen_id: 'Display0' }, { screen_id: 'Display1', is_primary: true }],
    },
  }
}

test('默认只申请已核准的主屏，原生确认与创建使用同一份快照', async () => {
  const target = device()
  const request = { reason_category: 'other', reason_note: ' 虚构问题 ' }
  const snapshot = api.assistInvitation(target, request)
  assert.equal(snapshot.requested_mode, 'view_only')
  assert.deepEqual(snapshot.screen_ids, ['Display1'])
  assert.deepEqual(snapshot.extras, [])
  assert.ok([snapshot, snapshot.screen_ids, snapshot.extras].every(Object.isFrozen))
  await api.sendAssistInvitation(snapshot, async confirmed => {
    assert.equal(confirmed, snapshot)
    target.device_session_id = 'target-b'
    request.reason_note = '变更后'
    return { confirmToken: 'fixture' }
  }, () => true)
  assert.deepEqual(posts.pop(), {
    path: '/assist/sessions',
    body: { ...snapshot, target_device_session_id: 'target-a', reason_note: '虚构问题', confirm_token: 'fixture' },
  })
})

test('确认期间选中设备失效则不提交，旧端、未知屏及未开放能力均拒绝', async () => {
  const target = device()
  const form = { reason_category: 'other' }
  const snapshot = api.assistInvitation(target, form)
  await assert.rejects(api.sendAssistInvitation(snapshot, async () => ({ confirmToken: 'fixture' }), () => false), /重新申请/)
  assert.equal(posts.length, 0)
  for (const change of [{ screen_ids: ['Display2'] }, { extras: ['files'] }, { requested_mode: 'control' }]) {
    assert.throws(() => api.assistInvitation(target, { ...form, ...change }), /不可用/)
  }
  assert.throws(() => api.assistInvitation({ ...target, capabilities: null }, form), /不可用/)
  assert.throws(() => api.assistInvitation(target, { ...form, reason_note: '字'.repeat(121) }), /120/)
})
