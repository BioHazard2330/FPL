import { useLocation } from 'react-router-dom'
import { SidebarTrigger } from '@/components/ui/sidebar'
import { currentDestination } from '@/lib/nav'
import { derivePhase, formatCountdown, useCountdown } from '@/lib/clock'
import { useLive } from '@/lib/liveStore'
import { relativeTime } from '@/lib/time'
import { SyncButton } from '@/components/shell/SyncButton'
import { Pulse } from '@/components/shell/Pulse'
import { MatchStrip } from '@/components/shell/MatchStrip'

/** THE BAR ABOVE EVERY SCREEN (2026-12-02 floodlit rebuild): where you are, the deadline clock as a split countdown,
 * the stream's state (pushed live, or polling), the pulse and sync; the gameweek's fixtures run beneath it. */
export function ContextHeader() {
  const { pathname } = useLocation()
  const dest = currentDestination(pathname)
  const { snapshot: live, connected } = useLive()
  const countdown = useCountdown(live?.gw?.next_deadline_time ?? null)
  const matches = live?.active_matches ?? []
  const phase = derivePhase(live?.gw?.state, countdown?.totalMs ?? null, matches.length)
  const updated = relativeTime(live?.generated_at)
  const deadlineName = live?.gw?.next_deadline_name?.replace(/Gameweek\s*/, 'GW') ?? 'Next'
  const urgent = phase.phase === 'FINAL_CALL' || phase.phase === 'IMMINENT'

  return (
    <div className="sticky top-0 z-30">
      <header className="flex h-16 shrink-0 items-center gap-4 whitespace-nowrap border-b border-white/10 bg-[#101411]/92 px-5 text-paper backdrop-blur-md">
        <SidebarTrigger className="text-paper/70 hover:bg-white/10 hover:text-paper" />
        <div className="flex items-center gap-2.5">
          <span className="flex size-8 items-center justify-center rounded-md bg-spot text-ink shadow-[0_0_24px_-4px_var(--spot)]">
            <dest.icon strokeWidth={2.4} className="size-4" />
          </span>
          <h1 className="font-display text-[2rem] font-black uppercase leading-none tracking-[0.01em]">{dest.label}</h1>
        </div>

        <div className="ml-3 flex items-center gap-4 border-l border-white/10 pl-4 text-[13px]">
          {matches.length > 0 ? (
            <span className="flex items-center gap-2 rounded-full bg-alert-red/15 px-3 py-1 font-display text-[13px] font-black uppercase tracking-[0.08em] text-[#ff6b55] ring-1 ring-alert-red/40">
              <span className="relative flex size-2"><span className="absolute inline-flex size-full animate-ping rounded-full bg-alert-red opacity-75" /><span className="relative inline-flex size-2 rounded-full bg-alert-red" /></span>
              {matches.length} live
            </span>
          ) : live?.gw?.event ? (
            <span className="font-display text-[14px] font-black uppercase tracking-[0.08em] text-paper/70">GW{live.gw.event}{phase.live ? ' · in progress' : ''}</span>
          ) : null}
          {countdown && !countdown.expired && (
            <span className="flex items-baseline gap-2" title={live?.gw?.next_deadline_time ? new Date(live.gw.next_deadline_time).toLocaleString([], { weekday: 'long', day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' }) : undefined}>
              <span className="text-[11px] font-bold uppercase tracking-[0.16em] text-paper/45">{deadlineName} deadline</span>
              <span className={`tabular font-display text-[1.35rem] font-black leading-none ${urgent ? 'text-spot' : 'text-paper'}`}>{formatCountdown(countdown)}</span>
            </span>
          )}
        </div>

        <div className="ml-auto flex items-center gap-4">
          <Pulse />
          <span className="flex items-center gap-2 text-[12px] text-paper/55" title={connected ? 'Pushed by the live server the moment anything changes' : 'Stream down: reading every 20 seconds'}>
            <span className={`size-2 rounded-full ${connected ? 'bg-[#3ddc84] shadow-[0_0_10px_#3ddc84]' : 'bg-broadcast-gold'}`} />
            <span className="hidden lg:inline">{connected ? 'Live stream' : 'Polling'}{updated ? ` · ${updated}` : ''}</span>
          </span>
          <SyncButton />
        </div>
      </header>
      <MatchStrip />
    </div>
  )
}
