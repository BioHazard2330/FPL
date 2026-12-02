import { Link } from 'react-router-dom'
import { PlayerPhoto } from '@/components/ui/PlayerPhoto'
import { clubColors } from '@/lib/clubs'

/** One player judged on every lens at once (`models/verdict.py`): the score and its label, a bar per lens, his last six
 * gameweeks as blocks, and the sentence where the lenses disagree. */
export interface Verdict {
  player_id: number; name: string; team: string; team_code?: number | null; position: string; price: number; photo_code?: number | null
  score: number | null; label: string; mine?: boolean
  lenses: Record<string, number | null>
  facts: { points: number; minutes: number; points_per_90: number | null; last6_points: number; last6: number[]; xp_horizon: number | null; track_miss: number | null; crowd_net: number | null }
  flags: { check: string; level: 'red' | 'amber'; text: string }[]
  notes: string[]
}

export const LENS_NAME: Record<string, string> = {
  expected: 'Model', returns: 'Returns', value: 'Value', track: 'Track', fixtures: 'Fixtures', security: 'Nailed',
}
const LENS_ORDER = ['expected', 'returns', 'value', 'track', 'fixtures', 'security']
export const LABEL_STYLE: Record<string, string> = {
  Strong: 'bg-pitch-green text-pitch-green-ink', Good: 'bg-broadcast-blue text-broadcast-blue-ink', Mixed: 'bg-broadcast-gold text-broadcast-gold-ink',
  Weak: 'bg-spot text-ink', Avoid: 'bg-alert-red text-alert-red-ink', Unknown: 'bg-raised text-text',
}

export function barTone(v: number) {
  return v >= 75 ? 'bg-pitch-green' : v >= 50 ? 'bg-broadcast-blue' : v >= 30 ? 'bg-broadcast-gold' : 'bg-alert-red'
}

export function LensBars({ lenses, compact = false }: { lenses: Record<string, number | null>; compact?: boolean }) {
  return (
    <div className={compact ? 'space-y-0.5' : 'space-y-1'}>
      {LENS_ORDER.map((k) => {
        const v = lenses[k]
        return (
          <div key={k} className={`grid items-center gap-1.5 ${compact ? 'grid-cols-[3.6rem_minmax(0,1fr)_1.6rem] text-[10px]' : 'grid-cols-[4.4rem_minmax(0,1fr)_2rem] text-[11.5px]'}`}>
            <span className="font-bold uppercase tracking-wide text-text-muted">{LENS_NAME[k]}</span>
            <span className={`relative ${compact ? 'h-2' : 'h-2.5'} overflow-hidden bg-raised`}>
              {v != null && <span className={`absolute inset-y-0 left-0 ${barTone(v)} transition-all duration-700`} style={{ width: `${Math.max(3, v)}%` }} />}
              <span className="absolute inset-y-0 left-1/2 w-px bg-text/20" />
            </span>
            <span className="tabular text-right font-black text-text">{v ?? '–'}</span>
          </div>
        )
      })}
    </div>
  )
}

export function Last6({ pts }: { pts: number[] }) {
  return (
    <div className="flex items-end gap-0.5" title="FPL points, last six gameweeks">
      {pts.map((p, i) => (
        <span key={i} className={`tabular flex w-7 items-end justify-center text-[10.5px] font-black ${p >= 6 ? 'bg-pitch-green text-pitch-green-ink' : p >= 3 ? 'bg-broadcast-blue/80 text-broadcast-blue-ink' : 'bg-raised text-text-muted'}`}
          style={{ height: `${Math.min(34, 12 + Math.max(0, p) * 2)}px` }}>{p}</span>
      ))}
    </div>
  )
}

const LABEL_INK: Record<string, string> = {
  Strong: 'var(--pitch-green)', Good: 'var(--broadcast-blue)', Mixed: 'var(--broadcast-gold)', Weak: 'var(--spot)', Avoid: 'var(--alert-red)', Unknown: '#7d715d',
}

/** The six lenses as one shape: a hexagon whose corners reach out to each lens's percentile, the dashed ring the
 * position's median. A full shape is a player every lens agrees on; a dent shows which one doesn't. */
export function LensRadar({ lenses, color, size = 112 }: { lenses: Record<string, number | null>; color: string; size?: number }) {
  const c = size / 2
  const r = size / 2 - 14
  const pt = (i: number, v: number) => {
    const a = -Math.PI / 2 + (i * Math.PI) / 3
    return [c + Math.cos(a) * r * v, c + Math.sin(a) * r * v] as const
  }
  const ring = (v: number) => LENS_ORDER.map((_, i) => pt(i, v).join(',')).join(' ')
  const shape = LENS_ORDER.map((k, i) => pt(i, Math.max(0.06, (lenses[k] ?? 0) / 100)).join(',')).join(' ')
  return (
    <svg viewBox={`0 0 ${size} ${size}`} className="shrink-0" style={{ width: size, height: size }} aria-label="Lens shape">
      {[1, 0.75, 0.25].map((v) => <polygon key={v} points={ring(v)} fill="none" stroke="color-mix(in srgb, var(--ink) 14%, transparent)" strokeWidth="1" />)}
      <polygon points={ring(0.5)} fill="none" stroke="color-mix(in srgb, var(--ink) 35%, transparent)" strokeWidth="1" strokeDasharray="2 2" />
      {LENS_ORDER.map((_, i) => { const [x, y] = pt(i, 1); return <line key={i} x1={c} y1={c} x2={x} y2={y} stroke="color-mix(in srgb, var(--ink) 10%, transparent)" /> })}
      <polygon points={shape} fill={color} fillOpacity="0.28" stroke={color} strokeWidth="2" strokeLinejoin="round" className="radar-grow" style={{ transformOrigin: `${c}px ${c}px` }} />
      {LENS_ORDER.map((k, i) => { const [x, y] = pt(i, 1.22); return <text key={k} x={x} y={y + 3} textAnchor="middle" className="fill-[var(--text-faint)] font-display text-[8.5px] font-black uppercase">{LENS_NAME[k].slice(0, 5)}</text> })}
    </svg>
  )
}

export function VerdictCard({ v }: { v: Verdict }) {
  const red = v.flags.some((f) => f.level === 'red')
  const club = clubColors(v.team_code)
  const ink = LABEL_INK[v.label] ?? '#7d715d'
  return (
    <Link to={`/player/${v.player_id}`} className={`group flex flex-col overflow-hidden rounded-lg border bg-paper shadow-[0_12px_28px_-16px_rgba(0,0,0,0.7)] transition-transform duration-200 hover:-translate-y-1 ${red ? 'border-alert-red ring-1 ring-alert-red/50' : 'border-ink/20'}`}>
      <div className="relative flex items-end gap-2 overflow-hidden px-3 pt-2" style={{ background: `linear-gradient(150deg, ${club.primary} 0%, color-mix(in srgb, ${club.primary} 50%, #0b0e0c) 100%)` }}>
        <div className="absolute inset-0 opacity-20 [background-image:repeating-linear-gradient(115deg,#fff_0_1px,transparent_1px_10px)]" />
        <PlayerPhoto code={v.photo_code ?? null} teamCode={v.team_code ?? null} isGkp={v.position === 'GKP'} className="relative h-24 w-[4.5rem] shrink-0 drop-shadow-[0_8px_10px_rgba(0,0,0,0.6)] transition-transform group-hover:scale-105" />
        <div className="relative min-w-0 flex-1 pb-2 text-paper">
          <div className={`inline-block rounded px-1.5 font-display text-[11px] font-black uppercase ${LABEL_STYLE[v.label] ?? ''}`}>{v.label}</div>
          <div className="font-display text-[clamp(1rem,1.25vw,1.35rem)] font-black uppercase leading-[0.95] [overflow-wrap:anywhere] [text-shadow:0_2px_8px_rgba(0,0,0,0.5)]">{v.name}</div>
          <div className="mt-0.5 text-[11px] text-paper/75">{v.team} · £{v.price.toFixed(1)} · {v.facts.points} pts</div>
        </div>
        <div className="relative mb-2 flex size-12 shrink-0 items-center justify-center rounded-full bg-paper font-display text-[1.35rem] font-black tabular shadow-[0_6px_14px_-4px_rgba(0,0,0,0.6)]" style={{ color: ink, boxShadow: `inset 0 0 0 4px ${ink}` }}>{v.score ?? '–'}</div>
      </div>
      <div className="flex items-center gap-2 px-2 pt-2">
        <LensRadar lenses={v.lenses} color={ink} size={104} />
        <div className="min-w-0 flex-1">
          <div className="mb-0.5 text-[10px] font-bold uppercase tracking-wide text-text-faint">Last six gameweeks</div>
          <Last6 pts={v.facts.last6} />
        </div>
      </div>
      <div className="px-3 pb-3 pt-1"><LensBars lenses={v.lenses} compact /></div>
      {(v.notes.length > 0 || v.flags.length > 0) && (
        <div className="mt-auto space-y-0.5 border-t border-divider px-3 py-2 text-[11.5px] leading-snug">
          {v.flags.map((f) => <div key={f.text} className={f.level === 'red' ? 'font-bold text-alert-red' : 'text-broadcast-gold'}>{f.level === 'red' ? '■' : '▲'} {f.text}</div>)}
          {v.notes.map((n) => <div key={n} className="text-text-muted">{n}</div>)}
        </div>
      )}
    </Link>
  )
}
