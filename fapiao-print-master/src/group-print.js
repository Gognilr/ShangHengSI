var groupPapers = {
  a4: { label: 'A4 纵向', width: 210, height: 297 },
  'a4-landscape': { label: 'A4 横向', width: 297, height: 210 },
  voucher: { label: '凭证纸', width: 240, height: 140 },
  a5: { label: 'A5 纵向', width: 148, height: 210 },
  b5: { label: 'B5 纵向', width: 176, height: 250 },
  letter: { label: 'Letter 纵向', width: 216, height: 279 },
  legal: { label: 'Legal 纵向', width: 216, height: 356 }
};
var detectedPaperOrder = ['a4', 'a4-landscape', 'voucher'];
var invoicePaperOverrides = new WeakMap();
var outputPaperOverrides = new Map();
var submittedGroupViews = new Map();
var activeInvoiceGroup = '';
var activeGroupInvoice = null;
var manualInvoiceLayout = false;
var groupRefreshQueued = false;
var groupView = null;
var lastSubmittedPaper = '';

function groupSourceSize(file) {
  if (file.type !== 'pdf' && file.type !== 'ofd') return null;
  var dpi = file.renderDpi;
  if (![file.ow, file.oh, dpi].every(function(n) { return Number.isFinite(n) && n > 0; })) return null;
  return [file.ow * 25.4 / dpi, file.oh * 25.4 / dpi];
}

function suggestedGroupPaper(file) {
  var size = groupSourceSize(file);
  if (!size) return '';
  // 与网页排版的毫米口径和双边 1 mm 容差一致。PDF 预览尺寸已含原件方向。
  function matches(w, h) { return Math.abs(size[0] - w) <= 1 && Math.abs(size[1] - h) <= 1; }
  if (matches(210, 297)) return 'a4';
  if (matches(297, 210)) return 'a4-landscape';
  if (matches(210, 140) || matches(215, 139) || matches(240, 140)) return 'voucher';
  return '';
}

function groupLayout(paper, settings) {
  var size = groupPapers[paper];
  // 自动模式一张票面一页、只缩不放。纸型覆盖只改排版纸张，不改原尺寸、票面或旋转。
  return Object.assign({}, settings, {
    paperW: size.width, paperH: size.height, customPaper: paper === 'voucher',
    reimburseMode: false, pasteMode: false, photoMode: false, cols: 1, rows: 1,
    marginTop: paper === 'voucher' ? 3 : 0, marginBottom: paper === 'voucher' ? 3 : 0,
    marginLeft: paper === 'voucher' ? 15 : 0, marginRight: paper === 'voucher' ? 5 : 0, gapH: 0, gapV: 0,
    fitMode: 'shrink', globalRotation: '0', trimWhite: false,
    cutline: false, border: false, number: false, watermark: false,
    pageNum: false, printDate: false, footerText: '', footerMargin: 0
  });
}

function mayUseAutoGroups() {
  // 原有手工纸型与相纸、报销单、粘贴单各自保留其工作流。
  return !manualInvoiceLayout && !S.feat.photoMode && !S.feat.reimburse && !S.feat.pasteMode &&
    document.getElementById('paperSize').value !== 'custom';
}

function invoiceGroupFiles() {
  var files = getCheckedFiles().filter(function(file) { return !file._xmlInvoice && !file._placeholder; });
  if (document.getElementById('pageOrder').value === 'reverse') files.reverse();
  return files;
}

function preparePaperGroups(files) {
  var byPaper = new Map();
  files.forEach(function(file) {
    var key = invoicePaperOverrides.get(file) || suggestedGroupPaper(file) || 'pending';
    if (!byPaper.has(key)) byPaper.set(key, []);
    byPaper.get(key).push(file);
  });
  return detectedPaperOrder.concat(['pending']).filter(function(key) {
    return byPaper.has(key);
  }).map(function(key) {
    return { key: key, paper: key === 'pending' ? '' : (outputPaperOverrides.get(key) || key),
      files: byPaper.get(key) };
  });
}

function groupPaperOptions(list, value, placeholder) {
  return (placeholder ? '<option value="">' + placeholder + '</option>' : '') +
    list.map(function(key) {
      var paper = groupPapers[key];
      return '<option value="' + key + '"' + (key === value ? ' selected' : '') + '>' +
        paper.label + ' · ' + paper.width + ' × ' + paper.height + ' mm</option>';
    }).join('');
}

function groupTitle(key) {
  return key === 'pending' ? '待确认' : groupPapers[key].label;
}

function groupThumb(file) {
  var url = file && file.previewUrl;
  // 导入管线已生成本机栅格图；不发网络请求，不输出绝对路径。
  return typeof url === 'string' && /^data:image\/(?:png|jpe?g|bmp|webp);base64,/i.test(url) ? url : '';
}

function groupInvoiceTitle(file, index) {
  return (file._pdfSourceName || file.name || '未命名票据') +
    (file._pdfPageIdx >= 0 ? ' · 第 ' + (file._pdfPageIdx + 1) + ' 页' : '') + ' · 本批 #' + (index + 1);
}

function groupInvoiceSubtitle(file) {
  var pieces = [];
  var type = resolveInvoiceType(file);
  if (type && type !== '发票') pieces.push(type);
  if (file.sellerName && !file._isTicket) pieces.push(file.sellerName);
  if (file._multiPageInvoice && file._multiPageInvoice.pageNo > 1) pieces.push('续页');
  if (!isMultiPageDetail(file) && Number.isFinite(file.amountTax) && file.amountTax !== 0) {
    pieces.push('价税合计 ¥' + file.amountTax.toFixed(2));
  }
  var number = String(file.invoiceNo || '').replace(/\s+/g, '');
  if (number.length > 4) pieces.push('尾号 ' + number.slice(-4));
  return pieces.join(' · ') || String(file.type || '票据').toUpperCase();
}

function scheduleInvoiceGroups() {
  if (groupRefreshQueued) return;
  groupRefreshQueued = true;
  requestAnimationFrame(function() {
    groupRefreshQueued = false;
    renderInvoiceGroups();
  });
}

function toggleInvoiceLayout() {
  if (manualInvoiceLayout || !mayUseAutoGroups()) {
    manualInvoiceLayout = false;
    if (!mayUseAutoGroups()) {
      toast('请先退出专用排版模式或选择标准纸张');
      return;
    }
  } else {
    manualInvoiceLayout = true;
  }
  updatePreview();
  renderInvoiceGroups();
}

function renderInvoiceGroups() {
  var host = document.getElementById('autoGroupWorkspace');
  var sidebar = document.getElementById('autoGroupSidebar');
  var groupList = document.getElementById('autoInvoiceRows');
  var files = invoiceGroupFiles();
  var modeButton = document.getElementById('groupPrintBtn');
  var wasEnabled = !host.hidden;
  var enabled = files.length > 0 && mayUseAutoGroups();
  if (enabled && host.hidden && !parametersPane.hidden) {
    // 导入即把舞台给分组，打印设备仍可从工具栏打开。
    if (!narrowParameters.matches) wideParametersOpen = false;
    setParametersOpen(false, false);
  }
  host.hidden = !enabled;
  sidebar.hidden = !enabled;
  document.getElementById('queueHeading').textContent = enabled ? '本组票据' : '本批票据';
  host.closest('.main-layout').classList.toggle('group-sidebar-active', enabled);
  document.getElementById('stAutoGroups').hidden = !enabled;
  document.querySelector('.sidebar-tab[data-panel="settings"]').textContent = enabled ? '手动排版参数' : '纸张与排版';
  host.parentElement.classList.toggle('auto-groups-active', enabled);
  document.getElementById('workspaceFooter').classList.toggle('auto-groups-active', enabled);
  modeButton.hidden = !files.length;
  modeButton.textContent = enabled ? '手动排版' : '自动分组';
  document.getElementById('printBtn').hidden = enabled;
  // 自动模式中的顶部通用「保存 PDF」不能绕开各组指定纸型。
  document.getElementById('savePdfBtn').hidden = enabled;
  // 退出分组后视口刚恢复可见，用真实尺寸重新排版，避免隐藏状态下算出空白预览。
  if (wasEnabled && !enabled) updatePreview();
  if (!files.length) {
    if (!S.files.some(function(file) { return !file._xmlInvoice && !file._placeholder; })) {
      activeInvoiceGroup = '';
      activeGroupInvoice = null;
      outputPaperOverrides.clear();
      submittedGroupViews.clear();
    }
    host.replaceChildren();
    groupList.replaceChildren();
    return;
  }
  if (!enabled) return;
  var groups = preparePaperGroups(files);
  document.getElementById('stAutoGroups').textContent = '自动分组 · ' + groups.length + ' 组';
  var selected = groups.find(function(group) { return group.key === activeInvoiceGroup; }) || groups[0];
  activeInvoiceGroup = selected.key;
  if (!selected.files.includes(activeGroupInvoice)) activeGroupInvoice = selected.files[0];
  var selectedIndex = S.files.indexOf(activeGroupInvoice);
  var activeThumb = groupThumb(activeGroupInvoice);
  var format = selected.paper && groupPapers[selected.paper];
  var queued = submittedGroupViews.has(selected.key);
  var checked = selected.files.length;
  var pageCount = selected.files.reduce(function(total, file) { return total + Math.max(1, file.copies || 1); }, 0);
  var scrollTop = groupList.scrollTop;
  var focused = document.activeElement;
  var cssFocus = (host.contains(focused) || sidebar.contains(focused)) && focused.dataset.focus;
  var rows = selected.files.map(function(file) {
    var index = S.files.indexOf(file);
    var title = groupInvoiceTitle(file, index);
    var thumb = groupThumb(file);
    var size = groupSourceSize(file);
    var hint = selected.key === 'pending' ? (size ? size.map(function(mm) {
      return Number(mm.toFixed(1));
    }).join(' × ') + ' mm · 不符合预置纸型' : '版式尺寸无法确认') : '';
    return '<li class="auto-invoice-item"><button type="button" class="auto-invoice-row" data-focus="file-' + index +
      '" aria-pressed="' + (activeGroupInvoice === file) + '" onclick="selectGroupInvoice(' + index + ')">' +
      (thumb ? '<img class="auto-invoice-thumb" data-invoice-image="' + index + '" alt="" loading="lazy">' :
        '<span class="auto-invoice-thumb" aria-hidden="true">票据</span>') +
      '<span class="auto-invoice-text"><strong>' + escHtml(title) + '</strong><small>' + escHtml(groupInvoiceSubtitle(file)) +
      (file._printed ? ' · 已确认出纸' : '') + '</small>' +
      (hint ? '<small>' + hint + '</small>' : '') + '</span></button>' +
      (selected.key === 'pending' ? '<select data-focus="resolve-' + index +
        '" aria-label="为' + escHtml(title) + '分配纸型" onchange="assignPendingInvoice(' + index + ',this.value)">' +
        groupPaperOptions(detectedPaperOrder, '', '分配纸型') + '</select>' : '') + '</li>';
  }).join('');
  var tabs = groups.map(function(group) {
    return '<button class="btn btn-sm" data-focus="group-' + group.key + '" type="button" aria-pressed="' +
      (group === selected) + '" onclick="selectInvoiceGroup(\'' + group.key + '\')">' + groupTitle(group.key) +
      ' <span>' + group.files.length + '</span></button>';
  }).join('');
  var locked = !isTauri || !invoke ? ' disabled' : '';
  document.getElementById('autoSidebarGroup').textContent = groupTitle(selected.key) + ' · ' + checked + ' 张';
  groupList.innerHTML = rows;
  host.innerHTML =
    '<header class="auto-groups-head"><h2 id="autoGroupHeading" class="auto-group-sr">自动分组</h2>' +
    '<nav class="auto-group-tabs" aria-label="纸型分组">' + tabs + '</nav>' +
    (format ? '<div class="auto-group-controls"><div class="auto-paper-field"><label for="autoOutputPaper">输出纸型</label><select id="autoOutputPaper" data-focus="paper" onchange="setGroupOutputPaper(this.value)"' +
      (queued ? ' disabled' : '') + '>' +
      groupPaperOptions(Object.keys(groupPapers), selected.paper) + '</select></div>' +
      '<button type="button" class="btn btn-sm" data-focus="pdf" onclick="openGroupOutput(\'save\')"' + locked +
      '>另存 PDF</button><button type="button" class="btn btn-primary btn-sm" data-focus="print" onclick="openGroupOutput(\'print\')"' +
      locked + (queued ? '>查看提交状态' : '>打印本组') + '</button></div>' :
      '<p class="auto-group-caption">请在左侧为待确认票面选纸型</p>') + '</header>' +
    (queued ? '<p class="auto-group-queued" role="status">本组已有作业提交到打印队列，尚未确认出纸。</p>' : '') +
    '<figure class="auto-invoice-preview"><figcaption>票面预览 · ' + escHtml(groupInvoiceTitle(activeGroupInvoice, selectedIndex)) +
      (format ? ' · 本组 ' + pageCount + ' 个排版页' : '') + '</figcaption><div class="auto-invoice-paper">' +
      (activeThumb ? '<img data-invoice-image="' + selectedIndex + '" alt="当前票面原始预览">' : '<p>暂无票面预览</p>') +
    '</div></figure>';
  [host, sidebar].forEach(function(region) {
    region.querySelectorAll('img[data-invoice-image]').forEach(function(img) {
      img.src = groupThumb(S.files[Number(img.dataset.invoiceImage)]);
    });
  });
  groupList.scrollTop = scrollTop;
  if (cssFocus) {
    var nodes = Array.from(host.querySelectorAll('[data-focus]')).concat(Array.from(sidebar.querySelectorAll('[data-focus]')));
    var replacement = nodes.find(function(el) { return el.dataset.focus === cssFocus; });
    if (replacement) replacement.focus({ preventScroll: true });
  }
}

function selectInvoiceGroup(key) {
  if (activeInvoiceGroup !== key) document.getElementById('autoInvoiceRows').scrollTop = 0;
  activeInvoiceGroup = key;
  renderInvoiceGroups();
}

function selectGroupInvoice(index) {
  activeGroupInvoice = S.files[index];
  renderInvoiceGroups();
}

function assignPendingInvoice(index, paper) {
  var file = S.files[index];
  if (!file || !detectedPaperOrder.includes(paper) || suggestedGroupPaper(file)) return;
  invoicePaperOverrides.set(file, paper);
  if (!preparePaperGroups(invoiceGroupFiles()).some(function(group) { return group.key === 'pending'; })) {
    activeInvoiceGroup = paper;
    activeGroupInvoice = file;
    renderInvoiceGroups();
    document.querySelector('#autoGroupWorkspace [aria-pressed="true"]')?.focus();
  } else {
    renderInvoiceGroups();
    document.querySelector('#autoInvoiceRows [aria-pressed="true"]')?.focus();
  }
}

function setGroupOutputPaper(paper) {
  if (!Object.hasOwn(groupPapers, paper) || !detectedPaperOrder.includes(activeInvoiceGroup) ||
      submittedGroupViews.has(activeInvoiceGroup)) return;
  outputPaperOverrides.set(activeInvoiceGroup, paper);
  renderInvoiceGroups();
}

function printActiveInvoiceGroup() {
  var selected = preparePaperGroups(invoiceGroupFiles()).find(function(group) { return group.key === activeInvoiceGroup; });
  if (!selected || !selected.paper) { toast('请先为待确认票面分配纸型，或选择其他组'); return; }
  return openGroupOutput('print');
}

async function openGroupOutput(action) {
  if (!mayUseAutoGroups() || groupView || !isTauri || !invoke) return;
  var group = preparePaperGroups(invoiceGroupFiles()).find(function(item) { return item.key === activeInvoiceGroup; });
  if (!group || !group.paper) return;
  var queued = action === 'print' && submittedGroupViews.get(group.key);
  if (queued) {
    groupView = queued;
    document.getElementById('groupPrintDialog').showModal();
    renderGroupOutput();
    return;
  }
  var settings = groupLayout(group.paper, getSettings());
  var files = group.files.flatMap(function(file) {
    var item = Object.assign({}, file, { slotScale: 1, slotOffsetX: 0, slotOffsetY: 0, trimmedBox: null });
    return Array(Math.max(1, file.copies || 1)).fill(item);
  });
  // 显式发起动作时才冻结本组，避免导入、识别或纸型变更影响已确认的任务。
  var view = { key: group.key, paper: group.paper, files: group.files, settings: settings,
    pdf: buildLayoutRequest(files, settings), print: buildLayoutRequest(files, settings, null, { forPrint: true }),
    action: action, copies: Math.min(99, Math.max(1, settings.copies)), busy: false,
    submitted: false, error: '', note: '', image: '', previewPage: 1 };
  groupView = view;
  document.getElementById('groupPrintDialog').showModal();
  renderGroupOutput();
  if (action === 'save') {
    await savePaperGroup();
  } else if (!settings.printerName) {
    await runGroupOutput(async function() {
      var printers = await invoke('get_printers');
      var printer = printers.find(function(item) { return item.is_default; });
      if (printer) settings.printerName = printer.name;
      else view.note = '没有找到默认打印机，请在打印参数中选择设备。';
    });
  }
}

function renderGroupOutput() {
  var view = groupView;
  var paper = groupPapers[view.paper];
  var lock = view.busy ? ' disabled' : '';
  var focus = document.activeElement?.dataset.outputFocus;
  document.getElementById('groupPrintHeading').textContent = view.action === 'save' ? '另存本组 PDF' : '打印本组';
  document.getElementById('groupBody').innerHTML =
    '<div class="group-output-summary"><strong>' + groupTitle(view.key) + '</strong><span>输出：' + paper.label + ' · ' +
    paper.width + ' × ' + paper.height + ' mm · ' + view.pdf.pages.length + ' 个排版页</span>' +
    (view.action === 'print' ? '<span>打印机：' + escHtml(view.settings.printerName || '未选择') + '</span>' : '') + '</div>' +
    '<div class="group-preview-actions"><label>预览第 <input id="groupPage" data-output-focus="page" type="number" min="1" max="' +
    view.pdf.pages.length + '" value="' + view.previewPage + '"' + lock + '> / ' + view.pdf.pages.length + ' 页</label>' +
    '<button type="button" class="btn" data-output-focus="preview" onclick="previewPaperGroup()"' + lock +
    '>预览排版</button>' + (view.action === 'print' ? '<label>打印份数 <input data-output-focus="copies" type="number" min="1" max="99" value="' +
      view.copies + '" oninput="setOutputCopies(this.value)"' + (view.submitted ? ' disabled' : lock) + '></label>' : '') + '</div>' +
    (view.image ? '<img class="group-pdf-preview" alt="实际排版预览" src="' + view.image + '">' : '');
  var status = document.getElementById('groupStatus');
  var changedPaper = lastSubmittedPaper && lastSubmittedPaper !== view.paper;
  status.textContent = view.busy ? '正在处理，请稍候。' : view.error || view.note ||
    (view.action === 'print' ? (changedPaper ? '纸型已改变，请先确认已换纸或选对纸盒。' : '请确认打印机已装入相应纸张。') : '');
  status.classList.toggle('print-rejected', !!view.error && !view.busy);
  document.getElementById('groupActions').innerHTML =
    '<button class="btn" data-output-focus="back" onclick="closeGroupPrint()"' + lock + '>' +
    (view.submitted ? '返回本批（保留跟踪）' : '返回本批') + '</button>' +
    (view.submitted ? '<button class="btn" onclick="stopTrackingGroup()"' + lock + '>结束跟踪</button>' : '') +
    '<button class="btn" data-output-focus="save" onclick="savePaperGroup()"' + lock + '>另存 PDF</button>' +
    (view.action === 'print' ? (view.submitted ?
      '<button class="btn btn-primary" data-output-focus="confirmed" onclick="confirmPaperGroup()"' + lock + '>确认已出纸</button>' :
      '<button class="btn btn-primary" data-output-focus="submit" onclick="submitPaperGroup()"' +
      (view.settings.printerName ? lock : ' disabled') + '>' +
      (view.error ? '重试本组' : changedPaper ? '已确认纸张，提交打印' : '提交打印') + '</button>') : '');
  if (focus) {
    var target = document.querySelector('#groupPrintDialog [data-output-focus="' + focus + '"]:not(:disabled)');
    if (target) target.focus({ preventScroll: true });
  }
}

function setOutputCopies(value) {
  if (!groupView || groupView.busy || groupView.submitted) return;
  groupView.copies = Math.min(99, Math.max(1, parseInt(value, 10) || 1));
}

function closeGroupPrint() {
  if (!groupView || groupView.busy) return;
  var origin = groupView.action === 'print' ? 'print' : 'pdf';
  document.getElementById('groupPrintDialog').close();
  groupView = null;
  document.querySelector('#autoGroupWorkspace [data-focus="' + origin + '"]:not(:disabled)')?.focus();
}

async function runGroupOutput(action) {
  var view = groupView;
  if (!view || view.busy) return;
  view.busy = true;
  view.error = '';
  view.note = '';
  renderGroupOutput();
  try { await action(view); }
  catch (error) {
    view.error = error instanceof Error ? error.message : String(error);
    if (view.submitted) view.error = '本组已提交打印队列。' + view.error;
  }
  finally {
    view.busy = false;
    renderGroupOutput();
    if (view.submitted) document.querySelector('#groupActions [data-output-focus="confirmed"]')?.focus();
  }
}

async function submitPaperGroup() {
  var view = groupView;
  if (!view || view.busy || view.submitted || view.action !== 'print' || !view.settings.printerName) return;
  await runGroupOutput(async function() {
    var result = await invoke('invoice_group_output', {
      request: view.print, action: 'print', printerName: view.settings.printerName,
      copies: view.copies, collate: view.settings.collate, forceCustom: view.paper === 'voucher'
    });
    if (!result?.submitted) throw Error('未收到打印队列接收确认');
    lastSubmittedPaper = view.paper;
    view.submitted = true;
    view.note = '已提交打印队列，尚未确认出纸。';
    submittedGroupViews.set(view.key, view);
    renderInvoiceGroups();
  });
}

function stopTrackingGroup() {
  if (!groupView || !groupView.submitted || groupView.busy ||
      !window.confirm('这不会取消 Windows 打印队列中的作业。已核对队列，确定结束跟踪？')) return;
  submittedGroupViews.delete(groupView.key);
  renderInvoiceGroups();
  closeGroupPrint();
}

function confirmPaperGroup() {
  var view = groupView;
  if (!view || !view.submitted || view.busy) return;
  view.submitted = false;
  submittedGroupViews.delete(view.key);
  // 不把未选中的同路径 PDF 其他页登记为打印完成；这里只更新本组所含的票面。
  view.files.forEach(function(file) { file._printed = true; });
  renderFileList();
  renderInvoiceGroups();
  closeGroupPrint();
  toast('已确认本组出纸');
}

async function previewPaperGroup() {
  var view = groupView;
  if (!view || view.busy) return;
  view.previewPage = Math.max(1, Math.min(view.pdf.pages.length, parseInt(document.getElementById('groupPage').value, 10) || 1));
  view.image = '';
  await runGroupOutput(async function() {
    var result = await invoke('invoice_group_output', {
      request: view.pdf, action: 'preview', previewPage: view.previewPage - 1, copies: 1, collate: false
    });
    if (!/^data:image\/(?:jpeg|png);base64,[A-Za-z0-9+/=]+$/.test(result?.image)) throw Error('没有可预览的纸张');
    view.image = result.image;
    if (view.submitted) view.note = '本组已提交打印队列，尚未确认出纸。';
  });
}

async function savePaperGroup() {
  var view = groupView;
  if (!view || view.busy) return;
  var cancelled = false;
  await runGroupOutput(async function() {
    var path = await invoke('plugin:dialog|save', { options: {
      defaultPath: '商衡发票管家_' + groupTitle(view.key) + '.pdf',
      filters: [{ name: 'PDF', extensions: ['pdf'] }]
    } });
    if (!path) {
      cancelled = true;
      if (view.submitted) view.note = '本组已提交打印队列，尚未确认出纸。';
      return;
    }
    var result = await invoke('invoice_group_output', {
      request: view.pdf, action: 'save', outputPath: path, copies: 1, collate: false
    });
    if (!result?.saved) throw Error('未收到 PDF 保存确认');
    view.note = view.submitted ? '本组 PDF 已保存。打印已提交队列，尚未确认出纸。' : '本组 PDF 已保存。';
  });
  if (cancelled && view.action === 'save') closeGroupPrint();
}
