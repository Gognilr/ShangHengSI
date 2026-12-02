export const PRINT_FONT = '"SI Sans", sans-serif'

export async function loadPrintFont(text: string) {
  if (text) {
    await Promise.all([400, 600].map(weight => document.fonts.load(`${weight} 16px "SI Sans"`, text)))
  }
}

/** 图片模式的 SVG 不能可靠等待内嵌字体。先用站点字体画出文字，再按 OFD 坐标送回纸面。 */
export async function withOfdText(svg: string, pixelsPerSvgUnit: number, signal: AbortSignal): Promise<string> {
  const doc = new DOMParser().parseFromString(svg, 'image/svg+xml')
  const nodes = [...doc.getElementsByTagName('text')]
  await loadPrintFont(nodes.map(node => node.textContent ?? '').join(''))
  signal.throwIfAborted()
  const canvas = document.createElement('canvas')
  const ctx = canvas.getContext('2d')!
  for (const node of nodes) {
    const x = Number(node.getAttribute('x'))
    const y = Number(node.getAttribute('y'))
    const size = Number(node.getAttribute('font-size'))
    if (![x, y, size].every(Number.isFinite) || size <= 0) {
      node.remove()
      continue
    }
    const font = `${node.getAttribute('font-weight') === 'bold' ? 600 : 400} ${size}px ${PRINT_FONT}`
    ctx.font = font
    const parts = node.children.length
      ? Array.from(node.children, span => ({ x: Number(span.getAttribute('x')), text: span.textContent ?? '' }))
      : [{ x, text: node.textContent ?? '' }]
    const runs = parts.filter(part => Number.isFinite(part.x)).map(part => ({
      ...part, metrics: ctx.measureText(part.text),
    }))
    if (!runs.length) {
      node.remove()
      continue
    }
    const pad = Math.max(1, size / 8)
    let left = Infinity
    let right = -Infinity
    let ascent = 0
    let descent = 0
    for (const run of runs) {
      left = Math.min(left, run.x - run.metrics.actualBoundingBoxLeft - pad)
      right = Math.max(right, run.x + run.metrics.actualBoundingBoxRight + pad)
      ascent = Math.max(ascent, run.metrics.actualBoundingBoxAscent)
      descent = Math.max(descent, run.metrics.actualBoundingBoxDescent)
    }
    const width = right - left
    const height = ascent + descent + 2 * pad
    const scale = Math.min(pixelsPerSvgUnit, 4096 / Math.max(width, height))
    canvas.width = Math.max(1, Math.ceil(width * scale))
    canvas.height = Math.max(1, Math.ceil(height * scale))
    ctx.scale(canvas.width / width, canvas.height / height)
    ctx.font = font
    ctx.fillStyle = node.getAttribute('fill') || 'black'
    const stroke = node.getAttribute('stroke')
    if (stroke) ctx.strokeStyle = stroke
    for (const run of runs) {
      ctx.fillText(run.text, run.x - left, ascent + pad)
      if (stroke) ctx.strokeText(run.text, run.x - left, ascent + pad)
    }

    const image = doc.createElementNS('http://www.w3.org/2000/svg', 'image')
    image.setAttribute('x', String(left))
    image.setAttribute('y', String(y - ascent - pad))
    image.setAttribute('width', String(width))
    image.setAttribute('height', String(height))
    image.setAttribute('href', canvas.toDataURL('image/png'))
    const transform = node.getAttribute('transform')
    if (transform) image.setAttribute('transform', transform)
    node.replaceWith(image)
  }
  canvas.width = canvas.height = 0
  return new XMLSerializer().serializeToString(doc)
}
