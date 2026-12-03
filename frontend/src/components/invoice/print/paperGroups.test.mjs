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
const { defaultVoucherLayout, fullSheetLayout, groupInvoicePages, invoicePreviewPages, printRuns, suggestedPaper } =
  await server.ssrLoadModule('/src/components/invoice/print/paperGroups.ts')
const { placementGeometry } = await server.ssrLoadModule('/src/components/invoice/print/layout.ts')

const face = (page, widthMm, heightMm, kind = 'pdf') => ({ sourceId: 'fixture', page, widthMm, heightMm, kind })
const a4 = fullSheetLayout(210, 297)
const voucher = defaultVoucherLayout()
const copies = { a4: 2, voucher: 1 }

test('混合预览以纸页首票的导入位置排序，未勾与待选票面各看原页', () => {
  const faces = [
    face(1, 210, 297), face(2, 210, 140), face(3, 210, 297),
    face(4, 210, 140, 'image'), face(5, 297, 210), face(6, 240, 140),
  ]
  const selected = [faces[0], faces[2], faces[4], faces[5]]
  const overrides = new Map([['fixture/2', 'a4']])
  const { groups } = groupInvoicePages(selected, overrides, { ...a4, rows: 2 }, 'auto', voucher, copies)
  assert.deepEqual(invoicePreviewPages(faces, [...groups].reverse(), overrides).map(page =>
    [page.paper, Boolean(page.sheet), page.faces.map(item => item.page)]), [
    ['a4', true, [1, 3]], ['a4', false, [2]], ['pending', false, [4]],
    ['a4', true, [5]], ['voucher', true, [6]],
  ])
  assert.deepEqual(invoicePreviewPages(faces, [], overrides).map(page => page.faces[0].page), [1, 2, 3, 4, 5, 6])
  assert.deepEqual(groups.flatMap(group => group.sheets.flatMap(sheet => sheet.placements.map(item => item.page))), [1, 3, 5, 6])
})

test('自动纸型按两个轴各 1 mm，图片待选，手动纸型优先', () => {
  assert.equal(suggestedPaper(face(1, 298, 209)), 'a4')
  assert.equal(suggestedPaper(face(2, 216, 138)), 'voucher')
  assert.equal(suggestedPaper(face(3, 216.01, 139)), undefined)
  assert.equal(suggestedPaper(face(4, 210, 140, 'image')), undefined)
  const selected = [face(1, 297, 210), face(4, 210, 140, 'image')]
  const overrides = new Map([['fixture/1', 'voucher'], ['fixture/4', 'a4']])
  const { groups, pending } = groupInvoicePages(selected, overrides, a4, 'auto', voucher, copies)
  assert.deepEqual(pending, [])
  assert.deepEqual(groups.map(group => [group.paper, group.sheets[0].placements[0].page]), [['voucher', 1], ['a4', 4]])
})

test('混合方向 A4 保序，按连续同方向拼版与打印，页码连续', () => {
  const selected = [face(1, 210, 297), face(2, 297, 210), face(3, 297, 210), face(4, 210, 297)]
  const layout = { ...a4, rows: 2, margins: { top: 4, right: 7, bottom: 6, left: 9 }, rowGapMm: 2 }
  const { groups: [group] } = groupInvoicePages(selected, new Map(), layout, 'auto', voucher, copies)
  assert.deepEqual(group.sheets.map(sheet => sheet.placements.map(item => item.page)), [[1], [2, 3], [4]])
  assert.deepEqual(printRuns(group).map(run => [run.sheets[0].layout.paperWidthMm, run.sheets[0].index, run.copies]),
    [[210, 0, 2], [297, 1, 2], [210, 2, 2]])
  const [, landscape] = group.sheets
  assert.equal(landscape.total, 3)
  assert.deepEqual(landscape.slots, [{ x: 9, y: 4, width: 281, height: 99 }, { x: 9, y: 105, width: 281, height: 99 }])
  const forced = groupInvoicePages(selected, new Map(), layout, 'portrait', voucher, copies).groups[0]
  assert.equal(printRuns(forced).length, 1)
  assert.deepEqual(forced.sheets.map(sheet => sheet.placements.map(item => item.page)), [[1, 2], [3, 4]])
})

test('凭证纸先扣装订边，再居中等比缩小', () => {
  const item = face(1, 215, 139)
  const { groups: [group] } = groupInvoicePages([item], new Map(), a4, 'auto', voucher, copies)
  const sheet = group.sheets[0]
  const [slot] = sheet.slots
  assert.deepEqual(slot, { x: 15, y: 3, width: 220, height: 134 })
  const { scale } = placementGeometry(item, slot, sheet.layout, item)
  assert.equal(scale, 134 / 139)
  const left = slot.x + (slot.width - item.widthMm * scale) / 2
  const right = 240 - left - item.widthMm * scale
  assert.ok(Math.abs(left - 21.367) < .001)
  assert.ok(Math.abs(right - 11.367) < .001)
})
