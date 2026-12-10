import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import ts from 'typescript'

// Exercise the production evidence projection rather than recreating its filter.
const src = readFileSync(new URL('../src/components/bid/results.ts', import.meta.url), 'utf8')
const body = src.slice(src.indexOf('function side('), src.indexOf('/** 一个事项')).replace('export function', 'function')
const rowSteps = new Function(ts.transpile(body) + ';return rowSteps')()
for (const type of ['opening_date_conflict', 'cert_expired', 'contact']) {
  test(type + ' · 招标原件定位归属', () => {
    const item = { type, rows: [{ label: '虚构来源', places: { tender: [{ file_id: 'f1', page: 3, loc: 'p12' }] } }] }
    const [step] = rowSteps(item, 0)
    if (type === 'contact') assert.deepEqual(step.sides, [])
    else assert.deepEqual(step.sides.map(({ bidderId, fileId, page, loc }) => [bidderId, fileId, page, loc]),
      [['tender', 'f1', 3, 'p12']])
  })
}
