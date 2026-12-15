// 工作台首页问候语与轻副标题：纯本地按北京时间计算，不向服务器发送任何信息（V33Q-14）。

export interface GreetingContext {
  now: Date
  name?: string
  waitingCount?: number
  exceptionCount?: number
  invoiceCount?: number
  seed?: number
}

interface BJTParts {
  year: number
  month: number
  day: number
  hour: number
  minute: number
  weekday: number // 0=周日 .. 6=周六
  daysInMonth: number
}

const bjtFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  weekday: 'short',
  hourCycle: 'h23',
})

const WEEKDAY_MAP: Record<string, number> = {
  Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6,
}

function getBJTParts(now: Date): BJTParts {
  const parts = bjtFormatter.formatToParts(now)
  const get = (type: string) => parts.find(p => p.type === type)?.value || ''
  const year = Number(get('year'))
  const month = Number(get('month'))
  const day = Number(get('day'))
  const hour = Number(get('hour'))
  const minute = Number(get('minute'))
  const weekday = WEEKDAY_MAP[get('weekday')] ?? 0
  const daysInMonth = new Date(year, month, 0).getDate()
  return { year, month, day, hour, minute, weekday, daysInMonth }
}

// 农历主要节日（公历对照，2025-2028）
const LUNAR_FESTIVALS: Record<string, string> = {
  '2025-01-28': '除夕安康', '2025-01-29': '新春大吉', '2025-02-12': '元宵喜乐', '2025-05-31': '端午安康', '2025-10-06': '中秋团圆',
  '2026-02-16': '除夕安康', '2026-02-17': '新春大吉', '2026-03-03': '元宵喜乐', '2026-06-19': '端午安康', '2026-09-25': '中秋团圆',
  '2027-02-05': '除夕安康', '2027-02-06': '新春大吉', '2027-02-20': '元宵喜乐', '2027-06-09': '端午安康', '2027-09-15': '中秋团圆',
  '2028-01-25': '除夕安康', '2028-01-26': '新春大吉', '2028-02-09': '元宵喜乐', '2028-05-28': '端午安康', '2028-10-03': '中秋团圆',
}

// 公历节日与代表性节气
const SOLAR_SPECIALS: Record<string, string> = {
  '01-01': '元旦安康',
  '02-04': '立春安好',
  '04-04': '清明安康',
  '04-05': '清明安康',
  '05-01': '五一顺心',
  '05-05': '立夏安好',
  '06-21': '夏至安好',
  '08-07': '立秋安好',
  '09-23': '秋分安好',
  '10-01': '国庆安康',
  '10-02': '国庆安康',
  '10-03': '国庆安康',
  '11-07': '立冬安好',
  '12-21': '冬至安康',
  '12-22': '冬至安康',
}

const SLOT_WORDS: Record<'dawn' | 'morning' | 'noon' | 'afternoon' | 'evening' | 'night', string[]> = {
  dawn: ['早上好', '早安', '晨光正好'],
  morning: ['上午好', '新的一天', '晨起顺心'],
  noon: ['中午好', '午间安好', '午间小憩'],
  afternoon: ['下午好', '午后顺心', '稳步推进'],
  evening: ['晚上好', '辛苦一天了', '夜色渐浓'],
  night: ['夜深了', '灯火未熄', '夜色已深'],
}

const BRAND_SUBTITLES = [
  '把繁琐留给商衡，把判断留给自己。',
  '见微知著，从容把关。',
  '心中有尺，落笔有据。',
  '文件拖进来就行，风险与细节我来核对。',
  '明辨风险，衡定条文，随时可以开始。',
]

function pick<T>(list: T[], index: number): T {
  return list[((index % list.length) + list.length) % list.length]!
}

function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

export function buildGreetingTitle(ctx: GreetingContext): string {
  const { year, month, day, hour } = getBJTParts(ctx.now)
  const ymd = `${year}-${pad2(month)}-${pad2(day)}`
  const md = `${pad2(month)}-${pad2(day)}`
  const dayKey = year * 400 + month * 32 + day + (ctx.seed ?? 0)

  let word = LUNAR_FESTIVALS[ymd] || SOLAR_SPECIALS[md]
  if (!word) {
    const slot =
      hour < 5 || hour >= 23 ? 'night'
        : hour < 8 ? 'dawn'
          : hour < 11 ? 'morning'
            : hour < 14 ? 'noon'
              : hour < 18 ? 'afternoon'
                : 'evening'
    word = pick(SLOT_WORDS[slot], dayKey)
  }

  const name = ctx.name?.trim()
  return name ? `${word}，${name}` : word
}

export function buildGreetingSubtitle(ctx: GreetingContext): string {
  const { year, month, day, hour, minute, weekday, daysInMonth } = getBJTParts(ctx.now)
  const ex = ctx.exceptionCount ?? 0
  const wait = ctx.waitingCount ?? 0
  const inv = ctx.invoiceCount ?? 0

  // 1. 待办与风险状态优先
  if (ex > 0) {
    return `有 ${ex} 项异常待处理，先过目吧。`
  }
  if (wait > 0 && inv > 0) {
    return `有 ${wait} 件事等你拍板，另有 ${inv} 件票据待核实。`
  }
  if (wait > 0) {
    return `有 ${wait} 件事等你拍板，随时可以继续。`
  }
  if (inv > 0) {
    return `有 ${inv} 件发票风险待核实，打开即可查证。`
  }

  // 2. 时段与办公节奏关怀
  if (hour >= 23 || hour < 5) {
    return '加班辛苦了，繁琐条款让我先帮你筛一遍，记得早点休息。'
  }
  if ((hour === 11 && minute >= 50) || (hour === 12 && minute <= 10)) {
    return '快到饭点了，手头这份看完歇一歇。'
  }
  if ((hour === 17 && minute >= 45) || (hour === 18 && minute <= 10)) {
    return '快下班了，收尾的核对可以交给我。'
  }
  if (day >= daysInMonth - 2) {
    return '月底收官，单证与票据我帮你盯紧。'
  }
  if (day <= 3) {
    return '新的一月，从容开局，文件拖进来就行。'
  }
  if (weekday === 1 && hour < 12) {
    return '新的一周，合同与单证我来先过一遍。'
  }
  if (weekday === 5 && hour >= 14 && hour < 19) {
    return '快到周末了，收尾的审核交给我。'
  }

  // 3. 商衡品牌意象轮换
  const dayKey = year * 400 + month * 32 + day + (ctx.seed ?? 0)
  return pick(BRAND_SUBTITLES, dayKey)
}
