import { expect, it } from 'vitest'
import { computeFixedScalePlotConfig, selectPlotWindow } from '../src/utils/cadPlot'

it('指定比例时按智能主体或真实视口中心出图，比例独立于取景宽高', async () => {
  const view = {
    width: 500, height: 300,
    screenToWorld: ({ x, y }: { x: number; y: number }) => ({ x: x / 5 + 60, y: 80 - y / 5 }),
    getDrawingExtents: () => ({ min: { x: 0, y: 0 }, max: { x: 300, y: 200 } }),
    getSmartDrawingExtents: async () => ({ min: { x: 0, y: 0 }, max: { x: 100, y: 50 } }),
  }
  const bounds = await selectPlotWindow(view, 'display')
  expect(bounds).toEqual({ min: { x: 60, y: 20 }, max: { x: 160, y: 80 } })
  const frames = await Promise.all((['extents', 'smart', 'display'] as const).map(async scope =>
    computeFixedScalePlotConfig(await selectPlotWindow(view, scope), 4, '1:1')))
  expect(frames.map(f => f.drawingWidthOnPaperMm)).toEqual([300, 100, 100])
  expect(frames.map(f => f.overflowsPaper)).toEqual([true, false, false])
  expect(frames.map(f => (f.fitBox.max.x + f.fitBox.min.x) / 2)).toEqual([150, 50, 110])
  for (const f of frames) expect(f.fitBox.max.x - f.fitBox.min.x).toBeCloseTo(297 * 0.96)
})

it('智能主体保留无宽度或无高度的线框，排除空白带隔开的孤立标记', async () => {
  const edge = (x: number, y: number, u: number, v: number) => ({ min: { x, y }, max: { x: u, y: v } })
  const marker = edge(229, 12, 250, 26)
  const subject = [
    edge(0, 0, 0, 50), edge(0, 0, 100, 0), edge(100, 0, 100, 50),
    edge(0, 50, 100, 50), edge(12, 34, 88, 34), edge(21, 5, 31, 15),
  ]
  const view = {
    width: 500, height: 300, screenToWorld: () => ({ x: 0, y: 0 }),
    getDrawingExtents: () => edge(0, 0, 250, 50),
    getSmartDrawingExtents: async () => edge(21, 5, 250, 26),
  }
  expect(await selectPlotWindow(view, 'smart', [...subject, marker])).toEqual(edge(0, 0, 100, 50))
  expect(await selectPlotWindow(view, 'smart', subject)).toEqual(edge(0, 0, 100, 50))
})
