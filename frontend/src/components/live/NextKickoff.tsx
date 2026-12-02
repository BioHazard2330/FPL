import { Link } from 'react-router-dom'
import { PlayerPhoto } from '@/components/ui/PlayerPhoto'
import { crestUrl } from '@/lib/api'
import { formatCountdown, useCountdown } from '@/lib/clock'
import { useLiveMeta } from '@/lib/useLiveMeta'

/** NEXT KICKOFF: the next match of the gameweek with your players in it, inside the next eighteen hours, as a
 * stadium board - both crests, the clock running down, and each of your players in it with his projection. */
export function NextKickoff({ compact = false }: { compact?: boolean }) {
  const live = useLiveMeta()
  const now = Date.now()
  const next = (live?.upcoming ?? [])
    .filter((u) => u.players.length > 0 && new Date(u.kickoff_time).getTime() > now)
    .sort((a, b) => a.kickoff_time.localeCompare(b.kickoff_time))[0]
  const countdown = useCountdown(next?.kickoff_time ?? null)
  if (!next || !countdown || countdown.expired || countdown.totalMs > 18 * 3600000) return null
  const squad = new Map((live?.squad ?? []).map((s) => [s.player_id, s]))
  const sameTime = (live?.upcoming ?? []).filter((u) => u.kickoff_time === next.kickoff_time && u.players.length > 0)
  const players = sameTime.flatMap((u) => u.players.map((p) => ({ ...p, match: `${u.home}-${u.away}` })))
  const xp = players.filter((p) => p.slot === 'starting').reduce((t, p) => t + (p.xp ?? 0) * (p.is_captain ? 2 : 1), 0)
  return (
    <section className="no-tab relative overflow-hidden !border-0 !bg-transparent text-paper" style={{ background: 'radial-gradient(ellipse 80% 120% at 50% 0%, #1f5d35 0%, #0f2417 55%, #0a120d 100%)' }}>
      <div className="pointer-events-none absolute inset-0 opacity-30" style={{ background: 'repeating-linear-gradient(90deg, rgba(255,255,255,0.05) 0 60px, transparent 60px 120px)' }} />
      <div className="pointer-events-none absolute -left-20 -top-24 h-72 w-72 rounded-full bg-[#fff6dc]/10 blur-3xl" />
      <div className="pointer-events-none absolute -right-20 -top-24 h-72 w-72 rounded-full bg-[#fff6dc]/10 blur-3xl" />
      <div className={`relative grid items-center gap-6 ${compact ? 'px-5 py-5' : 'px-8 py-6 lg:grid-cols-[auto_minmax(0,1fr)]'}`}>
        <div>
          <div className="text-[11px] font-bold uppercase tracking-[0.22em] text-spot">Next kickoff · your players</div>
          <div className="mt-2 flex items-center gap-4">
            {crestUrl(next.home_code) && <img src={crestUrl(next.home_code)!} alt="" className="size-16 drop-shadow-[0_6px_12px_rgba(0,0,0,0.6)]" />}
            <div className="text-center">
              <div className="font-display text-[2.2rem] font-black uppercase leading-none">{next.home} <span className="text-paper/40">v</span> {next.away}</div>
              <div className="tabular mt-1 font-display text-[3.4rem] font-black leading-none text-[#fff3c4] [text-shadow:0_0_30px_rgba(255,220,120,0.35)]">{formatCountdown(countdown)}</div>
              <div className="text-[12px] text-paper/55">{new Date(next.kickoff_time).toLocaleString([], { weekday: 'long', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}{sameTime.length > 1 ? ` · ${sameTime.length} of your matches kick off together` : ''}</div>
            </div>
            {crestUrl(next.away_code) && <img src={crestUrl(next.away_code)!} alt="" className="size-16 drop-shadow-[0_6px_12px_rgba(0,0,0,0.6)]" />}
          </div>
        </div>
        <div className={`flex flex-wrap items-end gap-3 ${compact ? 'justify-center' : 'justify-end'}`}>
          {players.map((p) => {
            const s = squad.get(p.player_id)
            return (
              <Link key={p.player_id} to={`/player/${p.player_id}`} className={`group flex w-24 flex-col items-center ${p.slot === 'bench' ? 'opacity-60' : ''}`}>
                <div className="relative">
                  <PlayerPhoto code={s?.photo_code ?? null} teamCode={s?.team_code ?? null} isGkp={p.position === 'GKP'} className="h-20 w-16 drop-shadow-[0_8px_10px_rgba(0,0,0,0.6)] transition-transform group-hover:-translate-y-1" />
                  {(p.is_captain || p.is_vice) && <span className={`absolute -left-2 top-0 flex size-6 items-center justify-center rounded-full font-display text-[12px] font-black ${p.is_captain ? 'bg-broadcast-gold text-ink' : 'bg-paper text-ink'}`}>{p.is_captain ? 'C' : 'V'}</span>}
                </div>
                <div className="w-full truncate rounded-t bg-paper px-1 text-center font-display text-[13px] font-black uppercase text-ink">{p.web_name}</div>
                <div className="tabular w-full rounded-b bg-black/50 text-center font-display text-[13px] font-black">{p.xp != null ? `${(p.xp * (p.is_captain ? 2 : 1)).toFixed(1)} xP` : '-'}</div>
              </Link>
            )
          })}
          <div className="ml-2 text-right">
            <div className="text-[10.5px] font-bold uppercase tracking-[0.16em] text-paper/45">projected from these</div>
            <div className="tabular font-display text-[2.6rem] font-black leading-none">{xp.toFixed(1)}<span className="text-[14px] text-paper/50"> pts</span></div>
          </div>
        </div>
      </div>
    </section>
  )
}
