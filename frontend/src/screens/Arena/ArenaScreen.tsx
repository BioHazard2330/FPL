import { minuteLabel } from '@/lib/minute'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { disposeStadium, figure, spots, stadiumRenderer, stadiumScene } from '@/components/command/Stadium3D'
import { getJson, playerPhotoUrl } from '@/lib/api'
import { EffectComposer } from 'three/examples/jsm/postprocessing/EffectComposer.js'
import { RenderPass } from 'three/examples/jsm/postprocessing/RenderPass.js'
import { UnrealBloomPass } from 'three/examples/jsm/postprocessing/UnrealBloomPass.js'
import { OutputPass } from 'three/examples/jsm/postprocessing/OutputPass.js'
import { clubColors } from '@/lib/clubs'
import { formatCountdown, useCountdown } from '@/lib/clock'
import { useLive, useWire, type WireItem } from '@/lib/liveStore'
import { useFetch } from '@/lib/useFetch'
import { useCrowd } from '@/lib/crowd'
import type { LiveSnapshot } from '@/lib/types'

/** THE ARENA (2026-12-02, the manager: "3D stuff that immerses me ... not an ordinary site with data").
 *
 * A full-screen night match you stand inside, fed by the live stream. Your eleven stand where the formation puts them,
 * each under a plate that carries his live points (his projection until he kicks off), ringed red while his match is
 * on and dimmed once it is over, the armband in a turning gold ring. A jumbotron over the north stand shows your
 * gameweek, live rank, the armband and the next kickoff; the LED boards scroll the gameweek's scores. The crowd's
 * camera flashes thicken while football is being played. When one of your starters scores, fireworks go up from where
 * he stands, he jumps, the camera swoops to him and the big screen says so. The camera tours on its own until you take
 * it (drag to orbit, scroll to zoom); click a player to open his file. Everything shown is the live snapshot's. */

interface Fx { fixture_id: number; status: string; minute: number | null; score: [number | null, number | null]; home: { short: string }; away: { short: string }; kickoff: string }

const LIVE = new Set(['LIVE', 'HALFTIME', 'IN_PLAY', 'FIRST_HALF', 'SECOND_HALF'])

function roundRect(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  g.beginPath()
  g.moveTo(x + r, y)
  g.arcTo(x + w, y, x + w, y + h, r)
  g.arcTo(x + w, y + h, x, y + h, r)
  g.arcTo(x, y + h, x, y, r)
  g.arcTo(x, y, x + w, y, r)
  g.closePath()
}

/** A broadcast lower third: dark glass with a club-colour edge, the name, and the figure in its own lit box. */
function livePlate(name: string, value: string, sub: string, captain: boolean, state: string, club: string): THREE.CanvasTexture {
  const c = document.createElement('canvas')
  c.width = 1024
  c.height = 256
  const g = c.getContext('2d')!
  g.shadowColor = 'rgba(0,0,0,0.6)'
  g.shadowBlur = 24
  g.shadowOffsetY = 8
  roundRect(g, 24, 40, 976, 168, 26)
  const bg = g.createLinearGradient(0, 40, 0, 208)
  bg.addColorStop(0, 'rgba(22,26,32,0.94)')
  bg.addColorStop(1, 'rgba(8,10,14,0.94)')
  g.fillStyle = bg
  g.fill()
  g.shadowColor = 'transparent'
  g.save()
  roundRect(g, 24, 40, 976, 168, 26)
  g.clip()
  g.fillStyle = club
  g.fillRect(24, 40, 22, 168)
  const box = state === 'live' ? ['#ff5a3c', '#c41f0e'] : state === 'played' ? ['#2f3846', '#1c222b'] : captain ? ['#ffcf3a', '#c98a00'] : ['#24a35a', '#0b6e37']
  const bx = g.createLinearGradient(0, 40, 0, 208)
  bx.addColorStop(0, box[0])
  bx.addColorStop(1, box[1])
  g.fillStyle = bx
  g.fillRect(720, 40, 280, 168)
  g.fillStyle = 'rgba(255,255,255,0.10)'
  g.fillRect(24, 40, 976, 4)
  g.restore()
  g.textBaseline = 'middle'
  g.fillStyle = '#f6f0e2'
  g.font = '900 104px "Big Shoulders Display", Impact, sans-serif'
  g.fillText(name.toUpperCase().slice(0, 13), 76, 128)
  if (captain) {
    g.fillStyle = '#ffcf3a'
    g.beginPath(); g.arc(660, 124, 34, 0, Math.PI * 2); g.fill()
    g.fillStyle = '#17130e'
    g.font = '900 52px "Big Shoulders Display", Impact, sans-serif'
    g.textAlign = 'center'
    g.fillText('C', 660, 128)
  }
  g.textAlign = 'center'
  g.fillStyle = captain && state === 'yet_to_play' ? '#17130e' : '#ffffff'
  g.font = '900 120px "Big Shoulders Display", Impact, sans-serif'
  g.fillText(value, 860, 116)
  g.font = '800 30px "IBM Plex Sans", sans-serif'
  g.globalAlpha = 0.8
  g.fillText(sub, 860, 182)
  g.globalAlpha = 1
  const t = new THREE.CanvasTexture(c)
  t.colorSpace = THREE.SRGBColorSpace
  t.anisotropy = 8
  return t
}

function drawLed(canvas: HTMLCanvasElement, items: string[]) {
  const g = canvas.getContext('2d')!
  g.fillStyle = '#05070b'
  g.fillRect(0, 0, canvas.width, canvas.height)
  g.font = '900 44px "Big Shoulders Display", Impact, sans-serif'
  g.textBaseline = 'middle'
  let x = 16
  for (let i = 0; x < canvas.width; i++) {
    const part = items[i % Math.max(1, items.length)] ?? ''
    g.fillStyle = i % 2 ? '#ff4614' : '#f6f0e2'
    g.fillText(part.toUpperCase(), x, 34)
    x += g.measureText(part.toUpperCase()).width + 70
    if (!items.length) break
  }
}

interface Jumbo { title: string; big: string; lines: string[]; goal: string | null }

function drawJumbo(canvas: HTMLCanvasElement, j: Jumbo, t: number) {
  const g = canvas.getContext('2d')!
  const W = canvas.width
  const H = canvas.height
  g.fillStyle = '#04060a'
  g.fillRect(0, 0, W, H)
  if (j.goal) {
    const flash = Math.floor(t / 280) % 2 === 0
    g.fillStyle = flash ? '#ff4614' : '#17130e'
    g.fillRect(0, 0, W, H)
    g.fillStyle = flash ? '#17130e' : '#ff4614'
    g.textAlign = 'center'
    g.textBaseline = 'middle'
    g.font = '900 220px "Big Shoulders Display", Impact, sans-serif'
    g.fillText('GOAL!', W / 2, H * 0.42)
    g.font = '900 110px "Big Shoulders Display", Impact, sans-serif'
    g.fillText(j.goal.toUpperCase(), W / 2, H * 0.78)
    return
  }
  g.fillStyle = '#ff4614'
  g.fillRect(0, 0, W, 70)
  g.fillStyle = '#17130e'
  g.textBaseline = 'middle'
  g.textAlign = 'left'
  g.font = '900 48px "Big Shoulders Display", Impact, sans-serif'
  g.fillText(j.title.toUpperCase(), 30, 37)
  g.fillStyle = '#f6f0e2'
  g.textAlign = 'center'
  g.font = '900 230px "Big Shoulders Display", Impact, sans-serif'
  g.fillText(j.big, W * 0.3, H * 0.56)
  g.textAlign = 'left'
  j.lines.forEach((l, i) => {
    g.fillStyle = i === 0 ? '#f6f0e2' : 'rgba(246,240,226,0.72)'
    g.font = `900 ${i === 0 ? 60 : 46}px "Big Shoulders Display", Impact, sans-serif`
    g.fillText(l.toUpperCase(), W * 0.56, 150 + i * 72)
  })
  // scanlines
  g.fillStyle = 'rgba(0,0,0,0.18)'
  for (let y = 0; y < H; y += 4) g.fillRect(0, y, W, 1)
}

interface Burst { pts: THREE.Points; vel: Float32Array; life: number }

export function ArenaScreen() {
  const mount = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  const { snapshot, connected } = useLive()
  const fixtures = useFetch(() => getJson<{ event: number | null; fixtures: Fx[] }>('/api/gwfixtures'), [snapshot?.generated_at ?? ''], 30000)
  const countdown = useCountdown(
    (snapshot?.upcoming ?? []).filter((u) => u.players.length && new Date(u.kickoff_time).getTime() > Date.now())
      .sort((a, b) => a.kickoff_time.localeCompare(b.kickoff_time))[0]?.kickoff_time ?? null,
  )
  const data = useRef<{ snap: LiveSnapshot | null; fixtures: Fx[]; countdown: string | null }>({ snap: null, fixtures: [], countdown: null })
  data.current = { snap: snapshot, fixtures: fixtures.status === 'ready' ? fixtures.data.fixtures : [], countdown: countdown && !countdown.expired ? formatCountdown(countdown) : null }
  const goalQueue = useRef<{ pid: number; name: string }[]>([])
  const [tour, setTour] = useState(true)
  const tourRef = useRef(true)
  tourRef.current = tour
  const [status, setStatus] = useState('Floodlights warming up')
  const crowd = useCrowd(snapshot?.match_events ?? [], snapshot?.squad?.find((s) => s.is_captain)?.player_id ?? null)

  const onWire = useCallback((w: WireItem) => {
    if (w.channel !== 'match_event' || w.kind !== 'Goal') return
    const s = data.current.snap?.squad?.find((x) => (w.player_id != null && x.player_id === w.player_id) || x.web_name === w.name)
    if (s && s.slot === 'starting') goalQueue.current.push({ pid: s.player_id, name: s.web_name })
  }, [])
  useWire(onWire)

  const starting = (snapshot?.squad ?? []).filter((s) => s.slot === 'starting')
  const squadKey = starting.map((s) => s.player_id).join(',')

  useEffect(() => {
    const el = mount.current
    if (!el || !starting.length) return
    const w = el.clientWidth
    const h = el.clientHeight
    const renderer = stadiumRenderer(el, w, h)
    const { scene, ledTex } = stadiumScene(['The Arena'])
    const ledCanvas = ledTex.image as HTMLCanvasElement
    const camera = new THREE.PerspectiveCamera(38, w / h, 0.5, 900)
    renderer.toneMappingExposure = 1.02

    // The night: a sky that fades from the glow over the stands to black, haze, and the crowd as fine points of light.
    const sky = document.createElement('canvas')
    sky.width = 16
    sky.height = 512
    const sg = sky.getContext('2d')!
    const grad = sg.createLinearGradient(0, 0, 0, 512)
    grad.addColorStop(0, '#020306')
    grad.addColorStop(0.55, '#0a1020')
    grad.addColorStop(0.78, '#1a2238')
    grad.addColorStop(1, '#0c0f16')
    sg.fillStyle = grad
    sg.fillRect(0, 0, 16, 512)
    const skyTex = new THREE.CanvasTexture(sky)
    skyTex.colorSpace = THREE.SRGBColorSpace
    scene.background = skyTex
    scene.fog = new THREE.FogExp2('#0b1018', 0.0042)
    scene.traverse((o) => {
      if ((o as THREE.Points).isPoints) {
        const m = (o as THREE.Points).material as THREE.PointsMaterial
        m.size = 0.42
        m.sizeAttenuation = true
      }
    })

    // Floodlight beams: a soft cone of light from each tower to the pitch, seen through the haze.
    const beams: THREE.Mesh[] = []
    const beamTex = (() => {
      const c = document.createElement('canvas')
      c.width = 4
      c.height = 256
      const g2 = c.getContext('2d')!
      const gr = g2.createLinearGradient(0, 0, 0, 256)
      gr.addColorStop(0, 'rgba(255,246,220,1)')
      gr.addColorStop(1, 'rgba(255,246,220,0)')
      g2.fillStyle = gr
      g2.fillRect(0, 0, 4, 256)
      const t = new THREE.CanvasTexture(c)
      return t
    })()
    ;[[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(([sx, sz], i) => {
      const top = new THREE.Vector3(sx * (34 + 22), 47, sz * (52.5 + 22))
      const aim = new THREE.Vector3(sx * 8, 0, sz * 12)
      const len = top.distanceTo(aim)
      const cone = new THREE.Mesh(new THREE.ConeGeometry(20, len, 64, 1, true), new THREE.MeshBasicMaterial({
        map: beamTex, color: '#fff3dc', transparent: true, opacity: 0.06, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.DoubleSide, fog: false,
      }))
      cone.userData.phase = i
      cone.position.copy(top.clone().lerp(aim, 0.5))
      cone.lookAt(aim)
      cone.rotateX(-Math.PI / 2)
      scene.add(cone)
      beams.push(cone)
    })

    // Bloom: the floodlights, LED boards, rings and fireworks glow the way they do on television.
    const composer = new EffectComposer(renderer)
    composer.setPixelRatio(Math.min(window.devicePixelRatio, 1.5))
    composer.setSize(w, h)
    composer.addPass(new RenderPass(scene, camera))
    composer.addPass(new UnrealBloomPass(new THREE.Vector2(w, h), 0.42, 0.55, 0.9))
    composer.addPass(new OutputPass())

    // The jumbotron over the north stand.
    const jumboCanvas = document.createElement('canvas')
    jumboCanvas.width = 1600
    jumboCanvas.height = 600
    const jumboTex = new THREE.CanvasTexture(jumboCanvas)
    jumboTex.colorSpace = THREE.SRGBColorSpace
    const jumbo = new THREE.Mesh(new THREE.PlaneGeometry(64, 24), new THREE.MeshBasicMaterial({ map: jumboTex, toneMapped: false }))
    jumbo.position.set(0, 34, -92)
    const frame = new THREE.Mesh(new THREE.BoxGeometry(67, 27, 1.5), new THREE.MeshStandardMaterial({ color: '#111318', metalness: 0.6, roughness: 0.4 }))
    frame.position.set(0, 34, -93)
    const mast = new THREE.Mesh(new THREE.BoxGeometry(2, 22, 2), new THREE.MeshStandardMaterial({ color: '#2a2e36' }))
    mast.position.set(0, 12, -93)
    scene.add(frame, jumbo, mast)
    const glow = new THREE.PointLight('#ff4614', 0, 80)
    glow.position.set(0, 30, -80)
    scene.add(glow)

    // A photo is cut at the chest; fade its lower edge into the turf so he stands in the light rather than floats.
    const fadeMap = (() => {
      const c = document.createElement('canvas')
      c.width = 4
      c.height = 256
      const g3 = c.getContext('2d')!
      const gr = g3.createLinearGradient(0, 0, 0, 256)
      gr.addColorStop(0, '#ffffff')
      gr.addColorStop(0.72, '#ffffff')
      gr.addColorStop(1, '#000000')
      g3.fillStyle = gr
      g3.fillRect(0, 0, 4, 256)
      return new THREE.CanvasTexture(c)
    })()

    // Players, their plates and rings.
    const at = spots(starting.map((s) => ({ player_id: s.player_id, name: s.web_name, position: s.position, team_code: s.team_code ?? null, xp: s.xp ?? 0, captain: s.is_captain, vice: s.is_vice })))
    const figs = new Map<number, THREE.Group>()
    const plates = new Map<number, { sprite: THREE.Sprite; key: string }>()
    const rings = new Map<number, THREE.Mesh>()
    const clickable: THREE.Object3D[] = []
    for (const s of starting) {
      const p = at.get(s.player_id)
      if (!p) continue
      const club = clubColors(s.team_code)
      // The player himself, as the broadcast stands him on the pitch: his cut-out on a billboard that always faces the
      // camera, a club-colour glow at his feet. The modelled figure stays only until the photo arrives.
      const holder = new THREE.Group()
      holder.position.set(p[0], 0, p[1])
      const fig = figure(club.primary, club.accent, s.position === 'GKP')
      fig.rotation.y = Math.PI
      holder.add(fig)
      if (s.photo_code) {
        const photo = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, opacity: 0, alphaMap: fadeMap }))
        photo.center.set(0.5, 0.02)
        photo.scale.set(7.6, 7.6, 1)
        holder.add(photo)
        new THREE.TextureLoader().load(`/img?u=${encodeURIComponent(playerPhotoUrl(s.photo_code, 'hero'))}`, (tex) => {
          tex.colorSpace = THREE.SRGBColorSpace
          photo.material.map = tex
          photo.material.opacity = 1
          photo.material.needsUpdate = true
          fig.visible = false
        })
      }
      const halo = new THREE.Mesh(new THREE.CircleGeometry(3.2, 40), new THREE.MeshBasicMaterial({ color: club.accent, transparent: true, opacity: 0.22, blending: THREE.AdditiveBlending, depthWrite: false }))
      halo.rotation.x = -Math.PI / 2
      halo.position.y = 0.05
      holder.add(halo)
      holder.traverse((o) => { o.userData.player_id = s.player_id })
      clickable.push(holder)
      scene.add(holder)
      figs.set(s.player_id, holder)
      const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ depthTest: false }))
      sprite.scale.set(10.5, 2.63, 1)
      sprite.position.set(p[0], 0.4, p[1] + 2.2)
      sprite.center.set(0.5, 1)
      sprite.renderOrder = 10
      scene.add(sprite)
      plates.set(s.player_id, { sprite, key: '' })
      const ring = new THREE.Mesh(new THREE.TorusGeometry(2.4, 0.2, 8, 48), new THREE.MeshStandardMaterial({ color: '#ffffff', emissive: '#ffffff', emissiveIntensity: 0.6 }))
      ring.rotation.x = Math.PI / 2
      ring.position.set(p[0], 0.15, p[1])
      scene.add(ring)
      rings.set(s.player_id, ring)
    }

    // Camera flashes in the crowd.
    const FLASH = 260
    const flashPos = new Float32Array(FLASH * 3).fill(-999)
    const flashLife = new Float32Array(FLASH)
    const flashGeo = new THREE.BufferGeometry()
    flashGeo.setAttribute('position', new THREE.BufferAttribute(flashPos, 3))
    const flashes = new THREE.Points(flashGeo, new THREE.PointsMaterial({ color: '#ffffff', size: 1.4, transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending, depthWrite: false }))
    scene.add(flashes)
    const standPoint = () => {
      const side = Math.floor(Math.random() * 4)
      const along = (Math.random() - 0.5)
      const back = Math.random()
      const yy = 2 + back * 11
      if (side < 2) return [along * 95, yy, (side ? 1 : -1) * (68 + back * 18)]
      return [(side === 2 ? 1 : -1) * (50 + back * 18), yy, along * 130]
    }

    // Fireworks.
    const bursts: Burst[] = []
    const fire = (x: number, z: number, color: string) => {
      const n = 420
      const pos = new Float32Array(n * 3)
      const vel = new Float32Array(n * 3)
      for (let i = 0; i < n; i++) {
        pos[i * 3] = x; pos[i * 3 + 1] = 3; pos[i * 3 + 2] = z
        const th = Math.random() * Math.PI * 2
        const ph = Math.random() * Math.PI * 0.5
        const sp = 0.35 + Math.random() * 0.55
        vel[i * 3] = Math.cos(th) * Math.sin(ph) * sp
        vel[i * 3 + 1] = Math.cos(ph) * sp * 1.6 + 0.4
        vel[i * 3 + 2] = Math.sin(th) * Math.sin(ph) * sp
      }
      const geo = new THREE.BufferGeometry()
      geo.setAttribute('position', new THREE.BufferAttribute(pos, 3))
      const pts = new THREE.Points(geo, new THREE.PointsMaterial({ color, size: 0.9, transparent: true, opacity: 1, blending: THREE.AdditiveBlending, depthWrite: false }))
      scene.add(pts)
      bursts.push({ pts, vel, life: 1 })
    }

    // Live shots: every new shot in a match your players are in flies across this pitch as the poller sees it, from
    // where it was struck to where it crossed the line, coloured by what became of it.
    const SHOT_TONE: Record<string, string> = { Goal: '#ffc400', AttemptSaved: '#4f8bff', Post: '#ffffff', Miss: '#8a8f98' }
    let seenShots: Set<string> | null = null
    const flights: { ball: THREE.Mesh; trail: THREE.Mesh; curve: THREE.QuadraticBezierCurve3; t0: number; total: number }[] = []
    const launchShots = (snap: LiveSnapshot | null, now: number) => {
      const matches = (snap?.active_matches ?? []).filter((m) => m.is_squad_match)
      const keys: string[] = []
      for (const m of matches) m.shots.forEach((s, i) => keys.push(`${m.match_id}:${i}:${s.minute}`))
      if (seenShots === null) { seenShots = new Set(keys); return }
      const fresh = keys.filter((k) => !seenShots!.has(k))
      if (!fresh.length) return
      // A catch-up after a gap animates only the last six; the rest are marked seen.
      for (const k of fresh.slice(0, -6)) seenShots.add(k)
      for (const m of matches) {
        m.shots.forEach((s, i) => {
          const key = `${m.match_id}:${i}:${s.minute}`
          if (seenShots!.has(key) || s.x == null || s.y == null) return
          seenShots!.add(key)
          const side = s.team_id === m.home_team_id ? 'home' : 'away'
          const px = side === 'home' ? s.x : 105 - s.x
          const py = side === 'home' ? s.y : 68 - s.y
          const start = new THREE.Vector3(py - 34, 0.3, -(px - 52.5))
          const goalZ = side === 'home' ? -52.5 : 52.5
          const gy = s.goal_crossed_y
          const ex = gy != null ? (side === 'home' ? gy : 68 - gy) - 34 : start.x
          const end = new THREE.Vector3(ex, s.goal_crossed_z != null ? Math.max(0.2, s.goal_crossed_z) : 0.3, goalZ)
          const mid = start.clone().lerp(end, 0.5)
          mid.y = 0.6 + start.distanceTo(end) * 0.05 + end.y * 0.6
          const curve = new THREE.QuadraticBezierCurve3(start, mid, end)
          const tone = SHOT_TONE[s.outcome ?? 'Miss'] ?? SHOT_TONE.Miss
          const trail = new THREE.Mesh(new THREE.TubeGeometry(curve, 40, 0.12 + Math.sqrt(s.xg ?? 0.05) * 0.5, 8, false),
            new THREE.MeshStandardMaterial({ color: tone, emissive: tone, emissiveIntensity: 1.2, transparent: true, opacity: 0.9 }))
          trail.geometry.setDrawRange(0, 0)
          const ball = new THREE.Mesh(new THREE.SphereGeometry(0.7, 16, 12), new THREE.MeshStandardMaterial({ color: '#ffffff', emissive: tone, emissiveIntensity: 1.5 }))
          ball.position.copy(start)
          scene.add(trail, ball)
          flights.push({ ball, trail, curve, t0: now + flights.length * 500, total: trail.geometry.index!.count })
          if (s.outcome === 'Goal') fire(end.x, end.z, tone)
        })
      }
    }

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.maxPolarAngle = Math.PI * 0.47
    controls.minDistance = 18
    controls.maxDistance = 220
    controls.target.set(0, 2, 6)
    let userUntil = 0
    controls.addEventListener('start', () => { userUntil = performance.now() + 20000 })

    const shots = [
      { pos: new THREE.Vector3(0, 36, 96), look: new THREE.Vector3(0, 0, 8) },
      { pos: new THREE.Vector3(-64, 24, 18), look: new THREE.Vector3(4, 0, 6) },
      { pos: new THREE.Vector3(10, 6, 62), look: new THREE.Vector3(0, 3, 30) },
      { pos: new THREE.Vector3(52, 28, -52), look: new THREE.Vector3(-4, 0, 8) },
      { pos: new THREE.Vector3(0, 120, 2), look: new THREE.Vector3(0, 0, 0) },
    ]
    camera.position.copy(shots[0].pos)
    controls.target.copy(shots[0].look)
    camera.lookAt(controls.target)
    let shot = 0
    let shotAt = performance.now()
    let swoop: { pid: number; until: number; name: string } | null = null
    let goalUntil = 0
    let goalName: string | null = null

    const ray = new THREE.Raycaster()
    const mouse = new THREE.Vector2()
    let downAt = 0
    const onDown = () => { downAt = performance.now() }
    const onUp = (e: PointerEvent) => {
      if (performance.now() - downAt > 250) return
      const r = renderer.domElement.getBoundingClientRect()
      mouse.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1)
      ray.setFromCamera(mouse, camera)
      const hit = ray.intersectObjects(clickable, true)[0]
      if (hit?.object.userData.player_id) navigate(`/player/${hit.object.userData.player_id}`)
    }
    renderer.domElement.addEventListener('pointerdown', onDown)
    renderer.domElement.addEventListener('pointerup', onUp)

    let raf = 0
    let last = performance.now()
    let jumboAt = 0
    let ledKey = ''
    const goalColors = ['#ff4614', '#e8a800', '#f6f0e2', '#3ddc84', '#4a8fe0']
    setStatus('')

    const tick = (now: number) => {
      raf = requestAnimationFrame(tick)
      if (document.hidden) return
      const dt = Math.min(64, now - last)
      last = now
      const d = data.current
      const snap = d.snap
      const byPlayer = new Map((snap?.points?.by_player ?? []).map((x) => [x.player_id, x]))
      const anyLive = (snap?.active_matches ?? []).length > 0

      // Goals from the stream.
      const g = goalQueue.current.shift()
      if (g) {
        const f = figs.get(g.pid)
        if (f) {
          const s = snap?.squad?.find((x) => x.player_id === g.pid)
          const col = clubColors(s?.team_code ?? null)
          for (let k = 0; k < 4; k++) window.setTimeout(() => fire(f.position.x + (Math.random() - 0.5) * 8, f.position.z + (Math.random() - 0.5) * 8, k % 2 ? col.accent : goalColors[k % goalColors.length]), k * 380)
          swoop = { pid: g.pid, until: now + 6500, name: g.name }
          goalUntil = now + 6500
          goalName = g.name
        }
      }

      // Plates and rings follow the snapshot.
      for (const s of snap?.squad ?? []) {
        const pl = plates.get(s.player_id)
        const ring = rings.get(s.player_id)
        const fig = figs.get(s.player_id)
        if (!pl || !ring || !fig) continue
        const lp = byPlayer.get(s.player_id)
        const state = lp?.play_state ?? 'yet_to_play'
        const pts = lp && state !== 'yet_to_play' ? lp.points * lp.multiplier : null
        const value = pts !== null ? String(pts) : (s.xp ?? 0).toFixed(1)
        const sub = state === 'live' ? 'LIVE' : state === 'played' ? 'FT' : 'xP'
        const key = `${value}|${sub}|${s.is_captain}`
        if (key !== pl.key) {
          const old = pl.sprite.material.map
          pl.sprite.material.map = livePlate(s.web_name, value, sub, s.is_captain, state, clubColors(s.team_code).accent)
          pl.sprite.material.needsUpdate = true
          old?.dispose()
          pl.key = key
        }
        const mat = ring.material as THREE.MeshStandardMaterial
        const color = s.is_captain ? '#e8a800' : state === 'live' ? '#ff3b26' : state === 'played' ? '#556070' : s.is_vice ? '#cfcfcf' : '#2a7a44'
        mat.color.set(color)
        mat.emissive.set(color)
        mat.emissiveIntensity = state === 'live' ? 0.9 + Math.sin(now / 180) * 0.6 : s.is_captain ? 1.1 : 0.35
        ring.scale.setScalar(state === 'live' ? 1 + Math.sin(now / 260) * 0.08 : 1)
        ring.rotation.z = now / 900
        const celebrating = swoop && swoop.pid === s.player_id && now < swoop.until
        fig.position.y = celebrating ? Math.abs(Math.sin(now / 160)) * 2.2 : state === 'live' ? Math.abs(Math.sin(now / 420 + s.player_id)) * 0.25 : 0
        fig.rotation.y = celebrating ? now / 140 : 0
      }

      // Crowd flashes: more while football is on, a storm after a goal.
      const rate = now < goalUntil ? 0.5 : anyLive ? 0.08 : 0.025
      for (let i = 0; i < FLASH; i++) {
        if (flashLife[i] > 0) {
          flashLife[i] -= dt
          if (flashLife[i] <= 0) flashPos[i * 3 + 1] = -999
        } else if (Math.random() < rate * (dt / 33) * 0.08) {
          const [x, y, z] = standPoint()
          flashPos[i * 3] = x; flashPos[i * 3 + 1] = y; flashPos[i * 3 + 2] = z
          flashLife[i] = 60 + Math.random() * 90
        }
      }
      flashGeo.attributes.position.needsUpdate = true

      // Live shots in flight; trails fade over ten seconds.
      launchShots(snap, now)
      for (let i = flights.length - 1; i >= 0; i--) {
        const f = flights[i]
        const k = (now - f.t0) / 1100
        if (k < 0) continue
        const t = Math.min(1, k)
        f.ball.position.copy(f.curve.getPoint(t))
        f.trail.geometry.setDrawRange(0, Math.floor(f.total * t))
        if (k > 1) {
          const fade = Math.max(0, 1 - (k - 1) / 9)
          ;(f.trail.material as THREE.MeshStandardMaterial).opacity = 0.9 * fade
          f.ball.visible = k < 1.6
          if (fade <= 0) {
            scene.remove(f.ball, f.trail)
            f.ball.geometry.dispose(); f.trail.geometry.dispose()
            ;(f.ball.material as THREE.Material).dispose(); (f.trail.material as THREE.Material).dispose()
            flights.splice(i, 1)
          }
        }
      }

      // Fireworks.
      for (let b = bursts.length - 1; b >= 0; b--) {
        const bu = bursts[b]
        const pos = bu.pts.geometry.attributes.position.array as Float32Array
        for (let i = 0; i < pos.length; i += 3) {
          pos[i] += bu.vel[i] * dt * 0.06
          pos[i + 1] += bu.vel[i + 1] * dt * 0.06
          pos[i + 2] += bu.vel[i + 2] * dt * 0.06
          bu.vel[i + 1] -= 0.0009 * dt
        }
        bu.pts.geometry.attributes.position.needsUpdate = true
        bu.life -= dt / 2600
        ;(bu.pts.material as THREE.PointsMaterial).opacity = Math.max(0, bu.life)
        if (bu.life <= 0) { scene.remove(bu.pts); bu.pts.geometry.dispose(); (bu.pts.material as THREE.Material).dispose(); bursts.splice(b, 1) }
      }

      // The big screen, four times a second.
      if (now - jumboAt > 250) {
        jumboAt = now
        const kicked = snap?.points && (snap.points.played > 0 || snap.points.live > 0)
        const projected = (snap?.squad ?? []).filter((s) => s.slot === 'starting').reduce((t, s) => t + (s.xp ?? 0) * (s.is_captain ? 2 : 1), 0)
        const cap = snap?.squad?.find((s) => s.is_captain)
        const rank = snap?.rank?.estimated_rank
        drawJumbo(jumboCanvas, {
          title: `GW${snap?.event ?? ''} · ${anyLive ? 'live' : kicked ? 'points' : 'projected'}`,
          big: kicked ? String(snap!.points!.points) : projected.toFixed(0),
          lines: [
            rank ? `Rank ${rank.toLocaleString()}` : 'Rank –',
            `Armband ${cap?.web_name ?? '–'}`,
            snap?.points ? `${snap.points.played} done · ${snap.points.live} on · ${snap.points.yet_to_play} to play` : '',
            d.countdown ? `Next kickoff ${d.countdown}` : anyLive ? 'Football is on' : '',
          ].filter(Boolean),
          goal: now < goalUntil ? goalName : null,
        }, now)
        jumboTex.needsUpdate = true
        glow.intensity = now < goalUntil ? 2400 : 0
        const items = d.fixtures.map((f) => {
          const live = LIVE.has(f.status)
          const done = f.status === 'FULL_TIME' || f.status === 'FINISHED'
          return live || done
            ? `${f.home.short} ${f.score[0] ?? 0}-${f.score[1] ?? 0} ${f.away.short}${live ? ` ${minuteLabel(f.minute)}` : ' FT'}`
            : `${f.home.short} v ${f.away.short} ${new Date(f.kickoff).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}`
        })
        const key = items.join('|')
        if (key && key !== ledKey) { drawLed(ledCanvas, items); ledTex.needsUpdate = true; ledKey = key }
      }
      ledTex.offset.x = (now / 14000) % 1

      // Camera: swoop to a scorer, else the tour, else the user's hands.
      if (swoop && now < swoop.until) {
        const f = figs.get(swoop.pid)!
        const target = new THREE.Vector3(f.position.x, 3, f.position.z)
        const want = new THREE.Vector3(f.position.x + 14, 8, f.position.z + 18)
        camera.position.lerp(want, 0.05)
        controls.target.lerp(target, 0.08)
        camera.lookAt(controls.target)
      } else if (tourRef.current && now > userUntil) {
        if (now - shotAt > 9000) { shot = (shot + 1) % shots.length; shotAt = now }
        const s = shots[shot]
        const drift = new THREE.Vector3(Math.sin(now / 5000) * 6, 0, Math.cos(now / 6000) * 4)
        camera.position.lerp(s.pos.clone().add(drift), Math.min(1, 0.0012 * dt))
        controls.target.lerp(s.look, Math.min(1, 0.002 * dt))
        camera.lookAt(controls.target)
      } else {
        controls.update()
      }
      for (const b of beams) (b.material as THREE.MeshBasicMaterial).opacity = (anyLive ? 0.032 : 0.022) + Math.sin(now / 1700 + (b.userData.phase as number)) * 0.006
      composer.render()
    }
    raf = requestAnimationFrame(tick)

    const onResize = () => {
      const W = el.clientWidth
      const H = el.clientHeight
      renderer.setSize(W, H)
      composer.setSize(W, H)
      camera.aspect = W / H
      camera.updateProjectionMatrix()
    }
    window.addEventListener('resize', onResize)
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('resize', onResize)
      renderer.domElement.removeEventListener('pointerdown', onDown)
      renderer.domElement.removeEventListener('pointerup', onUp)
      controls.dispose()
      composer.dispose()
      disposeStadium(renderer, scene)
      el.removeChild(renderer.domElement)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [squadKey])

  const pts = snapshot?.points
  const kicked = pts && (pts.played > 0 || pts.live > 0)
  return (
    <div className="fixed inset-0 bg-[#0a0d14] text-paper">
      <div ref={mount} className="absolute inset-0" />
      <div className="pointer-events-none absolute inset-x-0 top-0 flex items-start justify-between p-5">
        <div className="pointer-events-auto rounded-xl bg-black/45 px-5 py-3 ring-1 ring-white/10 backdrop-blur">
          <div className="flex items-center gap-2 text-[11px] font-bold uppercase tracking-[0.2em] text-spot">
            <span className={`size-2 rounded-full ${connected ? 'bg-[#3ddc84] shadow-[0_0_10px_#3ddc84]' : 'bg-broadcast-gold'}`} />The Arena · GW{snapshot?.event ?? ''}
          </div>
          <div className="mt-1 flex items-baseline gap-3">
            <span className="tabular font-display text-5xl font-black leading-none">{kicked ? pts!.points : '–'}</span>
            <span className="text-[13px] text-paper/60">{kicked ? 'points so far' : 'nothing kicked off yet'}{snapshot?.rank?.estimated_rank ? ` · rank ${snapshot.rank.estimated_rank.toLocaleString()}` : ''}</span>
          </div>
        </div>
        <div className="pointer-events-auto flex gap-2">
          <button type="button" onClick={() => setTour((t) => !t)} className={`rounded-md px-3 py-1.5 font-display text-[13px] font-black uppercase ring-1 ring-white/15 ${tour ? 'bg-spot text-ink' : 'bg-black/45 text-paper backdrop-blur'}`}>{tour ? 'Camera tour on' : 'Camera tour off'}</button>
          <button type="button" onClick={crowd.toggle} title="A synthesised crowd: a murmur, and a roar when one of your players scores or assists" className={`rounded-md px-3 py-1.5 font-display text-[13px] font-black uppercase ring-1 ring-white/15 ${crowd.on ? 'bg-spot text-ink' : 'bg-black/45 text-paper backdrop-blur'}`}>{crowd.on ? 'Crowd on' : 'Crowd off'}</button>
          <button type="button" onClick={() => document.documentElement.requestFullscreen?.()} className="rounded-md bg-black/45 px-3 py-1.5 font-display text-[13px] font-black uppercase text-paper ring-1 ring-white/15 backdrop-blur hover:bg-white/10">Full screen</button>
          <Link to="/live" className="rounded-md bg-paper px-3 py-1.5 font-display text-[13px] font-black uppercase text-ink hover:bg-spot">Leave the arena</Link>
        </div>
      </div>
      <div className="pointer-events-none absolute inset-x-0 bottom-0 p-5 text-center text-[12px] text-paper/45">
        {status || 'Drag to look around · scroll to zoom · click a player for his file · goals from your starters set the place off'}
      </div>
    </div>
  )
}
