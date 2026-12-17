// 纸型只保存名称与物理宽高，不携带排版、文件、打印机或分组设置。
var savedPapers = [];

function savedPaper(id) {
  return savedPapers.find(function(paper) { return paper.id === id; });
}

function validPaperMm(mm) {
  return Number.isFinite(mm) && mm >= 10 && mm <= 3276.7;
}

function paperNameKey(name) {
  return name.trim().normalize('NFKC').toLowerCase();
}

function loadSavedPapers(items) {
  var ids = new Set(), names = new Set(), result = [];
  if (!Array.isArray(items)) return result;
  items.forEach(function(p) {
    if (!p || typeof p.id !== 'string' || !/^saved-[\w-]{1,80}$/.test(p.id) || ids.has(p.id) ||
        typeof p.name !== 'string' || p.name.length > 48 || !validPaperMm(p.w) || !validPaperMm(p.h)) return;
    var key = paperNameKey(p.name);
    if (!key || names.has(key)) return;
    ids.add(p.id);
    names.add(key);
    result.push({ id: p.id, name: p.name.trim(), w: p.w, h: p.h });
  });
  return result;
}

function appendSavedPaperOptions(select, forGroup) {
  if (!savedPapers.length) return;
  var group = document.createElement('optgroup');
  group.label = '我的常用纸型';
  var pixels = !forGroup && getPaperUnit() === 'px';
  savedPapers.forEach(function(p) {
    var size = pixels ? paperMmToPx(p.w) + ' × ' + paperMmToPx(p.h) + ' px' : p.w + ' × ' + p.h + ' mm';
    var option = new Option(p.name + ' · ' + size, p.id);
    if (forGroup && !fitsGroupPaper(p)) {
      option.disabled = true;
      option.text += '（仅手动排版）';
    }
    group.append(option);
  });
  select.add(group, select.firstElementChild);
}

function syncPaperPresetActions(ps) {
  var named = !!savedPaper(ps);
  document.getElementById('paperPresetActions').hidden = ps !== 'custom' && !named;
  document.getElementById('savePaperPreset').hidden = named;
  document.getElementById('renamePaperPreset').hidden = !named;
  document.getElementById('deletePaperPreset').hidden = !named;
}

// 用户明确保存时立即落盘。只合入纸型字段，不让启动期间尚未恢复的文件和单票设置覆盖旧值。
function commitPaperPresets(next, changes) {
  if (_importingSettings) return false;
  try {
    var current = JSON.parse(localStorage.getItem('ticketchan-settings') || '{}');
    localStorage.setItem('ticketchan-settings', JSON.stringify({
      ...current, ...collectPaperSettings(), ...changes, savedPapers: next
    }));
  } catch (error) {
    return false;
  }
  savedPapers = next;
  renderPaperOptions();
  return true;
}

function openPaperPresetDialog(forGroup) {
  var select = document.getElementById('paperSize');
  var preset = !forGroup && savedPaper(select.value);
  var size;
  if (forGroup) {
    if (isActiveGroupLocked('保存纸型')) return;
    var width = document.getElementById('autoCustomW'), height = document.getElementById('autoCustomH');
    if (!width || !height) return;
    size = { w: width.valueAsNumber, h: height.valueAsNumber };
    if (!fitsGroupPaper(size)) { toast('请输入 10 至 1000 毫米的纸张宽度和高度。'); return; }
  } else {
    if (!preset && (select.value !== 'custom' || !hasValidCustomPaper())) {
      toast('请先填写有效的自定义纸张宽度和高度。');
      return;
    }
    size = preset || getPaperDimensions();
  }
  var dialog = document.getElementById('paperPresetDialog');
  var input = document.getElementById('paperPresetName');
  document.getElementById('paperPresetHeading').textContent = preset ? '重命名纸型' : '保存为常用纸型';
  document.getElementById('paperPresetSize').textContent = size.w + ' × ' + size.h + ' mm';
  input.value = preset ? preset.name : '';
  input.setCustomValidity('');
  var error = document.getElementById('paperPresetError');
  error.textContent = '';
  var groupKey = forGroup ? activeInvoiceGroup : '';
  dialog.querySelector('form').onsubmit = function(event) {
    event.preventDefault();
    error.textContent = '';
    var name = input.value.trim();
    var duplicate = savedPapers.some(function(p) {
      return p !== preset && paperNameKey(p.name) === paperNameKey(name);
    });
    if (!name || name.length > input.maxLength || duplicate) {
      input.setCustomValidity(duplicate ? '已有同名纸型，请换个名称。' : '请输入 1 至 48 个字符的纸型名称。');
      input.reportValidity();
      return;
    }
    if (forGroup && (!isAutoGroupsActive() || groupKey !== activeInvoiceGroup || isActiveGroupLocked())) {
      dialog.close();
      toast('当前分组已变化，请重新选择纸型。');
      return;
    }
    var id = preset ? preset.id : 'saved-' + crypto.getRandomValues(new Uint32Array(4)).join('-');
    var item = { id: id, name: name, w: size.w, h: size.h };
    var next = preset ? savedPapers.map(function(p) { return p === preset ? item : p; }) : savedPapers.concat(item);
    if (!commitPaperPresets(next, forGroup ? {} : { paperSize: id })) {
      error.textContent = '纸型未保存，请检查本机存储后重试。';
      input.focus();
      return;
    }
    dialog.close();
    if (forGroup) {
      setGroupOutputPaper(id);
      document.getElementById('autoOutputPaper').focus();
    } else {
      select.value = id;
      syncPaperPresetActions(id);
      document.getElementById('customPaperRow').style.display = 'none';
      updatePreview();
      select.focus();
    }
  };
  dialog.showModal();
  input.select();
}

function deleteCurrentPaperPreset() {
  var select = document.getElementById('paperSize');
  var preset = savedPaper(select.value);
  if (!preset || !confirm('删除常用纸型「' + preset.name + '」？当前尺寸将保留为自定义。')) return;
  var size = getPaperDimensions();
  var pixels = getPaperUnit() === 'px';
  var changes = {
    paperSize: 'custom', customPaperMm: pixels ? size : undefined,
    customW: String(pixels ? paperMmToPx(size.w) : size.w),
    customH: String(pixels ? paperMmToPx(size.h) : size.h)
  };
  if (!commitPaperPresets(savedPapers.filter(function(p) { return p !== preset; }), changes)) {
    toast('删除失败，请检查本机存储后重试。');
    return;
  }
  select.value = 'custom';
  customPaperMm = changes.customPaperMm;
  document.getElementById('customW').value = changes.customW;
  document.getElementById('customH').value = changes.customH;
  onPaperChange();
  select.focus();
}
