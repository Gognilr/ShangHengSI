import { http } from './http'

export interface PreviewNode {
  loc: string
  kind: string
  part: string
  /** 解密后的原文；保留期清理后为 null。 */
  text: string | null
  t_start_ms?: number | null
  t_end_ms?: number | null
  speaker?: number | null
  low_conf_spans?: number[][] | null
  /** 仅助手逐字稿提供；与实际外发的发言人写法一致。 */
  speaker_code?: string | null
  clause_no: string | null
  page: number | null
  /** [x0, top, x1, bottom]；PDF 为 PDF 点，图片为原图像素，原点在左上角。 */
  bbox: number[] | null
  sheet: string | null
  cell_ref: string | null
  ocr_conf: number | null
  ocr_corrected?: boolean
  ocr_editable?: boolean
  parent_loc: string | null
}

export interface PreviewNodes {
  text_available: boolean
  items: PreviewNode[]
  material_version?: number
  docx_grid?: { version: number; tables: DocxGridTable[] } | null
  docx_grid_notices?: string[]
}

export interface DocxGridCell {
  loc: string
  row: number
  column: number
  col_span: number
  row_span: number
  merge_master_loc: string | null
}

export interface DocxGridTable {
  loc: string
  parent_loc: string | null
  column_count: number
  rows: { row: number; grid_before: number; grid_after: number; cells: DocxGridCell[] }[]
}

export interface OcrCorrection { text: string; expected_material_version: number }

export const previewApi = {
  correctOcr: (id: string, fid: string, loc: string, body: OcrCorrection) =>
    http.patch<{ material_version: number }>(`/tasks/${id}/files/${fid}/ocr/${encodeURIComponent(loc)}`, body),
  nodes: (taskId: string, fileId: string) =>
    http.get<PreviewNodes>(`/tasks/${taskId}/files/${fileId}/nodes`),
  reparse: (taskId: string) => http.post<{ id: string }>(`/tasks/${taskId}/reparse`),
  /** 原件字节（仅 PDF、JPG、PNG）；先取 Blob，不把地址直接交给 pdfjs 或 img。 */
  raw: (taskId: string, fileId: string) => http.getBlob(`/tasks/${taskId}/files/${fileId}/raw`),
}
