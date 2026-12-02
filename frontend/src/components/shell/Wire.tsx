import { useCallback, useEffect, useState } from 'react'
import { useWire, type WireItem } from '@/lib/liveStore'

/** THE WIRE: what the system learns, the moment it learns it. Each high or medium change event and every match event
 * pushed on the live stream lands as a card bottom-right for nine seconds, newest on top, three at most. */
const LABEL: Record<string, string> = {
  price_change: 'Price', status_change: 'Status', injury_headline: 'Injury news', lineup_confirmed: 'Team sheet',
  early_withdrawal: 'Off early', manager_change: 'Manager', deadline_watch: 'Deadline watch', call_reopened: 'Call reopened',
  view_suggested: 'Suggested view', cup_withdrawal: 'Cup', cup_absence: 'Cup', goal: 'Goal', assist: 'Assist',
  yellow_card: 'Yellow', red_card: 'Red card', substitution: 'Sub',
}

export function Wire() {
  const [cards, setCards] = useState<WireItem[]>([])
  const onItem = useCallback((w: WireItem) => {
    if (w.channel === 'change_event' && w.severity === 'low') return
    setCards((c) => [w, ...c.filter((x) => x.id !== w.id)].slice(0, 3))
  }, [])
  useWire(onItem)
  useEffect(() => {
    if (!cards.length) return
    const t = window.setTimeout(() => setCards((c) => c.filter((x) => Date.now() - x.at < 9000)), 1000)
    return () => window.clearTimeout(t)
  }, [cards])
  if (!cards.length) return null
  return (
    <div className="pointer-events-none fixed bottom-5 right-5 z-[60] flex w-[22rem] flex-col gap-2">
      {cards.map((w) => {
        const hot = w.channel === 'match_event' || w.severity === 'high'
        return (
          <div key={w.id} className="wire-card pointer-events-auto overflow-hidden rounded-md bg-[#101410]/95 text-paper shadow-[0_18px_40px_-12px_rgba(0,0,0,0.7)] ring-1 ring-white/10 backdrop-blur">
            <div className="flex items-stretch">
              <div className={`w-1.5 ${hot ? 'bg-spot' : 'bg-broadcast-gold'}`} />
              <div className="min-w-0 flex-1 px-3 py-2">
                <div className="flex items-center gap-2">
                  <span className={`font-display text-[11px] font-black uppercase tracking-[0.14em] ${hot ? 'text-spot' : 'text-broadcast-gold'}`}>{LABEL[w.kind] ?? w.kind.replace(/_/g, ' ')}</span>
                  <span className="ml-auto text-[10.5px] text-paper/45">just now</span>
                </div>
                <div className="truncate font-display text-lg font-black uppercase leading-tight">{w.name ?? 'Update'}</div>
                <div className="truncate text-[12.5px] text-paper/70">{w.detail}</div>
              </div>
            </div>
            <div className="wire-timer h-0.5 bg-spot/70" />
          </div>
        )
      })}
    </div>
  )
}
