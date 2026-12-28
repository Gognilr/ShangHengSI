import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  cancelPdfJob,
  createPdfJob,
  fetchCapabilities,
  JOB_TOKEN_HEADER,
  TOOLBOX_API_PREFIX,
  uploadPdfJobInput,
} from '../src/api/toolbox'
import { classifySelectedFiles } from '../src/utils/fileRouting'
import { localSources } from '@/components/invoice/localSources'
import { readInvoiceXml } from '@/components/invoice/print/xml'

function makeFile(name: string, content: BlobPart, type = 'application/octet-stream'): File {
  return new File([content], name, { type })
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('文件类型本机识别与路由（零上传）', () => {
  it('DWG/DXF 直接指向 CAD，OFD/XML 直接指向发票，PDF 必须由用户二选一', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')

    const cadRes = classifySelectedFiles([makeFile('车间平面图.dwg', 'AC1027')])
    expect(cadRes.kind).toBe('cad')
    expect(cadRes.recommendedTarget).toBe('cad')

    const invRes = classifySelectedFiles([makeFile('差旅数电票.xml', '<EInvoice/>')])
    expect(invRes.kind).toBe('invoice_only')
    expect(invRes.recommendedTarget).toBe('invoice')

    const pdfRes = classifySelectedFiles([makeFile('合同附件.pdf', '%PDF-1.4')])
    expect(pdfRes.kind).toBe('pdf_choice')
    expect(pdfRes.recommendedTarget).toBeNull()

    const badRes = classifySelectedFiles([makeFile('script.exe', 'MZ')])
    expect(badRes.kind).toBe('unsupported')

    // 选文件与分类全程不得触发任何网络请求
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})

describe('匿名 PDF API 契约与隔离边界', () => {
  it('固定走 /api/toolbox/v1，凭据仅走请求头不进 URL，且不带主站 Authorization', async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      calls.push({ url, init })
      if (url.endsWith('/capabilities')) {
        return new Response(JSON.stringify({
          service: { pdf_available: true, pdf_unavailable_reason: null, cleanup_degraded: false },
          session: { cookie_name: 'si_tb_sid', job_token_header: JOB_TOKEN_HEADER, ttl_seconds: 3600 },
          operations: [],
          limits: { pdf: {}, cad: {}, invoice: {} },
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.endsWith('/jobs') && init?.method === 'POST') {
        return new Response(JSON.stringify({
          job_id: 'job-001',
          job_token: 'secret-token-xyz',
          operation: 'merge',
          status: 'upload_ready',
          queue_position: null,
          created_at: '2026-12-28T10:00:00Z',
        }), { status: 201, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.endsWith('/jobs/job-001/input')) {
        return new Response(JSON.stringify({
          job_id: 'job-001',
          operation: 'merge',
          status: 'ready',
          queue_position: null,
          created_at: '2026-12-28T10:00:00Z',
          result: {
            output_mime: 'application/pdf',
            output_extension: '.pdf',
            output_bytes: 2048,
            input_bytes: 3072,
            page_count: 5,
          },
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      if (url.endsWith('/jobs/job-001') && init?.method === 'DELETE') {
        return new Response(JSON.stringify({
          job_id: 'job-001',
          operation: 'merge',
          status: 'cancelled',
          queue_position: null,
          created_at: '2026-12-28T10:00:00Z',
        }), { status: 200, headers: { 'Content-Type': 'application/json' } })
      }
      return new Response('{}', { status: 404 })
    })

    await fetchCapabilities()
    const created = await createPdfJob({ operation: 'merge', file_count: 2, total_bytes_estimate: 1024 })
    expect(created.job_id).toBe('job-001')
    expect(created.job_token).toBe('secret-token-xyz')

    const uploaded = await uploadPdfJobInput(
      created.job_id,
      created.job_token!,
      [makeFile('a.pdf', '%PDF-1.4'), makeFile('b.pdf', '%PDF-1.4')],
      {},
      { password: 'demo-only-password' },
    )
    expect(uploaded.status).toBe('ready')
    expect(uploaded.result?.page_count).toBe(5)

    await cancelPdfJob(created.job_id, created.job_token!)

    // 验证所有请求路径与隔离约束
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

    // 最小标准 DXF：100mm 标尺线段 + 边框 + 中文标题文字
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
    // 全程本机矢量出图，零外联网络请求
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})
