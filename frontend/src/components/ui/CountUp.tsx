import { useEffect, useRef, useState } from 'react'

/** A figure that runs up to its value when it arrives and rolls to each new value after, keeping whatever surrounds
 * the number ("£104.2m", "535k", "+1.9 pts", "1st"). Text with no number, or reduced motion, is shown as it is. */
const NUM = /-?\d[\d,]*(?:\.\d+)?/

function parse(text: string) {
  const m = text.match(NUM)
  if (!m || m.index === undefined) return null
  const raw = m[0]
  const value = Number(raw.replace(/,/g, ''))
  if (!Number.isFinite(value)) return null
  const decimals = raw.includes('.') ? raw.split('.')[1].length : 0
  return { pre: text.slice(0, m.index), post: text.slice(m.index + raw.length), value, decimals, commas: raw.includes(',') }
}

function fmt(v: number, decimals: number, commas: boolean) {
  return commas ? v.toLocaleString(undefined, { minimumFractionDigits: decimals, maximumFractionDigits: decimals }) : v.toFixed(decimals)
}

export function CountUp({ value, ms = 900 }: { value: string | number; ms?: number }) {
  const text = String(value)
  const p = parse(text)
  const [shown, setShown] = useState(() => (p ? 0 : NaN))
  const from = useRef(0)
  useEffect(() => {
    if (!p) return
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { setShown(p.value); return }
    const start = performance.now()
    const a = from.current
    const b = p.value
    let raf = 0
    const step = (t: number) => {
      const k = Math.min(1, (t - start) / ms)
      const e = 1 - Math.pow(1 - k, 4)
      setShown(a + (b - a) * e)
      if (k < 1) raf = requestAnimationFrame(step)
      else from.current = b
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text])
  if (!p) return <>{text}</>
  return <>{p.pre}{fmt(Number.isNaN(shown) ? p.value : shown, p.decimals, p.commas)}{p.post}</>
}
