import type { BidCheck, BidSigning } from '@/api/bid'

interface Slot { id:string; title:string; tender:boolean; conditional:boolean; signing:BidSigning[] }
export function signPageKey(page: BidSigning) { return JSON.stringify([page.file_id, page.page, page.loc]) }
const conditionalTitle=(s:string)=>/联合体|(?:拟)?分包|中小企业|残疾人福利|监狱企业|(?:若|如|适用时|按需)/.test(s)
const acceptedTitle=/身份证明|授权(?:书|委托书)|承诺(?:书|函)|声明(?:书|函)|报价|开标一览表|投标函|偏离表|联合体|分包|盖章|签章|签字/
export function slotTitle(raw:string) {
  const text=raw.trim().replace(/^[（(]?\s*[一二三四五六七八九十0-9]+[）)．.、]\s*/,'').replace(/[《》]/g,'')
  if (/法定代表人身份证明|法定代表人授权书|授权委托书/.test(text)) return '法定代表人身份证明 / 授权委托书'
  if (/开标一览表|报价一览表|^(?:投标)?报价[表单书函]$/.test(text)) return '报价主表'
  if (/^(?:投标)?承诺[书函]$/.test(text)) return '承诺书'
  if (/^(?:投标)?声明[书函]$/.test(text)) return '声明函'
  return text
}
export function buildSignSlots(requirements: BidCheck['requirements'], pages: BidSigning[]) {
  const slots=new Map<string,Slot>()
  function register(raw:string,tender:boolean) {
    const title=slotTitle(raw), prior=slots.get(title)
    if (prior) {prior.tender ||= tender;return prior}
    const slot={id:title,title,tender,conditional:conditionalTitle(raw),signing:[]}
    slots.set(title,slot);return slot
  }
  for(const r of requirements) {
    if((r.group!=='format' && r.group!=='signing') || !acceptedTitle.test(r.text)) continue
    const t=r.text.trim()
    // 只把识别到的短标题或带书名号的明确格式作为槽位，不把整句规则变成“漏交”。
    if(t.length<=36 && !/[。；;！!？?：:，,]/.test(t) && !/^(?:[须应需]|投标人须|不得|未按|投标人应)/.test(t)) register(t,true)
    else for(const match of t.matchAll(/《([^》]{2,30})》/g)) if(acceptedTitle.test(match[1]!)) register(match[1]!,true)
  }
  const recorded=new Set<string>()
  for(const p of pages) {
    const k=signPageKey(p)
    if (!p.title?.trim() || recorded.has(k)) continue
    recorded.add(k);register(p.title,false).signing.push(p)
  }
  return [...slots.values()]
}
export function requiredPending(slots: ReturnType<typeof buildSignSlots>, bidders: string[]) {
  let pending=0,total=0
  for(const row of slots) {
    if (!row.tender || row.conditional) continue
    for(const bid of bidders) {
      const pages=row.signing.filter(p=>p.bidder_id===bid)
      total+=Math.max(1,pages.length)
      pending+=pages.length ? pages.filter(p=>p.mark==null).length : 1
    }
  }
  return {pending,total}
}

export interface SealHint { x:number; y:number }
export function pageRedHint(img: HTMLImageElement): SealHint | null {
  if (!img.naturalWidth || !img.naturalHeight) return null
  const canvas=document.createElement('canvas')
  const scale=Math.min(1,256/Math.max(img.naturalWidth,img.naturalHeight))
  const w=canvas.width=Math.max(1,Math.round(img.naturalWidth*scale))
  const h=canvas.height=Math.max(1,Math.round(img.naturalHeight*scale))
  const c=canvas.getContext('2d',{willReadFrequently:true})
  if(!c) return null
  c.drawImage(img,0,0,w,h)
  const rgba=c.getImageData(0,0,w,h).data
  const zones=Array.from({length:36},()=>({n:0,sx:0,sy:0}))
  for(let y=0;y<h;y++) for(let x=0;x<w;x++) {
    const k=(y*w+x)*4
    const [r,g,b,a]=[rgba[k]!,rgba[k+1]!,rgba[k+2]!,rgba[k+3]!]
    if (a<210 || r<90 || r-g<58 || r-b<52 || Math.abs(g-b)>85) continue
    const zone=zones[Math.min(5,Math.floor(y/h*6))*6+Math.min(5,Math.floor(x/w*6))]!
    zone.n++;zone.sx+=x;zone.sy+=y
  }
  const strongest=zones.reduce((a,b)=>a.n>=b.n?a:b)
  if (strongest.n<Math.max(22,w*h*.0015)) return null
  return {x:100*strongest.sx/strongest.n/w,y:100*strongest.sy/strongest.n/h}
}
