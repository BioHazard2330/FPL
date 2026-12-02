import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { getJson } from '@/lib/api'
import { useFetch } from '@/lib/useFetch'

/** SINCE YOU WERE LAST HERE: what the system took in while the page was shut, from the pulse (the last day), your
 * players first. The time of the last visit is kept in this browser only; the strip goes once read. */
interface Item { at: string; kind: string; text: string; player_id: number | null; yours: boolean; high: boolean }
interface Payload { status: string; items: Item[] }

const KEY = 'fpl-last-visit'
const TONE: Record<string, string> = {
  plan: 'bg-ink text-paper', learned: 'bg-pitch-green text-paper', fitness: 'bg-alert-red text-paper',
  'team news': 'bg-broadcast-blue text-paper', price: 'bg-broadcast-gold text-ink', 'deadline watch': 'bg-spot text-ink',
}

function readLast(): number | null {
  try {
    const v = localStorage.getItem(KEY)
    return v ? Number(v) : null
  } catch {
    return null
  }
}

function span(ms: number) {
  const h = ms / 3600000
  return h < 1 ? `${Math.max(1, Math.round(ms / 60000))} minutes` : h < 48 ? `${Math.round(h)} hours` : `${Math.round(h / 24)} days`
}

export function SinceLastVisit() {
  const [last] = useState(readLast)
  const [hidden, setHidden] = useState(false)
  const st = useFetch(() => getJson<Payload>('/api/pulse'), [])
  useEffect(() => {
    const save = () => { try { localStorage.setItem(KEY, String(Date.now())) } catch { /* storage unavailable */ } }
    const id = window.setInterval(save, 60000)
    window.addEventListener('beforeunload', save)
    return () => { window.clearInterval(id); window.removeEventListener('beforeunload', save); save() }
  }, [])
  if (hidden || last === null || st.status !== 'ready' || st.data.status !== 'ok') return null
  const away = Date.now() - last
  if (away < 20 * 60000) return null
  const fresh = st.data.items.filter((x) => x.kind !== 'cycle' && new Date(x.at).getTime() > last)
  if (!fresh.length) return null
  const ordered = [...fresh].sort((a, b) => Number(b.yours) - Number(a.yours) || Number(b.high) - Number(a.high))
  const kinds = new Map<string, number>()
  for (const x of fresh) kinds.set(x.kind, (kinds.get(x.kind) ?? 0) + 1)
  const yours = fresh.filter((x) => x.yours).length
  return (
    <section className="no-tab overflow-hidden">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 bg-ink px-6 py-4 text-paper">
        <div>
          <div className="text-[11px] font-bold uppercase tracking-[0.2em] text-spot">Since you were last here</div>
          <div className="font-display text-[2rem] font-black uppercase leading-none">{fresh.length} things in {span(away)}</div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {yours > 0 && <span className="rounded bg-spot px-2 py-0.5 font-display text-[13px] font-black uppercase text-ink">{yours} about your players</span>}
          {[...kinds.entries()].sort((a, b) => b[1] - a[1]).map(([k, n]) => (
            <span key={k} className={`rounded px-2 py-0.5 font-display text-[13px] font-black uppercase ${TONE[k] ?? 'bg-white/10 text-paper'}`}>{n} {k}</span>
          ))}
        </div>
        <button type="button" onClick={() => setHidden(true)} className="ml-auto rounded-md bg-white/10 px-3 py-1 font-display text-[13px] font-black uppercase text-paper hover:bg-white/20">Got it</button>
      </div>
      <div className="grid gap-px bg-divider md:grid-cols-2">
        {ordered.slice(0, 6).map((x, i) => (
          <div key={i} className="flex items-start gap-3 bg-panel px-6 py-2.5 text-[13.5px]">
            <span className={`mt-0.5 shrink-0 rounded px-1.5 text-[10.5px] font-black uppercase ${TONE[x.kind] ?? 'bg-raised text-text-muted'}`}>{x.kind}</span>
            <span className={x.high ? 'font-semibold text-text' : 'text-text-muted'}>
              {x.player_id ? <Link to={`/player/${x.player_id}`} className="hover:underline">{x.text}</Link> : x.text}
              {x.yours && <span className="ml-1 text-[11px] font-black text-spot">YOURS</span>}
            </span>
          </div>
        ))}
      </div>
    </section>
  )
}
