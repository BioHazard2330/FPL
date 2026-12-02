import { useLocation } from 'react-router-dom'
import { SCREEN_QUESTION } from '@/lib/screens'
import { CountUp } from '@/components/ui/CountUp'

export interface LeadStat { label: string; value: React.ReactNode; sub?: React.ReactNode; tone?: 'good' | 'bad' | 'spot' }

interface MastheadProps {
  /** Kept so existing call sites compile. */
  edition?: string
  title?: string
  right?: React.ReactNode
  /** The screen's own lead figures, shown as a row of big numbers under its question. */
  stats?: LeadStat[]
}

const TONE: Record<string, string> = { good: 'text-[#3ddc84]', bad: 'text-[#ff6b55]', spot: 'text-spot' }

/** A screen's opening, set on the floodlit canvas (2026-12-02): the kicker, the question the screen answers in the
 * display face at stadium size, the coverage line as a glass chip, and the screen's lead figures as a scoreboard. */
export function Masthead({ right, stats }: MastheadProps) {
  const seg = useLocation().pathname.split('/')[1] ?? ''
  const q = SCREEN_QUESTION[seg]
  if (!q && !right && !stats?.length) return null
  return (
    <div className="bare masthead space-y-5 pt-2">
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
        {q && (
          <div className="min-w-0 max-w-[62rem]">
            <div className="flex items-center gap-2.5 text-[12px] font-black uppercase tracking-[0.24em] text-spot">
              <span className="inline-block h-[3px] w-8 bg-spot shadow-[0_0_12px_var(--spot)]" />{q.kicker}
            </div>
            <div className="masthead-q mt-2 font-display text-[clamp(2.1rem,3.6vw,3.6rem)] font-black uppercase leading-[0.9] text-paper">{q.question}</div>
          </div>
        )}
        {right && <div className="tabular shrink-0 rounded-md bg-white/[0.07] px-3 py-1.5 text-[12.5px] text-paper/75 ring-1 ring-white/12 backdrop-blur">{right}</div>}
      </div>
      {stats && stats.length > 0 && (
        <div className="scoreboard grid overflow-hidden rounded-lg ring-1 ring-white/12" style={{ gridTemplateColumns: `repeat(${stats.length}, minmax(0, 1fr))` }}>
          {stats.map((s, i) => (
            <div key={i} className={`relative min-w-0 px-5 py-4 ${i === 0 ? 'bg-spot text-ink' : 'border-l border-white/10 bg-[#141915]/85 text-paper backdrop-blur'}`}>
              <div className={`text-[10.5px] font-bold uppercase tracking-[0.18em] ${i === 0 ? 'text-ink/65' : 'text-paper/45'}`}>{s.label}</div>
              <div className={`tabular mt-1.5 truncate font-display text-[clamp(1.8rem,2.6vw,2.8rem)] font-black leading-none ${i === 0 ? 'text-ink' : s.tone ? TONE[s.tone] : 'text-paper'}`}>{typeof s.value === 'string' || typeof s.value === 'number' ? <CountUp value={s.value} /> : s.value}</div>
              {s.sub && <div className={`mt-1.5 truncate text-[12px] ${i === 0 ? 'text-ink/70' : 'text-paper/55'}`}>{s.sub}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
