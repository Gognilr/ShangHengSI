/**
 * 仅提供复用的发票排版组件所需的类型声明，绝不引入主站发票后端接口代码。
 */
export interface InvoiceRowSource {
  source_id: string
  page: number | null
}

export interface InvoiceRow {
  seq: number
  hints: string[]
  kind?: string
  code?: string
  number?: string
  date?: string
  seller_name?: string
  buyer_name?: string
  amount?: string
  tax?: string
  total?: string
  sources?: InvoiceRowSource[]
}
