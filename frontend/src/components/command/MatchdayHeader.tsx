import { Link } from 'react-router-dom'
import { Flap } from '@/components/ui/Flap'
import { HeroPhoto } from '@/components/ui/HeroPhoto'
import { clubColors } from '@/lib/clubs'
import { fetchLeagues, getJson } from '@/lib/api'
import { formatCountdown, useCountdown } from '@/lib/clock'
import { useFetch } from '@/lib/useFetch'
import { useLiveMeta } from '@/lib/useLiveMeta'
import type { WeekPlanPayload } from '@/lib/types'

/** THE MATCHDAY BUG: the week's call and the season's state in one strip across the top of Command, the way a broadcast
 * opens on the scoreboard before anything else. The call sits on an angled pitch-green slab; the clock, the rank, the
 * points and the mini-league race sit beside it as oversized figures. Every number is one the page already holds: the
 * stored plan, the live poll's gameweek series, the mini-league odds. */
function Figure({ label, value, sub, tone = 'text-text' }: { label: string; value: React.ReactNode; sub?: React.ReactNode; tone?: string }) {
  return (
    <div className="min-w-0 px-7 py-5">
      <div className="text-[11.5px] font-semibold uppercase tracking-[0.14em] text-text-faint">{label}</div>
      <div className={`mt-1.5 whitespace-nowrap font-display text-[clamp(2.1rem,3.3vw,3.4rem)] font-black leading-[0.85] tabular ${tone}`}>{value}</div>
      {sub && <div className="mt-2 line-clamp-2 text-[13px] leading-snug text-text-muted">{sub}</div>}
    </div>
  )
}

export function MatchdayHeader({ plan }: { plan: WeekPlanPayload }) {
  const live = useLiveMeta()
  const countdown = useCountdown(live?.gw?.next_deadline_time ?? null)
  const leagues = useFetch(fetchLeagues, [], 300000)
  const gw = live?.charts?.gw_points
  const ranks = (live?.charts?.rank?.values ?? []).filter((v): v is number => v !== null)
  const rank = ranks[ranks.length - 1]
  const prevRank = ranks[ranks.length - 2]
  const total = gw ? gw.you.reduce((a, b) => a + b, 0) : null
  const last = gw ? gw.you[gw.you.length - 1] : null
  const lastAvg = gw ? gw.average[gw.average.length - 1] : null
  const fmtRank = (v: number) => (v >= 1_000_000 ? `${(v / 1_000_000).toFixed(2)}m` : v >= 1000 ? `${Math.round(v / 1000)}k` : `${v}`)

  // The pundit's call leads when there is one for this gameweek: it weighs the verdict (model, returns, value, track,
  // fixtures, nailed) and the eye, and it has beaten the model's plan on the real points. The plan becomes the second
  // opinion beneath it (2026-11-24).
  const pundit = useFetch(() => getJson<{ status: string; event: number; headline?: string; moves?: { out: { name: string }; into: { name: string } }[]; captain?: { name: string } }>('/api/punditcall'), [], 300000)
  const pc = pundit.status === 'ready' && pundit.data.status === 'ok' && pundit.data.event === plan.event ? pundit.data : null
  const moves = plan.moves ?? []
  const planCall = moves.length === 0 ? 'Roll' : moves.length === 1 ? '1 transfer' : `${moves.length} transfers`
  const pcMoves = pc?.moves ?? []
  const call = pc ? (pcMoves.length === 0 ? 'Roll' : pcMoves.map((m) => m.into.name).join(' + ')) : planCall
  const callSub = pc
    ? `${pcMoves.length ? 'out: ' + pcMoves.map((m) => m.out.name).join(', ') + ' · ' : ''}optimiser says: ${planCall}${moves.length ? ' (' + moves.map((m) => m.into.name).join(', ') + ')' : ''}`
    : moves.length === 0
      ? `${Math.min((plan.free_transfers ?? 0) + 1, 5)} free transfers next week`
      : `+${(plan.gain_vs_roll ?? 0).toFixed(1)} pts · ${plan.horizon ?? 5} GWs`

  const race = leagues.status === 'ready'
    ? leagues.data.leagues.filter((l) => l.odds?.p_lead != null).sort((a, b) => (b.odds?.p_lead ?? 0) - (a.odds?.p_lead ?? 0))[0]
    : undefined
  const captain = pc?.captain?.name ?? plan.captain?.best?.name
  const top10k = plan.rank_targets?.targets.find((t) => t.rank === 10000)

  const heroMoves = pc ? [] : moves
  const sq = plan.action_squad
  const skipper = sq?.starting.find((p) => p.player_id === sq.captain_id)
  return (
    <section className="bare relative !overflow-visible">
      <div className="hero-call relative mb-6 overflow-hidden rounded-2xl text-paper shadow-[0_40px_90px_-30px_rgba(0,0,0,0.95)] ring-1 ring-white/10">
        <div className="absolute inset-0" style={{ background: 'linear-gradient(115deg, #ff4614 0%, #d8350c 41%, #1a0f0a 41.2%, #0e120f 100%)' }} />
        <div className="hero-sheen absolute inset-0" />
        <div className="absolute inset-0 opacity-[0.07] [background-image:repeating-linear-gradient(115deg,#fff_0_2px,transparent_2px_14px)]" />
        <div className="relative grid min-h-[17rem] grid-cols-[minmax(0,38%)_minmax(0,1fr)] items-stretch">
          <div className="flex flex-col justify-between px-8 py-6 text-ink">
            <div className="text-[12px] font-black uppercase tracking-[0.24em] opacity-70">GW{plan.event} · {pc ? 'our call' : 'the call'}</div>
            <div>
              <div className={`font-display font-black uppercase leading-[0.8] ${call.length > 14 ? 'text-[clamp(2.4rem,3.6vw,3.6rem)]' : 'text-[clamp(3.4rem,5vw,5.4rem)]'}`}>{call}</div>
              <div className="mt-3 max-w-[26rem] text-[14px] font-semibold opacity-80">{callSub}{captain && !skipper && <> · armband {captain}</>}</div>
            </div>
            {(plan.doctor?.xp_gain ?? 0) > 0.5 && (
              <div className="w-fit -rotate-3 rounded bg-ink px-3 py-1 text-paper shadow-[0_10px_20px_-8px_rgba(0,0,0,0.8)]">
                <span className="font-display text-[11px] font-black uppercase tracking-[0.14em] text-paper/60">fix your XI </span>
                <span className="font-display text-[1.5rem] font-black text-[#3ddc84]">+{(plan.doctor?.xp_gain ?? 0).toFixed(1)}</span>
              </div>
            )}
          </div>
          <div className="relative flex items-end justify-center gap-10 px-8 pt-6">
            {heroMoves.length > 0 ? heroMoves.slice(0, 3).map((m) => {
              const cIn = clubColors(m.into.team_code)
              return (
                <div key={m.into.player_id} className="hero-move flex items-end gap-3">
                  <Link to={`/player/${m.out.player_id}`} className="flex flex-col items-center opacity-70 grayscale transition hover:opacity-100 hover:grayscale-0">
                    <HeroPhoto code={m.out.photo_code ?? null} teamCode={m.out.team_code} isGkp={m.out.position === 'GKP'} className="h-36 w-32" />
                    <span className="-mt-1 rounded bg-black/60 px-2 font-display text-[13px] font-black uppercase line-through decoration-spot decoration-2">{m.out.name}</span>
                  </Link>
                  <div className="mb-16 flex flex-col items-center">
                    <span className="font-display text-[2.6rem] font-black leading-none text-spot [text-shadow:0_0_24px_var(--spot)]">→</span>
                    <span className="tabular rounded bg-[#3ddc84] px-1.5 font-display text-[14px] font-black text-ink">+{m.gain.toFixed(1)}</span>
                    <span className="mt-0.5 text-[10px] font-bold uppercase tracking-[0.1em] text-paper/50">pts · {plan.horizon ?? 5} GWs</span>
                  </div>
                  <Link to={`/player/${m.into.player_id}`} className="group relative flex flex-col items-center">
                    <span className="absolute bottom-6 left-1/2 h-40 w-40 -translate-x-1/2 rounded-full blur-2xl" style={{ background: `${cIn.accent}55` }} />
                    <HeroPhoto code={m.into.photo_code ?? null} teamCode={m.into.team_code} isGkp={m.into.position === 'GKP'} className="relative h-52 w-44 drop-shadow-[0_18px_20px_rgba(0,0,0,0.7)] transition-transform duration-300 group-hover:-translate-y-1.5 group-hover:scale-[1.03]" />
                    <span className="relative -mt-2 rounded bg-paper px-3 py-0.5 font-display text-[1.5rem] font-black uppercase leading-tight text-ink shadow-[0_8px_18px_-6px_rgba(0,0,0,0.8)]">{m.into.name}</span>
                    <span className="relative mt-1 text-[11px] font-bold uppercase tracking-[0.12em] text-paper/60">{m.into.team_short} · £{(m.into.price_tenths / 10).toFixed(1)}m · {m.into.xp_horizon.toFixed(1)} xP</span>
                  </Link>
                </div>
              )
            }) : skipper ? (
              // No transfer: the right side is the armband, not the word ROLL a second time.
              <Link to={`/player/${skipper.player_id}`} className="group relative flex items-end gap-5">
                <span className="absolute bottom-6 left-24 h-44 w-44 rounded-full blur-2xl" style={{ background: `${clubColors(skipper.team_code).accent}55` }} />
                <HeroPhoto code={skipper.photo_code ?? null} teamCode={skipper.team_code} isGkp={skipper.position === 'GKP'} className="relative h-56 w-48 drop-shadow-[0_18px_20px_rgba(0,0,0,0.7)]" />
                <div className="relative mb-8">
                  <span className="grid size-10 place-items-center rounded-full bg-broadcast-gold font-display text-xl font-black text-ink">C</span>
                  <div className="mt-2 font-display text-[2.6rem] font-black uppercase leading-none">{skipper.name}</div>
                  <div className="tabular mt-1 font-display text-[1.6rem] font-black text-broadcast-gold">{(skipper.median * 2).toFixed(1)}<span className="ml-1 text-[13px] text-paper/50">xP</span></div>
                </div>
              </Link>
            ) : null}
          </div>
        </div>
      </div>
      <div className="grid grid-cols-[repeat(4,minmax(0,1fr))] items-stretch divide-x-2 divide-ink overflow-hidden border-2 border-ink bg-panel shadow-[6px_6px_0_var(--ink)]">
        <Figure
          label="Deadline"
          value={countdown && !countdown.expired
            ? <Flap text={formatCountdown(countdown)} className={`text-[0.66em] ${countdown.totalMs < 6 * 3600_000 ? '[&_.flap]:!text-[#ff4614]' : ''}`} stagger={30} />
            : '—'}
          sub={live?.gw?.next_deadline_time ? new Date(live.gw.next_deadline_time).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : undefined}
        />
        <Figure
          label="Overall rank"
          value={rank ? fmtRank(rank) : '—'}
          sub={rank && prevRank ? (
            <span className={rank < prevRank ? 'text-pitch-green' : rank > prevRank ? 'text-alert-red' : ''}>
              {rank < prevRank ? '▲' : rank > prevRank ? '▼' : '='} {fmtRank(Math.abs(prevRank - rank))} last GW
            </span>
          ) : undefined}
        />
        {top10k ? (
          <Link to="/field" className="block hover:bg-raised/40">
            <Figure
              label="To the top 10k"
              value={top10k.gap > 0 ? `${top10k.gap}` : 'in'}
              tone={top10k.gap <= 0 ? 'text-pitch-green' : 'text-text'}
              sub={top10k.gap > 0
                ? <>need <span className="font-semibold text-text">{top10k.per_week?.toFixed(1)}</span>/week</>
                : <>{-top10k.gap} pts inside it</>}
            />
          </Link>
        ) : (
          <Figure
            label="Season points"
            value={total ?? '—'}
            sub={last !== null ? <>GW{gw?.events[gw.events.length - 1]}: <span className="font-semibold text-text">{last}</span>{lastAvg !== null && lastAvg !== undefined ? <> against {lastAvg} average</> : null}</> : undefined}
          />
        )}
        {race ? (
          <Link to="/leagues" className="block hover:bg-raised/40">
            <Figure
              label="Mini-league"
              value={`${Math.round((race.odds?.p_lead ?? 0) * 100)}%`}
              tone={(race.odds?.p_lead ?? 0) >= 0.5 ? 'text-pitch-green' : (race.odds?.p_lead ?? 0) >= 0.2 ? 'text-broadcast-gold' : 'text-text'}
              sub={/pending moderation/i.test(race.name) ? 'to lead' : race.name}
            />
          </Link>
        ) : (
          <Figure label="Mini-league" value="—" />
        )}
      </div>
    </section>
  )
}
