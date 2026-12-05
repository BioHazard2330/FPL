import { minuteLabel } from '@/lib/minute'
import { Link } from 'react-router-dom'
import { crestUrl, getJson } from '@/lib/api'
import { useFetch } from '@/lib/useFetch'
import { useLiveMeta } from '@/lib/useLiveMeta'

/** THE MATCHDAY STRIP under the header on every screen: the gameweek's fixtures in kickoff order, live ones lit with
 * the minute, results with FT, the rest with their kickoff; the ones your players are in carry a count of them. */
interface Side { team_id: number; short: string; code: number | null }
interface Fx { fixture_id: number; match_id: number | null; kickoff: string; status: string; minute: number | null; score: [number | null, number | null]; home: Side; away: Side }
interface Payload { event: number | null; fixtures: Fx[] }

const LIVE = new Set(['LIVE', 'HALFTIME', 'IN_PLAY', 'FIRST_HALF', 'SECOND_HALF'])

function when(iso: string) {
  const t = new Date(iso)
  const today = new Date()
  const sameDay = t.toDateString() === today.toDateString()
  const time = t.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
  return sameDay ? time : `${t.toLocaleDateString([], { weekday: 'short' })} ${time}`
}

export function MatchStrip() {
  const live = useLiveMeta()
  const st = useFetch(() => getJson<Payload>('/api/gwfixtures'), [live?.generated_at ?? ''], 30000)
  if (st.status !== 'ready' || !st.data.fixtures?.length) return null
  const mine = new Map<number, number>()
  for (const s of live?.squad ?? []) {
    if (s.slot === 'starting' && s.team_code != null) mine.set(s.team_code, (mine.get(s.team_code) ?? 0) + 1)
  }
  const fixtures = [...st.data.fixtures].sort((a, b) => a.kickoff.localeCompare(b.kickoff))
  return (
    <div className="match-strip relative z-10 flex h-11 shrink-0 items-stretch overflow-x-auto border-b border-white/10 bg-[#0b0e0c] text-paper">
      <div className="flex shrink-0 items-center gap-2 bg-spot px-3 font-display text-[13px] font-black uppercase tracking-[0.12em] text-ink [clip-path:polygon(0_0,100%_0,88%_100%,0_100%)] pr-6">
        GW{st.data.event}
      </div>
      {fixtures.map((f) => {
        const isLive = LIVE.has(f.status)
        const done = f.status === 'FULL_TIME' || f.status === 'FINISHED'
        const n = (mine.get(f.home.code ?? -1) ?? 0) + (mine.get(f.away.code ?? -1) ?? 0)
        const body = (
          <>
            {crestUrl(f.home.code) && <img src={crestUrl(f.home.code)!} alt="" className="size-4" />}
            <span className="font-display text-[13px] font-black">{f.home.short}</span>
            <span className={`tabular min-w-[2.6rem] rounded-sm px-1 text-center font-display text-[13px] font-black ${isLive ? 'bg-alert-red text-paper' : done ? 'bg-paper text-ink' : 'text-paper/55'}`}>
              {isLive || done ? `${f.score[0] ?? 0}–${f.score[1] ?? 0}` : when(f.kickoff)}
            </span>
            <span className="font-display text-[13px] font-black">{f.away.short}</span>
            {crestUrl(f.away.code) && <img src={crestUrl(f.away.code)!} alt="" className="size-4" />}
            {isLive && <span className="pbp-live font-display text-[11px] font-black text-alert-red">{f.status === 'HALFTIME' ? 'HT' : f.minute != null ? minuteLabel(f.minute) : 'LIVE'}</span>}
            {done && <span className="text-[10px] font-bold text-paper/40">FT</span>}
            {n > 0 && <span className="rounded-full bg-broadcast-gold px-1.5 font-display text-[10.5px] font-black text-ink" title={`${n} of your eleven`}>{n}</span>}
          </>
        )
        const cls = `flex shrink-0 items-center gap-1.5 border-r border-white/8 px-3 transition-colors hover:bg-white/5 ${isLive ? 'bg-alert-red/10' : ''} ${n > 0 ? 'shadow-[inset_0_-2px_0_var(--broadcast-gold)]' : ''}`
        return f.match_id ? <Link key={f.fixture_id} to={`/match/${f.match_id}`} className={cls}>{body}</Link> : <div key={f.fixture_id} className={cls}>{body}</div>
      })}
    </div>
  )
}
