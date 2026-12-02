const el = id => document.getElementById(id);
const names = ['办公用品示例', '材料示例'];
const formats = ['A4', '凭证纸'];
const sizes = ['210 × 297 mm', '240 × 140 mm'];
const media = matchMedia('(max-width:1050px)');
let paper, selected, groups, step, phase, active, timer, recognized;
function reset() {
  clearTimeout(timer);
  paper = [0, 1]; selected = 0; groups = []; step = 0; phase = 'ready'; active = false; recognized = false;
  el('batch').hidden = true; el('empty').hidden = false; el('results').hidden = true;
  el('recognize').disabled = false; el('recognize').hidden = false;
  const desktop = el('platform').selectedIndex === 1;
  el('listTab').textContent = desktop ? '票据汇总' : '发票清单';
  el('list').querySelector('h2').textContent = desktop ? '票据汇总' : '本批清单';
  el('recognize').hidden = desktop; el('results').hidden = !desktop;
  el('progress').textContent = desktop ? '本机汇总 · 2 份票据' : '2 份票据可直接排版，也可以生成清单。';
  tab(false); responsive();
}
function responsive(open = false) {
  el('params').hidden = media.matches && !open;
  el('drawer').hidden = !media.matches || !active || el('workspace').hidden;
  el('closeParams').hidden = !media.matches;
}
function tab(print) {
  el('workspace').hidden = !print; el('list').hidden = print;
  el('printTab').setAttribute('aria-pressed', print); el('listTab').setAttribute('aria-pressed', !print);
  responsive();
}
function render() {
  const p = paper[selected];
  el('queue').replaceChildren(...names.map((name,i) => {
    const button = document.createElement('button');
    button.textContent = name + ' · ' + formats[paper[i]];
    button.setAttribute('aria-pressed', i === selected);
    button.onclick = () => { selected = i; render(); };
    return button;
  }));
  el('dimension').textContent = '原页 ' + (selected ? '210 × 140' : '210 × 297') + ' → 输出 ' + sizes[p]; el('paper').selectedIndex = p;
  el('sheet').style.aspectRatio = p ? '240 / 140' : '210 / 297';
  el('sheet').style.maxWidth = p ? '373px' : '200px';
  el('ticket').style.width = p && selected === 1 ? '87.5%' : '100%';
  el('item').textContent = names[selected]; el('amount').textContent = selected ? '¥80.00' : '¥120.00';
  el('alignment').textContent = p && selected === 1 ? '原尺寸居中 · 左右各 15 mm' : '居中排版';
  el('paper').disabled = phase !== 'ready';
  const requested = +el('first').value;
  if (phase === 'ready') {
    groups = [...new Set(paper)];
    if (groups.includes(requested)) groups.sort((a,b) => Number(b === requested) - Number(a === requested));
  }
  el('first').replaceChildren(...groups.map(g => new Option(formats[g],g)));
  el('first').disabled = groups.length < 2 || phase !== 'ready';
  el('groups').replaceChildren(...groups.map((id, index) => {
    const row = document.createElement('li');
    const pages = paper.filter(value => value === id).length;
    const state = index < step || phase === 'done' ? '已确认出纸' : index > step ? '等待换纸' : '当前组';
    row.textContent = formats[id] + '（' + sizes[id] + '） · ' + pages + ' 页 · ' + state;
    if (index === step && phase !== 'done') row.setAttribute('aria-current', 'step');
    return row;
  }));
  const group = formats[groups[step]], next = formats[groups[step+1]];
  const sent = el('platform').selectedIndex ? '已提交打印队列' : '已打开打印窗口';
  const statuses = {
    ready: '本批 ' + groups.length + ' 组，' + names.length + ' 页。请先装入' + group + '。',
    sent: group + '组' + sent + '。' + (next ? '请等本组出纸完毕，再换入' + next + '（' + sizes[groups[step+1]] + '）。' : '请核对最后一组是否已出纸。'),
    paused: '已暂停。可重试当前组，或在核对出纸后继续。',
    done: '已确认全部出纸。'
  };
  el('status').textContent = statuses[phase];
  el('send').hidden = phase === 'done';
  el('send').textContent = phase === 'ready' ? '打印' + group + '组' : next ? '已换好纸，打印' + next + '组' : '确认本组已出纸';
  el('retry').hidden = phase === 'ready';
  el('retry').textContent = '重打' + group + '组';
  el('cancel').hidden = phase !== 'sent';
}
function selectGroup() { selected = paper.indexOf(groups[step]); }
el('add').onclick = () => { active = true; el('batch').hidden = false; el('empty').hidden = true; render(); tab(true); };
el('recognize').onclick = () => {
  if (recognized) return;
  recognized = true; el('recognize').disabled = true;
  el('progress').textContent = '本机识别中，可切换到排版打印。';
  timer = setTimeout(() => { el('results').hidden = false; el('recognize').hidden = true; el('progress').textContent = '清单已生成 · 共 2 笔'; }, 2800);
};
el('listTab').onclick = () => tab(false); el('printTab').onclick = () => tab(true);
el('paper').onchange = () => { paper[selected] = el('paper').selectedIndex; render(); };
el('first').onchange = render;
el('send').onclick = () => {
  if (phase === 'ready') phase = 'sent';
  else if (step + 1 < groups.length) { step++; phase = 'sent'; }
  else phase = 'done';
  selectGroup(); render();
};
el('retry').onclick = () => { phase = 'sent'; selectGroup(); render(); };
el('cancel').onclick = () => { phase = 'paused'; render(); };
el('platform').onchange = () => {
  el('context').textContent = el('platform').selectedIndex ? 'Windows 客户端' : '商衡 SI　/　工具';
  el('device').hidden = !el('platform').selectedIndex; reset();
};
el('drawer').onclick = () => responsive(true); el('closeParams').onclick = () => responsive();
media.addEventListener('change', () => responsive());
el('reset').onclick = reset;
reset();
