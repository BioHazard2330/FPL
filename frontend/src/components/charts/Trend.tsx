import { useId, useMemo } from 'react'
import { AreaClosed, Bar, Line, LinePath } from '@visx/shape'
import { curveMonotoneX, curveStepAfter } from '@visx/curve'
import { scaleBand, scaleLinear } from '@visx/scale'
import { ParentSize } from '@visx/responsive'
import { localPoint } from '@visx/event'
import { useTooltip, TooltipWithBounds } from '@visx/tooltip'
import { motion, useReducedMotion } from 'motion/react'

/** The app's own charts (visx, 2026-12-13; replaced ApexCharts). One look everywhere: a line drawn in on arrival with a
 * soft glow, a fade under it to the axis, three faint guide rules with tabular labels, a crosshair that snaps to the
 * nearest point with the dashboard's own tooltip card, and the latest value marked with a pulsing dot and a chip. */

export interface Point { x: number; label: string; y: number }

const MARGIN = { top: 18, right: 58, bottom: 26, left: 8 }

function nearest(points: Point[], xs: (p: Point) => number, mx: number): Point {
  let best = points[0]
  for (const p of points) if (Math.abs(xs(p) - mx) < Math.abs(xs(best) - mx)) best = p
  return best
}

function TrendInner({ width, height, points, color, step, reversed, format, name }: {
  width: number; height: number; points: Point[]; color: string; step?: boolean; reversed?: boolean
  format: (v: number) => string; name: string
}) {
  const id = useId().replace(/:/g, '')
  const reduce = useReducedMotion()
  const { showTooltip, hideTooltip, tooltipOpen, tooltipData, tooltipLeft = 0, tooltipTop = 0 } = useTooltip<Point>()
  const iw = Math.max(10, width - MARGIN.left - MARGIN.right)
  const ih = Math.max(10, height - MARGIN.top - MARGIN.bottom)
  const [lo, hi, dmin, dmax] = useMemo(() => {
    const ys = points.map((p) => p.y)
    const min = Math.min(...ys), max = Math.max(...ys)
    const pad = (max - min) * 0.12 || Math.abs(max) * 0.1 || 1
    // padding for breathing room, never below zero for counts and ranks
    return [min >= 0 ? Math.max(0, min - pad) : min - pad, max + pad, min, max]
  }, [points])
  const x = scaleLinear({ domain: [points[0].x, points[points.length - 1].x], range: [0, iw] })
  const y = scaleLinear({ domain: reversed ? [hi, lo] : [lo, hi], range: [ih, 0] })
  const xs = (p: Point) => x(p.x)
  const ys = (p: Point) => y(p.y)
  const curve = step ? curveStepAfter : curveMonotoneX
  const last = points[points.length - 1]
  // guide rules at the data's own low, middle and high, so every label is a real value
  const ticks = dmax === dmin ? [dmin] : [dmin, (dmin + dmax) / 2, dmax]
  const firstLabel = points[0].label, lastLabel = last.label
  return (
    <div className="relative">
      <svg width={width} height={height} className="overflow-visible">
        <defs>
          <linearGradient id={`fade-${id}`} x1="0" x2="0" y1={reversed ? '1' : '0'} y2={reversed ? '0' : '1'}>
            <stop offset="0%" stopColor={color} stopOpacity={0.38} />
            <stop offset="100%" stopColor={color} stopOpacity={0} />
          </linearGradient>
          <filter id={`glow-${id}`} x="-20%" y="-40%" width="140%" height="180%">
            <feGaussianBlur stdDeviation="3.5" result="b" />
            <feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
          </filter>
        </defs>
        <g transform={`translate(${MARGIN.left},${MARGIN.top})`}>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={0} x2={iw} y1={y(t)} y2={y(t)} stroke="currentColor" strokeOpacity={0.08} strokeDasharray="2 5" />
              <text x={iw + 10} y={y(t)} dy="0.32em" className="tabular fill-current text-[11px] font-semibold opacity-50">{format(t)}</text>
            </g>
          ))}
          <text x={0} y={ih + 18} className="tabular fill-current text-[11px] font-semibold opacity-45">{firstLabel}</text>
          <text x={iw} y={ih + 18} textAnchor="end" className="tabular fill-current text-[11px] font-semibold opacity-45">{lastLabel}</text>
          <motion.g initial={reduce ? false : { opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.9, delay: 0.25 }}>
            <AreaClosed data={points} x={xs} y={ys} yScale={y} curve={curve} fill={`url(#fade-${id})`}
              y0={() => (reversed ? 0 : ih)} />
          </motion.g>
          <LinePath data={points} x={xs} y={ys} curve={curve}>
            {({ path }) => (
              <motion.path d={path(points) ?? ''} fill="none" stroke={color} strokeWidth={2.6} strokeLinecap="round" strokeLinejoin="round"
                filter={`url(#glow-${id})`} initial={reduce ? false : { pathLength: 0 }} animate={{ pathLength: 1 }}
                transition={{ duration: 1.1, ease: [0.22, 1, 0.36, 1] }} />
            )}
          </LinePath>
          <circle cx={xs(last)} cy={ys(last)} r={10} fill={color} opacity={0.25} className="trend-pulse" />
          <circle cx={xs(last)} cy={ys(last)} r={4.5} fill={color} stroke="var(--void, #0b0f14)" strokeWidth={2} />
          {tooltipOpen && tooltipData && (
            <g pointerEvents="none">
              <Line from={{ x: xs(tooltipData), y: 0 }} to={{ x: xs(tooltipData), y: ih }} stroke="currentColor" strokeOpacity={0.35} strokeDasharray="3 3" />
              <circle cx={xs(tooltipData)} cy={ys(tooltipData)} r={6} fill={color} stroke="var(--void, #0b0f14)" strokeWidth={2.5} />
            </g>
          )}
          <rect width={iw} height={ih} fill="transparent"
            onPointerMove={(e) => {
              const pt = localPoint(e)
              if (!pt) return
              const d = nearest(points, xs, pt.x - MARGIN.left)
              showTooltip({ tooltipData: d, tooltipLeft: xs(d) + MARGIN.left, tooltipTop: ys(d) + MARGIN.top })
            }}
            onPointerLeave={hideTooltip} />
        </g>
      </svg>
      <span className="tabular pointer-events-none absolute rounded-md px-1.5 py-0.5 font-display text-[13px] font-black text-ink shadow-[0_6px_14px_-4px_rgba(0,0,0,0.6)]"
        style={{ left: xs(last) + MARGIN.left + 10, top: ys(last) + MARGIN.top - 11, background: color }}>{format(last.y)}</span>
      {tooltipOpen && tooltipData && (
        <TooltipWithBounds left={tooltipLeft} top={tooltipTop} unstyled applyPositionStyle
          className="pointer-events-none rounded-lg border border-white/10 bg-[#0d1218]/95 px-3 py-2 text-paper shadow-[0_18px_40px_-12px_rgba(0,0,0,0.9)] backdrop-blur">
          <div className="text-[10.5px] font-bold uppercase tracking-[0.14em] text-paper/50">{tooltipData.label} · {name}</div>
          <div className="tabular font-display text-[1.6rem] font-black leading-none" style={{ color }}>{format(tooltipData.y)}</div>
        </TooltipWithBounds>
      )}
    </div>
  )
}

export function Trend({ points, height = 240, color = 'var(--pitch-green)', step, reversed, format = (v) => `${Math.round(v)}`, name = '' }: {
  points: Point[]; height?: number; color?: string; step?: boolean; reversed?: boolean; format?: (v: number) => string; name?: string
}) {
  if (points.length < 2) return null
  return (
    <div style={{ height }}>
      <ParentSize debounceTime={60}>
        {({ width }) => (width > 0 ? <TrendInner width={width} height={height} points={points} color={color} step={step} reversed={reversed} format={format} name={name} /> : null)}
      </ParentSize>
    </div>
  )
}

/** Columns with the value on top, rising in one after another. */
export function Columns({ labels, values, height = 220, color = 'var(--broadcast-gold)', best = true }: {
  labels: string[]; values: number[]; height?: number; color?: string; best?: boolean
}) {
  const reduce = useReducedMotion()
  if (!values.length) return null
  const top = Math.max(...values, 1)
  return (
    <div style={{ height }}>
      <ParentSize debounceTime={60}>
        {({ width }) => {
          if (width <= 0) return null
          const ih = height - 44
          const x = scaleBand({ domain: labels, range: [0, width], padding: 0.28 })
          const y = scaleLinear({ domain: [0, top * 1.1], range: [ih, 0] })
          const max = Math.max(...values)
          return (
            <svg width={width} height={height}>
              <g transform="translate(0,22)">
                {labels.map((l, i) => {
                  const h = ih - y(values[i])
                  const hit = best && values[i] === max
                  return (
                    <g key={l}>
                      <motion.g initial={reduce ? false : { scaleY: 0 }} animate={{ scaleY: 1 }} style={{ originY: 1, transformBox: 'fill-box' }}
                        transition={{ type: 'spring', stiffness: 160, damping: 20, delay: i * 0.035 }}>
                        <Bar x={x(l)} y={ih - h} width={x.bandwidth()} height={Math.max(2, h)} rx={4}
                          fill={hit ? color : 'currentColor'} fillOpacity={hit ? 1 : 0.22} />
                      </motion.g>
                      <text x={(x(l) ?? 0) + x.bandwidth() / 2} y={ih - h - 7} textAnchor="middle"
                        className={`tabular text-[12px] font-black ${hit ? '' : 'fill-current opacity-70'}`} style={hit ? { fill: color } : undefined}>{values[i]}</text>
                      <text x={(x(l) ?? 0) + x.bandwidth() / 2} y={ih + 16} textAnchor="middle" className="tabular fill-current text-[10.5px] font-semibold opacity-45">{l}</text>
                    </g>
                  )
                })}
              </g>
            </svg>
          )
        }}
      </ParentSize>
    </div>
  )
}

/** Two teams' cumulative xG racing by minute, each chance a dot sized by its xG on that team's line (goals filled). */
export function XgRace({ home, away, shots, homeName, awayName, height = 260 }: {
  home: [number, number][]; away: [number, number][]; shots: { minute: number; xg: number; home: boolean; goal: boolean }[]
  homeName: string; awayName: string; height?: number
}) {
  const reduce = useReducedMotion()
  const H = 'var(--pitch-green)', A = 'var(--broadcast-blue)'
  return (
    <div style={{ height }}>
      <ParentSize debounceTime={60}>
        {({ width }) => {
          if (width <= 0) return null
          const m = { top: 14, right: 54, bottom: 24, left: 8 }
          const iw = width - m.left - m.right, ih = height - m.top - m.bottom
          const end = Math.max(90, ...home.map((p) => p[0]), ...away.map((p) => p[0]))
          const top = Math.max(0.5, ...home.map((p) => p[1]), ...away.map((p) => p[1])) * 1.12
          const x = scaleLinear({ domain: [0, end], range: [0, iw] })
          const y = scaleLinear({ domain: [0, top], range: [ih, 0] })
          const cum = (series: [number, number][], minute: number) => series.filter((p) => p[0] <= minute).pop()?.[1] ?? 0
          const line = (series: [number, number][], color: string, key: string) => (
            <LinePath key={key} data={series} x={(p) => x(p[0])} y={(p) => y(p[1])} curve={curveStepAfter}>
              {({ path }) => (
                <motion.path d={path(series) ?? ''} fill="none" stroke={color} strokeWidth={2.6} strokeLinejoin="round"
                  initial={reduce ? false : { pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: 1.2, ease: [0.22, 1, 0.36, 1] }} />
              )}
            </LinePath>
          )
          return (
            <svg width={width} height={height}>
              <g transform={`translate(${m.left},${m.top})`}>
                {[0, 0.5, 1].map((t) => (
                  <g key={t}>
                    <line x1={0} x2={iw} y1={y(top * t / 1.12)} y2={y(top * t / 1.12)} stroke="currentColor" strokeOpacity={0.08} strokeDasharray="2 5" />
                    <text x={iw + 10} y={y(top * t / 1.12)} dy="0.32em" className="tabular fill-current text-[11px] font-semibold opacity-50">{(top * t / 1.12).toFixed(1)}</text>
                  </g>
                ))}
                {[45, 90].map((mm) => <line key={mm} x1={x(mm)} x2={x(mm)} y1={0} y2={ih} stroke="currentColor" strokeOpacity={0.12} />)}
                {[0, 45, 90].map((mm) => <text key={mm} x={x(mm)} y={ih + 17} textAnchor="middle" className="tabular fill-current text-[11px] font-semibold opacity-45">{mm}'</text>)}
                {line(home, H, 'h')}{line(away, A, 'a')}
                {shots.map((s, i) => {
                  const series = s.home ? home : away
                  const color = s.home ? H : A
                  return (
                    <motion.circle key={i} cx={x(s.minute)} cy={y(cum(series, s.minute))} r={3 + Math.sqrt(s.xg) * 14}
                      fill={s.goal ? color : 'var(--void, #0b0f14)'} fillOpacity={s.goal ? 0.95 : 0.6} stroke={color} strokeWidth={s.goal ? 0 : 1.6}
                      initial={reduce ? false : { scale: 0 }} animate={{ scale: 1 }} style={{ transformBox: 'fill-box', transformOrigin: 'center' }}
                      transition={{ type: 'spring', stiffness: 260, damping: 18, delay: 0.4 + (s.minute / end) * 0.9 }}>
                      <title>{`${s.minute}' ${s.home ? homeName : awayName} ${s.xg.toFixed(2)} xG${s.goal ? ' · goal' : ''}`}</title>
                    </motion.circle>
                  )
                })}
                <text x={iw + 10} y={y(home[home.length - 1][1])} dy="0.32em" className="tabular font-display text-[13px] font-black" style={{ fill: H }}>{homeName}</text>
                <text x={iw + 10} y={y(away[away.length - 1][1]) + (Math.abs(home[home.length - 1][1] - away[away.length - 1][1]) < top * 0.08 ? 14 : 0)} dy="0.32em"
                  className="tabular font-display text-[13px] font-black" style={{ fill: A }}>{awayName}</text>
              </g>
            </svg>
          )
        }}
      </ParentSize>
    </div>
  )
}
