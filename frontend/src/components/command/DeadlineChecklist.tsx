import { Link } from 'react-router-dom'
import { Panel } from '@/components/ui/kit'
import type { DeskPayload, WeekPlanPayload } from '@/lib/types'

type Tone = 'ok' | 'look' | 'act'

interface Item {
  tone: Tone
  title: string
  detail: React.ReactNode
}

const TONE: Record<Tone, { label: string; chip: string; rail: string }> = {
  ok: { label: 'Clear', chip: 'bg-pitch-green text-pitch-green-ink', rail: 'border-pitch-green' },
  look: { label: 'Look', chip: 'bg-broadcast-gold text-broadcast-gold-ink', rail: 'border-broadcast-gold' },
  act: { label: 'Act', chip: 'bg-alert-red text-alert-red-ink', rail: 'border-alert-red' },
}

/** BEFORE THE DEADLINE - the things a manager checks one last time, each
 * answered from what is already on this screen and the desk: is the plan still
 * current, is anyone in the squad carrying an injury note, does the XI as set
 * match the best one, is a price about to move on a player in or out, is a
 * player coming in a rotation risk. A row is "Clear" only when the stored data
 * says so; nothing is inferred and nothing here is a new recommendation. */
export function DeadlineChecklist({ plan, desk }: { plan: WeekPlanPayload; desk: DeskPayload | null }) {
  const moves = plan.moves ?? []
  const items: Item[] = []

  if (plan.status === 'stale') {
    items.push({ tone: 'act', title: 'The plan is out of date', detail: `${(plan.stale_reasons ?? []).join('; ')}. Sync now rebuilds it.` })
  } else {
    items.push({
      tone: 'ok',
      title: 'The plan matches your squad',
      detail: `Plan updated ${(plan.age_hours ?? 0) < 1 ? 'in the last hour' : `${Math.round(plan.age_hours ?? 0)}h ago`} with your current squad, bank and free transfers.`,
    })
  }

  if (desk) {
    const mine = desk.injuries.filter((i) => i.mine)
    if (mine.length === 0) {
      items.push({ tone: 'ok', title: 'No injuries in your squad', detail: 'Nobody flagged by FPL in the last ten days.' })
    } else {
      const worst = mine.some((i) => (i.chance ?? 0) <= 25)
      items.push({
        tone: worst ? 'act' : 'look',
        title: `${mine.length} of your players ${mine.length === 1 ? 'is' : 'are'} flagged`,
        detail: (
          <>
            {mine.map((i, k) => (
              <span key={i.player_id}>
                {k > 0 && ' · '}
                <Link to={`/player/${i.player_id}`} className="font-semibold text-text hover:text-pitch-green">{i.name}</Link>{' '}
                <span className="tabular">{i.chance !== null ? `${i.chance}%` : 'out'}</span>
              </span>
            ))}
          </>
        ),
      })
    }
  }

  if (desk) {
    const reports = [...(desk.lead ? [desk.lead] : []), ...desk.wire].filter((a) => a.injury && a.players.some((p) => p.mine || p.target)).slice(0, 3)
    if (reports.length > 0) {
      items.push({
        tone: 'look',
        title: 'News on your players or targets',
        detail: (
          <>
            {reports.map((a, k) => (
              <span key={a.id}>
                {k > 0 && ' · '}
                <a href={a.link} target="_blank" rel="noreferrer" className="font-semibold text-text hover:text-pitch-green">{a.title}</a>{' '}
                <span className="text-text-faint">({a.source}; names {a.players.filter((p) => p.mine || p.target).map((p) => p.name).join(', ')})</span>
              </span>
            ))}
            . Reports can precede the official flag; the headline decides whether it is about him.
          </>
        ),
      })
    }
  }

  const doctor = plan.doctor
  if (doctor) {
    if (doctor.worth_changing) {
      const armband =
        doctor.captain_to && doctor.captain_from && doctor.captain_to.player_id !== doctor.captain_from.player_id
          ? `; armband to ${doctor.captain_to.name}`
          : ''
      const out = doctor.take_out.length ? `, take out ${doctor.take_out.map((p) => p.name).join(', ')}` : ''
      items.push({
        tone: 'look',
        title: 'Your XI isn’t the best you can pick',
        detail: `Start ${doctor.bring_in.map((p) => p.name).join(', ') || 'nobody'}${out}${armband}. Worth ${doctor.xp_gain >= 0 ? '+' : ''}${doctor.xp_gain.toFixed(1)} xP.`,
      })
    } else {
      items.push({ tone: 'ok', title: 'Your XI is the best you can pick', detail: 'Right eleven, right armband.' })
    }
  }

  const rising = moves.filter((m) => m.into.price_trend === 'RISE_LIKELY')
  const falling = moves.filter((m) => m.out.price_trend === 'FALL_LIKELY')
  if (rising.length || falling.length) {
    items.push({
      tone: 'look',
      title: 'A price is about to move',
      detail:
        [
          ...rising.map((m) => `${m.into.name} is ${m.into.price_p_rise != null ? `${Math.round(m.into.price_p_rise * 100)}% likely` : 'leaning'} to rise, buy before it goes`),
          ...falling.map((m) => `${m.out.name} is ${m.out.price_p_fall != null ? `${Math.round(m.out.price_p_fall * 100)}% likely` : 'leaning'} to drop, sell before it does`),
        ].join('; ') + '.',
    })
  } else if (moves.length) {
    const strongest = Math.max(0, ...moves.flatMap((m) => [m.into.price_p_rise ?? 0, m.out.price_p_fall ?? 0]))
    items.push({
      tone: 'ok',
      title: 'No price changes to worry about',
      detail: strongest > 0
        ? `Biggest chance of a price change tonight is ${Math.round(strongest * 100)}%. No need to rush.`
        : 'Nobody in or out is close to a rise or fall.',
    })
  }

  const risky = moves.filter((m) => m.into.start_percent !== null && m.into.start_percent < 70)
  if (risky.length) {
    items.push({
      tone: 'look',
      title: 'Rotation risk on a new signing',
      detail: `${risky.map((m) => `${m.into.name}: ${m.into.start_percent}% to start`).join('; ')}. Check team news before confirming.`,
    })
  } else if (moves.length) {
    items.push({ tone: 'ok', title: 'Everyone coming in should start', detail: 'All 70%+ to start.' })
  }

  const order: Tone[] = ['act', 'look', 'ok']
  items.sort((a, b) => order.indexOf(a.tone) - order.indexOf(b.tone))
  const open = items.filter((i) => i.tone !== 'ok').length

  const DOT: Record<Tone, string> = { ok: 'bg-pitch-green', look: 'bg-broadcast-gold', act: 'bg-alert-red' }

  return (
    <Panel
      title="Before the deadline"
      sub={open === 0 ? 'All clear.' : `${open} thing${open === 1 ? '' : 's'} to check before the deadline.`}
    >
      <div className="space-y-3">
        {items.filter((it) => it.tone !== 'ok').map((it) => (
          <div key={it.title} className="flex gap-3">
            <span className={`mt-[7px] size-2.5 shrink-0 rounded-full ${DOT[it.tone]}`} aria-label={TONE[it.tone].label} />
            <div className="min-w-0">
              <div className="text-[15px] font-semibold text-text">{it.title}</div>
              <div className="mt-0.5 text-[13px] leading-snug text-text-muted">{it.detail}</div>
            </div>
          </div>
        ))}
      </div>
      <div className="mt-3 flex flex-wrap gap-2">
        {items.filter((it) => it.tone === 'ok').map((it) => (
          <span key={it.title} title={typeof it.detail === 'string' ? it.detail : undefined} className="inline-flex items-center gap-1.5 border-2 border-pitch-green/50 bg-pitch-green/10 px-2 py-1 text-[12px] font-semibold text-text">
            <span className="font-black text-pitch-green">✓</span>{it.title}
          </span>
        ))}
      </div>
    </Panel>
  )
}
