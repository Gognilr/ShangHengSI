// 使用生产构建的两个实际路由。仅合成同源响应，不启动后端、外网、模型或真实文档。
const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const fs = require('node:fs')
const { chromium } = require('playwright-core')
const origin = 'https://law-evidence.invalid', dist = path.resolve(__dirname, '../dist')
const stamp = '2026-12-17T02:00:00Z'
const title = '示例设备交付条例'
const second = '示例大型成套设备跨地区联合交付与验收资料移送及技术服务管理办法'
const historical = '供货人应在十日内交付清单。'
const changed = '这段新正文不能冒充审查时依据。'
const quote = '供货人应在三日内交付清单。'
const identity = { law_id: 51, seq: 12, article_id: 112, fingerprint: 'a'.repeat(64), title,
  article_no: '第十二条', published_on: '2025-03-01', effective_on: '2025-06-01', status_at_check: 'valid' }
const check = { ...identity, origin: 'sent_ref', snapshot_index: 0, field: 'basis', ordinal: 1,
  version_match: 'unique', article_match: 'found', quote_match: 'different', flags: ['applicability_unchecked'], opinion_quote: quote }
const supplement = { ...identity, law_id: 80, article_id: 301, seq: 5, title: second, article_no: '第五条', fingerprint: 'b'.repeat(64) }
const extra = { ...supplement, field: 'problem', ordinal: 1, origin: 'local_lookup', local_index: 0,
  version_match: 'unique', article_match: 'found', quote_match: 'absent', flags: ['applicability_unchecked'] }
const unbound = { field: 'law_refs', ordinal: 2, origin: 'unbound', ref: 'LAW99', flags: ['unknown_ref', 'applicability_unchecked'],
  version_match: 'uncertain', article_match: 'unchecked', quote_match: 'absent' }
const law = { id: 51, title, status: 'valid', category: '行政法规', source: 'import',
  published_on: identity.published_on, effective_on: identity.effective_on, has_fulltext: true }
const doc = { id: 'doc', seq: 1, original_name: '示例设备供货合同.docx', ext: 'docx', is_main: true,
  annotatable: true, parse_state: 'done', storage_mode: 'server', warnings: [], doc_type: 'contract' }
const task = { id: 'sample', title: '示例设备供货合同', policy: 'ai', status: 'reviewed', stance: 'purchase',
  files: [doc], latest_run: { id: 'round', run_no: 1, status: 'completed' } }
const clauses = ['双方就设备交付事宜达成以下约定。', '供货清单于到货后一个月内提供。', '交付文件应加盖公章。']
function run(granted) {
  const common = { severity: 'medium', category: 'legal', handling_status: 'pending', source: 'model', marks: {}, unresolved: 0,
    law_refs: [{ ...identity, text: historical }], locs: ['F1-P2'], quote_excerpt: clauses[1], location: '第 2 段' }
  const findings = [
    { ...common, id: 'a', seq: 1, law_unverified: true, title: '交付期限与引用依据不符', cite_status: 'verified',
      problem: '请同时核对《' + second + '》第五条的材料要求。', basis: '《' + title + '》第十二条：“' + quote + '”',
      suggestion: '核对适用时间后再确定交付期限。',
      law_verification: { schema: 1, checked_at: stamp, items: [extra, check, unbound],
        local_refs: granted ? [{ ...supplement, text: '仅供有权查阅者阅读的补查原文。' }] : [], sources: ['law'] } },
    { ...common, id: 'b', seq: 2, law_unverified: false, title: '补充交付清单', cite_status: 'unverified', quote_excerpt: null,
      problem: '原文件未明确约定清单内容。', basis: '《' + title + '》第十二条：“' + historical + '”',
      law_verification: { schema: 1, checked_at: stamp, items: [{ ...check, quote_match: 'equal', opinion_quote: historical }],
        local_refs: [], sources: ['law'] } },
  ]
  return { ...task.latest_run, task_id: task.id, started_at: stamp, queued_at: stamp, finished_at: stamp,
    model_label: '虚构样本', model_name: 'mock', findings, requirement_results: [], file_ids: [doc.id], scope: 'full' }
}
// 审查时发了第一条，意见写第三条；相似意见的另一段文字没有重复入库。
function boundaryCases() {
  const first = { ...identity, seq: 1, article_id: 101, article_no: '第一条', text: '供货人应支付违约金10,000元。' }
  const third = { ...identity, seq: 3, article_id: 103, article_no: '第三条', fingerprint: '3'.repeat(64) }
  const actual = { ...third, text: '供货人不得转让合同。' }
  const item = { ...third, field: 'basis', ordinal: 1, origin: 'local_lookup', local_index: 0,
    version_match: 'unique', article_match: 'found', quote_match: 'equal', opinion_quote: actual.text, flags: ['applicability_unchecked'] }
  const candidate = { ...first, text: undefined, field: 'law_refs', ordinal: 1, origin: 'sent_ref', snapshot_index: 0,
    version_match: 'unique', article_match: 'found', quote_match: 'absent', flags: ['applicability_unchecked', 'candidate_only'] }
  const evidence = (...items) => ({ schema: 1, checked_at: stamp, items, local_refs: [actual], sources: ['law'] })
  const common = { ...run(true).findings[0], title: '转让限制需核对', problem: '请核对合同转让条件。', suggestion: null,
    basis: '《' + title + '》第三条：“' + actual.text + '”', law_refs: [first] }
  return [
    { ...common, id: 'merged', seq: 1, law_refs: [],
      law_verification: evidence(item, { ...item, quote_match: 'different', opinion_quote: undefined, detached: true }) },
    { ...common, id: 'conflict', seq: 2, title: '引用条号与候选不一致',
      law_verification: evidence(...[item, candidate].map(x => ({ ...x, flags: [...x.flags, 'source_conflict'] }))) },
    { ...common, id: 'only', seq: 3, title: '未写明具体条款', basis: '参见 [LAW1]', law_verification: evidence(candidate) },
    { ...common, id: 'mixed', seq: 4, title: '核对转让约定', law_refs: [first, actual],
      law_verification: evidence(candidate, { ...item, origin: 'sent_ref', local_index: undefined, snapshot_index: 1 }) },
    { ...common, id: 'old', seq: 5, title: '历史记录', basis: '旧意见描述。', law_verification: null },
  ]
}
const timedRule = '供货人应自收到验收通知之日起十日内提交A𠮷清单。'
const timedContract = timedRule.replace('十日', '十五日')
const exception = '当事人另有约定的除外。'
const span = (text, piece) => [Array.from(text.slice(0, text.indexOf(piece))).length,
  Array.from(text.slice(0, text.indexOf(piece)) + piece).length]
function conditionCases(granted) {
  const [base] = run(granted).findings
  const law = { ...identity, article_no: '第三条', seq: 3, article_id: 103, text: timedRule }
  const excepted = { ...law, article_no: '第四条', seq: 4, article_id: 104, fingerprint: '4'.repeat(64),
    text: timedRule + '\n' + exception }
  const candidate = { ...law, article_no: '第一条', seq: 1, article_id: 101, fingerprint: '1'.repeat(64), text: '候选不作依据。' }
  const lawItem = (row, index) => ({ ...check, ...row, text: undefined, snapshot_index: index, quote_match: 'equal',
    opinion_quote: timedRule })
  const dims = [
    ['subject', 'same', '供货人', '供货人'], ['matter', 'same', '提交A𠮷清单', '提交A𠮷清单'],
    ['direction', 'same', '应', '应'], ['start', 'same', '自收到验收通知之日起', '自收到验收通知之日起'],
    ['deadline', 'different', '十五日内', '十日内'],
  ].map(([key, relation, contract, law]) => ({ key, relation, contract_span: span(timedContract, contract),
    law_span: span(timedRule, law) }))
  // 验收机可使用导出用例保存的真实 API 记录替换此条，路由仍全部隔离。
  const replay = process.env.LAW_L06_REPLAY && JSON.parse(fs.readFileSync(process.env.LAW_L06_REPLAY, 'utf8'))
  const review = replay ? { ...replay.timed, id: 'timed', seq: 1, locs: ['F1-P2'] } : {
    ...base, id: 'timed', seq: 1, title: '核对交付时限', law_unverified: true, quote_excerpt: timedContract,
    law_refs: [candidate, law], basis: '《' + title + '》第三条：“' + timedRule + '”',
    law_verification: { schema: 1, checked_at: stamp, sources: ['law'], local_refs: [],
      items: [{ ...lawItem(candidate, 0), field: 'law_refs', quote_match: 'absent', opinion_quote: undefined,
        flags: ['candidate_only', 'applicability_unchecked'] }, lawItem(law, 1)] },
    condition_checks: [{ evidence_index: 1, status: 'different', reasons: ['deadline'], dimensions: dims,
      contract_span: span(timedContract, timedContract), law_span: span(timedRule, timedRule) }],
  }
  return [
    review,
    replay ? { ...replay.excepted, id: 'excepted', seq: 2, locs: ['F1-P2'] } : { ...base, id: 'excepted', seq: 2, title: '核对例外约定', law_unverified: false, quote_excerpt: timedContract,
      law_refs: [excepted], basis: '《' + title + '》第四条：“' + timedRule + '”',
      law_verification: { schema: 1, checked_at: stamp, items: [lawItem(excepted, 0)], local_refs: [], sources: ['law'] },
      condition_checks: [{ evidence_index: 0, status: 'pending', reasons: ['exception', 'law_excerpt'],
        dimensions: [{ key: 'exception', relation: 'pending', law_span: span(excepted.text, exception), contract_span: null }],
        contract_span: span(timedContract, timedContract), law_span: span(excepted.text, excepted.text) }] },
    { ...base, id: 'incomplete', seq: 3, title: '核对原句来源', quote_excerpt: null, law_refs: [law],
      law_verification: { schema: 1, checked_at: stamp, items: [lawItem(law, 0)], local_refs: [], sources: ['law'] },
      condition_checks: [{ evidence_index: 0, status: 'pending', reasons: ['contract_source'], dimensions: [],
        contract_span: null, law_span: span(timedRule, timedRule) }] },
  ]
}
async function shot(page, name) {
  if (!process.env.LAW_PROOF_DIR) return
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({ path: path.join(process.env.LAW_PROOF_DIR, (name.startsWith('conditions-') ? 'V39-L-06-' : 'V39-L-05-') + name + '.png'), animations: 'disabled' })
}

test('问题卡与法规库：双向独立、同版精确定位、变化拒绝替换、无权限保留原快照', async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    for (const [width, height, shell] of [[1280, 720, 'light'], [1440, 900, 'night']]) {
      const page = await browser.newPage({ viewport: { width, height }, serviceWorkers: 'block', reducedMotion: 'reduce' })
      page.setDefaultTimeout(7500)
      const unexpected = [], reads = []
      let granted = true, state = 'same'
      page.on('pageerror', e => unexpected.push(e.message))
      await page.addInitScript(shell => {
        localStorage.setItem('si.appearance', JSON.stringify({ shell, fs: 'md', fx: 'off' }))
        localStorage.setItem('si.review.railWidth', '470')
      }, shell)
      await page.route('**/*', route => {
        const req = route.request(), url = new URL(req.url())
        if (url.origin !== origin || req.method() !== 'GET') { unexpected.push(req.method()); return route.abort() }
        if (!url.pathname.startsWith('/api/v1/')) {
          const f = path.resolve(dist, req.resourceType() === 'document' ? 'index.html' : '.' + decodeURIComponent(url.pathname))
          return f.startsWith(dist + path.sep) && fs.existsSync(f) ? route.fulfill({ path: f }) : route.fulfill({ status: 404 })
        }
        const p = url.pathname.slice('/api/v1'.length)
        let json = { items: [] }
        if (p === '/auth/me') json = { user: { id: 'fixture', username: 'fixture', display_name: '验收样例', roles: [],
          permissions: ['use.review', granted ? 'content.laws' : 'sys.lawsync'], must_change_password: false },
          alerts: [], csrf_token: 'fictional', version: '3.9' }
        else if (p === '/auth/announcements/next' || p.endsWith('/runs/outbound-block')) json = null
        else if (p === '/tasks/sample') json = task
        else if (p.endsWith('/runs')) json = { items: [task.latest_run] }
        else if (p === '/runs/round') json = state === 'boundary' ? { ...run(true), findings: boundaryCases() }
          : state === 'conditions' ? { ...run(granted), findings: conditionCases(granted) } : run(granted)
        else if (p.endsWith('/nodes')) json = { text_available: true, items: (state === 'conditions' ? [clauses[0], timedContract, clauses[2]] : clauses).map((text, i) => ({
          loc: 'F1-P' + (i + 1), kind: 'paragraph', part: 'body', ord: i + 1, text, page: 1 })) }
        else if (p.endsWith('/redaction')) json = { summary: {}, items: [], suspects: [] }
        else if (p.endsWith('/chat')) json = { available: true, items: [] }
        else if (p === '/admin/laws') json = { items: [], total: 0, counts: {} } // 定位对象不在列表第一页
        else if (p.endsWith('/fulltext')) {
          reads.push(p + url.search)
          if (state === 'empty') return route.fulfill({ json: { law, target: null, articles: [] } })
          if (state === 'denied') return route.fulfill({ status: 403, json: { code: 'FORBIDDEN', message: '无权查阅' } })
          if (state === 'deleted') return route.fulfill({ status: 404, json: { code: 'NOT_FOUND', message: '版本已删除' } })
          const replaced = state === 'changed'
          const articles = [2, 4, 6, 8, 10, 12, 14].map(seq => ({ seq, text: seq === 12
            ? '第十二条　' + (replaced ? changed : historical) : '第' + seq + '条　示例设备的清单资料另行约定。' }))
          json = { law, target: { ...identity, fingerprint: replaced ? 'c'.repeat(64) : identity.fingerprint }, articles }
        }
        return route.fulfill({ json })
      })
      const route = origin + '/review/sample'
      const card = page.locator('[data-finding="a"]')
      const open = async () => {
        await page.goto(route)
        await card.waitFor()
        if (!await card.locator('.selected').count()) await card.locator('.head').click()
        await card.getByRole('button', { name: /法规引用 3/ }).press('Enter')
      }
      await open()
      assert.equal(await page.evaluate(() => document.documentElement.dataset.shell), shell)
      const first = card.locator('.entry').first()
      await first.getByText('引文不一致', { exact: true }).waitFor()
      await card.getByText('文件原文定位 · 引用已校验', { exact: true }).waitFor()
      await card.getByText('引用编号未绑定', { exact: true }).waitFor()
      assert.match(await first.innerText(), /三日内交付清单/)
      assert.match(await first.innerText(), /十日内交付清单/)
      assert.deepEqual(reads, [])
      assert.ok(await card.locator('.law-evidence').evaluate(el => el.scrollWidth <= el.clientWidth + 1))
      await card.locator('.law-evidence .summary').evaluate(el => el.scrollIntoView({ block: 'start' }))
      await shot(page, shell + '-' + width)
      const button = first.getByRole('button', { name: '定位同版条文' })
      const drawer = page.getByRole('dialog')
      for (state of shell === 'light' ? ['same', 'changed', 'empty', 'deleted', 'denied'] : ['same']) {
        await button.focus()
        const previous = await button.evaluate(el => el.getBoundingClientRect().top)
        await button.press('Enter')
        await drawer.waitFor()
        if (state === 'same') {
          await drawer.locator('p.target[data-seq="12"]').waitFor()
          assert.match(await drawer.locator('p.target').innerText(), /十日内交付/)
          await drawer.getByText('已定位到审查时的同版条文 · 第 12 段').waitFor()
          if (shell === 'night') await shot(page, 'location-night')
          await drawer.getByRole('textbox', { name: '搜索法规全文' }).fill('清单')
          await drawer.getByRole('button', { name: '下一处' }).click()
          await drawer.getByText('2 / 7', { exact: true }).waitFor()
          await drawer.getByRole('button', { name: '上一处' }).click()
          await drawer.getByText('1 / 7', { exact: true }).waitFor()
        } else {
          await drawer.getByText({ changed: /库中版本已变化/, empty: /此版本仅剩目录/, deleted: /此版本已删除/, denied: /没有查阅/ }[state]).waitFor()
          assert.equal(await drawer.locator('.reader-text').count(), 0)
          assert.equal(await drawer.getByText(changed).count(), 0)
          if (state === 'changed') await shot(page, 'history-changed')
          assert.match(await first.innerText(), /十日内交付清单/)
        }
        await page.keyboard.press('Escape')
        await drawer.waitFor({ state: 'hidden' })
        await page.waitForFunction(() => document.activeElement?.classList.contains('locate'))
        assert.equal(page.url(), route)
        assert.ok(Math.abs((await button.evaluate(el => el.getBoundingClientRect().top)) - previous) <= 2)
      }
      const other = page.locator('[data-finding="b"]')
      await other.locator('.head').click()
      await other.getByRole('button', { name: /法规引用 1/ }).click()
      await other.getByText('引文字句相符', { exact: true }).waitFor()
      await other.getByText('文件原文定位 · 待核实', { exact: true }).waitFor()
      state = 'changed'
      await page.goto(origin + '/laws?lawId=51&seq=12')
      await drawer.getByText('当前库版本 · 第 12 段').waitFor()
      assert.match(await drawer.locator('p.target').innerText(), /新正文/)
      assert.ok(reads.every(url => url === '/admin/laws/51/fulltext?seq=12'))
      const before = reads.length
      granted = false
      await open()
      await card.getByText('没有查阅法规原文的权限。').waitFor()
      assert.equal(await card.getByRole('button', { name: '定位同版条文' }).count(), 0)
      assert.match(await first.innerText(), /十日内交付清单/)
      assert.equal(reads.length, before)
      // 在同一生产构建复核 R2/R4 的折叠摘要、明细归属和警告，不能由候选数组顺序决定。
      granted = true
      state = 'boundary'
      await page.goto(route)
      const row = id => page.locator('[data-finding="' + id + '"]')
      const expand = async id => {
        const current = row(id)
        if (!await current.locator('.selected').count()) await current.locator('.head').click()
        await current.locator('.law-evidence .summary').press('Enter')
        await current.locator('.entry').first().waitFor()
        return current
      }
      await row('merged').waitFor()
      const merged = await expand('merged')
      const folded = await Promise.all(['conflict', 'only', 'mixed', 'old'].map(id => row(id).locator('.head .cat').innerText()))
      const group = '来自合并前的另一条意见，当前文字无法对应'
      const mergedText = await merged.locator('.checks').innerText()
      await merged.locator('.law-evidence .summary').evaluate(el => el.scrollIntoView({ block: 'start' }))
      await shot(page, 'merged-' + shell)
      assert.deepEqual({
        retainedFirst: mergedText.includes('引文字句相符') && mergedText.indexOf('引文字句相符') < mergedText.indexOf(group),
        separateRisk: mergedText.includes(group) && mergedText.indexOf(group) < mergedText.indexOf('引文不一致'),
        conflict: folded[0].includes('引用来源待核对'), only: folded[1].includes('仅有参考候选'),
        mixed: folded[2].includes('第三条'), old: folded[3].includes('旧记录未保存核验信息'),
        inferred: folded.some(line => line.includes('第一条')),
      }, { retainedFirst: true, separateRisk: true, conflict: true, only: true, mixed: true, old: true, inferred: false })
      assert.equal(await merged.locator('.sample').count(), 1)
      assert.match(await merged.locator('.summary').innerText(), /合并/)
      const conflict = await expand('conflict')
      assert.match(await merged.locator('.head .cat').innerText(), /另有合并前的核验记录/)
      const detail = await conflict.locator('.law-evidence').innerText()
      assert.match(detail, /引用来源待核对/)
      assert.match(detail, /意见引用[\s\S]*第三条/)
      assert.match(detail, /已发参考候选[\s\S]*第一条/)
      assert.doesNotMatch(detail, /依据[： ]*《示例设备交付条例》第一条/)
      assert.ok(await conflict.locator('.law-evidence').evaluate(el => el.scrollWidth <= el.clientWidth + 1))
      await conflict.locator('.law-evidence .summary').evaluate(el => el.scrollIntoView({ block: 'start' }))
      await shot(page, 'conflict-' + shell)
      await shot(page, 'conditions-conflict-' + shell)
      assert.equal(await conflict.locator('.law-conditions').count(), 0)
      const only = await expand('only')
      assert.match(await only.locator('.summary').innerText(), /仅有参考候选/)
      assert.match(await only.locator('.basis').innerText(), /意见原文：参见 \[LAW1\]/)
      assert.doesNotMatch(await only.locator('.body').innerText(), /依据：|审查时依据|意见引用/)
      await row('old').locator('.head').click()
      await row('old').getByText('旧记录未保存核验信息').waitFor()
      assert.match(await row('old').locator('.basis').innerText(), /意见原文：旧意见描述。/)
      assert.doesNotMatch(await row('old').locator('.body').innerText(), /依据：《|意见引用/)
      state = 'conditions'
      // 维护权限不新增法规库定位，仍可比较本人原先已发的条文。
      granted = shell === 'light'
      await page.goto(route)
      await row('timed').waitFor()
      const timed = await expand('timed')
      const cardSection = timed.locator('.law-conditions')
      assert.equal(await cardSection.count(), 1, '明确引用才显示一处条件核对')
      assert.equal(await timed.locator('.entry').filter({ hasText: '已发参考候选' }).locator('.law-conditions').count(), 0)
      const summary = cardSection.locator('summary')
      await summary.getByText('期限表述不同', { exact: true }).waitFor()
      assert.equal(await cardSection.locator('.condition-body').isVisible(), false)
      await summary.press('Enter')
      await cardSection.getByText('合同原句', { exact: true }).waitFor()
      assert.equal(await cardSection.getByText(timedContract, { exact: true }).count(), 1)
      assert.equal(await cardSection.getByText(timedRule, { exact: true }).count(), 1)
      assert.match(await cardSection.locator('.dimensions').innerText(), /A𠮷清单/)
      assert.match(await cardSection.innerText(), /十五日内[\s\S]*十日内[\s\S]*适用性须人工判断/)
      assert.doesNotMatch(await cardSection.innerText(), /超期|违法|合规|无风险/)
      assert.equal(await cardSection.locator('..').getByRole('button', { name: '定位同版条文' }).count(), granted ? 1 : 0)
      assert.ok(await cardSection.evaluate(el => el.scrollWidth <= el.clientWidth + 1))
      await summary.evaluate(el => el.scrollIntoView({ block: 'start' }))
      await shot(page, 'conditions-deadline-' + shell)
      const risk = await expand('excepted')
      const riskSummary = risk.locator('.law-conditions summary')
      await riskSummary.getByText('条文或合同含适用前提或例外', { exact: true }).waitFor()
      await riskSummary.press('Space')
      await risk.locator('.law-conditions .dimensions').getByText('条文 ' + exception, { exact: true }).waitFor()
      assert.doesNotMatch(await risk.locator('.law-conditions').innerText(), /期限表述不同|所列文字一致/)
      await riskSummary.evaluate(el => el.scrollIntoView({ block: 'start' }))
      await shot(page, 'conditions-exception-' + shell)
      const incomplete = await expand('incomplete')
      await incomplete.locator('.law-conditions summary').getByText('合同原句不足，请定位原文', { exact: true }).waitFor()
      await incomplete.locator('.law-conditions summary').press('Enter')
      assert.equal(await incomplete.locator('.law-conditions').getByText('合同原句', { exact: true }).count(), 0)
      assert.equal(reads.length, before)
      assert.deepEqual(unexpected, [])
      await page.close()
    }
  } finally { await browser.close() }
})
