import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import confetti from 'canvas-confetti'
import { PitchFor, TvCups, anyInPlay, useLiveMatches } from '@/components/match/PlayByPlay'
import { Odometer } from '@/components/ui/Odometer'
import { PlayerPhoto } from '@/components/ui/PlayerPhoto'
import { DepartureBoard } from '@/components/live/DepartureBoard'
import { NextKickoff } from '@/components/live/NextKickoff'
import { crestUrl, getJson } from '@/lib/api'
import { useLiveState } from '@/lib/liveStore'
import { useFetch } from '@/lib/useFetch'
import type { LiveMatch, LiveMatchPlayer, LiveSnapshot, LiveSquadPlayer } from '@/lib/types'

/** MATCHDAY TV - the gameweek as a broadcast for a second screen (rebuilt twice on 2026-12-06; the manager: "can't see the
 *  bonus race at all, nothing aesthetic").
 *  Scoreboard strip: points, where they are heading, live rank, the edge on the top 10k, bonus and defcon banked, armband.
 *  Left: your eleven on a floodlit pitch.
 *  Centre, the main event: a board per match in play - score, clock, xG, shots, momentum - with its bonus race as a
 *  leaderboard (BPS bars against the leader, the line for the three bonus places, your players lit gold with how far off
 *  they are and what a goal adds), then the provisional bonus your players hold from matches already over.
 *  Right: the live tracker, your men on the pitch, the danger men (top 10k own, you don't) and who is still to play.
 *  Bottom: today's goals. A goal or assist by one of yours takes the screen. */

interface Splash { id: number; kind: 'GOAL' | 'ASSIST' | 'RED CARD'; name: string; points: number; captain: boolean; photo?: number | null; team?: number | null
  shot?: { x: number; y: number; gy: number | null; gz: number | null } | null }
interface SwingSide { short: string; code: number | null; goals: number; next_goal: number }
interface StakePlayer { player_id: number; name: string; photo_code: number | null; team_code: number | null; position: string; stake: number; eo: number
  points: number; minutes: number; on_pitch: boolean; goal_swing: number; cs_swing: number }
interface SwingCard { fixture: number; status: string; minute: number | null; kickoff: string | null; home: SwingSide; away: SwingSide; cheer: string | null
  threats?: StakePlayer[]; allies?: StakePlayer[] }
interface Swing { status: string; edge?: number; matches?: SwingCard[] }
interface ConePlayer { player_id: number; points_now: number; remaining_mean: number }
interface Cone { status: string; forecast?: { mean: number; p10: number; p90: number }; players?: ConePlayer[] }
interface RaceRow { player_id: number; name: string; position: string; bps: number; rank: number; bonus: number | null; confirmed: boolean
  mine: boolean; starting: boolean; minutes: number; to_bonus: number | null; to_next: number | null; lead: number | null
  goal_adds: number; assist_adds: number; dc: number | null; dc_threshold: number | null; dc_reached: boolean | null; finished: boolean }
interface RaceMatch { fixture: number; home: string; away: string; finished: boolean; bonus_line: number | null; top: RaceRow[]; yours_below: RaceRow[] }
interface Race { status: string; matches?: RaceMatch[]; players?: Record<string, RaceRow> }
interface Flash { id: number; tone: 'green' | 'gold' | 'red'; head: string; name: string; sub: string }

const GoalReplay = lazy(() => import('@/components/live/GoalReplay').then((m) => ({ default: m.GoalReplay })))
const GOLD = '#ffc400', SPOT = '#ff4614', GREEN = '#3ddc84', RED = '#ff6b55', INK = '#07090d', BLUE = '#5aa2ff'
const PLACE = ['#ffc400', '#d9dde4', '#d08a4c']
const ROWS = ['GKP', 'DEF', 'MID', 'FWD'] as const
const pad2 = (n: number) => String(n).padStart(2, '0')
const ordinal = (n: number) => `${n}${n % 10 === 1 && n % 100 !== 11 ? 'st' : n % 10 === 2 && n % 100 !== 12 ? 'nd' : n % 10 === 3 && n % 100 !== 13 ? 'rd' : 'th'}`
const signed = (n: number, d = 1) => `${n >= 0 ? '+' : '−'}${Math.abs(n).toFixed(d)}`
const inPlay = (m: LiveMatch) => m.status === 'LIVE' || m.status === 'HALFTIME'

function findGoalShot(snap: LiveSnapshot, name: string): Splash['shot'] {
  const want = name.toLowerCase().split('.').pop()?.trim() ?? ''
  const g = (snap.active_matches ?? []).flatMap((m) => m.shots ?? [])
    .filter((s) => s.outcome?.toLowerCase() === 'goal' && s.x !== null && s.y !== null && (s.player_name ?? '').toLowerCase().includes(want))
    .sort((a, b) => (b.minute ?? 0) - (a.minute ?? 0))[0]
  return g ? { x: g.x!, y: g.y!, gy: g.goal_crossed_y, gz: g.goal_crossed_z } : null
}

function Clock() {
  const [now, setNow] = useState(new Date())
  useEffect(() => { const t = window.setInterval(() => setNow(new Date()), 1000); return () => window.clearInterval(t) }, [])
  return <span className="tabular font-display text-[1.35rem] font-black text-paper/60">{pad2(now.getHours())}:{pad2(now.getMinutes())}</span>
}

function minuteOf(m: LiveMatch): number {
  const n = parseInt(String(m.live_minute ?? '').replace(/[^0-9]/g, ''), 10)
  return Number.isFinite(n) ? n : m.status === 'HALFTIME' ? 45 : 0
}

function Kicker({ children, color = SPOT, right }: { children: React.ReactNode; color?: string; right?: React.ReactNode }) {
  return (
    <div className="mb-2 flex items-center justify-between">
      <span className="tv-kicker" style={{ color }}>{children}</span>
      {right}
    </div>
  )
}

/** One cell of the scoreboard strip. */
function Cell({ label, children, sub, first, tone }: { label: string; children: React.ReactNode; sub?: React.ReactNode; first?: boolean; tone?: string }) {
  return (
    <div className={`flex min-w-0 flex-col justify-center px-5 py-2 ${first ? '' : 'border-l border-white/[0.07]'}`}
      style={first ? { background: `linear-gradient(135deg, ${SPOT}, #d43400)`, color: INK } : undefined}>
      <div className="text-[10.5px] font-black uppercase tracking-[0.22em]" style={{ color: first ? '#07090dcc' : tone ? `${tone}cc` : '#fbf6ea80' }}>{label}</div>
      <div className="flex items-end gap-2">{children}</div>
      {sub && <div className="truncate text-[10.5px] font-bold uppercase tracking-[0.1em]" style={{ color: first ? '#07090daa' : '#fbf6ea70' }}>{sub}</div>}
    </div>
  )
}

/** One of your players on the pitch. */
function PitchPlayer({ s, pts, state, events, race, kickoff }: { s: LiveSquadPlayer; pts: number; state: string; events: { goal: number; assist: number; red: number }
  race?: RaceRow; kickoff?: string | null }) {
  const live = state === 'live'
  const done = state === 'played'
  const waiting = !live && !done
  const bonus = race?.bonus ?? 0
  const dcHit = !!race?.dc_reached
  return (
    <div className={`relative flex w-[5.6rem] flex-col items-center ${waiting ? 'opacity-60' : ''}`}>
      <div className={`relative ${live ? 'tv-live-ring' : ''}`}>
        <PlayerPhoto code={s.photo_code ?? null} teamCode={s.team_code ?? null} isGkp={s.position === 'GKP'} className="h-[3.9rem] w-[3.3rem] drop-shadow-[0_6px_8px_rgba(0,0,0,0.6)]" />
        {(s.is_captain || s.is_vice) && (
          <span className="absolute -left-2 top-0 grid size-[1.35rem] place-items-center rounded-full font-display text-[12px] font-black shadow"
            style={s.is_captain ? { background: GOLD, color: INK } : { background: INK, color: '#fbf6ea', border: '2px solid #fbf6eaaa' }}>{s.is_captain ? 'C' : 'V'}</span>
        )}
        <div className="absolute -right-2.5 top-0 flex flex-col gap-0.5">
          {Array.from({ length: events.goal }).map((_, i) => <span key={`g${i}`} className="grid size-[1.15rem] place-items-center rounded-full bg-paper text-[10px] shadow">⚽</span>)}
          {Array.from({ length: events.assist }).map((_, i) => <span key={`a${i}`} className="grid size-[1.15rem] place-items-center rounded-full font-display text-[10px] font-black shadow" style={{ background: GREEN, color: INK }}>A</span>)}
          {events.red > 0 && <span className="h-[1.15rem] w-3 rounded-[2px]" style={{ background: '#ff3b30' }} />}
        </div>
      </div>
      <div className="mt-1 w-full overflow-hidden rounded-md text-center shadow-[0_8px_16px_-6px_rgba(0,0,0,0.8)]">
        <div className="truncate bg-[#0a0d12]/95 px-1 font-display text-[12.5px] font-black uppercase leading-[1.5] text-paper">{s.web_name}</div>
        <div className={`tabular font-display text-[1.45rem] font-black leading-[1.15] ${live ? 'animate-pulse' : ''}`}
          style={{ background: done || live ? `linear-gradient(180deg, #ffd23a, ${GOLD})` : '#252b35', color: done || live ? INK : '#fbf6ea99' }}>
          {waiting ? <span className="text-[11px] uppercase tracking-[0.06em]">{kickoff ?? 'to play'}</span> : <Odometer value={pts} className="justify-center" />}
        </div>
        {(live || done) && (bonus > 0 || dcHit || (live && race?.dc_threshold)) && (
          <div className="flex items-center justify-center gap-1 bg-[#0a0d12]/95 px-1 py-[2px]">
            {bonus > 0 && <span className="rounded-sm px-1 text-[10px] font-black" style={{ background: GOLD, color: INK }}>+{bonus}B</span>}
            {dcHit ? <span className="rounded-sm px-1 text-[10px] font-black" style={{ background: GREEN, color: INK }}>DC+2</span>
              : live && race?.dc_threshold ? <span className="tabular text-[10px] font-black text-paper/70">DC {race.dc ?? 0}/{race.dc_threshold}</span> : null}
          </div>
        )}
      </div>
    </div>
  )
}

function Momentum({ points }: { points: { minute: number; value: number }[] }) {
  if (points.length < 3) return null
  const w = 300, h = 30
  const max = Math.max(...points.map((p) => Math.abs(p.value)), 1)
  const x = (m: number) => (Math.min(95, m) / 95) * w
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="h-7 w-full" preserveAspectRatio="none" aria-label="momentum, home up, away down">
      <line x1={0} x2={w} y1={h / 2} y2={h / 2} stroke="#fbf6ea22" />
      <line x1={x(45)} x2={x(45)} y1={0} y2={h} stroke="#fbf6ea33" strokeDasharray="2 2" />
      {points.map((p) => {
        const v = (p.value / max) * (h / 2 - 1)
        return <rect key={p.minute} x={x(p.minute)} width={w / 95 + 0.5} y={v > 0 ? h / 2 - v : h / 2} height={Math.abs(v)} fill={v > 0 ? '#fbf6eacc' : BLUE} rx={0.5} />
      })}
    </svg>
  )
}

function StatPair({ label, h, a, fmt = (v: number) => String(v) }: { label: string; h?: number | null; a?: number | null; fmt?: (v: number) => string }) {
  if (h == null && a == null) return null
  const hv = h ?? 0, av = a ?? 0, t = hv + av || 1
  return (
    <div>
      <div className="flex items-baseline justify-between text-[12px]">
        <span className="tabular font-display text-[15px] font-black">{fmt(hv)}</span>
        <span className="text-[9.5px] font-black uppercase tracking-[0.16em] text-paper/45">{label}</span>
        <span className="tabular font-display text-[15px] font-black" style={{ color: BLUE }}>{fmt(av)}</span>
      </div>
      <div className="mt-0.5 flex h-[5px] gap-[2px] overflow-hidden rounded-full">
        <span className="tv-bar rounded-l-full" style={{ width: `${(hv / t) * 100}%`, background: '#fbf6eadd' }} />
        <span className="tv-bar rounded-r-full" style={{ width: `${(av / t) * 100}%`, background: BLUE }} />
      </div>
    </div>
  )
}

/** The bonus race of one match as a leaderboard: top three, the line, the chasers, then yours below. */
function BonusRace({ race, compact }: { race: RaceMatch; compact?: boolean }) {
  const ranked = [...race.top].sort((a, b) => a.rank - b.rank || b.bps - a.bps)
  const inBonus = ranked.filter((r) => (r.bonus ?? 0) > 0)
  const chasers = ranked.filter((r) => !(r.bonus ?? 0)).slice(0, compact ? 1 : 2)
  const mineBelow = race.yours_below.filter((r) => !ranked.some((t) => t.player_id === r.player_id))
  const leader = Math.max(1, ...ranked.map((r) => r.bps))
  const Row = ({ r }: { r: RaceRow }) => {
    const b = r.bonus ?? 0
    const tone = b ? PLACE[3 - b] : undefined
    return (
      <div className={`grid grid-cols-[1.4rem_minmax(0,7.5rem)_1fr_2rem_2.2rem] items-center gap-2 rounded-md px-1.5 py-[3px] ${r.mine ? 'bg-[#ffc400]/[0.13] ring-1 ring-[#ffc400]/50' : ''}`}>
        <span className="grid size-[1.3rem] place-items-center rounded-full font-display text-[11px] font-black"
          style={b ? { background: tone, color: INK } : { background: '#ffffff10', color: '#fbf6ea80' }}>{r.rank || '–'}</span>
        <span className={`truncate font-display text-[14.5px] font-black uppercase leading-none ${r.mine ? '' : 'text-paper/85'}`} style={r.mine ? { color: GOLD } : undefined}>{r.name}</span>
        <span className="relative h-[7px] overflow-hidden rounded-full bg-white/[0.06]">
          <span className="tv-bar absolute inset-y-0 left-0 rounded-full" style={{ width: `${Math.max(3, (r.bps / leader) * 100)}%`, background: r.mine ? GOLD : b ? `${tone}cc` : '#fbf6ea55' }} />
        </span>
        <span className="tabular text-right font-display text-[15px] font-black text-paper/90">{r.bps}</span>
        <span className="flex justify-end gap-[2px]">
          {[1, 2, 3].map((k) => <span key={k} className="h-[11px] w-[5px] -skew-x-12" style={{ background: k <= b ? (tone ?? GOLD) : '#ffffff14' }} />)}
        </span>
      </div>
    )
  }
  return (
    <div>
      <div className="mb-1 flex items-center justify-between">
        <span className="text-[10px] font-black uppercase tracking-[0.2em] text-paper/50">bonus race{race.finished ? ' · final' : ' · live bps'}</span>
        {race.bonus_line != null && <span className="text-[10px] font-bold uppercase tracking-[0.12em] text-paper/40">bonus line {race.bonus_line} bps</span>}
      </div>
      <div className="space-y-[2px]">
        {inBonus.map((r) => <Row key={r.player_id} r={r} />)}
        <div className="my-1 flex items-center gap-2">
          <span className="h-px flex-1 border-t border-dashed border-[#ffc400]/40" />
          <span className="text-[9px] font-black uppercase tracking-[0.2em]" style={{ color: `${GOLD}99` }}>bonus line</span>
          <span className="h-px flex-1 border-t border-dashed border-[#ffc400]/40" />
        </div>
        {chasers.map((r) => <Row key={r.player_id} r={r} />)}
        {mineBelow.slice(0, 3).map((r) => <Row key={r.player_id} r={r} />)}
      </div>
      {[...ranked, ...mineBelow].filter((r) => r.mine && !(r.bonus ?? 0) && !r.finished).slice(0, 2).map((r) => (
        <div key={r.player_id} className="mt-1 text-[11.5px] font-bold" style={{ color: GOLD }}>
          {r.name}: {r.to_bonus != null ? `${r.to_bonus} bps off a bonus point` : 'outside the bonus'} · a goal adds {r.goal_adds} bps, an assist {r.assist_adds}
        </div>
      ))}
    </div>
  )
}

function MatchBoard({ m, race, card, selected, onPick, mine, compact }: { m: LiveMatch; race?: RaceMatch; card?: SwingCard; selected: boolean
  onPick: () => void; mine: { name: string; pts: number }[]; compact?: boolean }) {
  const h = m.team_stats?.home, a = m.team_stats?.away
  const min = minuteOf(m)
  return (
    <button type="button" onClick={onPick} className={`tv-glass is-live block w-full p-3 text-left ${selected ? 'outline outline-2 outline-offset-2 outline-[#ffc400]/70' : ''}`}>
      <div className="grid grid-cols-[1fr_auto_1fr] items-center gap-3">
        <span className="flex min-w-0 items-center gap-2 font-display text-[1.45rem] font-black uppercase">
          {crestUrl(m.home_code) && <img src={crestUrl(m.home_code)!} alt="" className="size-8 drop-shadow" />}{m.home_short}
        </span>
        <div className="flex flex-col items-center">
          <span className="tabular rounded-md bg-black/40 px-3 font-display text-[2.4rem] font-black leading-[1.1] shadow-inner">
            {m.home_score ?? 0}<span className="mx-1.5 text-paper/30">–</span>{m.away_score ?? 0}
          </span>
          <span className="mt-0.5 flex items-center gap-1.5 font-display text-[13px] font-black uppercase" style={{ color: SPOT }}>
            <span className="size-1.5 animate-pulse rounded-full" style={{ background: SPOT }} />{m.status === 'HALFTIME' ? 'half time' : m.live_minute ?? 'live'}
          </span>
        </div>
        <span className="flex min-w-0 items-center justify-end gap-2 font-display text-[1.45rem] font-black uppercase">
          {m.away_short}{crestUrl(m.away_code) && <img src={crestUrl(m.away_code)!} alt="" className="size-8 drop-shadow" />}
        </span>
      </div>
      <div className="mt-2 h-[3px] overflow-hidden rounded-full bg-white/[0.07]">
        <span className="tv-bar block h-full rounded-full" style={{ width: `${Math.min(100, (min / 90) * 100)}%`, background: `linear-gradient(90deg, ${SPOT}66, ${SPOT})` }} />
      </div>
      {(h || a) && (
        <div className={`mt-2 grid gap-x-5 gap-y-1.5 ${compact ? 'grid-cols-2' : 'grid-cols-2'}`}>
          <StatPair label="xG" h={h?.xg} a={a?.xg} fmt={(v) => v.toFixed(2)} />
          <StatPair label="shots" h={h?.shots} a={a?.shots} />
          {!compact && <StatPair label="on target" h={h?.shots_on_target} a={a?.shots_on_target} />}
          {!compact && <StatPair label="possession" h={h?.possession_pct} a={a?.possession_pct} fmt={(v) => `${Math.round(v)}%`} />}
        </div>
      )}
      {!compact && <div className="mt-1.5"><Momentum points={m.momentum ?? []} /></div>}
      {race && <div className="mt-2 border-t border-white/[0.07] pt-2"><BonusRace race={race} compact={compact} /></div>}
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.07] pt-1.5">
        <div className="flex flex-wrap gap-1">
          {mine.map((p) => (
            <span key={p.name} className="rounded-sm bg-white/[0.06] px-1.5 py-0.5 text-[12px] font-bold">
              {p.name} <span className="tabular font-display font-black" style={{ color: GOLD }}>{p.pts}</span>
            </span>
          ))}
        </div>
        {card && (
          <span className="text-[11px] font-bold uppercase tracking-[0.06em] text-paper/55">
            next goal on the 10k: {card.home.short} <b className="tabular font-display" style={{ color: card.home.next_goal >= 0 ? GREEN : RED }}>{signed(card.home.next_goal)}</b>
            {' · '}{card.away.short} <b className="tabular font-display" style={{ color: card.away.next_goal >= 0 ? GREEN : RED }}>{signed(card.away.next_goal)}</b> pts
          </span>
        )}
      </div>
    </button>
  )
}

/** A player of yours in a match that is on, in one row. */
function OnNowRow({ s, p, pts, race, match }: { s?: LiveSquadPlayer; p: LiveMatchPlayer; pts: number; race?: RaceRow; match: LiveMatch }) {
  const on = p.substituted_off_minute == null && (p.started || p.substituted_on_minute != null)
  const thr = race?.dc_threshold
  const bits: { k: string; v: string; hot?: boolean }[] = [
    { k: 'shots', v: `${p.shots ?? 0}`, hot: (p.shots ?? 0) >= 2 },
    { k: 'xG', v: (p.xg ?? 0).toFixed(2), hot: (p.xg ?? 0) >= 0.3 },
    { k: 'chances', v: `${p.key_passes ?? 0}`, hot: (p.key_passes ?? 0) >= 2 },
    { k: 'xA', v: (p.xa ?? 0).toFixed(2), hot: (p.xa ?? 0) >= 0.2 },
    { k: 'bps', v: race && race.bps ? `${race.bps}` : '—', hot: !!race?.bonus },
    ...(thr ? [{ k: 'defcon', v: race?.dc_reached ? '+2' : `${race?.dc ?? 0}/${thr}`, hot: !!race?.dc_reached }] : []),
    { k: 'rating', v: p.rating != null ? p.rating.toFixed(1) : '—', hot: (p.rating ?? 0) >= 7.5 },
  ]
  return (
    <div className="flex items-center gap-2.5 rounded-lg bg-white/[0.035] p-2">
      <PlayerPhoto code={s?.photo_code ?? null} teamCode={s?.team_code ?? null} isGkp={s?.position === 'GKP'} className="h-11 w-9" />
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2">
          <span className="truncate font-display text-[1.05rem] font-black uppercase leading-none">{p.web_name}{s?.is_captain ? <span style={{ color: GOLD }}> ©</span> : null}</span>
          <span className="shrink-0 text-[10.5px] font-bold uppercase tracking-[0.08em] text-paper/50">
            {on ? `${p.minutes ?? 0}' on` : p.substituted_off_minute != null ? `off ${p.substituted_off_minute}'` : 'bench'} · {match.home_short}–{match.away_short}
          </span>
        </div>
        <div className="mt-1 flex flex-wrap gap-x-2.5 gap-y-0.5">
          {bits.map((b) => (
            <span key={b.k} className="text-[11px] font-bold uppercase text-paper/45">
              {b.k} <b className="tabular font-display text-[13px]" style={{ color: b.hot ? GREEN : '#fbf6eadd' }}>{b.v}</b>
            </span>
          ))}
        </div>
      </div>
      <span className="tabular font-display text-[2rem] font-black leading-none" style={{ color: GOLD }}>{pts}</span>
    </div>
  )
}

function uniqueBy<T>(xs: T[], key: (x: T) => number): T[] {
  const seen = new Set<number>()
  return xs.filter((x) => { const k = key(x); if (seen.has(k)) return false; seen.add(k); return true })
}

export function TvScreen() {
  const state = useLiveState()
  const swingState = useFetch(() => getJson<Swing>('/api/swing'), [], 15000)
  const raceState = useFetch(() => getJson<Race>('/api/bonusrace'), [], 20000)
  const coneState = useFetch(() => getJson<Cone>('/api/livecone'), [], 30000)
  const pbpMatches = useLiveMatches()
  const snap: LiveSnapshot | null = state.status === 'ready' ? state.data : null
  const swing = swingState.status === 'ready' && swingState.data.status === 'ok' ? swingState.data : null
  const cone = coneState.status === 'ready' && coneState.data.status === 'ok' ? coneState.data : null
  const captainId = snap?.squad?.find((s) => s.is_captain)?.player_id ?? null
  const [splash, setSplash] = useState<Splash | null>(null)
  const [pitchId, setPitchId] = useState<number | null>(null)
  const prev = useRef<{ pts: Map<number, number>; ev: Map<string, number> } | null>(null)
  const [log, setLog] = useState<string[]>([])
  const [full, setFull] = useState(false)
  const squad = useMemo(() => new Map((snap?.squad ?? []).map((s) => [s.player_id, s])), [snap])
  const race = raceState.status === 'ready' && raceState.data.status === 'ok' ? raceState.data : null
  const raceOf = (pid: number): RaceRow | undefined => {
    const r = race?.players?.[String(pid)]
    if (r) return r
    const bd = (snap?.bonus_defcon ?? []).find((x) => x.player_id === pid)
    if (!bd) return undefined
    return { player_id: pid, name: bd.web_name, position: '', bps: 0, rank: 0, bonus: bd.confirmed_bonus ?? bd.provisional_bonus,
      confirmed: bd.confirmed_bonus != null, mine: true, starting: true, minutes: bd.minutes ?? 0, to_bonus: null, to_next: null, lead: null,
      goal_adds: 0, assist_adds: 0, dc: bd.defensive_contribution, dc_threshold: bd.defcon_threshold, dc_reached: bd.defcon_reached, finished: false }
  }
  const [flash, setFlash] = useState<Flash | null>(null)
  const prevRace = useRef<Record<string, RaceRow> | null>(null)

  // Defensive contributions reached and bonus places won or lost by your starters: a lower third and a crawl line.
  useEffect(() => {
    const now = race?.players
    if (!now) return
    const before = prevRace.current
    prevRace.current = now
    if (!before) return
    const lines: string[] = []
    let shown: Flash | null = null
    for (const [pid, r] of Object.entries(now)) {
      const was = before[pid]
      if (!was || !r.starting) continue
      if (r.dc_reached && !was.dc_reached) {
        lines.push(`DEFCON +2 · ${r.name}`)
        shown = shown ?? { id: Date.now(), tone: 'green', head: 'Defcon +2', name: r.name, sub: `${r.dc} defensive contributions` }
      }
      const b = r.bonus ?? 0, wb = was.bonus ?? 0
      if (b > wb) {
        lines.push(`${wb === 0 ? 'INTO THE BONUS' : 'UP THE BONUS'} · ${r.name} +${b}`)
        shown = shown ?? { id: Date.now(), tone: 'gold', head: wb === 0 ? 'Into the bonus' : 'Up the bonus', name: r.name, sub: `+${b} provisional · ${r.bps} bps, ${ordinal(r.rank)} in his match` }
      } else if (b < wb && !r.finished) {
        lines.push(`${b === 0 ? 'OUT OF THE BONUS' : 'DOWN THE BONUS'} · ${r.name}${b ? ` +${b}` : ''}`)
        shown = shown ?? { id: Date.now(), tone: 'red', head: b === 0 ? 'Out of the bonus' : 'Down the bonus', name: r.name, sub: r.to_bonus != null ? `${r.to_bonus} bps off a bonus place` : `+${b} provisional` }
      }
    }
    if (lines.length) setLog((l) => [...lines, ...l].slice(0, 30))
    if (shown) {
      const id = shown.id
      setFlash(shown)
      window.setTimeout(() => setFlash((f) => (f && f.id === id ? null : f)), 6000)
    }
  }, [race])

  useEffect(() => {
    if (!snap) return
    const pts = new Map((snap.points?.by_player ?? []).map((b) => [b.player_id, b.points * Math.max(1, b.multiplier)]))
    const ev = new Map((snap.match_events ?? []).map((e) => [`${e.player_id}:${e.kind}`, e.count]))
    const before = prev.current
    prev.current = { pts, ev }
    if (!before) return
    const lines: string[] = []
    let best: Splash | null = null
    for (const e of snap.match_events ?? []) {
      const was = before.ev.get(`${e.player_id}:${e.kind}`) ?? 0
      if (e.count <= was || !squad.has(e.player_id)) continue
      const kind = e.kind === 'goal' ? 'GOAL' : e.kind === 'assist' ? 'ASSIST' : 'RED CARD'
      const sp = squad.get(e.player_id)
      const name = e.web_name ?? sp?.web_name ?? ''
      lines.push(`${kind} · ${name}`)
      const gained = (pts.get(e.player_id) ?? 0) - (before.pts.get(e.player_id) ?? 0)
      const cand: Splash = { id: Date.now(), kind, name, points: gained, captain: e.player_id === captainId, photo: sp?.photo_code, team: sp?.team_code,
        shot: kind === 'GOAL' ? findGoalShot(snap, name) : null }
      if (!best || (kind === 'GOAL' && best.kind !== 'GOAL')) best = cand
    }
    for (const [pid, p] of pts) {
      const was = before.pts.get(pid) ?? 0
      if (p - was >= 2 && !lines.some((l) => l.endsWith(squad.get(pid)?.web_name ?? '#'))) lines.push(`+${p - was} · ${squad.get(pid)?.web_name ?? pid}`)
    }
    if (lines.length) setLog((l) => [...lines, ...l].slice(0, 30))
    if (best) {
      setSplash(best)
      if (best.kind !== 'RED CARD') {
        const colors = [SPOT, GOLD, '#fbf6ea', '#0b7d40']
        confetti({ particleCount: best.captain ? 260 : 160, spread: 90, origin: { y: 0.6 }, colors, scalar: 1.2 })
        window.setTimeout(() => confetti({ particleCount: 120, angle: 60, spread: 70, origin: { x: 0 }, colors }), 250)
        window.setTimeout(() => confetti({ particleCount: 120, angle: 120, spread: 70, origin: { x: 1 }, colors }), 400)
      }
      window.setTimeout(() => setSplash((s) => (s && s.id === best!.id ? null : s)), best.shot ? 10500 : 6500)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [snap])

  const toggleFull = () => {
    if (document.fullscreenElement) { void document.exitFullscreen(); setFull(false) } else { void document.documentElement.requestFullscreen(); setFull(true) }
  }

  const points = snap?.points
  const matches = snap?.active_matches ?? []
  const liveMatches = [...matches.filter(inPlay)].sort((a, b) => Number(b.is_squad_match) - Number(a.is_squad_match))
  const pitchMatch = matches.find((m) => m.match_id === pitchId) ?? liveMatches[0]
  const live = liveMatches.length > 0
  const byPlayer = new Map((points?.by_player ?? []).map((b) => [b.player_id, b]))
  const ptsOf = (pid: number) => { const b = byPlayer.get(pid); return b ? b.points * Math.max(1, b.multiplier) : 0 }
  const evOf = (pid: number) => {
    const out = { goal: 0, assist: 0, red: 0 }
    for (const e of snap?.match_events ?? []) if (e.player_id === pid) {
      if (e.kind === 'goal') out.goal += e.count
      else if (e.kind === 'assist') out.assist += e.count
      else if (e.kind.includes('red')) out.red += e.count
    }
    return out
  }
  const starters = (snap?.squad ?? []).filter((s) => s.slot === 'starting')
  const bench = (snap?.squad ?? []).filter((s) => s.slot === 'bench')
  const rank = snap?.rank
  const edge = swing?.edge
  const cardFor = (m: LiveMatch) => (swing?.matches ?? []).find((c) => c.home.short === m.home_short && c.away.short === m.away_short)
  const raceFor = (m: LiveMatch) => (race?.matches ?? []).find((r) => r.home === m.home_short && r.away === m.away_short)

  const kickoffOf = new Map<number, string>()
  for (const u of snap?.upcoming ?? []) {
    const d = new Date(u.kickoff_time)
    const label = `${d.toLocaleDateString(undefined, { weekday: 'short' })} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`
    for (const p of u.players) if (!kickoffOf.has(p.player_id)) kickoffOf.set(p.player_id, label)
  }
  const remaining = new Map((cone?.players ?? []).map((p) => [p.player_id, p.remaining_mean]))
  const toPlay = starters.filter((s) => { const st = byPlayer.get(s.player_id)?.play_state; return st !== 'played' && st !== 'live' })
  const onNow = uniqueBy(liveMatches.flatMap((m) => (m.my_players ?? []).filter((p) => squad.get(p.player_id)?.slot === 'starting').map((p) => ({ p, m }))), (x) => x.p.player_id)

  // Bonus and defcon across your eleven (provisional bonus until FPL confirms).
  const mult = (pid: number) => Math.max(1, byPlayer.get(pid)?.multiplier ?? 1)
  const bonusHeld = starters.reduce((t, s) => t + (raceOf(s.player_id)?.bonus ?? 0) * mult(s.player_id), 0)
  const dcHits = starters.filter((s) => raceOf(s.player_id)?.dc_reached).length
  const banked = starters.map((s) => ({ s, r: raceOf(s.player_id) }))
    .filter(({ s, r }) => r && (r.bonus ?? 0) > 0 && byPlayer.get(s.player_id)?.play_state === 'played')

  const openCards = (swing?.matches ?? []).filter((c) => c.status !== 'done')
  const threats = uniqueBy(openCards.flatMap((c) => (c.threats ?? []).map((t) => ({ ...t, card: c }))).sort((a, b) => a.stake - b.stake), (t) => t.player_id).slice(0, 4)
  const allies = uniqueBy(openCards.flatMap((c) => (c.allies ?? []).map((t) => ({ ...t, card: c }))).sort((a, b) => b.stake - a.stake), (t) => t.player_id).slice(0, 3)

  const goals = matches.flatMap((m) => (m.shots ?? []).filter((s) => s.outcome?.toLowerCase() === 'goal').map((s) => ({
    minute: s.minute ?? 0, text: `${s.minute}’ GOAL ${s.player_name ?? ''} · ${m.home_short}–${m.away_short}`,
  }))).sort((a, b) => b.minute - a.minute).map((g) => g.text)
  const ticker = [...log, ...goals]
  const forecast = cone?.forecast
  const cap = snap?.squad?.find((s) => s.is_captain)
  const compact = liveMatches.length >= 3

  return (
    <div className="tv fixed inset-0 overflow-hidden bg-[#06080b] text-paper">
      <div className="tv-floodlight pointer-events-none absolute inset-0" />

      {/* Top bar */}
      <div className="relative z-10 flex items-center justify-between px-6 pb-2 pt-3">
        <div className="flex items-center gap-3">
          <span className={`rounded-sm px-2 py-0.5 font-display text-[13px] font-black uppercase tracking-[0.14em] ${live ? 'animate-pulse' : ''}`}
            style={{ background: live ? SPOT : '#ffffff14', color: live ? INK : '#fbf6ea80' }}>{live ? '● live' : 'off air'}</span>
          <span className="font-display text-[1.5rem] font-black uppercase tracking-[0.04em]">Matchday <span style={{ color: GOLD }}>GW{snap?.gw?.event ?? snap?.event ?? ''}</span></span>
          <span className="font-display text-[12px] font-black uppercase tracking-[0.22em] text-paper/45">{live || anyInPlay(pbpMatches) ? `${liveMatches.length} in play` : 'nothing in play'}</span>
        </div>
        <div className="flex items-center gap-4">
          <button type="button" onClick={toggleFull} className="rounded-md border border-white/15 bg-white/[0.04] px-3 py-1 font-display text-[11.5px] font-black uppercase tracking-[0.1em] text-paper/70 hover:text-paper">{full ? 'Exit full screen' : 'Full screen'}</button>
          <Link to="/live" className="font-display text-[11.5px] font-black uppercase tracking-[0.1em] text-paper/45 hover:text-paper">Exit TV</Link>
          <Clock />
        </div>
      </div>

      {/* Scoreboard strip */}
      <div className="relative z-10 mx-6 grid grid-cols-[1.15fr_1fr_1.15fr_1fr_1.1fr_1.6fr] overflow-hidden rounded-[14px] border border-white/[0.07] bg-[#10151c]/90 shadow-[inset_0_1px_0_rgba(255,255,255,0.08),0_24px_50px_-24px_rgba(0,0,0,0.9)]">
        <Cell first label="your points" sub={`${points?.played ?? 0} done · ${points?.live ?? 0} on · ${points?.yet_to_play ?? 0} to play`}>
          <Odometer value={points?.points ?? 0} className="font-display text-[3.6rem] font-black leading-[0.95]" />
        </Cell>
        <Cell label="heading for" sub={forecast ? `${Math.round(forecast.p10)}–${Math.round(forecast.p90)}, 8 times in 10` : 'forecasting'}>
          <span className="tabular font-display text-[2.7rem] font-black leading-none">{forecast ? Math.round(forecast.mean) : '—'}</span>
        </Cell>
        <Cell label="live rank" sub={rank?.rank_gain != null ? <span style={{ color: rank.rank_gain >= 0 ? GREEN : RED }}>{rank.rank_gain >= 0 ? '▲' : '▼'} {Math.abs(rank.rank_gain).toLocaleString()} this week</span> : 'estimate'}>
          <span className="tabular font-display text-[2.4rem] font-black leading-none">{rank?.estimated_rank ? rank.estimated_rank.toLocaleString() : '—'}</span>
        </Cell>
        <Cell label="vs top 10k" tone={edge == null ? undefined : edge >= 0 ? GREEN : RED} sub="pts vs their average">
          <span className="tabular font-display text-[2.7rem] font-black leading-none" style={{ color: edge == null ? undefined : edge >= 0 ? GREEN : RED }}>{edge == null ? '—' : signed(edge)}</span>
        </Cell>
        <Cell label="bonus · defcon" tone={GOLD} sub="provisional">
          <span className="tabular font-display text-[2.4rem] font-black leading-none" style={{ color: GOLD }}>+{bonusHeld}</span>
          <span className="tabular pb-1 font-display text-[1.3rem] font-black leading-none" style={{ color: GREEN }}>{dcHits ? `+${dcHits * 2} DC` : ''}</span>
        </Cell>
        <Cell label={`captain · ${(points?.captain_play_state ?? '').replace(/_/g, ' ')}`} tone={GOLD}>
          <div className="flex w-full items-center gap-3">
            {cap && <PlayerPhoto code={cap.photo_code ?? null} teamCode={cap.team_code ?? null} className="h-12 w-10" />}
            <span className="min-w-0 flex-1 truncate font-display text-[1.6rem] font-black uppercase leading-none">{points?.captain_name ?? '—'}</span>
            <span className="tabular font-display text-[2.7rem] font-black leading-none" style={{ color: GOLD }}>{points?.captain_points ?? 0}</span>
          </div>
        </Cell>
      </div>

      <div className="relative z-10 grid h-[calc(100vh-13.4rem)] grid-cols-[29rem_minmax(0,1fr)_23.5rem] gap-4 px-6 pt-4">
        {/* Your eleven */}
        <div className="tv-glass tv-pitch relative flex min-h-0 flex-col overflow-hidden">
          <div className="pointer-events-none absolute inset-3 rounded-md border-2 border-white/20" />
          <div className="pointer-events-none absolute left-1/2 top-3 h-[11%] w-[40%] -translate-x-1/2 border-2 border-t-0 border-white/20" />
          <div className="pointer-events-none absolute left-1/2 top-3 h-[4.5%] w-[18%] -translate-x-1/2 border-2 border-t-0 border-white/20" />
          <div className="pointer-events-none absolute bottom-[-3.5rem] left-1/2 size-28 -translate-x-1/2 rounded-full border-2 border-white/20" />
          <div className="relative z-[1] flex flex-1 flex-col justify-around py-3">
            {ROWS.map((pos) => {
              const row = starters.filter((s) => s.position === pos)
              if (!row.length) return null
              return (
                <div key={pos} className="flex justify-center gap-1.5">
                  {row.map((s) => (
                    <PitchPlayer key={s.player_id} s={s} pts={ptsOf(s.player_id)} state={byPlayer.get(s.player_id)?.play_state ?? ''} events={evOf(s.player_id)}
                      race={raceOf(s.player_id)} kickoff={kickoffOf.get(s.player_id)} />
                  ))}
                </div>
              )
            })}
          </div>
          <div className="relative z-[1] flex flex-wrap items-center justify-center gap-1.5 border-t border-white/10 bg-black/50 px-3 py-2">
            <span className="mr-1 font-display text-[11px] font-black uppercase tracking-[0.22em] text-paper/45">bench</span>
            {bench.map((s) => {
              const sub = (snap?.autosubs ?? []).find((a) => a.into === s.player_id)
              return (
                <span key={s.player_id} className={`flex items-center gap-1.5 rounded-md px-2 py-0.5 font-display text-[13px] font-black uppercase ${sub ? 'bg-[#3ddc84]/15 text-paper ring-1 ring-[#3ddc84]/60' : 'bg-white/[0.05] text-paper/55'}`}>
                  {s.web_name}<span className="tabular" style={{ color: sub ? GREEN : undefined }}>{byPlayer.get(s.player_id)?.points ?? 0}</span>
                  {sub && <span className="text-[9.5px]" style={{ color: GREEN }}>{sub.status === 'made' ? `on for ${sub.out_name ?? ''}` : `ready for ${sub.out_name ?? ''}`}</span>}
                </span>
              )
            })}
          </div>
        </div>

        {/* The matches and their bonus races */}
        <div className="min-h-0 overflow-y-auto pb-14 pr-1">
          {liveMatches.length > 0 ? (
            <>
              <Kicker right={<span className="text-[11px] font-bold uppercase tracking-[0.12em] text-paper/40">click a match for its pitch</span>}>in play · bonus race</Kicker>
              <div className={`grid items-start gap-3 ${compact ? 'grid-cols-2' : 'grid-cols-1'}`}>
                {liveMatches.map((m) => (
                  <MatchBoard key={m.match_id} m={m} race={raceFor(m)} card={cardFor(m)} selected={pitchMatch?.match_id === m.match_id} onPick={() => setPitchId(m.match_id)}
                    mine={(m.my_players ?? []).map((p) => ({ name: p.web_name, pts: ptsOf(p.player_id) }))} compact={compact} />
                ))}
              </div>
            </>
          ) : anyInPlay(pbpMatches) ? <TvCups matches={pbpMatches} /> : (snap?.upcoming ?? []).length > 0 ? (
            <div className="space-y-4">
              <NextKickoff compact />
              <DepartureBoard matches={snap!.upcoming!} compact />
            </div>
          ) : (
            <div className="tv-glass flex h-48 items-center justify-center font-display text-3xl font-black uppercase text-paper/30">no matches on</div>
          )}
          {banked.length > 0 && (
            <div className="tv-glass mt-3 p-3">
              <Kicker color={GOLD}>bonus banked from finished games</Kicker>
              <div className="flex flex-wrap gap-2">
                {banked.map(({ s, r }) => (
                  <span key={s.player_id} className="flex items-center gap-2 rounded-md bg-[#ffc400]/10 px-2 py-1 ring-1 ring-[#ffc400]/40">
                    <span className="font-display text-[15px] font-black uppercase">{s.web_name}</span>
                    <span className="flex gap-[2px]">{[1, 2, 3].map((k) => <span key={k} className="h-[11px] w-[5px] -skew-x-12" style={{ background: k <= (r!.bonus ?? 0) ? GOLD : '#ffffff14' }} />)}</span>
                    <span className="tabular font-display text-[15px] font-black" style={{ color: GOLD }}>+{(r!.bonus ?? 0) * mult(s.player_id)}</span>
                    <span className="text-[10px] font-bold uppercase text-paper/45">{r!.confirmed ? 'confirmed' : `${r!.bps} bps`}</span>
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Tracker, your men, the danger */}
        <div className="flex min-h-0 flex-col gap-3 overflow-y-auto pb-14 pr-1 [&>*]:shrink-0">
          {pitchMatch?.fotmob_match_id && inPlay(pitchMatch) && (
            <PitchFor fotmobId={pitchMatch.fotmob_match_id} className="!mb-0" frame="tv-glass shrink-0 overflow-hidden p-1.5" />
          )}

          <div className="tv-glass p-3">
            <Kicker>your men on now</Kicker>
            {onNow.length ? (
              <div className="space-y-1.5">
                {onNow.map(({ p, m }) => <OnNowRow key={p.player_id} s={squad.get(p.player_id)} p={p} pts={ptsOf(p.player_id)} race={raceOf(p.player_id)} match={m} />)}
              </div>
            ) : (
              <div className="text-[13.5px] font-bold text-paper/55">
                None of your eleven are on right now{toPlay.length ? `. Next: ${toPlay[0].web_name}${kickoffOf.get(toPlay[0].player_id) ? `, ${kickoffOf.get(toPlay[0].player_id)}` : ''}.` : '.'}
              </div>
            )}
          </div>

          {threats.length > 0 && (
            <div className="tv-glass p-3">
              <Kicker color={RED}>danger men · the top 10k have them, you don’t play them</Kicker>
              <div className="space-y-1">
                {threats.map((t) => {
                  const defensive = t.position === 'GKP' || t.position === 'DEF'
                  return (
                    <div key={t.player_id} className="flex items-center gap-2.5 rounded-lg bg-[#ff6b55]/[0.07] px-2 py-1.5">
                      <PlayerPhoto code={t.photo_code} teamCode={t.team_code} isGkp={t.position === 'GKP'} className="h-10 w-8" />
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-display text-[1.05rem] font-black uppercase leading-none">{t.name}</div>
                        <div className="mt-0.5 text-[10.5px] font-bold uppercase tracking-[0.06em] text-paper/50">
                          {squad.has(t.player_id) ? 'on your bench' : `${Math.round(t.eo * 100)}% of the top 10k`} · {t.card.status === 'pre' ? `${t.card.home.short}–${t.card.away.short} to come` : `${t.minutes}' played`}
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="tabular font-display text-[1.5rem] font-black leading-none">{t.points}<span className="text-[11px] text-paper/45"> pts</span></div>
                        <div className="text-[10px] font-black uppercase" style={{ color: RED }}>{defensive ? `clean sheet ${signed(t.cs_swing)}` : `a goal ${signed(t.goal_swing)}`}</div>
                      </div>
                    </div>
                  )
                })}
              </div>
              {allies.length > 0 && (
                <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-white/[0.07] pt-2">
                  <span className="text-[10px] font-black uppercase tracking-[0.18em]" style={{ color: GREEN }}>yours, not theirs</span>
                  {allies.map((t) => (
                    <span key={t.player_id} className="rounded-md bg-[#3ddc84]/10 px-1.5 py-0.5 text-[12px] font-bold ring-1 ring-[#3ddc84]/40">
                      {t.name} <b className="tabular font-display" style={{ color: GREEN }}>{t.position === 'GKP' || t.position === 'DEF' ? `sheet ${signed(t.cs_swing)}` : `goal ${signed(t.goal_swing)}`}</b>
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}

          {toPlay.length > 0 && (
            <div className="tv-glass p-3">
              <Kicker color="#fbf6eaaa">still to play</Kicker>
              {toPlay.map((s) => (
                <div key={s.player_id} className="flex items-center justify-between gap-2 border-b border-white/[0.06] py-1 text-[14px] last:border-0">
                  <span className="truncate font-display font-black uppercase">{s.web_name}{s.is_captain ? ' ©' : ''}</span>
                  <span className="shrink-0 text-[11.5px] font-bold text-paper/50">{kickoffOf.get(s.player_id) ?? ''}</span>
                  <span className="tabular w-14 shrink-0 text-right font-display font-black" style={{ color: GOLD }}>{remaining.has(s.player_id) ? `${remaining.get(s.player_id)!.toFixed(1)} xP` : ''}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Crawl */}
      <div className="absolute inset-x-0 bottom-0 z-10 flex h-11 items-center overflow-hidden text-[#07090d] shadow-[0_-10px_30px_rgba(0,0,0,0.6)]" style={{ background: `linear-gradient(90deg, ${SPOT}, #ff6a2e)` }}>
        <span className="z-10 flex h-full items-center bg-[#07090d] px-5 font-display text-lg font-black uppercase tracking-[0.12em] [clip-path:polygon(0_0,100%_0,88%_100%,0_100%)] pr-8" style={{ color: SPOT }}>Today</span>
        <div className="ticker-track flex whitespace-nowrap">
          {[0, 1].map((k) => (
            <div key={k} className="flex shrink-0 gap-10 px-6 font-display text-xl font-black uppercase">
              {(ticker.length ? ticker : [live ? `${liveMatches.length} in play · no goals yet` : 'goals and your players’ points will run here']).map((t, i) => <span key={`${k}-${i}`}>{t}</span>)}
            </div>
          ))}
        </div>
      </div>

      {flash && !splash && (
        <div key={flash.id} className="tv-lower-third pointer-events-none fixed bottom-16 left-8 z-40 flex items-stretch overflow-hidden rounded-lg shadow-[0_20px_40px_rgba(0,0,0,0.7)]">
          <div className="flex items-center px-5 font-display text-[2.2rem] font-black uppercase leading-none text-[#07090d]"
            style={{ background: flash.tone === 'green' ? GREEN : flash.tone === 'gold' ? GOLD : RED }}>{flash.head}</div>
          <div className="bg-[#0b0f14] px-5 py-2">
            <div className="font-display text-[2.4rem] font-black uppercase leading-none text-paper">{flash.name}</div>
            <div className="text-[14px] font-bold uppercase tracking-[0.12em] text-paper/60">{flash.sub}</div>
          </div>
        </div>
      )}

      {splash && (
        <div key={splash.id} className="tv-splash pointer-events-none fixed inset-0 z-50 flex flex-col items-center justify-center bg-[#07090d]/88" style={{ animationDuration: splash.shot ? '10.5s' : '6.5s' }}>
          <div className="flex items-center gap-10">
            {splash.photo != null && <PlayerPhoto code={splash.photo} teamCode={splash.team ?? null} className="h-[22rem] w-[18rem]" />}
            <div>
              <div className={`font-display text-[13rem] font-black uppercase leading-[0.8] [text-shadow:10px_10px_0_#ff4614]`} style={{ color: splash.kind === 'RED CARD' ? '#ff3b30' : GOLD }}>{splash.kind}</div>
              <div className="mt-6 font-display text-[6rem] font-black uppercase leading-none text-paper">{splash.name}</div>
              {splash.points > 0 && <div className="mt-4 font-display text-5xl font-black" style={{ color: GREEN }}>+{splash.points}{splash.captain ? ' · armband' : ''}</div>}
            </div>
          </div>
          {splash.shot && (
            <div className="mt-8"><Suspense fallback={null}><GoalReplay x={splash.shot.x} y={splash.shot.y} gy={splash.shot.gy} gz={splash.shot.gz} label={splash.name} /></Suspense></div>
          )}
        </div>
      )}
    </div>
  )
}
