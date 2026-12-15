import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { after, test } from 'node:test'
import { createServer } from 'vite'

// 票面渲染模块在载入时会按浏览器地址解析本地资源目录。
globalThis.location = new URL('http://localhost')
const server = await createServer({
  root: resolve(import.meta.dirname, '../../../..'),
  configFile: false, optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, ws: false },
})
after(async () => {
  await server.close()
  delete globalThis.location
})
const { createAllGroupSettings, groupInvoicePages, invoicePreviewPages, preferredPaperTab, suggestedPaper } =
  await server.ssrLoadModule('/src/components/invoice/print/paperGroups.ts')
const { placementGeometry } = await server.ssrLoadModule('/src/components/invoice/print/layout.ts')

const face = (page, widthMm, heightMm, kind = 'pdf') => ({ sourceId: 'fixture', page, widthMm, heightMm, kind })
const settings = () => createAllGroupSettings()
const paperOf = (overrides = new Map()) => face => overrides.get('fixture/' + face.page) ?? suggestedPaper(face) ?? 'pending'

test('混合预览以纸页首票的导入位置排序，未勾与待选票面各看原页', () => {
  const faces = [
    face(1, 210, 297), face(2, 210, 140), face(3, 210, 297),
    face(4, 210, 140, 'image'), face(5, 297, 210), face(6, 240, 140),
  ]
  const selected = [faces[0], faces[2], faces[4], faces[5]]
  const overrides = new Map([['fixture/2', 'a4']])
  const config = settings()
  config.a4.layout.rows = 2
  const groups = groupInvoicePages(selected, paperOf(overrides), config)
  assert.deepEqual(invoicePreviewPages(faces, [...groups].reverse(), paperOf(overrides)).map(page =>
    [page.paper, Boolean(page.sheet), page.faces.map(item => item.page)]), [
    ['a4', true, [1, 3]], ['a4', false, [2]], ['pending', false, [4]],
    ['landscape', true, [5]], ['voucher', true, [6]],
  ])
  assert.deepEqual(invoicePreviewPages(faces, [], paperOf(overrides)).map(page => page.faces[0].page), [1, 2, 3, 4, 5, 6])
  assert.deepEqual(groups.flatMap(group => group.sheets.flatMap(sheet => sheet.placements.map(item => item.page))), [1, 3, 5, 6])
})

test('自动纸型按两个轴各 1 mm，区分 210×140 与 240×140 凭证纸，手动纸型优先', () => {
  assert.equal(suggestedPaper(face(1, 298, 209)), 'landscape')
  assert.equal(suggestedPaper(face(2, 216, 138)), 'voucher210')
  assert.equal(suggestedPaper(face(3, 240, 140)), 'voucher')
  assert.equal(suggestedPaper(face(4, 216.01, 139)), undefined)
  assert.equal(suggestedPaper(face(5, 210, 140, 'image')), undefined)
  assert.equal(suggestedPaper(face(6, 148, 210)), 'a5')
  const selected = [face(1, 297, 210), face(5, 210, 140, 'image')]
  const overrides = new Map([['fixture/1', 'a5'], ['fixture/5', 'a4']])
  const groups = groupInvoicePages(selected, paperOf(overrides), settings())
  assert.deepEqual(groups.map(group => [group.paper, group.sheets[0].placements[0].page]), [['a4', 5], ['a5', 1]])
})

test('默认分组自动定位到第一种有票纸型，不再停在全部', () => {
  assert.equal(preferredPaperTab({ a4: 0, landscape: 0, voucher210: 2, voucher: 1, a5: 0, b5: 0, letter: 0, legal: 0, custom: 0, pending: 0, all: 3 }), 'voucher210')
  assert.equal(preferredPaperTab({ a4: 0, landscape: 0, voucher210: 0, voucher: 0, a5: 0, b5: 0, letter: 0, legal: 0, custom: 0, pending: 2, all: 2 }), 'pending')
  assert.equal(preferredPaperTab({ a4: 0, landscape: 0, voucher210: 0, voucher: 0, a5: 0, b5: 0, letter: 0, legal: 0, custom: 0, pending: 0, all: 0 }), 'all')
})

test('横竖分组独立拼版、裁切与份数；改为同一纸幅仍分组，跨页副本不丢失', () => {
  const selected = [face(1, 210, 297), face(2, 297, 210), face(3, 297, 210), face(4, 210, 297)]
  const config = settings()
  selected[0].copies = 2
  Object.assign(config.landscape.layout, { rows: 2, margins: { top: 4, right: 7, bottom: 6, left: 9 }, rowGapMm: 2 })
  config.landscape.copies = 2
  const groups = groupInvoicePages(selected, paperOf(), config)
  const [portrait, landscape] = groups
  assert.deepEqual(groups.map(g => [g.sheets.length, g.copies, g.sheets[0].layout.cutLines]), [[3,1,false],[1,2,true]])
  assert.deepEqual(landscape.sheets[0].slots, [{ x: 9, y: 4, width: 281, height: 99 }, { x: 9, y: 105, width: 281, height: 99 }])
  assert.deepEqual(invoicePreviewPages(selected, groups, paperOf()).map(p => p.faces.map(f => f.page)), [[1],[1],[2,3],[4]])
  assert.equal(portrait.sheets[2].total, 3)
  config.landscape.layout = config.a4.layout
  assert.equal(groupInvoicePages(selected, paperOf(), config).length, 2)
})

test('240×140 凭证纸先扣装订边，再居中等比缩小', () => {
  const item = face(1, 240, 140)
  const [group] = groupInvoicePages([item], paperOf(), settings())
  const sheet = group.sheets[0]
  const [slot] = sheet.slots
  assert.deepEqual(slot, { x: 15, y: 3, width: 220, height: 134 })
  const { scale } = placementGeometry(item, slot, sheet.layout, item)
  assert.equal(scale, 220 / 240)
})
