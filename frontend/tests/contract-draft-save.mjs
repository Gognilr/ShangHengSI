import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import ts from 'typescript'

// 使用真实平台适配器和保存入口，只有系统保存选择器与提示是测试替身。
function load(source, globals) {
  const exports = {}
  const code = ts.transpileModule(fs.readFileSync(new URL(source, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  }).outputText
  vm.runInNewContext(code, { exports, ...globals })
  return exports
}
test('合同另存：成功/取消/已有文件/旧桌面壳各自回执，任何失败不转为覆盖或下载', async () => {
  const attempts = [], messages = []
  let result
  const window = { __TAURI_INTERNALS__: { async invoke(cmd, raw, opt) {
    if (cmd === 'desktop_set_busy_guard') return
    attempts.push(cmd)
    assert.equal(cmd, 'desktop_save_new_file')
    assert.deepEqual([...raw], [7, 3])
    assert.equal(decodeURIComponent(opt.headers['x-si-filename']), '虚构新稿.docx')
    if (typeof result === 'string') throw Error(result)
    return result
  } } }
  const { desktopPlatform } = load('../src/platform/desktop.ts', { window, Uint8Array, setTimeout, clearTimeout })
  const { saveBlob } = load('../src/utils/save.ts', { window, require(name) {
    if (name === '@/platform') return { platform: desktopPlatform }
    if (name === 'element-plus') return { ElMessage: { info: s => messages.push(s), success: s => messages.push(s) } }
    if (name === '@/utils/workFolder') return { saveInto: () => assert.fail('不得回退到工作文件夹') }
    throw Error('unexpected import: ' + name)
  } })
  const save = () => saveBlob(new Blob([Uint8Array.from([7, 3])]), '虚构新稿.docx', true)
  result = { status: 'cancelled' }; assert.equal(await save(), 'cancelled')
  result = '目标已存在'; await assert.rejects(save(), /目标已存在/)
  result = 'unknown command'; await assert.rejects(save(), /更新客户端/)
  result = 'not enough space'; await assert.rejects(save(), /未确认保存/)
  result = { status: 'saved', fileName: '另一个名字.docx' }; assert.equal(await save(), 'saved')
  assert.deepEqual(messages, ['已取消保存', '已保存：另一个名字.docx'])
  assert.equal(attempts.length, 5)
})
