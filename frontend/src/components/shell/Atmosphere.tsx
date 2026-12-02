import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'

/** THE ATMOSPHERE: what hangs in the floodlights. A fixed canvas behind every screen draws dust and drizzle drifting
 * through the two beams from the stands, each mote brightest where the cone is, and now and then a slow sweep of light
 * across the stand. The ground takes the colour of whoever is on screen (`setAtmosphere`, a club's kit). Thirty
 * frames a second at most, stopped while the tab is hidden, off for reduced motion. */

let tint: string | null = null
const tintListeners = new Set<() => void>()
export function setAtmosphere(color: string | null) {
  tint = color
  document.documentElement.style.setProperty('--atmo', color ?? 'transparent')
  document.documentElement.toggleAttribute('data-atmo', !!color)
  for (const l of tintListeners) l()
}

interface Mote { x: number; y: number; r: number; vx: number; vy: number; a: number; tw: number; side: 0 | 1 }

export function Atmosphere() {
  const ref = useRef<HTMLCanvasElement>(null)
  const { pathname } = useLocation()

  useEffect(() => {
    if (!/^\/(player|club|match)\//.test(pathname)) setAtmosphere(null)
  }, [pathname])

  useEffect(() => {
    const canvas = ref.current
    if (!canvas) return
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    let w = 0
    let h = 0
    let dpr = 1
    const resize = () => {
      dpr = Math.min(window.devicePixelRatio || 1, 1.5)
      w = canvas.clientWidth
      h = canvas.clientHeight
      canvas.width = w * dpr
      canvas.height = h * dpr
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    }
    resize()
    window.addEventListener('resize', resize)
    const motes: Mote[] = Array.from({ length: 110 }, (_, i) => ({
      x: Math.random(), y: Math.random(), r: 0.5 + Math.random() * 1.6,
      vx: (Math.random() - 0.5) * 0.00012, vy: 0.00008 + Math.random() * 0.00022,
      a: 0.25 + Math.random() * 0.6, tw: Math.random() * Math.PI * 2, side: (i % 2) as 0 | 1,
    }))
    // How much of the floodlight a point sits in: the beams fall from the top corners toward the middle.
    const beam = (x: number, y: number, side: 0 | 1) => {
      const ox = side === 0 ? -0.04 : 1.04
      const dx = x - ox
      const dy = y + 0.08
      const ang = Math.atan2(dy, side === 0 ? dx : -dx)
      const centre = 0.95
      const spread = 0.32
      const inBeam = Math.max(0, 1 - Math.abs(ang - centre) / spread)
      return inBeam * Math.max(0, 1 - y * 0.85)
    }
    let raf = 0
    let last = 0
    let sweep = -1
    let nextSweep = performance.now() + 6000 + Math.random() * 8000
    const frame = (t: number) => {
      raf = requestAnimationFrame(frame)
      if (document.hidden || t - last < 33) return
      const dt = Math.min(64, t - last)
      last = t
      ctx.clearRect(0, 0, w, h)
      for (const m of motes) {
        m.x += m.vx * dt
        m.y += m.vy * dt
        m.tw += dt * 0.002
        if (m.y > 1.02) { m.y = -0.02; m.x = Math.random() }
        if (m.x < -0.02) m.x = 1.02
        if (m.x > 1.02) m.x = -0.02
        const lit = Math.max(beam(m.x, m.y, 0), beam(m.x, m.y, 1))
        if (lit < 0.04) continue
        const alpha = m.a * lit * (0.65 + 0.35 * Math.sin(m.tw))
        ctx.beginPath()
        ctx.fillStyle = `rgba(255, 246, 222, ${alpha.toFixed(3)})`
        ctx.arc(m.x * w, m.y * h, m.r, 0, Math.PI * 2)
        ctx.fill()
      }
      if (sweep < 0 && t > nextSweep) sweep = 0
      if (sweep >= 0) {
        sweep += dt / 5200
        const x = (-0.3 + sweep * 1.6) * w
        const g = ctx.createLinearGradient(x - 220, 0, x + 220, 0)
        const peak = Math.sin(Math.min(1, sweep) * Math.PI) * 0.05
        g.addColorStop(0, 'rgba(255,246,222,0)')
        g.addColorStop(0.5, `rgba(255,246,222,${peak.toFixed(3)})`)
        g.addColorStop(1, 'rgba(255,246,222,0)')
        ctx.fillStyle = g
        ctx.fillRect(0, 0, w, h * 0.55)
        if (sweep >= 1) { sweep = -1; nextSweep = t + 9000 + Math.random() * 12000 }
      }
    }
    raf = requestAnimationFrame(frame)
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('resize', resize)
    }
  }, [])

  return <canvas ref={ref} aria-hidden="true" className="pointer-events-none fixed inset-0 z-0 h-full w-full" />
}

/** Sets the ground's colour for as long as the calling screen is on show. */
export function useAtmosphere(color: string | null | undefined) {
  useEffect(() => {
    setAtmosphere(color ?? null)
    return () => setAtmosphere(null)
  }, [color])
}

export const currentAtmosphere = () => tint

export function AtmosphereTint({ color }: { color: string | null | undefined }) {
  useAtmosphere(color)
  return null
}
