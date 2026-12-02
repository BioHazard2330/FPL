import { useCallback, useEffect, useState } from 'react'
import { HeroPhoto } from '@/components/ui/HeroPhoto'
import { clubColors } from '@/lib/clubs'
import { useWire, type WireItem } from '@/lib/liveStore'
import { useLiveMeta } from '@/lib/useLiveMeta'

/** THE TAKEOVER: one of your players scores or assists and, for four seconds, the whole screen is his - kit colours
 * flood the frame, his cut-out slams in with the event and the points it is worth, then the page comes back. Fired by
 * the live stream's match events, so it lands within seconds of the poller seeing it. */
interface Burst { id: string; kind: 'goal' | 'assist'; name: string; pid: number; detail: string }

export function GoalTakeover() {
  const live = useLiveMeta()
  const [burst, setBurst] = useState<Burst | null>(null)
  const squad = live?.squad ?? []
  const onItem = useCallback((w: WireItem) => {
    if (w.channel !== 'match_event') return
    const kind = /assist/i.test(w.kind) ? 'assist' : w.kind === 'Goal' && !/own goal/i.test(w.detail) ? 'goal' : null
    if (!kind) return
    const s = squad.find((x) => (w.player_id != null && x.player_id === w.player_id) || x.web_name === w.name)
    if (!s || s.slot !== 'starting') return
    setBurst({ id: w.id, kind, name: s.web_name, pid: s.player_id, detail: w.detail })
  }, [squad])
  useWire(onItem)
  useEffect(() => {
    if (!burst) return
    const t = window.setTimeout(() => setBurst(null), 4200)
    return () => window.clearTimeout(t)
  }, [burst])
  if (!burst) return null
  const s = squad.find((x) => x.player_id === burst.pid)
  const c = clubColors(s?.team_code)
  const cap = s?.is_captain
  return (
    <div key={burst.id} className="takeover fixed inset-0 z-[80] flex items-center justify-center overflow-hidden" onClick={() => setBurst(null)}>
      <div className="absolute inset-0" style={{ background: `radial-gradient(ellipse at center, ${c.primary}ee 0%, ${c.primary}cc 35%, #050605f2 80%)` }} />
      <div className="takeover-rays absolute inset-[-50%]" style={{ background: `repeating-conic-gradient(from 0deg, ${c.accent}22 0deg 6deg, transparent 6deg 18deg)` }} />
      <div className="relative flex items-end gap-10">
        <HeroPhoto code={s?.photo_code ?? null} teamCode={s?.team_code ?? null} className="takeover-face h-[28rem] w-[24rem] drop-shadow-[0_30px_40px_rgba(0,0,0,0.8)]" />
        <div className="takeover-text pb-16 text-paper">
          <div className="font-display text-[9rem] font-black uppercase leading-[0.8] text-paper [text-shadow:0_8px_0_rgba(0,0,0,0.35)]">{burst.kind === 'goal' ? 'Goal!' : 'Assist!'}</div>
          <div className="mt-3 font-display text-[4rem] font-black uppercase leading-none">{burst.name}</div>
          <div className="mt-3 flex items-center gap-3">
            {cap && <span className="rounded bg-broadcast-gold px-2 font-display text-xl font-black text-ink">×2 armband</span>}
            <span className="text-[18px] text-paper/75">{burst.detail}</span>
          </div>
        </div>
      </div>
    </div>
  )
}
