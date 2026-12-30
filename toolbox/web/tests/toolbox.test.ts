import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  cancelJob,
  createJob,
  fetchCapabilities,
  JOB_TOKEN_HEADER,
  TOOLBOX_API_PREFIX,
  uploadJobInput,
} from '../src/api/toolbox'
import { classifySelectedFiles, getCompatibleFilesForTool } from '../src/utils/fileRouting'
import {
  computeCropOverlay,
  computePrintedPageNumber,
  formatJobStageLabel,
  formatPageOrderSpec,
  parsePageOrderSpec,
} from '../src/utils/pdfPreviewMath'
import { computeFixedScalePlotConfig } from '../src/utils/cadPlot'
import { useToolboxState } from '../src/composables/useToolboxState'
import { localSources } from '@/components/invoice/localSources'
import { readInvoiceXml } from '@/components/invoice/print/xml'

function makeFile(name: string, content: BlobPart, type = 'application/octet-stream'): File {
  return new File([content], name, { type })
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('文件类型本机识别与匹配路由（零上传）', () => {
  it('单个 PDF 给出内网适用工具并单独提示本机发票打印，不自动当票据', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const res = classifySelectedFiles([makeFile('采购清单.pdf', '%PDF-1.4')])
    expect(res.kind).toBe('matched')
    expect(res.showInvoiceHint).toBe(true)
    expect(res.recommendedToolIds.slice(0, 8)).toEqual([
      'split',
      'compress',
      'num',
      'toword',
      'toxls',
      'ocr',
      'search',
      'extract',
    ])
    expect(res.allToolIds.length).toBeGreaterThanOrEqual(18)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('PDF 与图片混选时同时提供混合文件合并与本机发票打印，不直接归为发票', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const res = classifySelectedFiles([
      makeFile('技术要求.pdf', '%PDF-1.4'),
      makeFile('资质扫描件.jpg', 'jpg-bytes'),
    ])
    expect(res.kind).toBe('matched')
    expect(res.recommendedToolIds[0]).toBe('mix')
    expect(res.showInvoiceHint).toBe(true)
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('多张 DWG 图纸不静默只取第一张，而列出供逐件打开；图纸混其他文件报冲突分组', () => {
    const multiCad = classifySelectedFiles([
      makeFile('一层平面图.dwg', 'AC1027'),
      makeFile('二层平面图.dxf', '0\nEOF'),
    ])
    expect(multiCad.kind).toBe('cad_multi')
    expect(multiCad.cadFiles).toHaveLength(2)

    const conflict = classifySelectedFiles([
      makeFile('采购清单.pdf', '%PDF-1.4'),
      makeFile('车间平面图.dwg', 'AC1027'),
    ])
    expect(conflict.kind).toBe('conflict')
    expect(conflict.cadFiles).toHaveLength(1)
    expect(conflict.documentFiles).toHaveLength(1)
    expect(conflict.conflictReason).toContain('图纸')
  })

  it('单 DWG 指向 CAD，OFD/XML 指向发票，OFD 混 Office 报冲突，不支持格式逐项说明', () => {
    const cadRes = classifySelectedFiles([makeFile('车间平面图.dwg', 'AC1027')])
    expect(cadRes.kind).toBe('cad_single')

    const invRes = classifySelectedFiles([makeFile('差旅数电票.xml', '<EInvoice/>')])
    expect(invRes.kind).toBe('invoice_only')

    const invConflict = classifySelectedFiles([
      makeFile('差旅数电票.ofd', 'PK'),
      makeFile('投标函.docx', 'PK'),
    ])
    expect(invConflict.kind).toBe('conflict')

    const badRes = classifySelectedFiles([makeFile('script.exe', 'MZ')])
    expect(badRes.kind).toBe('unsupported')
    expect(badRes.rejectedFiles).toHaveLength(1)
    expect(badRes.rejectedFiles[0].name).toBe('script.exe')
  })

  it('进入添加页码等具体任务后追加不兼容文件时保留原任务并列出不兼容原因', () => {
    const check = getCompatibleFilesForTool('num', [
      makeFile('采购清单.pdf', '%PDF-1.4'),
      makeFile('报价表.xlsx', 'PK'),
    ])
    expect(check.compatible).toHaveLength(1)
    expect(check.compatible[0].name).toBe('采购清单.pdf')
    expect(check.incompatible).toHaveLength(1)
    expect(check.incompatible[0].file.name).toBe('报价表.xlsx')
    expect(check.incompatible[0].reason).toContain('不支持')
  })
})

describe('匿名 API v2 契约与隔离边界', () => {
  it('携带 api_version=2，上传时匿名化原始文件名，凭据仅走请求头且不带主站 Authorization', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = []
    let uploadedNames: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      calls.push({ url, init })
      if (url.includes('/capabilities')) {
        return new Response(JSON.stringify({
          api_version: 2,
          service: { pdf_available: true, pdf_unavailable_reason: null, cleanup_degraded: false },
          engines: {
            pdf: { installed: true, available: true, reason: null },
            office: { installed: true, available: true, reason: null },
            ocr: { installed: true, available: true, reason: null },
          },
          session: { cookie_name: 'si_tb_sid', job_token_header: JOB_TOKEN_HEADER, ttl_seconds: 3600 },
          operations: [],
          limits: { pdf: {}, ocr: { max_pages: 30, max_batch_files: 20 }, cad: {}, invoice: {} },
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.endsWith('/jobs') && init?.method === 'POST') {
        return new Response(JSON.stringify({
          job_id: 'job-001',
          job_token: 'secret-token-xyz',
          operation: 'mixed_merge',
          status: 'upload_ready',
          queue_position: null,
          created_at: '2026-12-29T10:00:00Z',
        }), { status: 201, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.endsWith('/jobs/job-001/input')) {
        const form = init?.body as FormData
        uploadedNames = form.getAll('files').map(item => (item as File).name)
        return new Response(JSON.stringify({
          job_id: 'job-001',
          operation: 'mixed_merge',
          status: 'ready',
          queue_position: null,
          created_at: '2026-12-29T10:00:00Z',
          result: {
            output_mime: 'application/pdf',
            output_extension: '.pdf',
            output_bytes: 2048,
            input_bytes: 3072,
            page_count: 6,
          },
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.endsWith('/jobs/job-001') && init?.method === 'DELETE') {
        return new Response(JSON.stringify({
          job_id: 'job-001',
          operation: 'mixed_merge',
          status: 'cancelled',
          queue_position: null,
          created_at: '2026-12-29T10:00:00Z',
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      return new Response('{}', { status: 404 })
    })

    const caps = await fetchCapabilities()
    expect(calls[0].url).toBe(`${TOOLBOX_API_PREFIX}/capabilities?api_version=2`)
    expect(caps.engines.office.available).toBe(true)

    const created = await createJob({
      operation: 'mixed_merge',
      file_count: 2,
      total_bytes_estimate: 1024,
      input_kinds: ['xlsx', 'pdf'],
    })
    expect(created.job_id).toBe('job-001')

    const uploaded = await uploadJobInput(
      created.job_id,
      created.job_token!,
      [makeFile('涉密报价单-甲公司.xlsx', 'PK'), makeFile('绝密技术标.pdf', '%PDF-1.4')],
      { page_size: 'a4', add_page_numbers: true },
      { password: 'demo-only-password' },
    )
    expect(uploaded.status).toBe('ready')
    expect(uploaded.result?.page_count).toBe(6)
    // 原始文件名不得随 multipart 发送到服务端，应替换为序号 + 扩展名
    expect(uploadedNames).toEqual(['input_01.xlsx', 'input_02.pdf'])

    await cancelJob(created.job_id, created.job_token!)

    expect(calls.every(c => c.url.startsWith(TOOLBOX_API_PREFIX))).toBe(true)
    expect(calls.every(c => !c.url.includes('secret-token-xyz'))).toBe(true)
    expect(calls.every(c => !c.url.includes('demo-only-password'))).toBe(true)
    for (const c of calls) {
      const headers = new Headers(c.init?.headers)
      expect(headers.has('Authorization')).toBe(false)
      expect(c.init?.credentials).toBe('same-origin')
    }
    const uploadHeaders = new Headers(calls[2].init?.headers)
    expect(uploadHeaders.get(JOB_TOKEN_HEADER)).toBe('secret-token-xyz')
  })
})

describe('发票本机模块复用（零上传、无主站依赖）', () => {
  it('直接复用 frontend 的 localSources 与 readInvoiceXml，全程无网络请求', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const fakeXml = `<?xml version="1.0" encoding="UTF-8"?>
      <EInvoice>
        <Header><EIid>26110000000123456789</EIid></Header>
        <EInvoiceData>
          <SellerInformation><SellerName>虚构测试科技有限公司</SellerName></SellerInformation>
          <BuyerInformation><BuyerName>虚构采购示范单位</BuyerName></BuyerInformation>
          <BasicInformation>
            <TotalAmWithoutTax>100.00</TotalAmWithoutTax>
            <TotalTaxAm>6.00</TotalTaxAm>
            <TotalTax-includedAmount>106.00</TotalTax-includedAmount>
            <RequestTime>2026-12-28 10:00:00</RequestTime>
          </BasicInformation>
        </EInvoiceData>
      </EInvoice>`

    const xmlFile = makeFile('虚构数电票-01.xml', fakeXml, 'application/xml')
    const controller = new AbortController()
    const { sources } = await localSources([xmlFile], controller.signal, 0, 'guest-')
    expect(sources).toHaveLength(1)
    expect(sources[0].id).toBe('guest-1')

    const fields = readInvoiceXml(fakeXml)
    expect(fields.some(([, v]) => v.includes('虚构测试科技有限公司'))).toBe(true)
    expect(fields.some(([, v]) => v.includes('106.00'))).toBe(true)
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})

describe('CAD 离线数据库与矢量 PDF 出图（零上传、含标尺与中文）', () => {
  it('解析含 100mm 标尺与中文标注的虚构 DXF 并由 cad-pdf-core 输出矢量 PDF', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const [{ AcDbDatabase, AcDbFileType }, { acexPdfExportDatabase }] = await Promise.all([
      import('@mlightcad/data-model'),
      import('@mlightcad/cad-pdf-core'),
    ])

    const sampleDxf = [
      '0', 'SECTION', '2', 'HEADER',
      '9', '$INSUNITS', '70', '4',
      '0', 'ENDSEC',
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LINE', '8', '0', '10', '0', '20', '0', '11', '100', '21', '0',
      '0', 'LINE', '8', '0', '10', '0', '20', '0', '11', '0', '21', '60',
      '0', 'LINE', '8', '0', '10', '100', '20', '0', '11', '100', '21', '60',
      '0', 'LINE', '8', '0', '10', '0', '20', '60', '11', '100', '21', '60',
      '0', 'TEXT', '8', '0', '10', '10', '20', '30', '40', '5', '1', '商衡测试标尺100mm',
      '0', 'ENDSEC',
      '0', 'EOF',
    ].join('\n')

    const db = new AcDbDatabase()
    await db.read(sampleDxf, { readOnly: true }, AcDbFileType.DXF)

    const pdfBytes = await acexPdfExportDatabase(db, {
      title: '虚构标尺样图',
      modelSpaceFit: 'extents',
      exportLayouts: false,
      colorMode: 'monochrome',
      textMode: 'vector',
    })

    expect(pdfBytes).toBeInstanceOf(Uint8Array)
    expect(pdfBytes.byteLength).toBeGreaterThan(200)
    const header = new TextDecoder('ascii').decode(pdfBytes.slice(0, 5))
    expect(header).toBe('%PDF-')
    expect(fetchSpy).not.toHaveBeenCalled()
  })

  it('同一 100mm 线段 DXF 按 1:1 和 1:100 导出矢量 PDF，实测纸上几何长度分别为约 100mm 和 1mm', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const [{ AcDbDatabase, AcDbFileType }, { acexPdfBuildRendererOptions }, { exportDatabaseToPdf }, zlib] =
      await Promise.all([
        import('@mlightcad/data-model'),
        import('@mlightcad/cad-pdf-core'),
        import('@mlightcad/pdf-renderer'),
        import('node:zlib'),
      ])

    const rulerDxf = [
      '0', 'SECTION', '2', 'HEADER',
      '9', '$INSUNITS', '70', '4',
      '0', 'ENDSEC',
      '0', 'SECTION', '2', 'ENTITIES',
      '0', 'LINE', '8', '0', '10', '0', '20', '0', '11', '100', '21', '0',
      '0', 'ENDSEC',
      '0', 'EOF',
    ].join('\n')

    const db = new AcDbDatabase()
    await db.read(rulerDxf, { readOnly: true }, AcDbFileType.DXF)
    const extents = { min: { x: 0, y: 0 }, max: { x: 100, y: 0 } }

    const measureMaxSegmentMm = (pdfBytes: Uint8Array): number => {
      const latin = Buffer.from(pdfBytes).toString('latin1')
      const streams: string[] = []
      const re = /stream\r?\n([\s\S]*?)endstream/g
      let m: RegExpExecArray | null
      while ((m = re.exec(latin)) !== null) {
        const raw = Buffer.from(m[1], 'latin1')
        try {
          streams.push(zlib.inflateSync(raw).toString('latin1'))
        } catch {
          streams.push(m[1])
        }
      }
      let maxPt = 0
      for (const s of streams) {
        let sx = 1
        let sy = 1
        const cmMatch = s.match(/([-+]?\d*\.?\d+)\s+0\s+0\s+([-+]?\d*\.?\d+)\s+[-+]?\d*\.?\d+\s+[-+]?\d*\.?\d+\s+cm/)
        if (cmMatch) {
          sx = Math.abs(Number(cmMatch[1]))
          sy = Math.abs(Number(cmMatch[2]))
        }
        const segRe = /([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s+m\s+([-+]?\d*\.?\d+)\s+([-+]?\d*\.?\d+)\s+l/g
        let sm: RegExpExecArray | null
        while ((sm = segRe.exec(s)) !== null) {
          const dx = (Number(sm[3]) - Number(sm[1])) * sx
          const dy = (Number(sm[4]) - Number(sm[2])) * sy
          const lenPt = Math.hypot(dx, dy)
          if (lenPt > maxPt) maxPt = lenPt
        }
      }
      return (maxPt * 25.4) / 72
    }

    const cfg1 = computeFixedScalePlotConfig(extents, 4, '1:1')
    const opts1 = acexPdfBuildRendererOptions(db, {
      title: '1比1标尺',
      modelSpaceFit: 'extents',
      exportLayouts: false,
      colorMode: 'monochrome',
      textMode: 'vector',
    })
    const pdf1 = await exportDatabaseToPdf(db, {
      ...opts1,
      paper: cfg1.paper,
      marginMm: 0,
      fitBox: cfg1.fitBox,
      layouts: 'current',
    })

    const cfg100 = computeFixedScalePlotConfig(extents, 4, '1:100')
    const opts100 = acexPdfBuildRendererOptions(db, {
      title: '1比100标尺',
      modelSpaceFit: 'extents',
      exportLayouts: false,
      colorMode: 'monochrome',
      textMode: 'vector',
    })
    const pdf100 = await exportDatabaseToPdf(db, {
      ...opts100,
      paper: cfg100.paper,
      marginMm: 0,
      fitBox: cfg100.fitBox,
      layouts: 'current',
    })

    const len1Mm = measureMaxSegmentMm(pdf1)
    const len100Mm = measureMaxSegmentMm(pdf100)
    expect(len1Mm).toBeGreaterThan(99.5)
    expect(len1Mm).toBeLessThan(100.5)
    expect(len100Mm).toBeGreaterThan(0.95)
    expect(len100Mm).toBeLessThan(1.05)
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})

describe('TB2-04-R1 整改回归：取消恢复、按输入降级、页码范围、裁剪毫米与可视重排', () => {
  it('DELETE 区分 200 确认清理、202 cancelling 与 503/断网抛错保留凭据', async () => {
    vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ job_id: 'j1', operation: 'merge', status: 'cancelled', cleanup_confirmed: true }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ job_id: 'j2', operation: 'merge', status: 'cancelling', cleanup_confirmed: false }), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ error: { code: 'cleanup_failed', message: '临时区清理未确认' } }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))

    const r1 = await cancelJob('j1', 'tok1')
    expect(r1.cleanupConfirmed).toBe(true)

    const r2 = await cancelJob('j2', 'tok2')
    expect(r2.httpStatus).toBe(202)
    expect(r2.cleanupConfirmed).toBe(false)

    await expect(cancelJob('j3', 'tok3')).rejects.toThrow('临时区清理未确认')
    await expect(cancelJob('j4', 'tok4')).rejects.toThrow()
  })

  it('Office 停用时 mixed_merge 按输入降级：PDF+PNG 可用，含 DOCX 受限', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          api_version: 2,
          service: { pdf_available: true, pdf_unavailable_reason: null, cleanup_degraded: false },
          engines: {
            pdf: { installed: true, available: true, reason: null },
            office: { installed: true, available: false, reason: 'Office 服务暂不可用' },
            ocr: { installed: true, available: true, reason: null },
          },
          session: { cookie_name: 'si_tb_sid', job_token_header: JOB_TOKEN_HEADER, ttl_seconds: 3600 },
          operations: [
            {
              code: 'mixed_merge',
              label: '混合文件合并',
              engine: 'mixed',
              available: true,
              availability: 'conditional',
              reason: null,
              partial_reason: 'Office 转换服务暂不可用，当前仅支持 PDF 与图片混合合并。',
              available_extensions: ['.pdf', '.jpg', '.jpeg', '.png'],
              conditional_engines: ['office'],
              input_kind: 'mixed',
              accepted_extensions: ['.pdf', '.jpg', '.jpeg', '.png', '.docx'],
              min_files: 2,
              max_files: 30,
              modifies_pdf: false,
              uses_password: false,
              output_kind: 'pdf',
            },
          ],
          limits: { pdf: {}, ocr: { max_pages: 30, max_batch_files: 20 }, cad: {}, invoice: {} },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const tb = useToolboxState()
    await tb.loadCapabilities(true)
    expect(tb.getToolAvailability('mix').available).toBe(true)
    expect(
      tb.getToolAvailability('mix', [makeFile('a.pdf', '%PDF-1.4'), makeFile('b.png', 'png')]).available,
    ).toBe(true)
    const withDocx = tb.getToolAvailability('mix', [makeFile('a.pdf', '%PDF-1.4'), makeFile('b.docx', 'PK')])
    expect(withDocx.available).toBe(false)
    expect(withDocx.reason).toContain('Office')
  })

  it('页码范围复算、裁剪毫米换算、页序双向解析与纯中文阶段映射正确', () => {
    // 范围 2-3，起始 3：第 1 页无号，第 2 页印 3，第 3 页印 4
    expect(computePrintedPageNumber(1, 3, 3, '2-3', false)).toBeNull()
    expect(computePrintedPageNumber(2, 3, 3, '2-3', false)).toBe(3)
    expect(computePrintedPageNumber(3, 3, 3, '2-3', false)).toBe(4)
    // M2 场景：全部页、起始 3，第 2/3 页印 4
    expect(computePrintedPageNumber(2, 3, 3, 'all', false)).toBe(4)
    // 跳过封面：第 1 页无号，第 2 页印 1
    expect(computePrintedPageNumber(1, 3, 1, 'all', true)).toBeNull()
    expect(computePrintedPageNumber(2, 3, 1, 'all', true)).toBe(1)

    // 裁剪真实毫米换算（A4 纵向 210×297 mm，不对称边距）
    const cropOk = computeCropOverlay(595.28, 841.89, { top: 10, right: 20, bottom: 30, left: 5 })
    expect(cropOk.valid).toBe(true)
    expect(cropOk.leftPct).toBeCloseTo((5 / 210) * 100, 1)
    expect(cropOk.rightPct).toBeCloseTo((20 / 210) * 100, 1)
    expect(cropOk.topPct).toBeCloseTo((10 / 297) * 100, 1)
    expect(cropOk.bottomPct).toBeCloseTo((30 / 297) * 100, 1)
    const cropBad = computeCropOverlay(595.28, 841.89, { top: 150, right: 10, bottom: 150, left: 10 })
    expect(cropBad.valid).toBe(false)

    // 可视重排页序解析
    expect(parsePageOrderSpec('3,1,2', 3)).toEqual([3, 1, 2])
    expect(formatPageOrderSpec([3, 1, 2])).toBe('3,1,2')

    // 绝不暴露裸英文 processing 阶段码
    expect(formatJobStageLabel('processing')).not.toMatch(/processing/i)
    expect(formatJobStageLabel('unknown_stage_xyz')).not.toMatch(/unknown_stage/i)
  })
})
