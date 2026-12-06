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

/** MATCHDAY TV - the gameweek as a broadcast for a second screen (rebuilt 2026-12-06, user: "showing me shit I don't need
 *  to know and not showing other important stuff").
 *  Header: points, where they are heading, live rank, the edge on the top 10k, the armband.
 *  Pitch: your eleven with live points; bonus and defensive-contribution bars only while a player is on, a badge for what
 *  he banked once he is done.
 *  On now: what each of your players in play is doing (minutes, shots and xG, chances and xA, BPS place, defcon, rating),
 *  the danger men (players the top 10k own and you do not, in matches still on) and who is still to play.
 *  Matches: the live tracker, then each match's score, xG, shots, big chances, possession and momentum.
 *  Crawl: today's goals in the matches in play and what happened to your players since the screen opened. */

interface Splash { id: number; kind: 'GOAL' | 'ASSIST' | 'RED CARD'; name: string; points: number; captain: boolean; photo?: number | null; team?: number | null
  shot?: { x: number; y: number; gy: number | null; gz: number | null } | null }
interface SwingSide { short: string; code: number | null; goals: number; next_goal: number }
interface StakePlayer { player_id: number; name: string; photo_code: number | null; team_code: number | null; position: string; stake: number; eo: number
  points: number; minutes: number; on_pitch: boolean; goal_swing: number; cs_swing: number }
interface SwingCard { fixture: number; status: string; minute: number | null; kickoff: string | null; home: SwingSide; away: SwingSide; cheer: string | null
  threats?: StakePlayer[]; allies?: StakePlayer[] }
interface Swing { status: string; edge?: number; matches?: SwingCard[] }
interface ConePlayer { player_id: number; points_now: number; remaining_mean: number; name: string; team_short: string }
interface Cone { status: string; now?: number; forecast?: { mean: number; p10: number; p90: number }; players?: ConePlayer[] }

interface RaceRow { player_id: number; name: string; position: string; bps: number; rank: number; bonus: number | null; confirmed: boolean
  mine: boolean; starting: boolean; minutes: number; to_bonus: number | null; to_next: number | null; lead: number | null
  goal_adds: number; assist_adds: number; dc: number | null; dc_threshold: number | null; dc_reached: boolean | null; finished: boolean }
interface RaceMatch { fixture: number; home: string; away: string; finished: boolean; bonus_line: number | null; top: RaceRow[]; yours_below: RaceRow[] }
interface Race { status: string; matches?: RaceMatch[]; players?: Record<string, RaceRow> }
interface Flash { id: number; tone: 'green' | 'gold' | 'red'; head: string; name: string; sub: string }

const GoalReplay = lazy(() => import('@/components/live/GoalReplay').then((m) => ({ default: m.GoalReplay })))
const GOLD = '#ffc400', SPOT = '#ff4614', GREEN = '#4fd88a', RED = '#ff6b57', INK = '#07090d', BLUE = '#5aa2ff'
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
  return <span className="tabular font-display text-[1.4rem] font-black text-paper/70">{pad2(now.getHours())}:{pad2(now.getMinutes())}</span>
}

function minuteOf(m: LiveMatch): number {
  const n = parseInt(String(m.live_minute ?? '').replace(/[^0-9]/g, ''), 10)
  return Number.isFinite(n) ? n : m.status === 'HALFTIME' ? 45 : 0
}

function Tile({ label, children, tone }: { label: string; children: React.ReactNode; tone?: string }) {
  return (
    <div className="flex min-w-0 flex-col justify-between border-2 px-4 py-2.5" style={{ borderColor: tone ? `${tone}88` : '#fbf6ea26', background: tone ? `${tone}12` : '#fbf6ea08' }}>
      <div className="text-[11px] font-bold uppercase tracking-[0.2em]" style={{ color: tone ? `${tone}dd` : '#fbf6ea80' }}>{label}</div>
      {children}
    </div>
  )
}

/** While he is on: the defensive-contribution bar and his place in the bonus race. */
function LiveBars({ race }: { race: RaceRow }) {
  const thr = race.dc_threshold
  const dc = race.dc ?? 0
  const hit = !!thr && dc >= thr
  const close = !!thr && !hit && thr - dc <= 2
  const bonus = race.bonus ?? 0
  return (
    <div className="bg-[#07090d] px-1.5 pb-1 pt-0.5 text-left">
      {thr ? (
        <div className="flex items-center gap-1.5">
          <span className="w-5 text-[10px] font-black" style={{ color: hit ? GREEN : close ? GOLD : '#fbf6ea99' }}>DC</span>
          <span className="relative h-2 flex-1 overflow-hidden rounded-full bg-paper/15">
            <span className={`absolute inset-y-0 left-0 rounded-full transition-[width] duration-700 ${close ? 'animate-pulse' : ''}`}
              style={{ width: `${Math.min(100, (dc / thr) * 100)}%`, background: hit ? GREEN : close ? GOLD : '#fbf6eacc' }} />
          </span>
          <span className="tabular w-8 text-right text-[11px] font-black" style={{ color: hit ? GREEN : close ? GOLD : '#fbf6eacc' }}>{hit ? '+2' : `${dc}/${thr}`}</span>
        </div>
      ) : null}
      <div className="mt-0.5 flex items-center gap-1.5">
        <span className="flex gap-0.5">
          {[1, 2, 3].map((k) => <span key={k} className="h-2.5 w-2 [clip-path:polygon(40%_0,100%_0,60%_100%,0_100%)]" style={{ background: k <= bonus ? GOLD : '#fbf6ea26' }} />)}
        </span>
        <span className="flex-1 truncate text-[10.5px] font-black uppercase" style={{ color: bonus ? GOLD : '#fbf6ea99' }}>
          {bonus ? `+${bonus} bonus` : race.to_bonus != null ? `${race.to_bonus} off bonus` : 'no bonus'}
        </span>
      </div>
    </div>
  )
}

/** One of your players on the pitch: photo, name, live points; live bars while he plays, what he banked once done. */
function PitchPlayer({ s, pts, state, events, race, kickoff }: { s: LiveSquadPlayer; pts: number; state: string; events: { goal: number; assist: number; red: number }
  race?: RaceRow; kickoff?: string | null }) {
  const live = state === 'live'
  const done = state === 'played'
  const waiting = !live && !done
  const banked = done && race ? [race.bonus ? `+${race.bonus}B${race.confirmed ? '' : '?'}` : null, race.dc_reached ? 'DC+2' : null].filter(Boolean) : []
  return (
    <div className={`relative flex w-[6.9rem] flex-col items-center ${waiting ? 'opacity-55' : ''}`}>
      <div className={`relative ${live ? 'tv-live-ring' : ''}`}>
        <PlayerPhoto code={s.photo_code ?? null} teamCode={s.team_code ?? null} isGkp={s.position === 'GKP'} className="h-[4.4rem] w-[3.8rem]" />
        {s.is_captain && <span className="absolute -left-2 top-0 grid size-6 place-items-center rounded-full font-display text-[13px] font-black" style={{ background: GOLD, color: INK }}>C</span>}
        {s.is_vice && <span className="absolute -left-2 top-0 grid size-6 place-items-center rounded-full border-2 border-paper/70 bg-[#07090d] font-display text-[12px] font-black">V</span>}
        <div className="absolute -right-3 top-0 flex flex-col gap-0.5">
          {Array.from({ length: events.goal }).map((_, i) => <span key={`g${i}`} className="grid size-5 place-items-center rounded-full bg-paper text-[11px]">⚽</span>)}
          {Array.from({ length: events.assist }).map((_, i) => <span key={`a${i}`} className="grid size-5 place-items-center rounded-full font-display text-[11px] font-black" style={{ background: GREEN, color: INK }}>A</span>)}
          {events.red > 0 && <span className="h-5 w-3.5 rounded-[2px]" style={{ background: '#ff3b30' }} />}
        </div>
      </div>
      <div className="mt-1 w-full border-2 border-[#07090d] text-center shadow-[3px_3px_0_rgba(0,0,0,0.6)]">
        <div className="truncate bg-[#07090d] px-1 font-display text-[14px] font-black uppercase leading-[1.35] text-paper">{s.web_name}</div>
        <div className={`tabular font-display text-[1.65rem] font-black leading-[1.05] ${live ? 'animate-pulse' : ''}`} style={{ background: done || live ? GOLD : '#2a2f38', color: done || live ? INK : '#fbf6ea99' }}>
          {waiting ? <span className="text-[13px] uppercase">{kickoff ?? 'to play'}</span> : <Odometer value={pts} className="justify-center" />}
        </div>
        {live && race && <LiveBars race={race} />}
        {banked.length > 0 && (
          <div className="flex justify-center gap-1 bg-[#07090d] py-0.5">
            {banked.map((b) => <span key={b!} className="px-1 text-[10.5px] font-black" style={{ background: b!.startsWith('DC') ? GREEN : GOLD, color: INK }}>{b}</span>)}
          </div>
        )}
      </div>
    </div>
  )
}

function Stat({ k, v, tone }: { k: string; v: string; tone?: string }) {
  return (
    <div className="border border-paper/15 px-1.5 py-0.5 text-center">
      <div className="tabular font-display text-[1.15rem] font-black leading-tight" style={{ color: tone }}>{v}</div>
      <div className="text-[9.5px] font-bold uppercase tracking-[0.1em] text-paper/50">{k}</div>
    </div>
  )
}

/** A player of yours in a match that is on: the numbers a manager watches. */
function OnNowCard({ s, p, pts, race, match }: { s?: LiveSquadPlayer; p: LiveMatchPlayer; pts: number; race?: RaceRow; match: LiveMatch }) {
  const on = p.substituted_off_minute == null && (p.started || p.substituted_on_minute != null)
  const mins = p.minutes ?? (on ? minuteOf(match) - (p.substituted_on_minute ?? 0) : 0)
  const thr = race?.dc_threshold
  const dcLeft = thr && !race?.dc_reached ? thr - (race?.dc ?? 0) : null
  const bonusText = race ? (race.bonus ? `+${race.bonus}${race.rank > 0 ? ` · ${ordinal(race.rank)}` : ''}` : race.to_bonus != null ? `${race.to_bonus} off` : '—') : '—'
  return (
    <div className="border-2 p-2" style={{ borderColor: on ? `${SPOT}99` : '#fbf6ea26', background: on ? `${SPOT}0d` : undefined }}>
      <div className="flex items-center gap-2">
        <PlayerPhoto code={s?.photo_code ?? null} teamCode={s?.team_code ?? null} isGkp={s?.position === 'GKP'} className="h-12 w-10" />
        <div className="min-w-0 flex-1">
          <div className="truncate font-display text-[1.2rem] font-black uppercase leading-none">{p.web_name}{s?.is_captain ? <span style={{ color: GOLD }}> (C)</span> : null}</div>
          <div className="text-[11px] font-bold uppercase tracking-[0.1em] text-paper/55">
            {match.home_short} {match.home_score ?? 0}–{match.away_score ?? 0} {match.away_short} · {on ? `${Math.max(0, mins)} mins on` : p.substituted_off_minute != null ? `off ${p.substituted_off_minute}'` : 'on the bench'}
          </div>
        </div>
        <span className="tabular font-display text-[2.3rem] font-black leading-none" style={{ color: GOLD }}>{pts}</span>
      </div>
      <div className="mt-1.5 grid grid-cols-5 gap-1">
        <Stat k="shots · xG" v={`${p.shots ?? 0}·${(p.xg ?? 0).toFixed(2)}`} tone={(p.xg ?? 0) >= 0.3 ? GREEN : undefined} />
        <Stat k="chances · xA" v={`${p.key_passes ?? 0}·${(p.xa ?? 0).toFixed(2)}`} tone={(p.xa ?? 0) >= 0.2 ? GREEN : undefined} />
        <Stat k="bonus" v={bonusText} tone={race?.bonus ? GOLD : undefined} />
        <Stat k="defcon" v={thr ? (race?.dc_reached ? '+2' : `${race?.dc ?? 0}/${thr}`) : '—'} tone={race?.dc_reached ? GREEN : dcLeft != null && dcLeft <= 2 ? GOLD : undefined} />
        <Stat k="rating" v={p.rating != null ? p.rating.toFixed(1) : '—'} tone={(p.rating ?? 0) >= 7.5 ? GREEN : (p.rating ?? 10) < 6.3 ? RED : undefined} />
      </div>
    </div>
  )
}

/** Two sides of one figure, home left. */
function Versus({ label, h, a, fmt = (v: number) => String(v) }: { label: string; h: number | null | undefined; a: number | null | undefined; fmt?: (v: number) => string }) {
  if (h == null && a == null) return null
  const hv = h ?? 0, av = a ?? 0, t = hv + av || 1
  return (
    <div className="grid grid-cols-[2.6rem_1fr_2.6rem] items-center gap-2 text-[13px]">
      <span className="tabular text-right font-display font-black">{fmt(hv)}</span>
      <div>
        <div className="text-center text-[9.5px] font-bold uppercase tracking-[0.14em] text-paper/45">{label}</div>
        <div className="flex h-1.5 overflow-hidden rounded-full bg-paper/10">
          <span style={{ width: `${(hv / t) * 100}%`, background: '#fbf6eacc' }} />
          <span style={{ width: `${(av / t) * 100}%`, background: BLUE }} />
        </div>
      </div>
      <span className="tabular font-display font-black">{fmt(av)}</span>
    </div>
  )
}

function Momentum({ points }: { points: { minute: number; value: number }[] }) {
  if (points.length < 3) return null
  const w = 300, h = 34
  const max = Math.max(...points.map((p) => Math.abs(p.value)), 1)
  const x = (m: number) => (Math.min(95, m) / 95) * w
  const bars = points.map((p) => {
    const v = (p.value / max) * (h / 2)
    return <rect key={p.minute} x={x(p.minute)} width={w / 95 + 0.4} y={v > 0 ? h / 2 - v : h / 2} height={Math.abs(v)} fill={v > 0 ? '#fbf6eacc' : BLUE} />
  })
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="mt-1 h-8 w-full" preserveAspectRatio="none" aria-label="momentum, home up, away down">
      <line x1={x(45)} x2={x(45)} y1={0} y2={h} stroke="#fbf6ea33" />
      {bars}
    </svg>
  )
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
  const pitchMatch = matches.find((m) => m.match_id === pitchId) ?? matches.find(inPlay)
  const live = matches.some(inPlay)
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
  const sortedMatches = [...matches].sort((a, b) => Number(b.is_squad_match) - Number(a.is_squad_match))

  // When each waiting player kicks off.
  const kickoffOf = new Map<number, string>()
  for (const u of snap?.upcoming ?? []) {
    const d = new Date(u.kickoff_time)
    const label = `${d.toLocaleDateString(undefined, { weekday: 'short' })} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`
    for (const p of u.players) if (!kickoffOf.has(p.player_id)) kickoffOf.set(p.player_id, label)
  }
  const remaining = new Map((cone?.players ?? []).map((p) => [p.player_id, p.remaining_mean]))
  const toPlay = starters.filter((s) => { const st = byPlayer.get(s.player_id)?.play_state; return st !== 'played' && st !== 'live' })

  // Your men in the matches on now.
  const onNow = matches.filter(inPlay).flatMap((m) => (m.my_players ?? []).filter((p) => squad.get(p.player_id)?.slot === 'starting'
    || byPlayer.get(p.player_id)?.multiplier).map((p) => ({ p, m })))

  // Danger men and allies in the matches still on or to come today.
  const openCards = (swing?.matches ?? []).filter((c) => c.status !== 'done')
  const threats = openCards.flatMap((c) => (c.threats ?? []).map((t) => ({ ...t, card: c })))
    .sort((a, b) => a.stake - b.stake).slice(0, 5)
  const allies = openCards.flatMap((c) => (c.allies ?? []).map((t) => ({ ...t, card: c })))
    .sort((a, b) => b.stake - a.stake).slice(0, 3)

  // Today's goals in the matches on, newest first.
  const goals = matches.flatMap((m) => (m.shots ?? []).filter((s) => s.outcome?.toLowerCase() === 'goal').map((s) => ({
    minute: s.minute ?? 0, text: `${s.minute}’ GOAL ${s.player_name ?? ''} · ${m.home_short} ${m.home_score ?? 0}-${m.away_score ?? 0} ${m.away_short}`,
  }))).sort((a, b) => b.minute - a.minute).map((g) => g.text)
  const ticker = [...log, ...goals]

  const forecast = cone?.forecast
  return (
    <div className="tv fixed inset-0 overflow-hidden bg-[#07090d] text-paper">
      <div className="tv-floodlight pointer-events-none absolute inset-0" />

      {/* Top bar */}
      <div className="relative z-10 flex items-center justify-between border-b-2 border-paper/10 px-6 py-2">
        <div className="flex items-center gap-4">
          <span className={`size-3 rounded-full ${live ? 'animate-pulse' : ''}`} style={{ background: live ? SPOT : '#fbf6ea4d' }} />
          <span className="font-display text-[1.6rem] font-black uppercase tracking-[0.04em]">Matchday <span style={{ color: GOLD }}>GW{snap?.gw?.event ?? snap?.event ?? ''}</span></span>
          <span className="font-display text-[13px] font-black uppercase tracking-[0.2em] text-paper/50">{live || anyInPlay(pbpMatches) ? `${matches.filter(inPlay).length} in play` : 'nothing in play'}</span>
        </div>
        <div className="flex items-center gap-4">
          <button type="button" onClick={toggleFull} className="border-2 border-paper/30 px-3 py-0.5 font-display text-[12px] font-black uppercase text-paper/70">{full ? 'Exit full screen' : 'Full screen'}</button>
          <Link to="/live" className="font-display text-[12px] font-black uppercase text-paper/50 hover:text-paper">Exit TV</Link>
          <Clock />
        </div>
      </div>

      {/* Header band: the numbers that matter */}
      <div className="relative z-10 grid grid-cols-[1.1fr_1fr_1.1fr_1fr_1.5fr] gap-3 px-6 pt-3">
        <Tile label="your points">
          <div className="flex items-end gap-3">
            <Odometer value={points?.points ?? 0} className="font-display text-[4.2rem] font-black leading-[0.9]" />
            <div className="pb-1 text-[11px] font-bold uppercase leading-tight tracking-[0.1em] text-paper/55">
              <div>{points?.played ?? 0} done</div><div style={{ color: SPOT }}>{points?.live ?? 0} on</div><div>{points?.yet_to_play ?? 0} to play</div>
            </div>
          </div>
        </Tile>
        <Tile label="heading for">
          <div className="tabular font-display text-[3rem] font-black leading-none">{forecast ? Math.round(forecast.mean) : '—'}</div>
          <div className="text-[11px] font-bold uppercase tracking-[0.1em] text-paper/55">{forecast ? `${Math.round(forecast.p10)} to ${Math.round(forecast.p90)}, 8 in 10` : 'forecast loading'}</div>
        </Tile>
        <Tile label="live rank">
          <div className="tabular font-display text-[2.4rem] font-black leading-none">{rank?.estimated_rank ? rank.estimated_rank.toLocaleString() : '—'}</div>
          {rank?.rank_gain != null && (
            <div className="font-display text-lg font-black leading-none" style={{ color: rank.rank_gain >= 0 ? GREEN : RED }}>{rank.rank_gain >= 0 ? '▲' : '▼'} {Math.abs(rank.rank_gain).toLocaleString()}</div>
          )}
        </Tile>
        <Tile label="vs top 10k" tone={edge == null ? undefined : edge >= 0 ? GREEN : RED}>
          <div className="tabular font-display text-[3rem] font-black leading-none" style={{ color: edge == null ? undefined : edge >= 0 ? GREEN : RED }}>{edge == null ? '—' : signed(edge)}</div>
          <div className="text-[11px] font-bold uppercase tracking-[0.1em] text-paper/55">points against their average</div>
        </Tile>
        {(() => {
          const cap = snap?.squad?.find((s) => s.is_captain)
          return (
            <Tile label={`armband · ${(points?.captain_play_state ?? '').replace(/_/g, ' ')}`} tone={GOLD}>
              <div className="flex items-center gap-3">
                {cap && <PlayerPhoto code={cap.photo_code ?? null} teamCode={cap.team_code ?? null} className="h-14 w-12" />}
                <span className="min-w-0 flex-1 truncate font-display text-[1.7rem] font-black uppercase leading-none">{points?.captain_name ?? '—'}</span>
                <span className="tabular font-display text-[3rem] font-black leading-none" style={{ color: GOLD }}>{points?.captain_points ?? 0}</span>
              </div>
            </Tile>
          )
        })()}
      </div>

      <div className="relative z-10 grid h-[calc(100vh-15.2rem)] grid-cols-[minmax(0,1fr)_25rem_27rem] gap-4 px-6 py-3">
        {/* Your eleven */}
        <div className="relative flex min-h-0 flex-col overflow-hidden rounded-[4px] border-2 border-paper/15">
          <div className="absolute inset-0" style={{ background: 'repeating-linear-gradient(180deg, #0f5a33 0 9%, #0d5130 9% 18%)' }} />
          <div className="pointer-events-none absolute inset-3 rounded-[2px] border-2 border-paper/25" />
          <div className="pointer-events-none absolute left-1/2 top-3 h-[12%] w-[38%] -translate-x-1/2 border-2 border-t-0 border-paper/25" />
          <div className="relative flex flex-1 flex-col justify-around py-2">
            {ROWS.map((pos) => {
              const row = starters.filter((s) => s.position === pos)
              if (!row.length) return null
              return (
                <div key={pos} className="flex justify-center gap-4">
                  {row.map((s) => (
                    <PitchPlayer key={s.player_id} s={s} pts={ptsOf(s.player_id)} state={byPlayer.get(s.player_id)?.play_state ?? ''} events={evOf(s.player_id)}
                      race={raceOf(s.player_id)} kickoff={kickoffOf.get(s.player_id)} />
                  ))}
                </div>
              )
            })}
          </div>
          <div className="relative flex items-center justify-center gap-4 border-t-2 border-paper/15 bg-[#07090d]/75 px-3 py-1.5">
            <span className="font-display text-[12px] font-black uppercase tracking-[0.2em] text-paper/50">bench</span>
            {bench.map((s) => {
              const sub = (snap?.autosubs ?? []).find((a) => a.into === s.player_id)
              return (
                <span key={s.player_id} className={`flex items-center gap-1.5 border px-2 py-0.5 font-display text-[14px] font-black uppercase ${sub ? 'border-[#4fd88a] text-paper' : 'border-paper/20 text-paper/55'}`}>
                  {s.web_name}<span className="tabular" style={{ color: sub ? GREEN : undefined }}>{byPlayer.get(s.player_id)?.points ?? 0}</span>
                  {sub && <span className="text-[10px]" style={{ color: GREEN }}>{sub.status === 'made' ? `ON FOR ${sub.out_name ?? ''}` : `READY FOR ${sub.out_name ?? ''}`}</span>}
                </span>
              )
            })}
          </div>
        </div>

        {/* On now */}
        <div className="flex min-h-0 flex-col gap-3 overflow-y-auto pr-1">
          <section>
            <div className="mb-1.5 font-display text-[13px] font-black uppercase tracking-[0.2em]" style={{ color: SPOT }}>your men on now</div>
            {onNow.length ? (
              <div className="space-y-2">
                {onNow.map(({ p, m }) => <OnNowCard key={p.player_id} s={squad.get(p.player_id)} p={p} pts={ptsOf(p.player_id)} race={raceOf(p.player_id)} match={m} />)}
              </div>
            ) : (
              <div className="border-2 border-paper/15 p-3 text-[14px] font-bold text-paper/55">
                None of your eleven are playing right now{toPlay.length ? `. Next: ${toPlay[0].web_name}${kickoffOf.get(toPlay[0].player_id) ? `, ${kickoffOf.get(toPlay[0].player_id)}` : ''}.` : '.'}
              </div>
            )}
          </section>

          {threats.length > 0 && (
            <section>
              <div className="mb-1 font-display text-[13px] font-black uppercase tracking-[0.2em]" style={{ color: RED }}>danger men · top 10k own, you don’t</div>
              <div className="border-2 border-[#ff6b57]/40">
                {threats.map((t) => {
                  const defensive = t.position === 'GKP' || t.position === 'DEF'
                  return (
                    <div key={t.player_id} className="flex items-center gap-2 border-b border-paper/10 px-2 py-1.5 last:border-0">
                      <PlayerPhoto code={t.photo_code} teamCode={t.team_code} isGkp={t.position === 'GKP'} className="h-10 w-8" />
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-display text-[1.05rem] font-black uppercase leading-none">{t.name}</div>
                        <div className="text-[10.5px] font-bold uppercase tracking-[0.08em] text-paper/55">
                          {Math.round(t.eo * 100)}% of the top 10k · {t.card.status === 'pre' ? 'not started' : `${t.minutes} mins`}
                        </div>
                      </div>
                      <div className="text-right">
                        <div className="tabular font-display text-[1.4rem] font-black leading-none">{t.points}</div>
                        <div className="text-[10px] font-black uppercase" style={{ color: RED }}>{defensive ? `sheet ${signed(t.cs_swing)}` : `goal ${signed(t.goal_swing)}`}</div>
                      </div>
                    </div>
                  )
                })}
              </div>
            </section>
          )}

          {allies.length > 0 && (
            <section>
              <div className="mb-1 font-display text-[13px] font-black uppercase tracking-[0.2em]" style={{ color: GREEN }}>your edge · you own, they don’t</div>
              <div className="flex flex-wrap gap-1.5">
                {allies.map((t) => (
                  <span key={t.player_id} className="border border-[#4fd88a]/50 px-2 py-0.5 text-[13px] font-bold">
                    {t.name} <span className="tabular font-display" style={{ color: GREEN }}>{t.position === 'GKP' || t.position === 'DEF' ? `sheet ${signed(t.cs_swing)}` : `goal ${signed(t.goal_swing)}`}</span>
                  </span>
                ))}
              </div>
            </section>
          )}

          {toPlay.length > 0 && (
            <section>
              <div className="mb-1 font-display text-[13px] font-black uppercase tracking-[0.2em] text-paper/60">still to play</div>
              <div className="border-2 border-paper/15">
                {toPlay.map((s) => (
                  <div key={s.player_id} className="flex items-center justify-between gap-2 border-b border-paper/10 px-2 py-1 text-[14px] last:border-0">
                    <span className="truncate font-display font-black uppercase">{s.web_name}{s.is_captain ? ' (C)' : ''}</span>
                    <span className="shrink-0 text-[12px] font-bold text-paper/55">{kickoffOf.get(s.player_id) ?? ''}</span>
                    <span className="tabular w-14 shrink-0 text-right font-display font-black" style={{ color: GOLD }}>{remaining.has(s.player_id) ? `${remaining.get(s.player_id)!.toFixed(1)} xP` : ''}</span>
                  </div>
                ))}
              </div>
            </section>
          )}
        </div>

        {/* The matches */}
        <div className="min-h-0 overflow-y-auto pr-1">
          {matches.length === 0 && anyInPlay(pbpMatches) ? <TvCups matches={pbpMatches} /> : matches.length > 0 ? (
            <div className="space-y-2.5">
              {pitchMatch?.fotmob_match_id && inPlay(pitchMatch) && <PitchFor fotmobId={pitchMatch.fotmob_match_id} className="!mb-0" />}
              {sortedMatches.map((m) => {
                const playing = inPlay(m)
                const c = cardFor(m)
                const min = minuteOf(m)
                const h = m.team_stats?.home, a = m.team_stats?.away
                return (
                  <button type="button" key={m.match_id} onClick={() => setPitchId(m.match_id)}
                    className={`block w-full border-2 p-2.5 text-left ${m.is_squad_match ? 'border-[#ff4614]/70 bg-[#ff4614]/[0.06]' : 'border-paper/15'} ${pitchMatch?.match_id === m.match_id ? 'outline outline-2 outline-[#ffc400]' : ''}`}>
                    <div className="grid grid-cols-[1fr_auto_1fr] items-center gap-2">
                      <span className="flex items-center gap-2 font-display text-[1.4rem] font-black uppercase">
                        {crestUrl(m.home_code) && <img src={crestUrl(m.home_code)!} alt="" className="size-7" />}{m.home_short}
                      </span>
                      <span className="tabular font-display text-[2.3rem] font-black leading-none">{m.home_score ?? 0}<span className="mx-1 text-paper/30">–</span>{m.away_score ?? 0}</span>
                      <span className="flex items-center justify-end gap-2 font-display text-[1.4rem] font-black uppercase">
                        {m.away_short}{crestUrl(m.away_code) && <img src={crestUrl(m.away_code)!} alt="" className="size-7" />}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center gap-2">
                      <span className="w-12 font-display text-[13px] font-black uppercase" style={{ color: playing ? SPOT : '#fbf6ea80' }}>
                        {playing ? (m.status === 'HALFTIME' ? 'HT' : m.live_minute ?? 'live') : m.status === 'FULL_TIME' ? 'FT' : 'to come'}
                      </span>
                      <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-paper/10">
                        <span className="block h-full" style={{ width: `${m.status === 'FULL_TIME' ? 100 : Math.min(100, (min / 90) * 100)}%`, background: playing ? SPOT : '#fbf6ea55' }} />
                      </span>
                    </div>
                    {(h || a) && (
                      <div className="mt-1.5 space-y-0.5">
                        <Versus label="xG" h={h?.xg} a={a?.xg} fmt={(v) => v.toFixed(2)} />
                        <Versus label="shots" h={h?.shots} a={a?.shots} />
                        <Versus label="on target" h={h?.shots_on_target} a={a?.shots_on_target} />
                        <Versus label="big chances" h={h?.big_chances} a={a?.big_chances} />
                        <Versus label="possession" h={h?.possession_pct} a={a?.possession_pct} fmt={(v) => `${Math.round(v)}%`} />
                      </div>
                    )}
                    <Momentum points={m.momentum ?? []} />
                    {c && playing && (
                      <div className="mt-1 flex items-center justify-between text-[12px] font-bold uppercase tracking-[0.06em] text-paper/60">
                        <span>next goal</span>
                        <span>{c.home.short} <span className="tabular font-display font-black" style={{ color: c.home.next_goal >= 0 ? GREEN : RED }}>{signed(c.home.next_goal)}</span></span>
                        <span>{c.away.short} <span className="tabular font-display font-black" style={{ color: c.away.next_goal >= 0 ? GREEN : RED }}>{signed(c.away.next_goal)}</span></span>
                      </div>
                    )}
                    {(m.my_players ?? []).length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {m.my_players.map((p) => (
                          <span key={p.player_id} className="border border-paper/25 px-1.5 py-0.5 text-[12px] font-bold">
                            {p.web_name} <span className="tabular font-display" style={{ color: GOLD }}>{ptsOf(p.player_id)}</span>
                          </span>
                        ))}
                      </div>
                    )}
                  </button>
                )
              })}
            </div>
          ) : (snap?.upcoming ?? []).length > 0 ? (
            <div className="space-y-4">
              <NextKickoff compact />
              <DepartureBoard matches={snap!.upcoming!} compact />
            </div>
          ) : (
            <div className="flex h-full items-center justify-center font-display text-3xl font-black uppercase text-paper/30">no matches on</div>
          )}
        </div>
      </div>

      {/* Crawl */}
      <div className="absolute inset-x-0 bottom-0 z-10 flex h-11 items-center overflow-hidden border-t-2 border-paper/10 text-[#07090d]" style={{ background: SPOT }}>
        <span className="z-10 flex h-full items-center bg-[#07090d] px-5 font-display text-lg font-black uppercase tracking-[0.1em]" style={{ color: SPOT }}>Today</span>
        <div className="ticker-track flex whitespace-nowrap">
          {[0, 1].map((k) => (
            <div key={k} className="flex shrink-0 gap-10 px-6 font-display text-xl font-black uppercase">
              {(ticker.length ? ticker : [live ? 'no goals yet in the matches on' : 'goals in the matches on and your players’ points appear here']).map((t, i) => <span key={`${k}-${i}`}>{t}</span>)}
            </div>
          ))}
        </div>
      </div>

      {flash && !splash && (
        <div key={flash.id} className="tv-lower-third pointer-events-none fixed bottom-16 left-8 z-40 flex items-stretch shadow-[6px_6px_0_rgba(0,0,0,0.6)]">
          <div className="flex items-center px-5 font-display text-[2.2rem] font-black uppercase leading-none text-[#07090d]"
            style={{ background: flash.tone === 'green' ? GREEN : flash.tone === 'gold' ? GOLD : RED }}>{flash.head}</div>
          <div className="bg-[#07090d] px-5 py-2">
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
