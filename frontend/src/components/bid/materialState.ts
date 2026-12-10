import type { BidFile } from '@/api/bid'

/** 文件解析记录、项目作业与原件保留是三个事实；不从全项目 busy 推断逐文件进度。 */
export function fileReadState(file: BidFile) {
  if (file.state === 'failed') return file.needs_password && !file.original_deleted
    ? { key: 'password', label: '需要密码', tone: 'warn' } as const
    : { key: 'failed', label: '解析失败', tone: 'warn' } as const
  if (file.state === 'done') return { key: 'done', label: '已解析', tone: 'ok' } as const
  if (file.state === 'waiting' && !file.original_deleted)
    return { key: 'waiting', label: '待解析', tone: 'idle' } as const
  return { key: 'unknown', label: '状态待核实', tone: 'idle' } as const
}
