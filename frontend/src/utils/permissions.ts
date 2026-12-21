import type { Router } from 'vue-router'

// 权限点（V31-U5F-07）：与 backend/app/security/permissions.py 一致；界面按权限点显示菜单、分页与分区。
// 后端每个接口仍会再校验，这里只决定显示什么。
export type Perm =
  | 'use.review' | 'use.bid' | 'use.assistant' | 'use.meeting' | 'use.translate' | 'use.export' | 'use.invoice_batch' | 'use.invoice_folder' | 'use.templates' | 'use.kb'
  | 'content.requirements' | 'content.templates' | 'content.kb' | 'content.terms' | 'content.laws' | 'content.bid_categories' | 'content.invoice_audit_view' | 'content.invoice_audit'
  | 'redaction.names' | 'redaction.words' | 'redaction.parties'
  | 'sys.accounts' | 'sys.models' | 'sys.data' | 'sys.audit' | 'sys.lawsync' | 'sys.invoice_oa' | 'sys.ops'

/** 设置页分页：perms 为空表示所有人可见；否则持有任一权限点即可见。顺序即导航顺序。 */
export const SETTING_TABS: { name: string; label: string; search?: string; perms: Perm[] }[] = [
  { name: 'personal', label: '个人', search: '个人（外观、修改密码、登录设备）', perms: [] },
  { name: 'users', label: '账号', perms: ['sys.accounts'] },
  { name: 'roles', label: '角色', search: '角色与权限', perms: ['sys.accounts'] },
  { name: 'model', label: '模型', perms: ['sys.models'] },
  { name: 'requirements', label: '审核要求', perms: ['content.requirements'] },
  { name: 'laws', label: '法规库', perms: ['sys.lawsync'] },
  { name: 'templates', label: '公司范本', perms: ['use.templates', 'content.templates'] },
  { name: 'knowledge', label: '知识库', perms: ['use.kb', 'content.kb'] },
  { name: 'bid-categories', label: '标书分类', perms: ['content.bid_categories'] },
  { name: 'redaction', label: '脱敏', perms: ['redaction.names', 'redaction.words', 'redaction.parties', 'content.terms'] },
  { name: 'data', label: '数据', perms: ['sys.data', 'sys.audit'] },
  { name: 'invoice-oa', label: '发票与 OA', search: '发票与 OA（只读连接、报销模板、分步诊断）', perms: ['sys.invoice_oa'] },
  { name: 'ops', label: '系统运维', search: '系统运维（运行状态、服务状态、模型校验、缓存清理、管理员通知）', perms: ['sys.ops', 'sys.data'] },
  { name: 'online-users', label: '在线人员', search: '在线人员（在线监控、Web、Windows 客户端、强制下线）', perms: ['sys.accounts'] },
  { name: 'usage', label: '使用统计', search: '使用统计（任务量、Token、费用、图表排行）', perms: ['sys.data', 'sys.audit'] },
  { name: 'feedback', label: '用户反馈', search: '用户反馈（BUG 反馈、功能需求、截图查看）', perms: ['sys.ops'] },
  { name: 'release-notes', label: '版本更新', search: '版本更新（更新记录、当前服务器版本）', perms: [] },
]

// 发票管家仍只有一个侧栏入口。核验沿用本人发票夹权限；只读审计不授予文件上传权。
export const batchPage = { path: '/invoice', label: '发票管家', tab: '批量识别与打印', perms: ['use.invoice_batch'] } as const
export const quickCheckPage = { path: '/invoice/quick-check', label: '发票报销核验', perms: ['use.invoice_folder'] } as const
export const folderPage = { path: '/invoice/folder', label: '企业发票夹', perms: ['use.invoice_folder', 'content.invoice_audit_view', 'content.invoice_audit'] } as const
export const invoicePerms = [...batchPage.perms, ...folderPage.perms]

export const homeLabels = {
  '/assistant': '工作台', '/review': '文件审核', '/bid': '标书初审', '/meeting': '会议纪要',
  [quickCheckPage.path]: quickCheckPage.label, [folderPage.path]: folderPage.label, [batchPage.path]: batchPage.label, '/translate': '翻译',
}

type Can = (...p: Perm[]) => boolean
export function homeFor(can: Can): keyof typeof homeLabels {
  if (can('use.assistant')) return '/assistant'
  if (can('use.review')) return '/review'
  if (can('use.bid')) return '/bid'
  if (can('use.meeting')) return '/meeting'
  if (can(...quickCheckPage.perms)) return quickCheckPage.path
  if (can(...folderPage.perms)) return folderPage.path
  // 导出也是其他岗位的通用权限，不覆盖翻译岗位；本地翻译仍向所有人开放。
  if (can(...batchPage.perms) && !can('use.translate')) return batchPage.path
  return '/translate'
}

// 登录、已登录重入和改密共用。只保留真实站内路由，权限仍由全局守卫按新账号复核。
export function loginTarget(router: Router, redirect: unknown, can: Can): string {
  if (typeof redirect === 'string' && redirect.startsWith('/') && !redirect.startsWith('//') && !redirect.includes('\\')) {
    const target = router.resolve(redirect)
    if (target.name !== 'not-found' && !target.meta.public) return target.fullPath
  }
  return homeFor(can)
}
