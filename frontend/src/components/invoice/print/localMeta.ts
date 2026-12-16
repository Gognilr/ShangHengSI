import type { InvoiceRow } from '@/api/invoice'
import type { InvoiceFace } from './faces'
import { faceKey } from './selection'
import { centsAmount, invoiceCents } from '../liveSnapshot'

export type InvoiceCategory = 'special' | 'plain' | 'ticket' | 'toll' | 'medical' | 'nontax' | 'other'

export interface TicketMeta {
  invoiceType: string
  category: InvoiceCategory
  invoiceCode: string
  invoiceNo: string
  invoiceDate: string
  seller: string
  buyer: string
  amountTax: string
  amountNoTax: string
  taxAmount: string
  fileName: string
}

export const CATEGORY_LABELS: Record<InvoiceCategory | 'all', string> = {
  all: '全部',
  special: '专票',
  plain: '普票',
  ticket: '车票',
  toll: '通行费',
  medical: '医疗',
  nontax: '非税',
  other: '其他',
}

export function classifyInvoiceType(raw: string): InvoiceCategory {
  const t = (raw || '').trim()
  if (!t) return 'other'
  if (/专用|专票/.test(t)) return 'special'
  if (/通行费|过路费|ETC/i.test(t)) return 'toll'
  if (/医疗|门诊|住院|医保/.test(t)) return 'medical'
  if (/非税|财政/.test(t)) return 'nontax'
  if (/铁路|火车|客票|航空|机票|行程单|车票|客运|出租车/.test(t)) return 'ticket'
  if (/普通|普票|电子发票|增值税/.test(t)) return 'plain'
  return 'other'
}

function normDate(raw: string): string {
  const m = raw.match(/(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})/)
  if (!m) return raw.trim()
  return `${m[1]}-${m[2].padStart(2, '0')}-${m[3].padStart(2, '0')}`
}

function normMoney(raw: string): string {
  const cleaned = raw.replace(/[¥￥,\s]/g, '')
  const cents = invoiceCents(cleaned)
  return cents === null ? '' : centsAmount(cents)
}

function parseInvoiceText(text: string): Partial<TicketMeta> {
  const compact = text.replace(/\u3000/g, ' ').replace(/\r/g, '\n')
  const meta: Partial<TicketMeta> = {}

  if (/增值税专用发票|电子发票[（(]增值税专用发票[)）]/.test(compact)) {
    meta.invoiceType = '增值税专用发票'
  } else if (/增值税电子普通发票|电子发票[（(]普通发票[)）]|增值税普通发票/.test(compact)) {
    meta.invoiceType = '普通发票'
  } else if (/铁路电子客票|航空运输电子客票/.test(compact)) {
    meta.invoiceType = /铁路/.test(compact) ? '铁路电子客票' : '航空行程单'
  } else if (/通行费/.test(compact)) {
    meta.invoiceType = '通行费发票'
  } else if (/医疗门诊|医疗住院|医疗收费/.test(compact)) {
    meta.invoiceType = '医疗票据'
  } else if (/非税收入/.test(compact)) {
    meta.invoiceType = '非税票据'
  }

  const noMatch = compact.match(/发票号码\s*[:：]\s*(\d{8,20})/)
  if (noMatch) meta.invoiceNo = noMatch[1]

  const codeMatch = compact.match(/发票代码\s*[:：]\s*(\d{10,12})/)
  if (codeMatch) meta.invoiceCode = codeMatch[1]

  const dateMatch = compact.match(/开票日期\s*[:：]\s*(\d{4}\s*[年\-/.]\s*\d{1,2}\s*[月\-/.]\s*\d{1,2}\s*日?)/)
  if (dateMatch) meta.invoiceDate = normDate(dateMatch[1])

  // 价税合计（小写）
  const totalMatch = compact.match(/(?:价税合计|小写)[^\n¥￥\d-]{0,18}[¥￥]\s*(-?\d[\d,]*\.\d{2})/)
    || compact.match(/[（(]小写[)）]\s*[¥￥]?\s*(-?\d[\d,]*\.\d{2})/)
  if (totalMatch) meta.amountTax = normMoney(totalMatch[1])

  // 合计行中的不含税金额与税额
  const sumMatch = compact.match(/合\s*计[^\n¥￥\d-]{0,16}[¥￥]\s*(-?\d[\d,]*\.\d{2})[^\n¥￥\d-]{0,16}[¥￥]\s*(-?\d[\d,]*\.\d{2})/)
  if (sumMatch) {
    meta.amountNoTax = normMoney(sumMatch[1])
    meta.taxAmount = normMoney(sumMatch[2])
  }

  // 购买方 / 销售方名称（电子发票通常先后出现两个“名称：...”）
  const names = [...compact.matchAll(/名\s*称\s*[:：]\s*([^\n\s]{2,60})/g)].map(m => m[1].trim())
  if (names.length >= 2) {
    meta.buyer = names[0]
    meta.seller = names[1]
  } else if (names.length === 1) {
    meta.seller = names[0]
  }

  if (meta.invoiceType) meta.category = classifyInvoiceType(meta.invoiceType)
  return meta
}

function parseXmlInvoice(xmlText: string): Partial<TicketMeta> {
  try {
    const doc = new DOMParser().parseFromString(xmlText, 'application/xml')
    const pick = (...tags: string[]) => {
      for (const tag of tags) {
        const el = doc.getElementsByTagName(tag)[0]
        const text = el?.textContent?.trim()
        if (text) return text
      }
      return ''
    }
    const invoiceType = pick('InvoiceTypeName', 'EInvoiceTypeName', 'InvoiceType')
    return {
      invoiceType: invoiceType || '数电发票(XML)',
      category: classifyInvoiceType(invoiceType || '普通发票'),
      invoiceCode: pick('InvoiceCode', 'Fpdm'),
      invoiceNo: pick('InvoiceNumber', 'Fphm', 'EInvoiceNumber'),
      invoiceDate: normDate(pick('IssueTime', 'Kprq', 'InvoiceDate')),
      seller: pick('SellerName', 'XsfMc'),
      buyer: pick('BuyerName', 'GmfMc'),
      amountTax: normMoney(pick('TotalTax-includedAmount', 'Jshj', 'TotalAmountWithTax')),
      amountNoTax: normMoney(pick('TotalAmount', 'Hjje')),
      taxAmount: normMoney(pick('TotalTaxAm', 'Hjse', 'TotalTaxAmount')),
    }
  } catch {
    return {}
  }
}

/** 轻量本机提取：从 PDF 文字层或 XML 原件直接读取发票关键字段（零上传）。 */
export async function extractLocalTicketMeta(
  file: File,
  kind: InvoiceFace['kind'],
  page: number,
): Promise<Partial<TicketMeta>> {
  if (kind === 'xml') {
    return parseXmlInvoice(await file.text())
  }
  if (kind !== 'pdf') return {}
  try {
    const [pdfjs, data] = await Promise.all([import('pdfjs-dist'), file.arrayBuffer()])
    const task = pdfjs.getDocument({ data, verbosity: pdfjs.VerbosityLevel.ERRORS })
    const pdf = await task.promise
    try {
      if (page < 1 || page > pdf.numPages) return {}
      const pdfPage = await pdf.getPage(page)
      const content = await pdfPage.getTextContent()
      const text = content.items
        .map(item => ('str' in item ? item.str : ''))
        .join(' ')
      return parseInvoiceText(text)
    } finally {
      await task.destroy()
    }
  } catch {
    return {}
  }
}

/** 合并本机提取字段、服务端识别清单与用户行内手工编辑值。 */
export function resolveTicketMeta(
  _face: InvoiceFace,
  fileName: string,
  localMeta?: Partial<TicketMeta>,
  serverRow?: InvoiceRow,
  edited?: Partial<TicketMeta>,
): TicketMeta {
  const invoiceType = edited?.invoiceType ?? serverRow?.kind ?? localMeta?.invoiceType ?? ''
  const amountTax = edited?.amountTax ?? (serverRow?.total ? normMoney(serverRow.total) : '') ?? localMeta?.amountTax ?? ''
  const taxAmount = edited?.taxAmount ?? (serverRow?.tax ? normMoney(serverRow.tax) : '') ?? localMeta?.taxAmount ?? ''
  let amountNoTax = edited?.amountNoTax ?? (serverRow?.amount ? normMoney(serverRow.amount) : '') ?? localMeta?.amountNoTax ?? ''
  if (!amountNoTax && amountTax && taxAmount) {
    const total = invoiceCents(amountTax), tax = invoiceCents(taxAmount)
    if (total !== null && tax !== null) amountNoTax = centsAmount(total - tax)
  }
  return {
    invoiceType,
    category: classifyInvoiceType(invoiceType),
    invoiceCode: edited?.invoiceCode ?? serverRow?.code ?? localMeta?.invoiceCode ?? '',
    invoiceNo: edited?.invoiceNo ?? serverRow?.number ?? localMeta?.invoiceNo ?? '',
    invoiceDate: edited?.invoiceDate ?? (serverRow?.date ? normDate(serverRow.date) : '') ?? localMeta?.invoiceDate ?? '',
    seller: edited?.seller ?? serverRow?.seller_name ?? localMeta?.seller ?? '',
    buyer: edited?.buyer ?? serverRow?.buyer_name ?? localMeta?.buyer ?? '',
    amountTax: amountTax || localMeta?.amountTax || '',
    amountNoTax: amountNoTax || localMeta?.amountNoTax || '',
    taxAmount: taxAmount || localMeta?.taxAmount || '',
    fileName,
  }
}

/** 计算逻辑票去重后的金额汇总（同票号多页只计一次，续页金额不重复累加）。 */
export function summarizeLogicalAmounts(
  items: ReadonlyArray<{ face: InvoiceFace; meta: TicketMeta }>,
) {
  const logical = new Map<string, (typeof items)[number]>()
  const detailKeys = new Set<string>()
  for (const item of items) {
    const no = item.meta.invoiceNo.trim()
    const key = no ? `invoice:${no}` : `face:${faceKey(item.face)}`
    const previous = logical.get(key)
    if (!previous) logical.set(key, item)
    else if (invoiceCents(previous.meta.amountTax) === null && invoiceCents(item.meta.amountTax) !== null) {
      detailKeys.add(faceKey(previous.face))
      logical.set(key, item)
    } else detailKeys.add(faceKey(item.face))
  }
  let totalTaxCents = 0n
  let totalNoTaxCents = 0n
  let totalTaxOnlyCents = 0n
  let count = 0

  for (const { meta } of logical.values()) {
    const amt = invoiceCents(meta.amountTax)
    if (amt !== null) {
      totalTaxCents += amt
      count++
    }
    const noTax = invoiceCents(meta.amountNoTax)
    if (noTax !== null) totalNoTaxCents += noTax
    const tax = invoiceCents(meta.taxAmount)
    if (tax !== null) totalTaxOnlyCents += tax
  }

  return {
    detailKeys,
    logicalCount: logical.size,
    amountCount: count,
    totalTax: centsAmount(totalTaxCents),
    totalNoTax: centsAmount(totalNoTaxCents),
    totalTaxOnly: centsAmount(totalTaxOnlyCents),
  }
}

function escapeXml(value: string) {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;')
}

/** 生成标准 Excel SpreadsheetML (.xls) 文件，WPS 与 Excel 均可直接打开且保留票号文本与数值格式。 */
export function buildSummaryExcelBlob(
  columns: ReadonlyArray<{ key: string; label: string; numeric?: boolean }>,
  rows: ReadonlyArray<Record<string, string>>,
  totals: Record<string, string>,
): Blob {
  const headerCells = columns
    .map(col => `<Cell ss:StyleID="hdr"><Data ss:Type="String">${escapeXml(col.label)}</Data></Cell>`)
    .join('')
  const bodyRows = rows.map(row => {
    const cells = columns.map(col => {
      const val = row[col.key] ?? ''
      if (col.numeric && /^-?\d+(\.\d+)?$/.test(val)) {
        return `<Cell ss:StyleID="num"><Data ss:Type="Number">${val}</Data></Cell>`
      }
      return `<Cell><Data ss:Type="String">${escapeXml(val)}</Data></Cell>`
    }).join('')
    return `<Row>${cells}</Row>`
  }).join('')
  const totalCells = columns.map((col, idx) => {
    if (idx === 0) return '<Cell ss:StyleID="tot"><Data ss:Type="String">合计</Data></Cell>'
    const val = totals[col.key] ?? ''
    if (col.numeric && /^-?\d+(\.\d+)?$/.test(val)) {
      return `<Cell ss:StyleID="totnum"><Data ss:Type="Number">${val}</Data></Cell>`
    }
    return `<Cell ss:StyleID="tot"><Data ss:Type="String">${escapeXml(val)}</Data></Cell>`
  }).join('')

  const xml = `<?xml version="1.0" encoding="UTF-8"?>
<?mso-application progid="Excel.Sheet"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"
  xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
  <Styles>
    <Style ss:ID="Default"><Font ss:FontName="Microsoft YaHei" ss:Size="10"/></Style>
    <Style ss:ID="hdr"><Font ss:FontName="Microsoft YaHei" ss:Size="10" ss:Bold="1"/><Interior ss:Color="#EEF4F6" ss:Pattern="Solid"/></Style>
    <Style ss:ID="num"><NumberFormat ss:Format="0.00"/></Style>
    <Style ss:ID="tot"><Font ss:FontName="Microsoft YaHei" ss:Size="10" ss:Bold="1"/><Interior ss:Color="#F7F9FA" ss:Pattern="Solid"/></Style>
    <Style ss:ID="totnum"><Font ss:FontName="Microsoft YaHei" ss:Size="10" ss:Bold="1"/><Interior ss:Color="#F7F9FA" ss:Pattern="Solid"/><NumberFormat ss:Format="0.00"/></Style>
  </Styles>
  <Worksheet ss:Name="票据汇总">
    <Table>
      <Row>${headerCells}</Row>
      ${bodyRows}
      <Row>${totalCells}</Row>
    </Table>
  </Worksheet>
</Workbook>`
  return new Blob([xml], { type: 'application/vnd.ms-excel;charset=utf-8' })
}
