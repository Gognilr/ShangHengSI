var groupPapers = {
  a4: { label: 'A4', width: 210, height: 297 },
  voucher: { label: '凭证纸', width: 240, height: 140 }
};
var groupOverrides = new Map();
var groupView = null;

function groupSourceSize(file) {
  var dpi = file.renderDpi || PDF_RENDER_DPI;
  return file.ow > 0 && file.oh > 0 ? [file.ow * 25.4 / dpi, file.oh * 25.4 / dpi] : null;
}

function suggestedGroupPaper(file) {
  var size = groupSourceSize(file);
  if (!size || !['pdf', 'ofd'].includes(file.type) || Math.abs(size[0] - 210) > 1) return '';
  if (Math.abs(size[1] - 297) <= 1) return 'a4';
  if (Math.abs(size[1] - 140) <= 1) return 'voucher';
  return '';
}

function groupLayout(paper, settings) {
  var size = groupPapers[paper];
  var layout = Object.assign({}, settings, {
    paperW: size.width, paperH: size.height, reimburseMode: false, pasteMode: false, photoMode: false
  });
  if (paper === 'voucher') Object.assign(layout, {
    cols: 1, rows: 1, marginTop: 0, marginBottom: 0, marginLeft: 0, marginRight: 0,
    gapH: 0, gapV: 0, fitMode: 'shrink', globalRotation: '0', trimWhite: false,
    cutline: false, border: false, number: false, watermark: false,
    pageNum: false, printDate: false, footerText: '', footerMargin: 0
  });
  return layout;
}

function preparePaperGroups(view) {
  var groups = new Map();
  var pending = [];
  view.files.forEach(function(file) {
    var paper = groupOverrides.get(file) || suggestedGroupPaper(file);
    if (!paper) { pending.push(file); return; }
    if (!groups.has(paper)) groups.set(paper, []);
    groups.get(paper).push(file);
  });
  return {
    pending: pending,
    groups: Array.from(groups, function(entry) {
      var paper = entry[0];
      var files = entry[1].flatMap(function(file) {
        var item = paper === 'voucher' ? Object.assign({}, file, {
          slotScale: 1, slotOffsetX: 0, slotOffsetY: 0, trimmedBox: null
        }) : file;
        return Array(Math.max(1, file.copies || 1)).fill(item);
      });
      var settings = groupLayout(paper, view.settings);
      return { paper: paper, files: files, settings: settings, copies: view.copies[paper] };
    }).sort(function(a,b) { return Number(b.paper === view.first) - Number(a.paper === view.first); })
  };
}

async function openGroupPrint() {
  var files = getCheckedFiles().filter(function(file) { return !file._xmlInvoice && !file._placeholder; });
  if (!files.length) { toast('请先勾选有版式的票据'); return; }
  if (!isTauri || !invoke) { toast('分组直打请使用 Windows 客户端'); return; }
  groupOverrides.forEach(function(_, file) { if (!S.files.includes(file)) groupOverrides.delete(file); });
  var settings = getSettings();
  var copies = Math.min(99, Math.max(1, settings.copies));
  var view = { files: files, settings: settings, copies: { a4: copies, voucher: copies },
    first: '', selected: '', job: null, busy: true, error: '', printError: '', image: null, previewPage: 0 };
  groupView = view;
  document.getElementById('groupPrintDialog').showModal();
  renderGroupPrint();
  if (!settings.printerName) {
    try {
      var printers = await invoke('get_printers');
      var defaultPrinter = printers.find(function(printer) { return printer.is_default; });
      if (defaultPrinter) settings.printerName = defaultPrinter.name;
    } catch (error) { view.error = String(error); }
  }
  view.busy = false;
  renderGroupPrint();
}

function groupPaperOptions(value) {
  return ['<option value="">选择纸型</option>'].concat(Object.keys(groupPapers).map(function(key) {
    var paper = groupPapers[key];
    return '<option value="' + key + '"' + (key === value ? ' selected' : '') + '>' +
      paper.label + ' · ' + paper.width + ' × ' + paper.height + ' mm</option>';
  })).join('');
}

function renderGroupPrint() {
  var view = groupView;
  var job = view.job;
  var plan = job ? { groups: job.groups, pending: [] } : preparePaperGroups(view);
  var active = job && job.groups[job.index];
  var rejected = Boolean(view.printError);
  var preview = plan.groups.find(function(group) { return group.paper === view.selected; }) || active || plan.groups[0];
  if (preview) view.selected = preview.paper;
  var lock = view.busy ? ' disabled' : '';
  var frozen = job || view.busy ? ' disabled' : '';
  var rows = view.files.map(function(file, index) {
    var size = groupSourceSize(file);
    var paper = groupOverrides.get(file) || suggestedGroupPaper(file);
    var source = size ? size.map(function(mm) { return Number(mm.toFixed(1)); }).join(' × ') + ' mm' : '未知尺寸';
    if (file.type !== 'pdf' && file.type !== 'ofd') source += '（估算）';
    var fit = '';
    if (paper === 'voucher' && size) {
      var turned = file.rotation % 180 !== 0;
      var percent = Math.round(100 * Math.min(1, 240 / size[turned ? 1 : 0], 140 / size[turned ? 0 : 1]));
      fit = ' · ' + percent + '%';
    }
    return '<li><label><span>' + escHtml(file.name) + '<small>' + source + fit + '</small></span>' +
      '<select onchange="changeGroupPaper(' + index + ',this.value)"' + frozen + '>' +
      groupPaperOptions(paper) + '</select></label></li>';
  }).join('');
  var groups = plan.groups.map(function(group, index) {
    var paper = groupPapers[group.paper];
    var count = group.pdf ? group.pdf.pages.length : buildPages(group.files, group.settings).length;
    var state = job && (index < job.index || job.done) ? ' · 已确认出纸' :
      job && job.submissions[group.paper] ? ' · 已提交打印队列' : '';
    return '<div class="group-item"><button class="btn" onclick="selectGroupPreview(\'' + group.paper + '\')"' + lock +
      ' aria-pressed="' + (preview === group) + '">' + paper.label + ' · ' + paper.width + ' × ' + paper.height +
      ' mm</button><span>' + count + ' 张' + state + '</span>' +
      '<label>份数 <input type="number" min="1" max="99" value="' + group.copies +
      '" onchange="changeGroupCopies(\'' + group.paper + '\',this.value)"' + frozen + '></label></div>';
  }).join('');
  var options = plan.groups.map(function(group) {
    return '<option value="' + group.paper + '"' + (group.paper === view.first ? ' selected' : '') + '>' +
      groupPapers[group.paper].label + '</option>';
  }).join('');
  var previewHtml = '';
  if (preview) {
    var pageCount = preview.pdf ? preview.pdf.pages.length : buildPages(preview.files, preview.settings).length;
    var page = Math.min(view.previewPage, pageCount - 1);
    previewHtml = '<div class="group-preview-actions"><label>预览第 <input id="groupPage" type="number" min="1" max="' +
      pageCount + '" value="' + (page + 1) + '"' + lock + '> / ' + pageCount + ' 张</label>' +
      '<button class="btn" onclick="previewPaperGroup()"' + lock + '>预览</button>' +
      (rejected && preview === active ? '' :
        '<button class="btn" onclick="savePaperGroup()"' + lock + '>' +
        (rejected ? '保存预览组 PDF' : '保存本组 PDF') + '</button>') + '</div>' +
      (view.image ? '<img class="group-pdf-preview" alt="实际排版预览" src="' + view.image + '">' : '');
  }
  var status = plan.pending.length ? '还有 ' + plan.pending.length + ' 项需要选择纸型。' : '';
  if (job && job.done) status = '本批各组均已确认出纸。';
  if (job && job.paused) status = '任务已暂停。';
  if (view.busy) status = '正在处理，请稍候。';
  else status = [status, view.printError, view.error].filter(Boolean).join('\n');
  var print = '';
  if (!job && plan.groups.length) {
    print = '<button class="btn btn-primary" onclick="submitPaperGroup(false)"' +
      (view.busy || plan.pending.length || !view.settings.printerName ? ' disabled' : '') + '>打印' +
      groupPapers[plan.groups[0].paper].label + '组</button>';
  } else if (job && !job.done) {
    if (job.paused) {
      print = '<button class="btn btn-primary" onclick="pausePaperGroups(false)"' + lock + '>继续处理本组</button>';
    } else if (job.awaiting) {
      print = '<button class="btn" onclick="submitPaperGroup(true)"' + lock + '>' +
        (rejected ? '重试当前组' : '重打当前组') + '</button>' +
        '<button class="btn btn-primary" onclick="confirmPaperGroup()"' + lock + '>确认本组已出纸</button>';
    } else {
      print = '<button class="btn btn-primary" onclick="submitPaperGroup(false)"' + lock + '>' +
        (rejected ? '重试当前组' : (job.index ? '已换好纸，打印' : '打印') +
          groupPapers[active.paper].label + '组') + '</button>';
    }
    if (!job.paused) print = '<button class="btn" onclick="pausePaperGroups(true)"' + lock + '>暂停任务</button>' + print;
  }
  var body = document.getElementById('groupBody');
  var scrollTop = body.scrollTop;
  body.innerHTML =
    '<div class="group-columns"><div><p>打印机：' + escHtml(view.settings.printerName || '未选择') + '</p>' +
    (!job ? '<div class="group-preview-actions"><button class="btn" onclick="changeGroupPaper(-1,\'a4\')"' + frozen +
      '>勾选项设为 A4</button><button class="btn" onclick="changeGroupPaper(-1,\'voucher\')"' + frozen +
      '>勾选项设为凭证纸</button></div>' : '') +
    '<ol class="group-file-list">' + rows + '</ol>' +
    (plan.groups.length > 1 ? '<label>先打 <select onchange="changeFirstPaper(this.value)"' + frozen + '>' + options +
      '</select></label>' : '') +
    '<div>' + groups + '</div></div>' +
    '<div class="group-preview-pane">' + previewHtml + '</div></div>';
  body.scrollTop = scrollTop;
  var groupStatus = document.getElementById('groupStatus');
  groupStatus.textContent = status;
  groupStatus.classList.toggle('print-rejected', rejected && !view.busy);
  document.getElementById('groupActions').innerHTML =
    '<button class="btn" onclick="closeGroupPrint()"' + lock + '>' +
    (job && !job.done ? '结束任务，返回本批' : '返回本批') + '</button>' +
    (rejected ? '<button class="btn" onclick="savePaperGroup(true)"' + lock + '>保存本组 PDF</button>' : '') + print;
}

function changeGroupPaper(index, paper) {
  var view = groupView;
  if (!view || view.busy || view.job) return;
  (index < 0 ? view.files : [view.files[index]]).forEach(function(file) {
    if (groupPapers[paper]) groupOverrides.set(file, paper);
    else groupOverrides.delete(file);
  });
  view.image = null;
  view.error = '';
  renderGroupPrint();
}

function changeGroupCopies(paper, value) {
  if (groupView.busy || groupView.job) return;
  groupView.copies[paper] = Math.min(99, Math.max(1, parseInt(value, 10) || 1));
  renderGroupPrint();
}

function changeFirstPaper(paper) {
  if (groupView.busy || groupView.job) return;
  groupView.first = paper;
  renderGroupPrint();
}

function selectGroupPreview(paper) {
  if (groupView.busy) return;
  groupView.selected = paper;
  groupView.previewPage = 0;
  groupView.image = null;
  renderGroupPrint();
}

function closeGroupPrint() {
  if (!groupView || groupView.busy) return;
  if (groupView.job && !groupView.job.done &&
      !window.confirm('结束任务并返回本批？已经提交的作业可在 Windows 打印队列处理。')) return;
  document.getElementById('groupPrintDialog').close();
  groupView = null;
}

function pausePaperGroups(paused) {
  if (groupView.busy || !groupView.job || groupView.job.done) return;
  groupView.job.paused = paused;
  renderGroupPrint();
}

function confirmPaperGroup() {
  var job = groupView.job;
  if (groupView.busy || !job || !job.awaiting || job.paused) return;
  groupView.printError = '';
  job.awaiting = false;
  if (job.index + 1 === job.groups.length) job.done = true;
  else {
    job.index++;
    selectGroupPreview(job.groups[job.index].paper);
  }
  groupView.error = '';
  renderGroupPrint();
}

async function runGroupAction(view, action, isPrint) {
  view.busy = true;
  view.error = '';
  if (isPrint) view.printError = '';
  renderGroupPrint();
  try { await action(); }
  catch (error) {
    if (isPrint) view.printError = groupPapers[view.job.groups[view.job.index].paper].label +
      '组打印失败。\n' + (error instanceof Error ? error.message : String(error));
    else view.error = String(error);
  }
  finally { view.busy = false; renderGroupPrint(); }
}

async function submitPaperGroup(retry) {
  var view = groupView;
  if (!view || view.busy || !view.settings.printerName) return;
  if (!view.job) {
    var plan = preparePaperGroups(view);
    if (retry || plan.pending.length || !plan.groups.length) return;
    view.job = {
      groups: plan.groups.map(function(group) {
        return { paper: group.paper, copies: group.copies,
          pdf: buildLayoutRequest(group.files, group.settings),
          print: buildLayoutRequest(group.files, group.settings, null, { forPrint: true }) };
      }),
      printerName: view.settings.printerName, collate: view.settings.collate,
      index: 0, awaiting: false, paused: false, done: false, submissions: {}
    };
  }
  var job = view.job;
  if (job.done || job.paused || (retry !== job.awaiting)) return;
  var group = job.groups[job.index];
  if (view.selected !== group.paper) selectGroupPreview(group.paper);
  await runGroupAction(view, async function() {
    var result = await invoke('invoice_group_output', {
      request: group.print, action: 'print', printerName: job.printerName,
      copies: group.copies, collate: job.collate, forceCustom: group.paper === 'voucher'
    });
    if (!result.submitted) throw Error('未收到打印队列接收确认');
    job.submissions[group.paper] = (job.submissions[group.paper] || 0) + 1;
    job.awaiting = true;
  }, true);
}

function currentGroupPdf(view, paper = view.selected) {
  var groups = view.job ? view.job.groups : preparePaperGroups(view).groups;
  var group = groups.find(function(item) { return item.paper === paper; });
  if (!group) return null;
  return group.pdf || buildLayoutRequest(group.files, group.settings);
}

async function previewPaperGroup() {
  var view = groupView;
  if (!view || view.busy) return;
  var pdf = currentGroupPdf(view);
  if (!pdf) return;
  view.previewPage = Math.max(0, Math.min(pdf.pages.length - 1, parseInt(document.getElementById('groupPage').value, 10) - 1 || 0));
  view.image = null;
  await runGroupAction(view, async function() {
    var result = await invoke('invoice_group_output', {
      request: pdf, action: 'preview', previewPage: view.previewPage, copies: 1, collate: false
    });
    if (!/^data:image\/(?:jpeg|png);base64,[A-Za-z0-9+/=]+$/.test(result.image)) throw Error('没有可预览的纸张');
    view.image = result.image;
  });
}

async function savePaperGroup(activeGroup) {
  var view = groupView;
  if (!view || view.busy) return;
  var paper = activeGroup ? view.job.groups[view.job.index].paper : view.selected;
  var pdf = currentGroupPdf(view, paper);
  if (!pdf) return;
  await runGroupAction(view, async function() {
    var path = await invoke('plugin:dialog|save', { options: {
      defaultPath: '商衡发票管家_' + groupPapers[paper].label + '.pdf',
      filters: [{ name: 'PDF', extensions: ['pdf'] }]
    } });
    if (!path) return;
    await invoke('invoice_group_output', {
      request: pdf, action: 'save', outputPath: path, copies: 1, collate: false
    });
    view.error = groupPapers[paper].label + '组 PDF 已保存。';
  });
}
