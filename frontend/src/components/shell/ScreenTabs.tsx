import { useState } from 'react'

/** A screen split into a few named tabs, each saying in one line what it is for (2026-11-27, the manager: "info arranged
 * in a haphazard way"). The chosen tab is remembered per screen for the session. */
export interface ScreenTab<K extends string> { key: K; label: string; note?: string; blurb: string }

export function useScreenTab<K extends string>(screen: string, fallback: K, keys: readonly K[]): [K, (k: K) => void] {
  const read = (): K => {
    try {
      const v = sessionStorage.getItem(`tab:${screen}`) as K | null
      return v && keys.includes(v) ? v : fallback
    } catch {
      return fallback
    }
  }
  const [tab, setTab] = useState<K>(read)
  const set = (k: K) => {
    setTab(k)
    try { sessionStorage.setItem(`tab:${screen}`, k) } catch { /* storage unavailable */ }
  }
  return [tab, set]
}

export function ScreenTabs<K extends string>({ tabs, active, onChange }: { tabs: ScreenTab<K>[]; active: K; onChange: (k: K) => void }) {
  return (
    <>
      <nav className="bare -mb-3 flex flex-wrap items-stretch gap-1.5 rounded-xl bg-black/30 p-1.5 ring-1 ring-white/10 backdrop-blur" aria-label="Sections">
        {tabs.map((t, i) => (
          <button key={t.key} type="button" onClick={() => onChange(t.key)}
            className={`group relative min-w-[10rem] flex-1 rounded-lg px-5 pb-2.5 pt-2 text-left transition-all duration-200 ${
              active === t.key
                ? 'bg-paper text-ink shadow-[0_10px_30px_-10px_rgba(0,0,0,0.8)]'
                : 'text-paper/60 hover:bg-white/[0.07] hover:text-paper'}`}>
            <span className="flex items-baseline gap-2">
              <span className={`font-display text-[12px] font-black ${active === t.key ? 'text-spot' : 'text-paper/30'}`}>{String(i + 1).padStart(2, '0')}</span>
              <span className="font-display text-[1.45rem] font-black uppercase leading-none">{t.label}</span>
            </span>
            {t.note && <span className={`voice block pl-6 text-[14px] ${active === t.key ? 'text-text-faint' : 'text-paper/40'}`}>{t.note}</span>}
            {active === t.key && <span className="absolute inset-x-4 bottom-0 h-[3px] rounded-full bg-spot" />}
          </button>
        ))}
      </nav>
      <p className="bare voice -mt-2 px-1 text-[16px] text-paper/60">{tabs.find((t) => t.key === active)?.blurb}</p>
    </>
  )
}
