import { useEffect, useRef } from 'react'
import { toast } from 'sonner'
import { getJson } from '@/lib/api'

/** News as it lands (Sonner, 2026-12-13): every new Pulse line about your players or marked urgent slides in at the
 * corner and stacks - team sheets, flags, prices, plan changes. Lines already there when the page opened are not
 * replayed. Goals keep their own broadcast lower third (GoalFlash). */
interface Item { at: string; kind: string; text: string; player_id: number | null; yours: boolean; high: boolean }

const STRIPE: Record<string, string> = {
  'team news': 'var(--broadcast-blue)', fitness: 'var(--alert-red)', price: 'var(--broadcast-gold)', plan: 'var(--spot)',
  'deadline watch': 'var(--spot)', 'system check': 'var(--alert-red)', manager: 'var(--broadcast-gold)', learned: 'var(--pitch-green)',
}
const SKIP = new Set(['read', 'cycle', 'self-check'])

export function LiveToasts() {
  const seen = useRef<Set<string> | null>(null)
  useEffect(() => {
    let stop = false
    const tick = async () => {
      try {
        const d = await getJson<{ status: string; items: Item[] }>('/api/pulse')
        const keys = d.items.map((i) => `${i.at}|${i.text}`)
        if (seen.current === null) {
          seen.current = new Set(keys)
          return
        }
        const fresh = d.items.filter((i) => !seen.current!.has(`${i.at}|${i.text}`) && !SKIP.has(i.kind) && (i.yours || i.high))
        keys.forEach((k) => seen.current!.add(k))
        for (const i of fresh.slice(0, 4).reverse()) {
          const color = STRIPE[i.kind] ?? 'var(--paper)'
          toast.custom(() => (
            <div className="flex w-[22rem] items-stretch overflow-hidden rounded-xl border border-white/10 bg-[#0d1218]/95 text-paper shadow-[0_24px_50px_-18px_rgba(0,0,0,0.95)] backdrop-blur-md">
              <span className="w-1.5 shrink-0" style={{ background: color }} />
              <div className="min-w-0 px-3.5 py-2.5">
                <div className="text-[10.5px] font-black uppercase tracking-[0.16em]" style={{ color }}>{i.kind}{i.yours ? ' · yours' : ''}</div>
                <div className="mt-0.5 text-[13.5px] font-semibold leading-snug">{i.text}</div>
              </div>
            </div>
          ), { duration: i.high ? 9000 : 6000 })
        }
      } catch {
        // the pulse is optional; a missed poll is retried
      }
    }
    void tick()
    const t = window.setInterval(() => { if (!stop && document.visibilityState === 'visible') void tick() }, 20000)
    return () => { stop = true; window.clearInterval(t) }
  }, [])
  return null
}
