/** OFD 和数电 XML 只读取文档内容，拒绝 DTD 与实体声明。 */
export function parseXml(text: string): XMLDocument {
  if (/<!\s*(DOCTYPE|ENTITY)\b/i.test(text)) throw new Error('票据 XML 不允许 DTD 或实体声明')
  const doc = new DOMParser().parseFromString(text, 'application/xml')
  if (doc.getElementsByTagName('parsererror').length) throw new Error('票据 XML 无法读取')
  return doc
}

export function readInvoiceXml(text: string): [string, string][] {
  const root = parseXml(text).documentElement
  if (root.localName !== 'EInvoice') throw new Error('无法读取数电票 XML')
  const fields = (name: string) => Array.from(root.getElementsByTagNameNS('*', name))
    .map(node => node.textContent?.trim() ?? '').filter(Boolean)
  const first = (name: string) => fields(name)[0] ?? ''
  return [
    ['发票号码', first('InvoiceNumber')],
    ['开票日期', first('IssueTime').split('T')[0]],
    ['购买方', first('BuyerName')],
    ['购买方税号', first('BuyerIdNum')],
    ['销售方', first('SellerName')],
    ['销售方税号', first('SellerIdNum')],
    ['项目名称', fields('ItemName').join('、')],
    ['不含税金额', first('TotalAmWithoutTax')],
    ['税额', first('TotalTaxAm')],
    ['价税合计', first('TotalTax-includedAmount') || first('TotalTaxIncludedAmount')],
    ['备注', fields('Remark').join(' ')],
  ]
}
