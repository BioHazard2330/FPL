import { useEffect, useState } from 'react'
import { ProgrammeCover } from '@/components/programme/ProgrammeCover'
import { fetchWeekPlanPayload } from '@/lib/api'
import { useFetch } from '@/lib/useFetch'
import { useLiveMeta } from '@/lib/useLiveMeta'

/** THE OPENING - the first visit of the day starts on the programme cover, which swings open like a page onto the app.
 * Once a day (remembered in this browser), skippable, never shown with reduced motion. */
const KEY = 'fpl-programme-seen'

function seenToday(): boolean {
  try {
    return localStorage.getItem(KEY) === new Date().toDateString()
  } catch {
    return true
  }
}

export function ProgrammeIntro() {
  const [phase, setPhase] = useState<'hidden' | 'in' | 'open'>(() =>
    seenToday() || window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'hidden' : 'in')
  const plan = useFetch(fetchWeekPlanPayload, [])
  const live = useLiveMeta()

  const open = () => {
    setPhase('open')
    try {
      localStorage.setItem(KEY, new Date().toDateString())
    } catch {
      /* storage unavailable */
    }
    window.setTimeout(() => setPhase('hidden'), 1500)
  }

  useEffect(() => {
    if (phase !== 'in' || plan.status !== 'ready') return
    const t = window.setTimeout(open, 3400)
    return () => window.clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase, plan.status])

  if (phase === 'hidden' || plan.status === 'error') return null
  return (
    <div className={`prog-intro fixed inset-0 z-[100] flex items-center justify-center ${phase === 'open' ? 'prog-intro-out' : ''}`} onClick={open}>
      <div className="prog-stage">
        <div className={`prog-cover ${phase === 'open' ? 'prog-cover-open' : ''}`} style={{ width: 'min(46vw, 64vh)' }}>
          {plan.status === 'ready'
            ? <ProgrammeCover plan={plan.data} deadline={live?.gw?.next_deadline_time ?? null} />
            : (
              <div className="relative flex aspect-[1/1.414] w-full flex-col justify-between overflow-hidden bg-spot p-[6%] text-ink">
                <div className="absolute inset-0 opacity-20 [background-image:repeating-linear-gradient(115deg,#000_0_2px,transparent_2px_16px)]" />
                <div className="relative flex items-stretch">
                  <span className="bg-ink px-3 font-display text-[clamp(1.6rem,3.4vw,3rem)] font-black leading-none text-spot">FPL</span>
                  <span className="ml-2 font-display text-[clamp(1.6rem,3.4vw,3rem)] font-black uppercase leading-none">Agent</span>
                </div>
                <div className="relative">
                  <div className="font-display text-[clamp(2.4rem,6vw,5rem)] font-black uppercase leading-[0.85]">The matchday programme</div>
                  <div className="mt-3 font-display text-[clamp(1rem,1.6vw,1.4rem)] font-black uppercase tracking-[0.2em] opacity-70">{live?.gw?.event ? `GW${live.gw.event}` : ''} · printing…</div>
                </div>
              </div>
            )}
        </div>
      </div>
      <button type="button" onClick={open} className="absolute bottom-8 right-10 font-display text-[13px] font-black uppercase tracking-[0.2em] text-paper/70 hover:text-paper">
        Open the programme →
      </button>
    </div>
  )
}
