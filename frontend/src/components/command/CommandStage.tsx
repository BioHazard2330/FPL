import { getJson } from '@/lib/api'
import { useFetch } from '@/lib/useFetch'
import { lazy, Suspense, useState } from 'react'
import { Link } from 'react-router-dom'
import { crestUrl, shirtUrl } from '@/lib/api'
import { HeroPhoto } from '@/components/ui/HeroPhoto'
import { clubColors } from '@/lib/clubs'
import { fdrFill } from '@/lib/fdr'
import type { ActionSquadBlock, ActionSquadPlayer, FixtureContext, WeekPlanPayload } from '@/lib/types'

/** THE STAGE: the week's team stood on a pitch drawn in perspective, the way a broadcast shows a line-up before kick-off,
 * with the armband pick in a spotlight beside it and the eleven's fixtures crawling along the top.
 *
 * The pitch is a real projection, not a CSS tilt: every line, box, circle and mowing band is a point on a 68 x 105 m
 * pitch run through a pinhole camera behind our goal (`project`), so the far end narrows and the stripes compress the
 * way they do on television. Players stand upright at their projected spot and shrink with distance. Every number on
 * it is the stored week plan's: expected points, the armband, the moves, the next opponent. */

const Stadium3D = lazy(() => import('./Stadium3D').then((m) => ({ default: m.Stadium3D })))

const VW = 960
const VH = 540
const FOCAL = 1619
const CAM_H = 75.5
const Z_NEAR = 128
const LENGTH = 105
const HALF_W = 34
const HORIZON = -454

function project(x: number, y: number): [number, number, number] {
  const z = Z_NEAR + (LENGTH - y)
  const s = FOCAL / z
  return [VW / 2 + x * s, HORIZON + CAM_H * s, Z_NEAR / z]
}

function path(points: [number, number][], close = false): string {
  return points.map(([x, y], i) => {
    const [px, py] = project(x, y)
    return `${i === 0 ? 'M' : 'L'}${px.toFixed(1)},${py.toFixed(1)}`
  }).join(' ') + (close ? ' Z' : '')
}

function rect(x0: number, y0: number, x1: number, y1: number): string {
  return path([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], true)
}

function circle(cx: number, cy: number, r: number, from = 0, to = Math.PI * 2): string {
  const pts: [number, number][] = []
  for (let i = 0; i <= 48; i++) {
    const a = from + ((to - from) * i) / 48
    pts.push([cx + r * Math.cos(a), cy + r * Math.sin(a)])
  }
  return path(pts)
}

function Pitch() {
  const bands = Array.from({ length: 10 }, (_, i) => i)
  const line = 'color-mix(in srgb, #17130e 45%, transparent)'
  return (
    <svg viewBox={`0 0 ${VW} ${VH}`} className="absolute inset-0 h-full w-full" preserveAspectRatio="xMidYMid meet" aria-hidden>
      <defs>
        <linearGradient id="stage-fade" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#f6f0e2" stopOpacity="0.9" />
          <stop offset="0.3" stopColor="#f6f0e2" stopOpacity="0" />
        </linearGradient>
      </defs>
      {bands.map((i) => (
        <path
          key={i}
          d={rect(-HALF_W - 3, i * 10.5, HALF_W + 3, (i + 1) * 10.5)}
          fill={i % 2 === 0 ? '#b9d6a8' : '#a9cc96'}
        />
      ))}
      <g fill="none" stroke={line} strokeWidth="1.6">
        <path d={rect(-HALF_W, 0, HALF_W, LENGTH)} />
        <path d={path([[-HALF_W, 52.5], [HALF_W, 52.5]])} />
        <path d={circle(0, 52.5, 9.15)} />
        <path d={rect(-20.16, 0, 20.16, 16.5)} />
        <path d={rect(-9.16, 0, 9.16, 5.5)} />
        <path d={rect(-20.16, LENGTH - 16.5, 20.16, LENGTH)} />
        <path d={rect(-9.16, LENGTH - 5.5, 9.16, LENGTH)} />
        <path d={circle(0, LENGTH - 11, 9.15, Math.PI + 0.93, Math.PI * 2 - 0.93)} />
        <path d={circle(0, 11, 9.15, 0.93, Math.PI - 0.93)} />
        <path d={rect(-3.66, LENGTH, 3.66, LENGTH + 1.6)} />
      </g>
      <rect x="0" y="0" width={VW} height={VH} fill="url(#stage-fade)" />
    </svg>
  )
}

const DEPTH: Record<string, number> = { GKP: 98, DEF: 78, MID: 55, FWD: 30 }

function spots(players: ActionSquadPlayer[]): { p: ActionSquadPlayer; left: number; top: number; scale: number }[] {
  const out: { p: ActionSquadPlayer; left: number; top: number; scale: number }[] = []
  for (const pos of ['FWD', 'MID', 'DEF', 'GKP']) {
    const row = players.filter((p) => p.position === pos)
    row.forEach((p, i) => {
      const spread = row.length === 1 ? 0 : (i / (row.length - 1) - 0.5) * (pos === 'MID' ? 60 : pos === 'DEF' ? (row.length >= 5 ? 58 : 48) : 26)
      const depth = DEPTH[pos] + (row.length >= 4 ? (i % 2 === 1 ? 7 : -4) : 0)
      const [x, y, s] = project(spread, depth)
      out.push({ p, left: (x / VW) * 100, top: (y / VH) * 100, scale: 0.72 + 0.28 * s })
    })
  }
  return out
}

function Player({ p, block, fixtures, scale, moveIn }: { p: ActionSquadPlayer; block: ActionSquadBlock; fixtures?: FixtureContext; scale: number; moveIn?: string }) {
  const next = p.team_code !== null ? fixtures?.[String(p.team_code)]?.[0] : undefined
  const shirt = shirtUrl(p.team_code, p.position === 'GKP', 220)
  const captain = p.player_id === block.captain_id
  const vice = p.player_id === block.vice_id
  return (
    <div className="flex w-44 flex-col items-center" style={{ transform: `translate(-50%, -82%) scale(${scale})`, transformOrigin: '50% 82%' }}>
      <div className="relative">
        {shirt && <img src={shirt} alt="" className="h-[3.6rem] w-[3.6rem] object-contain drop-shadow-[3px_4px_0_rgba(23,19,14,0.35)]" />}
        {captain && <span className="absolute -right-2 top-1 flex size-6 items-center justify-center rounded-full bg-broadcast-gold font-display text-[13px] font-bold text-broadcast-gold-ink ring-2 ring-ink">C</span>}
        {vice && <span className="absolute -right-2 top-1 flex size-6 items-center justify-center rounded-full bg-raised font-display text-[13px] font-bold text-text ring-2 ring-ink">V</span>}
        {p.is_new && <span className="absolute -left-3 top-1 bg-pitch-green px-1.5 font-display text-[12px] font-bold uppercase text-pitch-green-ink">in</span>}
      </div>
      <Link to={`/player/${p.player_id}`} className="-mt-1 flex items-stretch whitespace-nowrap border-2 border-ink shadow-[3px_3px_0_var(--ink)] hover:-translate-y-px">
        <span className="max-w-[5.6rem] truncate bg-ink px-2 py-0.5 text-[13px] font-semibold text-paper">{p.name}</span>
        <span className="bg-pitch-green px-1.5 py-0.5 font-display text-[14px] font-bold tabular text-pitch-green-ink">{p.median.toFixed(1)}</span>
        {next && (
          <span className={`flex items-center px-1.5 text-[10.5px] font-bold ${fdrFill(next.difficulty)}`}>
            {next.opponent_short} {next.is_home ? 'H' : 'A'}
          </span>
        )}
      </Link>
      {moveIn && <span className="mt-1 bg-alert-red px-1.5 text-[11px] font-bold uppercase tracking-wide text-alert-red-ink">off · {moveIn} on</span>}
    </div>
  )
}

function Spotlight({ plan }: { plan: WeekPlanPayload }) {
  // The pundit's armband leads when his call for this gameweek names a different captain; the model's pick is the line
  // beneath (2026-11-24: header and spotlight disagreed).
  const pundit = useFetch(() => getJson<{ status: string; event: number; captain?: { player_id: number; name: string; photo_code?: number | null; team_code: number | null; position?: string } }>('/api/punditcall'), [], 300000)
  const pc = pundit.status === 'ready' && pundit.data.status === 'ok' && pundit.data.event === plan.event ? pundit.data.captain : undefined
  const model = plan.captain?.best
  const useP = pc && model && pc.player_id !== model.player_id
  const cap = useP ? { ...model, player_id: pc.player_id, name: pc.name, photo_code: pc.photo_code ?? null, team_code: pc.team_code, position: pc.position ?? model.position,
    median: plan.captain?.second?.player_id === pc.player_id ? plan.captain.second.median : NaN } : model
  if (!cap) return null
  const c = clubColors(cap.team_code)
  const next = cap.team_code !== null ? plan.fixtures?.[String(cap.team_code)]?.[0] : undefined
  const crest = crestUrl(cap.team_code)
  const second = plan.captain?.second
  return (
    <div
      className="relative flex h-full min-h-[470px] flex-col justify-end overflow-hidden border-l-2 border-ink"
      style={{ background: `linear-gradient(165deg, ${c.primary} 0%, color-mix(in srgb, ${c.primary} 70%, #17130e) 100%)` }}
    >
      {crest && <img src={crest} alt="" className="absolute -right-10 top-6 size-64 opacity-[0.18] mix-blend-multiply" />}
      <div className="absolute inset-0 opacity-30 [background-image:radial-gradient(rgba(23,19,14,0.55)_1px,transparent_1.4px)] [background-size:6px_6px]" />
      <div className="absolute inset-y-0 left-0 w-[10px]" style={{ background: c.accent }} />
      <HeroPhoto
        code={cap.photo_code}
        teamCode={cap.team_code}
        isGkp={cap.position === 'GKP'}
        className="absolute bottom-[7.5rem] right-0 h-[24rem] w-[24rem] drop-shadow-[8px_8px_0_rgba(23,19,14,0.35)]"
      />
      <div className="absolute left-6 top-5 flex items-center gap-2">
        <span className="flex size-8 items-center justify-center rounded-full bg-broadcast-gold font-display text-base font-bold text-broadcast-gold-ink">C</span>
        <span className="bg-ink px-2 py-1 text-[11.5px] font-bold uppercase tracking-[0.16em] text-paper">Captain · GW{plan.event}</span>
      </div>
      <div className="relative bg-ink px-6 pb-5 pt-4 text-paper">
        <Link to={`/player/${cap.player_id}`} className="-mt-14 block font-display text-[4.6rem] font-black uppercase leading-[0.82] text-paper [text-shadow:4px_4px_0_var(--spot)] hover:text-spot">
          {cap.name}
        </Link>
        <div className="mt-3 flex items-baseline gap-4">
          {Number.isFinite(cap.median) && <span className="font-display text-4xl font-bold tabular text-pitch-green">{cap.median.toFixed(1)}</span>}
          <span className="text-[13px] text-paper/70">{useP ? 'our pick' : 'xP with the armband'}</span>
          {next && <span className={`ml-auto px-2 py-0.5 text-[12px] font-bold ${fdrFill(next.difficulty)}`}>{next.opponent_short} {next.is_home ? 'H' : 'A'}</span>}
        </div>
        {useP && model ? <div className="mt-2 font-serif text-[17px] italic text-paper/75">optimiser would go {model.name}, {model.median.toFixed(1)}</div>
          : second && <div className="mt-2 font-serif text-[17px] italic text-paper/75">next best {second.name}, {second.median.toFixed(1)}</div>}
      </div>
    </div>
  )
}

function Ticker({ block, fixtures, event }: { block: ActionSquadBlock; fixtures?: FixtureContext; event?: number }) {
  const items = [...block.starting].sort((a, b) => b.median - a.median).map((p) => {
    const next = p.team_code !== null ? fixtures?.[String(p.team_code)]?.[0] : undefined
    return { p, next }
  })
  const row = (key: string) => (
    <div key={key} className="flex shrink-0 items-center">
      {items.map(({ p, next }) => (
        <span key={`${key}-${p.player_id}`} className="flex items-center gap-2 px-5 text-[13px]">
          <span className="font-semibold text-paper">{p.name}</span>
          {next && (
            <>
              {crestUrl(next.opponent_code) && <img src={crestUrl(next.opponent_code)!} alt="" className="size-4" />}
              <span className="text-paper/60">{next.is_home ? 'v' : '@'} {next.opponent_short}</span>
            </>
          )}
          <span className="font-display text-[16px] font-black tabular text-[#7fe0a6]">{p.median.toFixed(1)}</span>
          <span className="text-spot">&#9670;</span>
        </span>
      ))}
    </div>
  )
  return (
    <div className="relative flex overflow-hidden border-b-2 border-ink bg-ink py-2 text-paper">
      <span className="absolute inset-y-0 left-0 z-10 flex items-center bg-ink pr-4">
        <span className="flex h-full items-center bg-spot px-3 pr-6 font-display text-[15px] font-black uppercase tracking-[0.06em] text-ink [clip-path:polygon(0_0,100%_0,86%_100%,0_100%)]">
          GW{event} fixtures
        </span>
      </span>
      <div className="ticker-track flex">{row('a')}{row('b')}</div>
    </div>
  )
}

export function CommandStage({ plan }: { plan: WeekPlanPayload }) {
  // The pundit's eleven when his call for this gameweek is on file (it leads Command); the model's otherwise.
  const pundit = useFetch(() => getJson<{ status: string; event: number; squad_block?: WeekPlanPayload['action_squad'] }>('/api/punditcall'), [], 300000)
  const pBlock = pundit.status === 'ready' && pundit.data.status === 'ok' && pundit.data.event === plan.event ? pundit.data.squad_block : null
  const block = pBlock ?? plan.action_squad
  const [floodlit, setFloodlitState] = useState(() => {
    try { return localStorage.getItem('fpl-stage-view') !== 'broadcast' } catch { return true }
  })
  const setFloodlit = (f: (v: boolean) => boolean) => setFloodlitState((v) => {
    const n = f(v)
    try { localStorage.setItem('fpl-stage-view', n ? '3d' : 'broadcast') } catch { /* storage unavailable */ }
    return n
  })
  if (!block || block.starting.length === 0) return null
  const moveIn: Record<number, string> = {}
  if (!pBlock) for (const m of plan.moves ?? []) moveIn[m.out.player_id] = m.into.name
  const placed = spots(block.starting)
  const total = block.starting.reduce((s, p) => s + p.median, 0)
  const formation = ['DEF', 'MID', 'FWD'].map((k) => block.starting.filter((p) => p.position === k).length).join('-')
  const lit = block.starting.map((p) => ({
    player_id: p.player_id, name: p.name, position: p.position, team_code: p.team_code, xp: p.median, photo_code: p.photo_code ?? null,
    captain: p.player_id === block.captain_id, vice: p.player_id === block.vice_id,
  }))
  const skipper = block.starting.find((p) => p.player_id === block.captain_id)
  const ticker = [
    `GW${plan.event}`, `${total.toFixed(1)} xP from the eleven`,
    ...(skipper ? [`Armband ${skipper.name}`, `${(skipper.median * 2).toFixed(1)} xP doubled`] : []),
    ...(plan.moves ?? []).flatMap((m) => [`Out ${m.out.name}`, `In ${m.into.name}`]),
    formation,
  ]
  return (
    <section className="no-tab !p-0">
      <Ticker block={block} fixtures={plan.fixtures} event={plan.event} />
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_25rem]">
        <div className="relative overflow-hidden bg-panel">
          <div className={`absolute left-6 top-5 z-10 ${floodlit ? '[&_*]:!text-paper' : ''}`}>
            <h2 className="font-display text-xl font-semibold text-text">{pBlock ? `Our GW${plan.event} XI` : `Your GW${plan.event} XI`}</h2>
            <div className="mt-1 text-[13px] text-text-muted">
              {formation} · <span className="font-semibold text-text">{total.toFixed(1)}</span> xP
              {(plan.moves ?? []).length > 0 ? ' · after transfers' : ''}
            </div>
            {(block.since_call ?? []).map((c) => (
              <div key={c.out} className="mt-1 text-[13px] font-semibold text-text">
                Team news: {c.in} in for {c.out} <span className="font-normal text-text-muted">({c.why})</span>
              </div>
            ))}
          </div>
          <button
            type="button"
            onClick={() => setFloodlit((v) => !v)}
            className="absolute right-5 top-5 z-20 border-2 border-ink bg-paper px-3 py-1 font-display text-[13px] font-black uppercase tracking-[0.08em] text-ink shadow-[3px_3px_0_var(--color-ink)] hover:bg-spot"
            title="Drag to orbit, scroll to zoom, click a player to open him"
          >
            {floodlit ? 'Pitch view' : '3D stadium'}
          </button>
          {floodlit ? (
            <Suspense fallback={<div className="grid h-[560px] place-items-center bg-[#0a0d14] font-display text-paper">Loading the stadium</div>}>
              <Stadium3D players={lit} ticker={ticker} />
            </Suspense>
          ) : (
            <div className="relative mx-auto w-full" style={{ aspectRatio: `${VW} / ${VH}` }}>
              <Pitch />
              {placed.map(({ p, left, top, scale }) => (
                <div key={p.player_id} className="absolute" style={{ left: `${left}%`, top: `${top}%`, zIndex: Math.round(top) }}>
                  <Player p={p} block={block} fixtures={plan.fixtures} scale={scale} moveIn={moveIn[p.player_id]} />
                </div>
              ))}
            </div>
          )}
          {block.bench.length > 0 && (
            <div className="flex flex-wrap items-center gap-4 border-t-2 border-ink bg-raised px-6 py-3">
              <span className="text-[11px] font-bold uppercase tracking-[0.14em] text-text-faint" title="Bench order set for autosubs">Bench</span>
              {block.bench.map((p, i) => (
                <Link key={p.player_id} to={`/player/${p.player_id}`} className="flex items-center gap-2 opacity-85 hover:opacity-100">
                  <span className="font-display text-[13px] text-text-faint">{i + 1}</span>
                  {shirtUrl(p.team_code, p.position === 'GKP', 64) && <img src={shirtUrl(p.team_code, p.position === 'GKP', 64)!} alt="" className="size-7 object-contain" />}
                  <span className="text-[13px] font-semibold text-text-muted">{p.name}</span>
                  <span className="font-display text-[13px] font-bold tabular text-text-faint">{p.median.toFixed(1)}</span>
                </Link>
              ))}
              {(plan.lineup_after?.bench_gain ?? 0) >= 0.05 && (
                <span className="ml-auto bg-ink px-2 py-0.5 font-display text-[12px] font-black uppercase text-paper">bench order for autosubs +{plan.lineup_after!.bench_gain!.toFixed(2)}</span>
              )}
            </div>
          )}
        </div>
        <Spotlight plan={plan} />
      </div>
    </section>
  )
}
