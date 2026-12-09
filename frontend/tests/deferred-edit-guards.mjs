import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import ts from 'typescript'

// Execute the real composables with deterministic timers and a native guard mirror, not a copied state machine.
function fixture(source) {
  const expires=new Map(),unmount=[],tokens=new Set(),state={toast:null}
  const exports={},require=(name)=>{
    if(name==='vue')return {ref:value=>({value}),onMounted:()=>{},onBeforeUnmount:fn=>unmount.push(fn)}
    if(name==='vue-router')return {onBeforeRouteLeave:()=>{}}
    if(name==='@/api/http')return {ApiError:class extends Error{}}
    if(name==='@/platform')return {platform:{lifecycle:{acquireBusyGuard(kind){assert.equal(kind,'editing')
      const id=Symbol();tokens.add(id);return ()=>{assert.ok(tokens.delete(id),'guard released once')}}}}}
    if(name==='@/utils/toast')return {toast:(_,opts)=>{state.toast=opts},dismissToast:()=>{state.toast=null}}
    throw Error('unknown '+name)
  }
  const code=ts.transpileModule(fs.readFileSync(new URL(source,import.meta.url),'utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
  vm.runInNewContext(code,{exports,require,setTimeout:(f,ms)=>{const id=Symbol();expires.set(id,{f,ms});return id},clearTimeout:id=>expires.delete(id),window:{removeEventListener(){}}})
  return {exports,tokens,state,leave:()=>unmount.forEach(f=>f()),fire:ms=>{const item=[...expires].find(([,x])=>x.ms===ms);assert.ok(item);expires.delete(item[0]);return item[1].f()}}
}
const tick=()=>new Promise(resolve=>setImmediate(resolve))
test('settings keep one busy guard across debounce, request failure and explicit retry',async()=>{
  const f=fixture('../src/utils/autosave.ts')
  let finish,fail=true
  const save=f.exports.useAutoSave(async()=>{if(fail)throw Error('fixture');await new Promise(ok=>finish=ok)})
  save.schedule();save.schedule()
  assert.equal(f.tokens.size,1);f.fire(1000);await tick();assert.equal(save.status.value,'error');assert.equal(f.tokens.size,1)
  fail=false;const running=save.retry();assert.equal(f.tokens.size,1)
  f.leave();assert.equal(f.tokens.size,1);finish();await running;assert.equal(f.tokens.size,0)
})
test('undo release and deferred delete retain separate guards until acknowledged',async()=>{
  const f=fixture('../src/composables/usePendingDeletes.ts'),deletes=f.exports.usePendingDeletes()
  let taken=0,reverted=0,finish
  const send=()=>{taken++;return new Promise(ok=>finish=ok)},opts={label:'fictional',onUndo:()=>{reverted++}}
  deletes.schedule('one',send,opts);assert.equal(f.tokens.size,1)
  f.state.toast.action.onClick();assert.equal(reverted,1);assert.equal(taken,0);assert.equal(f.tokens.size,0)
  deletes.schedule('two',send,opts);deletes.schedule('three',send,opts)
  assert.equal(taken,1);assert.equal(f.tokens.size,2)
  f.state.toast.action.onClick();assert.equal(f.tokens.size,1)
  finish();await tick();assert.equal(f.tokens.size,0)
})
