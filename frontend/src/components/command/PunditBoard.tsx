import { Face } from '@/components/ui/Face'
import { Disclosure, Panel, Pill } from '@/components/ui/kit'
import { fetchPunditBoard } from '@/lib/api'
import { clubColors } from '@/lib/clubs'
import { useFetch } from '@/lib/useFetch'
import type { PunditBoardPayload, PunditCard } from '@/lib/types'
import { Link } from 'react-router-dom'

const LABEL_COLOR: Record<PunditCard['label'], string> = {
  Flying: 'var(--pitch-green)',
  Good: '#4f9dde',
  'Ticking over': 'var(--broadcast-gold)',
  Quiet: '#d9822b',
  'Out of it': 'var(--alert-red)',
  'Not playing': '#7d715d',
}

function Ring({ card, size = 56 }: { card: PunditCard; size?: number }) {
  const r = size / 2 - 3
  const len = 2 * Math.PI * r
  const s = card.score ?? 0
  const color = card.playing ? LABEL_COLOR[card.label] : LABEL_COLOR['Not playing']
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }}>
      <svg viewBox={`0 0 ${size} ${size}`} className="absolute inset-0 -rotate-90" style={{ width: size, height: size }}>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="color-mix(in srgb, var(--ink) 12%, transparent)" strokeWidth="4" />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={color} strokeWidth="4" strokeLinecap="round"
          strokeDasharray={`${((s / 100) * len).toFixed(1)} ${len.toFixed(1)}`} className="bar-draw" />
      </svg>
      <div className="absolute inset-1.5 overflow-hidden rounded-full bg-raised">
        <Face code={card.photo_code} teamCode={card.team_code} isGkp={card.position === 'GKP'} size="sm" muted={!card.playing} />
      </div>
    </div>
  )
}

function Bars({ card }: { card: PunditCard }) {
  const unitName = card.position === 'GKP' || card.position === 'DEF' ? 'defence' : 'attack'
  const rows: [string, number | null][] = [['form', card.form], [unitName, card.unit]]
  return (
    <div className="w-full space-y-1">
      {rows.map(([k, v]) => (
        <div key={k} className="flex items-center gap-2 text-[11px] text-text-faint">
          <span className="w-12 shrink-0 uppercase tracking-wider">{k}</span>
          <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-ink/10">
            <div className="bar-draw h-full rounded-full" style={{ width: `${v ?? 0}%`, background: (v ?? 0) >= 55 ? 'var(--pitch-green)' : (v ?? 0) >= 35 ? 'var(--broadcast-gold)' : 'var(--alert-red)' }} />
          </div>
          <span className="tabular w-6 text-right">{v === null ? '–' : Math.round(v)}</span>
        </div>
      ))}
    </div>
  )
}

function Tag({ card }: { card: PunditCard }) {
  if (!card.playing && card.label !== 'Not playing') return <Pill tone="red">Not started last match</Pill>
  return <span className="text-[11px] font-bold uppercase tracking-[0.12em]" style={{ color: LABEL_COLOR[card.label] }}>{card.label}</span>
}

function MoveRow({ m }: { m: PunditBoardPayload['moves'][number] }) {
  const side = (c: PunditCard, dir: 'out' | 'in') => (
    <div className="flex min-w-0 flex-1 items-center gap-3">
      <Ring card={c} />
      <div className="min-w-0 flex-1">
        <div className="text-[10.5px] font-bold uppercase tracking-[0.14em] text-text-faint">{dir === 'in' ? 'Sign' : 'Let go'}</div>
        <Link to={`/player/${c.player_id}`} className="block truncate font-display text-[1.25rem] font-black uppercase leading-tight text-text hover:text-pitch-green">{c.name}</Link>
        <div className="flex items-center gap-2"><Tag card={c} /><span className="text-[11px] text-text-faint">{c.team_short} · £{c.price}m</span></div>
        <div className="mt-1.5"><Bars card={c} /></div>
      </div>
    </div>
  )
  return (
    <div className="rounded-lg border border-ink/15 bg-paper p-3 shadow-[0_10px_24px_-14px_rgba(0,0,0,0.55)]">
      <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.14em] text-text-faint">GW{m.event}</div>
      <div className="flex flex-col gap-4 md:flex-row md:items-center">
        {side(m.out, 'out')}
        <div className="hidden font-display text-2xl font-black text-text-faint md:block">&rarr;</div>
        {side(m.into, 'in')}
      </div>
      <Disclosure title="Why" summary={m.into.reasons[0]}>
        <ul className="space-y-1 text-[13px] text-text-muted">
          {m.into.reasons.map((r) => <li key={r}>{m.into.name}: {r}</li>)}
          {m.out.reasons.map((r) => <li key={r}>{m.out.name}: {r}</li>)}
        </ul>
      </Disclosure>
    </div>
  )
}

function SquadTile({ c }: { c: PunditCard }) {
  const club = clubColors(c.team_code)
  return (
    <Link to={`/player/${c.player_id}`} title={c.reasons.join('\n')}
      className="flex items-center gap-2.5 rounded-md border border-ink/10 px-2.5 py-2 hover:border-ink/30"
      style={{ background: `linear-gradient(110deg, color-mix(in srgb, ${club.primary} 16%, var(--paper)), var(--paper) 75%)` }}>
      <Ring card={c} size={44} />
      <div className="min-w-0 flex-1">
        <div className="truncate text-[14px] font-bold text-text">{c.name}</div>
        <Tag card={c} />
      </div>
      <div className="tabular font-display text-[1.35rem] font-black leading-none" style={{ color: c.playing ? LABEL_COLOR[c.label] : LABEL_COLOR['Not playing'] }}>
        {c.score === null ? '–' : Math.round(c.score)}
      </div>
    </Link>
  )
}

function Ledger({ d }: { d: PunditBoardPayload['ledger'] }) {
  const t = d.total
  if (!t.weeks) return null
  const max = Math.max(1, ...d.weeks.flatMap((w) => [Math.abs(w.signed.vs_projection ?? 0), Math.abs(w.refused.vs_projection ?? 0)]))
  const fmt = (v: number | null) => (v === null ? '–' : `${v >= 0 ? '+' : ''}${v.toFixed(2)}`)
  return (
    <div className="flex flex-col gap-4 lg:flex-row lg:items-end">
      <div className="shrink-0">
        <div className="text-[11px] font-bold uppercase tracking-[0.14em] text-text-faint">His record</div>
        <div className="font-display text-[2.2rem] font-black leading-none text-text">{t.weeks_signed_ahead}<span className="text-text-faint">/{t.weeks}</span></div>
        <div className="text-[12px] text-text-muted">weeks his signings beat his refusals</div>
        <div className="mt-1 flex items-center gap-3 text-[11px] text-text-faint">
          <span className="flex items-center gap-1"><span className="inline-block size-2 rounded-sm bg-pitch-green" />signed</span>
          <span className="flex items-center gap-1"><span className="inline-block size-2 rounded-sm bg-alert-red opacity-70" />refused</span>
          <span>points against projection, by gameweek</span>
        </div>
        <div className="mt-1 text-[12px] text-text-faint">vs frozen projection: signed {fmt(t.signed.vs_projection)}, refused {fmt(t.refused.vs_projection)}, not starting {fmt(t['not playing'].vs_projection)}</div>
      </div>
      <div className="flex flex-1 items-center gap-2" aria-label="points against projection by gameweek, signed and refused">
        {d.weeks.map((w) => (
          <div key={w.event} className="flex flex-1 flex-col items-center" title={`GW${w.event} (${w.source}): signed ${fmt(w.signed.vs_projection)}, refused ${fmt(w.refused.vs_projection)}`}>
            <div className="relative flex h-16 w-full items-center justify-center gap-0.5">
              <div className="absolute inset-x-0 top-1/2 h-px bg-ink/20" />
              {(['signed', 'refused'] as const).map((g) => {
                const v = w[g].vs_projection ?? 0
                const h = (Math.abs(v) / max) * 30
                return <div key={g} className="relative w-2.5" style={{ height: 64 }}>
                  <div className="absolute left-0 w-full rounded-sm" style={{
                    height: h, top: v >= 0 ? 32 - h : 32,
                    background: g === 'signed' ? 'var(--pitch-green)' : 'var(--alert-red)', opacity: g === 'signed' ? 1 : 0.7,
                  }} />
                </div>
              })}
            </div>
            <div className="text-[10.5px] text-text-faint">GW{w.event}</div>
          </div>
        ))}
      </div>
    </div>
  )
}

/** THE PUNDIT'S FIRST LOOK - form first, then the team, then the numbers (2026-12-04). The plan's solver only buys players
 * this board signs; the panel shows the next moves through his eyes, your fifteen, the best signings and his record. */
export function PunditBoard() {
  const state = useFetch(fetchPunditBoard, [], 120000)
  if (state.status !== 'ready' || state.data.status !== 'ready') return null
  const d = state.data
  const span = d.events.length ? `GW${d.events[0]}-${d.events[d.events.length - 1]}` : ''
  const positions = ['GKP', 'DEF', 'MID', 'FWD'] as const
  return (
    <Panel title="The pundit's first look" sub={`How each player is playing and how his team is working, ${span}, newest weeks counting most. The plan only signs players he would.`}>
      <div className="space-y-7">
        {d.moves.length > 0 && (
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            {d.moves.map((m) => <MoveRow key={`${m.event}-${m.into.player_id}`} m={m} />)}
          </div>
        )}
        <div>
          <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.14em] text-text-faint">Your fifteen</div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
            {d.squad.map((c) => <SquadTile key={c.player_id} c={c} />)}
          </div>
        </div>
        {d.armband.length > 0 && (
          <div>
            <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.14em] text-text-faint">Armband options, through his eyes (the plan's armband stays on projection)</div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {d.armband.map((c) => (
                <div key={c.player_id} className="flex items-center gap-2.5 rounded-md border border-ink/10 px-2.5 py-2">
                  <Ring card={c} size={44} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[14px] font-bold text-text">{c.name}{c.is_captain ? ' (C)' : ''}</div>
                    <Tag card={c} />
                  </div>
                  <div className="tabular text-right text-[12px] text-text-faint">{c.xp?.toFixed(1)} xP</div>
                </div>
              ))}
            </div>
          </div>
        )}
        <div>
          <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.14em] text-text-faint">Who he would sign</div>
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            {positions.map((pos) => (
              <div key={pos}>
                <div className="mb-1 text-[12px] font-bold text-text-muted">{pos}</div>
                <ul className="space-y-1">
                  {(d.signings[pos] ?? []).map((c) => (
                    <li key={c.player_id} className="flex items-center justify-between gap-2 text-[13px]" title={c.reasons.join('\n')}>
                      <Link to={`/player/${c.player_id}`} className="truncate text-text hover:text-pitch-green">{c.name}</Link>
                      <span className="tabular shrink-0 text-text-faint">£{c.price} · <span style={{ color: LABEL_COLOR[c.label] }}>{Math.round(c.score ?? 0)}</span></span>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </div>
        <Ledger d={d.ledger} />
        <Disclosure title="How he reads it" summary="the rules and what was measured">
          <p className="text-[13px] leading-relaxed text-text-muted">{d.method}</p>
        </Disclosure>
      </div>
    </Panel>
  )
}
