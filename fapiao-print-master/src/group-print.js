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
var customPaperOverrides = new Map();
var groupLayoutOverrides = new Map();
var groupCutlineOverrides = new Map();
var groupCurrentPages = new Map();
var submittedGroupViews = new Map();
var activeInvoiceGroup = '';
var activeGroupInvoice = null;
var manualInvoiceLayout = false;
var groupRefreshQueued = false;
var groupView = null;
var lastSubmittedPaper = '';

function groupSourceSize(file) {
  if (!file || (file.type !== 'pdf' && file.type !== 'ofd')) return null;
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

function isGroupableFile(file) {
  return Boolean(file && !file._xmlInvoice && !file._placeholder && !file._loading);
}

function getFileGroupKey(file) {
  if (!isGroupableFile(file)) return '';
  return invoicePaperOverrides.get(file) || suggestedGroupPaper(file) || 'pending';
}

function allGroupableFiles() {
  return S.files.filter(isGroupableFile);
}

function fitsGroupPaper(paper) {
  return paper && validPaperMm(paper.w) && validPaperMm(paper.h) && paper.w <= 1000 && paper.h <= 1000;
}

function getGroupCustomPaper(groupKey) {
  var saved = customPaperOverrides.get(groupKey);
  if (saved && saved.width >= 10 && saved.height >= 10) return saved;
  var fallback = groupPapers[groupKey] || groupPapers.a4;
  return { width: fallback.width, height: fallback.height };
}

function resolveGroupPaperSpec(groupKey, paperKey) {
  if (!paperKey) return null;
  if (paperKey === 'custom') {
    var custom = getGroupCustomPaper(groupKey);
    var named = savedPaper(custom.presetId);
    return { label: named ? named.name : '自定义', width: custom.width, height: custom.height, custom: true,
      presetId: named?.id };
  }
  var preset = groupPapers[paperKey];
  if (!preset) return null;
  return { label: preset.label, width: preset.width, height: preset.height, custom: paperKey === 'voucher' };
}

function getGroupLayoutGrid(groupKey) {
  var saved = groupLayoutOverrides.get(groupKey);
  if (saved && saved.cols >= 1 && saved.rows >= 1) return saved;
  return { cols: 1, rows: 1 };
}

function isGroupMultiLayout(grid) {
  return (grid.cols || 1) * (grid.rows || 1) > 1;
}

function getGroupCutline(groupKey, grid) {
  if (!isGroupMultiLayout(grid)) return false;
  if (groupCutlineOverrides.has(groupKey)) return Boolean(groupCutlineOverrides.get(groupKey));
  // 多拼默认开启裁切线
  return true;
}

function groupLayout(paperKey, settings, groupKey) {
  var key = groupKey || activeInvoiceGroup;
  var spec = resolveGroupPaperSpec(key, paperKey);
  var grid = getGroupLayoutGrid(key);
  var multi = isGroupMultiLayout(grid);
  var isVoucher = paperKey === 'voucher';
  // 单拼保持一票面一页、只缩不放；多拼按组独立行列排版并默认开启裁切线。
  return Object.assign({}, settings, {
    paperW: spec.width,
    paperH: spec.height,
    customPaper: Boolean(spec.custom),
    reimburseMode: false,
    pasteMode: false,
    photoMode: false,
    cols: grid.cols,
    rows: grid.rows,
    marginTop: multi ? (Number.isFinite(settings.marginTop) ? settings.marginTop : 5) : (isVoucher ? 3 : 0),
    marginBottom: multi ? (Number.isFinite(settings.marginBottom) ? settings.marginBottom : 5) : (isVoucher ? 3 : 0),
    marginLeft: multi ? (Number.isFinite(settings.marginLeft) ? settings.marginLeft : 5) : (isVoucher ? 15 : 0),
    marginRight: multi ? (Number.isFinite(settings.marginRight) ? settings.marginRight : 5) : (isVoucher ? 5 : 0),
    gapH: multi ? (Number.isFinite(settings.gapH) ? settings.gapH : 3) : 0,
    gapV: multi ? (Number.isFinite(settings.gapV) ? settings.gapV : 3) : 0,
    fitMode: multi ? 'fit' : 'shrink',
    globalRotation: '0',
    trimWhite: false,
    cutline: getGroupCutline(key, grid),
    border: false,
    number: false,
    watermark: false,
    pageNum: false,
    printDate: false,
    footerText: '',
    footerMargin: 0
  });
}

function mayUseAutoGroups() {
  // 原有手工纸型与相纸、报销单、粘贴单各自保留其工作流。
  var ps = document.getElementById('paperSize').value;
  return !manualInvoiceLayout && !S.feat.photoMode && !S.feat.reimburse && !S.feat.pasteMode &&
    ps !== 'custom' && !savedPaper(ps);
}

function isAutoGroupsActive() {
  return allGroupableFiles().length > 0 && mayUseAutoGroups();
}

function isGroupOverview() {
  return activeInvoiceGroup === 'all' && isAutoGroupsActive();
}

function inCurrentGroup(file) {
  return activeInvoiceGroup === 'all' ? isGroupableFile(file) : getFileGroupKey(file) === activeInvoiceGroup;
}

// 只供预览，绝不把「全部」当作实际纸组交给打印桥。每组按自己的版式独立分页。
function overviewSheets(files, base) {
  var sheets = [];
  preparePaperGroups(files).forEach(function(group) {
    if (!group.paper) {
      group.files.forEach(function(file) {
        var size = groupSourceSize(file);
        var settings = groupLayout('a4', base, 'pending');
        settings.paperW = size ? size[0] : 210;
        settings.paperH = size ? size[1] : 210 * (file.oh || 1) / (file.ow || 1);
        settings.fitMode = 'fit';
        sheets.push({ files: [file], settings: settings, label: '待确认 · 原页' });
      });
      return;
    }
    var spec = resolveGroupPaperSpec(group.key, group.paper);
    var settings = groupLayout(group.paper, base, group.key);
    buildPages(group.files, settings).forEach(function(page) {
      sheets.push({ files: page, settings: settings,
        label: spec.label + ' · ' + spec.width + ' × ' + spec.height + ' mm' });
    });
  });
  return sheets;
}

function isActiveGroupPending() {
  return isAutoGroupsActive() && activeInvoiceGroup === 'pending';
}

function isActiveGroupLocked(actionLabel) {
  if (!isAutoGroupsActive() || !(isGroupOverview() ? submittedGroupViews.size : submittedGroupViews.has(activeInvoiceGroup))) return false;
  if (actionLabel) toast('本组已提交打印队列，暂不可' + actionLabel + '（请先确认出纸或结束跟踪）');
  return true;
}

function invoiceGroupFiles() {
  var files = getCheckedFiles().filter(function(file) { return !file._xmlInvoice && !file._placeholder; });
  if (document.getElementById('pageOrder').value === 'reverse') files.reverse();
  return files;
}

function expandGroupFiles(files) {
  return files.flatMap(function(file) {
    var item = Object.assign({}, file, {
      _sourceFile: file,
      slotScale: Number.isFinite(file.slotScale) ? file.slotScale : 1,
      slotOffsetX: Number.isFinite(file.slotOffsetX) ? file.slotOffsetX : 0,
      slotOffsetY: Number.isFinite(file.slotOffsetY) ? file.slotOffsetY : 0,
      trimmedBox: null
    });
    return Array(Math.max(1, file.copies || 1)).fill(item);
  });
}

function preparePaperGroups(files) {
  var byPaper = new Map();
  files.forEach(function(file) {
    var key = getFileGroupKey(file);
    if (!key) return;
    if (!byPaper.has(key)) byPaper.set(key, []);
    byPaper.get(key).push(file);
  });
  return detectedPaperOrder.concat(['pending']).filter(function(key) {
    return byPaper.has(key);
  }).map(function(key) {
    return {
      key: key,
      paper: key === 'pending' ? '' : (outputPaperOverrides.get(key) || key),
      files: byPaper.get(key)
    };
  });
}

function ensureActiveGroupValid() {
  var groups = preparePaperGroups(allGroupableFiles());
  if (!groups.length) {
    activeInvoiceGroup = '';
    activeGroupInvoice = null;
    return null;
  }
  var selected = activeInvoiceGroup === 'all' ? { key: 'all', paper: '', files: allGroupableFiles() } : groups.find(function(group) { return group.key === activeInvoiceGroup; }) || groups[0];
  activeInvoiceGroup = selected.key;
  if (!selected.files.includes(activeGroupInvoice)) activeGroupInvoice = selected.files[0] || null;
  return { groups: groups, selected: selected };
}

function getActiveGroupSettings(baseSettings) {
  if (!isAutoGroupsActive()) return null;
  var state = ensureActiveGroupValid();
  if (!state || !state.selected || !state.selected.paper) return null;
  return groupLayout(state.selected.paper, baseSettings, state.selected.key);
}

function getActiveGroupCheckedFiles() {
  var state = ensureActiveGroupValid();
  if (!state || !state.selected) return [];
  var files = state.selected.files.filter(function(f) { return f.checked && !f._loading && !f._xmlInvoice && !f._placeholder; });
  if (document.getElementById('pageOrder').value === 'reverse') files = files.slice().reverse();
  var exp = [];
  files.forEach(function(f) {
    for (var c = 0; c < Math.max(1, f.copies || 1); c++) exp.push(f);
  });
  return exp;
}

function getGroupMoveTargetIndex(index, dir) {
  var visible = getFilteredFiles();
  var file = S.files[index];
  var pos = visible.indexOf(file);
  if (pos < 0) return -1;
  var targetFile = visible[pos + dir];
  if (!targetFile) return -1;
  return S.files.indexOf(targetFile);
}

function groupPaperOptions(list, value, placeholder, includeCustom) {
  var opts = (placeholder ? '<option value="">' + placeholder + '</option>' : '') +
    list.map(function(key) {
      var paper = groupPapers[key];
      return '<option value="' + key + '"' + (key === value ? ' selected' : '') + '>' +
        paper.label + ' · ' + paper.width + ' × ' + paper.height + ' mm</option>';
    }).join('');
  if (includeCustom) {
    opts += '<option value="custom"' + (value === 'custom' ? ' selected' : '') + '>自定义尺寸</option>';
  }
  return opts;
}

function renderFileGroupSelectorHtml(file, index) {
  if (!isAutoGroupsActive() || !isGroupableFile(file)) return '';
  var key = getFileGroupKey(file);
  var isPending = key === 'pending';
  var queued = submittedGroupViews.has(key);
  var size = groupSourceSize(file);
  var hint = isPending
    ? '<div class="file-group-hint">' + (size
      ? size.map(function(mm) { return Number(mm.toFixed(1)); }).join(' × ') + ' mm · 不符合预置纸型'
      : '版式尺寸无法确认') + '</div>'
    : '';
  return '<div class="file-group-row" onclick="event.stopPropagation()" ondblclick="event.stopPropagation()">' +
    hint +
    '<select class="auto-invoice-group-select" data-focus="resolve-' + index +
    '" aria-label="为' + escHtml(file.name) + (isPending ? '分配纸型' : '修改所属纸型组') +
    '" onchange="assignPendingInvoice(' + index + ',this.value)"' + (queued ? ' disabled' : '') + '>' +
    groupPaperOptions(detectedPaperOrder, isPending ? '' : key, isPending ? '分配纸型' : '', false) +
    '</select></div>';
}

function groupTitle(key) {
  return key === 'all' ? '全部' : key === 'pending' ? '待确认' : groupPapers[key].label;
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

function syncGroupLayoutControls(grid) {
  document.querySelectorAll('.go').forEach(function(e) {
    var active = parseInt(e.dataset.cols, 10) === grid.cols && parseInt(e.dataset.rows, 10) === grid.rows;
    e.classList.toggle('active', active);
    e.setAttribute('aria-pressed', String(active));
  });
  syncToolbarHighlight(grid.cols, grid.rows);
  document.querySelectorAll('.ql-btn:not(.ql-custom)').forEach(function(button) {
    button.setAttribute('aria-pressed', String(button.classList.contains('active')));
  });
  var rowsInput = document.getElementById('customRows');
  var colsInput = document.getElementById('customCols');
  if (rowsInput) rowsInput.value = grid.rows;
  if (colsInput) colsInput.value = grid.cols;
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
  setSelectedSlot(-1);
  renderInvoiceGroups();
  renderFileList();
  updatePreview();
}

function setActiveGroupLayout(cols, rows) {
  if (!detectedPaperOrder.includes(activeInvoiceGroup)) {
    toast('请先为待确认票面分配纸型，或切换到已确认纸型的分组');
    return;
  }
  if (isActiveGroupLocked('修改版面布局')) return;
  var c = Math.max(1, Math.min(10, parseInt(cols, 10) || 1));
  var r = Math.max(1, Math.min(10, parseInt(rows, 10) || 1));
  groupLayoutOverrides.set(activeInvoiceGroup, { cols: c, rows: r });
  if (c * r > 1 && !groupCutlineOverrides.has(activeInvoiceGroup)) {
    groupCutlineOverrides.set(activeInvoiceGroup, true);
  }
  groupCurrentPages.set(activeInvoiceGroup, 0);
  S.currentPage = 0;
  setSelectedSlot(-1);
  renderInvoiceGroups();
  updatePreview();
}

function onGroupCutlineToggled(isOn) {
  if (!detectedPaperOrder.includes(activeInvoiceGroup)) return;
  groupCutlineOverrides.set(activeInvoiceGroup, Boolean(isOn));
  renderInvoiceGroups();
  updatePreview();
}

function renderPendingPreviewHtml() {
  var state = ensureActiveGroupValid();
  var file = (_activeFileIdx >= 0 && S.files[_activeFileIdx] && getFileGroupKey(S.files[_activeFileIdx]) === 'pending')
    ? S.files[_activeFileIdx]
    : (state && state.selected ? state.selected.files[0] : null);
  activeGroupInvoice = file;
  if (!file) return '<div class="pending-preview-empty"><p>暂无待确认票面</p></div>';
  var idx = S.files.indexOf(file);
  var thumb = groupThumb(file);
  var rotStyle = file.rotation ? ' style="transform:rotate(' + file.rotation + 'deg)"' : '';
  return '<figure class="pending-invoice-preview">' +
    '<figcaption>待确认票面 · ' + escHtml(groupInvoiceTitle(file, idx)) + '（请在左侧为该票分配纸型）</figcaption>' +
    '<div class="pending-invoice-stage">' +
      (thumb ? '<img src="' + escHtml(thumb) + '" alt="当前待确认票面预览"' + rotStyle + '>' : '<p>暂无票面预览</p>') +
    '</div></figure>';
}

function renderInvoiceGroups() {
  var host = document.getElementById('autoGroupWorkspace');
  var sidebar = document.getElementById('autoGroupSidebar');
  var groupList = document.getElementById('autoInvoiceRows');
  var files = allGroupableFiles();
  var modeButton = document.getElementById('groupPrintBtn');
  var wasEnabled = !host.hidden;
  var enabled = files.length > 0 && mayUseAutoGroups();
  if (enabled && host.hidden && !parametersPane.hidden) {
    // 导入即把舞台给分组，打印设备仍可从工具栏打开。
    if (!narrowParameters.matches) wideParametersOpen = false;
    setParametersOpen(false, false);
  }
  host.hidden = !enabled;
  if (sidebar) sidebar.hidden = true;
  if (groupList) groupList.replaceChildren();
  document.getElementById('queueHeading').textContent = enabled ? '本组票据' : '本批票据';
  host.closest('.main-layout').classList.toggle('group-sidebar-active', enabled);
  document.getElementById('stAutoGroups').hidden = !enabled;
  document.querySelector('.sidebar-tab[data-panel="settings"]').textContent = enabled ? '分组排版参数' : '纸张与排版';
  host.parentElement.classList.toggle('auto-groups-active', enabled);
  document.getElementById('workspaceFooter').classList.toggle('auto-groups-active', enabled);
  modeButton.hidden = !files.length;
  modeButton.textContent = enabled ? '手动排版' : '自动分组';
  document.getElementById('printBtn').hidden = enabled;
  // 自动模式中的顶部通用「保存 PDF」不能绕开各组指定纸型。
  document.getElementById('savePdfBtn').hidden = enabled;

  if (wasEnabled && !enabled) {
    syncGroupLayoutControls(S.layout);
  }
  if (!files.length) {
    if (!S.files.some(function(file) { return !file._xmlInvoice && !file._placeholder; })) {
      activeInvoiceGroup = '';
      activeGroupInvoice = null;
      outputPaperOverrides.clear();
      customPaperOverrides.clear();
      groupLayoutOverrides.clear();
      groupCutlineOverrides.clear();
      groupCurrentPages.clear();
      submittedGroupViews.clear();
    }
    host.replaceChildren();
    return;
  }
  if (!enabled) return;

  var state = ensureActiveGroupValid();
  if (!state) return;
  var groups = state.groups;
  var selected = state.selected;
  document.getElementById('stAutoGroups').textContent = '自动分组 · ' + groups.length + ' 组';

  var format = selected.paper && resolveGroupPaperSpec(selected.key, selected.paper);
  var grid = getGroupLayoutGrid(selected.key);
  var queued = submittedGroupViews.has(selected.key);
  var checkedInGroup = selected.files.filter(function(f) { return f.checked; }).length;
  var locked = (!isTauri || !invoke || checkedInGroup === 0) ? ' disabled' : '';

  // 同步底部快捷排版与右侧面板布局高亮
  syncGroupLayoutControls(grid);

  var focused = document.activeElement;
  var cssFocus = host.contains(focused) && focused.dataset.focus;

  var tabs = [{ key: 'all', files: files }].concat(groups).map(function(group) {
    return '<button class="btn btn-sm" data-focus="group-' + group.key + '" type="button" aria-pressed="' +
      (group.key === selected.key) + '" onclick="selectInvoiceGroup(\'' + group.key + '\')">' + groupTitle(group.key) +
      ' <span>' + group.files.length + '</span></button>';
  }).join('');

  var customPaperInputs = selected.paper === 'custom' && !format.presetId
    ? '<div class="auto-custom-paper">' +
        '<input type="number" id="autoCustomW" data-focus="custom-w" aria-label="自定义宽度(mm)" title="自定义宽度(mm)" min="10" max="1000" step="any" required onchange="setGroupCustomPaper()"' + (queued ? ' disabled' : '') + '>' +
        '<span>×</span>' +
        '<input type="number" id="autoCustomH" data-focus="custom-h" aria-label="自定义高度(mm)" title="自定义高度(mm)" min="10" max="1000" step="any" required onchange="setGroupCustomPaper()"' + (queued ? ' disabled' : '') + '>' +
        '<span>mm</span>' +
        '<button type="button" class="btn btn-sm" data-focus="save-paper" onclick="openPaperPresetDialog(true)"' +
        (queued ? ' disabled' : '') + '>保存为常用</button>' +
      '</div>'
    : '';

  var header =
    '<header class="auto-groups-head"><h2 id="autoGroupHeading" class="auto-group-sr">自动分组</h2>' +
    '<nav class="auto-group-tabs" aria-label="纸型分组">' + tabs + '</nav>' +
    (format ? '<div class="auto-group-controls"><div class="auto-paper-field"><label for="autoOutputPaper">输出纸型</label><select id="autoOutputPaper" data-focus="paper" onchange="setGroupOutputPaper(this.value)"' +
      (queued ? ' disabled' : '') + '>' +
      groupPaperOptions(Object.keys(groupPapers), selected.paper, '', true) + '</select>' + customPaperInputs + '</div>' +
      '<button type="button" class="btn btn-sm" data-focus="pdf" onclick="openGroupOutput(\'save\')"' + locked +
      '>' + uiIcon('file-down') + ' 另存 PDF</button>' +
      '<button type="button" class="btn btn-primary btn-sm" data-focus="print" onclick="openGroupOutput(\'print\')"' +
      locked + '>' + uiIcon('printer') + (queued ? ' 查看提交状态' : ' 打印本组') + '</button></div>' :
      '<p class="auto-group-caption">' + (selected.key === 'all'
        ? '切换到具体纸型组，分别打印或另存 PDF' : '请在左侧为待确认票面选纸型') + '</p>') + '</header>' +
    (queued ? '<p class="auto-group-queued" role="status">本组已有作业提交到打印队列，尚未确认出纸。</p>' : '');

  // 预览尺寸变化会再次刷新分组。控件没变时复用原输入框，不能吞掉刚输入的高度或焦点。
  var editor = host.querySelector('.auto-custom-paper');
  if (customPaperInputs && editor?.header === header && editor.catalog === savedPapers) return;
  host.innerHTML = header;
  if (customPaperInputs) {
    editor = host.querySelector('.auto-custom-paper');
    editor.header = header;
    editor.catalog = savedPapers;
    document.getElementById('autoCustomW').value = format.width;
    document.getElementById('autoCustomH').value = format.height;
  }
  if (format) {
    var output = document.getElementById('autoOutputPaper');
    appendSavedPaperOptions(output, true);
    if (format.presetId) output.value = format.presetId;
  }
  if (cssFocus) {
    var replacement = host.querySelector('[data-focus="' + cssFocus + '"]');
    if (replacement) replacement.focus({ preventScroll: true });
  }
}

function selectInvoiceGroup(key) {
  if (activeInvoiceGroup === key) return;
  if (activeInvoiceGroup) groupCurrentPages.set(activeInvoiceGroup, S.currentPage);
  activeInvoiceGroup = key;
  S.currentPage = groupCurrentPages.get(key) || 0;
  setSelectedSlot(-1);
  renderInvoiceGroups();
  renderFileList();
  updatePreview();
  var list = document.getElementById('fileList');
  if (list) list.scrollTop = 0;
}

function assignPendingInvoice(index, paper) {
  var file = S.files[index];
  if (!file || !detectedPaperOrder.includes(paper)) return;
  var currentKey = getFileGroupKey(file);
  if (currentKey === paper) return;
  if (submittedGroupViews.has(currentKey) || submittedGroupViews.has(paper)) {
    toast('目标或当前分组已提交打印队列，请先确认出纸或结束跟踪');
    renderFileList();
    return;
  }
  invoicePaperOverrides.set(file, paper);
  var updatedGroups = preparePaperGroups(allGroupableFiles());
  var stillHasCurrent = updatedGroups.some(function(group) { return group.key === currentKey; });
  if (!isGroupOverview() && !stillHasCurrent) {
    activeInvoiceGroup = paper;
    activeGroupInvoice = file;
    S.currentPage = groupCurrentPages.get(paper) || 0;
  }
  setSelectedSlot(-1);
  renderInvoiceGroups();
  renderFileList();
  updatePreview();
}

function setGroupOutputPaper(paper) {
  if (!detectedPaperOrder.includes(activeInvoiceGroup) || submittedGroupViews.has(activeInvoiceGroup)) return;
  var preset = savedPaper(paper);
  if (preset) {
    if (!fitsGroupPaper(preset)) return;
    // 套用到本组时复制物理尺寸；删除常用项也不会改变已排好的版面和排队中的任务。
    customPaperOverrides.set(activeInvoiceGroup, { width: preset.w, height: preset.h, presetId: preset.id });
    paper = 'custom';
  } else if (paper === 'custom') {
    var prevKey = outputPaperOverrides.get(activeInvoiceGroup) || activeInvoiceGroup;
    var base = customPaperOverrides.get(activeInvoiceGroup) || groupPapers[prevKey] || groupPapers.a4;
    customPaperOverrides.set(activeInvoiceGroup, { width: base.width, height: base.height });
  } else if (!Object.hasOwn(groupPapers, paper)) return;
  outputPaperOverrides.set(activeInvoiceGroup, paper);
  renderInvoiceGroups();
  updatePreview();
}

function setGroupCustomPaper() {
  if (!activeInvoiceGroup || submittedGroupViews.has(activeInvoiceGroup)) return;
  var wEl = document.getElementById('autoCustomW');
  var hEl = document.getElementById('autoCustomH');
  if (!wEl || !hEl) return;
  if (!wEl.validity.valid || !hEl.validity.valid) return;
  customPaperOverrides.set(activeInvoiceGroup, { width: wEl.valueAsNumber, height: hEl.valueAsNumber });
  updatePreview();
}

function printActiveInvoiceGroup() {
  var selected = preparePaperGroups(invoiceGroupFiles()).find(function(group) { return group.key === activeInvoiceGroup; });
  if (!selected || !selected.paper) { toast('请先为待确认票面分配纸型，或勾选当前组票据'); return; }
  return openGroupOutput('print');
}

async function openGroupOutput(action) {
  if (!mayUseAutoGroups() || groupView || !isTauri || !invoke) return;
  var invalid = document.querySelector('#autoGroupWorkspace:not([hidden]) .auto-custom-paper input:invalid');
  if (invalid) { invalid.reportValidity(); return; }
  if (document.activeElement.matches('.auto-custom-paper input')) setGroupCustomPaper(); // Ctrl+P 早于失焦
  var group = preparePaperGroups(invoiceGroupFiles()).find(function(item) { return item.key === activeInvoiceGroup; });
  if (!group || !group.paper) {
    toast('当前组没有已勾选的可打印票据');
    return;
  }
  var queued = action === 'print' && submittedGroupViews.get(group.key);
  if (queued) {
    groupView = queued;
    document.getElementById('groupPrintDialog').showModal();
    renderGroupOutput();
    return;
  }
  var paperSpec = resolveGroupPaperSpec(group.key, group.paper);
  var baseSettings = typeof getBaseSettings === 'function' ? getBaseSettings() : getSettings();
  var settings = groupLayout(group.paper, baseSettings, group.key);
  var files = expandGroupFiles(group.files);
  // 显式发起动作时才冻结本组，避免导入、识别或纸型变更影响已确认的任务。
  var view = {
    key: group.key,
    paper: group.paper,
    paperSpec: paperSpec,
    files: group.files,
    settings: settings,
    pdf: buildLayoutRequest(files, settings),
    print: buildLayoutRequest(files, settings, null, { forPrint: true }),
    action: action,
    copies: Math.min(99, Math.max(1, settings.copies)),
    busy: false,
    submitted: false,
    error: '',
    note: '',
    image: '',
    previewPage: 1
  };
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
  var paper = view.paperSpec || resolveGroupPaperSpec(view.key, view.paper);
  var lock = view.busy ? ' disabled' : '';
  var focus = document.activeElement?.dataset.outputFocus;
  var paperSignature = view.paper === 'custom' ? ('custom:' + paper.width + 'x' + paper.height) : view.paper;
  document.getElementById('groupPrintHeading').textContent = view.action === 'save' ? '另存本组 PDF' : '打印本组';
  document.getElementById('groupBody').innerHTML =
    '<div class="group-output-summary"><strong>' + groupTitle(view.key) + '</strong><span>输出：' + escHtml(paper.label) + ' · ' +
    paper.width + ' × ' + paper.height + ' mm · ' + view.settings.rows + '×' + view.settings.cols + ' · ' + view.pdf.pages.length + ' 个排版页</span>' +
    (view.action === 'print' ? '<span>打印机：' + escHtml(view.settings.printerName || '未选择') + '</span>' : '') + '</div>' +
    '<div class="group-preview-actions"><label>预览第 <input id="groupPage" data-output-focus="page" type="number" min="1" max="' +
    view.pdf.pages.length + '" value="' + view.previewPage + '"' + lock + '> / ' + view.pdf.pages.length + ' 页</label>' +
    '<button type="button" class="btn" data-output-focus="preview" onclick="previewPaperGroup()"' + lock +
    '>预览排版</button>' + (view.action === 'print' ? '<label>打印份数 <input data-output-focus="copies" type="number" min="1" max="99" value="' +
      view.copies + '" oninput="setOutputCopies(this.value)"' + (view.submitted ? ' disabled' : lock) + '></label>' : '') + '</div>' +
    (view.image ? '<img class="group-pdf-preview" alt="实际排版预览" src="' + view.image + '">' : '');
  var status = document.getElementById('groupStatus');
  var changedPaper = lastSubmittedPaper && lastSubmittedPaper !== paperSignature;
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
  var paper = view.paperSpec || resolveGroupPaperSpec(view.key, view.paper);
  var paperSignature = view.paper === 'custom' ? ('custom:' + paper.width + 'x' + paper.height) : view.paper;
  await runGroupOutput(async function() {
    var result = await invoke('invoice_group_output', {
      request: view.print, action: 'print', printerName: view.settings.printerName,
      copies: view.copies, collate: view.settings.collate, forceCustom: Boolean(paper && paper.custom)
    });
    if (!result?.submitted) throw Error('未收到打印队列接收确认');
    lastSubmittedPaper = paperSignature;
    view.submitted = true;
    view.note = '已提交打印队列，尚未确认出纸。';
    submittedGroupViews.set(view.key, view);
    renderInvoiceGroups();
    renderFileList();
  });
}

function stopTrackingGroup() {
  if (!groupView || !groupView.submitted || groupView.busy ||
      !window.confirm('这不会取消 Windows 打印队列中的作业。已核对队列，确定结束跟踪？')) return;
  submittedGroupViews.delete(groupView.key);
  renderInvoiceGroups();
  renderFileList();
  closeGroupPrint();
}

function confirmPaperGroup() {
  var view = groupView;
  if (!view || !view.submitted || view.busy) return;
  view.submitted = false;
  submittedGroupViews.delete(view.key);
  // 不把未选中的同路径 PDF 其他页登记为打印完成；这里只更新本组所含的票面。
  view.files.forEach(function(file) { file._printed = true; });
  renderInvoiceGroups();
  renderFileList();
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
