// 真实构建的 /bid/:id；仅虚构项目、模拟 API，不接真实投标平台、不读真实文件。
const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path')
const {chromium} = require('playwright-core')
const origin = 'https://review-fixture.invalid', routePath = '/bid/demo', dist = path.resolve(__dirname,'../dist')
const names = {A:'白桦机电', B:'青松设备', C:'云谷工程'}
const bidder = ([id,name],i) => ({id,name,short:name,code:id,seq:i+1})
const files = [['T',null,'采购公告与补充说明.pdf'],['F1','A','白桦技术响应.pdf'],['F2','B','青松技术响应.pdf'],['F3','C','云谷资质附件.pdf']]
  .map(([id,bidder_id,name])=>({id,bidder_id,name,state:'done',ext:'pdf',original_deleted:false,needs_password:false,page_count:12,size_bytes:42,warnings:[]}))
const ocr = {state:'final',included:{done:2,total:2},version:'1',note:null}
const p = {id:'demo',title:'循环水泵采购 · 虚构核查示例',stage:'checked',status:'completed_local',opening_date:'2027-06-18',policy:'local_only',
  category_id:null,folder_id:null,busy:false,invitees:[],limits:{bid_files:20,tender_files:10,file_mb:100,pdf_pages:600,ocr_pages:1000},
  requirements:{enabled:3,key:2,extract_state:'done'},last_activity_at:'2026-12-10T08:00:00Z',
  bidders:Object.entries(names).map(bidder),files,check:{state:'done',error:null,ocr:{done:2,total:2},ocr_result:ocr},model:{state:null,error:null,done:0,total:0}}
const place = (id,page,loc) => ({file_id:id,page,loc,file:files.find(f=>f.id===id).name})
const dates = {id:'d',kind:'issue',type:'opening_date_conflict',source:'local',bidder_ids:[],level:'hint',article:null,title:'任务开标日与招标原文不一致',
  rows:[{label:'任务填写的开标日',value:'2027-06-18'},{label:'招标原文的开标日',value:'2027-06-20',places:{tender:[{...place('T',3,'p3'),excerpt:'本项目开标时间为 2027 年 6 月 20 日 09:00。'}]}}]}
const finding = {id:'item:d',item_id:'d',case_id:null,title:dates.title,kind:'other',level:'hint',category:'项目日期',source:'local',bidder_ids:[],dismissed:false,places:[{bidder_id:'tender',...place('T',3,'p3')}]}
const pair = (id,ids,priority,title,sides) => ({id,case_id:id,bidder_ids:ids,kind:'clue',level:'hint',source:'local',category:'跨家线索',dismissed:false,
  title,priority,next_action:'请查看两份材料的编制说明，核对引用来源与编制记录。',evidence:[{title,type:'similar',sides,normal:'可能使用同一厂家提供的技术说明。'}]})
const facts = [
  pair('case:AB',['A','B'],'priority','两份技术说明出现同一处非常见笔误',{
    A:{text:'备用泵启用前应核验入口压差，逐项记录运转参树。',places:[place('F1',5,'a5')]},
    B:{text:'系统投运时应核验入口压差，逐项记录运转参树。',places:[place('F2',7,'b7')]}}),
  pair('case:BC',['B','C'],'review','图纸附件中出现相同图片',{B:{places:[place('F2',11,'b11')]},C:{places:[]}})]
const scans = [{type:'clause',check:'requirements',bidder_id:'B',requirement_id:'r1',text:'核对第 2 条关键条款的响应原文'},
  {type:'quote',check:'pricing',bidder_id:'C',text:'核对文件中的报价与计量单位'},
  {type:'low_scan_confidence',bidder_id:null,text:'识读置信度低，核对原件',...place('T',3,'p3')},
  {type:'low_scan_confidence',bidder_id:'C',text:'识读置信度低，核对原件',...place('F3',11,'c11')}]
const summary = {state:'complete',counts:{files:4,bidders:3,tender_files:1,bid_files:3},checks:[],manual_actions:scans,scans:{done:2,total:2}}
function payload() { return {state:'done',ocr_result:ocr,elapsed:{clues:1},items:[dates],steps:[],coverage:[],signing:[],cells:[],pricing:null,
  requirements:[{id:'r1',seq:2,group:'veto',method:'manual',text:'须提供泵组材质证明。'}],
  conclusion:{severe:[],hint:[],dismissed:[],bidders:p.bidders.map(b=>({...b,severe:0,hint:1})),findings:[finding,...facts],cases:[],
    project_summary:summary,bidder_summaries:Object.fromEntries(p.bidders.map(b=>[b.id,{...summary,manual_actions:scans.filter(a=>a.bidder_id===b.id)}])),
    collusion:{state:'found',coverage:'partial',compared_bidders:3,total_bidders:3,pending_pairs:2,text:'部分材料未完整识读'}}} }
const images = '<svg xmlns="http://www.w3.org/2000/svg" width="880" height="260"><rect width="880" height="260" fill="white"/><text x="48" y="90" font-size="30">虚构采购材料　／　原件定位示意</text></svg>'
const capture = async (page,name) => {
  const dir = process.env.BID_REVIEW_SHOTS
  if (dir) { fs.mkdirSync(dir,{recursive:true}); await page.evaluate(async()=>{
    await document.fonts.ready
    let el=document.getElementById('workspace-title')
    while (el) { if(el.scrollTop>0) el.scrollTop=0; el=el.parentElement }
    await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))
  }); await page.mouse.move(3,3);await page.screenshot({path:path.join(dir,name+'.png')}) }
}
test('两条核查路径：关键原件、低置信折叠、独立证据对及覆盖边界', async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--disable-dev-shm-usage','--disable-background-networking']})
  const ctx = await browser.newContext({viewport:{width:1440,height:900},serviceWorkers:'block'})
  const page = await ctx.newPage(), errors=[],seen=[]
  page.on('pageerror',e=>errors.push(e.message)); page.setDefaultTimeout(8000)
  let data=payload(), project=p, fail=false, failPage=false, originalPair=null
  await ctx.addInitScript(()=>{ if (!localStorage.getItem('si.appearance')) localStorage.setItem('si.appearance',JSON.stringify({shell:'light',fx:'off',fs:'md'})) })
  await ctx.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url())
    if (u.origin!==origin) return r.abort()
    if (!u.pathname.startsWith('/api/v1/')) {
      if (req.resourceType()==='document') return r.fulfill({path:path.join(dist,'index.html')})
      const f=path.resolve(dist,'.'+decodeURIComponent(u.pathname))
      return f.startsWith(dist+path.sep)&&fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404})
    }
    const sub=u.pathname.slice(7)
    seen.push(req.method()+' '+sub+u.search)
    let obj={items:[],total:0,count:0}
    if (sub==='/auth/me') obj={user:{id:'fixture',username:'fixture',display_name:'李工',roles:[],permissions:['use.bid','use.export'],must_change_password:false},csrf_token:'fixture',alerts:[],version:'fixture'}
    else if(sub==='/auth/notice') obj={ip:null,at:null}
    else if(sub==='/auth/announcements/next') obj=null
    else if(sub===routePath+'/report') return r.fulfill({contentType:'application/octet-stream',body:'fixture'})
    else if(sub==='/bid/folders') obj={folders:[],all:0,unfiled:0}
    else if(sub===routePath) obj=project
    else if(sub===routePath+'/check' && fail) return r.fulfill({status:503,contentType:'application/json',body:'{"message":"虚构读取中断"}'})
    else if(sub===routePath+'/check') obj=data
    else if(sub===routePath+'/dismissed') { const {key,dismissed}=req.postDataJSON(); data.conclusion.findings=data.conclusion.findings.map(f=>f.id===key?{...f,dismissed}:f); obj=data }
    else if(sub===routePath+'/search') {
      assert.equal(u.searchParams.get('q'),'材质')
      obj={groups:[{bidder_id:null,name:'招标文件',total:1,matches:[{...place('T',3,'p3'),excerpt:'所有材质均须复核。',match_start:2,match_end:4,renderable:true,low_ocr:false}]},
        {bidder_id:'A',name:names.A,total:1,matches:[{...place('F1',null,'t2'),excerpt:'材质检验单',match_start:0,match_end:2,renderable:false,low_ocr:true}]},
        {bidder_id:'B',name:names.B,total:0,matches:[]},{bidder_id:'C',name:names.C,total:0,matches:[]}]}
    }
    else if(sub===routePath+'/marks') {
      const {key,status,note}=req.postDataJSON()
      data.conclusion.findings=data.conclusion.findings.map(f=>f.id===key?{...f,review_state:status??f.review_state,dismissed:status?status==='dismissed':f.dismissed,note:note??f.note}:f)
      let finds=data.conclusion.findings
      data.conclusion.project_summary={...data.conclusion.project_summary,review_progress:{done:finds.filter(f=>f.review_state&&f.review_state!=='pending').length,total:finds.length,clarify:finds.filter(f=>f.review_state==='clarify').length}}
      obj=data
    }
    else if(sub===routePath+'/cell' && originalPair) obj=originalPair
    else if(sub===routePath+'/cell') obj={requirement:{id:'r1',seq:2,group:'veto',method:'local',text:'须提供泵组材质证明。',sources:[]},bidder:{id:'A',name:names.A},cell:{verdict:'yes',source:'local',cite:'verified',reason:null},places:[{...place('F1',2,'a2'),renderable:true,before:'',text:'原件中的材质证明',after:''}]}
    else if(sub===routePath+'/signing'||sub===routePath+'/signing/batch') {
      const msg=req.postDataJSON(), pages=msg.signing??[msg]
      data.signing=data.signing.map(e=>pages.some(x=>x.file_id===e.file_id&&x.page===e.page)?{...e,mark:msg.mark}:e)
      data.conclusion.project_summary={...data.conclusion.project_summary,manual_actions:data.conclusion.project_summary.manual_actions.filter(a=>a.type!=='signing'||!pages.some(x=>x.file_id===a.file_id&&x.page===a.page))}
      obj={}
    }
    else if(sub.includes('/page/')) return failPage ? r.fulfill({status:422,body:''}) : r.fulfill({contentType:'image/svg+xml',body:
      sub.match(/\/F1\/page\/(1|2|4)$/) && u.searchParams.get('width')==='520'
        ? images.replace('</svg>','<circle cx="670" cy="110" r="37" fill="crimson"/></svg>') : images})
    return r.fulfill({contentType:'application/json',body:JSON.stringify(obj)})
  })
  try {
    // Compare the actual compiled page to the independent template. All files and records below are fictional.
    const fault = {...finding,id:'cell:r2:A',level:'severe',kind:'compliance',title:'未响应“交付不超过 60 天”（条款 3）',category:'否决',item_id:null,requirement_id:'r2',bidder_ids:['A'],places:[{bidder_id:'A',...place('F1',7,'a7')}]}
    const excluded = {...finding,id:'item:other',title:'已人工核对的材料记录',review_state:'dismissed',dismissed:true}
    data.conclusion.findings.push(fault,excluded)
    data.conclusion.project_summary={...summary,review_progress:{done:1,total:8,clarify:0}}
    data.requirements.push({id:'r2',seq:3,group:'veto',method:'local',text:'交付不超过 60 天'})
    originalPair={requirement:{id:'r2',seq:3,group:'veto',method:'local',text:'交付不超过 60 天',sources:[
      {...place('T',4,'t4'),renderable:true,text:'合同生效后，供货人须在六十个日历日内完成设备交付。'},
      {...place('T',8,'t8'),renderable:true,text:'供货期以合同生效之日为起算日。'}]},bidder:{id:'A',name:names.A},
      cell:{verdict:'no',source:'local',cite:null,reason:'投标响应列明七十五个日历日；请对照两侧原件核实范围与起算日。'},
      places:[{...place('F1',7,'a7'),renderable:true,before:'',text:'我方计划在合同生效后七十五个日历日内完成本批设备交付。',after:''},
      {...place('F1',10,'a10'),renderable:true,before:'',text:'附件：交货计划表的批次说明。',after:''}]}
    await page.setViewportSize({width:1366,height:768});await page.goto(origin+routePath)
    const pane=page.getByRole('region',{name:'条款双侧原文'}), l=pane.getByRole('article',{name:'招标原文'}), b=pane.getByRole('article',{name:'投标原文'})
    await pane.waitFor();await l.getByText('合同生效后，供货人须在六十个日历日内完成设备交付。').waitFor()
    assert.equal(await page.locator('#site-sidebar').isVisible(),false)
    const outside=await page.locator('header.head').evaluate(el=>({left:el.getBoundingClientRect().left, heights:['.head','.desk','.lanes'].map(s=>Math.round(document.querySelector(s).getBoundingClientRect().height)), scroll:document.querySelector('.main').scrollWidth, width:document.querySelector('.main').clientWidth}))
    console.log('1366 实测',JSON.stringify(outside));assert.ok(outside.left<32 && outside.scroll===outside.width);assert.ok(outside.heights[0]<=55 && outside.heights[1]<=42 && outside.heights[2]<=40,'常规字号三行不能挤占首屏')
    for (const grp of ['红线线索','人工核查','覆盖盲区','已排除']) await page.getByRole('region',{name:'人工核对清单'}).getByText(grp,{exact:false}).first().waitFor()
    await capture(page,'compare-1366-overview')
    await l.getByRole('button',{name:'招标原文下一处'}).click()
    await l.getByText('供货期以合同生效之日为起算日。').waitFor(); await b.getByText('我方计划在合同生效后七十五个日历日内完成本批设备交付。').waitFor()
    await capture(page,'compare-1366-dual-original')
    await l.getByRole('button',{name:'打开招标原文原件页'}).click();await page.getByRole('dialog',{name:'采购公告与补充说明.pdf · 第 8 页'}).waitFor();await page.keyboard.press('Escape')
    await b.getByRole('button',{name:'打开投标原文原件页'}).click();await page.getByRole('dialog',{name:'白桦技术响应.pdf · 第 7 页'}).waitFor();await page.keyboard.press('Escape')
    assert.ok(seen.some(s=>s.includes('/T/page/8?width=1100&loc=t8')) && seen.some(s=>s.includes('/F1/page/7?width=1100&loc=a7')))
    await page.getByRole('button',{name:'展开主导航',exact:true}).click();assert.ok(await page.locator('#site-sidebar').isVisible());await page.getByRole('button',{name:'收起主导航',exact:true}).click()
    await page.setViewportSize({width:1024,height:768});await page.evaluate(()=>localStorage.setItem('si.appearance',JSON.stringify({shell:'night',fx:'off',fs:'md'})));await page.reload();await l.getByText('合同生效后，供货人须在六十个日历日内完成设备交付。').waitFor()
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.shell),'night');assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth && document.querySelector('.main').scrollWidth===document.querySelector('.main').clientWidth))
    const clearControls=await page.evaluate(()=>{const a=document.querySelector('.trip-more').getBoundingClientRect(),b=document.querySelector('header .lookup').getBoundingClientRect();return a.right<=b.left || a.bottom<=b.top || b.bottom<=a.top})
    assert.ok(clearControls,'1024 夜间的处理进度入口不可被搜索框遮挡')
    await capture(page,'compare-1024-night')
    const boxes=await page.evaluate(()=>['.queue','.detail'].map(sel=>{const r=document.querySelector(sel).getBoundingClientRect();return [r.top,r.bottom]}))
    assert.deepEqual(boxes[0],boxes[1], '桌面清单与证据外框上下等高')
    assert.ok(boxes[0][1]>690 && boxes[0][1]<=768,'视图主卡延伸至窗口底部')
    assert.equal(await pane.locator('.sides').evaluate(e=>getComputedStyle(e).gridTemplateColumns.split(' ').length),1)
    await page.getByRole('button',{name:'宽屏看原件（Z）'}).click()
    assert.equal(await pane.locator('.sides').evaluate(e=>getComputedStyle(e).gridTemplateColumns.split(' ').length),2)
    await page.getByRole('button',{name:'恢复清单（Z）'}).click()
    await page.setViewportSize({width:1366,height:768});await capture(page,'v40-1366-night-evidence')
    await page.setViewportSize({width:1024,height:768});await page.evaluate(()=>localStorage.setItem('si.appearance',JSON.stringify({shell:'light',fx:'off',fs:'md'})));await page.reload();await l.getByText('合同生效后，供货人须在六十个日历日内完成设备交付。').waitFor()
    await capture(page,'v40-1024-light-evidence')
    await page.setViewportSize({width:1366,height:768});await capture(page,'v40-1366-light-evidence')
    originalPair={...originalPair,requirement:{...originalPair.requirement,sources:[]},places:[]}
    await page.reload();await l.getByText(/未记录招标原文/).waitFor();await b.getByText(/未记录投标原文/).waitFor();assert.equal(await pane.locator('blockquote').count(),0)
    await page.getByRole('link',{name:'返回标书项目列表'}).click(); await page.waitForURL('**/bid'); await page.locator('#site-sidebar').waitFor({state:'visible'})
    if (process.env.BID_COMPARE_SCREEN_ONLY==='1') {assert.deepEqual(errors,[]);return}
    data=payload();originalPair=null; await page.evaluate(()=>localStorage.setItem('si.appearance',JSON.stringify({shell:'light',fx:'off',fs:'md'})))
    await page.setViewportSize({width:1440,height:900});await page.goto(origin+routePath)
    const desk=page.getByRole('region',{name:'材料桌'})
    const manual=page.getByRole('region',{name:'人工核对清单'})
    const cross=page.getByRole('region',{name:'跨家线索清单'})
    const toCross=page.getByRole('button',{name:/^跨家线索 对照两家材料/})
    await manual.getByRole('button',{name:/任务开标日与招标原文不一致/}).waitFor()
    assert.equal(await manual.getByRole('button',{name:/覆盖盲区/}).getAttribute('aria-expanded'),'false')
    assert.equal(await manual.getByRole('button',{name:/识读置信度低/}).count(),1) // 关键日期所在页不折叠
    assert.equal(await manual.getByRole('button',{name:/核对第 2 条/}).count(),1)
    const layout=await page.evaluate(()=>[document.getElementById('material-desk-title').getBoundingClientRect().y,document.getElementById('workspace-title').getBoundingClientRect().y])
    assert.ok(layout[0]<layout[1]); assert.ok(!/唱标价|建议中标|围标：/.test(await desk.innerText()))
    await capture(page,'01-manual-light')
    await page.setViewportSize({width:1366,height:768}); await capture(page,'05-manual-light-1366'); await page.setViewportSize({width:1440,height:900})
    const source=page.getByRole('region',{name:'证据'}); await source.getByRole('button',{name:'原件页',exact:true}).click()
    await page.getByRole('dialog',{name:'采购公告与补充说明.pdf · 第 3 页'}).waitFor(); await page.keyboard.press('Escape')
    assert.ok(seen.some(x=>x.includes('/T/page/3?width=1100&loc=p3')))
    await manual.getByRole('button',{name:/覆盖盲区/}).click()
    assert.equal(await manual.getByRole('button',{name:/识读置信度低/}).count(),2)
    await toCross.click()
    await cross.getByRole('heading',{name:/白桦机电 与 青松设备/}).waitFor()
    assert.equal(await cross.getByRole('heading',{name:/白桦机电 与 云谷工程/}).count(),0)
    assert.match(await cross.innerText(),/仅覆盖部分材料/)
    assert.equal(await source.getByRole('button',{name:'原件页',exact:true}).count(),2)
    await capture(page,'02-pairs-light')
    await source.getByRole('button',{name:'原件页',exact:true}).nth(1).click()
    await page.getByRole('dialog',{name:'青松技术响应.pdf · 第 7 页'}).waitFor()
    assert.ok(seen.some(x=>x.includes('/F2/page/7?width=1100&loc=b7'))); await page.keyboard.press('Escape')
    await cross.getByRole('button',{name:/图纸附件中出现相同图片/}).click()
    await source.getByText('未记录本方原件位置，请人工核对。').waitFor()
    await page.getByRole('button',{name:'不是问题',exact:true}).click()
    await cross.getByRole('button',{name:/已排除 1 项/}).click()
    await cross.getByRole('button',{name:/图纸附件中出现相同图片/}).click(); await page.getByRole('button',{name:'撤销排除'}).click()
    await desk.getByRole('button',{name:/^C云谷工程$|^C 云谷工程$/}).click()
    assert.equal(await cross.getByRole('heading',{name:/白桦机电 与 青松设备/}).count(),0)
    await desk.getByRole('button',{name:'全项目',exact:true}).click()
    for (const [state,coverage,text] of [['unknown','unknown','覆盖范围待核实'],['skipped','partial','尚未进行跨家比对'],['none','complete','本次已比对的材料中未列出跨家线索。']]) {
      data=payload();data.conclusion.findings=[];Object.assign(data.conclusion.collusion,{state,coverage,compared_bidders:state==='skipped'?1:null})
      await page.reload(); await toCross.click(); await cross.getByText(text,{exact:state!=='skipped'}).waitFor()
      const badge=await toCross.locator('strong').innerText()
      assert.equal(badge, state==='unknown'?'范围待核实':state==='skipped'?'尚未比对':'0 对')
    }
    // 缺口列表按文件事实而非项目忙闲分类。预览只到原件首页，不虚构证据位置。
    project={...p, files:[...files,
      {...files[1],id:'W',name:'虚构待解析.pdf',state:'waiting'},
      {...files[1],id:'P',name:'虚构加密件.pdf',state:'failed',needs_password:true},
      {...files[2],id:'F',name:'虚构失败件.docx',ext:'docx',state:'failed',error:'虚构格式不完整'},
      {...files[3],id:'U',name:'虚构旧件.pdf',state:undefined,original_deleted:true}]}
    data=payload(); data.conclusion.findings=[];data.conclusion.collusion.state='none'
    data.conclusion.project_summary={...summary,manual_actions:[...scans,{type:'pending_scan',bidder_id:'B',...place('F2',6,'b6'),text:'扫描内容尚未进入本次检查，查看原件'}]}
    await page.reload(); await toCross.waitFor(); assert.equal(await toCross.locator('strong').innerText(),'仅部分覆盖')
    const gapToggle=desk.getByRole('button',{name:/^投标材料/})
    await gapToggle.focus(); await page.keyboard.press('Enter')
    const gaps=desk.getByRole('list',{name:'需核对读取状态的投标文件'})
    assert.equal(await gaps.getByRole('listitem').count(),5)
    for (const token of ['待解析 1 份','需要密码 1 份','解析失败 1 份','状态待核实 1 份']) assert.ok((await gapToggle.innerText()).includes(token))
    await gaps.getByText('虚构格式不完整',{exact:true}).waitFor(); await gaps.getByText('原件已按保留期清理。').waitFor()
    assert.equal(await gaps.getByRole('button').count(),2)
    await capture(page,'06-material-gaps-light')
    await gaps.getByRole('button',{name:'青松技术响应.pdf：查看原件第 6 页'}).click()
    const located=page.getByRole('dialog',{name:'青松技术响应.pdf · 第 6 页'})
    await located.waitFor();assert.ok(seen.some(x=>x.includes('/F2/page/6?width=1100&loc=b6')))
    await page.keyboard.press('Escape');await located.waitFor({state:'hidden'});assert.match(await gapToggle.innerText(),/其中 1 份有识读缺口/)
    const viewFile=gaps.getByRole('button',{name:'虚构待解析.pdf：查看原件首页'})
    await viewFile.click(); const pageDialog=page.getByRole('dialog',{name:'虚构待解析.pdf · 第 1 页'})
    await pageDialog.waitFor(); assert.ok(seen.some(x=>x.includes('/W/page/1?width=1100')&&!x.includes('loc=')))
    failPage=true; await pageDialog.getByRole('button',{name:'下一页'}).click()
    await page.getByRole('dialog',{name:'虚构待解析.pdf · 第 2 页'}).getByText('本页暂时无法预览，请核对原始文件。',{exact:true}).waitFor()
    await page.keyboard.press('Escape'); failPage=false; project=p
    data=payload(); fail=true; await page.reload(); await page.getByRole('button',{name:'重新读取',exact:true}).waitFor()
    fail=false; await page.getByRole('button',{name:'重新读取',exact:true}).click(); await toCross.waitFor()
    await page.evaluate(()=>localStorage.setItem('si.appearance',JSON.stringify({shell:'night',fx:'lite',fs:'md'})))
    await page.setViewportSize({width:1366,height:768}); await page.reload(); await toCross.waitFor(); await capture(page,'03-manual-dark')
    await toCross.click(); await capture(page,'04-pairs-dark')
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.shell),'night')
    await page.setViewportSize({width:1024,height:768}); assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    await page.evaluate(()=>{window.showSaveFilePicker=undefined})
    for (const [scope,label] of [['full','问题清单'],['clues','跨家线索']]) {
      const download=page.waitForEvent('download')
      if(scope==='full') await page.getByRole('button',{name:'导出问题清单'}).click()
      else {
        await page.locator('header.head').getByRole('button',{name:'更多操作'}).click()
        await page.getByRole('menuitem',{name:'只导出跨家线索'}).click()
      }
      await download
      assert.ok(seen.includes('GET '+routePath+'/report?scope='+scope))
      const receipt=page.locator('.el-message').filter({hasText:label})
      assert.match(await receipt.innerText(),/已发起下载，请在下载记录中确认/)
    }
    // P0 / 签章、报价及键盘使用真实 Vue，原有断言均保留。
    data=payload(); project={...p,files:[...files,{...files[3],id:'unknown-C',state:'waiting'}]}
    const signers=[{...place('F1',1,'a1'),title:'投标函',bidder_id:'A',renderable:true,mark:null},{...place('F1',2,'a2'),title:'承诺书',bidder_id:'A',renderable:true,mark:null},{...place('F1',4,'a4'),title:'报价书',bidder_id:'A',renderable:true,mark:null},{...place('F1',5,'a5'),title:'承诺书',bidder_id:'A',renderable:true,mark:null}]
    data.signing=signers
    data.requirements.push({id:'f1',seq:5,group:'format',method:'manual',text:'联合体协议书'},{id:'f2',seq:6,group:'format',method:'manual',text:'法定代表人身份证明'})
    data.conclusion.project_summary={...summary,manual_actions:[...summary.manual_actions,...signers.map(a=>({...a,type:'signing',text:'核对签章 '+a.title}))]}
    data.cells=[{requirement_id:'r1',bidder_id:'A',verdict:'yes',locs:[place('F1',2,'a2')],source:'local',cite:'verified'},
      {requirement_id:'r1',bidder_id:'C',verdict:'yes',locs:[place('F3',2,'c2')],source:'local',cite:'verified'}]
    const q=(total,file_id,mean)=>({total,totals_found:[total],currency:'CNY',tax_basis:'含税',tax_rate:'13%',table:null,over_ceiling:null,vs_mean:mean,source:{page:2,file_id,label:'报价'}})
    data.pricing={quote_mode:'fixed',bidders:{A:q('1,600.00','F1','+14.29%'),B:{...q('1,000.00','F2','-28.57%'),tax_rate:'3%',low_price:{others_mean:'1,600.00',others:2,below_pct:'37.50%'}},C:q('1,600.00','F3','+14.29%')},
      compare:{n:3,mean:'1,400.00'},coverage:{total:305,available:305,incomparable:1,remaining:0},
      items:Array.from({length:305},(_,i)=>i===304 ? {name:'末行独有件',basis:'K302 · 件',prices:{B:'12.00'},sources:{B:'F2-T1-R2-C7'},fixed:false,reason:'未匹配其他投标人的同口径分项'} :
      {name:'虚构设备'+i,basis:'第一标段',prices:{A:'12.00',B:'15.00'},sources:{A:'F1-S1-G'+(i+2),B:'F2-S1-G'+(306-i)},fixed:false}),pairs:[]}
    await page.setViewportSize({width:1366,height:768})
    await page.evaluate(()=>localStorage.setItem('si.appearance',JSON.stringify({shell:'light',fx:'off',fs:'md'})))
    await page.reload(); await manual.waitFor()
    await page.keyboard.press('j')
    assert.match(await manual.locator('[aria-pressed="true"]').innerText(),/核对第 2 条/)
    await page.keyboard.press('k'); assert.match(await manual.locator('[aria-pressed="true"]').innerText(),/开标日/)
    await page.keyboard.press('z'); assert.equal(await manual.count(),0)
    await page.keyboard.press('z'); await manual.waitFor()
    await page.keyboard.press('d'); await manual.getByRole('button',{name:'已排除 1 项'}).waitFor()
    await manual.getByRole('button',{name:/核对签章 投标函/}).click()
    await page.getByRole('radio',{name:'看不清',exact:true}).click()
    await page.getByRole('button',{name:/^签章快审/}).click()
    const wall=page.getByRole('region',{name:'签章与证照快审'})
    await wall.locator('article.picked').getByText(/第 1 页/).waitFor()
    await page.keyboard.press('ArrowRight')
    await wall.locator('article.picked').getByText(/第 2 页/).waitFor()
    await page.keyboard.press('Space')
    await page.getByRole('dialog',{name:'白桦技术响应.pdf · 第 2 页'}).waitFor()
    await page.keyboard.press('Escape')
    await wall.getByRole('button',{name:'只看落款区（L）'}).click()
    assert.equal(await wall.locator('article.cropped').count(),3)
    await capture(page,'08-p0-signing-wall-light')
    const n=seen.filter(x=>x.startsWith('POST '+routePath+'/signing/batch')).length
    await wall.getByRole('button',{name:'本家有红色提示页批量标注：A'}).click()
    await page.getByRole('button',{name:'取消',exact:true}).click()
    assert.equal(seen.filter(x=>x.startsWith('POST '+routePath+'/signing/batch')).length,n)
    await wall.getByRole('button',{name:'本家有红色提示页批量标注：A'}).click()
    await page.getByRole('button',{name:'已逐页核对并标注',exact:true}).click()
    await page.getByRole('button',{name:/^签章快审/}).filter({hasText:'待标 2 / 共 4 页'}).waitFor()
    assert.equal(seen.filter(x=>x.startsWith('POST '+routePath+'/signing/batch')).length,n+1)
    assert.equal(data.signing.find(x=>x.page===5).mark,null,'未检出红色的同槽另一页不得批量标注')
    assert.equal(data.signing.find(x=>x.page===4).mark,null,'虽有红色提示，但其他槽位不得混入')
    await wall.getByRole('button',{name:'撤销批量盖章'}).click()
    await page.getByRole('button',{name:/^签章快审/}).filter({hasText:'待标 3 / 共 4 页'}).waitFor()
    assert.equal(data.signing.find(x=>x.page===1).mark,'unclear','撤销不覆盖原有人工标注')
    await wall.getByRole('button',{name:'隐藏条件性模板页'}).click()
    assert.equal(await wall.getByRole('rowheader',{name:/联合体/}).count(),0)
    await wall.getByRole('button',{name:'显示条件性模板页'}).click()
    await wall.getByRole('rowheader',{name:/联合体/}).waitFor()
    await capture(page,'v40-1366-light-signing')
    await page.setViewportSize({width:1024,height:768})
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    await capture(page,'v40-1024-light-signing')
    await page.setViewportSize({width:1366,height:768})
    await page.getByRole('button',{name:/^报价与关键项/}).click()
    const matrix=page.getByRole('region',{name:'报价与关键项横表'})
    assert.deepEqual(await matrix.getByRole('columnheader').allTextContents(),['核对项','A 白桦机电','B 青松设备','C 云谷工程'])
    await matrix.getByRole('button',{name:'云谷工程 第 2 条：待核原件'}).waitFor()
    await matrix.getByRole('button',{name:/1,600.00 · 原件/}).first().click()
    await page.getByRole('dialog',{name:'白桦技术响应.pdf · 第 2 页'}).waitFor()
    await page.keyboard.press('ArrowRight')
    await page.getByRole('dialog',{name:'白桦技术响应.pdf · 第 3 页'}).waitFor()
    await page.keyboard.press('Escape')
    await matrix.getByRole('button',{name:'白桦机电 第 2 条：✓'}).click()
    await matrix.getByText('原件中的材质证明',{exact:true}).waitFor()
    await capture(page,'07-p0-pricing-light')
    await matrix.getByRole('button',{name:'收起原件与摘录'}).click()
    await matrix.getByText('混合税率提醒').waitFor()
    await matrix.getByRole('button',{name:'按不含税试算'}).click()
    await matrix.getByRole('button',{name:/1,415.93 · 原件/}).first().waitFor()
    await matrix.getByText(/法定评标口径以招标文件为准/).waitFor()
    await matrix.getByRole('rowheader',{name:'不含税内部试算价'}).waitFor()
    await matrix.getByText('原件口径：含税 13%',{exact:true}).first().waitFor()
    await matrix.getByRole('rowheader',{name:'偏离试算同口径均价'}).waitFor()
    await matrix.getByText(/原检查已列低价线索/).waitFor()
    await matrix.getByText('查看分项报价对齐明细').click()
    const detailTable=matrix.getByRole('region',{name:'分项报价对齐表'})
    assert.equal(await detailTable.locator('tbody tr').count(),50)
    await matrix.getByRole('button',{name:'下一页'}).click()
    assert.match(await detailTable.locator('tbody tr').first().innerText(),/虚构设备50/)
    const itemSearch=matrix.getByRole('searchbox',{name:'查找分项'})
    await itemSearch.fill('K302')
    assert.equal(await detailTable.locator('tbody tr').count(),1)
    assert.match(await detailTable.innerText(),/末行独有件/)
    assert.match(await detailTable.innerText(),/F2-T1-R2-C7/)
    await itemSearch.fill('')
    await matrix.getByText('查看分项报价对齐明细').click()
    await capture(page,'v40-1366-light-pricing')
    await page.setViewportSize({width:1024,height:768}); assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    await capture(page,'09-p0-pricing-1024')
    await page.locator('header.head').getByRole('button',{name:'更多操作'}).click()
    await page.getByRole('menuitem',{name:'一页纸初审速览'}).click()
    const quick=page.getByRole('dialog',{name:'一页纸初审速览'})
    await quick.getByText('覆盖盲区',{exact:true}).waitFor()
    await quick.getByRole('row',{name:/云谷工程/}).getByText('已读项 ✓（含未覆盖页）',{exact:true}).waitFor()
    await capture(page,'v40-1024-light-overview')
    await page.emulateMedia({media:'print'})
    assert.equal(await page.locator('#app').evaluate(e=>getComputedStyle(e).display),'none')
    await quick.getByRole('main',{name:'一页纸初审速览内容'}).waitFor()
    await page.emulateMedia({media:'screen'})
    await quick.getByRole('button',{name:'返回',exact:true}).click()
    // P1 / 合成原件检索、三态与仅用明确菜单项导出。
    data=payload(); project=p
    data.conclusion.project_summary={...summary,review_progress:{done:0,total:data.conclusion.findings.length,clarify:0}}
    await page.setViewportSize({width:1366,height:768}); await page.reload(); await manual.waitFor()
    await manual.getByRole('button',{name:/^任务开标日与招标原文不一致/}).click()
    await page.waitForTimeout(500)
    assert.equal(await page.getByRole('status').filter({hasText:'已过目 0 / 3'}).count(),1)
    await page.getByRole('status').filter({hasText:'已过目 1 / 3'}).waitFor()
    await page.keyboard.press('u')
    await page.getByRole('status').filter({hasText:'已过目 0 / 3'}).waitFor()
    await page.keyboard.press('c')
    await page.getByRole('status').filter({hasText:'已过目 1 / 3'}).waitFor()
    await page.keyboard.press('q')
    await page.getByRole('status').filter({hasText:'拟澄清 1'}).waitFor()
    await page.getByRole('button',{name:'添加备注'}).click()
    const note=page.getByRole('textbox',{name:'核对备注'})
    await note.fill('虚构经办备注')
    const markSave=page.waitForResponse(r=>r.request().method()==='PUT' && r.url().includes('/marks'))
    await note.press('Enter'); await markSave
    await capture(page,'11-p1-review-marks-light')
    await page.keyboard.press('Escape'); await note.evaluate(e=>e.blur())
    await page.keyboard.press('/')
    const search=page.getByRole('textbox',{name:'全项目原件关键词'})
    assert.ok(await search.evaluate(e=>e===document.activeElement))
    const workTop = await page.locator('.workpane-content').evaluate(e=>e.getBoundingClientRect().top)
    const selection = await manual.locator('[aria-pressed="true"]').innerText()
    // V40 将同一个 ARIA 搜索字段从项目标题移到视图栏，不复制或改名。
    assert.equal(await page.locator('header.desk-search').getByRole('textbox',{name:'全项目原件关键词'}).count(),1)
    assert.equal(await page.locator('header.head').getByRole('textbox',{name:'全项目原件关键词'}).count(),0)
    await search.fill('材质'); await search.press('Enter')
    const lookup=page.getByRole('region',{name:'全项目原件检索结果'})
    await lookup.getByRole('heading',{name:'招标文件命中'}).waitFor()
    assert.equal(await lookup.locator('mark').first().textContent(),'材质')
    assert.equal(await manual.isVisible(),false)
    const searchTop=await lookup.evaluate(e=>e.getBoundingClientRect().top)
    assert.ok(Math.abs(searchTop-workTop)<=1, '检索必须替换同一工作区：'+searchTop+' vs '+workTop)
    assert.equal(await page.getByRole('group',{name:'核查视图'}).locator('[aria-pressed="true"]').count(),0)
    await page.keyboard.press('d')
    assert.equal(await page.getByRole('status').filter({hasText:'拟澄清 1'}).count(),1) // 查找原件时不触发隐藏核查动作
    await lookup.getByRole('button',{name:/采购公告与补充说明.pdf/}).click()
    await page.getByRole('dialog',{name:'采购公告与补充说明.pdf · 第 3 页'}).waitFor(); await page.keyboard.press('Escape')
    await lookup.getByRole('button',{name:/白桦技术响应.pdf/}).click()
    await lookup.getByRole('region',{name:'原件摘录详情'}).waitFor()
    await capture(page,'10-p1-search-light')
    await page.setViewportSize({width:1024,height:768})
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    await search.press('Escape'); await lookup.waitFor({state:'hidden'})
    assert.equal(await manual.locator('[aria-pressed="true"]').innerText(),selection)
    assert.equal(await note.inputValue(),'虚构经办备注')
    assert.equal(await page.getByRole('group',{name:'核查视图'}).locator('[aria-pressed="true"]').count(),1)
    await search.fill('材质'); await search.press('Enter'); await lookup.waitFor()
    await page.getByRole('button',{name:/^报价与关键项/}).click()
    await lookup.waitFor({state:'hidden'})
    await page.getByRole('region',{name:'报价与关键项横表'}).waitFor()
    await page.evaluate(()=>{window.showSaveFilePicker=undefined})
    for(const [scope,label] of [['pricing_xlsx','导出报价核对表（Excel）'],['clarify_docx','导出拟澄清事项草稿（Word）']]) {
      const dl=page.waitForEvent('download')
      await page.locator('header.head').getByRole('button',{name:'更多操作'}).click()
      await page.getByRole('menuitem',{name:label}).click()
      await dl; assert.ok(seen.includes('GET '+routePath+'/report?scope='+scope))
    }
    await page.evaluate(()=>localStorage.setItem('si.appearance',JSON.stringify({shell:'night',fx:'lite',fs:'md'})))
    await page.reload(); await manual.waitFor()
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.shell),'night')
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    await page.keyboard.press('/'); await search.fill('材质'); await search.press('Enter'); await lookup.waitFor()
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))
    await capture(page,'12-refined-search-night-1024')
    assert.deepEqual(errors,[])
  } finally {await ctx.close();await browser.close()}
})
