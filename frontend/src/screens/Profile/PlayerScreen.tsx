import { Fragment } from 'react'
import { Note } from '@/components/ui/Info'
import { ScoutingReport } from '@/components/football/ScoutingReport'
import { FootballRead } from '@/components/football/FootballRead'
import { GodsEye } from '@/components/football/GodsEye'
import { PlayerVerdict } from '@/components/verdict/PlayerVerdict'
import { Link, useParams } from 'react-router-dom'
import Chart from 'react-apexcharts'
import { Masthead } from '@/components/shell/Masthead'
import { clubColors } from '@/lib/clubs'
import { AtmosphereTint } from '@/components/shell/Atmosphere'
import { FixtureRun, RunPressure } from '@/components/football/FixtureRun'
import { Skel, SkelMasthead, SkelTable, ScreenError } from '@/components/shell/ScreenStates'
import { CHART_COLORS, areaFade, baseChart, lastPoint } from '@/lib/chartTheme'
import { crestUrl, fetchPlayerProfile } from '@/lib/api'
import { HeroPhoto } from '@/components/ui/HeroPhoto'
import { ProjectionBand } from '@/components/shell/ProjectionBand'
import { StoriesRail } from '@/components/shell/StoriesRail'
import { PlayerShots } from '@/components/football/PlayerShots'
import { XgRace } from '@/components/football/XgRace'
import { MarketPulse } from '@/components/football/MarketPulse'
import { useFetch } from '@/lib/useFetch'
import type { PlayerMatchRow } from '@/lib/types'

const STATUS_LABEL: Record<string, { label: string; fill: string }> = {
  a: { label: 'Available', fill: 'bg-pitch-green text-pitch-green-ink' },
  d: { label: 'Doubtful', fill: 'bg-broadcast-gold text-broadcast-gold-ink' },
  i: { label: 'Injured', fill: 'bg-alert-red text-alert-red-ink' },
  s: { label: 'Suspended', fill: 'bg-alert-red text-alert-red-ink' },
  u: { label: 'Unavailable', fill: 'bg-alert-red text-alert-red-ink' },
}

function shortDate(iso: string | null) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return `${d.getDate()} ${d.toLocaleString([], { month: 'short' })}`
}

/** A real returns cell: a goal and an assist are the two things that make a
 * football match matter, so they get colour and weight, and a blank is a
 * blank rather than a zero shouting for attention. */
function Returns({ m }: { m: PlayerMatchRow }) {
  if (!m.goals && !m.assists) return <span className="text-text-faint">&mdash;</span>
  return (
    <span className="flex gap-2 font-bold">
      {m.goals ? <span className="text-pitch-green">{m.goals}G</span> : null}
      {m.assists ? <span className="text-broadcast-gold">{m.assists}A</span> : null}
    </span>
  )
}

export function PlayerScreen() {
  const { id } = useParams()
  const state = useFetch(() => fetchPlayerProfile(Number(id)), [id], 60000)

  if (state.status === 'loading') {
    return (
      <div className="animate-pulse pb-16">
        <SkelMasthead />
        <div className="flex gap-8 border-b border-divider px-10 py-8">
          <Skel className="h-32 w-32" />
          <div className="flex-1 space-y-3">
            <Skel className="h-10 w-72" />
            <Skel className="h-4 w-48" />
            <Skel className="h-6 w-full max-w-md" />
          </div>
        </div>
        <div className="px-10 py-8"><SkelTable rows={10} cols={9} /></div>
      </div>
    )
  }
  if (state.status === 'error') {
    return (
      <ScreenError
        title="Player unavailable"
        description="No profile could be fetched for this player. If the id does not exist the backend returns a real 404 rather than an empty profile."
        message={state.error.message}
      />
    )
  }

  const p = state.data
  const pl = p.player
  const crest = crestUrl(pl.team_code)
  const status = STATUS_LABEL[pl.status ?? 'a']

  const totals = p.season

  return (
    <div className="data-in pb-16">
      <AtmosphereTint color={clubColors(pl.team_code).accent} />
      <Masthead
        edition="Player File"
        title={pl.full_name}
        right={<Link to={`/club/${pl.team_id}`} className="text-broadcast-blue hover:underline">{pl.team_name}</Link>}
      />

      {/* THE FILE HEAD - kit at real scale, identity, and the one thing that
          changes whether any of the rest matters: availability. */}
      <div
        className="relative min-h-[23rem] overflow-hidden"
        style={{ background: `linear-gradient(120deg, ${clubColors(pl.team_code).primary} 0%, color-mix(in srgb, ${clubColors(pl.team_code).primary} 72%, #17130e) 100%)` }}
      >
        <div className="absolute inset-0 opacity-35 [background-image:radial-gradient(rgba(23,19,14,0.6)_1px,transparent_1.5px)] [background-size:6px_6px]" />
        {crest && <img src={crest} alt="" className="absolute -left-16 -top-16 size-[26rem] opacity-[0.16] mix-blend-multiply" />}
        <div className="absolute inset-y-0 right-0 w-3" style={{ background: clubColors(pl.team_code).accent }} />
        <HeroPhoto
          code={pl.photo_code}
          teamCode={pl.team_code}
          isGkp={pl.position === 'GKP'}
          className="absolute bottom-0 right-[18%] h-[23rem] w-[23rem] drop-shadow-[10px_10px_0_rgba(23,19,14,0.35)]"
        />
        <div className="relative flex min-h-[23rem] flex-col justify-end px-10 pb-8 pt-8">
          <div className="flex flex-wrap items-center gap-2">
            <Link to={`/club/${pl.team_id}`} className="bg-ink px-2 py-1 text-[12px] font-bold uppercase tracking-[0.14em] text-paper hover:bg-spot hover:text-ink">
              {pl.team_name}
            </Link>
            <span className="bg-paper px-2 py-1 text-[12px] font-bold uppercase tracking-[0.14em] text-ink">{pl.position}</span>
            {pl.is_mine && <span className="rotate-[-3deg] bg-broadcast-gold px-2 py-1 text-[12px] font-black uppercase tracking-[0.14em] text-broadcast-gold-ink shadow-[3px_3px_0_var(--ink)]">In my squad</span>}
            <Link to={`/compare?a=${pl.player_id}`} className="border-2 border-ink bg-paper px-2 py-0.5 text-[12px] font-bold uppercase tracking-[0.14em] text-ink hover:bg-spot">Compare</Link>
            {!pl.is_mine && (
              <Link to={`/war-room?getme=${pl.player_id}`} className="border-2 border-ink bg-spot px-2 py-0.5 text-[12px] font-black uppercase tracking-[0.14em] text-ink shadow-[3px_3px_0_var(--ink)] hover:bg-paper">Get me him</Link>
            )}
          </div>
          <div className="mt-3 max-w-[60%] font-display text-[6.5rem] font-black uppercase leading-[0.8] text-paper [text-shadow:6px_6px_0_var(--ink)]">{pl.name}</div>
          <div className="mt-4 flex flex-wrap items-center gap-3">
            {pl.price_m !== null && (
              <span className="bg-paper px-3 py-1 font-display text-3xl font-black tabular text-ink shadow-[4px_4px_0_var(--ink)]">£{pl.price_m.toFixed(1)}m</span>
            )}
            {status && <span className={`px-2 py-1 text-[12px] font-bold uppercase tracking-wide ${status.fill}`}>{status.label}</span>}
            {(p.top10k ?? []).length > 0 && (() => {
              const t = (p.top10k ?? [])[(p.top10k ?? []).length - 1]
              return (
                <span className="flex items-baseline gap-2 border-2 border-ink bg-ink px-3 py-1 text-paper shadow-[4px_4px_0_var(--spot)]" title={`Top-10k sample, GW${t.event}: owned by ${Math.round(t.owned * 100)}%, captained by ${Math.round(t.captained * 100)}%, effective ownership ${t.eo.toFixed(2)}`}>
                  <span className="text-[11px] font-bold uppercase tracking-[0.12em] text-paper/70">top 10k</span>
                  <span className="tabular font-display text-2xl font-black">{Math.round(t.owned * 100)}%</span>
                  {t.captained >= 0.01 && <span className="tabular text-[12px] text-paper/80">· {Math.round(t.captained * 100)}% (C)</span>}
                  <span className="tabular text-[12px] text-paper/80">· EO {t.eo.toFixed(2)}</span>
                </span>
              )
            })()}
          </div>
          {pl.news && <p className="voice mt-3 max-w-xl text-[19px] text-paper">{pl.news}</p>}
          <div className="absolute right-6 top-6 flex flex-col items-end gap-2 bg-paper p-3 shadow-[4px_4px_0_var(--ink)]">
            <FixtureRun fixtures={p.fixtures} max={5} showEvent />
            <RunPressure fixtures={p.fixtures} max={5} />
          </div>
        </div>
      </div>

      {/* SEASON TOTALS - real recorded totals, never a projection. */}
      {totals && (
        <div className="grid grid-cols-2 gap-px border-b border-divider bg-divider sm:grid-cols-4 lg:grid-cols-7">
          {(
            [
              ['Points', totals.total_points],
              ['Minutes', totals.minutes],
              ['Goals', totals.goals_scored],
              ['Assists', totals.assists],
              ['Bonus', totals.bonus],
              ['xG', totals.expected_goals],
              ['xA', totals.expected_assists],
            ] as const
          ).map(([label, value]) => (
            <div key={label} className="bg-void px-5 py-4">
              <div className="text-[12px] font-bold text-text-faint">{label}</div>
              <div className="tabular mt-1 font-display text-2xl font-bold text-text">
                {value === null || value === undefined ? '—' : typeof value === 'number' ? value : value}
              </div>
            </div>
          ))}
        </div>
      )}

      <ProjectionBand playerId={pl.player_id} />

      <PlayerVerdict playerId={pl.player_id} />

      <GodsEye playerId={pl.player_id} />

      {p.football_read && <FootballRead r={p.football_read} />}

      {p.scouting && <ScoutingReport r={p.scouting} name={pl.name} />}

      {/* WHERE HE SHOOTS - his season on the Atlas pitch, over the league. */}
      <div className="border-b border-divider px-10 py-8">
        <div className="mb-4 flex flex-wrap items-baseline gap-3">
          <h2 className="font-display text-2xl font-bold text-text">Where he shoots</h2>
          <span className="text-[13px] text-text-faint">every shot FotMob recorded for him this season · dot area is xG · filled only for a goal</span>
        </div>
        <PlayerShots playerId={pl.player_id} name={pl.name} teamShort={pl.team_short} shots={p.shots} mine={pl.is_mine} />
      </div>

      {/* THE RACE - cumulative goals against cumulative xG, every match on record. */}
      {p.career.length > 1 && (
        <div className="border-b border-divider px-10 py-8">
          <div className="mb-4 flex flex-wrap items-baseline gap-3">
            <h2 className="font-display text-2xl font-bold text-text">The race</h2>
            <span className="text-[13px] text-text-faint">what his chances were worth against what he made of them, every match this database holds</span>
          </div>
          <XgRace career={p.career} thisSeason={p.match_log[0]?.season ?? null} />
        </div>
      )}

      {/* THE MARKET - the crowd's read on him. */}
      {(p.ownership.length > 1 || p.momentum.length > 1) && (
        <div className="border-b border-divider px-10 py-8">
          <div className="mb-4 flex flex-wrap items-baseline gap-3">
            <h2 className="font-display text-2xl font-bold text-text">The market</h2>
            <span className="text-[13px] text-text-faint">ownership as it moved, and the transfer counters each gameweek, as sampled</span>
          </div>
          <MarketPulse ownership={p.ownership} momentum={p.momentum} deadlines={p.deadlines} />
        </div>
      )}

      {/* THE MATCH LOG - the football. 57,200 real per-match rows have been in
          this database all season and the app had never rendered one of them;
          every rate it showed was a season aggregate. */}
      <div className="px-10 py-8">
        <div className="mb-3 flex flex-wrap items-baseline gap-3">
          <span className="text-[13px] font-bold text-text-faint">Match log</span>
          <span className="text-[13px] text-text-faint">real per-match record, most recent first</span>
        </div>
        {p.match_log.length === 0 ? (
          <p className="max-w-2xl text-sm text-text-muted">
            No per-match record has been resolved for this player yet. That is a real gap in the underlying match data,
            not an empty season &mdash; their season totals above are unaffected.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[44rem] text-left text-sm">
              <caption className="sr-only">Per-match record</caption>
              <thead>
                <tr className="border-b border-divider text-[12px] text-text-faint">
                  <th scope="col" className="py-2 pr-4 font-bold">Date</th>
                  <th scope="col" className="py-2 pr-4 font-bold">Returns</th>
                  <th scope="col" className="tabular py-2 pr-4 text-right font-bold">Min</th>
                  <th scope="col" className="tabular py-2 pr-4 text-right font-bold">Shots</th>
                  <th scope="col" className="tabular py-2 pr-4 text-right font-bold text-pitch-green">xG</th>
                  <th scope="col" className="tabular py-2 pr-4 text-right font-bold text-broadcast-gold">xA</th>
                  <th scope="col" className="tabular py-2 pr-4 text-right font-bold">KP</th>
                  <th scope="col" className="py-2 text-right font-bold">Cards</th>
                </tr>
              </thead>
              <tbody>
                {p.match_log.map((m, i) => {
                  // The log runs back past the start of this season. Saying
                  // so is the difference between "three quiet games" and
                  // "three games, then last season" - without the divider a
                  // reader would treat a May fixture as recent form.
                  const newSeason = i > 0 && m.season !== p.match_log[i - 1].season
                  return (
                    <Fragment key={i}>
                    {newSeason && (
                      <tr className="border-b border-divider">
                        <td colSpan={8} className="bg-panel py-1.5 text-[12px] font-bold text-text-faint">
                          {m.season} season
                        </td>
                      </tr>
                    )}
                  <tr className={`border-b border-divider ${m.goals || m.assists ? 'bg-panel' : ''}`}>
                    <th scope="row" className="py-2 pr-4 text-left font-bold text-text">{shortDate(m.match_date)}</th>
                    <td className="py-2 pr-4"><Returns m={m} /></td>
                    <td className="tabular py-2 pr-4 text-right text-text-muted">{m.minutes ?? '—'}</td>
                    <td className="tabular py-2 pr-4 text-right text-text-muted">{m.shots ?? '—'}</td>
                    <td className="tabular py-2 pr-4 text-right text-text">{m.xg !== null ? m.xg.toFixed(2) : '—'}</td>
                    <td className="tabular py-2 pr-4 text-right text-text">{m.xa !== null ? m.xa.toFixed(2) : '—'}</td>
                    <td className="tabular py-2 pr-4 text-right text-text-muted">{m.key_passes ?? '—'}</td>
                    <td className="py-2 text-right">
                      {m.red_cards ? <span className="inline-block h-3 w-2 bg-alert-red" title="Red card" /> : null}
                      {m.yellow_cards ? <span className="ml-1 inline-block h-3 w-2 bg-broadcast-gold" title="Yellow card" /> : null}
                      {!m.red_cards && !m.yellow_cards ? <span className="text-text-faint">&mdash;</span> : null}
                    </td>
                  </tr>
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <StoriesRail stories={p.stories} subject={pl.name} />

      {(p.analyst ?? []).length > 0 && (
        <div className="border-t border-divider px-10 py-8">
          <div className="mb-1 text-[13px] font-bold text-text-faint">What the analyst saw</div>
          <Note>Measured from each match&rsquo;s shots, goals and substitutions. Where a finding rests on a signal, the tag says whether that signal carries to the next match.</Note>
          <div className="space-y-5">
            {(p.analyst ?? []).map((m) => (
              <div key={m.match_id}>
                <Link to={`/match/${m.match_id}`} className="text-[12px] font-bold text-text-muted hover:text-pitch-green">
                  {m.home} {m.score[0]}-{m.score[1]} {m.away}
                </Link>
                <div className="mt-1.5 space-y-px bg-divider">
                  {m.findings.map((f, i) => (
                    <div key={i} className={`tone bg-panel px-4 py-2.5 ${f.fpl_direction === 'POSITIVE' ? 'border-pitch-green' : f.fpl_direction === 'NEGATIVE' ? 'border-alert-red' : f.fpl_direction === 'WATCH' ? 'border-broadcast-gold' : 'border-divider'}`}>
                      <p className="text-sm text-text">{f.observed}</p>
                      {f.inferred && <p className="mt-0.5 text-[13px] text-text-muted">{f.inferred}</p>}
                      {f.reliability && (
                        <p className="mt-1 text-[12px] text-text-faint">
                          <span className="font-bold">{f.reliability.verdict}</span> · {f.reliability.label}
                          {f.reliability.r !== null ? ` (r ${f.reliability.r >= 0 ? '+' : ''}${f.reliability.r.toFixed(2)})` : ''} · {f.confidence} confidence
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* PRICE - the FPL market's own read on this player over time. */}
      {p.price_history.length > 1 && (
        <div className="border-t border-divider px-10 py-8">
          <div className="mb-3 text-[13px] font-bold text-text-faint">Price</div>
          <Chart
            type="area"
            height={180}
            options={baseChart({
              chart: { type: 'area' },
              fill: areaFade(0.3),
              colors: [CHART_COLORS.secondary],
              stroke: { width: 3, curve: 'stepline' },
              annotations: lastPoint(
                shortDate(p.price_history[p.price_history.length - 1].valid_from),
                p.price_history[p.price_history.length - 1].price_m,
                CHART_COLORS.secondary,
                `£${p.price_history[p.price_history.length - 1].price_m.toFixed(1)}m`,
              ),
              xaxis: { categories: p.price_history.map((r) => shortDate(r.valid_from)), labels: { style: { cssClass: 'tabular' } } },
              yaxis: { labels: { formatter: (v: number) => `£${v.toFixed(1)}m`, style: { cssClass: 'tabular' } } },
            })}
            series={[{ name: 'Price', data: p.price_history.map((r) => r.price_m) }]}
          />
        </div>
      )}
    </div>
  )
}
