// =====================================================
// 商衡发票管家 — 主入口
// v1.10.5 — 预览加速 + 批量加载 + 智能缓存 + IPC 异步化
// =====================================================

// Detect Tauri — use var to avoid conflict with Tauri's injected scripts
var isTauri = window.__TAURI_INTERNALS__ !== undefined;
var invoke  = isTauri ? window.__TAURI_INTERNALS__.invoke : null;
var hasOcr  = false; // Set to true at startup if OCR feature is available
var _ocrBuildFeature = null; // Rust get_config 的编译期 OCR 标识，用于关于页
var APP_VERSION = ''; // Filled at startup from Rust get_app_version()
var _winrtPdfAvailable = true; // Set to false at startup if WinRT PDF component is missing

// =====================================================
// Constants
// =====================================================
// 纸张规格：w/h 为 mm；证件照另带常用像素尺寸（pxW/pxH，证件照按 300DPI，身份证照按 350DPI）
var PAPER = {
  A4:{w:210,h:297}, A5:{w:148,h:210}, B5:{w:176,h:250}, letter:{w:216,h:279}, legal:{w:216,h:356},
  voucher:{w:groupPapers.voucher.height,h:groupPapers.voucher.width},
  photoPaper5:{w:89,h:127,name:'5寸相纸',usage:'3R，证件照拼版常用'},
  photoPaper6:{w:102,h:152,name:'6寸相纸',usage:'4R，证件照拼版常用'},
  photoSmall1:{w:22,h:32,name:'小一寸',usage:'驾驶证、部分准考证',pxW:260,pxH:378},
  photo1:{w:25,h:35,name:'一寸',usage:'简历、学籍、体检表、教资',pxW:295,pxH:413},
  photoBig1:{w:33,h:48,name:'大一寸',usage:'护照、港澳台通行证',pxW:390,pxH:567},
  photoSmall2:{w:35,h:45,name:'小二寸',usage:'签证、公考、资格审核',pxW:413,pxH:531},
  photo2:{w:35,h:49,name:'二寸',usage:'毕业证、职称、考试报名',pxW:413,pxH:579},
  photoId:{w:26,h:32,name:'身份证照片/社保卡',usage:'白底有回执，350DPI',pxW:358,pxH:441},
  // 身份证/银行卡实际卡片尺寸（85.6×54mm），只用于相纸模式的照片规格，不进纸张规格
  photoCard:{w:85.6,h:54,name:'身份证',usage:'实际卡片尺寸，可拼 A4 打印'}
};
var PAPER_STANDARD = ['A4','A5','B5','letter','legal','voucher'];
var PAPER_STANDARD_NAMES = { A4:'A4', A5:'A5', B5:'B5', letter:'Letter', legal:'Legal', voucher:'发票专用纸张' };
var PAPER_PHOTO_PAPER = ['photoPaper5','photoPaper6'];
var PAPER_PHOTO = ['photoSmall1','photo1','photoBig1','photoSmall2','photo2','photoId'];
var PAPER_PHOTO_SIZES = PAPER_PHOTO.concat(['photoCard']);
var MM2PX = 96 / 25.4;
var PDF_RENDER_DPI = 300;  // Print/save DPI — Must match Rust RENDER_DPI
var PDF_PREVIEW_DPI = 150;  // Preview DPI — faster loading, lower resolution
var MIN_RENDER_PX = 3508;  // A4 long side at 300 DPI — minimum rendered pixels
var WHITE_THRESHOLD = 245; // Pixel value threshold for white-edge trimming

// =====================================================
// State
// =====================================================
// 默认快捷布局（顶部工具栏按钮，可插拔）：原 6 个常用 + 4×5 一页 20 格总览（#11）
var DEFAULT_QUICK_LAYOUTS = [
  { cols: 1, rows: 1 },   // 1×1
  { cols: 2, rows: 1 },   // 1×2
  { cols: 3, rows: 2 },   // 2×3
  { cols: 1, rows: 2 },   // 2×1
  { cols: 2, rows: 2 },   // 2×2
  { cols: 3, rows: 3 },   // 3×3
  { cols: 5, rows: 4 }    // 4×5
];
function normalizeQuickLayoutValue(value) {
  return Math.max(1, Math.min(10, parseInt(value) || 1));
}
function normalizeQuickLayoutMax(value) {
  return Math.max(0, Math.min(20, parseInt(value) || 0));
}
function cloneQuickLayouts(items) {
  if (!Array.isArray(items)) return [];
  return items.map(function(q) {
    return {
      cols: normalizeQuickLayoutValue(q && q.cols),
      rows: normalizeQuickLayoutValue(q && q.rows)
    };
  });
}
function defaultQuickLayouts() {
  return cloneQuickLayouts(DEFAULT_QUICK_LAYOUTS);
}
var S = {
  files: [],
  currentPage: 0,
  totalPages: 0,
  viewZoom: 0,
  previewViewMode: 'single',
  layout: { cols: 1, rows: 1, orient: 'landscape' },
  // 顶部工具栏快捷排版按钮（可插拔）：内置 7 个，可增删改、排序
  quickLayouts: defaultQuickLayouts(),
  quickLayoutMax: 0,  // 顶部显示数量，0=全部
  editIdx: -1,
  selectedSlot: -1,  // Index of currently selected slot in preview (for per-slot adjustment)
  extraSlots: [],    // 多选：除主选中外的同页槽位索引；翻页/列表重排即清空（issue #64）
  amtMode: 'tax',
  printedFilter: 'all',
  fileFilter: 'all',
  typeFilter: 'all',
  formatFilter: 'all',
  filterCollapsed: true,
  fileView: 'list',
  ocrPrecision: 'standard',
  feat: {
    cutline: true, number: false, border: false, trimWhite: false, trimPad: 3,
    watermark: false, collate: true, duplex: false, pageNum: false,
    printDate: false, footer: false,
    copyBadge: false,
    autoOpenPdf: true,
    ocrEnabled: false,
    pdfTextEnabled: true,
    customFM: false,
    fileListMemory: false,
    autoDedup: false,
    autoEnhance: false,
    compatFlat: false,
    pasteMode: false, pasteBindLine: true, pasteShowSig: true,
    photoMode: false
  }
};

// Track newly added file IDs for entrance animation
var _newFileIds = {};

// =====================================================
// File Object Factory — unified creation with defaults
// =====================================================
function createFileObj(opts) {
  var obj = {
    id: opts.id || ('f' + Date.now() + Math.random().toString(36).slice(2)),
    name: opts.name || '',
    size: opts.size || 0,
    type: opts.type || '',
    checked: true,
    previewUrl: opts.previewUrl || '',
    copies: 1,
    rotation: 0,
    note: '',
    amount: opts.amount || 0,
    amountTax: opts.amountTax || 0,
    amountNoTax: opts.amountNoTax || 0,
    taxAmount: opts.taxAmount || 0,
    img: opts.img || null,
    // Original dimensions: prefer explicit ow/oh (from Rust FileData.origW/origH for thumbnails),
    // fall back to img.naturalWidth/naturalHeight (full-size images and rendered PDF pages).
    ow: opts.ow || (opts.img ? opts.img.naturalWidth : 0),
    oh: opts.oh || (opts.img ? opts.img.naturalHeight : 0),
    renderDpi: opts.renderDpi || PDF_RENDER_DPI,
    sellerName: opts.sellerName || '',
    sellerCreditCode: opts.sellerCreditCode || '',
    invoiceNo: opts.invoiceNo || '',
    invoiceDate: opts.invoiceDate || '',
    buyerName: opts.buyerName || '',
    buyerCreditCode: opts.buyerCreditCode || '',
    invoiceType: opts.invoiceType || '',
    itemName: opts.itemName || '',            // 项目名称（发票明细首行，best-effort 识别）
    invoiceRemark: opts.invoiceRemark || '',  // 发票备注（票面「备注」栏，best-effort 识别）
    _ocrText: opts._ocrText || '',
    _isTicket: opts._isTicket || false,
    _isToll: opts._isToll || false,
    _isMedical: opts._isMedical || false,
    _loading: opts._loading || false,
    _placeholder: opts._placeholder || false,   // 版面空白占位（只占槽位，不打印不统计）
    _ocrPending: false,
    _xmlInvoice: opts._xmlInvoice || false,
    // Disk path for the original file (when available).
    // Used by Rust to read bytes directly, skipping base64 encode/decode.
    _filePath: opts.filePath || '',
    // PDF source info for ocr_pdf_page command (zero IPC round-trip OCR).
    // Set when this fileObj represents a PDF page rendered via render_pdf_pages.
    _pdfPath: opts.pdfPath || '',
    _pdfSourceName: opts.pdfSourceName || '',
    _pdfPageIdx: opts.pdfPageIdx != null ? opts.pdfPageIdx : -1,
    // Per-slot adjustment: scale & position within the layout slot
    slotScale: opts.slotScale || 1,        // 1.0 = default (contain-fit size)
    slotOffsetX: opts.slotOffsetX || 0,    // X offset in mm (0 = centered)
    slotOffsetY: opts.slotOffsetY || 0,    // Y offset in mm (0 = centered)
    // 裁剪白边缓存：trimmedBox 为内容在渲染位图中的像素范围（供 PDF 矢量裁切换算），
    // trimmedW/trimmedH 为裁剪后尺寸，未裁剪时为 0（回退到 ow/oh）
    trimmedUrl: null,
    trimmedBox: null,
    trimmedW: 0,
    trimmedH: 0,
    _printed: false                        // True after successful print
  };

  // Apply saved per-file adjustments if memory is enabled
  if (S.feat.slotAdjMemory && S._fileAdjMap) {
    var saved = S._fileAdjMap[obj.name];
    if (saved) {
      obj.slotScale = saved.scale != null ? saved.scale : obj.slotScale;
      obj.slotOffsetX = saved.offX != null ? saved.offX : obj.slotOffsetX;
      obj.slotOffsetY = saved.offY != null ? saved.offY : obj.slotOffsetY;
    }
  }

  // Restore saved note for this file
  if (S._notesMap && S._notesMap[obj.name]) {
    obj.note = S._notesMap[obj.name];
  }
  // Restore printed state
  var printKey = obj._filePath || obj._pdfPath;
  if (printKey && _printedMap && _printedMap[printKey]) {
    obj._printed = true;
  }

  return obj;
}

// =====================================================
// Helpers
// =====================================================
var toastT = null;
// v2.1.1: Toast 防抖,避免批量加载时频繁 innerHTML 写入
var _toastLoadMsg = '';
var _toastLoadTimer = null;
function toast(msg, dur = 2500) {
  clearTimeout(_toastLoadTimer);
  _toastLoadTimer = null;
  clearTimeout(toastT);
  var e = document.getElementById('toast');
  e.textContent = msg;
  e.classList.add('show');
  if (dur > 0) toastT = setTimeout(function() { e.classList.remove('show'); }, dur);
}
function toastLoading(msg) {
  _ocrToastActive = true;
  _toastLoadMsg = msg;
  // 防抖: 100ms 内多次调用只更新一次 DOM
  if (_toastLoadTimer === null) {
    _toastLoadTimer = setTimeout(function() {
      toast(_toastLoadMsg, 0);
      var spinner = document.createElement('span');
      spinner.className = 'toast-spinner';
      spinner.setAttribute('aria-hidden', 'true');
      document.getElementById('toast').prepend(spinner);
    }, 100);
  }
}
function toastDone(msg) { toast(msg, 2500); }
function hideToast() {
  clearTimeout(_toastLoadTimer);
  _toastLoadTimer = null;
  clearTimeout(toastT);
  document.getElementById('toast').classList.remove('show');
}
function syncSlider(s, n) { document.getElementById(n).value = s.value; }
function syncRange(n, s) { document.getElementById(s).value = n.value; }

/**
 * Enable mouse wheel to increment/decrement number inputs and range sliders.
 * Delegated to the sidebar; covers all settings panel inputs and adj panel inputs.
 * Focus-gated (issue #33): only responds after the input is clicked into focus,
 * so plain scrolling over the sidebar never mutates values or swallows the scroll.
 */
function setupInputWheelSupport() {
  var sidebar = document.querySelector('.sidebar');
  if (!sidebar) return;
  sidebar.addEventListener('wheel', function(e) {
    var t = e.target;
    if (t.tagName !== 'INPUT') return;
    if (t.type !== 'number' && t.type !== 'range') return;
    if (document.activeElement !== t) return;
    e.preventDefault();

    var step = parseFloat(t.step) || 1;
    if (t.type === 'range') step = parseFloat(t.step) || 1;
    var min = t.hasAttribute('min') ? parseFloat(t.min) : -Infinity;
    var max = t.hasAttribute('max') ? parseFloat(t.max) : Infinity;
    var val = parseFloat(t.value);
    if (isNaN(val)) val = 0;

    if (e.deltaY < 0) val += step;
    else if (e.deltaY > 0) val -= step;

    val = Math.max(min, Math.min(max, val));
    // Round to step precision to avoid floating-point noise
    var decimals = (step.toString().split('.')[1] || '').length;
    val = parseFloat(val.toFixed(Math.max(decimals, 0)));

    t.value = val;
    t.dispatchEvent(new Event('input', { bubbles: true }));
    t.dispatchEvent(new Event('change', { bubbles: true }));
  }, { passive: false });
}
function showLoading(t) { document.getElementById('loadingText').textContent = t || '处理中...'; document.getElementById('loadingProgress').classList.add('hidden'); document.getElementById('loadingDetail').classList.add('hidden'); document.getElementById('loading').classList.remove('hidden'); }
function hideLoading() { document.getElementById('loading').classList.add('hidden'); document.getElementById('loadingProgress').classList.add('hidden'); document.getElementById('loadingDetail').classList.add('hidden'); }
function updateLoadingProgress(phase, current, total) {
  var pct = total > 0 ? Math.round(current / total * 100) : 0;
  var bar = document.getElementById('loadingBar');
  var prog = document.getElementById('loadingProgress');
  var detail = document.getElementById('loadingDetail');
  var text = document.getElementById('loadingText');
  if (bar) bar.style.width = pct + '%';
  if (prog) prog.classList.remove('hidden');
  if (detail) {
    if (phase === 'build') {
      detail.textContent = current + ' / ' + total + ' 页';
      if (text) text.textContent = '正在排版...';
    } else if (phase === 'save') {
      detail.textContent = '';
      if (text) text.textContent = '正在写入PDF...';
    } else if (phase === 'print') {
      detail.textContent = current + ' / ' + total + ' 页';
      if (text) text.textContent = '正在渲染打印...';
    } else if (phase === 'flatten') {
      detail.textContent = current + ' / ' + total + ' 页';
      if (text) text.textContent = '正在转为兼容格式...';
    } else {
      detail.textContent = current + ' / ' + total;
      if (text) text.textContent = '正在处理...';
    }
    if (detail.textContent) detail.classList.remove('hidden'); else detail.classList.add('hidden');
  }
}
function fmtSize(b) { return b < 1024 ? b + 'B' : b < 1048576 ? (b / 1024).toFixed(1) + 'KB' : (b / 1048576).toFixed(1) + 'MB'; }
function escHtml(s) { return (s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }

function showMissingPrintComponent(id, title, message) {
  var modal = document.getElementById(id);
  if (!modal) {
    modal = document.createElement('div');
    modal.id = id;
    modal.className = 'modal-bg hidden';
    modal.innerHTML = '<div class="modal" role="dialog" aria-modal="true" aria-label="' + title + '">' +
      '<div class="modal-title">' + title + '</div><div class="modal-body"></div>' +
      '<div class="modal-actions"><button class="btn" data-use-reader>切换到 PDF 阅读器</button>' +
      '<button class="btn btn-primary" data-close>关闭</button></div></div>';
    modal.querySelector('[data-use-reader]').onclick = switchToPdfMode;
    modal.querySelector('[data-close]').onclick = function() { modal.classList.add('hidden'); };
    document.body.appendChild(modal);
  }
  modal.querySelector('.modal-body').textContent = message;
  modal.classList.remove('hidden');
}

function showSumatraPdfMissing() {
  showMissingPrintComponent('sumatraPdfModal', '缺少 SumatraPDF 组件',
    '缺少随包的 SumatraPDF.exe。请联系管理员重新部署完整的离线包。');
}

function showPdfiumMissing(reason) {
  showMissingPrintComponent('pdfiumModal', '缺少 PDFium 组件',
    reason + ' 缺少随包的 pdfium.dll。请联系管理员重新部署完整的离线包。');
}

function switchToPdfMode() {
  document.getElementById('printMode').value = 'pdf';
  saveSettings();
  var modal1 = document.getElementById('sumatraPdfModal');
  if (modal1) modal1.classList.add('hidden');
  var modal2 = document.getElementById('pdfiumModal');
  if (modal2) modal2.classList.add('hidden');
  toast('已切换到 PDF 阅读器模式');
}

// Convert data URL to Uint8Array
function dataUrlToUint8Array(dataUrl) {
  var base64 = dataUrl.split(',')[1] || dataUrl;
  var binaryStr = atob(base64);
  var bytes = new Uint8Array(binaryStr.length);
  for (var i = 0; i < binaryStr.length; i++) bytes[i] = binaryStr.charCodeAt(i);
  return bytes;
}

// Downsample a data URL image for faster OCR IPC transfer.
// Renders to a canvas at max `maxDim` pixels on the longest side, exports as JPEG.
// Returns a Promise<string> with the downsampled data URL.
function downsampleForOcr(dataUrl, maxDim) {
  return new Promise(function(resolve) {
    if (!dataUrl || dataUrl.length < 100000) { resolve(dataUrl); return; }
    try {
      var img = new Image();
      img.onload = function() {
        var longest = Math.max(img.naturalWidth, img.naturalHeight);
        if (longest <= maxDim) { resolve(dataUrl); return; }
        var scale = maxDim / longest;
        var w = Math.round(img.naturalWidth * scale);
        var h = Math.round(img.naturalHeight * scale);
        var canvas = document.createElement('canvas');
        canvas.width = w; canvas.height = h;
        var ctx = canvas.getContext('2d');
        ctx.drawImage(img, 0, 0, w, h);
        resolve(canvas.toDataURL('image/jpeg', 0.92));
      };
      img.onerror = function() { resolve(dataUrl); };
      img.src = dataUrl;
    } catch(e) { resolve(dataUrl); }
  });
}

function ocrMaxDim() {
  var p = S.ocrPrecision || 'standard';
  if (p === 'fast') return 1280;
  if (p === 'precise') return 2800;
  return 1920;
}

// =====================================================
// FILE UPLOAD — via Tauri dialog plugin
// =====================================================
async function restoreFiles(paths) {
  _isRestoringFiles = true;
  _restoringFileList = true; // 恢复期内禁止落盘快照：S.files 尚不完整，会把上次的文件列表写成残表
  try {
    var checks = await Promise.all(paths.map(function(p) {
      return invoke('check_path_exists', { path: p })
        .then(function(info) { return { path: p, valid: !!(info && info.exists && info.isFile) }; })
        .catch(function() { return { path: p, valid: false }; });
    }));
    var valid = checks.filter(function(c) { return c.valid; }).map(function(c) { return c.path; });
    var skipped = paths.length - valid.length;
    if (!valid.length) {
      _isRestoringFiles = false;
      renderFileList();
      if (skipped > 0) toast('上次的 ' + skipped + ' 个文件已不存在，已自动跳过');
      return;
    }
    try {
      if (valid.length <= 3) {
        toastLoading('恢复 ' + valid.length + ' 个文件...');
        var fileDataList = await invoke('open_invoice_files', { paths: valid });
        if (fileDataList && fileDataList.length > 0) {
          await processFileDataList(fileDataList);
        }
      } else {
        await processFilesIncremental(valid);
      }
    } catch(e) {
      toast('恢复发票列表失败: ' + String(e));
    }
    // Delay to allow async applyPdfTextToResults callbacks to finish
    // before clearing the OCR-skip flag (they fire after processFileDataList returns)
    setTimeout(function() { _isRestoringFiles = false; }, 3000);
    if (skipped > 0) toast('上次的 ' + skipped + ' 个文件已不存在，已自动跳过');
  } finally {
    _restoringFileList = false;
    if (_restoreSavePending) { _restoreSavePending = false; saveSettings(); }
  }
}

var _insertSlotIdx = -1;   // 点击版面空白槽位加号上传时的目标槽位，-1 表示普通追加
var _slotUploadActive = false; // Prevent concurrent uploads from sharing insertion state

async function openFileDialog() {
  if (isTauri && invoke) {
    try {
      var result = await invoke('plugin:dialog|open', {
        options: {
          multiple: true,
          title: '选择发票文件',
          filters: [{ name: '发票文件', extensions: ['pdf', 'jpg', 'jpeg', 'png', 'bmp', 'ofd', 'xml'] }]
        }
      });
      if (!result) return [];
      return typeof result === 'string' ? [result] : (Array.isArray(result) ? result : []);
    } catch (err) {
      console.error('Dialog error:', err);
      hideToast();
      toast('打开文件对话框失败: ' + String(err));
      return [];
    }
  }
  document.getElementById('fileInput').click();
  return null;
}

async function addPaths(paths) {
  if (paths.length <= 3) {
    toastLoading('读取 ' + paths.length + ' 个文件...');
    var fileDataList = await invoke('open_invoice_files', { paths: paths });
    if (fileDataList && fileDataList.length > 0) {
      await processFileDataList(fileDataList);
    } else {
      toast('无法读取所选文件');
    }
  } else {
    await processFilesIncremental(paths);
  }
}

async function triggerUpload() {
  if (_slotUploadActive || _loadingBatchActive) {
    toast('当前仍在加载发票，请稍候再添加');
    return;
  }
  _slotUploadActive = true;
  _insertSlotIdx = -1;
  var browserPending = false;
  try {
    var paths = await openFileDialog();
    if (paths === null) {
      browserPending = true;
      var inputEl = document.getElementById('fileInput');
      var onPickerFocus = function() {
        window.removeEventListener('focus', onPickerFocus);
        setTimeout(function() {
          if (!inputEl.files || inputEl.files.length === 0) {
            _insertSlotIdx = -1;
            _slotUploadActive = false;
          }
        }, 100);
      };
      window.addEventListener('focus', onPickerFocus);
      return;
    }
    if (paths.length === 0) return;
    await addPaths(paths);
  } catch (err) {
    console.error('Add files error:', err);
    toast('文件加载失败: ' + String(err));
  } finally {
    if (!browserPending) {
      _insertSlotIdx = -1;
      _slotUploadActive = false;
    }
  }
}

// 点击版面空白槽位的加号：上传发票并插入到该槽位对应位置
async function addFileToSlot(slotIdx) {
  if (_slotUploadActive || _loadingBatchActive) {
    toast('当前仍在加载发票，请稍候再补传');
    return;
  }
  _slotUploadActive = true;
  _insertSlotIdx = slotIdx;
  var browserPending = false;
  try {
    var paths = await openFileDialog();
    // Browser fallback completes through handleFileInput(), which consumes the
    // insertion state after the native file picker fires its change event.
    if (paths === null) {
      browserPending = true;
      // A native input does not fire `change` when the picker is cancelled.
      // Release the slot lock on the focus return path in that case.
      var inputEl = document.getElementById('fileInput');
      var onPickerFocus = function() {
        window.removeEventListener('focus', onPickerFocus);
        setTimeout(function() {
          if (!inputEl.files || inputEl.files.length === 0) {
            _insertSlotIdx = -1;
            _slotUploadActive = false;
          }
        }, 100);
      };
      window.addEventListener('focus', onPickerFocus);
      return;
    }
    if (paths.length === 0) return;
    await addPaths(paths);
  } catch (err) {
    console.error('Add files error:', err);
    toast('文件加载失败: ' + String(err));
  } finally {
    if (!browserPending) {
      _insertSlotIdx = -1;
      _slotUploadActive = false;
    }
  }
}

// 槽位上传的插入准备：返回 { insertAt, blankCount, replaceIdx }
// - 目标槽位已有空白占位 → replaceIdx = 占位在 S.files 中的索引（升级替换）
// - 目标槽位在当前 active 文件之后 → 中间空槽位用占位补齐（insertAt + blankCount）
// 实现"点击哪个格子，新文件就固定出现在哪个格子"的精准定位
function prepareSlotInsertion() {
  var files = getActiveFiles();
  var perPage = getPerPage(getSettings());
  var pos = S.currentPage * perPage + _insertSlotIdx;
  var reverse = document.getElementById('pageOrder').value === 'reverse';
  if (pos < 0) return { insertAt: S.files.length, blankCount: 0, replaceIdx: -1 };
  var target = pos < files.length ? files[pos] : null;
  if (target) {
    if (target._placeholder) {
      // 目标槽位是空白占位：升级替换（保留其他留白）
      return { insertAt: -1, blankCount: 0, replaceIdx: S.files.indexOf(target), reverse: reverse };
    }
    // 目标槽位已有文件（防御，正常不会点到这里）：按显示顺序插入
    var targetIdx = S.files.indexOf(target);
    return { insertAt: reverse ? targetIdx : targetIdx + 1, blankCount: 0, replaceIdx: -1, reverse: reverse };
  }
  // 目标槽位在当前 active 文件之后：补足中间空白
  var blankCount = pos - files.length;
  // Reverse mode renders the tail of S.files first, so append-to-display means
  // inserting at the head of the underlying array.
  var insertAt = reverse ? 0 : S.files.length;
  if (files.length > 0) {
    var last = S.files.indexOf(files[files.length - 1]);
    if (last >= 0 && !reverse) insertAt = last + 1;
  }
  return { insertAt: insertAt, blankCount: blankCount, replaceIdx: -1, reverse: reverse };
}

// 在指定位置插入空白占位对象，返回占位数量（供加载函数同步偏移 placeholder 插入点）
function insertBlankSlots(insertAt, count) {
  for (var b = 0; b < count; b++) {
    var blank = createFileObj({ name: '空白占位', _placeholder: true });
    blank.checked = false;
    S.files.splice(insertAt + b, 0, blank);
  }
}

var _lastInsertedId = null;   // 槽位上传后用于定位新文件的 id

// 槽位上传完成后定位到新插入的文件：跳页 + 高亮列表 + 选中槽位
function locateInsertedFile(id) {
  if (!id) return;
  var f = null;
  for (var i = 0; i < S.files.length; i++) {
    if (S.files[i].id === id) { f = S.files[i]; break; }
  }
  if (!f) return;
  var files = getActiveFiles();
  var activeIdx = files.indexOf(f);
  if (activeIdx < 0) return;
  var perPage = getPerPage(getSettings());
  S.currentPage = Math.floor(activeIdx / perPage);
  _activeFileIdx = S.files.indexOf(f);
  setSelectedSlot(activeIdx % perPage);
}

// 左侧文件列表滚动到当前激活项（renderFileList 之后调用）
function scrollActiveFileIntoView() {
  if (_activeFileIdx < 0) return;
  var list = document.getElementById('fileList');
  if (!list) return;
  var el = list.querySelector('.file-item[data-idx="' + _activeFileIdx + '"]');
  if (el) el.scrollIntoView({ block: 'nearest' });
}

async function handleFileInput(fl) {
  try {
    if (!fl || !fl.length) return;
    await processFiles(Array.from(fl));
  } finally {
    _insertSlotIdx = -1;
    _slotUploadActive = false;
    document.getElementById('fileInput').value = '';
  }
}

// Process FileData array from Rust backend — instant placeholders, then load in parallel + render sequentially
async function processFileDataList(fileDataList) {
  var total = fileDataList.length;
  var completed = 0;
  var added = 0;
  var slotInsert = _insertSlotIdx >= 0;
  var firstPlaceholder = null;
  _loadingBatchActive = true;

  // 1. Create placeholder entries immediately for instant visual feedback
  var insertAt = S.files.length;
  var replaceIdx = -1;
  if (_insertSlotIdx >= 0) {
    var prep = prepareSlotInsertion();
    replaceIdx = prep.replaceIdx;
    insertAt = prep.insertAt;
  }
  if (replaceIdx >= 0) {
    // Replace exactly the clicked placeholder. Additional files are inserted
    // in display order, independent of whether placeholders are contiguous.
    var targetPh = S.files[replaceIdx];
    var firstFd = fileDataList[0];
    targetPh._placeholder = false;
    targetPh.checked = true;
    targetPh.name = firstFd.name;
    targetPh.size = firstFd.size;
    targetPh.type = firstFd.ext;
    targetPh._loading = true;
    targetPh._placeholderKey = targetPh.id;
    firstFd._phKey = targetPh._placeholderKey;
    firstPlaceholder = targetPh;
    _newFileIds[targetPh.id] = true;
    for (var ri = 1; ri < fileDataList.length; ri++) {
      var rfd = fileDataList[ri];
      var rph = createFileObj({ name: rfd.name, size: rfd.size, type: rfd.ext, _loading: true });
      rph._placeholderKey = rph.id;
      rfd._phKey = rph._placeholderKey;
      S.files.splice(prep.reverse ? replaceIdx : replaceIdx + ri, 0, rph);
      _newFileIds[rph.id] = true;
    }
  } else {
    if (_insertSlotIdx >= 0) {
      insertBlankSlots(insertAt, prep.blankCount);
      if (!prep.reverse) insertAt += prep.blankCount;
    }
    fileDataList.forEach(function(fd, fi) {
      var ph = createFileObj({
        name: fd.name,
        size: fd.size,
        type: fd.ext,
        _loading: true
      });
      ph._placeholderKey = ph.id;
      fd._phKey = ph._placeholderKey;
      if (fi === 0) firstPlaceholder = ph;
      S.files.splice(prep && prep.reverse ? insertAt : insertAt + fi, 0, ph);
      _newFileIds[ph.id] = true;
    });
  }

  // Render placeholders immediately — user sees skeleton items right away
  renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();

  // Show "加载中" toast immediately with spinner
  toastLoading('加载中 0/' + total);

  // Count how many files will need OCR (for batch tracking)
  var ocrEligibleCount = S.feat.ocrEnabled ? fileDataList.length : 0;
  if (ocrEligibleCount >= 1) {
    _ocrBatchTotal = ocrEligibleCount;
  }

  // 2. Start all loads in parallel (efficient for PDF IPC), then process results sequentially for incremental rendering
  var loadPromises = fileDataList.map(function(fd) {
    return loadFileFromDataUrlFast(fd).catch(function(err) {
      console.error('Load file error:', fd.name, err);
      return null;
    });
  });

  var startTime = Date.now();
  var updateIntervalMs = Math.max(50, Math.min(150, Math.floor(500 / total)));
  var hasNewResults = false;

  var updateInterval = setInterval(function() {
    if (hasNewResults) {
      renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();
      hasNewResults = false;
    }
  }, updateIntervalMs);

  var lastToastUpdate = 0;
  try {
    for (var fdIdx = 0; fdIdx < fileDataList.length; fdIdx++) {
      var r = await loadPromises[fdIdx];
      completed++;

      var fd = fileDataList[fdIdx];
      var phIdx = -1;
      for (var i = 0; i < S.files.length; i++) {
        if (S.files[i]._placeholderKey === fd._phKey) { phIdx = i; break; }
      }

      if (phIdx >= 0 && r) {
        var items = Array.isArray(r) ? r : [r];
        items.forEach(function(it) { _newFileIds[it.id] = true; });
        if (slotInsert && !_lastInsertedId && firstPlaceholder && fd._phKey === firstPlaceholder._placeholderKey) _lastInsertedId = items[0].id;
        S.files.splice.apply(S.files, [phIdx, 1].concat(items));
        added += items.length;
      } else if (phIdx >= 0) {
        S.files.splice(phIdx, 1);
      }

      var now = Date.now();
      if (now - lastToastUpdate > 100 || completed >= total) {
        lastToastUpdate = now;
        var ocrRemaining = ocrBusyCount();
        var isLast = (completed >= total);
        if (isLast) {
          if (ocrRemaining > 0 && S.feat.ocrEnabled) {
            var ocrDone2 = _ocrBatchTotal > 0 ? _ocrBatchTotal - ocrRemaining : 0;
            toastLoading('加载完成，识别中 ' + ocrDone2 + '/' + _ocrBatchTotal);
          }
        } else {
          if (ocrRemaining > 0 && S.feat.ocrEnabled) {
            var ocrDone = _ocrBatchTotal > 0 ? _ocrBatchTotal - ocrRemaining : 0;
            toastLoading('加载中 ' + completed + '/' + total + '，识别中 ' + ocrDone + '/' + _ocrBatchTotal);
          } else {
            toastLoading('加载中 ' + completed + '/' + total);
          }
        }
      }

      hasNewResults = true;
      await nextFrame();
    }
  } finally {
    clearInterval(updateInterval);
    _loadingBatchActive = false;
  }
  if (slotInsert) locateInsertedFile(_lastInsertedId);
  if (S.feat.autoDedup) removeDuplicates(true);
  renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();
  scrollActiveFileIntoView();

  _insertSlotIdx = -1;
  _lastInsertedId = null;
  maybeAutoTrim();  // 裁剪白边开关跨会话记忆：加载完成后自动补裁剪

  // 含 _pdfTextPending：文字层提取尚未结算时不能提前收尾，否则「文字层已覆盖、
  // OCR 全被跳过」的批次会停在加载提示上不收尾（toastLoading 不自动隐藏）
  if (ocrBusyCount() === 0) {
    _ocrToastActive = false;
    _ocrBatchTotal = 0;
    _ocrBatchAddedCount = 0;
    var elapsed = Date.now() - startTime;
    var minToastDelay = Math.max(300, 800 - elapsed);
    if (added > 0) {
      var doneMsg = '已加载 ' + added + ' 张发票';
      setTimeout(function() { toast(doneMsg, 2500); }, minToastDelay);
    } else {
      toast('文件加载失败');
    }
  } else {
    _ocrBatchAddedCount = added;
  }
}

// Process an array of File objects (browser fallback) — instant placeholders, then load in parallel + render sequentially
async function processFiles(files) {
  var total = files.length;
  var completed = 0;
  var added = 0;
  var slotInsert = _insertSlotIdx >= 0;
  var firstPlaceholder = null;
  _loadingBatchActive = true;

  // Create placeholder entries immediately
  var insertAt = S.files.length;
  var replaceIdx = -1;
  if (_insertSlotIdx >= 0) {
    var prep = prepareSlotInsertion();
    replaceIdx = prep.replaceIdx;
    insertAt = prep.insertAt;
  }
  if (replaceIdx >= 0) {
    var targetPh = S.files[replaceIdx];
    var firstFile = files[0];
    var firstExt = firstFile.name.split('.').pop().toLowerCase();
    targetPh._placeholder = false;
    targetPh.checked = true;
    targetPh.name = firstFile.name;
    targetPh.size = firstFile.size;
    targetPh.type = firstExt;
    targetPh._loading = true;
    targetPh._placeholderKey = targetPh.id;
    firstFile._phKey = targetPh._placeholderKey;
    firstPlaceholder = targetPh;
    _newFileIds[targetPh.id] = true;
    for (var ri = 1; ri < files.length; ri++) {
      var rfile = files[ri];
      var rext = rfile.name.split('.').pop().toLowerCase();
      var rph = createFileObj({ name: rfile.name, size: rfile.size, type: rext, _loading: true });
      rph._placeholderKey = rph.id;
      rfile._phKey = rph._placeholderKey;
      S.files.splice(prep.reverse ? replaceIdx : replaceIdx + ri, 0, rph);
      _newFileIds[rph.id] = true;
    }
  } else {
    if (_insertSlotIdx >= 0) {
      insertBlankSlots(insertAt, prep.blankCount);
      if (!prep.reverse) insertAt += prep.blankCount;
    }
    files.forEach(function(file, fi) {
      var ext = file.name.split('.').pop().toLowerCase();
      var ph = createFileObj({
        name: file.name,
        size: file.size,
        type: ext,
        _loading: true
      });
      ph._placeholderKey = ph.id;
      file._phKey = ph._placeholderKey;
      if (fi === 0) firstPlaceholder = ph;
      S.files.splice(prep && prep.reverse ? insertAt : insertAt + fi, 0, ph);
      _newFileIds[ph.id] = true;
    });
  }
  renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();

  // Show "加载中" toast immediately with spinner
  toastLoading('加载中 0/' + total);

  // Count how many files will need OCR (for batch tracking)
  var ocrEligibleCount = S.feat.ocrEnabled ? files.length : 0;
  if (ocrEligibleCount >= 1) {
    _ocrBatchTotal = ocrEligibleCount;
  }

  // Start all loads in parallel (efficient for FileReader I/O), then process results sequentially for incremental rendering
  var loadPromises = files.map(function(file) {
    return loadFileFast(file).catch(function(err) {
      console.error('Load file error:', file.name, err);
      return null;
    });
  });

  for (var fIdx = 0; fIdx < files.length; fIdx++) {
    var file = files[fIdx];
    var r = await loadPromises[fIdx];
    completed++;

    var phIdx = -1;
    for (var i = 0; i < S.files.length; i++) {
      if (S.files[i]._placeholderKey === file._phKey) { phIdx = i; break; }
    }

    if (phIdx >= 0 && r) {
      var items = Array.isArray(r) ? r : [r];
      items.forEach(function(it) { _newFileIds[it.id] = true; });
      if (slotInsert && !_lastInsertedId && firstPlaceholder && file._phKey === firstPlaceholder._placeholderKey) _lastInsertedId = items[0].id;
      S.files.splice.apply(S.files, [phIdx, 1].concat(items));
      added += items.length;
    } else if (phIdx >= 0) {
      S.files.splice(phIdx, 1);
    }

    // Update loading progress toast
    var ocrRemaining = _ocrQueue.length + _ocrRunning;
    var isLast = (completed >= total);
    if (isLast) {
      // Last file loaded — check if OCR still running
      if (ocrRemaining > 0 && S.feat.ocrEnabled) {
        var ocrDone2 = _ocrBatchTotal > 0 ? _ocrBatchTotal - ocrRemaining : 0;
        toastLoading('加载完成，识别中 ' + ocrDone2 + '/' + _ocrBatchTotal);
      }
      // else: will be handled after the loop (toastDone)
    } else {
      if (ocrRemaining > 0 && S.feat.ocrEnabled) {
        var ocrDone = _ocrBatchTotal > 0 ? _ocrBatchTotal - ocrRemaining : 0;
        toastLoading('加载中 ' + completed + '/' + total + '，识别中 ' + ocrDone + '/' + _ocrBatchTotal);
      } else {
        toastLoading('加载中 ' + completed + '/' + total);
      }
    }

    renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();

    // Yield to browser for painting — ensures user sees each file appear incrementally
    await nextFrame();
  }

  // Loading batch complete
  if (slotInsert) locateInsertedFile(_lastInsertedId);
  if (S.feat.autoDedup) removeDuplicates(true);
  renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();
  scrollActiveFileIntoView();

  _loadingBatchActive = false;
  _insertSlotIdx = -1;
  _lastInsertedId = null;
  maybeAutoTrim();  // 裁剪白边开关跨会话记忆：加载完成后自动补裁剪

  if (_ocrQueue.length === 0 && _ocrRunning === 0) {
    _ocrToastActive = false;
    _ocrBatchTotal = 0;
    _ocrBatchAddedCount = 0;
    toastDone(added > 0 ? '已加载 ' + added + ' 张发票' : '文件加载失败');
  } else {
    _ocrBatchAddedCount = added;
  }
}

// Incremental loading: read files one-by-one, render in small batches.
// Strategy: skeleton placeholders (stable layout) + parallel background load + batch render every 3 files.
async function processFilesIncremental(paths) {
  try {
    return await _processFilesIncremental(paths);
  } finally {
    _loadingBatchActive = false;
    _insertSlotIdx = -1;
    _lastInsertedId = null;
    document.getElementById('fileList').classList.remove('batch-loading');
  }
}
async function _processFilesIncremental(paths) {
  var total = paths.length;
  var added = 0;
  var startTime = Date.now();
  var slotInsert = _insertSlotIdx >= 0;
  _loadingBatchActive = true;

  // 1. Create ALL skeleton placeholders immediately
  var placeholders = [];
  var insertAt = S.files.length;
  var replaceIdx = -1;
  if (_insertSlotIdx >= 0) {
    var prep = prepareSlotInsertion();
    replaceIdx = prep.replaceIdx;
    insertAt = prep.insertAt;
  }
  if (replaceIdx >= 0) {
    var targetPh = S.files[replaceIdx];
    var firstPath = paths[0];
    var firstParts = firstPath.split(/[\\/]/);
    targetPh._placeholder = false;
    targetPh.checked = true;
    targetPh.name = firstParts[firstParts.length - 1];
    targetPh.size = 0;
    targetPh.type = '';
    targetPh._loading = true;
    targetPh._placeholderKey = targetPh.id;
    _newFileIds[targetPh.id] = true;
    placeholders.push(targetPh);
    for (var ri = 1; ri < paths.length; ri++) {
      var nameParts = paths[ri].split(/[/\\]/);
      var rph = createFileObj({ name: nameParts[nameParts.length - 1], size: 0, type: '', _loading: true });
      rph._placeholderKey = rph.id;
      S.files.splice(prep.reverse ? replaceIdx : replaceIdx + ri, 0, rph);
      _newFileIds[rph.id] = true;
      placeholders.push(rph);
    }
  } else {
    if (_insertSlotIdx >= 0) {
      insertBlankSlots(insertAt, prep.blankCount);
      if (!prep.reverse) insertAt += prep.blankCount;
    }
    paths.forEach(function(p, pi) {
      var nameParts = p.split(/[/\\]/);
      var name = nameParts[nameParts.length - 1];
      var ph = createFileObj({ name: name, size: 0, type: '', _loading: true });
      ph._placeholderKey = ph.id;
      S.files.splice(prep && prep.reverse ? insertAt : insertAt + pi, 0, ph);
      _newFileIds[ph.id] = true;
      placeholders.push(ph);
    });
  }
  renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();

  document.getElementById('fileList').classList.add('batch-loading');
  toastLoading('加载中 0/' + total);

  if (S.feat.ocrEnabled) { _ocrBatchTotal = total; }

  // 2. Batch read all files in one IPC call
  var fileDataMap = {};
  try {
    var allFileData = await invoke('open_invoice_files', { paths: paths });
    if (allFileData && allFileData.length > 0) {
      for (var ai = 0; ai < allFileData.length; ai++) {
        fileDataMap[allFileData[ai].path || ''] = allFileData[ai];
      }
    }
  } catch (err) {
    console.error('Batch read error:', err);
  }

  // 3. Start all renders in parallel, then process results incrementally
  var loadPromises = placeholders.map(function(ph, pi) {
    var path = paths[pi];
    var fd = fileDataMap[path];
    if (!fd) return Promise.resolve(null);
    return loadFileFromDataUrlFast(fd).catch(function(err) {
      console.error('Load error:', fd.name, err);
      return null;
    });
  });

  // 处理任意完成的 Promise，而不是按顺序
  var remaining = placeholders.slice();
  var promises = loadPromises.slice();
  var completedCount = 0;
  // 视图刷新按时间片合并：渲染数据早已并行就绪时，逐文件全量重绘 + 双 rAF
  // 会让加载白耗数秒（renderFileList 是 O(n) 重建，累计 O(n²)）。每 ≥100ms 才
  // 重绘一次并让帧；渲染 IPC 本身慢时（完成间隔本就 >100ms）行为与逐文件刷新
  // 完全等价，进度与骨架屏反馈不受影响。
  var lastFlushTs = Date.now();
  var UI_FLUSH_MS = 100;

  while (remaining.length > 0) {
    // 等待任意一个完成
    var winner = await Promise.race(
      promises.map(function(p, i) {
        return p
          .then(function(r) { return { result: r, idx: i, success: true }; })
          .catch(function() { return { idx: i, success: false }; });
      })
    );

    // 找到对应的索引并处理
    var ph = remaining[winner.idx];
    var phIdx = S.files.indexOf(ph);
    remaining.splice(winner.idx, 1);
    promises.splice(winner.idx, 1);
    completedCount++;

    if (phIdx >= 0 && winner.success && winner.result) {
      var items = Array.isArray(winner.result) ? winner.result : [winner.result];
      items.forEach(function(it) { _newFileIds[it.id] = true; });
      if (slotInsert && !_lastInsertedId && ph === placeholders[0]) _lastInsertedId = items[0].id;
      S.files.splice.apply(S.files, [phIdx, 1].concat(items));
      added += items.length;
    } else if (phIdx >= 0) {
      S.files.splice(phIdx, 1);
    }

    var ocrRemaining = ocrBusyCount();
    var isLast = (completedCount >= total);
    if (isLast) {
      if (ocrRemaining > 0 && S.feat.ocrEnabled) {
        var ocrDone2 = _ocrBatchTotal > 0 ? _ocrBatchTotal - ocrRemaining : 0;
        toastLoading('加载完成，识别中 ' + ocrDone2 + '/' + _ocrBatchTotal);
      }
    } else {
      if (ocrRemaining > 0 && S.feat.ocrEnabled) {
        var ocrDone = _ocrBatchTotal > 0 ? _ocrBatchTotal - ocrRemaining : 0;
        toastLoading('加载中 ' + completedCount + '/' + total + '，识别中 ' + ocrDone + '/' + _ocrBatchTotal);
      } else {
        toastLoading('加载中 ' + completedCount + '/' + total);
      }
    }

    if (Date.now() - lastFlushTs >= UI_FLUSH_MS) {
      lastFlushTs = Date.now();
      renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();
      await nextFrame();
    }
  }

  if (slotInsert) locateInsertedFile(_lastInsertedId);
  if (S.feat.autoDedup) removeDuplicates(true);
  renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();
  scrollActiveFileIntoView();

  maybeAutoTrim();  // 裁剪白边开关跨会话记忆：加载完成后自动补裁剪

  if (ocrBusyCount() === 0) {
    _ocrToastActive = false;
    _ocrBatchTotal = 0;
    _ocrBatchAddedCount = 0;
    var elapsed = Date.now() - startTime;
    var minToastDelay = Math.max(300, 800 - elapsed);
    if (added > 0) {
      var doneMsg = '已加载 ' + added + ' 张发票';
      setTimeout(function() { toast(doneMsg, 2500); }, minToastDelay);
    } else {
      toast('文件加载失败');
    }
  } else {
    _ocrBatchAddedCount = added;
  }
}

// NOTE: loadFile(), loadFileFromDataUrl(), loadPdfFromDataUrl(), loadPdfFromDataUrlFast() removed.
// PDF.js removed in v1.7.1 — all PDF rendering via WinRT native, all text extraction via PP-OCRv6.

// =====================================================
// Fast loading functions — show preview first, OCR in background
// =====================================================

/**
 * Cleanup function called by Rust before closing the window.
 * Clears OCR queues and sets closing flag to prevent new work.
 */
window._tauriCleanup = function() {
  window.__TAURI_CLOSING__ = true;
  _ocrQueue = [];
  _ocrRunning = 0;
  _ocrToastActive = false;
  _ocrFromButton = false;
  _loadingBatchActive = false;
  console.log('[Cleanup] OCR queue cleared, closing flag set');
};
var _loadingBatchActive = false; // True while batch loading is in progress — prevents OCR from dismissing toast
var _ocrQueue = [];
var _ocrRunning = 0;
var _ocrMaxConcurrent = 1; // OCR引擎是Mutex，同时只有1个请求能执行
var _pdfTextPending = 0;   // 尚未结算的 PDF 文字层提取批次数——结算后才决定要不要排队 OCR
// OCR 侧的待处理总量：排队 + 执行中 + 待结算的文字层提取。
// 加载完成判定与按钮计数都要算上文字层，否则「文字层已覆盖、OCR 全被跳过」时
// 加载提示会停在「识别中」不收尾（toastLoading 不带自动隐藏）
function ocrBusyCount() { return _ocrQueue.length + _ocrRunning + _pdfTextPending; }
var _ocrToastActive = false; // track if "识别中" toast is showing
var _ocrFromButton = false;  // true = OCR triggered by single-file button click (show per-file result toast)
var _ocrBatchTotal = 0;     // Total files in current batch (for progress display)
var _ocrBatchAddedCount = 0; // Total added files in current loading batch (for final toast message)


/** Yield to browser for reliable painting — double rAF ensures at least one frame is painted */
function nextFrame() { return new Promise(function(r) { requestAnimationFrame(function() { requestAnimationFrame(r); }); }); }
var _activeFileIdx = -1;   // Index of currently active/highlighted file in sidebar
var _printedMap = {};      // Printed state cache: {filePath: true}
var _restoreFilePaths = null; // File paths to restore on startup
var _isRestoringFiles = false; // True while restoring files (skip OCR)
var _listDrag = null;          // 左侧列表拖拽排序状态机 (#26)
var _listDragBound = false;    // 列表拖拽事件只绑定一次
var _listDragSuppressClick = false; // 拖拽松手后吞掉浏览器派发的 click
var _listDragHintShown = false; // 本次会话是否已提示过列表拖拽手势

// 单色 stroke 图标（16 基准，currentColor 跟随按钮色）——JS 动态按钮用
var ICONS = {
  search: uiIcon('scan-text'),
  grid: uiIcon('grid-2x2'),
  list: uiIcon('list'),
  square: uiIcon('square'),
  checkSquare: uiIcon('square-check')
};

function _onOcrTaskDone() {
  _ocrRunning--;
  var remaining = _ocrQueue.length + _ocrRunning;
  // Only update OCR toast when batch loading is NOT active (loading loop handles its own toast)
  if (remaining > 0 && _ocrToastActive && !_loadingBatchActive) {
    var done = _ocrBatchTotal > 0 ? _ocrBatchTotal - remaining : 0;
    if (_ocrBatchTotal > 0) {
      toastLoading('识别中 ' + done + '/' + _ocrBatchTotal);
    } else {
      toastLoading('识别中，剩余 ' + remaining + ' 张');
    }
  }
  updateOcrAllBtn();
  if (!window.__TAURI_CLOSING__) _drainOcrQueue();
}

function _drainOcrQueue() {
  if (window.__TAURI_CLOSING__) return;
  while (_ocrRunning < _ocrMaxConcurrent && _ocrQueue.length > 0) {
    var task = _ocrQueue.shift();
    _ocrRunning++;
    task().then(_onOcrTaskDone).catch(_onOcrTaskDone);
  }
  // All OCR done — dismiss loading toast (but NOT if batch loading is still active)
  if (ocrBusyCount() === 0 && _ocrToastActive && !_loadingBatchActive) {
    _ocrToastActive = false;
    var wasBatchTotal = _ocrBatchTotal;
    var wasAddedCount = _ocrBatchAddedCount;
    var wasFromButton = _ocrFromButton;
    _ocrBatchTotal = 0;
    _ocrBatchAddedCount = 0;
    _ocrFromButton = false;
    updateOcrAllBtn();
    // Single-file OCR from button click shows its own result toast in applyOcrAsync
    // For batch operations (loading or ocrAll), show completion toast here
    if (!wasFromButton) {
      if (wasAddedCount > 0) {
        toastDone('已加载并识别 ' + wasAddedCount + ' 张发票');
      } else if (wasBatchTotal > 0) {
        toastDone('识别完成');
      }
    }
  }
}

function updateOcrAllBtn() {
  var btn = document.getElementById('ocrAllBtn');
  if (!btn) return;
  var remaining = ocrBusyCount();
  if (remaining > 0) {
    var done = _ocrBatchTotal > 0 ? _ocrBatchTotal - remaining : 0;
    btn.innerHTML = _ocrBatchTotal > 0
      ? '<span class="ocr-spinner"></span> ' + done + '/' + _ocrBatchTotal
      : '<span class="ocr-spinner"></span> ' + remaining;
    btn.disabled = true;
    btn.title = '识别中 ' + (_ocrBatchTotal > 0 ? done + '/' + _ocrBatchTotal : '剩余' + remaining);
  } else {
    btn.innerHTML = ICONS.search;
    btn.disabled = false;
    btn.title = '一键识别';
  }
}

function applyOcrAsync(fileObj, dataUrl) {
  if (!hasOcr || !isTauri || !invoke || window.__TAURI_CLOSING__) return;
  if (_isRestoringFiles) return; // Skip OCR during file list restoration
  // Skip OCR if PDF text extraction already covered all key fields
  if (fileObj._pdfTextExtracted && fileObj.sellerName && fileObj.amountTax > 0) {
    console.log('[OCR] PDF文字提取已覆盖关键字段，跳过OCR');
    return;
  }
  fileObj._ocrPending = true;
  updateFileItem(fileObj);
  updateOcrAllBtn();
  var hasFilePath = !!(fileObj._filePath);
  var isPdfPage = !!(fileObj._pdfPath && fileObj._pdfPageIdx >= 0);
  _ocrQueue.push(function() {
    var ocrPromise;
    if (isPdfPage) {
      // PDF page: use ocr_pdf_page — Rust renders + OCRs in one pass (zero IPC round-trip)
      ocrPromise = applyOcrPdfPage(fileObj);
    } else if (hasFilePath) {
      ocrPromise = applyOcr(fileObj, '', fileObj._filePath);
    } else {
      ocrPromise = downsampleForOcr(dataUrl, ocrMaxDim()).then(function(ocrDataUrl) {
        return applyOcr(fileObj, ocrDataUrl);
      });
    }
    return ocrPromise.then(function() {
      fileObj._ocrPending = false;
      // 先排除医疗明细页，再去重——否则明细页会以「去重」名义被整页删掉，
      // 主票不挂徽章且 toast 误导（明细页 no: 与主票同号）
      finalizeMedicalDetailPages([fileObj]);
      if (S.feat.autoDedup) {
        var autoRemoved = removeDuplicates(true);
        if (autoRemoved) { updatePreview(); updatePrintBtn(); updateSummaryBtn(); }
      }
      // updateAmountSummary 内含 rebuildPdfInvoiceGroups，必须先跑：跨页组的
      // 合计页/末页金额徽章要等分组重建后才算得出来
      updateAmountSummary();
      updateFileItem(fileObj);
      updateGroupSiblings(fileObj);
      // Show result toast only for single-file OCR triggered by button click
      // (_ocrFromButton === true means user clicked OCR on one file)
      // During batch loading or ocrAll, progress is shown via _onOcrTaskDone
      if (_ocrFromButton && _ocrQueue.length === 0 && _ocrRunning <= 1) {
        var amt = fileObj.amountTax || fileObj.amountNoTax;
        toast(amt > 0 ? '识别成功 \u00A5' + amt.toFixed(2) : '识别完成，未识别到金额', 2500);
      }
    }).catch(function(e) {
      fileObj._ocrPending = false;
      console.warn('[OCR] 后台识别失败:', e);
      if (_ocrFromButton && _ocrQueue.length === 0 && _ocrRunning <= 1) {
        toast('识别失败', 2500);
      }
    });
  });
  // Show toast with remaining count
  var remaining = _ocrQueue.length + _ocrRunning;
  if (_ocrToastActive) {
    var done = _ocrBatchTotal > 0 ? _ocrBatchTotal - remaining : 0;
    toastLoading(_ocrBatchTotal > 0 ? '识别中 ' + done + '/' + _ocrBatchTotal : '识别中，剩余 ' + remaining + ' 张');
  }
  _drainOcrQueue();
}

function buildAmtBadge(f) {
  var amt = f.amountTax || f.amountNoTax;
  var fromGroup = false;
  // 跨页发票的非合计页：金额在合计页上，本页金额留空（不进统计），但列表里补挂同一个
  // 绿色金额，一眼就能确认这张票已认出来（_multiPageInvoice.groupAmount）
  if (!amt && f._multiPageInvoice && f._multiPageInvoice.groupAmount > 0) {
    amt = f._multiPageInvoice.groupAmount;
    fromGroup = true;
  }
  // 跨页票明细页（非合计页）的金额徽章一律淡绿：金额无论是本页识别值还是借用合计页值，
  // 都不属于统计口径，与合计页深绿区分（issue #40）
  var isDetail = !!(f._multiPageInvoice && !f._multiPageInvoice.isSummary);
  if (amt > 0) {
    var gtip = fromGroup
      ? ' title="同一张发票的合计金额（在合计页，本页不重复计入统计）"'
      : (isDetail ? ' title="跨页票明细页：金额以合计页为准，本页不重复计入统计"' : '');
    return '<span class="amt-badge' + (isDetail ? ' group' : '') + '"' + gtip + '>\u00A5' + amt.toFixed(2) + '</span>';
  }
  if (f._amtValidationFail) {
    var v = f._amtValidationFail;
    var tip = '\u26A0 金额校验失败\n含税: \u00A5' + v.amountTax.toFixed(2) +
      '\n不含税: \u00A5' + v.amountNoTax.toFixed(2) +
      '\n税额: \u00A5' + v.taxAmount.toFixed(2) +
      '\n验证: \u00A5' + v.amountNoTax.toFixed(2) + ' + \u00A5' + v.taxAmount.toFixed(2) + ' = \u00A5' + (Math.round((v.amountNoTax + v.taxAmount) * 100) / 100).toFixed(2) + ' \u2260 \u00A5' + v.amountTax.toFixed(2);
    return '<span class="amt-warn-badge" title="' + escHtml(tip) + '">\u26A0\u00A5' + v.amountTax.toFixed(2) + '</span>';
  }
  if (f._ocrPending) {
    return '<span class="ocr-spinner" title="识别中"></span>';
  }
  return '';
}

/**
 * Incrementally update a single file item's badges in the sidebar
 */
function updateFileItem(fileObj) {
  var idx = S.files.indexOf(fileObj);
  if (idx < 0) return;
  var list = document.getElementById('fileList');
  var items = list.querySelectorAll('.file-item');
  if (!items[idx]) { renderFileList(); return; }
  var f = fileObj;
  var cb = f.copies > 1 ? '<span class="copy-badge">' + f.copies + '份</span>' : '';
  var mpb = buildMultiPageBadge(f);
  var rb = f.rotation ? '<span class="rot-badge">' + f.rotation + '°</span>' : '';
  var ab = buildAmtBadge(f);
  var pd = f._printed ? '<span class="printed-dot" title="已打印">\u2713</span>' : '';
  if (S.fileView === 'grid') {
    // grid 卡片：更新 card-meta（与 renderFileList grid 分支字段顺序一致）
    var cardMetaEl = items[idx].querySelector('.card-meta');
    if (cardMetaEl) {
      var gdupb = f._dup ? '<span class="dup-badge" title="检测到重复发票">\u26A0</span>' : '';
      cardMetaEl.innerHTML = pd + ab + cb + mpb + rb + gdupb + '<span class="card-size" title="文件大小">' + fmtSize(f.size) + '</span>';
    }
    var gsellerInner = sellerRowHtml(f, false);
    var sellerLine = items[idx].querySelector('.card-seller');
    if (sellerLine) {
      sellerLine.innerHTML = gsellerInner;
      sellerLine.title = f.sellerName || '';
      sellerLine.style.display = gsellerInner ? '' : 'none';
    } else if (gsellerInner) {
      var cardNameEl = items[idx].querySelector('.card-name');
      if (cardNameEl && cardNameEl.parentElement) {
        var newSellerLine = document.createElement('div');
        newSellerLine.className = 'card-seller';
        newSellerLine.title = f.sellerName || '';
        newSellerLine.innerHTML = gsellerInner;
        cardNameEl.parentElement.insertBefore(newSellerLine, cardNameEl.nextSibling);
      }
    }
  } else {
    var sellerInner = sellerRowHtml(f, true);
    // 只更新 .file-meta-left，保留 file-meta-right 操作按钮与布局结构
    var leftEl = items[idx].querySelector('.file-meta-left');
    if (leftEl) {
      var dupb = f._dup ? '<span class="dup-badge" title="检测到重复发票：点击左上角「重复」筛选可一键勾选删除">⚠重复</span>' : '';
      leftEl.innerHTML = pd + ab + cb + mpb + rb + dupb + '<span class="file-size">' + fmtSize(f.size) + '</span>';
    }
    var sellerEl = items[idx].querySelector('.file-seller');
    if (sellerEl) {
      sellerEl.innerHTML = sellerInner;
      sellerEl.title = f.sellerName || '';
      sellerEl.style.display = sellerInner ? '' : 'none';
    } else if (sellerInner) {
      // .file-seller didn't exist at render time (no sellerName yet), insert it now
      var nameEl = items[idx].querySelector('.file-name');
      if (nameEl && nameEl.parentElement) {
        var newSeller = document.createElement('div');
        newSeller.className = 'file-seller';
        newSeller.title = f.sellerName || '';
        newSeller.innerHTML = sellerInner;
        nameEl.parentElement.insertBefore(newSeller, nameEl.nextSibling);
      }
    }
  }
  // Update per-file OCR button state (both views share .ocr-btn)
  var ocrBtn = items[idx].querySelector('.ocr-btn');
  if (ocrBtn) {
    if (f._ocrPending) {
      ocrBtn.innerHTML = '<span class="ocr-spinner"></span>';
      ocrBtn.disabled = true;
      ocrBtn.title = '识别中';
      ocrBtn.onclick = null;
    } else {
      ocrBtn.textContent = '\uD83D\uDD0D';
      ocrBtn.disabled = false;
      ocrBtn.title = 'OCR识别';
      ocrBtn.onclick = (function(i) { return function() { ocrFile(i); }; })(idx);
    }
  }
  // 识别/提取完成后类型标记可能刚出现（如 _isTicket），重算该项筛选可见性
  items[idx].style.display = isFileHidden(f) ? 'none' : '';
  scheduleInvoiceGroups();
}

/**
 * 同一张跨页发票的其它页重建一遍徽章。
 * 金额是识别完合计页才知道的，而续页的绿色金额徽章（_multiPageInvoice.groupAmount）
 * 要靠 rebuildPdfInvoiceGroups 才能挂上——所以识别完一页后要把同组的兄弟页刷一遍。
 */
function updateGroupSiblings(f) {
  if (!f._multiPageInvoice) return;
  var gid = f._invoiceGroupId;
  S.files.forEach(function(g) {
    if (g !== f && g._invoiceGroupId === gid) updateFileItem(g);
  });
}

/**
 * Render SVG string to PNG data URL via Canvas.
 * @param {string} svgString - SVG markup
 * @param {number} pageWidthMm - page width in mm
 * @param {number} pageHeightMm - page height in mm
 * @returns {Promise<string>} PNG data URL at 300 DPI
 */
function svgToPngDataUrl(svgString, pageWidthMm, pageHeightMm) {
  return new Promise(function(resolve, reject) {
    // OFD SVG scale=3.5, so viewBox = pageWidth * 3.5
    var svgScale = 3.5;
    var svgW = pageWidthMm * svgScale;
    var svgH = pageHeightMm * svgScale;
    // Target: 300 DPI
    var pxW = Math.round(pageWidthMm * PDF_RENDER_DPI / 25.4);
    var pxH = Math.round(pageHeightMm * PDF_RENDER_DPI / 25.4);

    var blob = new Blob([svgString], { type: 'image/svg+xml;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var img = new Image();
    img.onload = function() {
      var canvas = document.createElement('canvas');
      canvas.width = pxW;
      canvas.height = pxH;
      var ctx = canvas.getContext('2d');
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, pxW, pxH);
      ctx.drawImage(img, 0, 0, svgW, svgH, 0, 0, pxW, pxH);
      URL.revokeObjectURL(url);
      try {
        var pngUrl = canvas.toDataURL('image/png');
        resolve(pngUrl);
      } catch(e) {
        reject(new Error('Canvas toDataURL failed: ' + e.message));
      }
    };
    img.onerror = function() {
      URL.revokeObjectURL(url);
      reject(new Error('SVG image load failed'));
    };
    img.src = url;
  });
}

/**
 * Fast load from FileData — show preview immediately, OCR in background.
 * @param {Object} fd - FileData from Rust: { name, dataUrl, size, ext, path, origW, origH }
 */
function applyPdfTextToResults(results, pdfPath) {
  if (!results || results.length === 0) return Promise.resolve();
  if (!S.feat.pdfTextEnabled) return Promise.resolve();
  var pageIndices = results.map(function(r) { return r._pdfPageIdx; });
  // 返回 Promise：调用方必须等文字层结算完再排队 OCR —— applyOcrAsync 的
  // 「文字层已覆盖关键字段则跳过」守卫读的是此刻的 fileObj 状态，抢跑就等于白 OCR 一遍。
  // _pdfTextPending 让加载收尾知道还有一批识别工作没结算（ocrBusyCount）
  _pdfTextPending++;
  // 统一收尾（成功/失败都走）：先减 pending，再整批刷 UI ——
  // rebuildPdfInvoiceGroups 要等本批所有页结算完才能把 groupAmount / _multiPageInvoice
  // 挂给续页，逐页刷会让续页的页数徽章与金额徽章漏到下次整表重绘才出现；
  // 用双参 then 兜底，catch 自身抛错也不会泄漏 _pdfTextPending（否则加载提示卡死）
  var settle = function() {
    _pdfTextPending--;
    updateAmountSummary();
    results.forEach(function(r) { updateFileItem(r); });
  };
  return invoke('extract_pdf_texts', {
    pdfPath: pdfPath,
    pageIndices: pageIndices
  }).then(function(pdfTextMap) {
    results.forEach(function(r) {
      var pdfText = pdfTextMap[r._pdfPageIdx];
      if (pdfText && pdfText.lines && pdfText.lines.length > 0) {
        applyPdfTextResult(r, pdfText);
      } else {
        console.log('[PDF文字提取] 文本层为空(无CMap/扫描件)，交由调用方回退OCR');
      }
    });
    finalizeMedicalDetailPages(results);
  }).catch(function(err) {
    console.warn('[PDF文字提取] 批量提取失败，回退单页模式:', err);
    return Promise.all(results.map(function(r) {
      return invoke('extract_pdf_text', {
        pdfPath: r._pdfPath,
        pageIdx: r._pdfPageIdx
      }).then(function(pdfText) {
        if (pdfText && pdfText.lines && pdfText.lines.length > 0) {
          applyPdfTextResult(r, pdfText);
        }
      }).catch(function() {}).then(function() {
        finalizeMedicalDetailPages([r]);
      });
    }));
  }).then(settle, settle);
}

function buildPdfResults(pages, id, name, size, filePath) {
  var results = [];
  for (var p = 0; p < pages.length; p++) {
    var pg = pages[p];
    var fileObj = createFileObj({
      id: id + '_p' + (p + 1),
      name: pages.length > 1 ? name.replace(/\.pdf$/i, '') + '_第' + (p + 1) + '页.pdf' : name,
      size: size, type: 'pdf', previewUrl: pg.imageDataUrl,
      ow: pg.width || 0, oh: pg.height || 0,
      renderDpi: pg.renderDpi || PDF_RENDER_DPI,
      pdfPath: filePath, pdfPageIdx: p, pdfSourceName: name
    });
    // 加载批次标识：同一 PDF 在同一次加载中拆出的多页共享 id 前缀，
    // 用于把「单次加载的跨页单票」与「同一文件被拖入两次（真重复）」区分开
    fileObj._batchId = id;
    results.push(fileObj);
  }
  return results;
}

function loadPdfImages(results) {
  return Promise.all(results.map(function(r) {
    return new Promise(function(resolve) {
      var img = new Image();
      img.src = r.previewUrl;
      img.onload = function() { r.img = img; resolve(r); };
      img.onerror = function() { resolve(r); };
    });
  }));
}

function loadFileFromDataUrlFast(fd) {
  var name = fd.name, dataUrl = fd.dataUrl, size = fd.size, ext = fd.ext, filePath = fd.path;
  return new Promise(function(resolve) {
    var id = 'f' + Date.now() + Math.random().toString(36).slice(2);

    if (ext === 'pdf') {
      if (isTauri && invoke && filePath) {
        var renderFn = _winrtPdfAvailable ? 'render_pdf_pages' : 'render_pdf_pages_pdfium';
        var renderLabel = _winrtPdfAvailable ? 'WinRT' : 'PDFium';
        invoke(renderFn, { pdfPath: filePath, dpi: PDF_PREVIEW_DPI, useJpeg: true }).then(async function(pages) {
          if (pages && pages.length > 0) {
            var results = buildPdfResults(pages, id, name, size, filePath);
            resolve(results.length === 1 ? results[0] : results);

            loadPdfImages(results);
            // 先等文字层提取结算，再排队 OCR：文字层已覆盖关键字段的页会被
            // applyOcrAsync 的守卫直接跳过（电子票几乎全部命中），只有文本层为空
            // （扫描件）或字段不全的页才真正跑 OCR
            applyPdfTextToResults(results, filePath).then(function() {
              results.forEach(function(r) {
                if (S.feat.ocrEnabled) applyOcrAsync(r, r.previewUrl);
              });
              // 全部被文字层覆盖时没有任何任务进队列，这里收尾加载提示
              if (!window.__TAURI_CLOSING__) _drainOcrQueue();
            });
            return;
          }
          toast('PDF 渲染结果为空: ' + name);
          resolve(null);
        }).catch(function(err) {
          console.error('[PDF] ' + renderLabel + ' rendering failed:', err);
          if (renderFn === 'render_pdf_pages') {
            _winrtPdfAvailable = false;
            console.warn('[PDF] WinRT failed, trying PDFium fallback...');
            invoke('render_pdf_pages_pdfium', { pdfPath: filePath, dpi: PDF_PREVIEW_DPI, useJpeg: true }).then(async function(pages2) {
              if (pages2 && pages2.length > 0) {
                var results2 = buildPdfResults(pages2, id, name, size, filePath);
                resolve(results2.length === 1 ? results2[0] : results2);

                loadPdfImages(results2);
                applyPdfTextToResults(results2, filePath).then(function() {
                  results2.forEach(function(r) {
                    if (S.feat.ocrEnabled) applyOcrAsync(r, r.previewUrl);
                  });
                  if (!window.__TAURI_CLOSING__) _drainOcrQueue();
                });
                return;
              }
              toast('PDF 渲染失败: ' + name);
              resolve(null);
            }).catch(function(err2) {
              console.error('[PDF] PDFium fallback also failed:', err2);
              var errMsg = String(err2 || '');
              if (errMsg.indexOf('pdfium.dll') >= 0 || errMsg.indexOf('不可用') >= 0) {
                showPdfiumMissing('当前系统的 PDF 组件不可用，预览 PDF 需要本地 PDFium。');
              } else {
                toast('PDF 渲染失败: ' + name);
              }
              resolve(null);
            });
          } else {
            var errMsg2 = String(err || '');
            if (errMsg2.indexOf('pdfium.dll') >= 0 || errMsg2.indexOf('不可用') >= 0) {
              showPdfiumMissing('当前系统的 PDF 组件不可用，预览 PDF 需要本地 PDFium。');
            } else {
              toast('PDF 渲染失败: ' + name);
            }
            resolve(null);
          }
        });
        return;
      }
      // Non-Tauri: PDF files require native rendering
      toast('PDF 格式请使用桌面版打开');
      resolve(null);
    }
    // OFD: SVG vector rendering + structured invoice data from XML (skips OCR)
    else if (ext === 'ofd' && isTauri && invoke && filePath) {
      invoke('parse_ofd', { ofdPath: filePath }).then(function(result) {
        return svgToPngDataUrl(result.svg, result.pageWidth, result.pageHeight).then(function(pngUrl) {
          var img = new Image(); img.src = pngUrl;
          return new Promise(function(r) { img.onload = function() { r({img: img, pngUrl: pngUrl, info: result.invoiceInfo}); }; });
        });
      }).then(function(payload) {
        var info = payload.info || {};
        var fileObj = createFileObj({
          id: id, name: name, size: size, type: 'ofd',
          previewUrl: payload.pngUrl, img: payload.img,
          filePath: filePath || '',  // needed for batch rename
          // Structured data from OFD XML — skip OCR
          amountTax: info.amountTax || 0,
          amountNoTax: info.amountNoTax || 0,
          taxAmount: info.taxAmount || 0,
          sellerName: info.sellerName || '',
          sellerCreditCode: info.sellerTaxId || '',
          invoiceNo: info.invoiceNo || '',
          invoiceDate: info.invoiceDate || '',
          buyerName: info.buyerName || '',
          buyerCreditCode: info.buyerTaxId || '',
          invoiceType: info.invoiceType || '',
          _isToll: !!info.isToll,
          itemName: info.itemName || '',
          invoiceRemark: info.remark || '',
          // OFD page dimensions for layout
          ow: payload.img.naturalWidth,
          oh: payload.img.naturalHeight,
          // Mark as OFD source for PDF generation (FlateDecode)
          _ofdPage: true
        });
        resolve(fileObj);
        // XML/OFD 为结构化数据，不做 OCR 兜底（字段缺失时可在发票弹窗手动补录）
      }).catch(function(err) {
        // Fallback: call open_ofd_images for bitmap extraction
        console.warn('[OFD] parse_ofd failed, falling back to bitmap:', err);
        invoke('open_ofd_images', { ofdPath: filePath }).then(function(fileDataList) {
          if (fileDataList && fileDataList.length > 0) {
            // Load the first page as bitmap fallback
            var fd0 = fileDataList[0];
            var img = new Image(); img.src = fd0.dataUrl;
            img.onload = function() {
              var fileObj = createFileObj({
                id: id, name: fd0.name, size: fd0.size, type: fd0.ext,
                previewUrl: fd0.dataUrl, img: img,
                ow: fd0.origW || 0, oh: fd0.origH || 0
              });
              resolve(fileObj);
              if (S.feat.ocrEnabled) applyOcrAsync(fileObj, fd0.dataUrl);
            };
            img.onerror = function() { resolve(null); };
          } else {
            resolve(null);
          }
        }).catch(function() { resolve(null); });
      });
      return;
    }
    else if (ext === 'ofd') {
      toast('OFD 格式请使用桌面版打开');
      resolve(null);
    }
    // XML 数电票: structured data only, no visual layout
    else if (ext === 'xml' && isTauri && invoke && filePath) {
      invoke('parse_xml_invoice', { xmlPath: filePath }).then(function(info) {
        var fileObj = createFileObj({
          id: id, name: name, size: size, type: 'xml',
          filePath: filePath || '',
          // Structured data from XML — skip OCR
          amountTax: info.amountTax || 0,
          amountNoTax: info.amountNoTax || 0,
          taxAmount: info.taxAmount || 0,
          sellerName: info.sellerName || '',
          sellerCreditCode: info.sellerTaxId || '',
          invoiceNo: info.invoiceNo || '',
          invoiceDate: info.invoiceDate || '',
          buyerName: info.buyerName || '',
          buyerCreditCode: info.buyerTaxId || '',
          invoiceType: info.invoiceType || '',
          _isToll: !!info.isToll,
          itemName: info.itemName || '',
          invoiceRemark: info.remark || '',
          // XML has no preview image — use placeholder dimensions
          ow: 0, oh: 0,
          _xmlInvoice: true
        });
        resolve(fileObj);
      }).catch(function(err) {
        console.warn('[XML] parse_xml_invoice failed:', err);
        toast('XML 发票解析失败: ' + String(err));
        resolve(null);
      });
      return;
    }
    else if (ext === 'xml') {
      toast('XML 格式请使用桌面版打开');
      resolve(null);
    }
    else {
      if (!dataUrl) { resolve(null); return; }
      var img = new Image(); img.src = dataUrl;
      img.onload = function() {
        var result = createFileObj({
          id: id, name: name, size: size, type: ext,
          previewUrl: dataUrl, img: img, filePath: filePath || '',
          // When Rust provides original dimensions (thumbnail mode), use them
          // instead of the thumbnail's naturalWidth/naturalHeight.
          // This ensures correct layout rotation and PDF sizing.
          ow: fd.origW || 0,
          oh: fd.origH || 0
        });
        resolve(result);
        // Background OCR — pass filePath to skip base64 round-trip
        if (S.feat.ocrEnabled) applyOcrAsync(result, dataUrl);
      };
      img.onerror = function() { toast('图片加载失败: ' + name); resolve(null); };
    }
  });
}

/**
 * Fast load File object (browser mode) — show preview first, OCR in background
 */
function loadFileFast(file) {
  return new Promise(function(resolve) {
    var ext = file.name.split('.').pop().toLowerCase();
    var id = 'f' + Date.now() + Math.random().toString(36).slice(2);

    if (ext === 'pdf') {
      // Browser mode: PDF files require native rendering, not available here
      toast('PDF 格式请使用桌面版打开');
      resolve(null);
    }
    else if (['jpg', 'jpeg', 'png', 'bmp'].indexOf(ext) >= 0) {
      var reader = new FileReader();
      reader.onload = async function(e) {
        var img = new Image(); img.src = e.target.result;
        await new Promise(function(r) { img.onload = r; });
        var fileObj = createFileObj({
          id: id, name: file.name, size: file.size, type: ext,
          previewUrl: e.target.result, img: img
        });
        resolve(fileObj);
        if (S.feat.ocrEnabled) applyOcrAsync(fileObj, e.target.result);
      };
      reader.onerror = function() { toast('读取失败: ' + file.name); resolve(null); };
      reader.readAsDataURL(file);
    }
    else if (ext === 'ofd') {
      toast('OFD 格式请使用桌面版打开');
      resolve(null);
    }
    else if (ext === 'xml') {
      toast('XML 格式请使用桌面版打开');
      resolve(null);
    }
    else {
      toast('不支持的格式: ' + ext);
      resolve(null);
    }
  });
}

// =====================================================
// File list management
// =====================================================
var TYPE_FILTER_LABELS = { special: '专票', plain: '普票', ticket: '车票', toll: '通行费', medical: '医疗', nontax: '非税', other: '其他' };
var FORMAT_FILTER_LABELS = { pdf: 'PDF', ofd: 'OFD', image: '图片', xml: 'XML' };

// 发票类型归一化：把各来源的原始类型串收敛成可比较的短标签
// 「电子发票(普通发票)」「增值税普通发票」「普通发票」→ 普票；含「专用」→ 专票；
// 含「非税」→ 非税票据（XML/OFD 财政票据的 invoiceType 直读，无 OCR 文本可用）
function normalizeInvoiceType(raw) {
  if (!raw) return '';
  var s = String(raw).replace(/\s/g, '');
  if (s.indexOf('专用') >= 0) return '专票';
  if (s.indexOf('普通') >= 0) return '普票';
  if (s.indexOf('非税') >= 0) return '非税票据';
  return s;
}

// 「发票类型」单一真源：分类标记（通行费 / 车票 / 非税票据）优先，其次结构化类型
// （XML / OFD 解析、OCR 识别结果），最后兜底「发票」。
// 分类标记优先是必须的：通行费发票、车票也有专普属性，但它们按类别单独排版，
// 若让专普信息抢先，通行费发票会从「通行费发票」退化成「普票」。
// 不再写死「增值税发票」—— 那会让普通发票在汇总表里看起来像专票（issue #35）
function resolveInvoiceType(f) {
  if (!f) return '';
  if (f._isToll) return '通行费发票';
  if (f._isTicket) return f.sellerName || '车票'; // sellerName 存车票标签
  if (f._isMedical) return '医疗收费票据';
  if (f._ocrText && /非税/.test(f._ocrText)) return '非税票据';
  if (f.invoiceType) return normalizeInvoiceType(f.invoiceType);
  return '发票';
}

// 票种使用中性徽标；缺少可归类的票种时省略。缩略图徽章仍显示文件格式。
function typeChipHtml(f) {
  var t = resolveInvoiceType(f);
  if (!t || t === '发票') return '';
  var label = t, raw = t;
  if (t === '专票' || t === '普票') raw = f.invoiceType || t;
  else if (t === '通行费发票') { label = '通行费'; raw = f.invoiceType || t; }
  else if (t === '非税票据') label = '非税';
  else if (t === '医疗收费票据') label = '医疗';
  else if (!f._isTicket) return '';
  return '<span class="vat-badge" title="识别到的票种：' + escHtml(raw) + '">' + escHtml(label) + '</span>';
}

// 医疗票附件徽章：同文件 PDF 的收费明细长页已自动排除打印，在汇总页上留痕
function detailBadgeHtml(f) {
  if (!f._medDetailCount) return '';
  return '<span class="vat-badge detail" title="同文件的收费明细长页已作为附件排除，未参与排版/统计">附' + f._medDetailCount + '页明细</span>';
}

// 销售方徽章：恒为灰色（类型信息全部由票种 chip 表达，不再靠变色）；
// 车票不渲染——其 sellerName 存的是车票标签，由票种 chip 展示
function sellerBadgeHtml(f, withTaxId) {
  if (!f.sellerName || f._isTicket) return '';
  var title = withTaxId ? ' title="' + escHtml(f.sellerCreditCode || f.sellerName) + '"' : '';
  return '<span class="seller-badge"' + title + '>' + escHtml(f.sellerName) + '</span>';
}

// 列表项销售方行内容 = 票种 chip + 附件徽章 + 销售方徽章（皆空返回空串，整行不渲染）
function sellerRowHtml(f, withTaxId) {
  return typeChipHtml(f) + detailBadgeHtml(f) + sellerBadgeHtml(f, withTaxId);
}

// 文件格式标签：jpeg 统一显示 jpg（缩略图徽章用）
function fileFormatLabel(f) {
  return f.type === 'jpeg' ? 'jpg' : String(f.type || '');
}

// 筛选区折叠：默认收起节省侧边栏垂直空间，摘要行仍实时反映激活的筛选
function toggleFilterPanel() {
  S.filterCollapsed = !S.filterCollapsed;
  syncFilterPanel();
  saveSettings();
}

function syncFilterPanel() {
  var sec = document.getElementById('filterSection');
  if (sec) sec.classList.toggle('open', !S.filterCollapsed);
}

function updateFilterSummary() {
  var parts = [];
  if (S.fileFilter === 'duplicates') parts.push('重复');
  else if (S.printedFilter === 'unprinted') parts.push('未打印');
  else if (S.printedFilter === 'printed') parts.push('已打印');
  if (S.typeFilter !== 'all') parts.push(TYPE_FILTER_LABELS[S.typeFilter] || S.typeFilter);
  if (S.formatFilter !== 'all') parts.push(FORMAT_FILTER_LABELS[S.formatFilter] || S.formatFilter);
  var el = document.getElementById('filterSummary');
  if (el) el.textContent = parts.join(' · ');
  var clearBtn = document.getElementById('filterClearBtn');
  if (clearBtn) clearBtn.classList.toggle('hidden', !parts.length);
}

function clearAllFilters(e) {
  e.stopPropagation();
  S.fileFilter = 'all';
  S.printedFilter = 'all';
  S.typeFilter = 'all';
  S.formatFilter = 'all';
  syncFilterButtons();
  syncTypeFilterButtons();
  syncFormatFilterButtons();
  updateFilterSummary();
  applyFilterSelection();
  renderFileList();
  updatePrintBtn();
  updateSummaryBtn();
}

function setPrintedFilter(filter) {
  S.printedFilter = filter;
  S.fileFilter = 'all';
  syncFilterButtons();
  updateFilterSummary();
  applyFilterSelection();
  renderFileList();
  updatePrintBtn();
  updateSummaryBtn();
}

function setFileFilter(filter) {
  if (filter === 'duplicates') { selectDuplicateExtras(); return; }
  S.fileFilter = 'all';
  syncFilterButtons();
  updateFilterSummary();
  applyFilterSelection();
  renderFileList();
  updatePrintBtn();
  updateSummaryBtn();
}

// 类型/格式/状态筛选 = 分批打印工作流维度：切换即切换工作批次，
// 全部非重复筛选的勾选集合 = 当前筛选结果（切换即自动勾选可见项、取消不可见项），
// 右侧预览随之只显示当前筛选结果，避免筛选车票打完后切到发票时残留勾选把车票再打一遍。
// 「重复」筛选除外：它有自己的勾选语义（只勾选每组第一份之后的可靠重复），由 selectDuplicateExtras 接管。
function selectFilteredOnly() {
  var n = 0;
  S.files.forEach(function(f) {
    if (f._loading) return;
    f.checked = !f._placeholder && !isFileHidden(f);
    if (f.checked) n++;
  });
  updatePreview();
  return n;
}

function applyFilterSelection() {
  var n = selectFilteredOnly();
  toast(n ? '已自动勾选当前筛选结果 ' + n + ' 张' : '当前筛选无结果');
}

function setTypeFilter(t) {
  if (S.typeFilter === t) return;
  S.typeFilter = t;
  syncTypeFilterButtons();
  updateFilterSummary();
  applyFilterSelection();
  renderFileList();
  updatePrintBtn();
  updateSummaryBtn();
}

function syncTypeFilterButtons() {
  var active = S.typeFilter;
  document.querySelectorAll('#typeFilterBar .pf-btn').forEach(function(b) {
    b.classList.toggle('pf-active', b.dataset.type === active);
  });
}

// 与票种 chip 共用 resolveInvoiceType 单一真源：非税/专票/普票对 XML/OFD/PDF 文字层
// 等非 OCR 来源同样生效；车票/通行费直判分类标记（resolve 对车票返回的是标签全文）。
// 「其他」= 列表上不渲染票种 chip 的文件（完全未识别 + 识别了但无法归专普的粗粒度串）
function isTypeMatch(f) {
  switch (S.typeFilter) {
    case 'ticket': return !!f._isTicket;
    case 'toll': return !!f._isToll;
    case 'medical': return !!f._isMedical;
    case 'nontax': return resolveInvoiceType(f) === '非税票据';
    case 'special': return resolveInvoiceType(f) === '专票';
    case 'plain': return resolveInvoiceType(f) === '普票';
    case 'other':
      if (f._isTicket || f._isToll || f._isMedical) return false;
      var t = resolveInvoiceType(f);
      return t !== '专票' && t !== '普票' && t !== '非税票据';
    default: return true; // 旧配置残留的 'vat' 等未知值按全部处理
  }
}

function setFormatFilter(t) {
  if (S.formatFilter === t) return;
  S.formatFilter = t;
  syncFormatFilterButtons();
  updateFilterSummary();
  applyFilterSelection();
  renderFileList();
  updatePrintBtn();
  updateSummaryBtn();
}

function syncFormatFilterButtons() {
  var active = S.formatFilter;
  document.querySelectorAll('#formatFilterBar .pf-btn').forEach(function(b) {
    b.classList.toggle('pf-active', b.dataset.format === active);
  });
}

// 格式判定基于 fileObj.type（扩展名）：pdf/ofd/xml 为专属值，
// 其余非空扩展名（jpeg/png/webp/heic/bmp...）均视为图片
function isFormatMatch(f) {
  switch (S.formatFilter) {
    case 'pdf': return f.type === 'pdf';
    case 'ofd': return f.type === 'ofd';
    case 'xml': return f.type === 'xml' || !!f._xmlInvoice;
    case 'image': return !!f.type && f.type !== 'pdf' && f.type !== 'ofd' && f.type !== 'xml';
    default: return true;
  }
}

// 文件在列表中是否隐藏（类型/格式/状态三维筛选合并判定）：
// renderFileList 全量渲染与 updateFileItem 单项更新共用，识别完成改写类型标记后可见性即时重算
function isFileHidden(f) {
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) {
    if (typeof ensureActiveGroupValid === 'function') ensureActiveGroupValid();
    if (!inCurrentGroup(f)) return true;
  }
  if (!isTypeMatch(f) || !isFormatMatch(f)) return true;
  if (S.fileFilter === 'duplicates') return !f._dup;
  if (S.printedFilter === 'printed') return !f._printed;
  if (S.printedFilter === 'unprinted') return f._printed;
  return false;
}

// 按 S.fileFilter / S.printedFilter 统一同步筛选按钮高亮（仅状态行）
function syncFilterButtons() {
  var active = S.fileFilter === 'duplicates' ? 'duplicates' : S.printedFilter;
  document.querySelectorAll('#printFilterBar .pf-btn').forEach(function(b) {
    b.classList.toggle('pf-active', b.dataset.filter === active);
  });
}

// 一键勾选每组第一份之后的重复项，配合删除按钮安全去重。
// 仅勾选按发票号判定的可靠重复（no: key）；sum:（同销售方+金额+日期）疑似重复
// 只保留 ⚠ 标记供人工核对——同日同销售方同金额的两张真发票会被误判，不能自动勾选删除。
// 注意：此操作会覆盖用户原有勾选，toast 中明确提示。
function selectDuplicateExtras() {
  updateDuplicateMarks();
  var inAutoGroup = typeof isAutoGroupsActive === 'function' && isAutoGroupsActive();
  var scopeFiles = inAutoGroup
    ? S.files.filter(inCurrentGroup)
    : S.files;
  if (!scopeFiles.some(function(f) { return f._dup; })) {
    toast(inAutoGroup ? '本组未发现重复项' : '未发现重复项');
    return 0;
  }
  var seen = {};
  var selected = 0;
  var suspected = 0;
  scopeFiles.forEach(function(f) {
    if (f._placeholder || f._loading || !f._dup) {
      f.checked = false;
      return;
    }
    var key = getDupKey(f);
    if (seen[key]) {
      if (key.indexOf('no:') === 0) { f.checked = true; selected++; }
      else { f.checked = false; suspected++; }
    } else {
      seen[key] = true;
      f.checked = false;
    }
  });
  S.fileFilter = 'duplicates';
  S.printedFilter = 'all';
  syncFilterButtons();
  updateFilterSummary();
  renderFileList();
  updatePreview();
  if (selected) {
    toast('已覆盖' + (inAutoGroup ? '本组' : '原有') + '勾选：选中 ' + selected + ' 个重复项（每组保留第一份），点击删除按钮即可去重' +
      (suspected ? '；另有 ' + suspected + ' 个疑似重复仅标记 ⚠，请人工核对' : ''));
  } else {
    toast('未发现可靠重复' + (suspected ? '；' + suspected + ' 个疑似重复（同销售方+金额+日期）仅标记 ⚠，请人工核对' : ''));
  }
  return selected;
}

function getFilteredFiles() {
  var files = S.files;
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) {
    if (typeof ensureActiveGroupValid === 'function') ensureActiveGroupValid();
    files = files.filter(inCurrentGroup);
  }
  if (S.typeFilter !== 'all') files = files.filter(isTypeMatch);
  if (S.formatFilter !== 'all') files = files.filter(isFormatMatch);
  if (S.fileFilter === 'duplicates') return files.filter(function(f) { return f._dup; });
  if (S.printedFilter === 'all') return files;
  return files.filter(function(f) {
    if (S.printedFilter === 'printed') return f._printed;
    if (S.printedFilter === 'unprinted') return !f._printed;
    return true;
  });
}

// ---- 多页发票「逻辑票」分组（issue #40）----
// 同一 PDF 一次加载拆出的多页，若识别到相同发票号，视为「同一张跨页发票」，
// 而非多张独立发票。物理层仍逐页（打印/预览照旧），逻辑层聚合成一张票：
//   _invoiceGroupId           逻辑票分组 id（同页同值）
//   _multiPageInvoice.total   该组总页数
//   _multiPageInvoice.pageNo  当前页序号（从 1 起）
//   _multiPageInvoice.isSummary 是否合计页（统计只计此页）
function getPdfBatchKey(f) {
  if (!f._pdfPath) return null;
  return f._pdfPath + '|' + (f._batchId || f.id);
}

// 逻辑票唯一 id：多页组取首成员，纯单页退化为页自身 id
function getLogicalInvoiceId(f) {
  return f._invoiceGroupId || f.id;
}

// 是否为跨页单票的非合计页（统计/汇总应跳过）
function isMultiPageDetail(f) {
  return !!(f._multiPageInvoice && !f._multiPageInvoice.isSummary);
}

// 幂等重建逻辑票分组。依赖已识别的 invoiceNo；识别异步完成后需重复调用。
function rebuildPdfInvoiceGroups() {
  var groups = {};
  for (var i = 0; i < S.files.length; i++) {
    var f = S.files[i];
    if (f._placeholder || f._xmlInvoice) { delete f._invoiceGroupId; delete f._multiPageInvoice; continue; }
    var bk = getPdfBatchKey(f);
    if (!bk) { delete f._invoiceGroupId; delete f._multiPageInvoice; continue; }
    (groups[bk] = groups[bk] || []).push(f);
  }
  var gk = Object.keys(groups);
  for (var g = 0; g < gk.length; g++) {
    var members = groups[gk[g]];
    if (members.length < 2) { resetGroupMeta(members); continue; }
    members.sort(function(a, b) { return (a._pdfPageIdx || 0) - (b._pdfPageIdx || 0); });
    // 同一张跨页票：组内非空发票号去重后唯一
    var nos = [];
    members.forEach(function(f) { var n = String(f.invoiceNo || '').replace(/\s+/g, '').trim().toUpperCase(); if (n && nos.indexOf(n) < 0) nos.push(n); });
    if (nos.length !== 1) { resetGroupMeta(members); continue; }
    // 合计页 = 组内最后一个识别到含税金额的页；无金额页则取末页
    var summary = null;
    members.forEach(function(f) { if (f.amountTax > 0) summary = f; });
    if (!summary) summary = members[members.length - 1];
    var total = members.length;
    var sumAmt = summary.amountTax || summary.amountNoTax || 0;
    members.forEach(function(f, idx) {
      var isSum = (f === summary);
      f._invoiceGroupId = bk;
      f._multiPageInvoice = { total: total, pageNo: idx + 1, isSummary: isSum };
      // 组内每一页都补挂同一个合计金额：只作展示用（buildAmtBadge），金额字段本身仍留空，
      // 统计口径不变 —— 仍是「只计合计页」
      if (!isSum && sumAmt > 0) {
        f._multiPageInvoice.groupAmount = sumAmt;
      }
      // 明细页回填合计页票种（只补空不覆盖，金额不回填）
      if (summary.invoiceType && !f.invoiceType) f.invoiceType = summary.invoiceType;
      if (summary._isToll && !f._isToll) f._isToll = true;
      if (summary._isTicket && !f._isTicket) f._isTicket = true;
      if (summary._isNonTax && !f._isNonTax) f._isNonTax = true;
      if (summary._isMedical && !f._isMedical) f._isMedical = true;
    });
  }
}

function resetGroupMeta(members) {
  for (var i = 0; i < members.length; i++) { delete members[i]._invoiceGroupId; delete members[i]._multiPageInvoice; }
}

// 生成发票去重key：优先发票号，回退到 销售方+含税金额+日期（针对重复下载被改名的文件）
function getDupKey(f) {
  if (f.invoiceNo) return 'no:' + String(f.invoiceNo).replace(/\s+/g, '').trim().toUpperCase();
  if (f.sellerName && f.amountTax > 0) {
    return 'sum:' + String(f.sellerName).replace(/\s+/g, '').toUpperCase() + '|' + Number(f.amountTax).toFixed(2) + '|' + String(f.invoiceDate || '').replace(/\D/g, '');
  }
  return null;
}

// 标记重复发票：同 key 出现多次的文件置 _dup=true（保留第一份为原迹）。
// 逻辑票感知：同一张跨页发票（组内多页）只计数一次，重复标记按整组置位，
// 避免多页同票号被误判为彼此重复（issue #40）。
function updateDuplicateMarks() {
  rebuildPdfInvoiceGroups();
  var counts = {};
  var seenLogical = {};
  for (var i = 0; i < S.files.length; i++) {
    var f = S.files[i];
    var key = getDupKey(f);
    if (!key) continue;
    var lid = getLogicalInvoiceId(f);
    if (seenLogical[lid]) continue; // 同逻辑票的页只计数一次
    seenLogical[lid] = true;
    counts[key] = (counts[key] || 0) + 1;
  }
  for (var i = 0; i < S.files.length; i++) {
    var key = getDupKey(S.files[i]);
    S.files[i]._dup = !!key && counts[key] > 1;
  }
  // 重复计数按逻辑票（跨页多页算一张），_dup 仍按页整组置位供筛选/删除勾选
  var dupLogical = {};
  for (var i = 0; i < S.files.length; i++) {
    var f2 = S.files[i];
    if (f2._dup && !f2._placeholder) dupLogical[getLogicalInvoiceId(f2)] = true;
  }
  var dupCount = Object.keys(dupLogical).length;
  var dupEl = document.getElementById('duplicateCount');
  if (dupEl) dupEl.textContent = dupCount ? '(' + dupCount + ')' : '';
}

// 删除每组第一份之后的重复项。仅处理按发票号判定的可靠重复（no: key）；
// sum:（同销售方+金额+日期）疑似重复可能是同日同额的两张真发票，只标记不删除，
// 交由人工勾选处理。无 key、加载骨架、排版占位一律不动。
// 逻辑票感知：删除按整组进行——同一张跨页发票绝不拆开单删（防打印缺页）。
// silent=true 为自动去重路径（加载完成/OCR 识别后），删除后仍会 toast 告知用户。
function removeDuplicates(silent) {
  var seen = {}; // key → 已保留的逻辑票 id（该 key 的第一组成员）
  var removedLids = {}; // 被删除的逻辑票 id（跨页多页算一张，计数不膨胀）
  var removed = 0;
  var active = _activeFileIdx >= 0 ? S.files[_activeFileIdx] : null;
  S.files = S.files.filter(function(f) {
    if (f._placeholder || f._loading) return true;
    var key = getDupKey(f);
    if (!key || key.indexOf('no:') !== 0) return true;
    var lid = getLogicalInvoiceId(f);
    if (lid && seen[key] === lid) return true;   // 同逻辑票其余页保留
    if (seen[key] !== undefined) {               // 该 key 已有保留组 → 本逻辑票整组删除
      if (!removedLids[lid]) { removedLids[lid] = true; removed++; }
      return false;
    }
    seen[key] = lid;                              // 记录该 key 第一组的逻辑票 id
    return true;
  });
  _activeFileIdx = active ? S.files.indexOf(active) : -1;
  updateDuplicateMarks();
  if (!silent) {
    S.fileFilter = 'all';
    S.printedFilter = 'all';
    syncFilterButtons();
    updateFilterSummary();
    selectFilteredOnly();
    renderFileList(); updatePreview(); updatePrintBtn(); updateSummaryBtn();
    toast(removed ? '已删除 ' + removed + ' 个重复发票（跨页票整组保留/删除）' : '未发现可删除的重复项');
  } else if (removed) {
    toast('已自动去重：删除 ' + removed + ' 个重复发票（跨页票整组删除）');
  }
  return removed;
}

// =====================================================
// 清晰度体检（issue #39）
// =====================================================
// key（fileSpecKey 的结果）→ ClarityInfo。点「检查清晰度」后填充。
var _clarityMap = {};

// 跨页发票续页徽章：非合计页显示「续 2/3」，合计页显示「共 3 页」（issue #40）
function buildMultiPageBadge(f) {
  if (!f._multiPageInvoice) return '';
  var t = f._multiPageInvoice.total, n = f._multiPageInvoice.pageNo;
  if (!t) return '';
  var label = f._multiPageInvoice.isSummary ? ('共 ' + t + ' 页') : ('续 ' + n + '/' + t);
  return '<span class="mpp-badge" title="同一张发票的第 ' + n + ' / ' + t + ' 页，统计以合计页金额为准">' + label + '</span>';
}

/**
 * 清晰度徽章 —— 只对像素不足的位图源显示。
 * 矢量电子发票（kind='vector'）与分辨率无关，刻意不显示。
 */
function buildClarityBadge(f) {
  var c = _clarityMap[fileSpecKey(f)];
  if (!c || !c.low) return '';
  var dpi = c.effectiveDpi != null ? Math.round(c.effectiveDpi) : 0;
  return '<span class="clarity-badge" title="折算打印 DPI 约 ' + dpi
    + '（源 ' + c.srcW + '×' + c.srcH + 'px），低于阈值，打印会偏糊">⚠ ' + dpi + ' DPI</span>';
}

/**
 * 只读文件头算出每张发票折算后的实际打印 DPI（不解码像素，毫秒级），
 * 让用户在上纸之前就知道哪张会糊。
 */
function runClarityAudit() {
  if (!isTauri || !invoke) { toast('清晰度体检需要桌面版'); return; }
  var files = getActiveFiles();
  if (!files.length) { toast('请先添加发票'); return; }
  var req;
  try { req = buildLayoutRequest(files, getSettings()); }
  catch (e) { toast('构建版式失败：' + e); return; }
  // enhanceMinDpi 是纯提示参数、不进 PDF 缓存比较（见 print.js 的 _cacheExclude），
  // 这里补回 request 供 Rust 的清晰度体检判定 ⚠ 徽章
  req.settings.enhanceMinDpi = parseFloat(document.getElementById('enhanceMinDpi').value) || 250;

  invoke('audit_clarity', { request: req }).then(function (list) {
    var keys = req._specKeys || [];
    _clarityMap = {};
    var low = 0;
    (list || []).forEach(function (c) {
      var k = keys[c.index];
      if (!k) return;
      _clarityMap[k] = c;
      if (c.low) low++;
    });
    renderFileList();

    var el = document.getElementById('claritySummary');
    if (el) {
      if (!low) {
        el.textContent = '✓ 全部达标（矢量电子发票不计入）';
      } else {
        var names = [];
        files.forEach(function (f) {
          var c = _clarityMap[fileSpecKey(f)];
          if (c && c.low) names.push(escHtml(f.name) + '（' + Math.round(c.effectiveDpi) + ' DPI）');
        });
        el.innerHTML = '<span style="color:var(--danger)">' + low + ' 张低于阈值</span>：'
          + names.slice(0, 5).join('、') + (names.length > 5 ? ' 等' : '');
      }
    }
    toast(low ? (low + ' 张发票清晰度不足') : '清晰度检查完成，全部达标');
  }).catch(function (e) {
    toast('清晰度检查失败：' + e);
  });
}

function renderFileList() {
  scheduleInvoiceGroups();
  updateDuplicateMarks();
  var list = document.getElementById('fileList');
  var scrollTop = list.scrollTop;
  var filtered = getFilteredFiles();
  var realCount = filtered.filter(function(f) { return !f._placeholder; }).length;
  var sel = filtered.filter(function(f) { return f.checked; }).length;
  document.getElementById('fileCount').textContent = realCount + ' 张，已选 ' + sel;
  syncSelectAllBtn();
  syncDeleteBtn();
  updateSummaryBtn();
  if (!S.files.length) { list.innerHTML = ''; updateAmountSummary(); return; }

  // Snapshot and clear new-file IDs so animation only plays once
  var currentNewIds = _newFileIds;
  _newFileIds = {};

  var grid = S.fileView === 'grid';
  list.classList.toggle('grid', grid);

  list.innerHTML = S.files.map(function(f, i) {
    var cls = 'file-item';
    if (currentNewIds[f.id]) cls += ' entering';
    if (f._loading) cls += ' loading-item';
    if (i === _activeFileIdx) cls += ' active-item';
    var hidden = isFileHidden(f);
    var hideStyle = hidden ? ' style="display:none"' : '';
    var check = '<button type="button" class="file-check' + (f.checked ? ' checked' : '') +
      '" aria-pressed="' + Boolean(f.checked) + '" aria-label="' + escHtml('勾选 ' + f.name) +
      '" onclick="togCheck(' + i + ')"></button>';
    if (grid) {
      if (f._placeholder) {
        return '<div class="file-item file-card placeholder-item" data-idx="' + i + '"' + hideStyle + '>' +
          '<div class="file-thumb"><div class="blank-thumb">\u25A6</div></div>' +
          '<div class="card-name">空白占位</div>' +
          '<div class="card-meta"><button class="ib card-ib danger" onclick="rmFile(' + i + ')" title="删除空白占位">' + uiIcon('trash') + '</button></div></div>';
      }
      var gcb = f.copies > 1 ? '<span class="copy-badge">' + f.copies + '\u4efd</span>' : '';
      var gmpb = buildMultiPageBadge(f);
      var grb = f.rotation ? '<span class="rot-badge">' + f.rotation + '°</span>' : '';
      var gdupb = f._dup ? '<span class="dup-badge" title="检测到重复发票">⚠</span>' : '';
      var gab = buildAmtBadge(f);
      var gpd = f._printed ? '<span class="printed-dot" title="已打印">✓</span>' : '';
      var gsize = '<span class="card-size" title="文件大小">' + fmtSize(f.size) + '</span>';
      var gsellerInner = sellerRowHtml(f, false);
      var gseller = gsellerInner ? '<div class="card-seller"' + (f.sellerName ? ' title="' + escHtml(f.sellerName) + '"' : '') + '>' + gsellerInner + '</div>' : '';
      var gthumb = f._loading ? '' : (f.previewUrl ? '<img src="' + escHtml(f.previewUrl) + '">' : (f._xmlInvoice ? '<div class="xml-placeholder"><span class="xml-icon">XML</span>' + (f.invoiceNo ? '<span class="xml-no">' + escHtml(f.invoiceNo.slice(-4)) + '</span>' : '') + '</div>' : '\uD83D\uDCC4'));
      var gtype = f.type === 'jpeg' ? 'jpg' : escHtml(f.type);
      var gacts = '';
      var gVisPos = filtered.indexOf(f);
      var gCanUp = gVisPos > 0;
      var gCanDown = gVisPos >= 0 && gVisPos < filtered.length - 1;
      if (!f._loading) {
        gacts = '<button class="ib card-ib' + (!gCanUp ? ' disabled' : '') + '" onclick="moveFile(' + i + ',-1)" title="上移">' + uiIcon('arrow-up') + '</button>' +
          '<button class="ib card-ib' + (!gCanDown ? ' disabled' : '') + '" onclick="moveFile(' + i + ',1)" title="下移">' + uiIcon('arrow-down') + '</button>' +
          (hasOcr && canOcrFile(f) ? (f._ocrPending
            ? '<button class="ib card-ib ocr-btn" disabled title="识别中"><span class="ocr-spinner"></span></button>'
            : '<button class="ib card-ib ocr-btn" onclick="ocrFile(' + i + ')" title="OCR识别">' + uiIcon('scan-text') + '</button>') : '') +
          '<button class="ib card-ib" onclick="rotFile(' + i + ')" title="旋转90°">' + uiIcon('rotate-cw') + '</button>' +
          '<button class="ib card-ib danger" onclick="rmFile(' + i + ')" title="删除">' + uiIcon('trash') + '</button>';
      } else {
        gacts = '<button class="ib card-ib danger" onclick="rmFile(' + i + ')" title="删除">' + uiIcon('trash') + '</button>';
      }
      var gGroupSel = typeof renderFileGroupSelectorHtml === 'function' ? renderFileGroupSelectorHtml(f, i) : '';
      return '<div class="' + cls + ' file-card" data-idx="' + i + '"' + hideStyle + ' onclick="clickFileItem(' + i + ',event)" ondblclick="openInvModal(' + i + ')">' +
        '<div class="file-thumb">' + gthumb + '<div class="type-badge">' + gtype + '</div>' +
        check +
        '<div class="card-actions">' + gacts + '</div></div>' +
        '<div class="card-name" title="' + escHtml(f.name) + '">' + escHtml(f.name) + buildClarityBadge(f) + '</div>' +
        gseller +
        '<div class="card-meta">' + gpd + gab + gcb + gmpb + grb + gdupb + gsize + '</div>' + gGroupSel + '</div>';
    }
    if (f._placeholder) {
      var pMeta = '<div class="file-meta-left"><span class="blank-badge">空白</span></div>' +
        '<div class="file-meta-sep"></div>' +
        '<div class="file-meta-right">' +
        '<button class="ib sort-btn' + (i === 0 ? ' disabled' : '') + '" onclick="moveFile(' + i + ',-1)" title="上移">' + uiIcon('arrow-up') + '</button>' +
        '<button class="ib sort-btn' + (i === S.files.length - 1 ? ' disabled' : '') + '" onclick="moveFile(' + i + ',1)" title="下移">' + uiIcon('arrow-down') + '</button>' +
        '<button class="ib danger" onclick="rmFile(' + i + ')" title="删除空白占位">' + uiIcon('trash') + '</button></div>';
      return '<div class="file-item placeholder-item" data-idx="' + i + '"' + hideStyle + '>' +
        '<div class="file-check disabled"></div>' +
        '<div class="file-thumb"><div class="blank-thumb">\u25A6</div></div>' +
        '<div class="file-info"><div class="file-name">空白占位</div><div class="file-meta">' + pMeta + '</div></div></div>';
    }
    var cb = f.copies > 1 ? '<span class="copy-badge">' + f.copies + '份</span>' : '';
    var mpb = buildMultiPageBadge(f);
    var rb = f.rotation ? '<span class="rot-badge">' + f.rotation + '°</span>' : '';
    var dupb = f._dup ? '<span class="dup-badge" title="检测到重复发票：点击左上角「重复」筛选可一键勾选删除">⚠重复</span>' : '';
    var ab = buildAmtBadge(f);
    var sellerInner = sellerRowHtml(f, true);
    var sellerRow = sellerInner ? '<div class="file-seller"' + (f.sellerName ? ' title="' + escHtml(f.sellerName) + '"' : '') + '>' + sellerInner + '</div>' : '';
    // XSS FIX: escHtml(f.name) in both title and display text
    // XSS FIX: escHtml(f.previewUrl) in img src, escHtml(f.type) in type-badge
    var safePreviewUrl = escHtml(f.previewUrl || '');
    var typeBadgeText = f.type === 'jpeg' ? 'jpg' : escHtml(f.type);
    var thumbContent = f._loading ? '' : (f.previewUrl ? '<img src="' + safePreviewUrl + '">' : (f._xmlInvoice ? '<div class="xml-placeholder"><span class="xml-icon">XML</span>' + (f.invoiceNo ? '<span class="xml-no">' + escHtml(f.invoiceNo.slice(-4)) + '</span>' : '') + '</div>' : '\uD83D\uDCC4'));
    var ocrBtnHtml = hasOcr && canOcrFile(f)
      ? (f._ocrPending
        ? '<button class="ib ocr-btn" disabled title="识别中"><span class="ocr-spinner"></span></button>'
        : '<button class="ib ocr-btn" onclick="ocrFile(' + i + ')" title="OCR识别">' + uiIcon('scan-text') + '</button>')
      : '';
    var pd = f._printed ? '<span class="printed-dot" title="已打印">✓</span>' : '';
    // 元徽章按金额、份数、续页、旋转、重复和文件大小排列，空间不足时换行。
    var visPos = filtered.indexOf(f);
    var canUp = visPos > 0;
    var canDown = visPos >= 0 && visPos < filtered.length - 1;
    var metaActions = f._loading
      ? '<button class="ib danger" onclick="rmFile(' + i + ')">' + uiIcon('trash') + '</button>'
      : '<div class="file-meta-left">' + pd + ab + cb + mpb + rb + dupb + '<span class="file-size">' + fmtSize(f.size) + '</span></div>' +
        '<div class="file-meta-sep"></div>' +
        '<div class="file-meta-right">' +
        '<button class="ib sort-btn' + (!canUp ? ' disabled' : '') + '" onclick="moveFile(' + i + ',-1)" title="上移">' + uiIcon('arrow-up') + '</button>' +
        '<button class="ib sort-btn' + (!canDown ? ' disabled' : '') + '" onclick="moveFile(' + i + ',1)" title="下移">' + uiIcon('arrow-down') + '</button>' +
        ocrBtnHtml + '<button class="ib" onclick="rotFile(' + i + ')" title="旋转90°">' + uiIcon('rotate-cw') + '</button><button class="ib danger" onclick="rmFile(' + i + ')" title="删除">' + uiIcon('trash') + '</button></div>';
    var groupSelHtml = typeof renderFileGroupSelectorHtml === 'function' ? renderFileGroupSelectorHtml(f, i) : '';
    return '<div class="' + cls + '" data-idx="' + i + '"' + hideStyle + ' onclick="clickFileItem(' + i + ',event)" ondblclick="openInvModal(' + i + ')">' +
      check +
      '<div class="file-thumb">' + thumbContent + '<div class="type-badge">' + typeBadgeText + '</div></div>' +
      '<div class="file-info"><div class="file-name" title="' + escHtml(f.name) + '">' + escHtml(f.name) + buildClarityBadge(f) + '</div>' + sellerRow + '<div class="file-meta">' + metaActions + '</div>' + groupSelHtml + '</div>' +
    '</div>';
  }).join('');

  // Apply staggered animation delay for entering items
  var enteringItems = list.querySelectorAll('.file-item.entering');
  enteringItems.forEach(function(el, idx) {
    el.style.animationDelay = (idx * 30) + 'ms';
  });

  list.scrollTop = scrollTop;
  updateAmountSummary();
}
function toggleFileView() {
  S.fileView = S.fileView === 'grid' ? 'list' : 'grid';
  syncFileViewBtn();
  saveSettings();
  renderFileList();
}
function syncFileViewBtn() {
  var btn = document.getElementById('fileViewBtn');
  if (!btn) return;
  var grid = S.fileView === 'grid';
  btn.innerHTML = grid ? ICONS.list : ICONS.grid;
  btn.title = grid ? '切换列表视图' : '切换缩略图视图';
}
function setListMenuOpen(id, open) {
  var menu = document.getElementById(id);
  var trigger = menu.previousElementSibling;
  if (!open && menu.contains(document.activeElement)) trigger.focus();
  menu.classList.toggle('hidden', !open);
  trigger.setAttribute('aria-expanded', open);
}
function toggleListMenu(id) {
  setListMenuOpen(id, document.getElementById(id).classList.contains('hidden'));
}
function sortByDate(dir) {
  setListMenuOpen('sortMenu', false);
  if (!S.files.length) return;
  var keep = captureSlotSelection();
  S.files.sort(function(a, b) {
    var da = _parseDate(a.invoiceDate);
    var db = _parseDate(b.invoiceDate);
    if (!da && !db) return 0;
    if (!da) return 1;
    if (!db) return -1;
    if (da < db) return -dir;
    if (da > db) return dir;
    return 0;
  });
  _activeFileIdx = -1;
  if (keep) refreshAfterCopiesChange(keep); else { renderFileList(); updatePreview(); }
}
// 按发票类型分组排序（issue #40）：专票归一堆、普票归一堆，打印按列表顺序分批走。
// 跨页票整组归堆（取组内最小 rank），组内页序由排序稳定性保持、不拆散
function sortByType() {
  setListMenuOpen('sortMenu', false);
  if (!S.files.length) return;
  var keep = captureSlotSelection();
  var groupRank = {};
  S.files.forEach(function(f) {
    if (!f._invoiceGroupId) return;
    var r = _invoiceTypeRank(f);
    var g = groupRank[f._invoiceGroupId];
    groupRank[f._invoiceGroupId] = g === undefined ? r : Math.min(g, r);
  });
  function rank(f) {
    if (f._invoiceGroupId && groupRank[f._invoiceGroupId] !== undefined) return groupRank[f._invoiceGroupId];
    return _invoiceTypeRank(f);
  }
  S.files.sort(function(a, b) { return rank(a) - rank(b); });
  _activeFileIdx = -1;
  if (keep) refreshAfterCopiesChange(keep); else { renderFileList(); updatePreview(); }
}
// 类型分组次序：专票 → 普票 → 通行费 → 医疗 → 非税 → 车票 → 其他（未识别 / 占位）
function _invoiceTypeRank(f) {
  var t = resolveInvoiceType(f);
  if (t === '专票') return 0;
  if (t === '普票') return 1;
  if (t === '通行费发票') return 2;
  if (t === '医疗收费票据') return 3;
  if (t === '非税票据') return 4;
  if (f._isTicket) return 5;
  return 6;
}
function _parseDate(s) {
  if (!s || typeof s !== 'string') return null;
  var m = s.match(/(\d{4})[^\d]*(\d{1,2})[^\d]*(\d{1,2})/);
  if (!m) return null;
  var d = new Date(parseInt(m[1]), parseInt(m[2]) - 1, parseInt(m[3]));
  if (isNaN(d.getTime())) return null;
  return d;
}
function setAllCopies(e, n) {
  e.stopPropagation();
  setListMenuOpen('copyMenu', false);
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('修改份数')) return;
  var scope = (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) ? getFilteredFiles() : S.files;
  var sel = scope.filter(function(f) { return f.checked; });
  if (!sel.length) { toast('请先选择发票'); return; }
  var selection = captureSlotSelection();
  sel.forEach(function(f) { f.copies = n; });
  refreshAfterCopiesChange(selection);
}
function togCheck(i) {
  if (S.files[i]._placeholder) return;
  var selector = '#fileList [data-idx="' + i + '"] .file-check';
  var restoreFocus = document.activeElement.matches(selector + ':focus-visible');
  var keep = captureSlotSelection();
  S.files[i].checked = !S.files[i].checked;
  reflowAfterListChange(keep);
  if (restoreFocus) document.querySelector(selector)?.focus({ preventScroll: true });
}

// =====================================================
// 文件列表右键菜单 — 作用于被右键的单项，无需先勾选
// =====================================================
var _ctxIdx = -1;

function closeCtxMenu() {
  var m = document.getElementById('ctxMenu');
  if (m) m.classList.add('hidden');
}

function openFileContextMenu(e, idx) {
  _ctxIdx = idx;
  // 同步选中态：列表高亮 + 预览翻页定位到该项（不改变勾选状态）
  clickFileItem(idx, null);
  var menu = document.getElementById('ctxMenu');
  var ocrItem = document.getElementById('ctxOcrItem');
  if (ocrItem) ocrItem.style.display = (hasOcr && canOcrFile(S.files[idx])) ? '' : 'none';
  // 单票调整组仅当该文件参与排版时可用（clickFileItem 已把 selectedSlot 定位到其首个槽位）
  _showSlotAdjGroup(S.selectedSlot >= 0 && !!getSelectedFileObj());
  // 先显示再测尺寸，右/下溢出时向内翻转
  menu.classList.remove('hidden');
  var rect = menu.getBoundingClientRect();
  var x = Math.min(e.clientX, window.innerWidth - rect.width - 4);
  var y = Math.min(e.clientY, window.innerHeight - rect.height - 4);
  menu.style.left = Math.max(0, x) + 'px';
  menu.style.top = Math.max(0, y) + 'px';
}

// 预览区槽位右键：右键即选中该槽位（与列表右键同步选中态的体验一致）
function openSlotContextMenu(e) {
  var slotEl = e.target.closest('.invoice-slot');
  var idx = parseInt(slotEl.dataset.slotIdx);
  if (isNaN(idx)) return false;
  var files = getActiveFiles();
  var settings = getSettings();
  var perPage = getPerPage(settings);
  var f = files[S.currentPage * perPage + idx];
  if (!f || f._placeholder) return false;
  selectSlot(idx);
  _ctxIdx = S.files.indexOf(f); // 统一菜单：份数/旋转/OCR/删除/复制同样按此文件操作
  _showSlotAdjGroup(true);
  var menu = document.getElementById('ctxMenu');
  var ocrItem = document.getElementById('ctxOcrItem');
  if (ocrItem) ocrItem.style.display = (hasOcr && canOcrFile(f)) ? '' : 'none';
  menu.classList.remove('hidden');
  var rect = menu.getBoundingClientRect();
  var x = Math.min(e.clientX, window.innerWidth - rect.width - 4);
  var y = Math.min(e.clientY, window.innerHeight - rect.height - 4);
  menu.style.left = Math.max(0, x) + 'px';
  menu.style.top = Math.max(0, y) + 'px';
  return true;
}

function _showSlotAdjGroup(show) {
  var g = document.getElementById('ctxSlotAdjGroup');
  if (g) g.style.display = show ? '' : 'none';
}

function ctxSetCopies(n) {
  if (_ctxIdx < 0) return;
  var selection = captureSlotSelection();
  S.files[_ctxIdx].copies = n;
  refreshAfterCopiesChange(selection);
  closeCtxMenu();
}
function ctxRotate() { if (_ctxIdx >= 0) rotFile(_ctxIdx); closeCtxMenu(); }
function ctxOcr() { if (_ctxIdx >= 0) ocrFile(_ctxIdx); closeCtxMenu(); }
function ctxDelete() { if (_ctxIdx >= 0) rmFile(_ctxIdx); closeCtxMenu(); }

// 预览区槽位右键动作（单票调整，issue #33；菜单与列表右键统一，目标文件由 selectSlot/_ctxIdx 指向）
function ctxSlotReset() { closeCtxMenu(); resetSlotAdj(); }
function ctxSlotCenter() { closeCtxMenu(); setSlotAlignment('center', 'center'); }
function ctxSlotApplyAll() { closeCtxMenu(); applySlotAdjToAll(); }
function ctxSlotResetAll() { closeCtxMenu(); resetAllSlotAdj(); }

// 复制识别到的发票信息（非空字段逐行拼接）
function ctxCopyInfo() {
  if (_ctxIdx < 0) return;
  var f = S.files[_ctxIdx];
  closeCtxMenu();
  if (!f) return;
  var lines = [];
  function add(label, val) {
    if (val !== undefined && val !== null && String(val).trim() !== '') lines.push(label + '：' + String(val).trim());
  }
  add('发票类型', normalizeInvoiceType(f.invoiceType));
  add('发票号码', f.invoiceNo);
  add('开票日期', f.invoiceDate);
  add('购买方', f.buyerName);
  add('销售方', f.sellerName);
  add('项目名称', f.itemName);
  add('发票备注', f.invoiceRemark);
  add('金额（含税）', f.amountTax > 0 ? '¥' + f.amountTax.toFixed(2) : '');
  add('金额（不含税）', f.amountNoTax > 0 ? '¥' + f.amountNoTax.toFixed(2) : '');
  add('税额', f.taxAmount > 0 ? '¥' + f.taxAmount.toFixed(2) : '');
  if (!lines.length) { toast('该发票暂无识别信息，请先 OCR 或双击填写'); return; }
  var text = lines.join('\n');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function() { toast('已复制发票信息', 2000); }).catch(function() { fallbackCopy(text, null); });
  } else {
    fallbackCopy(text, null);
  }
}

// 导出脱敏的结构和识别信息，供维护人员在本机核对。
function ctxExportDiagnostics() {
  if (_ctxIdx < 0) return;
  var f = S.files[_ctxIdx];
  closeCtxMenu();
  return exportFileDiagnostics(f);
}

async function exportFileDiagnostics(f) {
  if (!f || f._placeholder || f._loading) { toast('请先在队列中选中一张票据'); return; }
  if (!isTauri || !invoke) { toast('诊断导出仅桌面版支持'); return; }
  // PDF 页对象只有 _pdfPath（多页共享），图片/OFD 才有 _filePath
  var srcPath = f._filePath || f._pdfPath;
  if (!srcPath) { toast('该文件缺少本地路径，无法导出'); return; }
  try {
    toast('正在生成诊断报告...');
    var report = await invoke('export_diagnostics', {
      files: [{ path: srcPath, summary: buildDiagSummary(f) }],
      exportedAt: new Date().toLocaleString('zh-CN')
    });
    var defaultDir = '';
    try { defaultDir = await invoke('get_downloads_dir'); } catch(e) {}
    var ts = new Date();
    var tsStr = ts.getFullYear() + String(ts.getMonth()+1).padStart(2,'0') + String(ts.getDate()).padStart(2,'0') + '_' + String(ts.getHours()).padStart(2,'0') + String(ts.getMinutes()).padStart(2,'0');
    var defaultName = '诊断报告_' + tsStr + '.txt';
    var savePath = await invoke('plugin:dialog|save', {
      options: {
        title: '保存诊断报告',
        defaultPath: defaultDir ? (defaultDir + (defaultDir.endsWith('\\')||defaultDir.endsWith('/')?'':'\\') + defaultName) : defaultName,
        filters: [{ name: '文本文件', extensions: ['txt'] }]
      }
    });
    if (!savePath) return;
    await invoke('write_text_file', { path: savePath, content: report });
    var dirPath = savePath.substring(0, Math.max(savePath.lastIndexOf('\\'), savePath.lastIndexOf('/')));
    try { await invoke('open_file', { path: dirPath }); } catch(e) {}
    toast('已保存诊断报告: ' + savePath);
  } catch(e) {
    toast('导出失败: ' + e);
  }
}

// 诊断摘要：仅固定词汇（布尔/枚举/计数，不含用户内容），报告中原样携带
function buildDiagSummary(f) {
  var parts = [];
  parts.push('类型=' + (f._xmlInvoice ? 'XML数电票' : (resolveInvoiceType(f) || '未识别')));
  parts.push('票号=' + (f.invoiceNo ? '有' : '无'));
  parts.push('日期=' + (f.invoiceDate ? '有' : '无'));
  parts.push('销方=' + (f.sellerName ? '有' : '无'));
  parts.push('购方=' + (f.buyerName ? '有' : '无'));
  parts.push('金额=' + (f.amountTax > 0 ? '有' : '无'));
  parts.push('备注=' + (f.invoiceRemark ? '有(' + f.invoiceRemark.length + '字)' : '无'));
  parts.push('项目=' + (f.itemName ? '有' : '无'));
  parts.push('PDF文字层=' + (f._pdfTextExtracted ? '有' : '无'));
  parts.push('份数=' + (f.copies || 1));
  parts.push('旋转=' + (f.rotation || 0));
  return parts.join(' ');
}

// 右键分发：列表项/预览槽位弹自定义菜单（内容不同）；输入框保留原生菜单（复制/粘贴）；其余区域屏蔽 webview 默认菜单
document.addEventListener('contextmenu', function(e) {
  var item = e.target.closest('.file-item, .file-card');
  if (item) {
    var idx = parseInt(item.dataset.idx);
    var f = S.files[idx];
    if (f && !f._loading && !f._placeholder) {
      e.preventDefault();
      openFileContextMenu(e, idx);
      return;
    }
  }
  if (e.target.closest('.invoice-slot')) {
    e.preventDefault();
    if (openSlotContextMenu(e)) return;
  }
  var tag = e.target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || e.target.isContentEditable) return;
  e.preventDefault();
  closeCtxMenu();
});
var _fileListEl = document.getElementById('fileList');
if (_fileListEl) _fileListEl.addEventListener('scroll', closeCtxMenu);

// 当前筛选条件下可勾选的文件（全选/取消全选只作用于可见项，issue #27）
function getSelectableInView() {
  return getFilteredFiles().filter(function(f) { return !f._placeholder; });
}
function selectAll() { var keep = captureSlotSelection(); getSelectableInView().forEach(function(f) { f.checked = true; }); reflowAfterListChange(keep); }
function deselectAll() { var keep = captureSlotSelection(); getSelectableInView().forEach(function(f) { f.checked = false; }); reflowAfterListChange(keep); }
function toggleSelectAll() {
  var selectable = getSelectableInView();
  var all = selectable.length > 0 && selectable.every(function(f) { return f.checked; });
  if (all) deselectAll(); else selectAll();
}
function syncSelectAllBtn() {
  var btn = document.getElementById('selectAllBtn');
  if (!btn) return;
  var selectable = getSelectableInView();
  var all = selectable.length > 0 && selectable.every(function(f) { return f.checked; });
  btn.innerHTML = all ? ICONS.checkSquare : ICONS.square;
  btn.title = all ? '取消全选（仅当前筛选可见项）' : '全选（仅当前筛选可见项）';
}
function syncDeleteBtn() {
  var btn = document.getElementById('deleteBtn');
  if (!btn) return;
  var scope = (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) ? getFilteredFiles() : S.files;
  var n = scope.filter(function(f) { return f.checked; }).length;
  btn.disabled = n === 0;
  btn.title = n > 0 ? '删除选中 ' + n + ' 张' : '未勾选发票';
}
function deleteSelected() {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('删除票据')) return;
  var inAutoGroup = typeof isAutoGroupsActive === 'function' && isAutoGroupsActive();
  var toDelete = new Set((inAutoGroup ? getFilteredFiles() : S.files).filter(function(f) { return f.checked; }));
  if (!toDelete.size) return;
  var active = _activeFileIdx >= 0 ? S.files[_activeFileIdx] : null;
  S.files = S.files.filter(function(f) { return !toDelete.has(f); });
  _activeFileIdx = active ? S.files.indexOf(active) : -1;
  // 预览里能选中的票必然是勾选状态（getActiveFiles 只收 checked / 占位），批量删除一定连带删掉它
  reflowAfterListChange(null);
}
// 列表增删 / 勾选 / 重排后统一收尾：槽位序号会整体挪动，选中必须按「文件对象」重定位，
// 沿用旧索引会指到别的票，接下来点删除 / 改份数就作用在错的发票上（选中票已不在排版里则清空）
function reflowAfterListChange(keep) {
  if (keep) refreshAfterCopiesChange(keep);
  else { setSelectedSlot(-1); renderFileList(); updatePreview(); }
  // 删空时 updatePreview 会在无票分支提前返回，这里兜住工具条与单票调整面板
  updateAdjPanel();
  updatePrintBtn(); updateSummaryBtn();
}
function rmFile(i) {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('删除票据')) return;
  var removed = S.files[i];
  var sel = getSelectedFileObj();
  var keep = (sel && sel !== removed) ? captureSlotSelection() : null;
  S.files.splice(i, 1);
  if (_activeFileIdx === i) _activeFileIdx = -1; else if (_activeFileIdx > i) _activeFileIdx--;
  reflowAfterListChange(keep);
}

// 医疗票明细页处理（幂等）：把「医疗收费明细」长页从列表移除（只留汇总首页），
// 在共享 _batchId 的主票上挂附件计数徽章，toast 明示排除行为。
// PDF 文字层 / OCR 完成后都会触发；_medDetailHandled 防空转。
function finalizeMedicalDetailPages(results) {
  var mainName = '', detailCount = 0;
  results.forEach(function(r) {
    if (!r._isMedicalDetail || r._medDetailHandled) return;
    var i = S.files.indexOf(r);
    if (i < 0) return;
    r._medDetailHandled = true;
    detailCount++;
    var main = null;
    // 同批次 PDF 中的主票 = 首个非明细页（聚合提交 d18065a 之后主票序号稳定由 _pdfPageIdx 决定）
    if (r._batchId) {
      var same = S.files.filter(function(o) { return o !== r && o._batchId === r._batchId && !o._isMedicalDetail; });
      same.sort(function(a, b) { return (a._pdfPageIdx || 0) - (b._pdfPageIdx || 0); });
      main = same[0] || null;
    }
    if (main) {
      main._medDetailCount = (main._medDetailCount || 0) + 1;
      mainName = main.name;
    }
    rmFile(i);
  });
  if (detailCount > 0) {
    // 移除后重排逻辑票组/去重标记，清掉明细页残留的跨页聚合元数据（issue #40 共存）
    updateDuplicateMarks();
    toast((mainName ? '“' + mainName + '”的' : '') + detailCount + ' 页收费明细已自动排除，仅保留汇总页', 4000);
  }
}
function rotFile(i) {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('旋转票据')) return;
  S.files[i].rotation = (S.files[i].rotation + 90) % 360;
  renderFileList();
  updatePreview();
}
function rotateSelected() {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('旋转票据')) return;
  var targets = getSelectedSlotFileObjs();
  if (!targets.length) { toast('请先选中版面中的发票'); return; }
  targets.forEach(function(f) { f.rotation = (f.rotation + 90) % 360; });
  renderFileList();
  updatePreview();
  syncSlotToolbar();
}
// OCR 仅对图像与 PDF 有意义；XML/OFD 为结构化数据，字段直接解析，无需 OCR（用户要求禁用入口）
function canOcrFile(f) {
  return !!f && !f._loading && !f._placeholder && (f.type === 'pdf' || ENHANCE_IMAGE_TYPES.indexOf(f.type) >= 0);
}
function ocrFile(i) {
  var f = S.files[i];
  if (f._loading || f._ocrPending) return;
  if (!canOcrFile(f)) { toast('XML/OFD 为结构化格式，字段自动解析，无需 OCR'); return; }
  if (!hasOcr) { toast('此版本不支持 OCR 识别'); return; }
  if (!isTauri || !invoke) { toast('OCR 识别需要桌面版'); return; }
  // Mark as single-file OCR from button click so per-file result toast shows correctly
  _ocrBatchTotal = 1;
  _ocrFromButton = true;
  _ocrToastActive = true;
  applyOcrAsync(f, f.previewUrl);
}
function ocrAll() {
  if (!hasOcr) { toast('此版本不支持 OCR 识别'); return; }
  if (!isTauri || !invoke) { toast('OCR 识别需要桌面版'); return; }
  var running = _ocrQueue.length + _ocrRunning;
  if (running > 0) { toast('正在识别中，请稍候'); return; }
  var scope = (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) ? getFilteredFiles() : S.files;
  var targets = scope.filter(function(f) {
    return canOcrFile(f) && !f._ocrPending && !(f.amountTax > 0 || f.amountNoTax > 0);
  });
  if (targets.length === 0) { toast('没有需要识别的发票'); return; }
  _ocrBatchTotal = targets.length;
  updateOcrAllBtn();
  toastLoading('识别中，共 ' + targets.length + ' 张...');
  targets.forEach(function(f) { applyOcrAsync(f, f.previewUrl); });
}
// Click file item → navigate preview to the page containing this invoice
function clickFileItem(idx, event) {
  // Ignore clicks on checkbox, sort buttons, action buttons, and group selector
  if (event && (event.target.closest('.file-check') || event.target.closest('.sort-btn') || event.target.closest('button') || event.target.closest('select') || event.target.closest('.file-group-row'))) return;
  var f = S.files[idx];
  if (!f || f._loading || f._placeholder) return;

  _activeFileIdx = idx;
  if (typeof isActiveGroupPending === 'function' && isActiveGroupPending()) {
    activeGroupInvoice = f;
    setSelectedSlot(-1);
    updatePreview();
    updateActiveFileHighlight();
    return;
  }

  if (isGroupOverview()) {
    var pi = currentOverview.findIndex(function(sheet) { return sheet.files.includes(f); });
    if (pi >= 0) gotoPage(pi);
    updateActiveFileHighlight();
    return;
  }

  // Find which page this file is on
  var activeFiles = getActiveFiles();
  var perPage = getPerPage(getSettings());
  var activeIdx = -1;
  for (var i = 0; i < activeFiles.length; i++) {
    if (activeFiles[i].id === f.id) { activeIdx = i; break; }
  }
  if (activeIdx >= 0) {
    S.currentPage = Math.floor(activeIdx / perPage);
    setSelectedSlot(activeIdx % perPage);
    updatePreview();
  } else {
    // 不参与排版的文件（如 XML 数电票）：清除预览槽位选中态并刷新面板
    setSelectedSlot(-1);
    applySlotSelectionHighlight();
    updateAdjPanel();
    updatePrintBtn();
  }

  updateActiveFileHighlight();
  renderFileList();
}

// Update sidebar highlight to match _activeFileIdx
function updateActiveFileHighlight() {
  var list = document.getElementById('fileList');
  if (!list) return;
  var items = list.querySelectorAll('.file-item');
  items.forEach(function(el, i) {
    el.classList.toggle('active-item', i === _activeFileIdx);
  });
}

// Sync _activeFileIdx with current preview page (called from updatePreview)
function syncActiveFileFromPage() {
  if (isGroupOverview()) {
    var sheet = currentOverview[S.currentPage];
    if (sheet && !sheet.files.includes(S.files[_activeFileIdx])) {
      _activeFileIdx = S.files.indexOf(sheet.files[0]);
      updateActiveFileHighlight();
    }
    return;
  }
  var activeFiles = getActiveFiles();
  var perPage = getPerPage(getSettings());
  var pageStart = S.currentPage * perPage;
  if (pageStart < activeFiles.length) {
    // 若当前 _activeFileIdx 已在当前页范围内,保持不变(用户点击列表项时不应被覆盖)
    if (_activeFileIdx >= 0) {
      var curFile = S.files[_activeFileIdx];
      var curActiveIdx = activeFiles.indexOf(curFile);
      if (curActiveIdx >= pageStart && curActiveIdx < pageStart + perPage) {
        return;
      }
    }
    var firstFileOnPage = activeFiles[pageStart];
    var newIdx = S.files.indexOf(firstFileOnPage);
    if (newIdx !== _activeFileIdx) {
      _activeFileIdx = newIdx;
      updateActiveFileHighlight();
    }
  }
}
// =====================================================
// File list sorting — move up / move down + drag reorder (#26)
// =====================================================
function moveFile(i, dir) {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('调整顺序')) return;
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) {
    var targetIdx = getGroupMoveTargetIndex(i, dir);
    if (targetIdx >= 0) swapFiles(i, targetIdx);
    return;
  }
  swapFiles(i, i + dir);
}

function swapFiles(ia, ib) {
  if (ia === ib || ia < 0 || ib < 0 || ia >= S.files.length || ib >= S.files.length) return;
  // 列表重排同样会让预览槽位换票：选中按对象重定位，别让工具条留在原槽位指向另一张
  var keep = captureSlotSelection();
  var tmp = S.files[ia];
  S.files[ia] = S.files[ib];
  S.files[ib] = tmp;
  // Update active file index to follow the moved item
  if (_activeFileIdx === ia) { _activeFileIdx = ib; }
  else if (_activeFileIdx === ib) { _activeFileIdx = ia; }
  if (keep) refreshAfterCopiesChange(keep); else { renderFileList(); updatePreview(); }
  scrollToListItem(ib);
}

// Insert file at neighbor position (before/after target instead of swapping)
function moveFileTo(fromIdx, toIdx, zone) {
  if (fromIdx === toIdx || fromIdx < 0 || toIdx < 0 || fromIdx >= S.files.length || toIdx >= S.files.length) return;
  var a = S.files[fromIdx];
  var b = S.files[toIdx];
  if (!a || !b || a === b) return;
  var keep = captureSlotSelection();
  S.files.splice(fromIdx, 1);
  var insertAt = zone === 'after' ? S.files.indexOf(b) + 1 : S.files.indexOf(b);
  S.files.splice(insertAt, 0, a);
  if (insertAt === fromIdx) return; // 落点即原位，顺序未变
  _activeFileIdx = S.files.indexOf(a);
  if (keep) refreshAfterCopiesChange(keep); else { renderFileList(); updatePreview(); }
  scrollToListItem(insertAt);
}

function scrollToListItem(idx) {
  var list = document.getElementById('fileList');
  if (!list) return;
  var items = list.querySelectorAll('.file-item');
  if (items[idx]) items[idx].scrollIntoView({ block: 'nearest' });
}

// 列表拖拽排序仅在无筛选时启用：筛选态显示序 ≠ 底层序，拖拽会乱序
function canListDrag() {
  return S.fileFilter === 'all' && S.printedFilter === 'all' && S.typeFilter === 'all' && S.formatFilter === 'all';
}

function initListDrag() {
  if (_listDragBound) return;
  var list = document.getElementById('fileList');
  if (!list) return;
  _listDragBound = true;
  list.addEventListener('mousedown', onListMouseDown);
  // 拖拽松手后浏览器派发的合成 click 会误触选中/弹窗，capture 阶段吞掉一次
  document.addEventListener('click', function(e) {
    if (!_listDragSuppressClick) return;
    _listDragSuppressClick = false;
    e.stopPropagation();
    e.preventDefault();
  }, true);
}

function onListMouseDown(e) {
  if (e.button !== 0 || !canListDrag()) return;
  var itemEl = e.target.closest ? e.target.closest('#fileList .file-item') : null;
  if (!itemEl) return;
  // 勾选框/操作按钮区域保持原有点击行为，不启动拖拽
  if (e.target.closest('.file-check, button, select, .file-group-row')) return;
  var idx = parseInt(itemEl.dataset.idx);
  if (isNaN(idx)) return;
  var f = S.files[idx];
  if (!f || f._loading) return;
  _listDrag = {
    itemEl: itemEl,
    idx: idx,
    startX: e.clientX,
    startY: e.clientY,
    moved: false,
    dropEl: null,
    dropIdx: -1,
    dropZone: ''
  };
  e.preventDefault();
  document.addEventListener('mousemove', onListMouseMove);
  document.addEventListener('mouseup', onListMouseUp);
}

function onListMouseMove(e) {
  if (!_listDrag) return;
  if (!_listDrag.moved) {
    var dx = e.clientX - _listDrag.startX;
    var dy = e.clientY - _listDrag.startY;
    if (Math.abs(dx) < 4 && Math.abs(dy) < 4) return;
    _listDrag.moved = true;
    _listDrag.itemEl.classList.add('dragging');
    showListDragHint();
  }
  e.preventDefault();
  updateListDropTarget(e);
}

function onListMouseUp(e) {
  if (!_listDrag) return;
  var d = _listDrag;
  _listDrag = null;
  document.removeEventListener('mousemove', onListMouseMove);
  document.removeEventListener('mouseup', onListMouseUp);
  d.itemEl.classList.remove('dragging');
  clearListDropTarget(d.dropEl);
  if (!d.moved) return;
  _listDragSuppressClick = true;
  setTimeout(function() { _listDragSuppressClick = false; }, 0);
  if (d.dropIdx >= 0 && d.dropIdx !== d.idx) {
    if (d.dropZone === 'before' || d.dropZone === 'after') {
      moveFileTo(d.idx, d.dropIdx, d.dropZone);
    } else {
      swapFiles(d.idx, d.dropIdx);
    }
  }
}

// 落点分区：目标项上下各 25% 为顺位插入（指示线），中间 50% 为对调（虚线框）
// 光标落在列表项之间空白时，吸附到距离最近的列表项（gap 盲区兜底，80px 内有效）
function findNearestListItem(x, y) {
  var best = null, bestD = Infinity;
  var items = document.querySelectorAll('#fileList .file-item');
  for (var i = 0; i < items.length; i++) {
    var r = items[i].getBoundingClientRect();
    var dx = Math.max(r.left - x, 0, x - r.right);
    var dy = Math.max(r.top - y, 0, y - r.bottom);
    var d = dx * dx + dy * dy;
    if (d < bestD) { bestD = d; best = items[i]; }
  }
  if (!best || bestD > 6400) return null;
  if (best.dataset.idx === undefined || parseInt(best.dataset.idx) === _listDrag.idx) return null;
  return best;
}

function updateListDropTarget(e) {
  var el = document.elementFromPoint(e.clientX, e.clientY);
  el = el && el.closest ? el.closest('.file-item') : null;
  if (el && !el.closest('#fileList')) el = null;
  var idx = el ? parseInt(el.dataset.idx) : -1;
  if (isNaN(idx)) idx = -1;
  if (idx < 0 || idx === _listDrag.idx) {
    var near = findNearestListItem(e.clientX, e.clientY);
    if (near) { el = near; idx = parseInt(el.dataset.idx); }
  }
  if (idx < 0) { el = null; idx = -1; }
  var zone = '';
  if (el) {
    var r = el.getBoundingClientRect();
    var ratio = (e.clientY - r.top) / (r.height || 1);
    // 相邻项不区分边缘/中间：顺位插入的结果和对调完全一样，近侧插入还是空操作（issue #70）
    zone = Math.abs(idx - _listDrag.idx) === 1 ? 'swap'
      : ratio < 0.25 ? 'before' : ratio > 0.75 ? 'after' : 'swap';
  }
  if (el === _listDrag.dropEl && zone === _listDrag.dropZone) return;
  clearListDropTarget(_listDrag.dropEl);
  _listDrag.dropEl = el;
  _listDrag.dropIdx = idx;
  _listDrag.dropZone = zone;
  if (!el) return;
  if (zone === 'swap') {
    el.classList.add('drop-target');
  } else {
    el.classList.add('drop-insert');
    el.classList.add(zone === 'before' ? 'drop-at-start' : 'drop-at-end');
  }
}

function clearListDropTarget(el) {
  if (!el) return;
  el.classList.remove('drop-target', 'drop-insert', 'drop-at-start', 'drop-at-end');
}

// 首次拖拽列表时提示两种手势的区别
function showListDragHint() {
  if (_listDragHintShown) return;
  _listDragHintShown = true;
  try {
    if (localStorage.getItem('ticketchan-list-drag-hint')) return;
    localStorage.setItem('ticketchan-list-drag-hint', '1');
  } catch (err) { return; }
  toast('拖到边缘松开 = 顺位插入，拖到中间松开 = 两张对调', 4000);
}

// Amount statistics
function updateAmountSummary() {
  rebuildPdfInvoiceGroups();
  var textEl = document.getElementById('amountSummaryText');
  // 跨页发票只计合计页金额（issue #40），非合计页不参与统计与已识别计数
  var checked = S.files.filter(function(f) { return f.checked && !isMultiPageDetail(f); });
  var taxTotal = checked.reduce(function(s, f) { return s + (f.amountTax || 0); }, 0);
  var noTaxTotal = checked.reduce(function(s, f) { return s + (f.amountNoTax || 0); }, 0);
  var taxAmtTotal = checked.reduce(function(s, f) { return s + (f.taxAmount || 0); }, 0);
  var withAmt = checked.filter(function(f) { return (f.amountTax || f.amountNoTax) > 0; }).length;
  var warnAmt = checked.filter(function(f) { return f._amtValidationFail; }).length;

  if (checked.length === 0) {
    textEl.textContent = '';
    return;
  }

  var countHtml = '<span class="amt-count">' + withAmt + '/' + checked.length + ' 张已识别</span>';
  if (warnAmt > 0) {
    countHtml += '<span class="amt-warn-count" title="' + warnAmt + ' 张发票金额校验失败（含税≠不含税+税额）">' + warnAmt + ' 张校验异常</span>';
  }
  var mode = S.amtMode || 'tax';
  var titleText = mode === 'notax' ? '不含税合计' : (mode === 'detail' ? '含税合计' : '价税合计');
  var mainVal = mode === 'notax' ? noTaxTotal : taxTotal;
  var subDetailHtml = '';
  if (mode === 'detail') {
    subDetailHtml = '<span class="amt-subdetail">不含税 \u00A5' + noTaxTotal.toFixed(2) +
      (taxAmtTotal > 0 ? ' · 税额 \u00A5' + taxAmtTotal.toFixed(2) : '') + '</span>';
  }
  var sellerNames = [];
  checked.forEach(function(f) {
    if (f.sellerName) { var n = f.sellerName.trim(); if (sellerNames.indexOf(n) < 0) sellerNames.push(n); }
  });
  var sellerHtml = sellerNames.length > 0
    ? '<span class="amt-sellers">' + sellerNames.length + ' 个销售方</span>'
    : '';
  var leftHtml = '<div class="amt-left">' +
    '<div class="amt-meta">' + countHtml + sellerHtml + '</div>' +
    '<div class="amt-title">' + titleText + (subDetailHtml ? ' ' + subDetailHtml : '') + '</div>' +
  '</div>';
  var rightHtml = '<div class="amt-total"><span class="amt-currency">\u00A5</span><span class="amt-amount">' + mainVal.toFixed(2) + '</span></div>';
  textEl.innerHTML = leftHtml + rightHtml;
}

// Invoice modal
function openInvModal(i) {
  if (S.files[i]._loading) return; // Don't open modal for loading placeholders
  S.editIdx = i; var f = S.files[i];
  var ocrText = f._ocrText || '';
  var ocrHtml = ocrText ? '<div style="margin-top:12px;border-top:1px solid var(--border);padding-top:10px"><div style="display:flex;align-items:center;gap:6px;cursor:pointer;margin-bottom:6px" onclick="this.nextElementSibling.classList.toggle(\'hidden\');this.querySelector(\'.arrow\').textContent=this.nextElementSibling.classList.contains(\'hidden\')?\'▶\':\'▼\'"><span class="arrow" style="font-size:10px;color:var(--text-muted)">▶</span><span style="font-size:12px;font-weight:600;color:var(--accent)">' + uiIcon('scan-text') + ' OCR识别全文</span><span style="font-size:10px;color:var(--text-muted)">(点击展开)</span></div><div class="hidden" style="position:relative"><pre style="margin:0;padding:8px 10px;background:var(--surface2);border-radius:6px;max-height:260px;overflow:auto;white-space:pre-wrap;word-break:break-all;font-size:11px;line-height:1.5;font-family:Consolas,monospace;border:1px solid var(--border)">' + escHtml(ocrText) + '</pre><button class="btn btn-sm" style="position:absolute;top:6px;right:6px;padding:3px 8px;font-size:11px;opacity:0.7" onclick="event.stopPropagation();copyOcrText(this)" title="复制OCR文本">' + uiIcon('copy') + ' 复制</button></div></div>' : '<div style="margin-top:12px;border-top:1px solid var(--border);padding-top:10px;font-size:11px;color:var(--text-muted)">⏳ OCR 全文尚未识别</div>';
  var _fw = 'width:140px;flex:none;text-align:right;font-size:12px';
  var _fwm = _fw + ';font-family:monospace';
  var mRF = function(label, html) { return '<div class="modal-row"><label class="modal-lbl">' + label + '</label><div class="modal-ctrl end">' + html + '</div></div>'; };
  var mRA = function(label, html) { return '<div class="modal-row"><label class="modal-lbl">' + label + '</label><div class="modal-ctrl">' + html + '</div></div>'; };
  // 顶部信息条：文件名 + 统一票种 chip + 状态标记 + 格式/大小（类型明细悬停 chip 可见，不再单设一行）
  var headMarks = (f._printed ? '<span style="font-size:11px;color:var(--success);flex-shrink:0">✓ 已打印</span>' : '') +
                  (f._dup ? '<span style="font-size:11px;color:var(--danger);flex-shrink:0">⚠ 重复</span>' : '');
  var headMeta = escHtml(fileFormatLabel(f).toUpperCase()) + ' · ' + fmtSize(f.size);
  document.getElementById('invModalBody').innerHTML =
    '<div style="font-size:13px;padding:8px 10px;background:var(--surface2);border-radius:6px;margin-bottom:10px;display:flex;align-items:center;gap:6px">' +
      '<span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' + escHtml(f.name) + '">\uD83D\uDCC4 ' + escHtml(f.name) + '</span>' +
      typeChipHtml(f) + headMarks +
      '<span style="font-size:11px;color:var(--text-muted);flex-shrink:0">' + headMeta + '</span>' +
    '</div>' +
    mRF('排版份数', '<button class="btn btn-sm btn-icon" onclick="changeModalCopies(-1)">' + uiIcon('minus') + '</button><input type="number" id="mCopies" value="' + f.copies + '" min="1" max="99" style="width:52px;text-align:center;flex:none"><button class="btn btn-sm btn-icon" onclick="changeModalCopies(1)">' + uiIcon('plus') + '</button>') +
    '<div style="font-size:10px;color:var(--text-muted);margin:-6px 0 8px 76px">同一发票在布局中占几个位置</div>' +
    mRF('含税价', '<span style="font-size:14px;font-weight:600;color:var(--success);flex-shrink:0">\u00A5</span><input type="number" id="mAmountTax" value="' + (f.amountTax || '') + '" min="0" step="0.01" placeholder="0.00" style="' + _fw + '">') +
    mRF('不含税', '<span style="font-size:14px;font-weight:600;color:var(--text-muted);flex-shrink:0">\u00A5</span><input type="number" id="mAmountNoTax" value="' + (f.amountNoTax || '') + '" min="0" step="0.01" placeholder="0.00" style="' + _fw + '">') +
    mRF('税额', '<span style="font-size:14px;font-weight:600;color:var(--warning,orange);flex-shrink:0">\u00A5</span><input type="number" id="mTaxAmount" value="' + (f.taxAmount || '') + '" min="0" step="0.01" placeholder="0.00" style="' + _fw + '">') +
    mRA('发票号码', '<input type="text" id="mInvoiceNo" value="' + escHtml(f.invoiceNo || '') + '" placeholder="自动识别" class="mono-input">') +
    mRA('开票日期', '<input type="text" id="mInvoiceDate" value="' + escHtml(f.invoiceDate || '') + '" placeholder="自动识别">') +
    mRA('购买方', '<input type="text" id="mBuyer" value="' + escHtml(f.buyerName || '') + '" placeholder="自动识别">') +
    mRA('购方代码', '<input type="text" id="mBuyerCreditCode" value="' + escHtml(f.buyerCreditCode || '') + '" placeholder="自动识别" class="mono-input">') +
    mRA('销售方', '<input type="text" id="mSeller" value="' + escHtml(f.sellerName || '') + '" placeholder="自动识别">') +
    mRA('信用代码', '<input type="text" id="mCreditCode" value="' + escHtml(f.sellerCreditCode || '') + '" placeholder="自动识别" class="mono-input">') +
    mRA('项目名称', '<input type="text" id="mItemName" value="' + escHtml(f.itemName || '') + '" placeholder="自动识别（发票明细首行）">') +
    mRA('发票备注', '<input type="text" id="mInvoiceRemark" value="' + escHtml(f.invoiceRemark || '') + '" placeholder="自动识别（票面备注栏）">') +
    mRA('备注', '<input type="text" id="mNote" value="' + escHtml(f.note || '') + '" placeholder="手动备注（汇总表同步）">') +
    mRF('旋转', '<select id="mRot" style="width:140px;flex:none"><option value="0" ' + (f.rotation === 0 ? 'selected' : '') + '>不旋转</option><option value="90" ' + (f.rotation === 90 ? 'selected' : '') + '>90\u00B0</option><option value="180" ' + (f.rotation === 180 ? 'selected' : '') + '>180\u00B0</option><option value="270" ' + (f.rotation === 270 ? 'selected' : '') + '>270\u00B0</option></select>') +
    '<div style="border-top:1px dashed var(--border);margin-top:4px;padding-top:8px">' +
    '<div style="font-size:11px;font-weight:700;color:var(--text-secondary);margin-bottom:6px">' + uiIcon('crosshair') + ' 单票调整</div>' +
    mRF('缩放', '<input type="number" id="mSlotScale" value="' + Math.round((f.slotScale || 1) * 100) + '" min="20" max="500" style="' + _fw + '"><span style="font-size:11px;color:var(--text-muted);width:16px;flex-shrink:0;text-align:left">%</span>') +
    mRF('X偏移', '<input type="number" id="mSlotOffX" value="' + (f.slotOffsetX || 0) + '" min="-50" max="50" step="0.5" style="' + _fw + '"><span style="font-size:11px;color:var(--text-muted);width:16px;flex-shrink:0;text-align:left">mm</span>') +
    mRF('Y偏移', '<input type="number" id="mSlotOffY" value="' + (f.slotOffsetY || 0) + '" min="-50" max="50" step="0.5" style="' + _fw + '"><span style="font-size:11px;color:var(--text-muted);width:16px;flex-shrink:0;text-align:left">mm</span>') +
    '</div>' +
    ocrHtml;
  document.getElementById('invModal').classList.remove('hidden');
}
function changeModalCopies(d) { var e = document.getElementById('mCopies'); e.value = Math.max(1, Math.min(99, parseInt(e.value) + d)); }
function closeInvModal() { document.getElementById('invModal').classList.add('hidden'); }
function confirmInvModal() {
  if (S.editIdx < 0) return;
  var selection = captureSlotSelection();
  var f = S.files[S.editIdx];
  f.copies = Math.max(1, Math.min(99, parseInt(document.getElementById('mCopies').value) || 1));
  f.rotation = parseInt(document.getElementById('mRot').value) || 0;
  var at = parseFloat(document.getElementById('mAmountTax').value);
  var an = parseFloat(document.getElementById('mAmountNoTax').value);
  var ta = parseFloat(document.getElementById('mTaxAmount').value);
  f.amountTax = isNaN(at) || at < 0 ? 0 : Math.round(at * 100) / 100;
  f.amountNoTax = isNaN(an) || an < 0 ? 0 : Math.round(an * 100) / 100;
  f.taxAmount = isNaN(ta) || ta < 0 ? 0 : Math.round(ta * 100) / 100;
  f.amount = f.amountTax || f.amountNoTax;
  f.sellerName = document.getElementById('mSeller').value;
  f.sellerCreditCode = document.getElementById('mCreditCode').value;
  f.invoiceNo = document.getElementById('mInvoiceNo').value;
  f.invoiceDate = document.getElementById('mInvoiceDate').value;
  f.buyerName = document.getElementById('mBuyer').value;
  f.buyerCreditCode = document.getElementById('mBuyerCreditCode').value;
  f.itemName = document.getElementById('mItemName').value;
  f.invoiceRemark = document.getElementById('mInvoiceRemark').value;
  f.note = document.getElementById('mNote').value;
  // Per-slot adjustments
  f.slotScale = Math.max(0.2, Math.min(5.0, (parseInt(document.getElementById('mSlotScale').value) || 100) / 100));
  f.slotOffsetX = parseFloat(document.getElementById('mSlotOffX').value) || 0;
  f.slotOffsetY = parseFloat(document.getElementById('mSlotOffY').value) || 0;
  closeInvModal(); refreshAfterCopiesChange(selection); updateAmountSummary();
}

function copyOcrText(btn) {
  var pre = btn.parentElement.querySelector('pre');
  if (!pre) return;
  var text = pre.textContent || pre.innerText;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function() {
      btn.innerHTML = uiIcon('check') + ' 已复制';
      setTimeout(function() { btn.innerHTML = uiIcon('copy') + ' 复制'; }, 1500);
    }).catch(function() { fallbackCopy(text, btn); });
  } else {
    fallbackCopy(text, btn);
  }
}
function fallbackCopy(text, btn) {
  var ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); if (btn) { btn.innerHTML = uiIcon('check') + ' 已复制'; setTimeout(function() { btn.innerHTML = uiIcon('copy') + ' 复制'; }, 1500); } else { toast('已复制', 2000); } }
  catch(e) { toast('复制失败'); }
  document.body.removeChild(ta);
}

// =====================================================
// Per-slot Adjustment
// =====================================================
// 多选状态：selectedSlot 为主选中（工具条/调整面板指向它），extraSlots 保存同页其余选中槽位。
// 主选中存在时才可能有多选；翻页/列表变化统一经 setSelectedSlot 清空额外选中。
function setSlotSelection(primary, extras) {
  S.selectedSlot = (typeof primary === 'number' && primary >= 0) ? primary : -1;
  var out = [];
  (extras || []).forEach(function(i) {
    if (i >= 0 && i !== S.selectedSlot && out.indexOf(i) < 0) out.push(i);
  });
  S.extraSlots = S.selectedSlot >= 0 ? out : [];
}

function setSelectedSlot(idx) {
  setSlotSelection(idx, []);
}

function getSelectedSlotIndices() {
  var out = [];
  if (S.selectedSlot >= 0) out.push(S.selectedSlot);
  (S.extraSlots || []).forEach(function(i) {
    if (i >= 0 && i !== S.selectedSlot && out.indexOf(i) < 0) out.push(i);
  });
  return out;
}

function isSlotSelected(idx) {
  return S.selectedSlot === idx || (S.extraSlots || []).indexOf(idx) >= 0;
}

// 选中槽位对应的文件（去重：同一张票多份副本只返回一次）
// includePlaceholder=true 时包含空白占位（删除入口需要能删掉占位）
function getSelectedSlotFileObjs(includePlaceholder) {
  var files = getActiveFiles();
  var perPage = getPerPage(getSettings());
  var pageStart = S.currentPage * perPage;
  var out = [];
  getSelectedSlotIndices().forEach(function(i) {
    var f = files[pageStart + i];
    if (f && (includePlaceholder || !f._placeholder) && out.indexOf(f) < 0) out.push(f);
  });
  return out;
}

function applySlotSelectionHighlight() {
  document.querySelectorAll('.invoice-slot').forEach(function(el) {
    var i = parseInt(el.dataset.slotIdx);
    el.classList.toggle('selected', !isNaN(i) && isSlotSelected(i));
  });
}

// Ctrl+点击：加入/移出多选；移出主选中时把另一个选中项提升为主选中
function toggleSlotSelection(idx) {
  if (idx < 0) return;
  var files = getActiveFiles();
  var perPage = getPerPage(getSettings());
  var f = files[S.currentPage * perPage + idx];
  if (!f || f._placeholder) return;
  if (idx === S.selectedSlot) {
    var extras = S.extraSlots.slice();
    setSlotSelection(extras.length ? extras[0] : -1, extras.slice(1));
  } else if (S.extraSlots.indexOf(idx) >= 0) {
    setSlotSelection(S.selectedSlot, S.extraSlots.filter(function(i) { return i !== idx; }));
  } else if (S.selectedSlot < 0) {
    setSlotSelection(idx, []);
  } else {
    setSlotSelection(S.selectedSlot, S.extraSlots.concat([idx]));
  }
  updateAdjPanel();
  applySlotSelectionHighlight();
  if (S.selectedSlot >= 0) syncSidebarToSelectedSlot();
}

function selectSlot(idx) {
  setSelectedSlot(idx);
  updateAdjPanel();
  applySlotSelectionHighlight();
  if (idx >= 0) {
    syncSidebarToSelectedSlot();
    // 首次选中提示隐藏手势（issue #33 / #60）：浮动工具条设份数 / 右键菜单，跨会话仅提示一次
    if (!window._slotHintShown) {
      window._slotHintShown = true;
      try {
        if (localStorage.getItem('ticketchan-slot-hint') !== '1') {
          localStorage.setItem('ticketchan-slot-hint', '1');
          toast('提示：选中票面后可用上方工具条设份数，右键有更多操作', 3500);
        }
      } catch(e) {}
    }
  }
}

// 选中槽位浮动工具条：锚定槽位上方居中，随内容滚动（issue #33）
function syncSlotToolbar() {
  var tb = document.getElementById('slotToolbar');
  if (!tb) return;
  // 拖拽/缩放进行中（layout.js _slotDrag）先隐藏，松手经 updateAdjPanel 恢复
  var slotEl = (!_slotDrag && S.selectedSlot >= 0) ? document.querySelector('.invoice-slot[data-slot-idx="' + S.selectedSlot + '"]') : null;
  var f = getSelectedFileObj();
  var wrap = document.getElementById('previewWrap');
  if (!slotEl || !f || !wrap) { tb.classList.add('hidden'); return; }
  tb.classList.remove('hidden'); // 先显示后测量：hidden 时 offsetWidth 为 0

  // 旋转按钮文案随角度变化（'旋转' → '90°' 约 +12px），必须先刷新再测量，
  // 否则下面钳制用的是上一次的宽度，贴边时会多越出十几像素
  var rotBtn = document.getElementById('slotRotateBtn');
  var rotText = rotBtn ? rotBtn.querySelector('.tb-text') : null;
  if (rotText) {
    var rot = f.rotation || 0;
    rotText.textContent = rot ? rot + '°' : '旋转';
    rotBtn.title = '旋转此票 90°（顺时针），当前 ' + rot + '°';
  }
  // 份数按钮同理：图标位显示当前份数（×1 / ×2 …），变更时宽度会变
  var copiesIco = document.getElementById('slotCopiesIco');
  if (copiesIco) copiesIco.textContent = '×' + (f.copies || 1);

  var wr = wrap.getBoundingClientRect();
  var sr = slotEl.getBoundingClientRect();
  // absolute 子元素位于滚动内容坐标系：可视偏移 + 滚动量
  var sl = wrap.scrollLeft, st = wrap.scrollTop;
  var tbW, tbH;
  // 窄格子（3×3 及以上、纵向纸张）：工具条比格子还宽时只留图标，否则横向必压邻格。
  // ⚠️ 判定必须用「非 compact」的固有宽度：直接读 offsetWidth 会拿到上一档的宽度，
  // 在 compact 与非 compact 之间来回翻转（3×3 中间列就卡在 395 宽、每边压邻格 66px）
  tb.style.maxWidth = '';
  tb.classList.remove('compact');
  var fullW = tb.offsetWidth;
  if (fullW + 8 > sr.width) {
    tb.classList.add('compact');
    tb.style.maxWidth = Math.max(0, sr.width - 8) + 'px';
  }
  tbW = tb.offsetWidth;
  tbH = tb.offsetHeight;
  var slotLeft = sr.left - wr.left + sl;
  var slotTop = sr.top - wr.top + st;
  var center = slotLeft + sr.width / 2;

  // 工具条在窄格中可能换行，按实际高度置于本格上方。
  var top = slotTop - tbH - 4;
  var inside = top < st + 2; // 视口顶部放不下 → 放回本格子内侧
  // 上方那块位置若落在别的格子里，工具条会骑在裁切线上压住邻格票面（issue #43①：
  // 2×2 的下排第 3、4 格，上方正是上排发票）→ 同样改放本格子内侧
  if (!inside) {
    var slots = document.querySelectorAll('.invoice-slot');
    for (var i = 0; i < slots.length; i++) {
      if (slots[i] === slotEl) continue;
      var or = slots[i].getBoundingClientRect();
      var oL = or.left - wr.left + sl, oT = or.top - wr.top + st;
      if (center + tbW / 2 > oL && center - tbW / 2 < oL + or.width && top + tbH > oT && top < oT + or.height) {
        inside = true;
        break;
      }
    }
  }
  if (inside) top = Math.max(slotTop + 4, st + 2);
  // 内侧放置优先留在本格子框内（工具条比格子还宽时留给下面的预览区钳制兜底）
  if (inside && tbW + 8 <= sr.width) {
    center = Math.max(slotLeft + 4 + tbW / 2, Math.min(slotLeft + sr.width - 4 - tbW / 2, center));
  }
  // 水平越界时贴边（issue #43①）：右列槽位按中心居中会让工具条右半截跑到预览框外
  var minC = sl + 8 + tbW / 2;
  var maxC = sl + wrap.clientWidth - 8 - tbW / 2;
  if (maxC < minC) center = sl + wrap.clientWidth / 2;
  else center = Math.max(minC, Math.min(maxC, center));
  tb.style.left = Math.round(center) + 'px';
  tb.style.top = Math.round(top) + 'px';
  tb.classList.remove('hidden');
}
document.getElementById('previewWrap').addEventListener('scroll', function() {
  closeSlotCopyMenu();
  syncSlotToolbar();
});
window.addEventListener('resize', syncSlotToolbar);

// 工具条「份数」：点击按钮弹出份数菜单（issue #59）
function toggleSlotCopyMenu(e) {
  if (e) e.stopPropagation();
  var menu = document.getElementById('slotCopyMenu');
  if (!menu) return;
  if (!menu.classList.contains('hidden')) { closeSlotCopyMenu(); return; }
  openSlotCopyMenu();
}
// 打开菜单（幂等）
function openSlotCopyMenu() {
  var menu = document.getElementById('slotCopyMenu');
  var btn = document.getElementById('slotCopiesBtn');
  if (!menu || !btn) return;
  var f = getSelectedFileObj();
  if (!f) return;
  var cur = f.copies || 1;
  Array.prototype.forEach.call(menu.querySelectorAll('.copy-menu-item[data-n]'), function(it) {
    it.classList.toggle('active', parseInt(it.dataset.n) === cur);
  });
  menu.classList.remove('hidden');
  // 锚在按钮下方居中，左右/上下钳制在窗口内
  var r = btn.getBoundingClientRect();
  var mw = menu.offsetWidth, mh = menu.offsetHeight;
  var left = Math.max(8, Math.min(window.innerWidth - mw - 8, r.left + r.width / 2 - mw / 2));
  var top = r.bottom + 4;
  if (top + mh > window.innerHeight - 8) top = Math.max(8, r.top - mh - 4);
  menu.style.left = Math.round(left) + 'px';
  menu.style.top = Math.round(top) + 'px';
}
function closeSlotCopyMenu() {
  var menu = document.getElementById('slotCopyMenu');
  if (menu) menu.classList.add('hidden');
}
// 份数变动会重排展开序列：记住文件与第几份，不能沿用原槽位编号操作别的票。
function captureSlotSelection() {
  var f = getSelectedFileObj();
  if (!f) return null;
  var files = getActiveFiles();
  var pos = S.currentPage * getPerPage(getSettings()) + S.selectedSlot;
  var ordinal = 0;
  for (var i = 0; i < pos; i++) { if (files[i] === f) ordinal++; }
  return { file: f, ordinal: ordinal };
}
function refreshAfterCopiesChange(selection) {
  if (selection) {
    var matches = [];
    getActiveFiles().forEach(function(f, i) { if (f === selection.file) matches.push(i); });
    if (matches.length) {
      var pos = matches[Math.min(selection.ordinal, matches.length - 1)];
      var perPage = getPerPage(getSettings());
      S.currentPage = Math.floor(pos / perPage);
      setSelectedSlot(pos % perPage);
    } else {
      setSelectedSlot(-1);
    }
  }
  renderFileList();
  updatePreview();
  if (S.selectedSlot >= 0) syncSidebarToSelectedSlot();
}
function setSlotCopies(n) {
  closeSlotCopyMenu();
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('修改份数')) return;
  var targets = getSelectedSlotFileObjs();
  if (!targets.length) return;
  var selection = captureSlotSelection();
  var v = Math.max(1, Math.min(99, parseInt(n) || 1));
  targets.forEach(function(f) { f.copies = v; });
  refreshAfterCopiesChange(selection);
}
// 「自定义…」：打开发票选项弹窗（含 1-99 份数输入），排版页无需再切回列表
function openSlotInvModal() {
  closeSlotCopyMenu();
  var f = getSelectedFileObj();
  if (!f) return;
  var idx = S.files.indexOf(f);
  if (idx >= 0) openInvModal(idx);
}

// 浮动工具条「✕ 删除」（issue #43②）：删除选中槽位对应的发票（多选时批量删除）
function deleteSlotInvoice() {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('删除票据')) return;
  var targets = getSelectedSlotFileObjs(true);
  if (!targets.length) return;
  var idxs = [];
  targets.forEach(function(f) {
    var i = S.files.indexOf(f);
    if (i >= 0) idxs.push(i);
  });
  idxs.sort(function(a, b) { return b - a; });
  idxs.forEach(function(i) {
    S.files.splice(i, 1);
    if (_activeFileIdx === i) _activeFileIdx = -1;
    else if (_activeFileIdx > i) _activeFileIdx--;
  });
  setSelectedSlot(-1);
  reflowAfterListChange(null);
}

// 右侧选中版面槽位时，左侧文件列表同步高亮并滚动到对应发票
function syncSidebarToSelectedSlot() {
  var f = getSelectedFileObj();
  if (!f) return;
  var idx = S.files.indexOf(f);
  if (idx < 0) return;
  _activeFileIdx = idx;
  updateActiveFileHighlight();
  var list = document.getElementById('fileList');
  if (!list) return;
  var el = list.querySelector('.file-item[data-idx="' + idx + '"]');
  if (el) el.scrollIntoView({ block: 'nearest' });
}

function getSelectedFileObj() {
  if (S.selectedSlot < 0) return null;
  var files = getActiveFiles();
  var settings = getSettings();
  var perPage = getPerPage(settings);
  var pageStart = S.currentPage * perPage;
  var fileIdx = pageStart + S.selectedSlot;
  return fileIdx < files.length ? files[fileIdx] : null;
}

function updateAdjPanel() {
  var f = getSelectedFileObj();
  var empty = document.getElementById('adjEmpty');
  var content = document.getElementById('adjContent');
  if (!f) {
    empty.style.display = '';
    content.style.display = 'none';
    syncSlotToolbar();
    return;
  }
  empty.style.display = 'none';
  content.style.display = '';
  document.getElementById('adjFileName').textContent = f.name || '未命名';
  document.getElementById('adjScale').value = Math.round((f.slotScale || 1) * 100);
  document.getElementById('adjScaleN').value = Math.round((f.slotScale || 1) * 100);
  document.getElementById('adjOffX').value = f.slotOffsetX || 0;
  document.getElementById('adjOffXN').value = f.slotOffsetX || 0;
  document.getElementById('adjOffY').value = f.slotOffsetY || 0;
  document.getElementById('adjOffYN').value = f.slotOffsetY || 0;
  syncEnhanceBtn(f);
  syncSlotToolbar();
}

function onAdjScaleChange() {
  var f = getSelectedFileObj();
  if (!f) return;
  f.slotScale = Math.max(0.2, Math.min(5.0, parseInt(document.getElementById('adjScale').value) / 100));
  updatePreview();
}

function onAdjOffsetChange() {
  var f = getSelectedFileObj();
  if (!f) return;
  f.slotOffsetX = parseFloat(document.getElementById('adjOffX').value) || 0;
  f.slotOffsetY = parseFloat(document.getElementById('adjOffY').value) || 0;
  updatePreview();
}

function resetSlotAdj() {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('重置微调')) return;
  var targets = getSelectedSlotFileObjs();
  if (!targets.length) return;
  targets.forEach(function(f) {
    f.slotScale = 1;
    f.slotOffsetX = 0;
    f.slotOffsetY = 0;
  });
  updateAdjPanel();
  updatePreview();
}

// 重置全部单票调整（issue #33：与「应用到全部」对应的反向批量入口）
function resetAllSlotAdj() {
  if (!S.files.length) return;
  S.files.forEach(function(f) {
    f.slotScale = 1;
    f.slotOffsetX = 0;
    f.slotOffsetY = 0;
  });
  updateAdjPanel();
  updatePreview();
  toast('已重置全部单票调整');
}

function applySlotAdjToAll() {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('修改单票微调')) return;
  var f = getSelectedFileObj();
  if (!f) return;
  var scale = f.slotScale, ox = f.slotOffsetX, oy = f.slotOffsetY;
  var inAutoGroup = typeof isAutoGroupsActive === 'function' && isAutoGroupsActive();
  var targets = inAutoGroup ? getFilteredFiles() : S.files;
  targets.forEach(function(file) {
    file.slotScale = scale;
    file.slotOffsetX = ox;
    file.slotOffsetY = oy;
  });
  updatePreview();
  toast('已应用到' + (inAutoGroup ? '本组 ' : '全部 ') + targets.length + ' 张发票');
}

// =====================================================
// Text Enhancement — 浅色/模糊图片发票增强（Rust 全分辨率处理）
// =====================================================
var ENHANCE_IMAGE_TYPES = ['jpg', 'jpeg', 'png', 'bmp'];

/** 仅图片文件（有磁盘路径，走 Rust 原图处理）可增强；PDF/OFD/XML 不支持 */
function canEnhanceFile(f) {
  return !!(f && f._filePath && !f._xmlInvoice && ENHANCE_IMAGE_TYPES.indexOf(f.type) >= 0);
}

/** 清空白边裁剪缓存（还原/增强后需按新图重算） */
function clearTrimCache(f) {
  f.trimmedUrl = null;
  f.trimmedBox = null;
  f.trimmedW = 0;
  f.trimmedH = 0;
}

// 裁剪留边上限（px，@300dpi 60px ≈ 5mm）—— 与 Rust 端 TRIM_PAD_MAX 保持一致
var TRIM_PAD_MAX = 60;

/** 当前裁剪留边（px）：唯一数据源是 S.feat.trimPad，非法值回退 3 */
function getTrimPad() {
  var n = parseInt(S.feat.trimPad, 10);
  if (isNaN(n)) n = 3;
  return Math.max(0, Math.min(TRIM_PAD_MAX, n));
}

/** 设置裁剪留边（px，0–TRIM_PAD_MAX）：改变后需清白边缓存并按新值重算 */
function setTrimPad(v) {
  var n = parseInt(v, 10);
  if (isNaN(n)) n = 3;
  n = Math.max(0, Math.min(TRIM_PAD_MAX, n));
  document.getElementById('trimPad').value = n;
  if (n === S.feat.trimPad) return;
  S.feat.trimPad = n;
  S.files.forEach(function(f) { clearTrimCache(f); });
  if (S.feat.trimWhite) processTrim(); else updatePreview();
  saveSettings();
}

/** 单票调整面板「文本增强」开关：增强作用于原图全分辨率，打印清晰度不受影响 */
function toggleTextEnhance() {
  var f = getSelectedFileObj();
  if (!canEnhanceFile(f) || f._enhancing) return;

  // 已增强 → 还原原图
  if (f._enhanced) {
    f.previewUrl = f._origPreviewUrl;
    f.img = f._origImg;
    f._origPreviewUrl = '';
    f._origImg = null;
    f._enhanced = false;
    clearTrimCache(f); // 白边缓存基于原图，需按还原后的图重算
    updateAdjPanel();
    updatePreview();
    renderFileList();
    if (S.feat.trimWhite) processTrim();
    return;
  }

  f._enhancing = true;
  updateAdjPanel();
  invoke('enhance_image', { filePath: f._filePath }).then(function(dataUrl) {
    var img = new Image();
    img.onload = function() {
      f._origPreviewUrl = f.previewUrl;
      f._origImg = f.img;
      f.previewUrl = dataUrl;
      f.img = img;
      // ow/oh 不变：增强不改动尺寸（EXIF 方向已在加载时与增强时一致烘焙）
      f._enhanced = true;
      f._enhancing = false;
      clearTrimCache(f); // 白边缓存基于原图，需按增强后的图重算
      updateAdjPanel();
      updatePreview();
      renderFileList();
      if (S.feat.trimWhite) processTrim();
      toast('已增强：' + f.name);
    };
    img.onerror = function() {
      f._enhancing = false;
      updateAdjPanel();
      toast('增强结果加载失败');
    };
    img.src = dataUrl;
  }).catch(function(e) {
    f._enhancing = false;
    updateAdjPanel();
    toast('文本增强失败: ' + String(e));
  });
}

/** 同步「文本增强」按钮状态（由 updateAdjPanel 调用） */
function syncEnhanceBtn(f) {
  var btn = document.getElementById('btnTextEnhance');
  if (!btn) return;
  if (!canEnhanceFile(f)) {
    btn.disabled = true;
    btn.classList.remove('btn-primary');
    btn.innerHTML = uiIcon('wand-sparkles') + ' 文本增强';
    btn.title = '仅支持图片文件（PDF/OFD 内嵌图像暂不支持）';
  } else if (f._enhancing) {
    btn.disabled = true;
    btn.classList.remove('btn-primary');
    btn.textContent = '增强中…';
  } else if (f._enhanced) {
    btn.disabled = false;
    btn.classList.add('btn-primary');
    btn.innerHTML = uiIcon('check') + ' 已增强（点击还原）';
  } else {
    btn.disabled = false;
    btn.classList.remove('btn-primary');
    btn.innerHTML = uiIcon('wand-sparkles') + ' 文本增强';
    btn.title = '浅色/模糊图片发票：文字加深、边缘锐化（仅作用于图片文件，不影响原文件）';
  }
}

// 把单张票对齐到槽位边缘/居中（几何计算与 renderPage 镜像）
function alignFileInSlot(f, slot, settings, alignH, alignV) {
  // Use rotated visual dimensions — same as renderPage/PDF export (rotate-then-fit).
  // renderPage computes the wrapper from rotated visual dims; offsets move the
  // visual (post-rotation) box, so alignment gaps must use visual dims too.
  var _alignDims = getObjDims(f, settings);
  var imgObjW = _alignDims.w;
  var imgObjH = _alignDims.h;
  var alignRot = getRotation(f, slot, settings);
  var alignRot90 = (alignRot === 90 || alignRot === 270);
  var fitW = alignRot90 ? imgObjH : imgObjW;
  var fitH = alignRot90 ? imgObjW : imgObjH;

  var slotW_mm = slot.w / MM2PX;
  var slotH_mm = slot.h / MM2PX;

  // Calculate visual (post-rotation) wrapper dimensions in mm (mirrors renderPage)
  var containedW_mm, containedH_mm;
  if (settings.fitMode === 'original') {
    // original mode: image displays at native resolution; for alignment
    // we convert native px→mm using the render DPI the image was produced at.
    // If renderDpi is not set, fall back to PDF_PREVIEW_DPI (150).
    var rDpi = f.renderDpi || 150;
    var oPxPerMm = rDpi / 25.4;
    containedW_mm = fitW / oPxPerMm;
    containedH_mm = fitH / oPxPerMm;
  } else if (settings.fitMode === 'fill') {
    containedW_mm = slotW_mm;
    containedH_mm = slotH_mm;
  } else {
    // contain / custom: aspect-ratio fit of rotated visual dims inside slot
    // Both slot.w and fitW are in CSS coordinate space; ratio is correct.
    var fitScale = Math.min(slot.w / fitW, slot.h / fitH);
    containedW_mm = (fitW * fitScale) / MM2PX;
    containedH_mm = (fitH * fitScale) / MM2PX;
  }

  // Effective visual size = contained wrapper size × per-slot scale × custom scale.
  // CSS scale() transforms from center; the wrapper box stays at containedW_mm×containedH_mm
  // but the visible content is containedW_mm × effectiveScale.
  // Alignment must account for the actual visual footprint.
  var perScale = f.slotScale || 1;
  var customScale = (settings.fitMode === 'custom') ? (settings.customScale || 1) : 1;
  var effectiveScale = perScale * customScale;
  var gapX = (slotW_mm - containedW_mm * effectiveScale) / 2;
  var gapY = (slotH_mm - containedH_mm * effectiveScale) / 2;

  // Offset to move wrapper from base position to target alignment.
  // 常规模式基准=居中；报销单模式基准=设置里的水平对齐（纵向贴段顶），
  // 与 renderPage 中 wrapper 定位分支保持一致。
  var offsetX = 0, offsetY = 0;
  if (settings.reimburseMode) {
    var _reimbBase = gapX * ((settings.reimburseAlign === 'center') ? 1 : (settings.reimburseAlign === 'right' ? 2 : 0));
    var _reimbTarget = gapX * (alignH === 'center' ? 1 : (alignH === 'right' ? 2 : 0));
    offsetX = _reimbTarget - _reimbBase;
    if (alignV === 'center') offsetY = gapY;
    else if (alignV === 'bottom') offsetY = 2 * gapY;
  } else {
    if (alignH === 'left')  offsetX = -gapX;
    if (alignH === 'right') offsetX =  gapX;
    if (alignV === 'top')   offsetY = -gapY;
    if (alignV === 'bottom') offsetY =  gapY;
  }

  f.slotOffsetX = Math.round(offsetX * 10) / 10;
  f.slotOffsetY = Math.round(offsetY * 10) / 10;
}

/**
 * Quick alignment: snap the selected invoice(s) to a slot edge or center.
 * @param {string} alignH - 'left' | 'center' | 'right'
 * @param {string} alignV - 'top' | 'center' | 'bottom'
 */
function setSlotAlignment(alignH, alignV) {
  if (typeof isActiveGroupLocked === 'function' && isActiveGroupLocked('调整对齐')) return;
  var files = getActiveFiles();
  var settings = getSettings();
  var perPage = getPerPage(settings);
  var pageStart = S.currentPage * perPage;
  var layout = calculateLayout(settings);
  var changed = 0;
  getSelectedSlotIndices().forEach(function(i) {
    var f = files[pageStart + i];
    var slot = layout.slots[i];
    if (!f || f._placeholder || !slot) return;
    alignFileInSlot(f, slot, settings, alignH, alignV);
    changed++;
  });
  if (!changed) return;
  updateAdjPanel();
  updatePreview();
}

// =====================================================
// Layout / Settings
// =====================================================
function setLayout(c, r, el) {
  S.layout = { cols: c, rows: r };
  document.querySelectorAll('.go').forEach(function(e) { e.classList.remove('active'); });
  if (el && el.classList.contains('go')) el.classList.add('active');
  else {
    document.querySelectorAll('.go').forEach(function(e) {
      if (parseInt(e.dataset.cols) === c && parseInt(e.dataset.rows) === r) e.classList.add('active');
    });
  }
  syncToolbarHighlight(c, r);
  document.getElementById('customRows').value = r;
  document.getElementById('customCols').value = c;
  saveSettings();
  updatePreview();
}
function quickLayout(c, r) {
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) {
    setActiveGroupLayout(c, r);
    return;
  }
  var orient = r > c ? 'portrait' : 'landscape';
  document.getElementById('orientation').value = orient;
  var goEl = null;
  document.querySelectorAll('.go').forEach(function(e) {
    if (parseInt(e.dataset.cols) === c && parseInt(e.dataset.rows) === r) goEl = e;
  });
  setLayout(c, r, goEl);
  document.getElementById('customRows').value = r;
  document.getElementById('customCols').value = c;
}
/** 标签宽度按「每个 .sec 分组」分别测算：组内标签统一到该组最宽的标签，
 *  这样组内起点对齐、又不会像整面板统一宽度那样让 1 字标签左侧空一大片。
 *  在初始化 / 窗口尺寸变化 / 分块显隐后调用；未测算时 CSS 回退为内容宽度。 */
function applyPerSectionLabelWidth() {
  document.querySelectorAll('.sec').forEach(function(sec) {
    sec.style.setProperty('--lbl-w', '0px');   // 先清零，量到的就是内容宽度
    var max = 0;
    sec.querySelectorAll('.lbl, .tlbl').forEach(function(lb) {
      if (lb.offsetWidth === 0) return;        // 隐藏行的标签不参与
      if (lb.offsetWidth > max) max = lb.offsetWidth;
    });
    sec.style.setProperty('--lbl-w', max + 'px');
  });
}

function toggleFeature(k, btn) {
  setTimeout(applyPerSectionLabelWidth, 0);   // 分块显隐后重算标签宽度
  var isOn = !S.feat[k]; // 切换后的状态
  S.feat[k] = isOn;
  btn.classList.toggle('on', isOn);

  var targets = ['pageNum', 'printDate', 'footer', 'customFM'];
  var isTarget = targets.indexOf(k) >= 0;

  if (isTarget) {
    // 按行数计算页脚边距：pageNum+printDate 共享一行，footerText 单独一行
    var lineCount = (S.feat.pageNum || S.feat.printDate ? 1 : 0) + (S.feat.footer ? 1 : 0);
    var fmRow = document.getElementById('footerMarginRow');
    var cfmRow = document.getElementById('customFMRow');

    // "自定义下边距"开关行：任何页脚功能开启时显示
    if (cfmRow) cfmRow.style.display = lineCount > 0 ? 'flex' : 'none';

    if (S.feat.customFM && lineCount > 0) {
      // 自定义下边距模式：显示滑块，自动设置最小值
      var minFM = lineCount >= 2 ? 16 : 8;
      var currentFM = parseFloat(document.getElementById('footerMargin').value) || 0;
      if (currentFM < minFM) {
        document.getElementById('footerMargin').value = minFM;
        document.getElementById('footerMarginN').value = minFM;
      }
      if (fmRow) fmRow.style.display = 'flex';
    } else {
      // 默认模式或全部关闭：隐藏滑块
      if (fmRow) fmRow.style.display = 'none';
    }
  }

  if (k === 'watermark') document.getElementById('wmOpts').style.display = S.feat[k] ? 'block' : 'none';
  if (k === 'trimWhite') document.getElementById('trimPadOpts').style.display = S.feat[k] ? 'block' : 'none';
  if (k === 'autoEnhance') document.getElementById('enhanceOpts').style.display = S.feat[k] ? 'block' : 'none';
  if (k === 'pasteMode') {
    document.getElementById('pasteOpts').style.display = S.feat[k] ? 'block' : 'none';
    // 粘贴单与报销单/相纸模式互斥：都要接管整页版式
    if (S.feat[k] && S.feat.reimburse) {
      S.feat.reimburse = false;
      document.getElementById('toggleReimburse').classList.remove('on');
      syncReimburseUI();
      toast('粘贴单模式已接管版式，已关闭报销单模式');
    }
    if (S.feat[k] && S.feat.photoMode) {
      S.feat.photoMode = false;
      document.getElementById('togglePhotoMode').classList.remove('on');
      syncPhotoModeUI();
    }
  }
  if (k === 'pasteShowSig') {
    document.getElementById('pasteSigOpts').style.display = S.feat[k] ? 'block' : 'none';
  }
  if (k === 'trimWhite' && S.feat[k]) {
    // 开关切换时清空旧裁剪缓存再重算：否则 processTrim 的 !f.trimmedUrl
    // 判断直接跳过，切换裁剪模式只会看到旧结果
    S.files.forEach(function(f) { clearTrimCache(f); });
    processTrim();
  }
  if (k === 'footer') {
    document.getElementById('footerOpts').style.display = S.feat[k] ? 'block' : 'none';
  }
  if (k === 'cutline' && typeof onGroupCutlineToggled === 'function' && isAutoGroupsActive()) {
    onGroupCutlineToggled(isOn);
  }
  saveSettings();
  updatePreview();
}
function setLayoutPreset(c, r, orient, el) {
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) {
    setActiveGroupLayout(c, r);
    return;
  }
  if (!orient) orient = r > c ? 'portrait' : 'landscape';
  document.getElementById('orientation').value = orient;
  S.layout = { cols: c, rows: r };
  document.querySelectorAll('.go').forEach(function(e) { e.classList.remove('active'); });
  if (el) el.classList.add('active');
  syncToolbarHighlight(c, r);
  document.getElementById('customRows').value = r;
  document.getElementById('customCols').value = c;
  saveSettings();
  updatePreview();
}
function applyCustomLayout() {
  var r = Math.max(1, Math.min(10, parseInt(document.getElementById('customRows').value) || 1));
  var c = Math.max(1, Math.min(10, parseInt(document.getElementById('customCols').value) || 1));
  document.getElementById('customRows').value = r;
  document.getElementById('customCols').value = c;
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) {
    setActiveGroupLayout(c, r);
    return;
  }
  var orient = r > c ? 'portrait' : 'landscape';
  document.getElementById('orientation').value = orient;
  S.layout = { cols: c, rows: r };
  document.querySelectorAll('.go').forEach(function(e) {
    e.classList.remove('active');
    if (parseInt(e.dataset.cols) === c && parseInt(e.dataset.rows) === r) e.classList.add('active');
  });
  syncToolbarHighlight(c, r);
  saveSettings();
  updatePreview();
}
// 渲染预览底部快捷排版按钮（可插拔，数量受 quickLayoutMax 限制）
function renderQuickLayoutBar() {
  var bar = document.getElementById('quickLayoutBar');
  if (!bar) return;
  var items = S.quickLayouts || [];
  var max = parseInt(S.quickLayoutMax) || 0;
  var html = '';
  items.forEach(function(q, i) {
    if (max > 0 && i >= max) return;
    var c = parseInt(q.cols) || 1, r = parseInt(q.rows) || 1;
    html += '<button class="btn btn-sm ql-btn" data-cols="' + c + '" data-rows="' + r + '" onclick="quickLayout(' + c + ',' + r + ')" title="' + r + '行' + c + '列">' + r + '×' + c + '</button>';
  });
  html += '<button class="btn btn-sm ql-btn ql-custom" onclick="openQuickLayoutManager()" title="管理快捷布局">' + uiIcon('settings') + '</button>';
  bar.innerHTML = html;
  syncToolbarHighlight(S.layout.cols, S.layout.rows);
}

// 打开快捷布局管理（切换到排版 tab 并滚动到管理区块）
function openQuickLayoutManager() {
  switchTab('settings');
  renderQuickLayoutList();
  var sec = document.getElementById('quickLayoutSec');
  if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// 渲染管理区块的布局列表
function renderQuickLayoutList() {
  var list = document.getElementById('quickLayoutList');
  if (!list) return;
  var items = S.quickLayouts || [];
  var html = '';
  items.forEach(function(q, i) {
    var c = parseInt(q.cols) || 1, r = parseInt(q.rows) || 1;
    html += '<div class="ql-item">' +
      '<input type="number" min="1" max="10" value="' + r + '" class="ql-in" onchange="updateQuickLayout(' + i + ',\'rows\',this.value)" title="行数">' +
      '<span class="ql-x">×</span>' +
      '<input type="number" min="1" max="10" value="' + c + '" class="ql-in" onchange="updateQuickLayout(' + i + ',\'cols\',this.value)" title="列数">' +
      '<button class="ib" onclick="moveQuickLayout(' + i + ',-1)" title="上移"' + (i === 0 ? ' disabled' : '') + '>' + uiIcon('arrow-up') + '</button>' +
      '<button class="ib" onclick="moveQuickLayout(' + i + ',1)" title="下移"' + (i === items.length - 1 ? ' disabled' : '') + '>' + uiIcon('arrow-down') + '</button>' +
      '<button class="ib danger" onclick="removeQuickLayout(' + i + ')" title="删除">' + uiIcon('trash') + '</button>' +
      '</div>';
  });
  if (!html) html = '<div style="font-size:12px;color:var(--text-muted);padding:4px 0">暂无快捷布局，点击下方添加</div>';
  list.innerHTML = html;
}

function addQuickLayout() {
  if (!S.quickLayouts) S.quickLayouts = [];
  S.quickLayouts.push({ cols: 1, rows: 1 });
  renderQuickLayoutList();
  renderQuickLayoutBar();
  saveSettings();
}

function updateQuickLayout(i, field, val) {
  if (!S.quickLayouts || !S.quickLayouts[i]) return;
  var q = S.quickLayouts[i];
  var oldC = parseInt(q.cols) || 1, oldR = parseInt(q.rows) || 1;
  var v = normalizeQuickLayoutValue(val);
  q[field] = v;
  var c = parseInt(q.cols) || 1, r = parseInt(q.rows) || 1;
  // 若当前版面恰好是被编辑的布局，同步应用新值
  if (S.layout.cols === oldC && S.layout.rows === oldR) {
    document.getElementById('orientation').value = r > c ? 'portrait' : 'landscape';
    S.layout = { cols: c, rows: r };
    updatePreview();
  }
  renderQuickLayoutList();
  renderQuickLayoutBar();
  saveSettings();
}

function removeQuickLayout(i) {
  if (!S.quickLayouts || !S.quickLayouts[i]) return;
  S.quickLayouts.splice(i, 1);
  renderQuickLayoutList();
  renderQuickLayoutBar();
  saveSettings();
}

function moveQuickLayout(i, dir) {
  var arr = S.quickLayouts;
  if (!arr || !arr[i]) return;
  var j = i + dir;
  if (j < 0 || j >= arr.length) return;
  var tmp = arr[i]; arr[i] = arr[j]; arr[j] = tmp;
  renderQuickLayoutList();
  renderQuickLayoutBar();
  saveSettings();
}

function setQuickLayoutMax(v) {
  S.quickLayoutMax = normalizeQuickLayoutMax(v);
  document.getElementById('quickLayoutMax').value = S.quickLayoutMax;
  renderQuickLayoutBar();
  saveSettings();
}
function syncToolbarHighlight(c, r) {
  document.querySelectorAll('.ql-btn').forEach(function(e) {
    e.classList.remove('active');
    if (!e.classList.contains('ql-custom') && parseInt(e.dataset.cols) === c && parseInt(e.dataset.rows) === r) {
      e.classList.add('active');
    }
  });
}
function syncLayoutHighlight() {
  var c = S.layout.cols, r = S.layout.rows;
  document.querySelectorAll('.go').forEach(function(e) {
    e.classList.remove('active');
    if (parseInt(e.dataset.cols) === c && parseInt(e.dataset.rows) === r) {
      e.classList.add('active');
    }
  });
  syncToolbarHighlight(c, r);
}
var _printersLoaded = false;
var _savedPrinterName = null;
// 打印机选择变更：同步记忆值并立即落盘（启动恢复期由 _restoringSettings 拦截）
function onPrinterChange(val) {
  _savedPrinterName = val || null;
  saveSettings();
}
var narrowParameters = window.matchMedia('(max-width: 1050px)');
var wideParametersOpen = true;
var parametersPane = document.getElementById('parameters');

function setParametersOpen(show, focusOnOpen) {
  var toggle = document.getElementById('paramsToggle');
  var wasOpen = !parametersPane.hidden;
  var hadPanelFocus = parametersPane.contains(document.activeElement);
  parametersPane.hidden = !show;
  parametersPane.parentElement.classList.toggle('parameters-open', show);
  toggle.setAttribute('aria-expanded', String(show));
  if (show && !wasOpen && focusOnOpen) document.getElementById('paramsClose').focus();
  if (!show && wasOpen && (focusOnOpen || hadPanelFocus)) toggle.focus();
}

function toggleParameters(open) {
  var show = open === undefined ? parametersPane.hidden : open;
  if (show === !parametersPane.hidden) return;
  if (!narrowParameters.matches) wideParametersOpen = show;
  setParametersOpen(show, true);
  applyPerSectionLabelWidth();
  if (!narrowParameters.matches && S.files.length) updatePreview();
}

setParametersOpen(!narrowParameters.matches);
narrowParameters.addEventListener('change', function() {
  setParametersOpen(!narrowParameters.matches && wideParametersOpen);
  applyPerSectionLabelWidth();
  if (S.files.length) updatePreview();
});
parametersPane.addEventListener('toggle', function(e) {
  if (e.target.matches('.parameter-section[open]')) applyPerSectionLabelWidth();
}, true);

function switchTab(n) {
  document.querySelectorAll('.sidebar-tab').forEach(function(t) {
    var active = t.dataset.panel === n;
    t.classList.toggle('active', active);
    t.setAttribute('aria-pressed', String(active));
    document.getElementById('panel-' + t.dataset.panel).classList.toggle('hidden', !active);
  });
  if (parametersPane.hidden) toggleParameters(true);
  else applyPerSectionLabelWidth();
  // Lazy-load printers on first visit to print tab
  if (n === 'print' && !_printersLoaded && isTauri && invoke) {
    _printersLoaded = true;
    refreshPrinters();
  }
}
// =====================================================
// 纸张规格与单位（issue #55）
// =====================================================
function getPaperUnit() {
  var el = document.getElementById('paperUnit');
  return el && el.value === 'px' ? 'px' : 'mm';
}
function paperMmToPx(mm) { return Math.round(mm * PDF_RENDER_DPI / 25.4); }
function paperPxToMm(px) {
  // 毫米只留一位会令 300 DPI 下相邻的像素合并；原生驱动在提交时才按 0.1 mm 取整。
  if (px === paperMmToPx(10)) return 10;
  if (px === paperMmToPx(3276.7)) return 3276.7;
  return Math.round(px * 25.4 / PDF_RENDER_DPI * 1000) / 1000;
}
function getPaperPx(p) {
  if (p.pxW && p.pxH) return { w: p.pxW, h: p.pxH };
  return { w: paperMmToPx(p.w), h: paperMmToPx(p.h) };
}
function getPaperOptionText(id) {
  var p = PAPER[id];
  if (!p) return id;
  var px = getPaperPx(p);
  var size = getPaperUnit() === 'px' ? (px.w + '×' + px.h + 'px') : (p.w + '×' + p.h + 'mm');
  if (id === 'voucher') size = getPaperUnit() === 'px'
    ? px.h + '×' + px.w + 'px' : p.h + ' × ' + p.w + ' mm';
  if (p.name) return p.name + ' ' + size + '（' + p.usage + '）';
  return (PAPER_STANDARD_NAMES[id] || id) + ' (' + size + ')';
}
function getPhotoSizeOptionText(id) {
  var p = PAPER[id];
  if (!p) return id;
  return p.name + ' ' + p.w + '×' + p.h + 'mm（' + p.usage + '）';
}
// 相纸模式的证件照规格下拉：与纸张规格一致，括号内标注常用场景
function renderPhotoSizeOptions() {
  var sel = document.getElementById('photoSize');
  if (!sel) return;
  var cur = sel.value || 'photo1';
  var html = '';
  PAPER_PHOTO_SIZES.forEach(function(id) { html += '<option value="' + id + '">' + getPhotoSizeOptionText(id) + '</option>'; });
  html += '<option value="custom">自定义</option>';
  sel.innerHTML = html;
  sel.value = (cur === 'custom' || PAPER[cur]) ? cur : 'photo1';
}
function renderPaperOptions() {
  var sel = document.getElementById('paperSize');
  if (!sel) return;
  var cur = sel.value || 'A4';
  var html = '<optgroup label="常用纸张">';
  PAPER_STANDARD.forEach(function(id) { html += '<option value="' + id + '">' + getPaperOptionText(id) + '</option>'; });
  html += '</optgroup><optgroup label="证件照 / 证件">';
  PAPER_PHOTO.forEach(function(id) { html += '<option value="' + id + '">' + getPaperOptionText(id) + '</option>'; });
  html += '</optgroup><optgroup label="相纸">';
  PAPER_PHOTO_PAPER.forEach(function(id) { html += '<option value="' + id + '">' + getPaperOptionText(id) + '</option>'; });
  html += '</optgroup><option value="custom">自定义</option>';
  sel.innerHTML = html;
  appendSavedPaperOptions(sel, false);
  sel.value = (cur === 'custom' || PAPER[cur] || savedPaper(cur)) ? cur : 'A4';
}
function paperDisplayLabel(ps) {
  var preset = savedPaper(ps);
  if (ps === 'custom' || ps === 'voucher' || preset) {
    var size = getPaperDimensions();
    var name = preset ? preset.name : ps === 'voucher' ? '发票专用纸张' : '自定义';
    return name + ' ' + size.w + '×' + size.h + 'mm';
  }
  var p = PAPER[ps];
  if (!p) return ps;
  if (p.name) {
    // 预设尺寸随方向翻转，避免横向时显示 102×152 却实际是 152×102
    var w = p.w, h = p.h;
    if (document.getElementById('orientation').value === 'landscape') { var t = w; w = h; h = t; }
    return p.name + ' ' + w + '×' + h + 'mm';
  }
  return PAPER_STANDARD_NAMES[ps] || ps;
}
function customPaperInputs() {
  return ['customW', 'customH'].map(function(id) { return document.getElementById(id); });
}
function hasValidCustomPaper() {
  return customPaperInputs().every(function(input) {
    return input.value !== '' && input.validity.valid;
  });
}
// 像素只作显示，未改动的轴保留毫米原值；已改动的轴沿用 300 DPI 打印换算。
var customPaperMm = null;
function getCustomPaperMm(pxMode = getPaperUnit() === 'px') {
  var inputs = customPaperInputs();
  function axis(input, mm) {
    var value = Number(input.value);
    if (!pxMode) return value;
    return validPaperMm(mm) && paperMmToPx(mm) === value ? mm : paperPxToMm(value);
  }
  return { w: axis(inputs[0], customPaperMm?.w), h: axis(inputs[1], customPaperMm?.h) };
}
function getPaperDimensions() {
  var ps = document.getElementById('paperSize').value;
  var landscape = document.getElementById('orientation').value === 'landscape';
  var preset = savedPaper(ps);
  if (ps === 'custom' || preset) {
    if (!preset && !hasValidCustomPaper()) return landscape ? { w: 297, h: 210 } : { w: 210, h: 297 };
    var custom = preset || getCustomPaperMm();
    var short = Math.min(custom.w, custom.h), long = Math.max(custom.w, custom.h);
    return landscape ? { w: long, h: short } : { w: short, h: long };
  }
  var p = PAPER[ps] || PAPER.A4;
  return landscape ? { w: p.h, h: p.w } : { w: p.w, h: p.h };
}
function onCustomPaperChange() {
  if (hasValidCustomPaper()) {
    var size = getCustomPaperMm();
    if (getPaperUnit() === 'px') customPaperMm = size;
    if (size.w !== size.h) document.getElementById('orientation').value = size.w > size.h ? 'landscape' : 'portrait';
  }
  updatePreview();
  syncLayoutHighlight();
}
function syncCustomPaperFields() {
  var inputs = customPaperInputs();
  var landscape = document.getElementById('orientation').value === 'landscape';
  var size = getCustomPaperMm();
  if (hasValidCustomPaper() && size.w !== size.h && (size.w > size.h) !== landscape) {
    if (customPaperMm) customPaperMm = { w: size.h, h: size.w };
    var value = inputs[0].value;
    inputs[0].value = inputs[1].value;
    inputs[1].value = value;
  }
}
function syncPaperUnitUI() {
  var pxMode = getPaperUnit() === 'px';
  var lbl = document.getElementById('customPaperUnit');
  if (lbl) lbl.textContent = pxMode ? 'px' : 'mm';
  var min = pxMode ? paperMmToPx(10) : 10;
  var max = pxMode ? paperMmToPx(3276.7) : 3276.7;
  ['customW','customH'].forEach(function(id) {
    var el = document.getElementById(id);
    if (el) { el.min = min; el.max = max; el.step = pxMode ? '1' : 'any'; }
  });
}
function onPaperUnitChange() {
  var toPx = getPaperUnit() === 'px';
  var wEl = document.getElementById('customW');
  var hEl = document.getElementById('customH');
  var size = getCustomPaperMm(!toPx);
  customPaperMm = toPx ? size : null;
  if (size.w > 0) wEl.value = toPx ? paperMmToPx(size.w) : size.w;
  if (size.h > 0) hEl.value = toPx ? paperMmToPx(size.h) : size.h;
  syncPaperUnitUI();
  renderPaperOptions();
  updatePreview();
}
function onPaperChange() {
  var ps = document.getElementById('paperSize').value;
  var p = PAPER[ps];
  // 证件照/证件预设一律纵向，避免 25×35mm 被横向摆成 35×25mm
  if (ps === 'voucher') document.getElementById('orientation').value = 'landscape';
  if (p && p.name) {
    var orEl = document.getElementById('orientation');
    if (orEl.value !== 'portrait') { orEl.value = 'portrait'; syncLayoutHighlight(); }
  }
  var preset = savedPaper(ps);
  if (preset) document.getElementById('orientation').value = preset.w > preset.h ? 'landscape' : 'portrait';
  document.getElementById('customPaperRow').style.display = ps === 'custom' ? 'flex' : 'none';
  syncPaperPresetActions(ps);
  var wasGrouped = !document.getElementById('autoGroupWorkspace').hidden;
  if (S.files.length && wasGrouped !== isAutoGroupsActive()) {
    setSelectedSlot(-1);
    renderInvoiceGroups();
    renderFileList();
  }
  if (ps === 'custom') onCustomPaperChange();
  else { updatePreview(); syncLayoutHighlight(); }
}

// =====================================================
// 相纸模式（issue #55）：按证件照实际尺寸在相纸上整版排列
// =====================================================
function getPhotoSizeMm() {
  var id = document.getElementById('photoSize').value;
  if (id === 'custom') {
    var w = parseFloat(document.getElementById('photoCustomW').value) || 25;
    var h = parseFloat(document.getElementById('photoCustomH').value) || 35;
    return { w: Math.max(1, w), h: Math.max(1, h) };
  }
  var p = PAPER[id] || PAPER.photo1;
  return { w: p.w, h: p.h };
}
function syncPhotoModeUI() {
  var on = !!S.feat.photoMode;
  var opts = document.getElementById('photoModeOpts');
  if (opts) opts.style.display = on ? 'block' : 'none';
  var btn = document.getElementById('togglePhotoMode');
  if (btn) btn.classList.toggle('on', on);
  var ps = document.getElementById('photoSize');
  var customRow = document.getElementById('photoCustomRow');
  if (customRow && ps) customRow.style.display = ps.value === 'custom' ? 'flex' : 'none';
  var hint = document.getElementById('photoModeHint');
  if (hint) {
    if (!on) {
      hint.textContent = '';
    } else {
      var s = getSettings();
      var g = getPhotoGrid(s);
      var count = g.cols * g.rows;
      var warn = (g.w > s.paperW || g.h > s.paperH) ? '；照片大于纸张，可能被裁切' : '';
      var clamped = (s.photoCols > g.cols || s.photoRows > g.rows) ? '；手动行列超出纸张，已按上限收敛' : '';
      hint.textContent = '单张 ' + g.w + '×' + g.h + 'mm · 每页 ' + g.cols + '×' + g.rows + ' = ' + count + ' 张；自动居中排列，页脚 / 页码 / 日期 / 水印 / 白边裁剪不生效' + clamped + warn;
    }
  }
  if (on) renderPhotoCountPresets();
  syncReimburseUI(); // 同步新版式模式的控件置灰状态（含相纸/报销单）
}
function onPhotoOptChange() {
  syncPhotoModeUI();
  updatePreview();
}
// 按目标张数寻找能放下的最顺眼排列（列×行），找不到返回 null
function findPhotoCountGrid(s, n) {
  var w = Math.max(1, parseFloat(s.photoW) || 25);
  var h = Math.max(1, parseFloat(s.photoH) || 35);
  var gap = Math.max(0, parseFloat(s.photoGap) || 0);
  var pw = s.paperW, ph = s.paperH;
  var best = null;
  for (var c = 1; c <= n; c++) {
    if (n % c !== 0) continue;
    var r = n / c;
    var gw = c * w + (c - 1) * gap;
    var gh = r * h + (r - 1) * gap;
    if (gw > pw + 1e-6 || gh > ph + 1e-6) continue;
    var score = Math.abs(gw / gh - pw / ph);
    if (!best || score < best.score) best = { cols: c, rows: r, score: score };
  }
  return best;
}
function renderPhotoCountPresets() {
  var box = document.getElementById('photoCountPresets');
  if (!box) return;
  var s = getSettings();
  var curC = parseInt(s.photoCols) || 0, curR = parseInt(s.photoRows) || 0;
  var counts = [0, 4, 6, 8, 9, 12, 16];
  box.innerHTML = counts.map(function(n) {
    var active = n === 0 ? (curC === 0 && curR === 0) : (curC * curR === n);
    var fit = n === 0 || !!findPhotoCountGrid(s, n);
    var title = n === 0 ? '自动铺满' : (fit ? ('每页 ' + n + ' 张') : ('当前纸张放不下 ' + n + ' 张，可减小间距/留边'));
    return '<button class="btn btn-sm' + (active ? ' btn-primary' : '') + '" ' + (fit ? '' : 'disabled') +
      ' onclick="setPhotoCount(' + n + ')" title="' + title + '">' + (n === 0 ? '自动' : n) + '</button>';
  }).join('');
}
function setPhotoCount(n) {
  var s = getSettings();
  if (n === 0) {
    document.getElementById('photoCols').value = 0;
    document.getElementById('photoRows').value = 0;
  } else {
    var grid = findPhotoCountGrid(s, n);
    if (!grid) { toast('当前纸张放不下 ' + n + ' 张，可减小间距 / 留边或换相纸'); return; }
    document.getElementById('photoCols').value = grid.cols;
    document.getElementById('photoRows').value = grid.rows;
  }
  onPhotoOptChange();
}
function togglePhotoMode(btn) {
  S.feat.photoMode = !S.feat.photoMode;
  if (S.feat.photoMode) {
    // 报销单 / 粘贴单 / 相纸 三种版式模式互斥
    if (S.feat.reimburse) {
      S.feat.reimburse = false;
      document.getElementById('toggleReimburse').classList.remove('on');
    }
    if (S.feat.pasteMode) {
      S.feat.pasteMode = false;
      document.getElementById('togglePasteMode').classList.remove('on');
      document.getElementById('pasteOpts').style.display = 'none';
    }
    // 相纸模式不做白边裁剪：同步关掉功能开关（getSettings 里也会强制 false）
    if (S.feat.trimWhite) {
      S.feat.trimWhite = false;
      document.getElementById('toggleTrimWhite').classList.remove('on');
      document.getElementById('trimPadOpts').style.display = 'none';
    }
    // 照片必须按原比例完整显示，且不能侧放
    document.getElementById('fitMode').value = 'fit';
    document.getElementById('customScaleRow').style.display = 'none';
    document.getElementById('globalRotation').value = '0';
  }
  syncPhotoModeUI();
  saveSettings();
  updatePreview();
}
function onFitChange() {
  var isCustom = document.getElementById('fitMode').value === 'custom';
  document.getElementById('customScaleRow').style.display = isCustom ? 'flex' : 'none';
  updatePreview();
}
function setMP(t, b, l, r) {
  [['marginTop', 'marginTopN', t], ['marginBottom', 'marginBottomN', b], ['marginLeft', 'marginLeftN', l], ['marginRight', 'marginRightN', r]].forEach(function(arr) {
    document.getElementById(arr[0]).value = arr[2]; document.getElementById(arr[1]).value = arr[2];
  });
  updatePreview();
}
function changeCopies(d) { var e = document.getElementById('copies'); e.value = Math.max(1, Math.min(99, parseInt(e.value) + d)); updatePreview(); }

// Trim whitespace — now delegates to Rust backend (10-50x faster)
/** 批量加载结束后：若「裁剪白边」已开启（开关跨会话记忆），自动补裁剪 */
function maybeAutoTrim() {
  if (S.feat.trimWhite) processTrim();
}

async function processTrim() {
  if (!isTauri || !invoke) {
    toast('裁剪需要桌面版');
    return;
  }
  var targets = [];
  for (var i = 0; i < S.files.length; i++) {
    var f = S.files[i];
    if (f.previewUrl && !f.trimmedUrl) targets.push(f);
  }
  // 无可裁剪项（已全部裁过 / 无图片）：直接返回，不发空批次 IPC，也不闪 loading
  if (!targets.length) return;
  showLoading('裁剪白边...');
  try {
    // 一次 IPC 批量裁剪（Rust 内 rayon 并行），替代逐张串行 invoke：
    // 每张一次的往返 + 全量 base64 传输曾是加载完成后最大的一段串行等待
    var results = await invoke('trim_images_batch', {
      dataUrls: targets.map(function(t) { return t.previewUrl; }),
      pad: getTrimPad()
    });
    for (var j = 0; j < targets.length; j++) {
      var t = targets[j];
      var trimmed = results && results[j];
      if (!trimmed || !trimmed.dataUrl) continue;
      t.trimmedUrl = trimmed.dataUrl;
      var tb = trimmed.trimBox;
      t.trimmedBox = (tb && tb[2] > 0 && tb[3] > 0) ? { x: tb[0], y: tb[1], w: tb[2], h: tb[3] } : null;
      t.trimmedW = t.trimmedBox ? t.trimmedBox.w : 0;
      t.trimmedH = t.trimmedBox ? t.trimmedBox.h : 0;
    }
    hideLoading();
    updatePreview();
    toast('裁剪完成');
  } catch (err) {
    hideLoading();
    console.error('[Trim] 裁剪失败:', err);
    toast('裁剪失败: ' + String(err));
  }
}

// Auto-calculate footer margin based on line count
// Must be >= actual text height (3mm bottom + lineCount * 5mm line height)
function _autoFooterMargin() {
  var lineCount = (S.feat.pageNum || S.feat.printDate ? 1 : 0) + (S.feat.footer ? 1 : 0);
  return 3 + lineCount * 5; // matches text layout: 3mm bottom padding + 5mm per line
}

// =====================================================
// Get settings
// =====================================================
function getBaseSettings() {
  var ps = document.getElementById('paperSize').value;
  var paper = getPaperDimensions();
  var pw = paper.w, ph = paper.h;
  var photoMode = !!S.feat.photoMode;
  var photoSize = getPhotoSizeMm();
  return {
    paperW: pw, paperH: ph, customPaper: ps === 'custom' || ps === 'voucher' || !!savedPaper(ps), cols: S.layout.cols, rows: S.layout.rows,
    reimburseMode: !!S.feat.reimburse,
    reimburseHeight: parseFloat(document.getElementById('reimburseHeight').value) || 120,
    // 报销单发票水平对齐：left / center / right（纵向始终贴段顶）
    reimburseAlign: document.getElementById('reimburseAlign').value || 'left',
    marginTop: parseFloat(document.getElementById('marginTop').value),
    marginBottom: parseFloat(document.getElementById('marginBottom').value),
    marginLeft: parseFloat(document.getElementById('marginLeft').value),
    marginRight: parseFloat(document.getElementById('marginRight').value),
    gapH: parseFloat(document.getElementById('gapH').value),
    gapV: parseFloat(document.getElementById('gapV').value),
    fitMode: document.getElementById('fitMode').value,
    customScale: parseFloat(document.getElementById('customScale').value) / 100,
    colorMode: document.getElementById('colorMode').value,
    globalRotation: document.getElementById('globalRotation').value,
    // 清晰度优化（issue #39）：自动增强开关与参数（threshold 无 UI，Rust 用默认 8）
    // enhanceMinDpi 现仅用于「检查清晰度」的 ⚠ 提示阈值，不再筛选要增强的图片（issue #52）
    autoEnhance: !!S.feat.autoEnhance,
    enhanceMinDpi: parseFloat(document.getElementById('enhanceMinDpi').value) || 250,
    enhanceGamma: parseFloat(document.getElementById('enhanceGamma').value) || null,
    enhanceAmount: parseFloat(document.getElementById('enhanceAmount').value) || null,
    enhanceQuality: parseFloat(document.getElementById('enhanceQuality').value) || null,
    // 粘贴单模式：独立边距 + 装订线 + 签字栏参数
    pasteMode: !!S.feat.pasteMode,
    pasteTop: parseFloat(document.getElementById('pasteTop').value) || 20.8,
    pasteBottom: parseFloat(document.getElementById('pasteBottom').value) || 4.1,
    pasteLeft: parseFloat(document.getElementById('pasteLeft').value) || 4.1,
    pasteRight: parseFloat(document.getElementById('pasteRight').value) || 4.1,
    pasteBindLine: S.feat.pasteBindLine,
    pasteBindText: document.getElementById('pasteBindText').value,
    pasteBindSize: parseFloat(document.getElementById('pasteBindSize').value) || 4,
    pasteShowSig: S.feat.pasteShowSig,
    pasteSigCols: document.getElementById('pasteSigCols').value,
    pasteSigWidth: parseFloat(document.getElementById('pasteSigWidth').value) || 80,
    pasteSigRowH: parseFloat(document.getElementById('pasteSigRowH').value) || 8,
    pasteSigBodyH: parseFloat(document.getElementById('pasteSigBodyH').value) || 14,
    pasteSigGap: parseFloat(document.getElementById('pasteSigGap').value) || 2,
    // 相纸模式：按证件照实际尺寸整版排列，忽略普通行列 / 边距 / 间距
    photoMode: photoMode,
    photoW: photoSize.w, photoH: photoSize.h,
    photoGap: parseFloat(document.getElementById('photoGap').value) || 0,
    photoMargin: parseFloat(document.getElementById('photoMargin').value) || 0,
    photoCols: parseInt(document.getElementById('photoCols').value) || 0,
    photoRows: parseInt(document.getElementById('photoRows').value) || 0,
    cutline: S.feat.cutline, number: S.feat.number, border: S.feat.border,
    borderWidth: 1, borderColor: '#000000', trimWhite: photoMode ? false : S.feat.trimWhite,
    trimPad: getTrimPad(),
    copyBadge: S.feat.copyBadge,
    watermark: photoMode ? false : S.feat.watermark,
    watermarkText: document.getElementById('wmText').value,
    watermarkOpacity: parseFloat(document.getElementById('wmOpacity').value) / 100,
    watermarkColor: document.getElementById('wmColor').value,
    watermarkAngle: parseFloat(document.getElementById('wmAngle').value),
    watermarkSize: parseFloat(document.getElementById('wmSize').value),
    pageNum: photoMode ? false : (S.feat.pageNum && !S.feat.pasteMode), printDate: photoMode ? false : (S.feat.printDate && !S.feat.pasteMode),
    // 粘贴单是一张表单，页码/日期/自定义页脚会与装订线/签字栏打架，本模式下停用
    //（与魔改版语义一致；Rust 端 slot_size_mm 对 paste 不叠加页脚扣除）
    footerText: !photoMode && S.feat.footer && !S.feat.pasteMode ? document.getElementById('footerText').value : '',
    footerMargin: !photoMode && !S.feat.pasteMode && (S.feat.pageNum || S.feat.printDate || S.feat.footer) ? (S.feat.customFM ? parseFloat(document.getElementById('footerMargin').value) || 0 : _autoFooterMargin()) : 0,
    customFm: S.feat.customFM,
    // 老打印机兼容模式（issue #46）：生成后整页栅格化为位图 PDF，进缓存比较（切换即失效）
    compatFlat: !!S.feat.compatFlat,
    copies: parseInt(document.getElementById('copies').value) || 1,
    collate: S.feat.collate, duplex: S.feat.duplex,
    printerName: document.getElementById('printerSel').value || null
  };
}

function getSettings() {
  var base = getBaseSettings();
  if (typeof getActiveGroupSettings === 'function') {
    var groupSettings = getActiveGroupSettings(base);
    if (groupSettings) return groupSettings;
  }
  return base;
}

// Get checked files WITHOUT copies expansion (for summary table, etc.)
function getCheckedFiles() {
  return S.files.filter(function(f) { return f.checked && !f._loading; });
}

function markFilesAsPrinted(files) {
  files.forEach(function(f) {
    if (f._placeholder) return;
    f._printed = true;
    var key = f._filePath || f._pdfPath;
    if (key) _printedMap[key] = true;
  });
  saveSettings();
  renderFileList();
}

function getActiveFiles() {
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive()) {
    // 通用保存、打印重试和槽位编辑只读取单一纸组；混纸页只供下面的预览器使用。
    return isGroupOverview() ? [] : getActiveGroupCheckedFiles();
  }
  // 占位对象（_placeholder）虽未勾选，也参与排版占槽位（版面留白）
  var files = S.files.filter(function(f) { return (f.checked || f._placeholder) && !f._loading && !f._xmlInvoice; });
  if (document.getElementById('pageOrder').value === 'reverse') files = files.slice().reverse();
  var exp = [];
  files.forEach(function(f) { for (var c = 0; c < Math.max(1, f.copies); c++) exp.push(f); });
  return exp;
}

function buildPages(files, settings) {
  var perPage = getPerPage(settings);
  var pages = [];
  for (var i = 0; i < files.length; i += perPage) pages.push(files.slice(i, i + perPage));
  return pages;
}

// =====================================================
// Preview & Navigation
// =====================================================
var _saveTimer = null;
var _importingSettings = false; // 导入写入后到 reload 之间禁止自动保存，防止内存旧配置覆盖刚导入的内容
var _restoringSettings = false; // 启动恢复期禁止回写，防止空 DOM / 空 S.files 快照覆盖已恢复的文件级记忆
var _restoringFileList = false; // 文件列表恢复期：S.files 尚未完整，期间禁止落盘快照
var _restoreSavePending = false; // 恢复期内被拦截的保存请求，解锁后补一次，避免吞掉启动瞬间的操作
function saveSettings() {
  syncPrintFailure();
  if (_importingSettings) return;
  if (_restoringSettings || _restoringFileList) { _restoreSavePending = true; return; }
  try { localStorage.setItem('ticketchan-settings', JSON.stringify(collectSettings())); } catch(e) {}
}
var currentOverview = [];
var previewObserver;
function updatePreview() {
  scheduleInvoiceGroups();
  if (_saveTimer) clearTimeout(_saveTimer);
  _saveTimer = setTimeout(saveSettings, 500);
  var inAutoGroup = typeof isAutoGroupsActive === 'function' && isAutoGroupsActive();
  var files = inAutoGroup ? getActiveGroupCheckedFiles() : getActiveFiles(); // 先确定有效组，再判断待确认/总览，避免用上一个组的状态绘制。
  var inPendingGroup = inAutoGroup && isActiveGroupPending();
  var overview = inAutoGroup && isGroupOverview();
  currentOverview = overview ? overviewSheets(files, getBaseSettings()) : [];
  // 分组栏在下一帧才展开；舞台从隐藏恢复、尺寸变化时按最终可用高度重算。
  if (!previewObserver && typeof ResizeObserver !== 'undefined') {
    var stage = document.getElementById('previewWrap');
    previewObserver = new ResizeObserver(function() {
      if (stage.clientWidth > 40 && stage.clientHeight > 40 && S.viewZoom === 0 && isAutoGroupsActive()) {
        updatePreview();
      }
    });
    previewObserver.observe(stage);
  }
  var checkedList = S.files.filter(function(f) { return f.checked; });
  var totalCopies = checkedList.reduce(function(sum, f) { return sum + Math.max(1, f.copies || 1); }, 0);
  document.getElementById('stFiles').textContent = checkedList.length + ' 张' + (totalCopies > checkedList.length ? '（共 ' + totalCopies + ' 份）' : '');
  var settings = getSettings();
  syncWatermarkOutputHint(settings);
  var stLayoutText;
  if (inAutoGroup) {
    stLayoutText = overview ? '按组排版' : inPendingGroup ? '待确认' : (settings.rows + '\u00D7' + settings.cols);
  } else if (S.feat.photoMode) {
    syncPhotoModeUI();
    var _pg = getPhotoGrid(settings);
    stLayoutText = '\u76f8\u7eb8 ' + _pg.cols + '\u00D7' + _pg.rows;
  } else {
    stLayoutText = S.feat.reimburse ? '\u62a5\u9500\u5355' : (S.layout.rows + '\u00D7' + S.layout.cols);
  }
  document.getElementById('stLayout').textContent = stLayoutText;
  var ps = document.getElementById('paperSize').value;
  if (ps === 'custom') syncCustomPaperFields();
  var invalidPaper = !inAutoGroup && ps === 'custom' && !hasValidCustomPaper();
  syncPrintFailure();
  var paperDirection, paperType, dimensions;
  if (inAutoGroup) {
    if (overview) {
      paperType = '全部纸型';
      dimensions = '分组预览';
      paperDirection = '';
      document.getElementById('stPaper').textContent = paperType;
    } else if (inPendingGroup) {
      paperType = '待确认';
      dimensions = '请在左侧分配纸型';
      paperDirection = '';
      document.getElementById('stPaper').textContent = '待确认';
    } else {
      var groupPaperKey = outputPaperOverrides.get(activeInvoiceGroup) || activeInvoiceGroup;
      var groupPaperSpec = resolveGroupPaperSpec(activeInvoiceGroup, groupPaperKey);
      paperType = groupPaperSpec ? groupPaperSpec.label : 'A4';
      dimensions = settings.paperW + ' × ' + settings.paperH + ' mm';
      paperDirection = settings.paperW > settings.paperH ? '横向' : '纵向';
      document.getElementById('stPaper').textContent = groupPaperKey === 'custom'
        ? (paperType + ' ' + settings.paperW + '\u00D7' + settings.paperH)
        : paperType;
    }
  } else {
    paperDirection = document.getElementById('orientation').value === 'landscape' ? '横向' : '纵向';
    document.getElementById('stPaper').textContent = (invalidPaper ? '纸张尺寸无效' : paperDisplayLabel(ps)) + ' ' + paperDirection.charAt(0);
    paperType = savedPaper(ps)?.name || PAPER_STANDARD_NAMES[ps] || (ps === 'custom' ? '自定义' : (PAPER[ps] && PAPER[ps].name) || ps);
    dimensions = invalidPaper ? '请检查纸张宽高' : settings.paperW + ' × ' + settings.paperH + ' mm';
  }
  document.getElementById('previewPaperType').textContent = paperType;
  document.getElementById('previewPaper').textContent = dimensions;
  document.getElementById('previewPaperDirection').textContent = paperDirection;
  document.getElementById('paperSettingsValue').textContent = [paperType, dimensions, paperDirection].filter(Boolean).join(' · ');
  document.getElementById('pageLayoutValue').textContent = settings.pasteMode ? '粘贴单 · ' + stLayoutText : stLayoutText;
  document.getElementById('spacingValue').textContent = settings.photoMode ? '随相纸布局' : settings.pasteMode ? '随粘贴单布局' :
    '边距 ' + [settings.marginTop, settings.marginBottom, settings.marginLeft, settings.marginRight].join('/') +
    ' · 间距 ' + [settings.gapH, settings.gapV].join('/') + ' mm';
  var fitMode = document.getElementById('fitMode');
  var rotation = document.getElementById('globalRotation');
  var output = [
    fitMode.value === 'custom' ? Math.round(settings.customScale * 100) + '%' : (fitMode.selectedOptions[0]?.text || '自适应'),
    rotation.selectedOptions[0]?.text || '不旋转',
  ];
  if (settings.watermark) output.push('水印');
  document.getElementById('outputValue').textContent = output.join(' · ');
  document.querySelectorAll('.go, .ql-btn:not(.ql-custom)').forEach(function(button) {
    button.setAttribute('aria-pressed', button.classList.contains('active'));
  });
  updatePrintBtn();

  var hasFiles = S.files.some(function(f) { return !f._placeholder; });
  var offerImportInPreview = !files.length && !hasFiles && !invalidPaper;
  document.getElementById('emptyAddBtn').hidden = !offerImportInPreview;
  document.getElementById('addBtn').hidden = offerImportInPreview;

  if (inPendingGroup) {
    setSlotSelection(-1, []);
    document.getElementById('emptyState').style.display = 'none';
    document.getElementById('previewPages').style.display = 'block';
    document.getElementById('previewPages').innerHTML = renderPendingPreviewHtml();
    document.getElementById('pageNav').style.display = 'none';
    document.getElementById('pageInfo').textContent = '\u2014 / \u2014';
    document.getElementById('prevBtn').disabled = true;
    document.getElementById('nextBtn').disabled = true;
    document.getElementById('stPages').textContent = '0 页';
    syncPreviewModeButtons();
    return;
  }

  if (!files.length || invalidPaper) {
    document.getElementById('emptyTitle').textContent = invalidPaper ? '纸张尺寸无效' : hasFiles ? '暂无可排版票面' : '添加本批票据';
    document.getElementById('emptyHint').textContent = invalidPaper ? '请输入该单位允许范围内的宽度和高度。' : hasFiles
      ? '在左侧勾选有版式的票据。'
      : '拖入票据，或选择 PDF、OFD、XML、JPG、PNG、BMP 文件。';
    document.getElementById('emptyState').style.display = 'flex';
    document.getElementById('previewPages').style.display = 'none';
    document.getElementById('pageNav').style.display = 'none';
    document.getElementById('pageInfo').textContent = '\u2014 / \u2014';
    document.getElementById('prevBtn').disabled = true; document.getElementById('nextBtn').disabled = true;
    document.getElementById('stPages').textContent = '0 页'; return;
  }
  // 多选只保留当前版式下真实存在的槽位；每页槽数变少时清掉越界索引（issue #64）
  var _perPageNow = getPerPage(settings);
  if (S.selectedSlot >= _perPageNow) {
    setSlotSelection(-1, []);
  } else {
    S.extraSlots = S.extraSlots.filter(function(i) { return i >= 0 && i < _perPageNow; });
  }
  if (overview) setSlotSelection(-1, []);
  var pages = overview ? currentOverview.map(function(item) { return item.files; }) : buildPages(files, settings);
  S.totalPages = pages.length;
  var _prevPage = S.currentPage;
  S.currentPage = Math.max(0, Math.min(S.currentPage, pages.length - 1));
  if (inAutoGroup && activeInvoiceGroup) groupCurrentPages.set(activeInvoiceGroup, S.currentPage);
  if (S.currentPage !== _prevPage) setSlotSelection(-1, []);
  document.getElementById('stPages').textContent = pages.length + ' 页';
  if (S.previewViewMode === 'all') {
    var wrap = document.getElementById('previewWrap');
    document.getElementById('previewPages').style.display = 'block';
    document.getElementById('emptyState').style.display = 'none';
    document.getElementById('previewPages').innerHTML = buildAllPagesGridHtml(
      pages, settings, S.currentPage, wrap ? wrap.clientWidth : 720, 'selectAllPreviewPage', null, overview ? currentOverview : null
    );
    fillPreviewWatermarks(document.getElementById('previewPages'), settings, overview ? currentOverview : null);
    document.getElementById('pageInfo').textContent = '共 ' + pages.length + ' 页';
    document.getElementById('prevBtn').disabled = true;
    document.getElementById('nextBtn').disabled = true;
    document.getElementById('pageNav').style.display = 'flex';
    document.getElementById('pageDots').innerHTML = '';
    setSlotSelection(-1, []);
  } else {
    document.getElementById('pageNav').style.display = 'flex';
    var entry = currentOverview[S.currentPage];
    renderPage(pages[S.currentPage], S.currentPage, pages.length, entry ? entry.settings : settings, entry && entry.label);
    updatePageDots(pages.length);
  }
  syncPreviewModeButtons();
  syncActiveFileFromPage();
  if (typeof updateAdjPanel === 'function') updateAdjPanel();
}

function syncPreviewModeButtons() {
  var isAll = S.previewViewMode === 'all';
  var singleBtn = document.getElementById('previewModeSingleBtn');
  var allBtn = document.getElementById('previewModeAllBtn');
  if (singleBtn) {
    singleBtn.classList.toggle('active', !isAll);
    singleBtn.setAttribute('aria-pressed', String(!isAll));
  }
  if (allBtn) {
    allBtn.classList.toggle('active', isAll);
    allBtn.setAttribute('aria-pressed', String(isAll));
  }
}

function setPreviewViewMode(mode) {
  var next = mode === 'all' ? 'all' : 'single';
  if (S.previewViewMode === next) return;
  S.previewViewMode = next;
  syncPreviewModeButtons();
  updatePreview();
}

function focusAllPreviewPage(pi) {
  S.currentPage = Math.max(0, Math.min(pi, Math.max(0, S.totalPages - 1)));
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive() && activeInvoiceGroup) {
    groupCurrentPages.set(activeInvoiceGroup, S.currentPage);
  }
  document.querySelectorAll('#previewPages .preview-grid-card').forEach(function(card) {
    card.classList.toggle('active-page', Number(card.dataset.previewPage) === S.currentPage);
  });
  syncActiveFileFromPage();
}

function selectAllPreviewPage(pi) {
  S.currentPage = Math.max(0, Math.min(pi, Math.max(0, S.totalPages - 1)));
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive() && activeInvoiceGroup) {
    groupCurrentPages.set(activeInvoiceGroup, S.currentPage);
  }
  S.previewViewMode = 'single';
  setSelectedSlot(-1);
  syncPreviewModeButtons();
  updatePreview();
}

function updatePageDots(t) {
  var d = document.getElementById('pageDots');
  if (t <= 1) { d.innerHTML = ''; return; }
  var MAX_DOTS = 9;
  if (t <= MAX_DOTS) {
    // All pages fit — show every dot
    d.innerHTML = Array.from({ length: t }, function(_, i) {
      return '<div class="page-dot ' + (i === S.currentPage ? 'active' : '') + '" onclick="gotoPage(' + i + ')"></div>';
    }).join('');
  } else {
    // Sliding window: show dots around current page with ellipsis indicators
    var cur = S.currentPage;
    var half = Math.floor((MAX_DOTS - 2) / 2); // dots on each side of center (reserve 2 for ellipsis)
    var start = Math.max(1, cur - half);
    var end = Math.min(t - 2, start + MAX_DOTS - 3);
    start = Math.max(1, end - (MAX_DOTS - 3));
    var html = '<div class="page-dot ' + (cur === 0 ? 'active' : '') + '" onclick="gotoPage(0)"></div>';
    if (start > 1) html += '<div class="page-dot ellipsis" title="更多页">···</div>';
    for (var i = start; i <= end; i++) {
      html += '<div class="page-dot ' + (i === cur ? 'active' : '') + '" onclick="gotoPage(' + i + ')"></div>';
    }
    if (end < t - 2) html += '<div class="page-dot ellipsis" title="更多页">···</div>';
    html += '<div class="page-dot ' + (cur === t - 1 ? 'active' : '') + '" onclick="gotoPage(' + (t - 1) + ')"></div>';
    d.innerHTML = html;
  }
}
function prevPage() {
  if (S.currentPage > 0) {
    S.currentPage--;
    if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive() && activeInvoiceGroup) {
      groupCurrentPages.set(activeInvoiceGroup, S.currentPage);
    }
    setSelectedSlot(-1);
    updatePreview();
  }
}
function nextPage() {
  if (S.currentPage < S.totalPages - 1) {
    S.currentPage++;
    if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive() && activeInvoiceGroup) {
      groupCurrentPages.set(activeInvoiceGroup, S.currentPage);
    }
    setSelectedSlot(-1);
    updatePreview();
  }
}
function gotoPage(i) {
  S.currentPage = i;
  if (typeof isAutoGroupsActive === 'function' && isAutoGroupsActive() && activeInvoiceGroup) {
    groupCurrentPages.set(activeInvoiceGroup, S.currentPage);
  }
  setSelectedSlot(-1);
  updatePreview();
}
function getFitZoom() {
  var wrap = document.getElementById('previewWrap');
  if (!wrap) return 100;
  var settings = getSettings();
  var pw = settings.paperW, ph = settings.paperH;
  var fitScale = Math.min((wrap.clientWidth - 40) / (pw * MM2PX), (wrap.clientHeight - 40) / (ph * MM2PX), 1.2);
  return Math.round(fitScale * 100);
}
function updateZoomDisplay() {
  var select = document.getElementById('zoomSelect');
  var value = S.viewZoom === 0 ? 'fit' : String(S.viewZoom);
  select.value = value;
  if (select.selectedIndex === -1) {
    document.getElementById('customZoomOption').textContent = value + '%';
    select.value = '';
  }
}
function changeZoom(d) {
  var cur = S.viewZoom === 0 ? getFitZoom() : S.viewZoom;
  var newVal = Math.max(10, Math.min(500, cur + d));
  if (newVal === cur) return;
  S.viewZoom = newVal;
  updateZoomDisplay();
  updatePreview();
}
function setZoom(v) {
  if (v === 'fit' || v === 0) { S.viewZoom = 0; }
  else { S.viewZoom = Math.max(10, Math.min(500, parseInt(v) || 100)); }
  updateZoomDisplay();
  updatePreview();
}
document.addEventListener('click', function(e) {
  ['copyMenu', 'sortMenu'].forEach(function(id) {
    if (!document.getElementById(id).parentElement.contains(e.target)) setListMenuOpen(id, false);
  });
  var xm = document.getElementById('ctxMenu');
  if (xm && !xm.classList.contains('hidden') && !e.target.closest('#ctxMenu')) xm.classList.add('hidden');
  if (!e.target.closest('#slotCopyMenu') && !e.target.closest('#slotCopiesBtn')) closeSlotCopyMenu();
});
function updatePrintBtn() {
  var invalidPaper = document.getElementById('paperSize').value === 'custom' && !hasValidCustomPaper();
  document.getElementById('printBtn').disabled = invalidPaper || !S.files.some(function(file) {
    return file.checked && !file._loading && !file._placeholder && !file._xmlInvoice;
  });
}
function updateSummaryBtn() { var btn = document.getElementById('summaryBtn'); if (btn) btn.disabled = !S.files.some(function(f) { return f.checked; }); }

// =====================================================
// Save settings & Preferences
// =====================================================
function collectPaperSettings() {
  return {
    paperSize: document.getElementById('paperSize').value,
    paperUnit: document.getElementById('paperUnit').value,
    orientation: document.getElementById('orientation').value,
    customPaperAxes: 'width-height',
    customW: document.getElementById('customW').value,
    customH: document.getElementById('customH').value,
    customPaperMm: getPaperUnit() === 'px' && hasValidCustomPaper() ? getCustomPaperMm() : undefined,
    savedPapers: savedPapers
  };
}

// 汇总当前全部持久化配置 — saveSettings 与「导出设置」共用同一份数据。
function collectSettings() {
  var o = {
    layout: { cols: S.layout.cols, rows: S.layout.rows },
    ...collectPaperSettings(),
    marginTop: document.getElementById('marginTop').value,
    marginBottom: document.getElementById('marginBottom').value,
    marginLeft: document.getElementById('marginLeft').value,
    marginRight: document.getElementById('marginRight').value,
    gapH: document.getElementById('gapH').value,
    gapV: document.getElementById('gapV').value,
    fitMode: document.getElementById('fitMode').value,
    customScale: document.getElementById('customScale').value,
    globalRotation: document.getElementById('globalRotation').value,
    copies: document.getElementById('copies').value,
    colorMode: document.getElementById('colorMode').value,
    pageOrder: document.getElementById('pageOrder').value,
    printMode: document.getElementById('printMode').value,
    printerName: document.getElementById('printerSel').value || (typeof _savedPrinterName === 'string' && _savedPrinterName) || null,
    feat: {}
  };
  var featKeys = ['cutline','number','border','trimWhite','watermark','collate','duplex','pageNum','printDate','footer','autoOpenPdf','customFM','slotAdjMemory','fileListMemory','autoDedup','reimburse','copyBadge','autoEnhance','compatFlat','pasteMode','pasteBindLine','pasteShowSig','photoMode'];
  featKeys.forEach(function(k) { o.feat[k] = S.feat[k]; });
  o.reimburseHeight = document.getElementById('reimburseHeight').value;
  o.reimburseAlign = document.getElementById('reimburseAlign').value;
  o.trimPad = getTrimPad();
  o.quickLayouts = cloneQuickLayouts(S.quickLayouts);
  o.quickLayoutMax = normalizeQuickLayoutMax(S.quickLayoutMax);
  o.fileView = S.fileView;
  o.filterCollapsed = S.filterCollapsed;
  o.viewZoom = S.viewZoom;
  // Save per-file slot adjustments when memory is enabled.
  // 以已恢复的内存 Map 打底再用当前文件覆盖：启动时 S.files 可能还没恢复，
  // 直接重建会把上次记住的调整写成空表。
  if (S.feat.slotAdjMemory) {
    var adjMap = {};
    var savedAdj = S._fileAdjMap || {};
    Object.keys(savedAdj).forEach(function(k) { adjMap[k] = savedAdj[k]; });
    S.files.forEach(function(f) {
      if (f.name && (f.slotScale !== undefined || f.slotOffsetX !== undefined || f.slotOffsetY !== undefined)) {
        adjMap[f.name] = {
          scale: f.slotScale || 1,
          offX: f.slotOffsetX || 0,
          offY: f.slotOffsetY || 0
        };
      }
    });
    if (Object.keys(adjMap).length > 0) {
      o.fileAdjustments = adjMap;
    }
  }
  // Always save watermark/footer values so they survive feature toggles
  o.wmText = document.getElementById('wmText').value;
  o.wmOpacity = document.getElementById('wmOpacity').value;
  o.wmColor = document.getElementById('wmColor').value;
  o.wmAngle = document.getElementById('wmAngle').value;
  o.wmSize = document.getElementById('wmSize').value;
  o.footerText = document.getElementById('footerText').value;
  o.footerMargin = document.getElementById('footerMargin').value;
  // 清晰度优化参数（始终保存，开关关闭时保留用户设置）
  o.enhanceMinDpi = document.getElementById('enhanceMinDpi').value;
  o.enhanceGamma = document.getElementById('enhanceGamma').value;
  o.enhanceAmount = document.getElementById('enhanceAmount').value;
  o.enhanceQuality = document.getElementById('enhanceQuality').value;
  // 粘贴单参数（始终保存）
  o.pasteTop = document.getElementById('pasteTop').value;
  o.pasteBottom = document.getElementById('pasteBottom').value;
  o.pasteLeft = document.getElementById('pasteLeft').value;
  o.pasteRight = document.getElementById('pasteRight').value;
  o.pasteBindText = document.getElementById('pasteBindText').value;
  o.pasteBindSize = document.getElementById('pasteBindSize').value;
  o.pasteSigCols = document.getElementById('pasteSigCols').value;
  o.pasteSigWidth = document.getElementById('pasteSigWidth').value;
  o.pasteSigRowH = document.getElementById('pasteSigRowH').value;
  o.pasteSigBodyH = document.getElementById('pasteSigBodyH').value;
  o.pasteSigGap = document.getElementById('pasteSigGap').value;
  // 相纸模式参数（始终保存，模式关闭时保留用户设置）
  o.photoSize = document.getElementById('photoSize').value;
  o.photoCustomW = document.getElementById('photoCustomW').value;
  o.photoCustomH = document.getElementById('photoCustomH').value;
  o.photoGap = document.getElementById('photoGap').value;
  o.photoMargin = document.getElementById('photoMargin').value;
  o.photoCols = document.getElementById('photoCols').value;
  o.photoRows = document.getElementById('photoRows').value;
  if (_summaryActiveCols && _summaryActiveCols.length > 0) {
    o.summaryCols = _summaryActiveCols;
  }
  // Persist rename template and separator
  if (_renameTemplate && _renameTemplate.length > 0) o.renameTemplate = _renameTemplate;
  if (_renameSeparator) o.renameSeparator = _renameSeparator;
  // Persist per-file notes (keyed by file name)，同样以内存 Map 打底
  var notesMap = {};
  var savedNotes = S._notesMap || {};
  Object.keys(savedNotes).forEach(function(k) { notesMap[k] = savedNotes[k]; });
  S.files.forEach(function(f) {
    if (!f.name) return;
    if (f.note) notesMap[f.name] = f.note;
    else delete notesMap[f.name];
  });
  if (Object.keys(notesMap).length > 0) o.summaryNotes = notesMap;
  // Save printed state (always, regardless of fileListMemory switch)，以内存 Map 打底
  var printedMap = {};
  Object.keys(_printedMap || {}).forEach(function(k) { printedMap[k] = true; });
  S.files.forEach(function(f) {
    var key = f._filePath || f._pdfPath;
    if (key && f._printed) printedMap[key] = true;
  });
  o.printedMap = printedMap;
  // Save file paths only when memory is enabled (always write to clear stale data)
  if (S.feat.fileListMemory) {
    var filePaths = [];
    S.files.forEach(function(f) {
      var p = f._filePath || f._pdfPath;
      if (p && filePaths.indexOf(p) < 0) filePaths.push(p);
    });
    o.filePaths = filePaths;
  } else {
    o.filePaths = [];
  }
  return o;
}

function loadSettings() {
  var raw;
  try { raw = localStorage.getItem('ticketchan-settings'); } catch(e) { return; }
  if (!raw) return;
  var o;
  try { o = JSON.parse(raw); } catch(e) { return; }
  if (o.layout) {
    S.layout = { cols: o.layout.cols || 1, rows: o.layout.rows || 1 };
    document.getElementById('customRows').value = S.layout.rows;
    document.getElementById('customCols').value = S.layout.cols;
    document.querySelectorAll('.go').forEach(function(e) {
      e.classList.remove('active');
      if (parseInt(e.dataset.cols) === S.layout.cols && parseInt(e.dataset.rows) === S.layout.rows) e.classList.add('active');
    });
    syncToolbarHighlight(S.layout.cols, S.layout.rows);
  }
  // Restore the exact saved list, including an intentionally empty list.
  // Older configs have no reliable marker distinguishing the old defaults
  // from a user-customized three-item list, so do not overwrite them.
  if (Array.isArray(o.quickLayouts)) S.quickLayouts = cloneQuickLayouts(o.quickLayouts);
  if (o.quickLayoutMax != null) S.quickLayoutMax = normalizeQuickLayoutMax(o.quickLayoutMax);
  if (o.fileView === 'grid') S.fileView = 'grid';
  if (o.filterCollapsed === false) S.filterCollapsed = false;
  if (o.viewZoom != null) {
    var _zv = parseInt(o.viewZoom, 10);
    S.viewZoom = (isNaN(_zv) || _zv < 0 || _zv > 500) ? 0 : _zv;
    updateZoomDisplay();
  }
  syncFileViewBtn();
  syncFilterPanel();
  updateFilterSummary();
  document.getElementById('quickLayoutMax').value = S.quickLayoutMax;
  renderQuickLayoutBar();
  if (o.paperUnit) document.getElementById('paperUnit').value = o.paperUnit === 'px' ? 'px' : 'mm';
  savedPapers = loadSavedPapers(o.savedPapers);
  customPaperMm = o.paperUnit === 'px' ? o.customPaperMm : null;
  renderPaperOptions();
  renderPhotoSizeOptions();
  syncPaperUnitUI();
  if (o.customW != null) document.getElementById('customW').value = o.customW;
  if (o.customH != null) document.getElementById('customH').value = o.customH;
  if (o.paperSize) {
    var paperSelect = document.getElementById('paperSize');
    paperSelect.value = o.paperSize;
    if (!paperSelect.value && String(o.paperSize).startsWith('saved-')) {
      // 无效或丢失的常用项不能按上一次自定义的尺寸或默认 A4 直接出纸。
      paperSelect.value = 'custom';
      customPaperMm = null;
      customPaperInputs().forEach(function(input) { input.value = ''; });
    }
    if (!paperSelect.value) paperSelect.value = 'A4';
    onPaperChange();
  }
  if (o.orientation === 'portrait' || o.orientation === 'landscape') document.getElementById('orientation').value = o.orientation;
  if (o.paperSize === 'custom' && !o.customPaperAxes && hasValidCustomPaper()) {
    var prior = getCustomPaperMm();
    var swap = document.getElementById('orientation').value === 'landscape';
    if (prior.w !== prior.h) document.getElementById('orientation').value =
      ((prior.w > prior.h) !== swap) ? 'landscape' : 'portrait';
  }
  var sliders = ['marginTop','marginBottom','marginLeft','marginRight','gapH','gapV','customScale'];
  sliders.forEach(function(id) {
    if (o[id] != null) {
      document.getElementById(id).value = o[id];
      var nId = id + 'N';
      var nEl = document.getElementById(nId);
      if (nEl) nEl.value = o[id];
    }
  });
  if (o.fitMode) { document.getElementById('fitMode').value = o.fitMode; onFitChange(); }
  if (o.globalRotation) document.getElementById('globalRotation').value = o.globalRotation;
  if (o.copies) document.getElementById('copies').value = o.copies;
  if (o.colorMode) document.getElementById('colorMode').value = o.colorMode;
  if (o.pageOrder) document.getElementById('pageOrder').value = o.pageOrder;
  if (o.printMode) document.getElementById('printMode').value = o.printMode;
  if (o.printerName) _savedPrinterName = o.printerName;
  if (o.feat) {
    var featMap = {
      cutline: 'toggleCutline', number: 'toggleNumber', border: 'toggleBorder',
      trimWhite: 'toggleTrimWhite', watermark: 'toggleWatermark', collate: 'toggleCollate',
      duplex: 'toggleDuplex', pageNum: 'togglePageNum', printDate: 'toggleDate',
      footer: 'toggleFooter', autoOpenPdf: 'toggleAutoOpenPdf', customFM: 'toggleCustomFM',
      slotAdjMemory: 'toggleSlotAdjMemory',
      fileListMemory: 'toggleFileListMemory',
      autoDedup: 'toggleAutoDedup',
      reimburse: 'toggleReimburse',
      copyBadge: 'toggleCopyBadge',
      autoEnhance: 'toggleAutoEnhance',
      compatFlat: 'toggleCompatFlat',
      pasteMode: 'togglePasteMode',
      pasteBindLine: 'togglePasteBindLine',
      pasteShowSig: 'togglePasteSig',
      photoMode: 'togglePhotoMode'
    };
    Object.keys(featMap).forEach(function(k) {
      if (o.feat[k] != null) {
        S.feat[k] = o.feat[k];
        var btn = document.getElementById(featMap[k]);
        if (btn) btn.classList.toggle('on', S.feat[k]);
      }
    });
    if (S.feat.watermark) {
      document.getElementById('wmOpts').style.display = 'block';
    }
    if (S.feat.trimWhite) {
      document.getElementById('trimPadOpts').style.display = 'block';
    }
    if (S.feat.footer) {
      document.getElementById('footerOpts').style.display = 'block';
    }
    if (S.feat.autoEnhance) {
      document.getElementById('enhanceOpts').style.display = 'block';
    }
    if (S.feat.pasteMode) {
      document.getElementById('pasteOpts').style.display = 'block';
    }
    if (S.feat.pasteShowSig) {
      document.getElementById('pasteSigOpts').style.display = 'block';
    }
    var lineCount = (S.feat.pageNum || S.feat.printDate ? 1 : 0) + (S.feat.footer ? 1 : 0);
    if (S.feat.customFM && lineCount > 0) {
      document.getElementById('customFMRow').style.display = 'flex';
      document.getElementById('footerMarginRow').style.display = 'flex';
    } else if (lineCount > 0) {
      document.getElementById('customFMRow').style.display = 'flex';
    }
  }
  // Always restore watermark/footer values (even when features are off,
  // so the values are ready when user enables them later)
  if (typeof o.wmText === 'string') document.getElementById('wmText').value = o.wmText;
  if (o.wmOpacity != null) { document.getElementById('wmOpacity').value = o.wmOpacity; document.getElementById('wmOpacityN').value = o.wmOpacity; }
  if (o.wmColor) document.getElementById('wmColor').value = o.wmColor;
  if (o.wmAngle != null) { document.getElementById('wmAngle').value = o.wmAngle; document.getElementById('wmAngleN').value = o.wmAngle; }
  if (o.wmSize != null) { document.getElementById('wmSize').value = o.wmSize; document.getElementById('wmSizeN').value = o.wmSize; }
  syncWatermarkOutputHint({
    watermark: S.feat.watermark, photoMode: S.feat.photoMode,
    watermarkText: document.getElementById('wmText').value,
    watermarkSize: document.getElementById('wmSize').value,
    watermarkAngle: document.getElementById('wmAngle').value
  });
  // 清晰度优化参数（阈值与四个增强滑块，含数字副本）
  var enhanceIds = { enhanceMinDpi: 1, enhanceGamma: 1, enhanceAmount: 1, enhanceQuality: 1 };
  Object.keys(enhanceIds).forEach(function(id) {
    if (o[id] != null) {
      document.getElementById(id).value = o[id];
      var nEl = document.getElementById(id + 'N');
      if (nEl) nEl.value = o[id];
    }
  });
  // 粘贴单参数恢复
  var pasteIds = ['pasteTop','pasteBottom','pasteLeft','pasteRight','pasteBindText','pasteBindSize','pasteBindSizeN','pasteSigCols','pasteSigWidth','pasteSigRowH','pasteSigBodyH','pasteSigGap'];
  pasteIds.forEach(function(id) {
    var k = id.replace(/N$/, '');
    if (o[k] != null) document.getElementById(id).value = o[k];
  });
  // 相纸模式参数恢复
  var photoIds = ['photoSize','photoCustomW','photoCustomH','photoGap','photoMargin','photoCols','photoRows'];
  photoIds.forEach(function(id) {
    if (o[id] != null) document.getElementById(id).value = o[id];
  });
  if (o.footerText != null) document.getElementById('footerText').value = o.footerText;
  if (o.footerMargin != null) {
    document.getElementById('footerMargin').value = o.footerMargin;
    document.getElementById('footerMarginN').value = o.footerMargin;
  }
  if (o.reimburseHeight != null) document.getElementById('reimburseHeight').value = o.reimburseHeight;
  if (o.reimburseAlign != null) document.getElementById('reimburseAlign').value = o.reimburseAlign;
  if (o.trimPad != null) {
    var _tp = parseInt(o.trimPad, 10);
    S.feat.trimPad = isNaN(_tp) ? 3 : Math.max(0, Math.min(TRIM_PAD_MAX, _tp));
  }
  document.getElementById('trimPad').value = getTrimPad();
  syncReimburseUI();
  syncPhotoModeUI();
  // Restore summary table column selection
  if (o.summaryCols && Array.isArray(o.summaryCols) && o.summaryCols.length > 0) {
    _summaryActiveCols = o.summaryCols;
    // v2.0.6 migration: ensure note column is included for existing users
    if (_summaryActiveCols.indexOf('note') < 0) _summaryActiveCols.push('note');
  }
  // Restore rename template and separator
  if (o.renameTemplate && Array.isArray(o.renameTemplate) && o.renameTemplate.length > 0) {
    _renameTemplate = o.renameTemplate;
  }
  if (o.renameSeparator) _renameSeparator = o.renameSeparator;
  // Restore per-file notes (applied when files are added)
  S._notesMap = o.summaryNotes || {};
  // Load saved per-file slot adjustments (applied when files are added)
  S._fileAdjMap = (o.fileAdjustments && S.feat.slotAdjMemory) ? o.fileAdjustments : {};
  // Restore printed state (always, regardless of switch)
  if (o.printedMap) _printedMap = o.printedMap;
  else _printedMap = {};
  // Restore file paths only when memory is enabled
  if (o.filePaths && o.filePaths.length > 0 && S.feat.fileListMemory) {
    _restoreFilePaths = o.filePaths;
  }
}

function togglePref(k, btn) {
  S.feat[k] = !S.feat[k];
  btn.classList.toggle('on', S.feat[k]);
  if (k === 'ocrEnabled') {
    try { localStorage.setItem('ticketchan-ocr-enabled', S.feat[k] ? '1' : '0'); } catch(e) {}
  }
  if (k === 'pdfTextEnabled') {
    try { localStorage.setItem('ticketchan-pdf-text-enabled', S.feat[k] ? '1' : '0'); } catch(e) {}
  }
  saveSettings();
}

// 报销单分段模式开关：开启后忽略网格/行列/间距/裁切线开关，
// 按固定段高纵向分段，段边界处强制绘制裁切线
function toggleReimburseMode(btn) {
  S.feat.reimburse = !S.feat.reimburse;
  btn.classList.toggle('on', S.feat.reimburse);
  // 报销单与粘贴单/相纸模式互斥：开启报销单时关闭其他版式模式
  if (S.feat.reimburse && S.feat.pasteMode) {
    S.feat.pasteMode = false;
    document.getElementById('togglePasteMode').classList.remove('on');
    document.getElementById('pasteOpts').style.display = 'none';
    toast('报销单模式已接管版式，已关闭粘贴单模式');
  }
  if (S.feat.reimburse && S.feat.photoMode) {
    S.feat.photoMode = false;
    document.getElementById('togglePhotoMode').classList.remove('on');
  }
  syncPhotoModeUI();
  saveSettings();
  updatePreview();
}

// 同步报销单模式相关 UI 状态（选项显隐 + 网格/间距/裁切线控件置灰）
function syncReimburseUI() {
  var on = !!S.feat.reimburse;
  var photo = !!S.feat.photoMode;
  document.getElementById('reimburseOpts').style.display = on ? 'block' : 'none';
  var lockGrid = on || photo;
  ['gridSel', 'customLayoutRow', 'gapSec'].forEach(function(id) {
    var el = document.getElementById(id);
    if (el) {
      el.style.opacity = lockGrid ? '0.4' : '';
      el.style.pointerEvents = lockGrid ? 'none' : '';
    }
  });
  // 裁切线：相纸模式保留开关（issue #57），报销单模式段边界强制绘制才置灰
  var cutRow = document.getElementById('cutlineRow');
  if (cutRow) {
    cutRow.style.opacity = on ? '0.4' : '';
    cutRow.style.pointerEvents = on ? 'none' : '';
  }
  // 相纸模式接管普通边距；报销单模式仍需边距作为段内安全边距，不能置灰
  var marginSec = document.getElementById('marginSec');
  if (marginSec) {
    marginSec.style.opacity = photo ? '0.4' : '';
    marginSec.style.pointerEvents = photo ? 'none' : '';
  }
}

// 粘贴单标准边距：上 2.08cm（装订区）、下/左/右 0.41cm
function applyPastePreset() {
  document.getElementById('pasteTop').value = 20.8;
  document.getElementById('pasteBottom').value = 4.1;
  document.getElementById('pasteLeft').value = 4.1;
  document.getElementById('pasteRight').value = 4.1;
  toast('已恢复标准边距：上 2.08cm / 下·左·右 0.41cm');
  updatePreview();
}

function toggleFileListMemory(btn) {
  S.feat.fileListMemory = !S.feat.fileListMemory;
  btn.classList.toggle('on', S.feat.fileListMemory);
  saveSettings();
}

function setOcrPrecision(val) {
  S.ocrPrecision = val;
  try { localStorage.setItem('ticketchan-ocr-precision', val); } catch(e) {}
}

function getSaveDir() {
  try { return localStorage.getItem('ticketchan-save-dir') || ''; } catch(e) { return ''; }
}
function setSaveDir(dir) {
  try { localStorage.setItem('ticketchan-save-dir', dir); } catch(e) {}
  document.getElementById('saveDir').value = dir;
}
async function pickSaveDir() {
  if (isTauri && invoke) {
    try {
      var result = await invoke('plugin:dialog|open', {
        options: { directory: true, title: '选择PDF保存目录' }
      });
      if (result) { setSaveDir(result); toast('保存目录已设置'); }
    } catch(e) { toast('选择目录失败: ' + String(e)); }
  }
}
function clearSaveDir() { setSaveDir(''); toast('已清除保存目录'); }

function applyTheme() {
  var theme = document.getElementById('themeMode').value;
  if (theme === 'dark') { document.documentElement.classList.add('dark'); }
  else { document.documentElement.classList.remove('dark'); }
  try { localStorage.setItem('ticketchan-theme', theme); } catch(e) {}
}

// 导出完整配置（issue #50）：内容与持久化同源（collectSettings + localStorage 独立偏好项），
// Tauri 下弹原生「另存为」对话框自选保存路径；浏览器开发环境回退 Blob 下载
async function exportSettings() {
  var ts = new Date();
  function pad2(n) { return String(n).padStart(2, '0'); }
  var tsStr = ts.getFullYear() + pad2(ts.getMonth()+1) + pad2(ts.getDate()) + '_' + pad2(ts.getHours()) + pad2(ts.getMinutes());
  var data = {
    _meta: {
      app: '商衡发票管家',
      version: APP_VERSION || '',
      exportedAt: ts.getFullYear() + '-' + pad2(ts.getMonth()+1) + '-' + pad2(ts.getDate()) + ' ' + pad2(ts.getHours()) + ':' + pad2(ts.getMinutes()) + ':' + pad2(ts.getSeconds())
    }
  };
  var o = collectSettings();
  Object.keys(o).forEach(function(k) { data[k] = o[k]; });
  data.theme = document.getElementById('themeMode').value;
  data.amtMode = S.amtMode;
  data.ocrEnabled = !!S.feat.ocrEnabled;
  data.pdfTextEnabled = !!S.feat.pdfTextEnabled;
  data.ocrPrecision = S.ocrPrecision;
  data.saveDir = getSaveDir();
  var json = JSON.stringify(data, null, 2);
  if (isTauri && invoke) {
    try {
      var defaultDir = '';
      try { defaultDir = await invoke('get_downloads_dir'); } catch(e) {}
      var defaultName = '商衡发票管家设置_' + tsStr + '.json';
      var savePath = await invoke('plugin:dialog|save', {
        options: {
          title: '导出设置',
          defaultPath: defaultDir ? (defaultDir + (defaultDir.endsWith('\\')||defaultDir.endsWith('/')?'':'\\') + defaultName) : defaultName,
          filters: [{ name: 'JSON 文件', extensions: ['json'] }]
        }
      });
      if (!savePath) return;
      await invoke('write_text_file', { path: savePath, content: json });
      toast('设置已导出: ' + savePath);
    } catch(e) {
      toast('导出失败: ' + e);
    }
  } else {
    var blob = new Blob([json], { type: 'application/json' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a'); a.href = url; a.download = '商衡发票管家设置_' + tsStr + '.json';
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    URL.revokeObjectURL(url);
    toast('设置已导出');
  }
}

// 导入设置（issue #50，与导出配对）：读 JSON → 校验 → 覆盖写入本地存储 → 重载生效。
// 与导出对称、全量还原（含本地记忆）；写完必须重载，否则内存中的旧配置会在下次自动保存时覆盖回去
async function importSettings() {
  var content = null;
  if (isTauri && invoke) {
    try {
      var picked = await invoke('plugin:dialog|open', {
        options: {
          multiple: false,
          title: '导入设置',
          filters: [{ name: 'JSON 文件', extensions: ['json'] }]
        }
      });
      if (!picked) return;
      var filePath = typeof picked === 'string' ? picked : (Array.isArray(picked) ? picked[0] : '');
      if (!filePath) return;
      content = await invoke('read_text_file', { path: filePath });
    } catch(e) {
      toast('导入失败: ' + e);
      return;
    }
  } else {
    // 浏览器开发环境回退：FileReader 读取本地文件
    content = await new Promise(function(resolve) {
      var input = document.createElement('input');
      input.type = 'file';
      input.accept = '.json,application/json';
      input.onchange = function() {
        var f = input.files && input.files[0];
        if (!f) { resolve(null); return; }
        var reader = new FileReader();
        reader.onload = function() { resolve(reader.result); };
        reader.onerror = function() { resolve(null); };
        reader.readAsText(f);
      };
      input.click();
    });
    if (content == null) return;
  }
  var data;
  try { data = JSON.parse(content); } catch(e) { toast('导入失败：文件不是有效的 JSON'); return; }
  if (!data || typeof data !== 'object' || (!(data._meta && ['发票酱', '商衡发票管家'].includes(data._meta.app)) && !(data.layout && data.feat))) {
    toast('导入失败：请选择本应用导出的设置文件');
    return;
  }
  if (!confirm('导入将覆盖当前全部设置与本地记忆（已打印标记 / 文件列表 / 单票调整 / 备注），并重新加载界面，确认继续？')) return;
  // 设置主体写回 ticketchan-settings；独立存储的偏好项写回各自的 key
  var extraKeys = ['_meta', 'theme', 'amtMode', 'ocrEnabled', 'pdfTextEnabled', 'ocrPrecision', 'saveDir', 'updateChannel', 'autoUpdateCheck'];
  var settings = {};
  Object.keys(data).forEach(function(k) { if (extraKeys.indexOf(k) < 0) settings[k] = data[k]; });
  _importingSettings = true; // 写入期间起锁：清挂起的防抖保存 + 拦截重载窗口内新触发的自动保存
  try {
    localStorage.setItem('ticketchan-settings', JSON.stringify(settings));
    if (data.theme === 'dark' || data.theme === 'light') localStorage.setItem('ticketchan-theme', data.theme);
    if (data.amtMode === 'tax' || data.amtMode === 'notax' || data.amtMode === 'both') localStorage.setItem('ticketchan-amt-mode', data.amtMode);
    if (typeof data.ocrEnabled === 'boolean') localStorage.setItem('ticketchan-ocr-enabled', data.ocrEnabled ? '1' : '0');
    if (typeof data.pdfTextEnabled === 'boolean') localStorage.setItem('ticketchan-pdf-text-enabled', data.pdfTextEnabled ? '1' : '0');
    if (data.ocrPrecision === 'fast' || data.ocrPrecision === 'standard' || data.ocrPrecision === 'precise') localStorage.setItem('ticketchan-ocr-precision', data.ocrPrecision);
    if (typeof data.saveDir === 'string') localStorage.setItem('ticketchan-save-dir', data.saveDir);
  } catch(e) {
    _importingSettings = false; // 写入失败解锁，恢复自动保存
    toast('导入失败: ' + e);
    return;
  }
  // 清掉挂起的防抖自动保存，否则它会在重载前把内存里的旧配置写回去（覆盖刚导入的内容）
  if (_saveTimer) { clearTimeout(_saveTimer); _saveTimer = null; }
  toast('设置已导入，正在重新加载…');
  setTimeout(function() { location.reload(); }, 600);
}

function resetSettings(scope) {
  // scope='layout'：仅恢复「排版」页（纸张/行列/边距/间距/水印等），不动打印与偏好（issue #33）
  var layoutOnly = scope === 'layout';
  if (!confirm(layoutOnly ? '仅恢复版面设置？保留常用纸型、打印、OCR、主题等偏好。' :
      savedPapers.length ? '确认恢复所有默认设置并删除已保存的常用纸型？' : '确认恢复所有默认设置？')) return;
  customPaperMm = null;
  if (!layoutOnly) savedPapers = [];
  var featDefaults = { cutline: true, number: false, border: false, trimWhite: false, trimPad: 3, watermark: false, footer: false, customFM: false, collate: true, duplex: false, pageNum: false, printDate: false, autoOpenPdf: true, ocrEnabled: false, pdfTextEnabled: true, slotAdjMemory: false, fileListMemory: false, autoDedup: false, reimburse: false, copyBadge: false, autoEnhance: false, compatFlat: false, pasteMode: false, pasteBindLine: true, pasteShowSig: true, photoMode: false };
  S.layout = { cols: 1, rows: 1 };
  if (layoutOnly) {
    ['cutline','number','border','trimWhite','watermark','reimburse','copyBadge','pasteMode','photoMode'].forEach(function(k) { S.feat[k] = featDefaults[k]; });
  } else {
    S.feat = featDefaults;
  }
  if (!layoutOnly) {
    S.viewZoom = 0;
    S.quickLayouts = defaultQuickLayouts();
    S.quickLayoutMax = 0;
    document.getElementById('quickLayoutMax').value = 0;
    renderQuickLayoutBar();
    renderQuickLayoutList();
  }
  document.getElementById('paperUnit').value = 'mm';
  renderPaperOptions();
  syncPaperUnitUI();
  document.getElementById('paperSize').value = 'A4';
  syncPaperPresetActions('A4');
  document.getElementById('orientation').value = 'landscape';
  document.getElementById('customRows').value = 1;
  document.getElementById('customCols').value = 1;
  document.getElementById('marginTop').value = 5; document.getElementById('marginTopN').value = 5;
  document.getElementById('marginBottom').value = 5; document.getElementById('marginBottomN').value = 5;
  document.getElementById('marginLeft').value = 5; document.getElementById('marginLeftN').value = 5;
  document.getElementById('marginRight').value = 5; document.getElementById('marginRightN').value = 5;
  document.getElementById('gapH').value = 3; document.getElementById('gapHN').value = 3;
  document.getElementById('gapV').value = 3; document.getElementById('gapVN').value = 3;
  document.getElementById('fitMode').value = 'fit';
  document.getElementById('globalRotation').value = '0';
  document.getElementById('customW').value = 210;
  document.getElementById('customH').value = 297;
  document.getElementById('customScale').value = 100; document.getElementById('customScaleN').value = 100;
  document.getElementById('customPaperRow').style.display = 'none';
  document.getElementById('customScaleRow').style.display = 'none';
  document.getElementById('wmOpts').style.display = 'none';
  document.getElementById('trimPadOpts').style.display = 'none';
  document.getElementById('wmText').value = '已打印';
  document.getElementById('wmOpacity').value = 20; document.getElementById('wmOpacityN').value = 20;
  document.getElementById('wmColor').value = '#ff0000';
  document.getElementById('wmAngle').value = -30; document.getElementById('wmAngleN').value = -30;
  document.getElementById('wmSize').value = 15; document.getElementById('wmSizeN').value = 15;
  updateZoomDisplay();
  document.getElementById('toggleCutline').classList.add('on');
  document.getElementById('toggleNumber').classList.remove('on');
  document.getElementById('toggleCopyBadge').classList.remove('on');
  document.getElementById('toggleBorder').classList.remove('on');
  document.getElementById('toggleTrimWhite').classList.remove('on');
  document.getElementById('toggleWatermark').classList.remove('on');
  document.getElementById('toggleReimburse').classList.remove('on');
  // pasteMode 同样在 layoutOnly 重置数组内，按钮与面板必须同步恢复，
  // 否则「仅恢复排版页」时状态已关而 UI 仍显示开启
  document.getElementById('togglePasteMode').classList.remove('on');
  document.getElementById('pasteOpts').style.display = 'none';
  document.getElementById('reimburseHeight').value = 120;
  document.getElementById('reimburseAlign').value = 'left';
  S.feat.trimPad = 3;
  document.getElementById('trimPad').value = 3;
  // 相纸模式恢复默认
  document.getElementById('togglePhotoMode').classList.remove('on');
  document.getElementById('photoSize').value = 'photo1';
  document.getElementById('photoCustomW').value = 25;
  document.getElementById('photoCustomH').value = 35;
  document.getElementById('photoGap').value = 2;
  document.getElementById('photoMargin').value = 3;
  document.getElementById('photoCols').value = 0;
  document.getElementById('photoRows').value = 0;
  syncPhotoModeUI();
  // 清晰度优化恢复默认
  if (!layoutOnly) {
    document.getElementById('toggleAutoEnhance').classList.remove('on');
    document.getElementById('enhanceOpts').style.display = 'none';
    document.getElementById('toggleCompatFlat').classList.remove('on');
    document.getElementById('togglePasteBindLine').classList.add('on');
    document.getElementById('togglePasteSig').classList.add('on');
    document.getElementById('pasteOpts').style.display = 'none';
    document.getElementById('pasteSigOpts').style.display = 'block';
  }
  document.getElementById('enhanceMinDpi').value = 250; document.getElementById('enhanceMinDpiN').value = 250;
  document.getElementById('enhanceGamma').value = 1.4; document.getElementById('enhanceGammaN').value = 1.4;
  document.getElementById('enhanceAmount').value = 60; document.getElementById('enhanceAmountN').value = 60;
  document.getElementById('enhanceQuality').value = 90; document.getElementById('enhanceQualityN').value = 90;
  document.getElementById('pasteTop').value = 20.8;
  document.getElementById('pasteBottom').value = 4.1;
  document.getElementById('pasteLeft').value = 4.1;
  document.getElementById('pasteRight').value = 4.1;
  document.getElementById('pasteBindText').value = '装 订 线';
  document.getElementById('pasteBindSize').value = 4; document.getElementById('pasteBindSizeN').value = 4;
  document.getElementById('pasteSigCols').value = '票据张数,金额,报销人';
  document.getElementById('pasteSigWidth').value = 80;
  document.getElementById('pasteSigRowH').value = 8;
  document.getElementById('pasteSigBodyH').value = 14;
  document.getElementById('pasteSigGap').value = 2;
  if (layoutOnly) {
    syncLayoutHighlight();
    saveSettings();
    updatePreview();
    toast('已恢复默认版面设置');
    return;
  }
  document.getElementById('copies').value = 1;
  document.getElementById('colorMode').value = 'color';
  document.getElementById('pageOrder').value = 'normal';
  document.getElementById('footerText').value = '';
  document.getElementById('toggleCollate').classList.add('on');
  document.getElementById('toggleDuplex').classList.remove('on');
  document.getElementById('togglePageNum').classList.remove('on');
  document.getElementById('toggleDate').classList.remove('on');
  document.getElementById('toggleAutoOpenPdf').classList.add('on');
  document.getElementById('toggleOcrEnabled').classList.remove('on');
  document.getElementById('togglePdfText').classList.add('on');
  document.getElementById('toggleFooter').classList.remove('on');
  document.getElementById('toggleCustomFM').classList.remove('on');
  document.getElementById('footerOpts').style.display = 'none';
  document.getElementById('customFMRow').style.display = 'none';
  document.getElementById('footerMarginRow').style.display = 'none';
  document.getElementById('footerMargin').value = 8; document.getElementById('footerMarginN').value = 8;
  document.getElementById('ocrPrecision').value = 'standard';
  S.ocrPrecision = 'standard';
  document.getElementById('printMode').value = 'pdfium';
  document.getElementById('themeMode').value = 'light';
  document.documentElement.classList.remove('dark');
  try { localStorage.removeItem('ticketchan-theme'); } catch(e) {}
  try { localStorage.removeItem('ticketchan-save-dir'); } catch(e) {}
  try { localStorage.removeItem('ticketchan-amt-mode'); } catch(e) {}
  try { localStorage.removeItem('ticketchan-ocr-enabled'); } catch(e) {}
  try { localStorage.removeItem('ticketchan-ocr-precision'); } catch(e) {}
  try { localStorage.removeItem('ticketchan-pdf-text-enabled'); } catch(e) {}
  try { localStorage.removeItem('ticketchan-settings'); } catch(e) {}
  try { localStorage.removeItem('ticketchan-print-mode'); } catch(e) {}
  _renameTemplate = ['amountTax', 'sellerName', 'invoiceNo'];
  _renameSeparator = '_';
  _summaryActiveCols = [];
  _savedPrinterName = null;
  _printedMap = {};
  S._fileAdjMap = {};
  S._notesMap = {};
  S.printedFilter = 'all';
  S.fileFilter = 'all';
  S.typeFilter = 'all';
  S.formatFilter = 'all';
  syncFilterButtons();
  syncTypeFilterButtons();
  syncFormatFilterButtons();
  updateFilterSummary();
  renderFileList();
  document.getElementById('saveDir').value = '';
  document.getElementById('amtMode').value = 'tax';
  S.amtMode = 'tax';
  syncLayoutHighlight();
  updatePreview();
  toast('已恢复默认设置');
}

// =====================================================
// Keyboard shortcuts
// =====================================================
document.addEventListener('keydown', function(e) {
  if (document.querySelector('dialog[open]')) return;
  if (e.key === 'Escape') {
    var menu = e.target.closest('.copy-ctrl')?.querySelector('.copy-menu:not(.hidden)');
    if (menu && (menu.id === 'copyMenu' || menu.id === 'sortMenu')) {
      e.preventDefault();
      setListMenuOpen(menu.id, false);
      return;
    }
    var sm = document.getElementById('summaryModal');
    if (!sm.classList.contains('hidden')) {
      e.preventDefault();
      closeSummaryModal();
    } else {
      toggleParameters(false);
    }
    return;
  }
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT' || e.target.tagName === 'TEXTAREA') return;
  if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') { e.preventDefault(); prevPage(); }
  if (e.key === 'ArrowRight' || e.key === 'ArrowDown') { e.preventDefault(); nextPage(); }
  if ((e.ctrlKey || e.metaKey) && e.key === 'p') { e.preventDefault(); doPrint(); }
  if ((e.ctrlKey || e.metaKey) && e.key === 'o') { e.preventDefault(); triggerUpload(); }
  if ((e.ctrlKey || e.metaKey) && (e.key === '=' || e.key === '+')) { e.preventDefault(); changeZoom(5); }
  if ((e.ctrlKey || e.metaKey) && e.key === '-') { e.preventDefault(); changeZoom(-5); }
  if ((e.ctrlKey || e.metaKey) && e.key === '0') { e.preventDefault(); setZoom('fit'); }

});

// Wheel: selected slot + cursor over it → zoom slot; plain → flip page; Ctrl → zoom view
var _wheelFlipTs = 0; // 上次滚轮翻页时间，节流防触控板惯性连翻
document.getElementById('previewWrap').addEventListener('wheel', function(e) {
  if (!e.ctrlKey) {
    // 悬停在任一选中票面上滚轮：对全部选中票同步缩放（issue #64）
    var slotEl = e.target.closest('.invoice-slot');
    var slotIdx = slotEl ? parseInt(slotEl.dataset.slotIdx) : -1;
    if (slotIdx >= 0 && isSlotSelected(slotIdx)) {
      var targets = getSelectedSlotFileObjs();
      if (targets.length) {
        e.preventDefault();
        var step = e.deltaY > 0 ? -5 : 5;
        targets.forEach(function(f) {
          var pct = Math.round((f.slotScale || 1) * 100) + step;
          f.slotScale = Math.max(0.2, Math.min(5.0, pct / 100));
        });
        updatePreview();
        updateAdjPanel();
        return;
      }
    }
  }
  if (!e.ctrlKey) {
    // Plain wheel: flip pages, unless the zoomed view still has content to scroll
    if (e.deltaY !== 0 && S.totalPages > 1) {
      var wrap = this;
      var canScroll = wrap.scrollHeight > wrap.clientHeight + 1;
      var atTop = wrap.scrollTop <= 0;
      var atBottom = wrap.scrollTop + wrap.clientHeight >= wrap.scrollHeight - 1;
      if (!canScroll || (e.deltaY > 0 && atBottom) || (e.deltaY < 0 && atTop)) {
        e.preventDefault();
        var now = Date.now();
        if (now - _wheelFlipTs > 150) {
          _wheelFlipTs = now;
          if (e.deltaY > 0) nextPage(); else prevPage();
        }
      }
    }
    return;
  }
  e.preventDefault();
  var step = 5;
  var curZoom = S.viewZoom === 0 ? getFitZoom() : S.viewZoom;
  var delta = e.deltaY > 0 ? -step : step;
  if (curZoom > 200) delta = delta * 2;
  var newZoom = Math.max(10, Math.min(500, curZoom + delta));
  if (newZoom === curZoom) return;

  var oldScale = curZoom / 100;
  var newScale = newZoom / 100;

  var container = document.querySelector('.preview-container');
  var logicalX = 0, logicalY = 0;
  if (container) {
    var cRect = container.getBoundingClientRect();
    logicalX = (e.clientX - cRect.left) / oldScale;
    logicalY = (e.clientY - cRect.top) / oldScale;
  }

  S.viewZoom = newZoom;
  updateZoomDisplay();
  updatePreview();

  var newContainer = document.querySelector('.preview-container');
  if (newContainer) {
    var ncRect = newContainer.getBoundingClientRect();
    var dx = (ncRect.left + logicalX * newScale) - e.clientX;
    var dy = (ncRect.top + logicalY * newScale) - e.clientY;
    var wrap = document.getElementById('previewWrap');
    wrap.scrollLeft += dx;
    wrap.scrollTop += dy;
  }
}, { passive: false });

// Double-click on blank preview area: reset view zoom (票面双击不再设份数，见 issue #60)
document.getElementById('previewWrap').addEventListener('dblclick', function(e) {
  if (e.target.closest('.invoice-slot')) return;
  if (S.viewZoom !== 0) { setZoom('fit'); }
});

// Global drag & drop (browser fallback)
document.body.addEventListener('dragover', function(e) { e.preventDefault(); });
document.body.addEventListener('drop', function(e) {
  e.preventDefault();
  if (_slotUploadActive || _loadingBatchActive) { toast('当前仍在加载发票，请稍候再添加'); return; }
  if (e.dataTransfer.files.length) processFiles(Array.from(e.dataTransfer.files));
});

// 拖入提示浮层 — 桌面版由 Rust DragDropEvent::Enter/Leave 调 _tauriDragHover，
// 浏览器版 HTML5 drag 事件不触发（WebView2 原生接管），走 dragenter/dragleave 计数。
window._tauriDragHover = function(show) {
  var el = document.getElementById('dropOverlay');
  if (el) el.classList.toggle('on', !!show);
};
var _dragDepth = 0;
window.addEventListener('dragenter', function(e) {
  var types = e.dataTransfer && e.dataTransfer.types;
  if (types && Array.prototype.indexOf.call(types, 'Files') >= 0) {
    _dragDepth++;
    window._tauriDragHover(true);
  }
});
window.addEventListener('dragleave', function() {
  if (_dragDepth > 0) _dragDepth--;
  if (_dragDepth === 0) window._tauriDragHover(false);
});
window.addEventListener('drop', function() {
  _dragDepth = 0;
  window._tauriDragHover(false);
});
window.addEventListener('resize', function() { applyPerSectionLabelWidth(); if (S.files.length) updatePreview(); });

// beforeunload safety net — stop all work if the window is being destroyed
// (covers cases where _tauriCleanup() wasn't called or didn't execute in time)
window.addEventListener('beforeunload', function() {
  window.__TAURI_CLOSING__ = true;
  _ocrQueue = [];
  _ocrRunning = 0;
  _loadingBatchActive = false;
});

// Tauri drag & drop — Rust calls window._tauriFileDrop(paths) via eval()
window._tauriFileDrop = function(paths) {
  if (!Array.isArray(paths)) return;
  if (paths.length === 0) {
    toast('不支持的文件格式，请拖入 PDF/JPG/PNG/OFD/XML 等发票文件');
    return;
  }
  (async function() {
    try {
      if (paths.length <= 3) {
        toastLoading('读取 ' + paths.length + ' 个文件...');
        var fileDataList = await invoke('open_invoice_files', { paths: paths });
        if (fileDataList && fileDataList.length > 0) {
          await processFileDataList(fileDataList);
        } else {
          toast('无法读取拖放的文件');
        }
      } else {
        await processFilesIncremental(paths);
      }
    } catch(err) {
      hideToast();
      toast('拖放文件读取失败: ' + String(err));
    }
  })();
};

// Printers are loaded on-demand when user opens the print tab (see switchTab)

// =====================================================
// DPI Runtime Validation — verify frontend matches Rust
// =====================================================
if (isTauri && invoke) {
  invoke('get_config').then(function(config) {
    if (config && typeof config.hasOcr === 'boolean') _ocrBuildFeature = config.hasOcr;
    if (config && config.renderDpi && config.renderDpi !== PDF_RENDER_DPI) {
      console.error('[DPI] 前后端 DPI 不一致！前端=' + PDF_RENDER_DPI + ', Rust=' + config.renderDpi + '，请检查代码');
      toast('警告：渲染DPI配置不一致，打印质量可能受影响', 5000);
    } else if (config && config.renderDpi) {
      console.log('[DPI] 前后端 DPI 一致: ' + config.renderDpi);
    }
  }).catch(function() {
    // get_config command not available in older versions — skip silently
  });
}

// =====================================================
// Initialization — restore saved preferences
// =====================================================
(function() {
  try {
    var saved = localStorage.getItem('ticketchan-theme');
    if (saved === 'dark') {
      document.getElementById('themeMode').value = 'dark';
      document.documentElement.classList.add('dark');
    }
  } catch(e) {}
})();

document.getElementById('orientation').value = 'landscape';

(function() {
  try {
    var dir = localStorage.getItem('ticketchan-save-dir') || '';
    document.getElementById('saveDir').value = dir;
  } catch(e) {}
})();

(function() {
  try {
    var m = localStorage.getItem('ticketchan-amt-mode');
    if (m && (m === 'tax' || m === 'notax' || m === 'both')) {
      S.amtMode = m;
      document.getElementById('amtMode').value = m;
    }
  } catch(e) {}
})();

// 旧版独立键 ticketchan-print-mode → ticketchan-settings.printMode 的一次性迁移。
// 抽成函数便于回归测试；写入失败时保留旧键，下次启动还能再迁移。
function migrateLegacyPrintMode() {
  try {
    var pm = localStorage.getItem('ticketchan-print-mode');
    if (!(pm === 'confirm' || pm === 'direct' || pm === 'pdfium' || pm === 'pdf')) {
      // 默认 PDFium 静默打印 — PDF 阅读器模式无法可靠切换打印机(Edge/Chrome 内置查看器不支持 printto)
      document.getElementById('printMode').value = 'pdfium';
      return;
    }
    var saved = null;
    try { saved = JSON.parse(localStorage.getItem('ticketchan-settings') || 'null'); } catch(e) {}
    var migrated = true;
    if (!saved || !saved.printMode) {
      document.getElementById('printMode').value = pm;
      if (!saved || typeof saved !== 'object' || Array.isArray(saved)) saved = {};
      saved.printMode = pm;
      try { localStorage.setItem('ticketchan-settings', JSON.stringify(saved)); } catch(e) { migrated = false; }
    }
    if (migrated) localStorage.removeItem('ticketchan-print-mode');
  } catch(e) {}
}
migrateLegacyPrintMode();

// Restore OCR enabled setting
(function() {
  try {
    var v = localStorage.getItem('ticketchan-ocr-enabled');
    if (v === '1') {
      S.feat.ocrEnabled = true;
      document.getElementById('toggleOcrEnabled').classList.add('on');
    }
  } catch(e) {}
})();

// Restore PDF text extraction setting
(function() {
  try {
    var v = localStorage.getItem('ticketchan-pdf-text-enabled');
    var btn = document.getElementById('togglePdfText');
    if (v === '0') {
      S.feat.pdfTextEnabled = false;
      if (btn) btn.classList.remove('on');
    } else {
      S.feat.pdfTextEnabled = true;
      if (btn) btn.classList.add('on');
    }
  } catch(e) {}
})();

// Restore OCR precision setting
(function() {
  try {
    var p = localStorage.getItem('ticketchan-ocr-precision');
    if (p && (p === 'fast' || p === 'standard' || p === 'precise')) {
      S.ocrPrecision = p;
      document.getElementById('ocrPrecision').value = p;
    }
  } catch(e) {}
})();

// Defaults for summary/rename — MUST be initialized before loadSettings()
// (var hoisting: declaration hoists but assignment does not; a later
// `var x = default` would overwrite the value restored by loadSettings)
var _summaryActiveCols = []; // keys of currently visible columns
var _renameTemplate = ['amountTax', 'sellerName', 'invoiceNo'];
var _renameSeparator = '_';

// Restore all layout & feature settings
// 恢复期间上锁：loadSettings 内部的 onPaperChange/onFitChange 会排一次 500ms 防抖保存，
// 若此时 S.files 还没恢复，会把打印机 / 已打印标记 / 备注 / 单票调整写成空表。
// 锁必须活过那次防抖（1000ms）再解，否则等于没加。
renderPaperOptions();
renderPhotoSizeOptions();
syncPaperUnitUI();
_restoringSettings = true;
loadSettings();
updatePreview();
if (_saveTimer) { clearTimeout(_saveTimer); _saveTimer = null; }
setTimeout(function() {
  _restoringSettings = false;
  if (!_restoreSavePending) return;
  // 文件列表还没开始/还没恢复完时先别落盘，否则 filePaths 会被残缺的 S.files 覆盖
  if (_restoringFileList || (_restoreFilePaths && _restoreFilePaths.length)) return;
  _restoreSavePending = false;
  saveSettings();
}, 1000);
syncPhotoModeUI();
applyPerSectionLabelWidth();

// Render quick layout buttons — also covers first run (loadSettings returns early with no saved data)
renderQuickLayoutBar();
renderQuickLayoutList();

// =====================================================
// Show main window after DOM is ready (window starts hidden via visible:false)
// =====================================================
(function() {
  function showApp() {
    if (isTauri && invoke) {
      // Check OCR availability at startup
      invoke('check_ocr_available').then(function(available) {
        hasOcr = !!available;
        var ocrBuild = _ocrBuildFeature === null ? hasOcr : _ocrBuildFeature;
        document.getElementById('prefsEdition').textContent = ocrBuild ? 'OCR 版' : '轻量版';
        // Hide OCR-specific UI if OCR is not available
        if (!hasOcr) {
          var ocrAllBtn = document.getElementById('ocrAllBtn');
          if (ocrAllBtn) ocrAllBtn.style.display = 'none';
          var ocrSection = document.getElementById('ocrSection');
          if (ocrSection) ocrSection.style.display = 'none';
        }
      }).catch(function() {});
      invoke('check_winrt_pdf').then(function(available) {
        _winrtPdfAvailable = !!available;
        if (!_winrtPdfAvailable) {
          console.warn('[PDF] WinRT PDF 组件不可用，将使用 PDFium fallback');
          invoke('check_pdfium_available').then(function(pdfiumAvail) {
            if (!pdfiumAvail) {
              showPdfiumMissing('当前系统的 PDF 组件不可用，预览 PDF 需要本地 PDFium。');
            }
          }).catch(function() {});
        }
      }).catch(function() {});
      // Get app version from Rust (compiled from Cargo.toml)
      invoke('get_app_version').then(function(v) {
        APP_VERSION = v;
        document.getElementById('stVersion').textContent = 'v' + v;
        document.getElementById('prefsCurrentVersion').textContent = 'v' + v;
      }).catch(function() {});
      try { invoke('show_window'); } catch(e) {}
      // Restore file list from last session if memory is enabled
      if (_restoreFilePaths && _restoreFilePaths.length) {
        var pathsToRestore = _restoreFilePaths;
        _restoreFilePaths = null;
        restoreFiles(pathsToRestore);
      }
    } else {
      // Non-Tauri (browser) fallback
      var el = document.getElementById('stVersion');
      if (el) el.textContent = 'web';
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function() { showApp(); bindFooterTextEvent(); setupInputWheelSupport(); initListDrag(); });
  } else {
    showApp(); bindFooterTextEvent(); setupInputWheelSupport(); initListDrag();
  }
})();

// =====================================================
// 发票汇总表 — 可编辑预览 + CSV 导出
// =====================================================

var SUMMARY_FIELDS = [
  { key: 'seq',       label: '序号',     type: 'seq',     default: true, editable: false },
  { key: 'invoiceNo', label: '发票号码',  type: 'text',    default: true, editable: true },
  { key: 'invoiceDate',label: '开票日期', type: 'text',    default: true, editable: true },
  { key: 'invoiceType',label:'发票类型',  type: 'text',    default: false, editable: false },
  { key: 'sellerName',label:'销售方名称', type: 'text',    default: true, editable: true },
  { key: 'sellerCreditCode',label:'销售方税号', type:'text',default: false, editable: true },
  { key: 'buyerName', label: '购买方名称',type: 'text',    default: false, editable: true },
  { key: 'buyerCreditCode',label:'购买方税号',type:'text', default: false, editable: true },
  { key: 'amountTax', label: '含税金额',  type: 'amount',  default: true, editable: true },
  { key: 'amountNoTax',label:'不含税金额',type: 'amount',  default: false, editable: true },
  { key: 'taxAmount', label: '税额',      type: 'amount',  default: false, editable: true },
  { key: 'name',      label: '文件名',    type: 'text',    default: false, editable: true },
  { key: 'copies',    label: '份数',      type: 'copies',  default: false, editable: true },
  { key: 'itemName',  label: '项目名称',  type: 'text',    default: false, editable: true },
  { key: 'invoiceRemark', label: '发票备注', type: 'text', default: false, editable: true },
  { key: 'note',      label: '备注',      type: 'text',    default: true, editable: true }
];

var _summaryOriginalData = []; // snapshot of original values when modal opens

function openSummaryModal() {
  var files = getCheckedFiles();
  if (!files.length) { toast('没有发票数据'); return; }

  // Snapshot original values for edited-cell highlighting
  _summaryOriginalData = files.map(function(f) {
    var snap = {};
    SUMMARY_FIELDS.forEach(function(field) {
      if (field.editable) snap[field.key] = getSummaryCellValue(f, field, 0);
    });
    return snap;
  });

  // Use persisted column selection (restored by loadSettings), or fall back to defaults
  if (!_summaryActiveCols || _summaryActiveCols.length === 0) {
    _summaryActiveCols = [];
    SUMMARY_FIELDS.forEach(function(f) { if (f.default) _summaryActiveCols.push(f.key); });
  }

  renderSummaryColumns();
  renderSummaryTable();

  // Reset rename panel UI
  document.getElementById('summaryRenamePanel').classList.add('hidden');
  document.getElementById('summaryRenameBtn').classList.remove('active');
  _renamePreview = [];
  document.getElementById('srpSep').value = _renameSeparator || '_';
  document.getElementById('srpError').style.display = 'none';
  // Highlight the matching preset button, or clear all if custom
  document.querySelectorAll('.srp-preset').forEach(function(p) { p.classList.remove('active'); });
  document.querySelectorAll('.srp-preset').forEach(function(p) {
    var keys = p.getAttribute('onclick');
    if (keys) {
      var match = keys.match(/\[([^\]]+)\]/);
      if (match) {
        var presetKeys = match[1].replace(/'/g, '').split(',');
        if (presetKeys.length === _renameTemplate.length && presetKeys.every(function(k, i) { return k === _renameTemplate[i]; })) {
          p.classList.add('active');
        }
      }
    }
  });

  document.getElementById('summaryModal').classList.remove('hidden');
}

function closeSummaryModal() {
  // Persist column selection via unified settings
  saveSettings();
  document.getElementById('summaryModal').classList.add('hidden');
}

// Render the column checkbox bar
function renderSummaryColumns() {
  var html = '';
  SUMMARY_FIELDS.forEach(function(f) {
    if (f.key === 'seq') return; // seq always shown, no toggle
    var checked = _summaryActiveCols.indexOf(f.key) >= 0 ? ' checked' : '';
    html += '<label class="summary-col-label"><input type="checkbox" data-key="' + f.key + '" ' + checked + ' onchange="onSummaryColToggle(this)">' + f.label + '</label>';
  });
  html += '<span class="summary-col-actions"><a onclick="summarySelectAll()">全选</a><a onclick="summaryDeselectAll()">取消全选</a></span>';
  document.getElementById('summaryColumns').innerHTML = html;
}

function onSummaryColToggle(cb) {
  var key = cb.dataset.key;
  var idx = _summaryActiveCols.indexOf(key);
  if (cb.checked && idx < 0) _summaryActiveCols.push(key);
  if (!cb.checked && idx >= 0) _summaryActiveCols.splice(idx, 1);
  renderSummaryTable();
}

function summarySelectAll() {
  _summaryActiveCols = [];
  SUMMARY_FIELDS.forEach(function(f) { if (f.key !== 'seq') _summaryActiveCols.push(f.key); });
  renderSummaryColumns();
  renderSummaryTable();
}

function summaryDeselectAll() {
  _summaryActiveCols = ['seq', 'invoiceNo'];
  renderSummaryColumns();
  renderSummaryTable();
}

// Get display value for a field on a fileObj
function getSummaryCellValue(fileObj, field, idx) {
  // 跨页发票非合计页：金额留空，避免与合计页重复展示/被误改（issue #40）
  if (isMultiPageDetail(fileObj) && field.type === 'amount') return '';
  switch (field.key) {
    case 'seq': return String(idx + 1);
    case 'invoiceType':
      return resolveInvoiceType(fileObj);
    case 'amountTax': return fileObj.amountTax > 0 ? fileObj.amountTax.toFixed(2) : '';
    case 'amountNoTax': return fileObj.amountNoTax > 0 ? fileObj.amountNoTax.toFixed(2) : '';
    case 'taxAmount': return fileObj.taxAmount > 0 ? fileObj.taxAmount.toFixed(2) : '';
    case 'copies': return String(fileObj.copies || 1);
    default: return String(fileObj[field.key] || '');
  }
}

// Sync edited value back to fileObj
function setSummaryCellValue(fileObj, field, value) {
  switch (field.key) {
    case 'amountTax': fileObj.amountTax = parseFloat(value) || 0; break;
    case 'amountNoTax': fileObj.amountNoTax = parseFloat(value) || 0; break;
    case 'taxAmount': fileObj.taxAmount = parseFloat(value) || 0; break;
    case 'copies': fileObj.copies = Math.max(1, parseInt(value) || 1); break;
    case 'invoiceType': break; // doesn't sync back (derived field)
    default: fileObj[field.key] = value; break;
  }
}

// Enter: next row same column / Shift+Enter: previous row same column
function onSummaryKeyNav(e, input) {
  if (e.key !== 'Enter') return;
  var shift = e.shiftKey;
  var idx = parseInt(input.dataset.idx);
  var key = input.dataset.key;
  var files = getCheckedFiles();
  if (shift ? idx <= 0 : idx >= files.length - 1) return;
  e.preventDefault();
  input.blur(); // triggers onchange → renderSummaryTable (sync) if value changed
  var target = document.querySelector('#summaryTable input[data-idx="' + (idx + (shift ? -1 : 1)) + '"][data-key="' + key + '"]');
  if (target) { target.focus(); target.select(); }
}

// Render the data table based on current column selection
function renderSummaryTable() {
  var files = getCheckedFiles();
  var visibleFields = SUMMARY_FIELDS.filter(function(f) { return _summaryActiveCols.indexOf(f.key) >= 0; });
  if (visibleFields.length === 0) { _summaryActiveCols = ['seq', 'invoiceNo', 'amountTax']; visibleFields = SUMMARY_FIELDS.filter(function(f) { return _summaryActiveCols.indexOf(f.key) >= 0; }); }

  // Table header
  var html = '<thead><tr>';
  visibleFields.forEach(function(f) {
    var cls = '';
    if (f.key === 'seq') cls = 'col-seq';
    else if (f.type === 'amount' || f.type === 'copies') cls = 'col-' + (f.type === 'amount' ? 'amount' : 'copies');
    else if (f.type === 'text') cls = 'col-text';
    html += '<th class="' + cls + '">' + f.label + '</th>';
  });
  html += '</tr></thead><tbody>';

  var totalAmountTax = 0, totalAmountNoTax = 0, totalTaxAmount = 0;
  files.forEach(function(fileObj, idx) {
    html += '<tr>';
    visibleFields.forEach(function(f) {
      var val = getSummaryCellValue(fileObj, f, idx);
      var cls = '';
      if (f.key === 'seq') cls = 'col-seq';
      else if (f.type === 'amount') cls = 'col-amount';
      else if (f.key === 'copies') cls = 'col-copies';
      else if (f.type === 'text') cls = 'col-text';

      if (!f.editable) {
        html += '<td class="' + cls + ' summary-cell-static" style="padding:6px 10px">' + escHtml(val) + '</td>';
      } else {
        var inputCls = 'summary-cell-input' + (f.type === 'amount' || f.key === 'copies' ? ' number' : '');
        var isEdited = _summaryOriginalData[idx] && _summaryOriginalData[idx][f.key] !== undefined && _summaryOriginalData[idx][f.key] !== val;
        if (isEdited) inputCls += ' edited';
        html += '<td class="' + cls + '"><input class="' + inputCls + '" value="' + escHtml(val) + '" data-idx="' + idx + '" data-key="' + f.key + '" onchange="onSummaryCellEdit(this)" onfocus="this.select()" onkeydown="onSummaryKeyNav(event, this)"></td>';
      }

      // 跨页发票只计合计页（issue #40），非合计页金额不参与合计行
      if (!isMultiPageDetail(fileObj)) {
        if (f.key === 'amountTax' && fileObj.amountTax > 0) totalAmountTax += fileObj.amountTax;
        if (f.key === 'amountNoTax' && fileObj.amountNoTax > 0) totalAmountNoTax += fileObj.amountNoTax;
        if (f.key === 'taxAmount' && fileObj.taxAmount > 0) totalTaxAmount += fileObj.taxAmount;
      }
    });
    html += '</tr>';
  });

  // Total row
  html += '<tr class="summary-total-row">';
  visibleFields.forEach(function(f, ci) {
    if (f.key === 'amountTax') {
      html += '<td class="col-amount"><span class="summary-total-cell">¥' + totalAmountTax.toFixed(2) + '</span></td>';
    } else if (f.key === 'amountNoTax') {
      html += '<td class="col-amount"><span class="summary-total-cell">¥' + totalAmountNoTax.toFixed(2) + '</span></td>';
    } else if (f.key === 'taxAmount') {
      html += '<td class="col-amount"><span class="summary-total-cell">¥' + totalTaxAmount.toFixed(2) + '</span></td>';
    } else if (ci === 0) {
      html += '<td class="col-seq summary-total-cell" style="padding:8px 10px">合计</td>';
    } else {
      html += '<td class="summary-total-cell" style="padding:8px 10px"></td>';
    }
  });
  html += '</tr>';

  html += '</tbody>';
  document.getElementById('summaryTable').innerHTML = html;

  // Update total below table
  var totalEl = document.getElementById('summaryTotal');
  totalEl.textContent = '共 ' + files.length + ' 张发票';
}

// Handle cell edit — sync back to fileObj + refresh all UI
function onSummaryCellEdit(input) {
  var idx = parseInt(input.dataset.idx);
  var key = input.dataset.key;
  var newVal = input.value;

  var files = getCheckedFiles();
  if (idx < 0 || idx >= files.length) return;

  var field = null;
  SUMMARY_FIELDS.forEach(function(f) { if (f.key === key) field = f; });
  if (!field) return;

  setSummaryCellValue(files[idx], field, newVal);

  // Rebuild table to sync all cells (including total row)
  renderSummaryTable();

  // Sync file list badges + bottom amount summary
  renderFileList();

  // Refresh preview in case amounts are overlaid
  updatePreview();

  // Auto-refresh rename preview if panel is open
  if (!document.getElementById('summaryRenamePanel').classList.contains('hidden')) {
    updateRenamePreview();
  }
}

// =====================================================
// Standard Excel (.xlsx / OOXML) Builder — zero external dependencies
// =====================================================
function _xlsxXmlEsc(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function _xlsxColName(colIdx) {
  var name = '';
  var n = colIdx + 1;
  while (n > 0) {
    var rem = (n - 1) % 26;
    name = String.fromCharCode(65 + rem) + name;
    n = Math.floor((n - 1) / 26);
  }
  return name;
}

function _xlsxCrc32(bytes) {
  var crc = 0xFFFFFFFF;
  for (var i = 0; i < bytes.length; i++) {
    crc ^= bytes[i];
    for (var j = 0; j < 8; j++) {
      crc = (crc >>> 1) ^ (0xEDB88320 & (-(crc & 1)));
    }
  }
  return (crc ^ 0xFFFFFFFF) >>> 0;
}

function _xlsxBuildZip(entries) {
  var enc = new TextEncoder();
  var localParts = [];
  var centralParts = [];
  var offset = 0;

  entries.forEach(function(entry) {
    var nameBytes = enc.encode(entry.name);
    var dataBytes = typeof entry.data === 'string' ? enc.encode(entry.data) : entry.data;
    var crc = _xlsxCrc32(dataBytes);

    var localHeader = new Uint8Array(30 + nameBytes.length);
    var lv = new DataView(localHeader.buffer);
    lv.setUint32(0, 0x04034b50, true);
    lv.setUint16(4, 20, true);
    lv.setUint16(6, 0x0800, true); // UTF-8 filename
    lv.setUint16(8, 0, true);      // STORE
    lv.setUint16(10, 0, true);
    lv.setUint16(12, 0, true);
    lv.setUint32(14, crc, true);
    lv.setUint32(18, dataBytes.length, true);
    lv.setUint32(22, dataBytes.length, true);
    lv.setUint16(26, nameBytes.length, true);
    lv.setUint16(28, 0, true);
    localHeader.set(nameBytes, 30);

    localParts.push(localHeader, dataBytes);

    var centralHeader = new Uint8Array(46 + nameBytes.length);
    var cv = new DataView(centralHeader.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint16(8, 0x0800, true);
    cv.setUint16(10, 0, true);
    cv.setUint16(12, 0, true);
    cv.setUint16(14, 0, true);
    cv.setUint32(16, crc, true);
    cv.setUint32(20, dataBytes.length, true);
    cv.setUint32(24, dataBytes.length, true);
    cv.setUint16(28, nameBytes.length, true);
    cv.setUint16(30, 0, true);
    cv.setUint16(32, 0, true);
    cv.setUint16(34, 0, true);
    cv.setUint16(36, 0, true);
    cv.setUint32(38, 0, true);
    cv.setUint32(42, offset, true);
    centralHeader.set(nameBytes, 46);

    centralParts.push(centralHeader);
    offset += localHeader.length + dataBytes.length;
  });

  var centralSize = centralParts.reduce(function(sum, p) { return sum + p.length; }, 0);
  var eocd = new Uint8Array(22);
  var ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(4, 0, true);
  ev.setUint16(6, 0, true);
  ev.setUint16(8, entries.length, true);
  ev.setUint16(10, entries.length, true);
  ev.setUint32(12, centralSize, true);
  ev.setUint32(16, offset, true);
  ev.setUint16(20, 0, true);

  var totalLen = offset + centralSize + eocd.length;
  var out = new Uint8Array(totalLen);
  var pos = 0;
  localParts.forEach(function(p) { out.set(p, pos); pos += p.length; });
  centralParts.forEach(function(p) { out.set(p, pos); pos += p.length; });
  out.set(eocd, pos);
  return out;
}

function _xlsxBytesToBase64(bytes) {
  var chunks = [];
  var step = 0x8000;
  for (var i = 0; i < bytes.length; i += step) {
    chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + step)));
  }
  return btoa(chunks.join(''));
}

function buildSummaryXlsxBytes(visibleFields, files) {
  var numericKeys = { amountTax: true, amountNoTax: true, taxAmount: true };
  var colWidths = visibleFields.map(function(f) { return Math.max(10, f.label.length * 2 + 4); });
  function trackWidth(ci, text) {
    var s = String(text == null ? '' : text);
    var w = 0;
    for (var k = 0; k < s.length; k++) w += s.charCodeAt(k) > 255 ? 2 : 1.1;
    colWidths[ci] = Math.min(48, Math.max(colWidths[ci], Math.ceil(w) + 3));
  }

  var rowXmlList = [];
  // 第 1 行：表头（样式 1：加粗浅青绿底色）
  var headerCells = visibleFields.map(function(f, ci) {
    var ref = _xlsxColName(ci) + '1';
    return '<c r="' + ref + '" s="1" t="inlineStr"><is><t>' + _xlsxXmlEsc(f.label) + '</t></is></c>';
  }).join('');
  rowXmlList.push('<row r="1" ht="22" customHeight="1">' + headerCells + '</row>');

  // 数据行（样式 0：文本；样式 2：0.00 金额数字）
  files.forEach(function(fileObj, idx) {
    var rowNo = idx + 2;
    var cells = visibleFields.map(function(f, ci) {
      var ref = _xlsxColName(ci) + rowNo;
      var val = getSummaryCellValue(fileObj, f, idx);
      trackWidth(ci, val);
      if (numericKeys[f.key] && val !== '' && !isNaN(Number(val))) {
        return '<c r="' + ref + '" s="2"><v>' + Number(val) + '</v></c>';
      }
      return '<c r="' + ref + '" s="0" t="inlineStr"><is><t>' + _xlsxXmlEsc(val) + '</t></is></c>';
    }).join('');
    rowXmlList.push('<row r="' + rowNo + '">' + cells + '</row>');
  });

  // 合计行（样式 3：加粗文本；样式 4：加粗 0.00 金额数字）
  var sumFiles = files.filter(function(f) { return !isMultiPageDetail(f); });
  var totalAmountTax = sumFiles.reduce(function(s, f) { return s + (f.amountTax || 0); }, 0);
  var totalAmountNoTax = sumFiles.reduce(function(s, f) { return s + (f.amountNoTax || 0); }, 0);
  var totalTaxAmount = sumFiles.reduce(function(s, f) { return s + (f.taxAmount || 0); }, 0);
  var totalRowNo = files.length + 2;
  var totalCells = visibleFields.map(function(f, ci) {
    var ref = _xlsxColName(ci) + totalRowNo;
    if (f.key === 'amountTax') { trackWidth(ci, totalAmountTax.toFixed(2)); return '<c r="' + ref + '" s="4"><v>' + Number(totalAmountTax.toFixed(2)) + '</v></c>'; }
    if (f.key === 'amountNoTax') { trackWidth(ci, totalAmountNoTax.toFixed(2)); return '<c r="' + ref + '" s="4"><v>' + Number(totalAmountNoTax.toFixed(2)) + '</v></c>'; }
    if (f.key === 'taxAmount') { trackWidth(ci, totalTaxAmount.toFixed(2)); return '<c r="' + ref + '" s="4"><v>' + Number(totalTaxAmount.toFixed(2)) + '</v></c>'; }
    if (ci === 0) return '<c r="' + ref + '" s="3" t="inlineStr"><is><t>合计</t></is></c>';
    return '<c r="' + ref + '" s="3" t="inlineStr"><is><t></t></is></c>';
  }).join('');
  rowXmlList.push('<row r="' + totalRowNo + '" ht="21" customHeight="1">' + totalCells + '</row>');

  var colsXml = '<cols>' + colWidths.map(function(w, ci) {
    return '<col min="' + (ci + 1) + '" max="' + (ci + 1) + '" width="' + w + '" customWidth="1"/>';
  }).join('') + '</cols>';

  var sheetXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' +
    colsXml +
    '<sheetData>' + rowXmlList.join('') + '</sheetData>' +
    '</worksheet>';

  var stylesXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' +
    '<fonts count="2">' +
      '<font><sz val="11"/><name val="Microsoft YaHei"/></font>' +
      '<font><b/><sz val="11"/><name val="Microsoft YaHei"/></font>' +
    '</fonts>' +
    '<fills count="3">' +
      '<fill><patternFill patternType="none"/></fill>' +
      '<fill><patternFill patternType="gray125"/></fill>' +
      '<fill><patternFill patternType="solid"><fgColor rgb="FFE6F7F2"/><bgColor indexed="64"/></patternFill></fill>' +
    '</fills>' +
    '<borders count="2">' +
      '<border><left/><right/><top/><bottom/><diagonal/></border>' +
      '<border><left/><right/><top style="thin"><color rgb="FF066F60"/></top><bottom/><diagonal/></border>' +
    '</borders>' +
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>' +
    '<cellXfs count="5">' +
      '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>' +
      '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="center"/></xf>' +
      '<xf numFmtId="2" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' +
      '<xf numFmtId="0" fontId="1" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1"/>' +
      '<xf numFmtId="2" fontId="1" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyNumberFormat="1"/>' +
    '</cellXfs>' +
    '</styleSheet>';

  var workbookXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">' +
    '<sheets><sheet name="票据汇总" sheetId="1" r:id="rId1"/></sheets>' +
    '</workbook>';

  var workbookRelsXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>' +
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>' +
    '</Relationships>';

  var rootRelsXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>' +
    '</Relationships>';

  var contentTypesXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>' +
    '<Default Extension="xml" ContentType="application/xml"/>' +
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>' +
    '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' +
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>' +
    '</Types>';

  return _xlsxBuildZip([
    { name: '[Content_Types].xml', data: contentTypesXml },
    { name: '_rels/.rels', data: rootRelsXml },
    { name: 'xl/workbook.xml', data: workbookXml },
    { name: 'xl/_rels/workbook.xml.rels', data: workbookRelsXml },
    { name: 'xl/styles.xml', data: stylesXml },
    { name: 'xl/worksheets/sheet1.xml', data: sheetXml }
  ]);
}

// Export to standard Excel (.xlsx)
async function exportSummaryExcel() {
  var files = getCheckedFiles();
  if (!files.length) { toast('没有发票数据可导出'); return; }

  var visibleFields = SUMMARY_FIELDS.filter(function(f) { return _summaryActiveCols.indexOf(f.key) >= 0; });
  if (visibleFields.length === 0) return;

  var xlsxBytes = buildSummaryXlsxBytes(visibleFields, files);

  if (isTauri && invoke) {
    try {
      var defaultDir = '';
      try { defaultDir = await invoke('get_downloads_dir'); } catch(e) {}
      var ts = new Date();
      var tsStr = ts.getFullYear() + String(ts.getMonth()+1).padStart(2,'0') + String(ts.getDate()).padStart(2,'0') + '_' + String(ts.getHours()).padStart(2,'0') + String(ts.getMinutes()).padStart(2,'0');
      var defaultName = '发票汇总表_' + tsStr + '.xlsx';
      var savePath = await invoke('plugin:dialog|save', {
        options: {
          title: '保存汇总表',
          defaultPath: defaultDir ? (defaultDir + (defaultDir.endsWith('\\')||defaultDir.endsWith('/')?'':'\\') + defaultName) : defaultName,
          filters: [{ name: 'Excel 工作簿', extensions: ['xlsx'] }]
        }
      });
      if (!savePath) return;
      await invoke('write_binary_file', { path: savePath, base64Content: _xlsxBytesToBase64(xlsxBytes) });
      closeSummaryModal();
      var dirPath = savePath.substring(0, Math.max(savePath.lastIndexOf('\\'), savePath.lastIndexOf('/')));
      try { await invoke('open_file', { path: dirPath }); } catch(e) {}
      toast('已保存 Excel: ' + savePath);
      if (dirPath) localStorage.setItem('ticketchan-save-dir', dirPath);
    } catch(e) {
      toast('导出失败: ' + e);
    }
  } else {
    var blob = new Blob([xlsxBytes], { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a'); a.href = url; a.download = '发票汇总表.xlsx';
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    URL.revokeObjectURL(url);
    closeSummaryModal();
    toast('Excel 汇总表已导出');
  }
}
var exportSummaryCsv = exportSummaryExcel;

function csvEscape(val) {
  var s = String(val || '');
  // ≥15 位纯数字（发票号/税号）用文本公式 ="..." 包裹：Excel 打开 CSV 时会自动转数字，
  // 超 15 位精度截断变科学计数法（如 2.6952E+19），普通双引号是 CSV 字段边界、剥掉后照样转（issue #49）
  if (/^\d{15,}$/.test(s)) return '="' + s + '"';
  if (/[",\r\n]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
  return s;
}

// =====================================================
// Batch File Rename (v2.0.5)
// =====================================================
var _renamePreview = [];

var RENAME_FIELDS = [
  { key: 'amountTax',       label: '含税金额'   },
  { key: 'amountNoTax',     label: '不含税金额' },
  { key: 'taxAmount',       label: '税额'       },
  { key: 'sellerName',      label: '销售方名称' },
  { key: 'sellerCreditCode',label: '销售方税号' },
  { key: 'buyerName',       label: '购买方名称' },
  { key: 'buyerCreditCode', label: '购买方税号' },
  { key: 'invoiceNo',       label: '发票号码'   },
  { key: 'invoiceDate',     label: '开票日期'   },
  { key: 'invoiceType',     label: '发票类型'   },
  { key: 'itemName',        label: '项目名称'   },
  { key: 'invoiceRemark',   label: '发票备注'   },
  { key: 'note',           label: '备注'       },
];

function toggleSummaryRename() {
  var panel = document.getElementById('summaryRenamePanel');
  var btn = document.getElementById('summaryRenameBtn');
  var isHidden = panel.classList.toggle('hidden');
  btn.classList.toggle('active', !isHidden);
  if (!isHidden) {
    renderRenameFields();
    updateRenamePreview();
    // Scroll panel into view
    setTimeout(function() { panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }, 50);
  }
}

function onRenamePresetClick(templateKeys, btn) {
  var presets = document.querySelectorAll('.srp-preset');
  presets.forEach(function(p) { p.classList.remove('active'); });
  if (btn) btn.classList.add('active');
  _renameTemplate = templateKeys;
  renderRenameFields();
  updateRenamePreview();
}

function renderRenameFields() {
  var html = '';
  RENAME_FIELDS.forEach(function(f) {
    var checked = _renameTemplate.indexOf(f.key) >= 0 ? ' checked' : '';
    html += '<label class="srp-field-item"><input type="checkbox" id="srpChk_' + f.key + '"' + checked + ' onchange="onRenameFieldToggle(\'' + f.key + '\')">' + escHtml(f.label) + '</label>';
  });
  html += '<span class="srp-field-actions"><a onclick="renameFieldsClear()">清除</a></span>';
  // Show current template order as hint
  var orderHint = _renameTemplate.map(function(key) {
    var f = RENAME_FIELDS.find(function(rf) { return rf.key === key; });
    return f ? f.label : key;
  }).join(' → ');
  html += '<div class="srp-order-hint">' + (orderHint || '请勾选字段') + '</div>';
  document.getElementById('srpFields').innerHTML = html;
}

function onRenameFieldToggle(key) {
  var cb = document.getElementById('srpChk_' + key);
  if (cb.checked) {
    // Append to end — later checked = later in filename
    if (_renameTemplate.indexOf(key) < 0) _renameTemplate.push(key);
  } else {
    _renameTemplate = _renameTemplate.filter(function(k) { return k !== key; });
  }
  renderRenameFields();
  updateRenamePreview();
}

function renameFieldsClear() {
  _renameTemplate = [];
  renderRenameFields();
  updateRenamePreview();
}

function sanitizeFileName(str) {
  if (!str) return '';
  var s = String(str);
  // Replace illegal characters for Windows filenames
  s = s.replace(/[\\/:*?"<>|]/g, '-');
  // Collapse repeated dots (path traversal safeguard)
  s = s.replace(/\.\.+/g, '.');
  // Remove leading/trailing whitespace and dots
  s = s.replace(/^[\s.]+/, '').replace(/[\s.]+$/, '');
  // Truncate to 200 chars (leaves room for extension + conflict suffix)
  if (s.length > 200) s = s.substring(0, 200);
  return s;
}

function buildNewFileName(fileObj) {
  if (!fileObj || !fileObj.name) return null;
  var parts = [];
  _renameTemplate.forEach(function(key) {
    var fieldDef = RENAME_FIELDS.find(function(f) { return f.key === key; }) ||
                   SUMMARY_FIELDS.find(function(f) { return f.key === key; });
    if (!fieldDef) return;
    var val = getSummaryCellValue(fileObj, fieldDef, 0);
    var clean = sanitizeFileName(val);
    if (clean) parts.push(clean);
  });
  if (parts.length === 0) return null;
  var newBase = parts.join(_renameSeparator);
  if (!newBase) return null;
  var extMatch = fileObj.name.match(/\.([^.]+)$/i);
  var ext = extMatch ? '.' + extMatch[1].toLowerCase() : '';
  return newBase + ext;
}

function updateRenamePreview() {
  _renameSeparator = document.getElementById('srpSep').value || '_';
  var files = getCheckedFiles();
  var preview = [];
  var okCount = 0, warnCount = 0, skipCount = 0;
  var seenPaths = {}; // dedup by source path — same PDF file has multiple pages

  files.forEach(function(fileObj) {
    // Use _filePath (for images/OFD) or _pdfPath (for PDF pages) as rename source
    var srcPath = fileObj._filePath || fileObj._pdfPath || '';
    if (!srcPath) {
      preview.push({ fileObj: fileObj, oldName: fileObj.name, newName: null, status: 'skip', reason: '无文件路径' });
      skipCount++;
      return;
    }
    // Same source file already processed (multi-page PDF)? Skip subsequent pages
    if (seenPaths[srcPath]) {
      preview.push({ fileObj: fileObj, oldName: fileObj.name, newName: null, status: 'skip', reason: '同文件已处理' });
      skipCount++;
      return;
    }
    var newName = buildNewFileName(fileObj);
    if (!newName) {
      preview.push({ fileObj: fileObj, oldName: fileObj.name, newName: null, status: 'skip', reason: '字段为空' });
      skipCount++;
      return;
    }
    if (newName === fileObj.name) {
      preview.push({ fileObj: fileObj, oldName: fileObj.name, newName: newName, status: 'ok', reason: '已匹配' });
      okCount++;
      seenPaths[srcPath] = true;
      return;
    }
    // Check for conflicts among preview entries
    var conflict = preview.find(function(p) { return p.newName === newName && p.status === 'ok'; });
    if (conflict) {
      warnCount++;
      preview.push({ fileObj: fileObj, oldName: fileObj.name, newName: newName, status: 'conflict' });
      seenPaths[srcPath] = true;
      return;
    }
    preview.push({ fileObj: fileObj, oldName: fileObj.name, newName: newName, status: 'ok' });
    okCount++;
    seenPaths[srcPath] = true;
  });

  // Resolve conflicts with sequence numbers
  resolveNameConflicts(preview);

  _renamePreview = preview;

  // Render preview table
  var hasNote = _renameTemplate.indexOf('note') >= 0;
  var html = '<table class="srp-preview-table"><thead><tr><th class="srp-status"></th><th>原文件名</th>'
    + (hasNote ? '<th class="srp-note-col">备注</th>' : '')
    + '<th>新文件名</th></tr></thead><tbody>';
  var execCount = 0;
  preview.forEach(function(p, pIdx) {
    var statusIcon = '', statusCls = '';
    switch (p.status) {
      case 'ok':     statusIcon = (p.reason === '已匹配' ? '✓' : '→'); statusCls = p.reason === '已匹配' ? 'srp-status-skip' : 'srp-status-ok'; break;
      case 'conflict': statusIcon = '⚠'; statusCls = 'srp-status-warn'; break;
      case 'skip':   statusIcon = '✗'; statusCls = 'srp-status-error'; break;
    }
    var noteCell = '';
    if (hasNote) {
      var noteVal = p.fileObj.note || '';
      noteCell = '<td class="srp-note-col"><input type="text" value="' + escHtml(noteVal) + '" class="srp-note-input" data-idx="' + pIdx + '" placeholder="备注" oninput="onRenameNoteInput(this)"></td>';
    }
    html += '<tr><td class="srp-status ' + statusCls + '">' + statusIcon + '</td><td>' + escHtml(p.oldName) + '</td>'
      + noteCell
      + '<td>' + escHtml(p.newName || '— 跳过 —') + '</td></tr>';
    if (p.status === 'ok' && p.reason !== '已匹配') execCount++;
    if (p.status === 'conflict') execCount++;
  });
  html += '</tbody></table>';

  // If no files or all files are skipped, show guide tip
  if (preview.length === 0) {
    html += '<div class="srp-guide">没有勾选的发票。请先在文件列表中勾选需要重命名的发票</div>';
  } else if (okCount === 0 && execCount === 0) {
    var allNoPath = preview.every(function(p) { return p.reason === '无文件路径'; });
    if (allNoPath) {
      html += '<div class="srp-guide">未找到文件路径，请通过「拖入文件」方式加载发票</div>';
    } else {
      html += '<div class="srp-guide">暂无可用字段。请先在汇总表中核对金额和销售方，编辑后预览自动刷新</div>';
    }
  }
  document.getElementById('srpPreview').innerHTML = html;

  var execBtn = document.getElementById('srpExecBtn');
  execBtn.textContent = '执行重命名 (' + execCount + ')';
  execBtn.disabled = execCount === 0;

  // Hide error div
  document.getElementById('srpError').style.display = 'none';
}

var _renameNoteTimer = 0;
var _renameNoteDirty = false;
function onRenameNoteInput(input) {
  var idx = parseInt(input.dataset.idx);
  var pv = _renamePreview[idx];
  if (!pv || !pv.fileObj) return;
  pv.fileObj.note = input.value;
  _renameNoteDirty = true;
  clearTimeout(_renameNoteTimer);
  _renameNoteTimer = setTimeout(function() {
    updateRenamePreview();
    if (!document.getElementById('summaryModal').classList.contains('hidden')) {
      renderSummaryTable();
    }
    _renameNoteDirty = false;
  }, 300);
}

function resolveNameConflicts(preview) {
  var seen = {};
  // First pass: mark all existing names (from non-skip entries)
  preview.forEach(function(p) {
    if (p.newName && p.status !== 'skip') {
      seen[p.newName] = (seen[p.newName] || 0) + 1;
    }
  });
  // Second pass: for names that appear >1 times, add _2, _3 suffixes
  var counter = {};
  preview.forEach(function(p) {
    if (p.status === 'skip' || !p.newName) return;
    if (seen[p.newName] <= 1) return;
    counter[p.newName] = (counter[p.newName] || 0) + 1;
    if (counter[p.newName] > 1) {
      var extMatch = p.newName.match(/\.([^.]+)$/i);
      var base = extMatch ? p.newName.substring(0, p.newName.length - extMatch[0].length) : p.newName;
      var ext = extMatch ? extMatch[0] : '';
      p.newName = base + '_' + counter[p.newName] + ext;
      p.status = 'conflict';
    }
  });
}

async function executeRename() {
  if (_renameNoteDirty) { updateRenamePreview(); _renameNoteDirty = false; }
  var execList = _renamePreview.filter(function(p) {
    return (p.status === 'ok' && p.reason !== '已匹配') || p.status === 'conflict';
  });
  if (!execList.length) { toast('没有需要重命名的文件'); return; }

  var execBtn = document.getElementById('srpExecBtn');
  execBtn.disabled = true;
  execBtn.textContent = '重命名中...';

  var successCount = 0, failCount = 0;
  var errors = [];

  for (var i = 0; i < execList.length; i++) {
    var p = execList[i];
    // Use _filePath (images/OFD) or _pdfPath (PDF pages) as rename source
    var srcPath = p.fileObj._filePath || p.fileObj._pdfPath || '';
    var srcDir = srcPath.substring(0, Math.max(srcPath.lastIndexOf('\\'), srcPath.lastIndexOf('/')));
    var newPath = srcDir + (srcDir.endsWith('\\') || srcDir.endsWith('/') ? '' : '\\') + p.newName;

    try {
      var isBrowserMode = !isTauri || !invoke;
      if (!isBrowserMode) {
        await invoke('rename_file', { srcPath: srcPath, destPath: newPath });
      } else {
        // Browser testing fallback — only update display name, not file paths
        console.log('[rename]', p.oldName, '→', p.newName);
      }

      // Success — update all references
      var oldName = p.fileObj.name;
      p.fileObj.name = p.newName;
      if (!isBrowserMode) {
        if (p.fileObj._filePath) p.fileObj._filePath = newPath;
        // Sync _pdfPath for all pages sharing the same source (multi-page PDF)
        var oldPdf = srcPath;
        S.files.forEach(function(f) {
          if (f._pdfPath === oldPdf) f._pdfPath = newPath;
          if (f._filePath === oldPdf && f !== p.fileObj) f._filePath = newPath;
        });
      }

      // Migrate _fileAdjMap (per-file slot adjustments)
      if (S._fileAdjMap && S._fileAdjMap[oldName]) {
        S._fileAdjMap[p.newName] = S._fileAdjMap[oldName];
        delete S._fileAdjMap[oldName];
      }
      // Migrate _notesMap (per-file notes)
      if (S._notesMap && S._notesMap[oldName] !== undefined) {
        S._notesMap[p.newName] = S._notesMap[oldName];
        delete S._notesMap[oldName];
      }
      // Migrate _printedMap (per-file printed state, keyed by file path)
      if (!isBrowserMode && _printedMap[srcPath] !== undefined) {
        _printedMap[newPath] = _printedMap[srcPath];
        delete _printedMap[srcPath];
      }

      successCount++;
    } catch(e) {
      failCount++;
      errors.push({ oldName: p.oldName, error: String(e) });
    }
  }

  // Refresh UI
  renderFileList();
  renderSummaryTable();
  saveSettings();

  // Report result
  var msg = '重命名完成：成功 ' + successCount + ' 个';
  if (failCount > 0) msg += '，失败 ' + failCount + ' 个';
  toast(msg, failCount > 0 ? 5000 : 3000);

  if (errors.length > 0) {
    var errDiv = document.getElementById('srpError');
    errDiv.style.display = 'block';
    errDiv.innerHTML = '<strong>失败详情：</strong><br>' + errors.map(function(e) { return escHtml(e.oldName) + ': ' + escHtml(e.error); }).join('<br>');
  }

  // Update preview to reflect new state
  updateRenamePreview();
}


function bindFooterTextEvent() {
  var el = document.getElementById('footerText');
  if (el) el.addEventListener('input', function() { updatePreview(); });
}
