import { Link } from 'react-router-dom'
import { PlayerPhoto } from '@/components/ui/PlayerPhoto'
import { crestUrl } from '@/lib/api'
import type { BonusDefconRow, LiveMatchEvent, LivePointsByPlayer, LiveSquadPlayer, UpcomingMatch } from '@/lib/types'

/** YOUR ELEVEN, LIVE: the starting eleven on a pitch in its formation, each player a card with his live points (with the
 * armband), whether he is playing now, done or still to play (and when), goals, assists, provisional bonus and progress
 * to the defensive-contribution threshold; the bench beneath in order. Everything is read from the live snapshot. */
interface Props {
  squad: LiveSquadPlayer[]
  byPlayer: Map<number, LivePointsByPlayer>
  bonus: BonusDefconRow[]
  events: LiveMatchEvent[]
  upcoming: UpcomingMatch[]
}

const ROWS = ['GKP', 'DEF', 'MID', 'FWD'] as const

interface Fixture { opp: string; oppCode: number | null; home: boolean; when: string }

function fixtureFor(s: LiveSquadPlayer, upcoming: UpcomingMatch[]): Fixture | null {
  const m = upcoming.find((u) => u.players.some((p) => p.player_id === s.player_id))
  if (!m) return null
  const t = new Date(m.kickoff_time)
  const home = s.team_code != null ? m.home_code === s.team_code : true
  return {
    opp: home ? m.away : m.home,
    oppCode: home ? m.away_code : m.home_code,
    home,
    when: `${t.toLocaleDateString([], { weekday: 'short' })} ${t.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}`,
  }
}

function Card({ s, live, b, goals, assists, fixture, bench }: {
  s: LiveSquadPlayer; live?: LivePointsByPlayer; b?: BonusDefconRow; goals: number; assists: number; fixture: Fixture | null; bench?: boolean
}) {
  const state = live?.play_state ?? 'yet_to_play'
  const started = state !== 'yet_to_play'
  const pts = started && live ? live.points * (bench ? 1 : live.multiplier) : null
  // FPL's provisional bonus is noise early in a match (three players on +3 after 3 minutes on 2026-11-21); shown from 45'
  const bonus = b?.confirmed_bonus ?? ((b?.minutes ?? 0) >= 45 ? b?.provisional_bonus ?? 0 : 0)
  const flagged = s.classification && s.classification !== 'FIT'
  const plate = state === 'live' ? 'bg-alert-red text-paper' : started ? 'bg-ink text-paper' : 'bg-paper/90 text-ink'
  const crest = fixture ? crestUrl(fixture.oppCode) : null
  const dc = !b?.defcon_reached && b?.defensive_contribution != null && b.defcon_threshold && (b.minutes ?? 0) > 0
    ? Math.min(1, b.defensive_contribution / b.defcon_threshold) : null
  return (
    <Link to={`/player/${s.player_id}`} className={`group relative flex w-[7.4rem] flex-col items-center transition-transform duration-150 hover:-translate-y-0.5 ${bench ? 'opacity-85' : ''}`}>
      <div className="relative">
        {state === 'live' && <span className="absolute inset-x-1 bottom-0 top-1 animate-pulse rounded-full bg-alert-red/40 blur-md" aria-hidden="true" />}
        <PlayerPhoto code={s.photo_code ?? null} teamCode={s.team_code ?? null} isGkp={s.position === 'GKP'} className="relative h-16 w-14 drop-shadow-[0_4px_3px_rgba(0,0,0,0.45)]" />
        {(s.is_captain || s.is_vice) && (
          <span className={`absolute -left-3 top-0 flex size-6 items-center justify-center rounded-full border-2 border-ink font-display text-[12px] font-black shadow-[2px_2px_0_var(--ink)] ${s.is_captain ? 'bg-broadcast-gold text-ink' : 'bg-paper text-ink'}`}>{s.is_captain ? 'C' : 'V'}</span>
        )}
        {state === 'live' && <span className="absolute -right-2 top-0 bg-alert-red px-1 font-display text-[10px] font-black uppercase text-paper">Live</span>}
        {state === 'played' && <span className="absolute -right-2 top-0 bg-ink px-1 font-display text-[10px] font-black uppercase text-paper">FT</span>}
        {flagged && <span className="absolute -right-2 bottom-1 border border-ink bg-broadcast-gold px-1 text-[9px] font-black uppercase text-ink" title={s.news ?? ''}>!</span>}
      </div>
      <div className="w-full border-2 border-ink shadow-[3px_3px_0_rgba(0,0,0,0.55)]">
        <div className="bg-paper px-1 text-center font-display text-[13px] font-black uppercase leading-[1.35] text-ink group-hover:bg-spot">
          <span className="block truncate">{s.web_name}</span>
        </div>
        <div className={`tabular flex items-center justify-center gap-1 border-t-2 border-ink text-center font-display font-black leading-[1.3] ${plate}`}>
          {pts !== null
            ? <span className="text-xl">{pts}</span>
            : s.xp !== null ? <span className="text-[14px]">{s.xp.toFixed(1)}<span className="ml-0.5 text-[10px] opacity-60">xP</span></span> : '-'}
        </div>
        {dc !== null && (
          <div className="h-1 bg-ink/40" title={`Defensive contribution ${b!.defensive_contribution} of ${b!.defcon_threshold}`}>
            <div className="h-full bg-broadcast-gold" style={{ width: `${dc * 100}%` }} />
          </div>
        )}
      </div>
      <div className="mt-1 flex min-h-[1.1rem] flex-wrap items-center justify-center gap-0.5 text-[10px] font-black uppercase">
        {goals > 0 && <span className="bg-pitch-green px-1 text-paper ring-1 ring-ink">{goals > 1 ? `${goals}×` : ''}Goal</span>}
        {assists > 0 && <span className="bg-broadcast-gold px-1 text-ink ring-1 ring-ink">{assists > 1 ? `${assists}×` : ''}Ast</span>}
        {bonus > 0 && <span className="bg-spot px-1 text-ink ring-1 ring-ink">+{bonus} bonus</span>}
        {b?.defcon_reached && <span className="bg-ink px-1 text-paper">Defcon +2</span>}
        {started && <span className="text-paper/90 [text-shadow:0_1px_0_rgba(0,0,0,0.7)]">{b?.minutes ?? 0}'</span>}
      </div>
      {!started && fixture && (
        <div className="mt-0.5 flex items-center gap-1 whitespace-nowrap bg-ink/75 px-1.5 py-px text-[10.5px] font-bold leading-tight text-paper">
          {crest && <img src={crest} alt="" className="size-3.5" />}
          <span className="font-display font-black uppercase">{fixture.opp} ({fixture.home ? 'H' : 'A'})</span>
          <span className="text-paper/70">{fixture.when}</span>
        </div>
      )}
    </Link>
  )
}

export function LivePitch({ squad, byPlayer, bonus, events, upcoming }: Props) {
  const bonusBy = new Map(bonus.map((b) => [b.player_id, b]))
  const count = (pid: number, kind: string) => events.filter((e) => e.player_id === pid && e.kind === kind).reduce((n, e) => n + e.count, 0)
  const starting = squad.filter((s) => s.slot === 'starting')
  const bench = squad.filter((s) => s.slot === 'bench')
  const card = (s: LiveSquadPlayer, onBench = false) => (
    <Card key={s.player_id} s={s} live={byPlayer.get(s.player_id)} b={bonusBy.get(s.player_id)} goals={count(s.player_id, 'goal')}
      assists={count(s.player_id, 'assist')} fixture={fixtureFor(s, upcoming)} bench={onBench} />
  )
  const total = starting.reduce((t, s) => {
    const l = byPlayer.get(s.player_id)
    return t + (l && l.play_state !== 'yet_to_play' ? l.points * l.multiplier : 0)
  }, 0)
  const toPlay = starting.filter((s) => (byPlayer.get(s.player_id)?.play_state ?? 'yet_to_play') === 'yet_to_play').length
  return (
    <div className="border-2 border-ink shadow-[6px_6px_0_var(--ink)]">
      <div className="relative overflow-hidden px-3 pb-4 pt-5"
        style={{ background: 'radial-gradient(ellipse at 50% 35%, rgba(255,255,255,0.10), transparent 60%), repeating-linear-gradient(0deg, #1d7437 0 52px, #22823e 52px 104px)' }}>
        <div className="pointer-events-none absolute inset-0 shadow-[inset_0_0_80px_rgba(0,0,0,0.45)]" aria-hidden="true" />
        <svg viewBox="0 0 68 60" className="pointer-events-none absolute inset-0 h-full w-full" preserveAspectRatio="none" aria-hidden="true">
          <g fill="none" stroke="white" strokeOpacity="0.4" strokeWidth="0.3">
            <rect x="1.5" y="1.5" width="65" height="57" /><rect x="18" y="1.5" width="32" height="12" /><rect x="26" y="1.5" width="16" height="4.5" />
            <path d="M 27.5 13.5 A 7 7 0 0 0 40.5 13.5" />
            <path d="M 24 58.5 A 10 10 0 0 1 44 58.5" /><line x1="1.5" y1="58.5" x2="66.5" y2="58.5" />
          </g>
        </svg>
        <div className="absolute right-3 top-2 z-10 flex items-baseline gap-2 bg-ink/80 px-2 py-0.5 text-paper">
          <span className="tabular font-display text-2xl font-black leading-none">{total}</span>
          <span className="text-[10px] font-bold uppercase tracking-[0.12em] text-paper/70">pts · {toPlay} to play</span>
        </div>
        <div className="relative flex min-h-[34rem] flex-col justify-between gap-3">
          {ROWS.map((pos) => {
            const row = starting.filter((s) => s.position === pos)
            return row.length ? <div key={pos} className="flex justify-center gap-4">{row.map((s) => card(s))}</div> : null
          })}
        </div>
      </div>
      <div className="flex flex-wrap items-start justify-center gap-4 border-t-2 border-ink px-4 py-3"
        style={{ background: 'linear-gradient(180deg, #2a2f36, #15181c)' }}>
        <span className="self-center font-display text-[12px] font-black uppercase tracking-[0.14em] text-paper/60 [writing-mode:vertical-rl] rotate-180">Bench</span>
        {bench.map((s) => card(s, true))}
      </div>
    </div>
  )
}
