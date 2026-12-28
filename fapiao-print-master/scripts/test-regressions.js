// Node 22+；使用本机 Chrome / Edge 的无头模式，不依赖 npm 测试库。
// TICKETCHAN_TEST_BROWSER 可指定 Chromium 可执行文件。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { spawn } = require('node:child_process');

const root = path.resolve(__dirname, '..');
const candidates = [process.env.TICKETCHAN_TEST_BROWSER,
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'];
const executable = candidates.find(p => p && fs.existsSync(p));
if (!executable) throw new Error('找不到 Chrome / Edge，请设置 TICKETCHAN_TEST_BROWSER');

const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'ticketchan-regression-'));
const browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run',
  '--no-default-browser-check', '--remote-debugging-port=0', '--user-data-dir=' + profile,
  pathToFileURL(path.join(root, 'src/index.html')).href], { windowsHide: true, stdio: 'ignore' });
let socket;
let checks = 0;
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function run() {
  let port;
  for (let i = 0; i < 100; i++) {
    try { port = Number(fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]); } catch {}
    if (port) break;
    await delay(100);
  }
  assert.ok(port, '浏览器调试端口未启动');
  const tabs = await (await fetch('http://127.0.0.1:' + port + '/json')).json();
  socket = new WebSocket(tabs.find(t => t.type === 'page').webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let sequence = 0;
  const pending = new Map();
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (!message.id) return;
    const item = pending.get(message.id);
    pending.delete(message.id);
    message.error ? item.reject(message.error) : item.resolve(message.result);
  };
  function cdp(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++sequence;
      pending.set(id, { resolve, reject });
      socket.send(JSON.stringify({ id, method, params }));
    });
  }
  // Chromium 可以在回复 Browser.close 之前关闭调试连接，不能因此吞掉通过计数。
  function closeBrowser() {
    const closed = new Promise(resolve => socket.addEventListener('close', resolve, { once: true }));
    return Promise.race([cdp('Browser.close'), closed]);
  }
  async function evaluate(fn, ...args) {
    const result = await cdp('Runtime.evaluate', {
      expression: '(' + fn.toString() + ')(...' + JSON.stringify(args) + ')',
      returnByValue: true, awaitPromise: true,
    });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
  }
  function equal(actual, expected, label) { assert.deepEqual(actual, expected, label); checks++; }
  await cdp('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: 1, mobile: false });
  for (let i = 0; i < 100; i++) {
    if (await evaluate(() => document.readyState === 'complete' && typeof getSettings === 'function')) break;
    await delay(100);
  }

  if (process.argv.includes('--groups')) {
    const result = await evaluate(async () => {
      const el = id => document.getElementById(id);
      const host = el('autoGroupWorkspace');
      const fileList = el('fileList');
      const visibleItems = () => Array.from(fileList.querySelectorAll('.file-item')).filter(node => getComputedStyle(node).display !== 'none');
      const rows = () => visibleItems().map(row => row.textContent);
      const control = id => host.querySelector('[data-focus="' + id + '"]') ||
        fileList.querySelector('[data-focus="' + id + '"]');
      const call = id => control(id).click();
      const paper = value => {
        const control = host.querySelector('select[data-focus="paper"]');
        control.value = value; control.dispatchEvent(new Event('change'));
      };
      const clickOutput = key => el('groupActions').querySelector('[data-output-focus="' + key + '"]').click();
      const outputReady = async () => {
        for (let i = 0; i < 30 && groupView?.busy; i++) await nextFrame();
      };
      const sample = (w, h, text) => {
        const canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, w, h);
        ctx.fillStyle = '#284036'; ctx.font = '16px sans-serif'; ctx.fillText(text, 15, 32);
        ctx.strokeStyle = '#526b61'; ctx.strokeRect(13, 50, w - 26, h - 64);
        for (let y = 73; y < h - 20; y += 20) {
          ctx.beginPath(); ctx.moveTo(13, y); ctx.lineTo(w - 13, y); ctx.stroke();
        }
        return canvas.toDataURL();
      };
      const files = [
        { path: '虚构目录一/票据.pdf', name: '票据.pdf', ext: 'pdf', dims: [[210, 297], [210, 297]] },
        { path: '虚构目录二/票据.pdf', name: '票据.pdf', ext: 'pdf', dims: [[210, 297]] },
        { path: '旋转来源.pdf', name: '旋转来源.pdf', ext: 'pdf', dims: [[297, 210]] },
        { path: '标准凭证.pdf', name: '标准凭证.pdf', ext: 'pdf', dims: [[210, 140], [215, 139], [240, 140]] },
        { path: '扫描.png', name: '扫描.png', ext: 'png', dataUrl: sample(210, 140, '虚构扫描'), origW: 2100, origH: 1400 }
      ];
      for (const f of files) if (f.dims) {
        f.pages = f.dims.map(([w, h], i) => ({width: w * 10, height: h * 10,
          renderDpi: 254, imageDataUrl: sample(w, h, '虚构票据 ' + f.name + ' 第' + (i + 1) + '页')}));
      }
      const submitted = [];
      const exports = [];
      let failure = true;
      let cancelSave = true;
      isTauri = true;
      invoke = async (command, args) => {
        if (command === 'open_invoice_files') return files;
        if (command === 'render_pdf_pages') return files.find(f => f.path === args.pdfPath).pages;
        if (command === 'extract_pdf_texts') return {};
        if (command === 'get_printers') return [{name: '虚构打印设备', is_default: true}];
        if (command === 'plugin:dialog|save') return cancelSave ? null : 'synthetic-output.pdf';
        if (command === 'invoice_group_output') {
          const [w, h] = [args.request.settings.paperW, args.request.settings.paperH];
          if (args.action === 'save') { exports.push([w, h, args.request.pages.length]); return {saved: true}; }
          if (args.action === 'preview') return {image: sample(w, h, '虚构排版')};
          const slots = args.request.pages.map(page => page.slots.map(slot => slot.rotation));
          submitted.push([w, h, args.request.pages.length, args.forceCustom, slots]);
          if (failure) { failure = false; throw Error('驱动未采用纸型，请核对设置或保存本组 PDF'); }
          return {submitted: true};
        }
        throw Error('未预期的桥接调用：' + command);
      };
      // 使用 Windows 导入公共入口，不预先写入 S.files 或打开打印对话框。
      await addPaths(files.map(f => f.path));
      await nextFrame();
      const automatic = !host.hidden && !el('groupPrintDialog').open && submitted.length === 0;
      const tabs = () => [...host.querySelectorAll('nav button')].map(b => b.textContent);
      const initialTabs = tabs();
      const hasImage = () => {
        const image = el('previewPages').querySelector('.invoice-slot img');
        return !!image && image.complete && image.naturalWidth > 0 && image.offsetWidth > 60 && image.offsetHeight > 60;
      };
      const importedImage = hasImage();
      el('previewWrap').style.display = 'none';
      call('group-a4-landscape');
      await nextFrame(); await nextFrame();
      el('previewWrap').style.display = '';
      await nextFrame(); await nextFrame();
      const recovered = hasImage();
      call('group-all');
      const overview = rows().length === 8 && !control('print') && !control('pdf') &&
        host.textContent.includes('分别打印') && el('pageInfo').textContent.includes('A4 纵向');
      await openGroupOutput('save');
      await openGroupOutput('print');
      savePdf();
      const blocked = !groupView && !submitted.length && !exports.length && !getActiveFiles().length;
      el('previewModeAllBtn').click();
      const cards = [...el('previewPages').querySelectorAll('.preview-grid-card')];
      const ratio = i => {
        const box = cards[i].querySelector('.preview-container').getBoundingClientRect();
        return box.width / box.height;
      };
      const mixedGrid = cards.length === 8 && Math.abs(ratio(0) - 210/297) < .01 &&
        Math.abs(ratio(3) - 297/210) < .01 && Math.abs(ratio(4) - 240/140) < .01 &&
        cards[4].textContent.includes('凭证纸') && cards[7].textContent.includes('待确认');
      cards[4].dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
      const mixedSingle = el('pageInfo').textContent.includes('5 / 8 · 凭证纸') && S.previewViewMode === 'single';
      call('group-a4');
      await nextFrame();
      const sidebarBounds = el('panel-files').getBoundingClientRect();
      const previewBounds = el('previewWrap').getBoundingClientRect();
      const headerBounds = host.querySelector('header').getBoundingClientRect();
      const tabsBounds = host.querySelector('nav').getBoundingClientRect();
      const printBounds = control('print').getBoundingClientRect();
      const labelBounds = host.querySelector('label[for="autoOutputPaper"]').getBoundingClientRect();
      const paperBounds = control('paper').getBoundingClientRect();
      const pdfBounds = control('pdf').getBoundingClientRect();
      const centerY = box => box.top + box.height / 2;
      const alignedPaperActions = labelBounds.right <= paperBounds.left &&
        [labelBounds, paperBounds, pdfBounds].every(box => Math.abs(centerY(box) - centerY(printBounds)) < 2);
      const singleList = getComputedStyle(el('panel-files')).display !== 'none' &&
        el('autoGroupSidebar').hidden && !host.querySelector('.auto-invoice-item');
      const previewDominates = sidebarBounds.width <= 360 && previewBounds.width >= 600 &&
        Math.abs(tabsBounds.top - printBounds.top) < 8 && headerBounds.bottom <= previewBounds.top;
      call('group-pending');
      const unknown = rows().length === 1 && rows()[0].includes('版式尺寸无法确认') &&
        !host.querySelector('[data-focus="print"]');
      call('group-a4');
      const invoice = S.files[0];
      Object.assign(invoice, {sellerName: '虚构开票方', amountTax: 120.5, invoiceNo: '12345678901234567890',
        invoiceType: '普通发票', _multiPageInvoice: {pageNo: 1, total: 2, isSummary: true}});
      S.files[1]._multiPageInvoice = {pageNo: 2, total: 2, isSummary: false};
      updateFileItem(invoice);
      await nextFrame();
      const listing = rows();
      const identifiable = listing.length === 3 && listing[0].includes('虚构开票方') &&
        listing[0].includes('120.50') && !fileList.textContent.includes('虚构目录');
      visibleItems()[2].click();
      await nextFrame();
      const previewExact = el('previewPages').querySelector('.invoice-slot img')?.getAttribute('src') === S.files[2].previewUrl &&
        el('pageInfo').textContent === '3 / 3';
      paper('a5');
      const independent = el('paperSize').value === 'A4' && invoice.ow === 2100 && invoice.oh === 2970 &&
        host.querySelector('select[data-focus="paper"]').value === 'a5';
      call('print'); await outputReady();
      const beforeSubmit = submitted.length === 0 && groupView.print.files.length === 3 &&
        groupView.paper === 'a5';
      clickOutput('submit'); await outputReady();
      const rejected = !groupView.submitted && !invoice._printed &&
        el('groupStatus').textContent.includes('驱动未采用');
      clickOutput('save'); await outputReady();
      const cancelledSave = exports.length === 0;
      cancelSave = false;
      clickOutput('save'); await outputReady();
      clickOutput('submit'); await outputReady();
      const queuedOnly = !invoice._printed && el('groupStatus').textContent.includes('尚未确认出纸');
      clickOutput('back');
      const trackingSeen = !el('groupPrintDialog').open && host.querySelector('[data-focus="paper"]').disabled &&
        host.querySelector('[data-focus="print"]').textContent.includes('查看提交状态');
      call('print'); await outputReady();
      const noDoubleSubmit = groupView.submitted && submitted.length === 2 &&
        !el('groupActions').querySelector('[data-output-focus="submit"]');
      clickOutput('confirmed'); await nextFrame();
      const markedOnlyGroup = S.files.slice(0, 3).every(f => f._printed) && !S.files[3]._printed;
      call('group-a4-landscape');
      const overrideIsolated = host.querySelector('select[data-focus="paper"]').value === 'a4-landscape';
      call('print'); await outputReady();
      const changePrompt = el('groupStatus').textContent.includes('请先确认已换纸');
      clickOutput('submit'); await outputReady();
      const landscapeRotation = groupView.print.pages[0].slots[0].rotation;
      clickOutput('confirmed'); await nextFrame();
      call('group-pending');
      const override = control('resolve-7');
      override.value = 'voucher'; override.dispatchEvent(new Event('change'));
      const resolved = !tabs().some(t => t.includes('待确认')) && rows().length === 4;
      call('print'); await outputReady();
      clickOutput('submit'); await outputReady();
      clickOutput('confirmed'); await nextFrame();
      el('groupPrintBtn').click();
      const manual = host.hidden && !el('printBtn').hidden && getComputedStyle(el('panel-files')).display !== 'none';
      const manualPreview = (el('previewPages').querySelector('.preview-container')?.getBoundingClientRect().width || 0) > 0;
      const footerBar = el('quickLayoutBar');
      const footerPreset = [...footerBar.querySelectorAll('button[data-cols]')].find(b => b.dataset.cols !== '1' || b.dataset.rows !== '1');
      footerPreset.click();
      const footerLayout = footerBar.closest('#workspaceFooter') !== null &&
        !document.querySelector('.toolbar').contains(footerBar) &&
        S.layout.cols === Number(footerPreset.dataset.cols) && S.layout.rows === Number(footerPreset.dataset.rows);
      const centerYFooter = node => { const box = node.getBoundingClientRect(); return box.top + box.height / 2; };
      const amountCenter = Math.abs(centerYFooter(el('amountSummary')) - centerYFooter(el('amountSummaryText'))) <= 1;
      el('groupPrintBtn').click();
      // 自动分组下底部快捷排版应保持可见且按各分组独立记忆，多拼默认开启裁切线
      const autoFooterVisible = footerBar.getClientRects().length > 0;
      call('group-a4');
      const group2x1Btn = [...footerBar.querySelectorAll('button[data-cols]')].find(b => b.dataset.cols === '1' && b.dataset.rows === '2');
      group2x1Btn.click();
      await nextFrame();
      const groupMultiLayout = el('stLayout').textContent === '2×1' &&
        el('previewPages').querySelectorAll('.cut-line').length > 0 &&
        el('previewPages').querySelectorAll('.invoice-slot').length === 2;
      // 切到凭证纸组应仍保持各自独立的 1×1 布局
      call('group-voucher');
      const voucherLayoutIsolated = el('stLayout').textContent === '1×1' &&
        el('previewPages').querySelectorAll('.cut-line').length === 0;
      // 切回 A4 纵向组应记住 2×1，并验证「全部预览（多列网格平铺）」与点击切回单页
      call('group-a4');
      const a4LayoutRemembered = el('stLayout').textContent === '2×1';
      el('previewModeAllBtn').click();
      const allGridCards = el('previewPages').querySelectorAll('.preview-grid-card').length;
      const card1 = el('previewPages').querySelector('.preview-grid-card[data-preview-page="1"]');
      const widthBeforeZoom = card1.querySelector('.preview-container').getBoundingClientRect().width;
      // 单击卡片仅选中高亮，不跳回单页
      card1.click();
      const singleClickStaysAll = S.previewViewMode === 'all' && card1.classList.contains('active-page');
      // 全部模式下缩放控件应生效
      setZoom(150);
      const widthAfterZoom = el('previewPages').querySelector('.preview-grid-card[data-preview-page="1"] .preview-container').getBoundingClientRect().width;
      const allZoomWorks = widthAfterZoom > widthBeforeZoom;
      setZoom('fit');
      // 双击卡片切回单页精看
      el('previewPages').querySelector('.preview-grid-card[data-preview-page="1"]').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
      const backToSinglePage = S.previewViewMode === 'single' && el('pageInfo').textContent === '2 / 2';
      // 校验版权文字、赞赏二维码与 Excel (.xlsx) 字节头 PK\x03\x04
      const copyrightOk = document.querySelector('.st-copyright')?.textContent.includes('版权归李芮所有');
      const donateQrOk = document.querySelector('.about-donate-qr')?.getAttribute('src') === 'donate-qr.png';
      const xlsxBytes = buildSummaryXlsxBytes(SUMMARY_FIELDS.slice(0, 4), S.files.slice(0, 2));
      const xlsxValidZip = xlsxBytes.length > 500 && xlsxBytes[0] === 0x50 && xlsxBytes[1] === 0x4b && xlsxBytes[2] === 0x03 && xlsxBytes[3] === 0x04;
      // 预览区选中槽位弹出浮动微调工具条（单票微调/份数/旋转/居中/应用到本组）
      setSelectedSlot(0);
      syncSlotToolbar();
      const slotToolbarVisible = !el('slotToolbar').classList.contains('hidden');
      setSlotCopies(2);
      const slotCopiesApplied = S.files[2].copies === 2;
      setSlotCopies(1);
      // 列表操作：全选反选只作用于当前组、批量份数、缩略图切换、上移下移、旋转、双击详情
      toggleSelectAll();
      const groupDeselectOnly = S.files.slice(0, 3).every(f => !f.checked) && S.files[3].checked;
      toggleSelectAll();
      setAllCopies({ stopPropagation() {} }, 2);
      const batchCopiesGroupOnly = S.files.slice(0, 3).every(f => f.copies === 2) && S.files[3].copies === 1;
      setAllCopies({ stopPropagation() {} }, 1);
      const firstIdBeforeMove = S.files[Number(visibleItems()[0].dataset.idx)].id;
      const secondIdxBeforeMove = Number(visibleItems()[1].dataset.idx);
      const secondIdBeforeMove = S.files[secondIdxBeforeMove].id;
      moveFile(secondIdxBeforeMove, -1);
      const movedWithinGroup = S.files[Number(visibleItems()[0].dataset.idx)].id === secondIdBeforeMove &&
        S.files[Number(visibleItems()[1].dataset.idx)].id === firstIdBeforeMove;
      toggleFileView();
      const gridViewWorks = fileList.classList.contains('grid');
      toggleFileView();
      openInvModal(Number(visibleItems()[0].dataset.idx));
      const detailModalWorks = !el('invModal').classList.contains('hidden');
      closeInvModal();
      // 列表单张旋转（不改变所属分组）
      const rotIdx = Number(visibleItems()[0].dataset.idx);
      rotFile(rotIdx);
      await nextFrame();
      const rotatedInSameGroup = S.files[rotIdx].rotation === 90 && activeInvoiceGroup === 'a4' &&
        rows().some(text => text.includes('90°'));
      // 组级输出纸张切换为自定义尺寸并修改宽高
      paper('custom');
      const cw = control('custom-w');
      const ch = control('custom-h');
      cw.value = '220'; ch.value = '150';
      cw.dispatchEvent(new Event('change'));
      const customPaperApplied = el('stPaper').textContent.includes('220×150');
      // 已分组的单张发票也可改分到其他纸型组
      const moveIdx = Number(visibleItems()[0].dataset.idx);
      const moveSel = control('resolve-' + moveIdx);
      moveSel.value = 'a4-landscape';
      moveSel.dispatchEvent(new Event('change'));
      const movedBetweenGroups = rows().length === 2;
      // 列表单张删除按钮
      const delIdx = Number(visibleItems()[0].dataset.idx);
      rmFile(delIdx);
      await nextFrame();
      const deletedSingleInvoice = rows().length === 1;
      // 批量删除只删当前组已选，不误删其他组
      const otherBeforeBatchDel = S.files.filter(f => getFileGroupKey(f) !== 'a4').length;
      deleteSelected();
      await nextFrame();
      const batchDeleteIsolated = S.files.length === otherBeforeBatchDel;
      S.feat.reimburse = true; updatePreview(); await nextFrame();
      const specialKept = host.hidden && !el('printBtn').hidden;
      S.feat.reimburse = false; updatePreview(); await nextFrame();
      const boundary = suggestedGroupPaper(createFileObj({type: 'pdf', ow: 2120, oh: 2970, renderDpi: 254})) === '';
      return {automatic, importedImage, recovered, overview, blocked, mixedGrid, mixedSingle, initialTabs, singleList, previewDominates, alignedPaperActions, unknown, identifiable, previewExact, independent, beforeSubmit, rejected,
        cancelledSave, queuedOnly, trackingSeen, noDoubleSubmit, markedOnlyGroup, overrideIsolated, changePrompt, landscapeRotation, resolved, manual,
        specialKept, manualPreview, footerLayout, amountCenter, autoFooterVisible, groupMultiLayout, voucherLayoutIsolated, a4LayoutRemembered,
        allGridCards, singleClickStaysAll, allZoomWorks, backToSinglePage, copyrightOk, donateQrOk, xlsxValidZip, slotToolbarVisible, slotCopiesApplied, groupDeselectOnly, batchCopiesGroupOnly, movedWithinGroup, gridViewWorks, detailModalWorks,
        rotatedInSameGroup, customPaperApplied, movedBetweenGroups, deletedSingleInvoice, batchDeleteIsolated, boundary, submitted, exports};
    });
    equal(result.automatic, true, '导入成功后自动展示分组，不提交打印');
    equal([result.importedImage, result.recovered], [true, true], '导入和零尺寸切组后恢复可见票面');
    equal([result.overview, result.blocked, result.mixedGrid, result.mixedSingle], [true,true,true,true],
      '总览混纸幅单页和网格均标纸型，禁止总览打印或另存');
    const point = await evaluate(async () => {
      selectInvoiceGroup('voucher');
      await nextFrame();
      const select = [...document.querySelectorAll('.auto-invoice-group-select')].find(node => node.offsetWidth);
      select.scrollIntoView({block:'center'});
      const box = select.getBoundingClientRect();
      document.addEventListener('mousedown', e => {
        window.downResult = [e.isTrusted, e.target === select, !e.defaultPrevented, !_listDrag];
      }, {once:true});
      return { x: box.left + 12, y: box.top + box.height / 2 };
    });
    for (const type of ['mousePressed', 'mouseReleased']) {
      await cdp('Input.dispatchMouseEvent', {type, ...point, button:'left', clickCount:1});
    }
    await cdp('Input.dispatchKeyEvent', {type:'keyDown', key:'Escape', windowsVirtualKeyCode:27});
    equal(await evaluate(() => window.downResult), [true,true,true,true], '真实鼠标按下单票纸型下拉，不拦截或启动排序');
    equal(result.initialTabs, ['全部 8', 'A4 纵向 3', 'A4 横向 1', '凭证纸 3', '待确认 1'], '页面识别五种尺寸并单列未知图片');
    equal([result.singleList, result.previewDominates], [true, true], '整页仅一份可见票据清单、分组头与打印同排且预览占主区域');
    equal(result.alignedPaperActions, true, '输出纸型标签在下拉左侧，与另存和打印按钮垂直居中对齐');
    equal([result.unknown, result.identifiable, result.previewExact], [true, true, true], '待确认未猜纸型、同名多页按票定位及最小显示');
    equal([result.independent, result.beforeSubmit, result.overrideIsolated], [true, true, true], '本组纸型、票面和其他分组互不影响');
    equal([result.rejected, result.cancelledSave, result.queuedOnly, result.trackingSeen, result.noDoubleSubmit,
      result.markedOnlyGroup], [true, true, true, true, true, true], '拒绝、取消、排队、保留跟踪和实际出纸状态分开');
    equal([result.changePrompt, result.landscapeRotation, result.resolved, result.boundary], [true, 0, true, true],
      '换纸提示、源页不重复旋转、人工放入凭证组、非标尺寸待确认');
    equal([result.manual, result.manualPreview, result.specialKept], [true, true, true], '保留手工和报销单入口，返回手动排版时票面正常显示');
    equal([result.footerLayout, result.amountCenter, result.autoFooterVisible], [true, true, true], '快捷排版在底部始终可见、金额上下居中');
    equal([result.groupMultiLayout, result.voucherLayoutIsolated, result.a4LayoutRemembered], [true, true, true],
      '各分组独立记忆版面布局，多拼默认开启裁切线');
    equal([result.allGridCards, result.singleClickStaysAll, result.allZoomWorks, result.backToSinglePage], [2, true, true, true],
      '多列网格全部预览支持单击选中、缩放生效与双击切回单页');
    equal([result.copyrightOk, result.donateQrOk, result.xlsxValidZip], [true, true, true],
      '右下角版权归属、关于页赞赏二维码与标准XLSX二进制生成均有效');
    equal([result.slotToolbarVisible, result.slotCopiesApplied, result.groupDeselectOnly, result.batchCopiesGroupOnly,
      result.movedWithinGroup, result.gridViewWorks, result.detailModalWorks], [true, true, true, true, true, true, true],
      '自动分组下浮动微调工具条、全选/份数/同组排序/缩略图/双击详情全部可用且作用域隔离');
    equal([result.rotatedInSameGroup, result.customPaperApplied, result.movedBetweenGroups, result.deletedSingleInvoice, result.batchDeleteIsolated],
      [true, true, true, true, true], '支持列表单张旋转、自定义纸张、单票改组、单张删除与当前组批量删除隔离');
    equal([result.submitted, result.exports], [
      [[148,210,3,false,[[0],[0],[0]]], [148,210,3,false,[[0],[0],[0]]], [297,210,1,false,[[0]]],
        [240,140,4,true,[[0],[0],[0],[0]]]], [[148,210,3]]
    ], '每组独立纸型提交；凭证走自定义尺寸；另存和提交不夹带其他组');
    if (process.env.INVOICE_TEST_EVIDENCE) {
      const evidence = process.env.INVOICE_TEST_EVIDENCE;
      fs.mkdirSync(evidence, {recursive: true});
      const capture = async name => {
        await delay(310); // 等弹窗动效完成后再记录，避免把过渡透明度当作界面问题。
        await evaluate(async () => { hideToast(); await nextFrame(); });
        const png = await cdp('Page.captureScreenshot', {format:'png', captureBeyondViewport:false});
        fs.writeFileSync(path.join(evidence, name + '.png'), Buffer.from(png.data, 'base64'));
      };
      await evaluate(() => {
        invoicePaperOverrides.delete(S.files[7]);
        S.files.forEach(f => { delete f._printed; });
        selectInvoiceGroup('a4');
      });
      await capture('invoice-auto-groups');
      await evaluate(() => selectInvoiceGroup('pending'));
      await capture('invoice-auto-groups-pending');
      await evaluate(() => document.getElementById('groupPrintBtn').click());
      await capture('invoice-manual-footer');
      await evaluate(() => openSummaryModal());
      await capture('invoice-summary-dialog');
      await evaluate(() => {
        closeSummaryModal();
        document.getElementById('groupPrintBtn').click();
        selectInvoiceGroup('a4');
        document.getElementById('themeMode').value = 'dark';
        applyTheme();
      });
      await cdp('Emulation.setDeviceMetricsOverride', { width: 960, height: 600, deviceScaleFactor: 1, mobile: false });
      await capture('invoice-dark-960');
      await evaluate(() => openGroupOutput('print'));
      await capture('invoice-group-confirm-dark-960');
      await evaluate(() => closeGroupPrint());
      await cdp('Emulation.setDeviceMetricsOverride', { width: 640, height: 600, deviceScaleFactor: 1, mobile: false });
      await capture('invoice-dark-640');
      await evaluate(() => {
        document.getElementById('themeMode').value = 'light';
        applyTheme();
      });
    }
    await cdp('Emulation.setDeviceMetricsOverride', { width: 960, height: 600, deviceScaleFactor: 1, mobile: false });
    equal(await evaluate(async () => {
      selectInvoiceGroup('voucher');
      await nextFrame();
      const host = document.getElementById('autoGroupWorkspace');
      const list = document.getElementById('panel-files');
      const frame = document.getElementById('previewWrap');
      return list.getBoundingClientRect().width <= 340 && frame.getBoundingClientRect().width >= 580 &&
        host.scrollWidth <= host.clientWidth + 1 && host.querySelector('[data-focus="print"]').getBoundingClientRect().height > 0;
    }), true, '窄窗口仍保留大预览，纸张和打印操作无横向溢出');
    // 浏览器关停可能先于 CDP 回执；先记录断言完成，再由 finally 清理本次进程和临时目录。
    console.log('PASS: ' + checks + ' invoice auto-group checks');
    return;
  }

  // 既有用例验证的是手工排版、文件位次和对应快捷键。
  await evaluate(() => { manualInvoiceLayout = true; });

  if (process.argv.includes('--papers')) {
    const result = await evaluate(async () => {
      const el = id => document.getElementById(id);
      const set = (id, value) => {
        el(id).value = value;
        el(id).dispatchEvent(new Event('change'));
      };
      const dimensions = () => {
        const s = getSettings();
        return [s.paperW, s.paperH, el('orientation').value, el('previewPaper').textContent];
      };
      const paper = el('paperSize');
      const label = paper.querySelector('option[value="voucher"]').textContent;
      set('paperSize', 'voucher');
      const preset = dimensions();
      set('paperSize', 'custom');
      set('customH', '140');
      set('customW', '240');
      const custom = dimensions();
      set('paperUnit', 'px');
      set('paperUnit', 'mm');
      const roundTrip = dimensions();
      set('orientation', 'portrait');
      const rotated = [...dimensions(), el('customW').value, el('customH').value];
      set('customW', '');
      const invalid = [canOutputPaper(), el('previewPaper').textContent];
      localStorage.setItem('ticketchan-settings', JSON.stringify({paperSize: 'custom', paperUnit: 'mm',
        orientation: 'landscape', customW: '140', customH: '240'}));
      loadSettings();
      updatePreview();
      const legacy = [...dimensions(), el('customW').value, el('customH').value];
      const file = createFileObj({id: 'sample', name: '虚构票据.png', type: 'image', ow: 1000, oh: 600,
        previewUrl: 'data:image/png;base64,AAAA'});
      S.files = [file];
      isTauri = true;
      const calls = [];
      invoke = async (command, a) => {
        calls.push([command, a.action, a.request.settings.paperW, a.request.settings.paperH, a.forceCustom]);
        throw Error('测试设备未采用纸型');
      };
      await doPdfiumPrint([file], getSettings());
      const icons = [...document.querySelectorAll('svg.ui-icon use')];
      const dangling = icons.map(use => use.getAttribute('href')).filter(href => !document.querySelector(href));
      return {label, preset, custom, roundTrip, rotated, invalid, legacy, calls,
        markedPrinted: !!file._printed, dangling,
        settingsActions: document.querySelectorAll('#panel-prefs button .ui-icon').length};
    });
    const landscape = [240, 140, 'landscape', '240 × 140 mm'];
    equal(result.label, '发票专用纸张 (240 × 140 mm)', '发票纸下拉预设');
    equal(result.preset, landscape, '预设默认横向');
    equal(result.custom, landscape, '自定义宽高就是预览宽高');
    equal(result.roundTrip, landscape, '毫米与像素往返换算');
    equal(result.rotated, [140, 240, 'portrait', '140 × 240 mm', '140', '240'], '手动切换方向同步宽高');
    equal(result.invalid, [false, '请检查纸张宽高'], '无效尺寸拦截输出');
    equal(result.legacy, [...landscape, '240', '140'], '旧设置保留实际纸张宽高');
    equal([result.calls, result.markedPrinted], [[['invoice_group_output', 'print', 240, 140, true]], false],
      '套用自定义纸型失败时只尝试一次且不标记已打印');
    equal(result.dangling, [], '静态和动态图标引用存在');
    equal(result.settingsActions >= 8, true, '设置区按钮使用线性图标');
    if (process.env.INVOICE_TEST_EVIDENCE) {
      await evaluate(() => {
        const canvas = document.createElement('canvas');
        canvas.width = 960;
        canvas.height = 550;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, 960, 550);
        ctx.fillStyle = '#26334c';
        ctx.font = '40px sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('电子发票 · 虚构样例', 480, 104);
        ctx.strokeStyle = '#8999ad';
        ctx.lineWidth = 2;
        ctx.strokeRect(70, 154, 820, 280);
        for (const y of [224, 290, 360]) {
          ctx.beginPath(); ctx.moveTo(70, y); ctx.lineTo(890, y); ctx.stroke();
        }
        ctx.font = '25px sans-serif';
        ['项目　　　　　　　　　　金额', '设计服务　　　　　　　　¥240.00', '合计　　　　　　　　　　¥240.00']
          .forEach((line, i) => ctx.fillText(line, 480, 200 + i * 71));
        ctx.font = '22px sans-serif';
        ctx.fillText('仅供界面走查', 480, 490);
        S.files[0].previewUrl = canvas.toDataURL();
        S.files[0].name = '虚构电子发票.png';
        renderFileList();
      });
      await delay(2500);
      for (const panel of ['settings', 'prefs']) {
        await evaluate(panel => {
          switchTab(panel);
          document.getElementById('paperSize').value = 'voucher';
          onPaperChange();
        }, panel);
        await delay(200);
        const shot = await cdp('Page.captureScreenshot');
        fs.writeFileSync(path.join(process.env.INVOICE_TEST_EVIDENCE, 'paper-icons-' + panel + '.png'),
          Buffer.from(shot.data, 'base64'));
      }
    }
    const saved = await evaluate(async () => {
      const el = id => document.getElementById(id);
      const set = (id, value) => { el(id).value = value; el(id).dispatchEvent(new Event('change')); };
      const name = value => {
        el('paperPresetName').value = value;
        el('paperPresetName').dispatchEvent(new Event('input'));
        el('paperPresetDialog').querySelector('button[type=submit]').click();
      };
      const current = () => JSON.parse(localStorage.getItem('ticketchan-settings'));
      const dimensions = () => [getSettings().paperW, getSettings().paperH];
      const data = {};
      window.confirm = () => true;
      // 文件恢复锁期间：立即保存纸型，不改已记忆的路径、备注与单票调整。
      _restoringFileList = true;
      localStorage.setItem('ticketchan-settings', JSON.stringify({
        filePaths: ['示例.png'], summaryNotes: {a: '示例'}, fileAdjustments: {a: {copies: 3}}
      }));
      set('paperSize', 'custom');
      set('customW', '234.25'); set('customH', '117.55'); set('paperUnit', 'px');
      el('savePaperPreset').click(); name('凭证A');
      const firstId = el('paperSize').value;
      data.saved = [current().savedPapers.length, current().paperSize === firstId, ...dimensions(),
        isAutoGroupsActive(), current().filePaths[0], current().summaryNotes.a, current().fileAdjustments.a.copies];
      _restoringFileList = false;
      set('paperSize', 'custom'); set('customW', '200.5'); el('savePaperPreset').click();
      data.invalid = !el('paperPresetDialog').open;
      set('customW', '1200'); set('customH', '1800'); el('savePaperPreset').click(); name(' 凭证ａ ');
      data.duplicate = el('paperPresetDialog').open && current().savedPapers.length === 1;
      name('附件'); data.pixels = dimensions();
      set('paperSize', firstId); set('orientation', 'portrait');
      el('renamePaperPreset').click(); name('凭证<em>甲</em>');
      set('printMode', 'confirm');
      await doPrint();
      const printed = el('printConfirmBody');
      data.manual = [...dimensions(), printed.textContent.includes('凭证<em>甲</em> 117.55×234.25mm'),
        !printed.querySelector('em'), el('confirmPrintEngine').options.length];
      closePrintConfirm();
      let exported;
      invoke = async (cmd, args) => {
        if (cmd === 'plugin:dialog|save' || cmd === 'plugin:dialog|open') return '虚构设置.json';
        if (cmd === 'write_text_file') exported = args.content;
        if (cmd === 'read_text_file') return exported;
      };
      await exportSettings();
      resetSettings('layout');
      data.partial = [el('paperSize').value, collectSettings().savedPapers.length, el('paperPresetActions').hidden];
      resetSettings();
      data.cleared = !document.querySelector('#paperSize option[value^="saved-"]');
      await importSettings();
      return data;
    });
    equal(saved.saved, [1, true, 234.25, 117.55, false, '示例.png', '示例', 3], '恢复中只合入纸型，保持精确尺寸与手动模式');
    equal([saved.invalid, saved.duplicate, saved.pixels], [true, true, [101.6, 152.4]], '无效像素和重名被拦截，直接输入按 300 DPI 换算');
    equal(saved.manual, [117.55, 234.25, true, true, 1], '改名保留方向，打印确认显示文本且仅走自定义纸型引擎');
    equal([saved.partial, saved.cleared], [['A4', 2, true], true], '仅恢复版面保留常用纸型，恢复全部清空');
    for (let i = 0; i < 50; i++) {
      await delay(100);
      if (await evaluate(() => window._importingSettings === false && document.readyState === 'complete')) break;
    }
    const reopened = await evaluate(() => {
      const el = id => document.getElementById(id);
      const set = (id, value) => { el(id).value = value; el(id).dispatchEvent(new Event('change')); };
      const size = () => [getSettings().paperW, getSettings().paperH];
      const firstId = el('paperSize').value;
      const loaded = [el('previewPaperType').textContent, ...size(), collectSettings().savedPapers.length];
      S.files = [[210, 297], [240, 140]].map(([w, h]) =>
        createFileObj({name: '虚构.pdf', type: 'pdf', ow: w * 10, oh: h * 10, renderDpi: 254}));
      set('paperSize', 'A4');
      set('autoOutputPaper', 'custom');
      const saveGroup = () => document.querySelector('[data-focus="save-paper"]').click();
      set('autoCustomW', '0'); renderInvoiceGroups(); saveGroup();
      const rejected = !el('paperPresetDialog').open;
      const height = el('autoCustomH');
      set('autoCustomW', '225.5'); height.value = '135'; renderInvoiceGroups(); saveGroup();
      el('paperPresetName').value = '分组常用';
      el('paperPresetDialog').querySelector('button[type=submit]').click();
      const groupSave = [rejected, el('paperSize').value, el('autoOutputPaper').value.startsWith('saved-'), ...size()];
      set('autoOutputPaper', firstId);
      const applied = [el('autoOutputPaper').value === firstId, getSettings().customPaper, ...size()];
      selectInvoiceGroup('all');
      const mixed = currentOverview.map(page => [page.settings.paperW, page.settings.paperH]);
      const blocked = getActiveFiles().length === 0;
      set('paperSize', firstId); set('orientation', 'portrait');
      window.confirm = () => true;
      el('deletePaperPreset').click();
      const retained = [el('paperSize').value, ...size(), collectSettings().savedPapers.length];
      set('paperUnit', 'mm');
      const converted = size(), group = getGroupCustomPaper('a4').width;
      localStorage.setItem('ticketchan-settings', JSON.stringify({
        paperSize: 'saved-broken', customW: 210, customH: 140,
        savedPapers: [{ id: 'saved-broken', name: '异常项', w: -1, h: 140 }]
      }));
      loadSettings();
      const broken = [el('paperSize').value, canOutputPaper(), collectSettings().savedPapers.length];
      return { loaded, groupSave, applied, mixed, blocked, retained, converted, group, broken };
    });
    equal(reopened.loaded, ['凭证<em>甲</em>', 117.55, 234.25, 2], '导出、导入、重载保留已选纸型和旋转方向');
    equal(reopened.groupSave, [true, 'A4', true, 225.5, 135], '分组刷新不丢输入、拦截无效尺寸、保存只更新当前组');
    equal(reopened.broken, ['custom', false, 0], '损坏的预设不得自动改用其他纸型输出');
    equal([reopened.applied, reopened.mixed, reopened.blocked],
      [[true, true, 234.25, 117.55], [[234.25, 117.55], [240, 140]], true], '分组仅套用到本组，不改变混纸预览和输出边界');
    equal([reopened.retained, reopened.converted, reopened.group],
      [['custom', 117.55, 234.25, 2], [117.55, 234.25], 234.25], '像素模式删除后保留实际尺寸，不改已套用的组');
    await closeBrowser();
    console.log('PASS: ' + checks + ' custom paper and icon checks');
    return;
  }

  if (process.argv.includes('--workspace')) {
    for (const width of [960, 1280]) {
      await cdp('Emulation.setDeviceMetricsOverride', { width, height: width === 960 ? 600 : 800, deviceScaleFactor: 1, mobile: false });
      const page = await evaluate(async width => {
        var byId = id => document.getElementById(id);
        var visible = el => el.getClientRects().length > 0;
        S.files = [];
        S.currentPage = 0;
        setSelectedSlot(-1);
        renderFileList();
        updatePreview();
        var data = {};
        var input = byId('fileInput');
        var chooserOpened = 0;
        input.addEventListener('click', function detect(e) {
          e.preventDefault();
          chooserOpened++;
        }, { once: true });
        document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'o', ctrlKey: true, bubbles: true }));
        data.chooserOpened = chooserOpened;
        var bitmap = document.createElement('canvas');
        bitmap.width = 420; bitmap.height = 280;
        var ctx = bitmap.getContext('2d');
        ctx.fillStyle = '#fff8ee';
        ctx.fillRect(0, 0, 420, 280);
        var dt = new DataTransfer();
        for (var i = 1; i <= 2; i++) {
          ctx.fillStyle = '#fff8ee'; ctx.fillRect(25, 25, 370, 220);
          ctx.fillStyle = '#7b3730'; ctx.font = '22px sans-serif';
          ctx.fillText('虚构样票 ' + i, 40, 85);
          ctx.fillText('测试金额  ' + i + '00.00', 40, 165);
          var blob = await new Promise(resolve => bitmap.toBlob(resolve));
          dt.items.add(new File([blob], '虚构样票-' + i + '.png', { type: 'image/png' }));
        }
        await handleFileInput(dt.files);
        data.imported = S.files.length;
        data.drawerStartsClosed = !visible(byId('parameters'));
        data.drawerToggle = visible(byId('paramsToggle'));
        if (width === 960) byId('paramsToggle').click();
        data.panes = [visible(byId('panel-files')), visible(byId('parameters')), visible(byId('addBtn')), visible(byId('savePdfBtn')), visible(byId('printBtn'))];
        data.documentWidth = document.documentElement.scrollWidth;
        var paper = byId('paperSize');
        paper.value = 'A4'; paper.dispatchEvent(new Event('change'));
        var orientation = byId('orientation');
        orientation.value = 'portrait'; orientation.dispatchEvent(new Event('change'));
        document.querySelector('.ql-btn[data-cols="1"][data-rows="2"]').click();
        data.paper = byId('previewPaper').textContent;
        var item = idx => byId('fileList').querySelector('[data-idx="' + idx + '"]');
        item(1).querySelector('.file-check').click();
        item(1).click();
        data.uncheckedLocation = [item(1).classList.contains('active-item'), S.files[1].checked, S.selectedSlot];
        item(1).querySelector('.file-check').click();
        item(0).click();
        var slot = document.querySelector('.invoice-slot[data-slot-idx="1"]');
        slot.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, ctrlKey: true, button: 0 }));
        document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, ctrlKey: true, button: 0 }));
        data.multiselect = [S.selectedSlot, S.extraSlots.length];
        if (width === 960) byId('paramsClose').click();
        byId('slotCopiesBtn').click();
        byId('slotCopyMenu').querySelector('[data-n="2"]').click();
        data.layoutCopies = S.files.map(f => f.copies);
        if (width === 960) byId('paramsToggle').click();
        document.querySelector('[data-panel="print"]').click();
        var copies = byId('copies');
        copies.value = '3'; copies.dispatchEvent(new Event('change'));
        data.jobCopies = getSettings().copies;
        var mode = byId('printMode');
        var dispatched = [];
        var engines = [doPdfiumPrint, doPdfReaderPrint, doSumatraPrint];
        doPdfiumPrint = () => dispatched.push('pdfium');
        doPdfReaderPrint = () => dispatched.push('pdf');
        doSumatraPrint = () => dispatched.push('direct');
        for (var value of ['pdfium', 'pdf', 'direct']) {
          mode.value = value;
          byId('printBtn').click();
        }
        mode.value = 'confirm';
        document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'p', ctrlKey: true, bubbles: true }));
        data.confirm = visible(byId('printConfirmModal'));
        closePrintConfirm();
        [doPdfiumPrint, doPdfReaderPrint, doSumatraPrint] = engines;
        data.dispatched = dispatched;
        byId('savePdfBtn').click();
        data.saveRange = visible(byId('savePdfModal'));
        closeSavePdfDialog();
        if (!byId('filterSection').classList.contains('open')) byId('filterHead').click();
        byId('formatFilterBar').querySelector('[data-format="pdf"]').click();
        data.filtered = S.files.filter(f => f.checked).length;
        byId('formatFilterBar').querySelector('[data-format="image"]').click();
        data.restored = S.files.filter(f => f.checked).length;
        byId('summaryBtn').click();
        data.summary = visible(byId('summaryModal'));
        closeSummaryModal();
        document.querySelector('[data-panel="prefs"]').click();
        data.attribution = byId('upstreamLicense').textContent.includes('Copyright (c) 2026 TicketChan');
        data.offline = [checkUnavailable('checkForUpdates'), checkUnavailable('openExternal'),
          checkUnavailable('verifyInvoice'), checkUnavailable('downloadPdfiumDll')];
        function checkUnavailable(name) { return typeof window[name] === 'undefined'; }
        showPdfiumMissing('本地走查。');
        var missing = byId('pdfiumModal');
        data.localComponent = missing.textContent.includes('pdfium.dll') && !missing.querySelector('a');
        missing.querySelector('[data-close]').click();
        if (width === 960) {
          byId('themeMode').focus();
          byId('themeMode').dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
          data.closedWithEscape = !visible(byId('parameters')) && document.activeElement === byId('paramsToggle');
        }
        document.querySelector('[data-panel="settings"]').click();
        if (width === 960) byId('paramsClose').click();
        document.body.dispatchEvent(new KeyboardEvent('keydown', { key: '0', ctrlKey: true, bubbles: true }));
        var paperBox = document.querySelector('.preview-container').getBoundingClientRect();
        var wrapBox = byId('previewWrap').getBoundingClientRect();
        data.fits = paperBox.top >= wrapBox.top && paperBox.bottom <= wrapBox.bottom;
        return data;
      }, width);
      equal(page, {
        chooserOpened: 1, imported: 2, drawerStartsClosed: width === 960, drawerToggle: true,
        panes: [true, true, true, true, true],
        documentWidth: width, paper: '210 × 297 mm', uncheckedLocation: [true, false, -1],
        multiselect: [0, 1], layoutCopies: [2, 2], jobCopies: 3, confirm: true,
        dispatched: ['pdfium', 'pdf', 'direct'], saveRange: true, filtered: 0, restored: 2,
        summary: true, attribution: true, offline: [true, true, true, true], localComponent: true, fits: true,
        ...(width === 960 ? { closedWithEscape: true } : {})
      }, width + ' 工作台');
      if (process.env.INVOICE_TEST_EVIDENCE) {
        await delay(1350);
        const screenshot = await cdp('Page.captureScreenshot');
        fs.writeFileSync(path.join(process.env.INVOICE_TEST_EVIDENCE, 'workspace-' + width + '.png'), Buffer.from(screenshot.data, 'base64'));
        if (width === 960) {
          await evaluate(() => document.getElementById('paramsToggle').click());
          const drawer = await cdp('Page.captureScreenshot');
          fs.writeFileSync(path.join(process.env.INVOICE_TEST_EVIDENCE, 'workspace-960-drawer.png'), Buffer.from(drawer.data, 'base64'));
          await evaluate(() => document.getElementById('paramsClose').click());
        }
      }
    }
    const oldSettings = await evaluate(async () => {
      // 用临时 IPC 返回旧版导出格式，执行实际导入、重载及恢复流程。
      isTauri = true;
      invoke = async cmd => cmd === 'plugin:dialog|open' ? 'fixture.json' : JSON.stringify({
        _meta: { app: '发票酱', version: '2.7.2' },
        paperSize: 'A5', orientation: 'portrait', printMode: 'confirm', theme: 'dark',
        quickLayouts: [], updateChannel: 'beta', autoUpdateCheck: true
      });
      window.confirm = () => true;
      await importSettings();
      return JSON.parse(localStorage.getItem('ticketchan-settings'));
    });
    equal(oldSettings, { paperSize: 'A5', orientation: 'portrait', printMode: 'confirm', quickLayouts: [] }, '导入旧设置');
    await delay(900);
    equal(await evaluate(() => [
      document.getElementById('paperSize').value, document.getElementById('orientation').value,
      document.getElementById('printMode').value, document.documentElement.classList.contains('dark'),
      S.quickLayouts.length, localStorage.getItem('ticketchan-update-channel'),
      document.getElementById('previewPaper').textContent
    ]), ['A5', 'portrait', 'confirm', true, 0, null, '148 × 210 mm'], '重载旧设置');
    await closeBrowser();
    console.log('PASS: ' + checks + ' workspace checks (960x600 / 1280x800)');
    return;
  }

  // 真实样本原文与人工核对值放在仓库外；通过环境变量显式启用。
  if (process.env.TICKETCHAN_SAMPLE_INPUT || process.env.TICKETCHAN_SAMPLE_EXPECTED) {
    assert.ok(process.env.TICKETCHAN_SAMPLE_INPUT && process.env.TICKETCHAN_SAMPLE_EXPECTED, '样本输入与预期文件须同时指定');
    const inputs = JSON.parse(fs.readFileSync(process.env.TICKETCHAN_SAMPLE_INPUT, 'utf8'));
    const expected = JSON.parse(fs.readFileSync(process.env.TICKETCHAN_SAMPLE_EXPECTED, 'utf8'));
    const results = await evaluate(inputs => inputs.map(c => {
      var info = c.input ? extractByCoordinates(c.input) : c.info;
      var f = createFileObj({ name: c.name, type: c.kind === 'ocr' ? 'jpg' : c.kind,
        ow: c.input?.imgW || 600, oh: c.input?.imgH || 400 });
      if (c.kind === 'pdf') applyPdfTextResult(f, c.input);
      else if (c.kind === 'ocr') applyOcrResult(f, c.input);
      else Object.assign(f, info, { invoiceRemark: info.remark || '', _isToll: !!info.isToll, _xmlInvoice: c.kind === 'xml' });
      var extracted = Object.assign({}, info, { invoiceRemark: info.invoiceRemark || info.remark || '' });
      return { name: c.name, page: c.page, extracted: extracted, applied: Object.assign({}, f, { invoiceType: resolveInvoiceType(f) }) };
    }), inputs);
    equal(results.length, expected.length, '真实样本数量');
    let sampleChecks = 0;
    for (const c of results) {
      const golden = expected.find(e => e.name === c.name && e.page === c.page);
      assert.ok(golden, '未提供样本预期: ' + c.name + '/' + c.page);
      for (const [field, value] of Object.entries(golden.fields)) {
        equal(c.applied[field], value, c.name + '/' + c.page + '/写入/' + field);
        sampleChecks++;
        if (field !== 'invoiceType') {
          equal(c.extracted[field], value, c.name + '/' + c.page + '/提取/' + field);
          sampleChecks++;
        }
      }
    }
    if (process.env.TICKETCHAN_SAMPLE_REPORT) fs.writeFileSync(process.env.TICKETCHAN_SAMPLE_REPORT, JSON.stringify(results, null, 2));
    console.log('PASS: ' + inputs.length + ' real sample pages/results, ' + sampleChecks + ' field checks');
  }

  // 虚构排版样张，不是脚本；同时验证实体名本身和换行均按字面保留。
  const literal = '样张 < 8 &amp; "甲"-乙 >\n第二行';
  const marks = await evaluate(text => {
    const host = document.createElement('div');
    const s = Object.assign({}, getSettings(), { watermark: true, watermarkText: text,
      watermarkAngle: -30, watermarkOpacity: .2, watermarkColor: '#123456', watermarkSize: 15 });
    const f = { id: 1, previewUrl: 'data:,', ow: 20, oh: 30, rotation: 0 };
    const read = () => Array.from(host.querySelectorAll('.watermark'), n =>
      [n.textContent, n.childElementCount, n.style.whiteSpace, n.style.opacity]);
    host.innerHTML = buildPagePreviewHtml([f], 0, 1, s, { scale: 1, readonly: true });
    fillPreviewWatermarks(host, s);
    const single = read();
    const overview = [{ settings:s, label:'甲' }, { settings:{...s,watermarkText:'乙'}, label:'乙' }];
    host.innerHTML = buildAllPagesGridHtml([[f],[f]], s, 0, 720, 'selectAllPreviewPage', null, overview);
    fillPreviewWatermarks(host, s, overview);
    const all = read();

    // 经实际设置保存/回读，不只直接调用渲染函数。
    const input = document.getElementById('wmText');
    const previous = localStorage.getItem('ticketchan-settings');
    const settings = collectSettings();
    let reloaded;
    try {
      input.value = text;
      const saved = collectSettings();
      localStorage.setItem('ticketchan-settings', JSON.stringify(saved));
      input.value = '';
      loadSettings();
      reloaded = [input.tagName, input.value, collectSettings().wmText];
    } finally {
      localStorage.setItem('ticketchan-settings', JSON.stringify(settings));
      loadSettings();
      if (previous === null) localStorage.removeItem('ticketchan-settings');
      else localStorage.setItem('ticketchan-settings', previous);
    }

    // 后备打印文档与生产代码相同的已占槽位节点；留一张空白双面分隔页。
    const doc = document.implementation.createHTMLDocument('虚构打印');
    doc.body.innerHTML = '<div class="page"><div class="slot"><img></div></div><div class="page"></div>';
    fillPrintWatermarks(doc, {...s, photoMode:false});
    const printMarks = Array.from(doc.querySelectorAll('.watermark'), n =>
      [n.textContent, n.childElementCount, n.style.whiteSpace, n.style.opacity, n.style.transform]);
    const blank = doc.querySelectorAll('.page')[1].childElementCount;
    const photos = document.implementation.createHTMLDocument('相纸');
    photos.body.innerHTML = '<div class="page"><div class="slot"><img></div></div>';
    fillPrintWatermarks(photos, {...s, photoMode:true});
    // 同一个短虚构文本，按正常字号可输出；字号调至上限时只判预算，不分配位图。
    const budget = [watermarkOutputError({...s,photoMode:false}),
      Boolean(watermarkOutputError({...s,photoMode:false,watermarkSize:50})),
      watermarkOutputError({...s,photoMode:false,watermarkText:'已打印',watermarkSize:50}),
      watermarkOutputError({...s,photoMode:false,watermark:false,watermarkSize:50})];
    return [single, all, reloaded, printMarks, blank, photos.querySelectorAll('.watermark').length, budget];

  }, literal);
  const literalMark = [literal, 0, 'pre', '0.2'];
  equal(marks.slice(0, 2), [[literalMark], [literalMark, ['乙', 0, 'pre', '0.2']]], '单页与逐页总览水印逐字保留，不增加子元素');
  equal(marks[2], ['TEXTAREA', literal, literal], '水印多行输入和历史配置回读保持原字');
  equal(marks.slice(3, 6), [[literalMark.concat('translate(-50%,-50%) rotate(-30deg)')], 0, 0], '后备打印已占槽位逐字、角度、透明度一致；空页及相纸无水印');
  equal(marks[6], ['', true, '', ''], '同文字提高字号超限提示，短单行和关闭水印不误阻断');

  const names = await evaluate(() => {
    function invoice(rows) {
      return { imgW: 1000, imgH: 600, text: rows.map(r => r[0]).join('\n'),
        lines: rows.map(r => ({ confidence: 1, words: [{ text: r[0], x: r[1], y: r[2], w: r[3], h: 12 }] })) };
    }
    var legacy = invoice([['增值税普通发票', 400, 30, 250],
      ['购买方名称：购方测试有限公司', 110, 110, 300], ['91310000123456789A', 110, 140, 200],
      ['价税合计', 30, 400, 100], ['备注', 530, 485, 30], ['销方测试有限公司', 110, 485, 200],
      ['91310000987654321B', 110, 515, 200], ['销方开户银行：银行测试有限公司', 600, 485, 350]]);
    var personal = invoice([['电子发票（普通发票）', 350, 30, 300],
      ['购买方信息', 30, 100, 80], ['销售方信息', 530, 100, 80], ['名称', 100, 100, 30],
      ['购方测试有限公司', 210, 100, 200], ['名称', 620, 100, 30], ['张三', 660, 100, 50],
      ['统一社会信用代码', 100, 145, 100], ['91310000123456789A', 210, 145, 200],
      ['纳税人识别号', 620, 145, 100], ['310101199001010019', 760, 145, 200], ['价税合计', 30, 400, 100]]);
    var missing = invoice([['电子发票（普通发票）', 350, 30, 300],
      ['购买方名称：购方测试有限公司', 100, 100, 310], ['91310000987654321B', 760, 145, 200]]);
    var results = [legacy, personal, missing].map(extractByCoordinates);
    return results.map(r => ({ buyer: r.buyerName, seller: r.sellerName }));
  });
  equal(names[0], { buyer: '购方测试有限公司', seller: '销方测试有限公司' }, '旧票下部销方与右侧备注银行');
  equal(names[1], { buyer: '购方测试有限公司', seller: '张三' }, '保留个人销售方');
  equal(names[2], { buyer: '购方测试有限公司', seller: '' }, '缺失销方不能拿购方填充');

  // issue #56：拆字模板（购买方/名称/统一社会 全是单字）+ 横向压缩的长信用代码
  // + 右边缘竖排词 + 顶部整词日期。旧实现里购方代码中心越过动态边界被判成销方，
  // Rule 4 再把购方名称搬到销方；「开票日期」被拆字导致日期全空。
  const splitTemplate = await evaluate(() => {
    var rows = [
      ['2026年11月07日', 1955.8, 145.0, 233.3],
      ['购', 121, 283.3, 35.4], ['买', 121, 324.8, 35.4], ['方', 121, 366.8, 35.4],
      ['名', 205, 283.3, 35.4], ['称', 275.9, 283.3, 35.4],
      ['深圳博雅科技发展有限公司', 295.8, 283.3, 466.7],
      ['统', 205, 324.8, 35.4], ['一', 275.9, 324.8, 35.4],
      ['社', 346.8, 324.8, 35.4], ['会', 417.2, 324.8, 35.4],
      ['91440300MA5FAB1234', 748.7, 324.8, 300.0],
      ['销', 1264.5, 283.3, 35.4], ['售', 1264.5, 324.8, 35.4], ['方', 1264.5, 366.8, 35.4],
      ['名', 1348.5, 283.3, 35.4], ['称', 1419.4, 283.3, 35.4],
      ['上海某某科技有限公司', 1441.7, 283.3, 400.0],
      ['统', 1417.0, 324.8, 35.4], ['一', 1488.0, 324.8, 35.4],
      ['社', 1559.0, 324.8, 35.4], ['会', 1630.0, 324.8, 35.4],
      ['91310115MA1K4AB123', 1886.6, 324.8, 300.0],
      ['备注栏：9', 2401.6, 278.1, 37.5, 206.3],
    ];
    var input = { imgW: 2480, imgH: 1653, text: rows.map(r => r[0]).join('\n'),
      lines: rows.map(r => ({ confidence: 1, words: [{ text: r[0], x: r[1], y: r[2], w: r[3], h: r[4] || 33.3 }] })) };
    var info = extractByCoordinates(input);
    return { date: info.invoiceDate, buyer: info.buyerName, seller: info.sellerName,
      buyerCc: info.buyerCreditCode, sellerCc: info.sellerCreditCode };
  });
  equal(splitTemplate, {
    date: '2026-11-07',
    buyer: '深圳博雅科技发展有限公司',
    seller: '上海某某科技有限公司',
    buyerCc: '91440300MA5FAB1234',
    sellerCc: '91310115MA1K4AB123',
  }, 'issue #56 拆字模板的日期与购销方');

  // issue #68：航空运输电子客票行程单。文字层把发票号码拆到不同文本块，
  // 宽松兜底会取到页面中部的电子客票号码；日期用「填开日期」；
  // 税额/不含税要按「合计 / 增值税税额」拆开，不能套用车票的 0 税额。
  const airItinerary = await evaluate(() => {
    var rows = [
      [['电子发票（航空运输电子客票行程单）', 260, 20, 480, 18]],
      [['发票号码:', 800, 70, 70, 14], ['263187811107378310', 875, 70, 120, 14]],
      [['票价', 520, 270, 36, 14], ['燃油附加费', 575, 270, 70, 14], ['增值税税额', 680, 270, 80, 14],
        ['民航发展基金', 785, 270, 80, 14], ['其他税费', 875, 270, 65, 14], ['合计', 945, 270, 36, 14]],
      [['CNY', 505, 300, 32, 14], ['504.59', 540, 300, 48, 14],
        ['CNY', 565, 300, 32, 14], ['64.22', 600, 300, 48, 14],
        ['CNY', 650, 300, 32, 14], ['51.19', 685, 300, 48, 14],
        ['CNY', 735, 300, 32, 14], ['50.00', 770, 300, 48, 14],
        ['CNY', 820, 300, 32, 14], ['0.00', 855, 300, 48, 14],
        ['CNY', 900, 300, 32, 14], ['670.00', 935, 300, 50, 14]],
      [['电子客票号码:', 100, 360, 100, 14], ['7812173657234', 205, 360, 110, 14],
        ['验证码:', 330, 360, 50, 14], ['8310', 385, 360, 35, 14]],
      [['填开日期:', 700, 640, 70, 14], ['2026年09月22日', 775, 640, 100, 14]],
      [['购买方名称:', 80, 660, 75, 14], ['测试航空服务有限公司', 160, 660, 150, 14],
        ['统一社会信用代码/纳税人识别号:', 320, 660, 190, 14], ['91310000123456789A', 515, 660, 145, 14]],
    ];
    var input = {
      imgW: 1000, imgH: 700,
      // 内容流顺序：发票号码值不在标签之后，逼坐标法取值
      text: '电子发票（航空运输电子客票行程单）\n发票号码:\n电子客票号码:7812173657234\n验证码:8310\n' +
        '填开日期:\n购买方名称:测试航空服务有限公司 统一社会信用代码/纳税人识别号:91310000123456789A',
      lines: rows.map(function(line) {
        return { confidence: 1, words: line.map(function(r) {
          return { text: r[0], x: r[1], y: r[2], w: r[3], h: r[4] };
        }) };
      }),
    };
    var info = extractByCoordinates(input);
    return { invoiceNo: info.invoiceNo, date: info.invoiceDate, type: info.sellerName,
      amountTax: info.amountTax, amountNoTax: info.amountNoTax, taxAmount: info.taxAmount,
      buyer: info.buyerName, buyerCc: info.buyerCreditCode };
  });
  equal(airItinerary, {
    invoiceNo: '263187811107378310',
    date: '2026-09-22',
    type: '机票行程单',
    amountTax: 670,
    amountNoTax: 618.81,
    taxAmount: 51.19,
    buyer: '测试航空服务有限公司',
    buyerCc: '91310000123456789A',
  }, 'issue #68 航空行程单的号码/日期/税额/购方');

  const remarks = await evaluate(() => {
    function extract(withRemark) {
      var rows = [['价税合计（大写）', 40, 400, 120], ['（小写）', 650, 400, 60],
        ['贰佰伍拾圆整', 220, 410, 120], ['¥250.00', 720, 410, 80],
        ['备', 30, 455, 12], ['注', 30, 480, 12], ['开票人：李四', 40, 525, 120]];
      if (withRemark) rows.push(['合同金额250元，按月结算', 60, 425, 240], ['收款银行：测试银行', 60, 445, 220]);
      var input = { imgW: 1000, imgH: 600, text: '', lines: rows.map(function(r) {
        return { confidence: 1, words: [{ text: r[0], x: r[1], y: r[2], w: r[3], h: 12 }] };
      }) };
      return _extractItemNameRemarkByCoords(_buildWords(input.lines, input.imgW, input.imgH), input.imgW, input.imgH).invoiceRemark;
    }
    // issue #56：无合计锚点、竖排「备/注」标签在备注框下部、正文在标签上方、
    // 页脚取值与标签字交错（开/票/张三/人/：）——页脚既不能混进备注，也不能按 x 排序拼出错序文本
    function sample(hasLabel, withAmounts) {
      var content = '购买方名称:测试公司;纳税人识别号:91310000123456789A;地址:测试地址;开户行及账号:测试银行1234567890';
      var lines = [];
      if (withAmounts) lines.push(
        { confidence: 1, words: [
          { text: '¥', x: 1775.0, y: 1080.8, w: 16.7, h: 33.3 },
          { text: '1,250.00', x: 1808.3, y: 1080.8, w: 100.0, h: 33.3 }] },
        { confidence: 1, words: [{ text: '（壹仟贰佰伍拾圆整）', x: 222.0, y: 1149.8, w: 500.0, h: 33.3 }] });
      lines.push({ confidence: 1, words: [{ text: content, x: 187.9, y: 1226.8, w: 1600.0, h: 33.3 }] });
      if (hasLabel) lines.push({ confidence: 1, words: [
        { text: '备', x: 121.0, y: 1296.8, w: 35.4, h: 33.3 },
        { text: '注', x: 121.0, y: 1364.8, w: 35.4, h: 33.3 }] });
      lines.push({ confidence: 1, words: [
        { text: '开', x: 205.5, y: 1572.3, w: 35.4, h: 33.3 },
        { text: '票', x: 276.4, y: 1572.3, w: 35.4, h: 33.3 },
        { text: '张三', x: 333.5, y: 1576.8, w: 100.0, h: 33.3 },
        { text: '人', x: 347.3, y: 1572.3, w: 35.4, h: 33.3 },
        { text: '：', x: 417.7, y: 1572.3, w: 35.4, h: 33.3 }] });
      return _extractItemNameRemarkByCoords(_buildWords(lines, 2480, 1653), 2480, 1653).invoiceRemark;
    }
    return [extract(false), extract(true), sample(true, true), sample(false, false),
      _isFooterLineText('开票金额合计人民币'), _isFooterLineText('开票张三人：')];
  });
  equal(remarks[0], '', '空备注不混入基线较低的大写/数字金额');
  equal(remarks[1], '合同金额250元，按月结算 收款银行：测试银行', '居中备注标签上方的正文及正文金额保留');
  equal(remarks[2], '购买方名称:测试公司;纳税人识别号:91310000123456789A;地址:测试地址;开户行及账号:测试银行1234567890',
    'issue #56 无锚点时取标签上方正文，交错页脚不混入');
  equal(remarks[3], '购买方名称:测试公司;纳税人识别号:91310000123456789A;地址:测试地址;开户行及账号:测试银行1234567890',
    'issue #56 无标签兜底同样剔除交错页脚行');
  equal([remarks[4], remarks[5]], [false, true], '交错页脚识别不误伤正文');

  await evaluate(() => {
    window.reviewSetup = function(cols, reverse, ordinal) {
      var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
      S.files = ['A', 'B', 'C'].map(name => createFileObj({ name: name, type: 'image', previewUrl: svg, ow: 250, oh: 350 }));
      S.files[1].copies = 3;
      S.layout = { cols: cols, rows: 1 };
      document.getElementById('pageOrder').value = reverse ? 'reverse' : 'normal';
      var matches = [];
      getActiveFiles().forEach(function(f, i) { if (f === S.files[1]) matches.push(i); });
      var pos = matches[ordinal];
      S.currentPage = Math.floor(pos / cols);
      S.selectedSlot = pos % cols;
      updatePreview();
    };
    window.reviewSelected = function() {
      return { name: getSelectedFileObj()?.name, ordinal: captureSlotSelection()?.ordinal,
        page: S.currentPage, slot: S.selectedSlot, active: getActiveFiles().map(f => f.name) };
    };
  });
  equal(await evaluate(() => { reviewSetup(5, false, 1); setSlotCopies(1); return reviewSelected(); }),
    { name: 'B', ordinal: 0, page: 0, slot: 1, active: ['A', 'B', 'C'] }, '减少副本后仍选中原票');
  equal(await evaluate(() => { reviewSetup(2, false, 2); setSlotCopies(1); return reviewSelected(); }),
    { name: 'B', ordinal: 0, page: 0, slot: 1, active: ['A', 'B', 'C'] }, '跨页副本减少');
  equal(await evaluate(() => { reviewSetup(2, true, 2); setSlotCopies(1); return reviewSelected(); }),
    { name: 'B', ordinal: 0, page: 0, slot: 1, active: ['C', 'B', 'A'] }, '倒序副本减少');
  equal(await evaluate(() => { reviewSetup(2, false, 1); setSlotCopies(3); return captureSlotSelection().ordinal; }), 1, '份数不变保留副本序号');
  equal(await evaluate(() => { reviewSetup(2, false, 2); _ctxIdx = 0; ctxSetCopies(3); return getSelectedFileObj().name; }), 'B', '右键修改前面的票仍保留选中');
  equal(await evaluate(() => { reviewSetup(2, false, 2); setAllCopies({ stopPropagation() {} }, 1); return getSelectedFileObj().name; }), 'B', '批量份数保持选中');
  equal(await evaluate(() => { reviewSetup(2, false, 2); openSlotInvModal(); document.getElementById('mCopies').value = 1; confirmInvModal(); return reviewSelected(); }),
    { name: 'B', ordinal: 0, page: 0, slot: 1, active: ['A', 'B', 'C'] }, '自定义弹窗份数保持选中');
  equal(await evaluate(() => { reviewSetup(5, false, 1); setSlotCopies(1); deleteSlotInvoice(); return S.files.map(f => f.name); }), ['A', 'C'], '份数减少后删除原票');

  // 单票份数的唯一入口是浮动工具条「份数」按钮（issue #60 起双击票面不再设份数）
  await evaluate(() => { reviewSetup(3, false, 0); S.files[1].copies = 1; closeSlotCopyMenu(); selectSlot(1); });
  const copiesBtn = await evaluate(() => { var r = document.getElementById('slotCopiesBtn').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
  await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', ...copiesBtn, button: 'left', clickCount: 1 });
  await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', ...copiesBtn, button: 'left', clickCount: 1 });
  equal(await evaluate(() => document.getElementById('slotCopyMenu').classList.contains('hidden')), false, '工具条份数按钮打开菜单');
  const item = await evaluate(() => { var r = document.querySelector('#slotCopyMenu [data-n="3"]').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
  await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', ...item, button: 'left', clickCount: 1 });
  await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', ...item, button: 'left', clickCount: 1 });
  equal(await evaluate(() => ({ copies: S.files[1].copies, selected: getSelectedFileObj().name })), { copies: 3, selected: 'B' }, '菜单真实鼠标点击设份数');

  // 双击票面只做选中、不再弹份数菜单（issue #60：双击入口已移除，勿回归）
  // 鼠标落点取槽位下部，避开浮动工具条骑在票面上沿的区域
  async function slotPoint(idx) {
    return evaluate(idx => {
      var r = document.querySelector('.invoice-slot[data-slot-idx="' + idx + '"]').getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.bottom - 30 };
    }, idx);
  }
  async function mouse(type, point, clickCount = 1) {
    await cdp('Input.dispatchMouseEvent', { type, ...point, button: 'left', clickCount });
  }
  async function click(point) {
    await mouse('mousePressed', point);
    await mouse('mouseReleased', point);
  }
  async function copyMenuOpen() {
    return evaluate(() => !document.getElementById('slotCopyMenu').classList.contains('hidden'));
  }

  await evaluate(() => { reviewSetup(3, false, 0); S.files[1].copies = 1; S.selectedSlot = -1; closeSlotCopyMenu(); updatePreview(); });
  const point = await slotPoint(1);
  for (let count = 1; count <= 2; count++) {
    await mouse('mousePressed', point, count);
    await mouse('mouseReleased', point, count);
    await delay(60);
  }
  equal(await copyMenuOpen(), false, '双击票面不再弹份数菜单');
  equal(await evaluate(() => S.selectedSlot), 1, '双击票面仍选中该票');

  const toolbarBtn = await evaluate(() => { var r = document.getElementById('slotCopiesBtn').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
  await click(toolbarBtn);
  equal(await copyMenuOpen(), true, '选中票面后工具条可打开份数菜单');
  await click(await slotPoint(2));
  equal(await copyMenuOpen(), false, '点击其它票关闭份数菜单');

  // 窄格子收成图标要按「非 compact 固有宽度」判定：读上一档宽度会来回翻转，奇数格停在 395 宽压邻格
  const tbAudit = await evaluate(() => {
    var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
    S.feat.reimburse = false; S.feat.pasteMode = false;
    S.layout = { cols: 3, rows: 3 };
    var per = getPerPage(getSettings());
    S.files = Array.from({ length: per }, (_, i) => createFileObj({ name: 'p' + i + '.png', type: 'image', previewUrl: svg, ow: 250, oh: 350 }));
    S.currentPage = 0; updatePreview();
    var out = [];
    for (var i = 0; i < per; i++) {
      selectSlot(i);
      var el = document.querySelector('.invoice-slot[data-slot-idx="' + i + '"]');
      var tb = document.getElementById('slotToolbar');
      out.push({ compact: tb.classList.contains('compact'), fits: tb.offsetWidth + 8 <= el.offsetWidth });
    }
    selectSlot(-1);
    return out;
  });
  equal(tbAudit.length, 9, '3×3 槽位数');
  equal(tbAudit.every(x => x.compact && x.fits), true, '3×3 工具条全程收成图标且不压邻格');

  // 工具条容器 pointer-events:none，点内边距会穿透成预览底：不能当成「点空白处」清掉选中
  await evaluate(() => { reviewSetup(2, false, 0); S.files.forEach(f => { f.copies = 1; }); updatePreview(); selectSlot(1); });
  const tbPad = await evaluate(() => { var r = document.getElementById('slotToolbar').getBoundingClientRect(); return { x: Math.round(r.left + 2), y: Math.round(r.top + 2) }; });
  await click(tbPad);
  equal(await evaluate(() => ({ sel: S.selectedSlot, hidden: document.getElementById('slotToolbar').classList.contains('hidden') })), { sel: 1, hidden: false }, '点工具条内边距不取消选中');
  const blankHit = await evaluate(() => { var r = document.getElementById('previewWrap').getBoundingClientRect(); return { x: Math.round(r.right - 12), y: Math.round(r.bottom - 12) }; });
  await click(blankHit);
  equal(await evaluate(() => S.selectedSlot), -1, '点预览空白仍取消选中');

  // issue #64：Ctrl+点击 / 拖框多选，滚轮与工具条批量作用于全部选中票（仅当前页）
  const multi = await evaluate(() => {
    var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
    function setup() {
      S.feat.reimburse = false; S.feat.pasteMode = false; S.feat.photoMode = false;
      S.layout = { cols: 1, rows: 2 };
      S.files = ['A', 'B'].map(function(n) {
        return createFileObj({ name: n + '.png', type: 'image', previewUrl: svg, ow: 250, oh: 350 });
      });
      S.currentPage = 0;
      selectSlot(-1);
      updatePreview();
    }
    function slot(idx) { return document.querySelector('.invoice-slot[data-slot-idx="' + idx + '"]'); }
    function ctrlClick(idx) {
      slot(idx).dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0, ctrlKey: true }));
    }
    var out = {};
    setup();
    selectSlot(0);
    ctrlClick(1);
    out.selected = getSelectedSlotIndices();
    slot(1).dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -100 }));
    out.scaled = [S.files[0].slotScale, S.files[1].slotScale];
    resetSlotAdj();
    out.reset = [S.files[0].slotScale, S.files[1].slotScale];
    rotateSelected();
    out.rotated = [S.files[0].rotation, S.files[1].rotation];

    setup();
    selectSlot(0);
    ctrlClick(1);
    setSlotCopies(2);
    out.copies = [S.files[0].copies, S.files[1].copies];

    setup();
    var box = document.querySelector('.preview-container');
    var c = box.getBoundingClientRect();
    var s0 = slot(0).getBoundingClientRect();
    var start = { clientX: Math.max(c.left + 1, s0.left - 3), clientY: Math.max(c.top + 1, s0.top - 3) };
    var end = { clientX: c.right - 2, clientY: c.bottom - 2 };
    box.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0, clientX: start.clientX, clientY: start.clientY }));
    document.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: end.clientX, clientY: end.clientY }));
    document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: end.clientX, clientY: end.clientY }));
    out.marquee = getSelectedSlotIndices();
    out.marqueePrimary = S.selectedSlot;

    // 纸张外灰底起框：用户直觉上的「预览空白处」，起点在纸面之外也要能框选
    setup();
    var wrapEl = document.getElementById('previewWrap');
    var wr = wrapEl.getBoundingClientRect();
    var pc = document.querySelector('.preview-container').getBoundingClientRect();
    var gStart = { clientX: wr.left + 2, clientY: wr.top + 2 };
    out.grayOutsidePaper = gStart.clientX < pc.left || gStart.clientY < pc.top;
    wrapEl.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0, clientX: gStart.clientX, clientY: gStart.clientY }));
    document.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: pc.right - 2, clientY: pc.bottom - 2 }));
    document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: pc.right - 2, clientY: pc.bottom - 2 }));
    out.grayMarquee = getSelectedSlotIndices();

    deleteSlotInvoice();
    out.afterDelete = S.files.length;
    out.afterDeleteSel = S.selectedSlot;
    return out;
  });
  equal(multi.selected, [0, 1], 'Ctrl+点击多选两个槽位');
  equal(multi.scaled, [1.05, 1.05], '滚轮同步缩放全部选中票');
  equal(multi.reset, [1, 1], '工具条重置作用于全部选中票');
  equal(multi.rotated, [90, 90], '工具条旋转作用于全部选中票');
  equal(multi.copies, [2, 2], '工具条份数作用于全部选中票');
  equal(multi.marquee, [0, 1], '拖框选中当前页两张票');
  equal(multi.marqueePrimary, 0, '拖框后首张为主选中');
  equal(multi.grayOutsidePaper, true, '灰底起框用例起点在纸面外');
  equal(multi.grayMarquee, [0, 1], '纸张外灰底起框也能选中两张票');

  // issue #64 复核：合成事件会绕过命中测试，这里用真实鼠标事件从纸张外灰底起框
  await evaluate(() => {
    var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
    S.feat.reimburse = false; S.feat.pasteMode = false; S.feat.photoMode = false;
    S.layout = { cols: 1, rows: 2 };
    S.files = ['A', 'B'].map(function(n) {
      return createFileObj({ name: n + '.png', type: 'image', previewUrl: svg, ow: 250, oh: 350 });
    });
    S.currentPage = 0;
    selectSlot(-1);
    updatePreview();
  });
  const grayGeo = await evaluate(() => {
    var w = document.getElementById('previewWrap').getBoundingClientRect();
    var c = document.querySelector('.preview-container').getBoundingClientRect();
    var sx = w.left + 4, sy = w.top + 4;
    var target = document.elementFromPoint(sx, sy);
    return { start: { x: sx, y: sy }, end: { x: c.right - 4, y: c.bottom - 4 },
      outside: sx < c.left || sy < c.top, target: target ? target.id : target.tagName };
  });
  equal(grayGeo.outside, true, '真实鼠标用例起点在纸面外');
  equal(grayGeo.target, 'previewWrap', '灰底落点命中预览容器而非票面');
  await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', ...grayGeo.start, button: 'left', buttons: 1, clickCount: 1 });
  await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: (grayGeo.start.x + grayGeo.end.x) / 2, y: (grayGeo.start.y + grayGeo.end.y) / 2, button: 'left', buttons: 1 });
  await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', ...grayGeo.end, button: 'left', buttons: 1 });
  const marqueeBox = await evaluate(() => {
    var el = document.querySelector('.slot-marquee');
    if (!el) return null;
    var r = el.getBoundingClientRect();
    return { left: Math.round(r.left), top: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height) };
  });
  assert.ok(marqueeBox && marqueeBox.width > 100 && marqueeBox.height > 100, '拖框虚线框可见');
  equal({ left: marqueeBox.left, top: marqueeBox.top },
    { left: Math.round(grayGeo.start.x), top: Math.round(grayGeo.start.y) }, '虚线框与鼠标起点对齐');
  await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', ...grayGeo.end, button: 'left', buttons: 0, clickCount: 1 });
  equal(await evaluate(() => getSelectedSlotIndices()), [0, 1], '真实鼠标灰底拖框选中两张票');

  // 预览放大并滚动后起框：选框要补滚动偏移，仍贴住鼠标起点
  await evaluate(() => { S.viewZoom = 200; updatePreview(); });
  const scrollGeo = await evaluate(() => {
    var w = document.getElementById('previewWrap');
    w.scrollTop = 60; w.scrollLeft = 30;
    var r = w.getBoundingClientRect();
    return { start: { x: r.left + 4, y: r.top + 4 }, end: { x: r.left + 260, y: r.top + 260 },
      scrolled: w.scrollTop > 0 || w.scrollLeft > 0 };
  });
  equal(scrollGeo.scrolled, true, '放大后预览可滚动');
  await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', ...scrollGeo.start, button: 'left', buttons: 1, clickCount: 1 });
  await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', ...scrollGeo.end, button: 'left', buttons: 1 });
  const scrolledBox = await evaluate(() => {
    var el = document.querySelector('.slot-marquee');
    var r = el.getBoundingClientRect();
    return { left: Math.round(r.left), top: Math.round(r.top) };
  });
  equal(scrolledBox, { left: Math.round(scrollGeo.start.x), top: Math.round(scrollGeo.start.y) }, '滚动后虚线框仍贴住鼠标起点');
  await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', ...scrollGeo.end, button: 'left', buttons: 0, clickCount: 1 });
  await evaluate(() => { S.viewZoom = 0; updatePreview(); });
  equal([multi.afterDelete, multi.afterDeleteSel], [0, -1], '工具条删除批量移除选中票并清空选中');

  // 删除后按文件对象重定位选中：槽位序号会整体前移，沿用旧索引会指到别的票
  const rmState = await evaluate(() => {
    var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
    function setup(n) {
      S.feat.reimburse = false; S.feat.pasteMode = false;
      S.layout = { cols: 2, rows: 1 };
      S.files = Array.from({ length: n }, (_, i) => createFileObj({ name: 'r' + i + '.png', type: 'image', previewUrl: svg, ow: 250, oh: 350 }));
      S.currentPage = 0; updatePreview();
    }
    function snap() {
      var f = getSelectedFileObj();
      return { sel: S.selectedSlot, name: f ? f.name : null, tbHidden: document.getElementById('slotToolbar').classList.contains('hidden') };
    }
    var out = {};
    setup(3); selectSlot(0); rmFile(0); out.rmSelected = snap();
    setup(1); selectSlot(0); rmFile(0); out.rmLast = snap();
    setup(3); selectSlot(1); rmFile(0); out.rmBefore = snap();
    setup(3); selectSlot(1); rmFile(2); out.rmAfter = snap();
    setup(3); selectSlot(1); deleteSelected(); out.bulkCleared = snap();
    selectSlot(-1);
    return out;
  });
  equal(rmState.rmSelected, { sel: -1, name: null, tbHidden: true }, '删除选中票后清空选中');
  equal(rmState.rmLast, { sel: -1, name: null, tbHidden: true }, '删空后工具条隐藏');
  equal(rmState.rmBefore, { sel: 0, name: 'r1.png', tbHidden: false }, '删除前面的票后选中跟随原对象');
  equal(rmState.rmAfter, { sel: 1, name: 'r1.png', tbHidden: false }, '删除后面的票不动选中');
  equal(rmState.bulkCleared, { sel: -1, name: null, tbHidden: true }, '批量删除后清空选中且工具条隐藏');

  // 排序 / 列表重排会让预览槽位换票，选中必须按对象跟随
  const reorderState = await evaluate(() => {
    var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
    function setup(dates) {
      S.feat.reimburse = false; S.feat.pasteMode = false;
      S.layout = { cols: 3, rows: 1 };
      S.files = dates.map((d, i) => createFileObj({ name: 'o' + i + '.png', type: 'image', previewUrl: svg, ow: 250, oh: 350, invoiceDate: d }));
      S.currentPage = 0; updatePreview();
    }
    function snap() {
      var f = getSelectedFileObj();
      return { sel: S.selectedSlot, name: f ? f.name : null, order: getActiveFiles().map(o => o.name).join(',') };
    }
    var out = {};
    setup(['2026-01-03', '2026-01-01', '2026-01-02']); selectSlot(1); sortByDate(1); out.sortDate = snap();
    setup(['2026-01-03', '2026-01-01', '2026-01-02']); selectSlot(0); swapFiles(0, 2); out.swapList = snap();
    setup(['2026-01-03', '2026-01-01', '2026-01-02']); selectSlot(0); moveFileTo(0, 2, 'after'); out.moveList = snap();
    selectSlot(-1);
    return out;
  });
  equal(reorderState.sortDate, { sel: 0, name: 'o1.png', order: 'o1.png,o2.png,o0.png' }, '日期排序后选中跟随原票');
  equal(reorderState.swapList, { sel: 2, name: 'o0.png', order: 'o2.png,o1.png,o0.png' }, '列表对调后选中跟随原票');
  equal(reorderState.moveList, { sel: 2, name: 'o0.png', order: 'o1.png,o2.png,o0.png' }, '列表插入后选中跟随原票');

  // issue #70：相邻槽位的顺位插入与对调等价（近侧还是空操作），落点统一按对调提示；
  // 非相邻槽位才给「松开即插入」，避免用户看到「＋ 插入」去点按钮
  const slotDrag = await evaluate(() => {
    var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
    function setup(rows) {
      S.feat.reimburse = false; S.feat.pasteMode = false; S.feat.photoMode = false;
      S.files = ['A', 'B', 'C'].slice(0, rows).map(function(n) {
        return createFileObj({ name: n + '.png', type: 'image', previewUrl: svg, ow: 250, oh: 350 });
      });
      S.layout = { cols: 1, rows: rows };
      S.currentPage = 0;
      document.getElementById('pageOrder').value = 'forward';
      selectSlot(-1);
      updatePreview();
    }
    function fire(el, type, x, y) {
      el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, clientX: x, clientY: y, button: 0, buttons: type === 'mouseup' ? 0 : 1 }));
    }
    function drag(fromIdx, toIdx, ratio) {
      var slots = document.querySelectorAll('.invoice-slot');
      var rf = slots[fromIdx].getBoundingClientRect(), rt = slots[toIdx].getBoundingClientRect();
      var tx = rt.left + rt.width / 2, ty = rt.top + rt.height * ratio;
      fire(slots[fromIdx], 'mousedown', rf.left + rf.width / 2, rf.top + rf.height / 2);
      fire(document, 'mousemove', tx, rt.top + rt.height / 2);
      fire(document, 'mousemove', tx, ty);
      var state = {
        zone: _slotDrag && _slotDrag.dropZone,
        insertCls: slots[toIdx].classList.contains('drop-insert'),
        hint: getComputedStyle(slots[toIdx], '::after').content.replace(/"/g, '')
      };
      fire(document, 'mouseup', tx, ty);
      return { state: state, order: S.files.map(function(f) { return f.name; }).join(','), toast: document.getElementById('toast').textContent };
    }
    var out = {};
    setup(2);
    out.adjacentEdge = drag(1, 0, 0.1);
    setup(3);
    out.farInsert = drag(2, 0, 0.85);
    return out;
  });
  equal([slotDrag.adjacentEdge.state.zone, slotDrag.adjacentEdge.state.insertCls, slotDrag.adjacentEdge.state.hint],
    ['swap', false, '⇅ 松开即对调'], '相邻槽位边缘不显示插入，提示松开即对调');
  equal([slotDrag.adjacentEdge.order, slotDrag.adjacentEdge.toast], ['B.png,A.png', '已互换位置'], '相邻槽位边缘松手按对调执行');
  equal([slotDrag.farInsert.state.zone, slotDrag.farInsert.state.insertCls, slotDrag.farInsert.state.hint],
    ['after', true, '松开即插入'], '非相邻槽位边缘提示松开即插入');
  equal([slotDrag.farInsert.order, slotDrag.farInsert.toast], ['A.png,C.png,B.png', '已调整顺序'], '非相邻槽位边缘松手顺位插入');

  // 勾选变化同样改变排版成员：取消勾选的票移出排版，选中要么跟随、要么清空
  const checkState = await evaluate(() => {
    var svg = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="250" height="350"><rect width="250" height="350" fill="red"/></svg>');
    function setup(n) {
      S.feat.reimburse = false; S.feat.pasteMode = false;
      S.layout = { cols: 3, rows: 1 };
      S.files = Array.from({ length: n }, (_, i) => createFileObj({ name: 'c' + i + '.png', type: 'image', previewUrl: svg, ow: 250, oh: 350 }));
      S.currentPage = 0; updatePreview();
    }
    function snap() {
      var f = getSelectedFileObj();
      return { sel: S.selectedSlot, name: f ? f.name : null, tbHidden: document.getElementById('slotToolbar').classList.contains('hidden') };
    }
    var out = {};
    setup(3); selectSlot(2); togCheck(0); out.uncheckBefore = snap();
    setup(3); selectSlot(0); togCheck(0); out.uncheckSelected = snap();
    setup(3); selectSlot(1); deselectAll(); out.deselectAll = snap();
    selectSlot(-1);
    return out;
  });
  equal(checkState.uncheckBefore, { sel: 1, name: 'c2.png', tbHidden: false }, '取消勾选前面的票后选中跟随原票');
  equal(checkState.uncheckSelected, { sel: -1, name: null, tbHidden: true }, '取消勾选选中票后清空选中');
  equal(checkState.deselectAll, { sel: -1, name: null, tbHidden: true }, '全部取消勾选后清空选中');

  // issue #62：双面 + 逐份按源文件边界补空白页；预览 / 保存 PDF 不补
  const duplex = await evaluate(() => {
    var mk = function (p) { return { id: p, name: p, _filePath: p, previewUrl: 'data:image/png;base64,AAAA', ow: 100, oh: 100, rotation: 0, type: 'image' }; };
    var a = mk('C:/a.jpg'), b = mk('C:/b.jpg');
    var flags = function (pages) { return pages.map(function (p) { return p === null; }); };
    var s = getSettings();
    s.rows = 1; s.cols = 1; s.copies = 1; s.duplex = true; s.collate = true;
    s.reimburseMode = false; s.photoMode = false; s.pasteMode = false;
    var reqPrint = buildLayoutRequest([a, b], s, null, { forPrint: true });
    var reqSave = buildLayoutRequest([a, b], s);
    s.copies = 2;
    var reqMoreCopies = buildLayoutRequest([a, b], s, null, { forPrint: true });
    return {
      oneUp: flags(padDuplexSeparators([[a], [b]])),
      sameFile: flags(padDuplexSeparators([[a], [a]])),
      printBlanks: reqPrint.pages.filter(function (p) { return !!p.blank; }).length,
      saveBlanks: reqSave.pages.filter(function (p) { return !!p.blank; }).length,
      printPages: reqPrint.pages.length,
      savePages: reqSave.pages.length,
      copiesStable: JSON.stringify(reqMoreCopies.pages) === JSON.stringify(reqPrint.pages)
    };
  });
  equal(duplex.oneUp, [false, true, false, true], '双面逐份：跨文件边界补空白页且末尾补齐偶数页');
  equal(duplex.sameFile, [false, false], '双面逐份：同一文件多页不插空白页');
  equal({ print: duplex.printBlanks, save: duplex.saveBlanks, printPages: duplex.printPages, savePages: duplex.savePages },
    { print: 2, save: 0, printPages: 4, savePages: 2 }, '双面逐份：仅打印请求含空白分隔页');
  equal(duplex.copiesStable, true, '双面逐份：改份数不改变 pages，PDF 缓存不误失效');
  // 启动恢复期：文件列表恢复中禁止落盘，避免 filePaths 被残缺 S.files 覆盖
  const restoreLock = await evaluate(() => {
    var before = localStorage.getItem('ticketchan-settings');
    _restoringFileList = true;
    _restoreSavePending = false;
    saveSettings();
    var blocked = _restoreSavePending === true;
    var unchanged = localStorage.getItem('ticketchan-settings') === before;
    _restoringFileList = false;
    _restoreSavePending = false;
    return blocked && unchanged;
  });
  equal(restoreLock, true, '文件列表恢复期 saveSettings 挂起，不写残缺快照');
  // printMode 旧键迁移：设置体写入失败时保留旧键，下次启动可再迁移
  const migrateFallback = await evaluate(() => {
    var settingsBefore = localStorage.getItem('ticketchan-settings');
    var pmBefore = localStorage.getItem('ticketchan-print-mode');
    var selectBefore = document.getElementById('printMode').value;
    localStorage.setItem('ticketchan-print-mode', 'confirm');
    localStorage.removeItem('ticketchan-settings');
    var origSetItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function () { throw new Error('quota'); };
    try { migrateLegacyPrintMode(); } finally { Storage.prototype.setItem = origSetItem; }
    var kept = localStorage.getItem('ticketchan-print-mode') === 'confirm';
    if (settingsBefore === null) localStorage.removeItem('ticketchan-settings');
    else localStorage.setItem('ticketchan-settings', settingsBefore);
    if (pmBefore === null) localStorage.removeItem('ticketchan-print-mode');
    else localStorage.setItem('ticketchan-print-mode', pmBefore);
    document.getElementById('printMode').value = selectBefore;
    return kept;
  });
  equal(migrateFallback, true, 'printMode 迁移写入失败时保留旧键');

  await closeBrowser();
  console.log('PASS: ' + checks + ' regression checks');
}

run().catch(error => { console.error(error); process.exitCode = 1; }).finally(async () => {
  if (socket) socket.close();
  browser.kill();
  await delay(200);
  // 只清理本次测试创建且已核对位于系统临时目录的 profile。
  if (path.dirname(profile) === path.resolve(os.tmpdir()) && path.basename(profile).startsWith('ticketchan-regression-')) {
    try { fs.rmSync(profile, { recursive: true, force: true }); } catch {}
  }
});
