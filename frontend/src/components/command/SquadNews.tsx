import { Face } from '@/components/ui/Face'
import { Panel, Pill } from '@/components/ui/kit'
import { fetchSquadNews } from '@/lib/api'
import { relativeTime } from '@/lib/time'
import { useFetch } from '@/lib/useFetch'
import type { SquadNewsItem } from '@/lib/types'
import { Link } from 'react-router-dom'
import { clubColors } from '@/lib/clubs'

const SOURCE_TONE: Record<string, 'neutral' | 'green' | 'gold' | 'red' | 'blue'> = {
  'Team sheet': 'blue',
  'Last team sheet': 'blue',
  FPL: 'gold',
  FotMob: 'neutral',
  'Return forecast': 'green',
}

function headline(i: SquadNewsItem) {
  if (i.sheet_role === 'NOT_IN_SQUAD') return { tone: 'red' as const, text: 'Not in the squad' }
  if (i.sheet_role === 'BENCH') {
    const on = i.sheet_detail?.match(/came on (\d+)'/)
    return { tone: 'gold' as const, text: on ? `Came off the bench, ${on[1]}'` : 'On the bench' }
  }
  if (i.next_gw_probability !== null && i.next_gw_probability < 0.5) return { tone: 'red' as const, text: `${Math.round(i.next_gw_probability * 100)}% next week` }
  if (i.next_gw_probability !== null) return { tone: 'gold' as const, text: `${Math.round(i.next_gw_probability * 100)}% next week` }
  if (i.fpl_chance !== null && i.fpl_chance < 100 && i.fpl_status !== 'a') return { tone: 'gold' as const, text: `${i.fpl_chance}% to play` }
  return { tone: 'neutral' as const, text: 'In the news' }
}

/** SQUAD NEWS - what the team sheets, the clubs and the press say about the players you own or the plan buys. Each line names
 * where it came from; a headline is shown as published, never paraphrased. Renders nothing when nobody has anything to say. */
export function SquadNews() {
  const state = useFetch(fetchSquadNews, [], 120000)
  if (state.status !== 'ready' || state.data.status !== 'ready' || state.data.items.length === 0) return null
  const d = state.data
  return (
    <Panel
      title="Squad news"
      sub={`What the match-day sheets, FPL and the press say about the players you own or the plan buys, ahead of GW${d.next_event ?? ''}.`}
    >
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {d.items.map((i) => {
          const h = headline(i)
          const p = i.next_gw_probability ?? (i.fpl_chance != null ? i.fpl_chance / 100 : null)
          const c = clubColors(i.team_code)
          const ring = p === null ? '#7d715d' : p >= 0.75 ? 'var(--pitch-green)' : p >= 0.5 ? 'var(--broadcast-gold)' : 'var(--alert-red)'
          return (
            <div key={i.player_id} className="overflow-hidden rounded-lg border border-ink/15 bg-paper shadow-[0_10px_24px_-14px_rgba(0,0,0,0.55)]">
              <div className="relative flex items-center gap-4 px-4 py-3" style={{ background: `linear-gradient(110deg, color-mix(in srgb, ${c.primary} 22%, var(--paper)), var(--paper) 70%)` }}>
                <div className="relative size-16 shrink-0">
                  <svg viewBox="0 0 64 64" className="absolute inset-0 size-16 -rotate-90">
                    <circle cx="32" cy="32" r="29" fill="none" stroke="color-mix(in srgb, var(--ink) 12%, transparent)" strokeWidth="4" />
                    {p !== null && <circle cx="32" cy="32" r="29" fill="none" stroke={ring} strokeWidth="4" strokeLinecap="round" strokeDasharray={`${(p * 182.2).toFixed(1)} 182.2`} className="bar-draw" />}
                  </svg>
                  <div className="absolute inset-1.5 overflow-hidden rounded-full bg-raised">
                    <Face code={i.photo_code} teamCode={i.team_code} isGkp={i.position === 'GKP'} size="sm" muted={i.severity >= 3} />
                  </div>
                </div>
                <div className="min-w-0 flex-1">
                  <Link to={`/player/${i.player_id}`} className="block truncate font-display text-[1.4rem] font-black uppercase leading-tight text-text hover:text-pitch-green">{i.name}</Link>
                  <div className="text-[12px] text-text-faint">{i.team} &middot; {i.owned ? 'yours' : 'plan target'}</div>
                </div>
                <div className="shrink-0 text-right">
                  {p !== null && <div className="tabular font-display text-[2rem] font-black leading-none" style={{ color: ring }}>{Math.round(p * 100)}%</div>}
                  <Pill tone={h.tone}>{h.text}</Pill>
                </div>
              </div>
              <div className="min-w-0 px-4 pb-3 pt-2">
                <ul className="space-y-1">
                  {i.facts.map((f, k) => (
                    <li key={k} className="flex gap-2 text-[14px] leading-snug text-text-muted">
                      <span className="mt-0.5 shrink-0"><Pill tone={SOURCE_TONE[f.source] ?? 'neutral'}>{f.source}</Pill></span>
                      <span>{f.text}</span>
                    </li>
                  ))}
                  {i.headlines.map((n) => (
                    <li key={n.link} className="flex gap-2 text-[14px] leading-snug">
                      <span className="mt-0.5 shrink-0"><Pill>{n.outlet}</Pill></span>
                      <a href={n.link} target="_blank" rel="noreferrer" className="text-text hover:text-pitch-green">
                        {n.title}
                        <span className="ml-2 text-[12px] text-text-faint">{relativeTime(n.published_at) ?? ''}</span>
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )
        })}
      </div>
    </Panel>
  )
}
