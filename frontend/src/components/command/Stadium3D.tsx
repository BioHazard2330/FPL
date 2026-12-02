import { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { clubColors } from '@/lib/clubs'

/** THE STADIUM - the eleven under floodlights, in three dimensions. A night match: a mown pitch with its markings, four
 * floodlight towers casting shadows, stands lit by the crowd, and the eleven in their clubs' colours where the formation
 * puts them, each with a name plate carrying his projection; the captain stands in a turning gold ring. The camera flies
 * in from above the stand, then drifts; drag to orbit, scroll to zoom, click a player to open his file. */

export interface StadiumPlayer { player_id: number; name: string; position: string; team_code: number | null; xp: number; captain: boolean; vice: boolean; photo_code?: number | null }

const LENGTH = 105
const WIDTH = 68
const DEPTH: Record<string, number> = { GKP: 46, DEF: 30, MID: 8, FWD: -18 }
const SCALE = 2.6

function pitchTexture(): THREE.CanvasTexture {
  const c = document.createElement('canvas')
  c.width = 2048
  c.height = 1328
  const g = c.getContext('2d')!
  const bands = 18
  for (let i = 0; i < bands; i++) {
    g.fillStyle = i % 2 ? '#2f7d3a' : '#378a43'
    g.fillRect(0, (i * c.height) / bands, c.width, c.height / bands + 1)
  }
  const sx = c.width / WIDTH, sy = c.height / LENGTH
  g.strokeStyle = 'rgba(255,255,255,0.92)'
  g.lineWidth = 7
  const rect = (x: number, y: number, w: number, h: number) => g.strokeRect(x * sx, y * sy, w * sx, h * sy)
  rect(1, 1, WIDTH - 2, LENGTH - 2)
  g.beginPath(); g.moveTo(sx, (LENGTH / 2) * sy); g.lineTo((WIDTH - 1) * sx, (LENGTH / 2) * sy); g.stroke()
  g.beginPath(); g.ellipse((WIDTH / 2) * sx, (LENGTH / 2) * sy, 9.15 * sx, 9.15 * sy, 0, 0, Math.PI * 2); g.stroke()
  for (const top of [true, false]) {
    const y0 = top ? 1 : LENGTH - 1
    const dir = top ? 1 : -1
    rect((WIDTH - 40.3) / 2, top ? 1 : LENGTH - 1 - 16.5, 40.3, 16.5)
    rect((WIDTH - 18.3) / 2, top ? 1 : LENGTH - 1 - 5.5, 18.3, 5.5)
    const a = Math.acos(5.5 / 9.15)
    g.beginPath(); g.ellipse((WIDTH / 2) * sx, (y0 + dir * 11) * sy, 9.15 * sx, 9.15 * sy, 0, top ? Math.PI / 2 - a : 1.5 * Math.PI - a, top ? Math.PI / 2 + a : 1.5 * Math.PI + a); g.stroke()
    g.beginPath(); g.ellipse((WIDTH / 2) * sx, (y0 + dir * 11) * sy, 0.25 * sx, 0.25 * sy, 0, 0, Math.PI * 2); g.fillStyle = 'rgba(255,255,255,0.92)'; g.fill()
  }
  const t = new THREE.CanvasTexture(c)
  t.anisotropy = 8
  t.colorSpace = THREE.SRGBColorSpace
  return t
}

export function plate(name: string, xp: number, captain: boolean): THREE.Sprite {
  const c = document.createElement('canvas')
  c.width = 512
  c.height = 128
  const g = c.getContext('2d')!
  g.fillStyle = '#17130e'
  g.fillRect(0, 16, 380, 96)
  g.fillStyle = '#0b7d40'
  g.fillRect(380, 16, 132, 96)
  if (captain) { g.fillStyle = '#e8a800'; g.fillRect(0, 16, 14, 96) }
  g.fillStyle = '#f6f0e2'
  g.font = '900 54px "Big Shoulders Display", Impact, sans-serif'
  g.textBaseline = 'middle'
  g.fillText(name.toUpperCase().slice(0, 13), captain ? 30 : 20, 66)
  g.font = '900 58px "Big Shoulders Display", Impact, sans-serif'
  g.fillText(xp.toFixed(1), 396, 66)
  const tex = new THREE.CanvasTexture(c)
  tex.colorSpace = THREE.SRGBColorSpace
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, depthTest: false }))
  s.scale.set(12, 3, 1)
  s.renderOrder = 10
  return s
}

export function figure(primary: string, accent: string, keeper: boolean): THREE.Group {
  const g = new THREE.Group()
  const shirt = new THREE.MeshStandardMaterial({ color: keeper ? '#d1ff3c' : primary, roughness: 0.55 })
  const shorts = new THREE.MeshStandardMaterial({ color: accent, roughness: 0.6 })
  const skin = new THREE.MeshStandardMaterial({ color: '#c99a73', roughness: 0.7 })
  const boot = new THREE.MeshStandardMaterial({ color: '#111111', roughness: 0.4 })
  const torso = new THREE.Mesh(new THREE.CapsuleGeometry(0.28, 0.55, 6, 12), shirt)
  torso.position.y = 1.25
  const hips = new THREE.Mesh(new THREE.CylinderGeometry(0.27, 0.25, 0.3, 12), shorts)
  hips.position.y = 0.82
  const head = new THREE.Mesh(new THREE.SphereGeometry(0.17, 16, 12), skin)
  head.position.y = 1.78
  for (const side of [-1, 1]) {
    const leg = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.08, 0.7, 8), skin)
    leg.position.set(0.12 * side, 0.38, 0)
    const shoe = new THREE.Mesh(new THREE.BoxGeometry(0.12, 0.08, 0.26), boot)
    shoe.position.set(0.12 * side, 0.04, 0.05)
    const arm = new THREE.Mesh(new THREE.CapsuleGeometry(0.07, 0.45, 4, 8), shirt)
    arm.position.set(0.36 * side, 1.25, 0)
    arm.rotation.z = side * 0.18
    g.add(leg, shoe, arm)
  }
  g.add(torso, hips, head)
  g.traverse((o) => { if ((o as THREE.Mesh).isMesh) { o.castShadow = true } })
  g.scale.setScalar(SCALE)
  return g
}

export function spots(players: StadiumPlayer[]): Map<number, [number, number]> {
  const out = new Map<number, [number, number]>()
  for (const pos of ['GKP', 'DEF', 'MID', 'FWD']) {
    const row = players.filter((p) => p.position === pos)
    row.forEach((p, i) => {
      const x = row.length === 1 ? 0 : -WIDTH * 0.36 + (i * WIDTH * 0.72) / (row.length - 1)
      const stagger = row.length >= 4 ? (i % 2 ? 4 : -2) : 0
      out.set(p.player_id, [x, DEPTH[pos] + stagger])
    })
  }
  return out
}

export function stadiumRenderer(el: HTMLElement, w: number, height: number): THREE.WebGLRenderer {
  const renderer = new THREE.WebGLRenderer({ antialias: true })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
  renderer.setSize(w, height)
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = THREE.PCFSoftShadowMap
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.toneMappingExposure = 1.05
  el.appendChild(renderer.domElement)
  return renderer
}

export function disposeStadium(renderer: THREE.WebGLRenderer, scene: THREE.Scene) {
  renderer.dispose()
  scene.traverse((o) => {
    const m = o as THREE.Mesh
    m.geometry?.dispose?.()
    const mat = m.material as THREE.Material | THREE.Material[] | undefined
    if (Array.isArray(mat)) mat.forEach((x) => x.dispose())
    else mat?.dispose?.()
  })
}

/** The ground at night: pitch and markings (length along z, goals at z = +-52.5, width along x), goals, stepped stands
 * with their crowd and glass roofs, LED hoardings scrolling `ticker`, four floodlight towers. */
export function stadiumScene(ticker: string[]): { scene: THREE.Scene; ledTex: THREE.CanvasTexture } {
  const scene = new THREE.Scene()
  scene.background = new THREE.Color('#0a0d14')
  scene.fog = new THREE.Fog('#0a0d14', 140, 260)

  const pitch = new THREE.Mesh(new THREE.PlaneGeometry(WIDTH + 14, LENGTH + 14), new THREE.MeshStandardMaterial({ color: '#2b7436', roughness: 0.95 }))
  pitch.rotation.x = -Math.PI / 2
  pitch.position.y = -0.02
  pitch.receiveShadow = true
  const field = new THREE.Mesh(new THREE.PlaneGeometry(WIDTH, LENGTH), new THREE.MeshStandardMaterial({ map: pitchTexture(), roughness: 0.9 }))
  field.rotation.x = -Math.PI / 2
  field.receiveShadow = true
  scene.add(pitch, field)

  for (const z of [-LENGTH / 2, LENGTH / 2]) {
    const goal = new THREE.Group()
    const post = new THREE.MeshStandardMaterial({ color: '#ffffff', roughness: 0.3 })
    for (const x of [-3.66, 3.66]) {
      const p = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.12, 2.44, 8), post)
      p.position.set(x, 1.22, 0)
      goal.add(p)
    }
    const bar = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.12, 7.32, 8), post)
    bar.rotation.z = Math.PI / 2
    bar.position.y = 2.44
    const net = new THREE.Mesh(new THREE.BoxGeometry(7.32, 2.44, 2), new THREE.MeshStandardMaterial({ color: '#ffffff', transparent: true, opacity: 0.18, wireframe: true }))
    net.position.set(0, 1.22, z > 0 ? 1 : -1)
    goal.add(bar, net)
    goal.position.z = z
    goal.traverse((o) => { o.castShadow = true })
    scene.add(goal)
  }

  // The stands: two raked tiers of seats filled with a painted crowd, a concrete front wall, a fascia between the tiers
  // carrying a light strip, a back wall, and a glass roof whose leading edge is lit. One crowd texture per stand so the
  // repeats do not line up across the ground.
  const crowdTex = (seed: number) => {
    const c = document.createElement('canvas')
    c.width = 1024
    c.height = 512
    const g = c.getContext('2d')!
    let s = seed * 9973 + 7
    const rnd = () => { s = (s * 16807) % 2147483647; return s / 2147483647 }
    g.fillStyle = '#141820'
    g.fillRect(0, 0, 1024, 512)
    const rows = 16
    const rowH = 512 / rows
    const shirts = ['#d8d8d8', '#c8102e', '#1c3fd1', '#f0f0f0', '#2a2a2a', '#e8a800', '#0b7d40', '#6cabdd', '#7b003c', '#ff4614', '#3a3a3a', '#ffffff']
    const skins = ['#f1c7a5', '#d9a47e', '#b5825e', '#8d5a3b', '#5e3a25', '#e7b896']
    for (let r = 0; r < rows; r++) {
      const y = r * rowH
      g.fillStyle = r % 2 ? '#1a1e27' : '#171b23'
      g.fillRect(0, y, 1024, rowH)
      g.fillStyle = 'rgba(0,0,0,0.45)'
      g.fillRect(0, y + rowH - 3, 1024, 3)
      const seatW = 15 + rnd() * 3
      for (let x = rnd() * 6; x < 1024; x += seatW) {
        if (rnd() < 0.07) {
          g.fillStyle = '#2a2f3a'
          g.fillRect(x + 2, y + rowH * 0.45, seatW - 4, rowH * 0.45)
          continue
        }
        const stand = rnd() < 0.12 ? -4 : 0
        g.fillStyle = shirts[Math.floor(rnd() * shirts.length)]
        g.beginPath()
        g.ellipse(x + seatW / 2, y + rowH * 0.78 + stand, seatW * 0.42, rowH * 0.36, 0, Math.PI, 0)
        g.fill()
        g.fillStyle = skins[Math.floor(rnd() * skins.length)]
        g.beginPath()
        g.arc(x + seatW / 2, y + rowH * 0.36 + stand, seatW * 0.22, 0, Math.PI * 2)
        g.fill()
        if (rnd() < 0.3) {
          g.fillStyle = rnd() < 0.5 ? '#111111' : '#5a3a22'
          g.beginPath()
          g.arc(x + seatW / 2, y + rowH * 0.3 + stand, seatW * 0.22, Math.PI, 0)
          g.fill()
        }
      }
    }
    const t = new THREE.CanvasTexture(c)
    t.colorSpace = THREE.SRGBColorSpace
    t.wrapS = THREE.RepeatWrapping
    t.wrapT = THREE.RepeatWrapping
    t.anisotropy = 8
    return t
  }
  const slope = (len: number, z0: number, y0: number, z1: number, y1: number, mat: THREE.Material) => {
    const geo = new THREE.BufferGeometry()
    const h = len / 2
    geo.setAttribute('position', new THREE.Float32BufferAttribute([-h, y0, z0, h, y0, z0, -h, y1, z1, h, y1, z1], 3))
    geo.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 1, 0, 0, 1, 1, 1], 2))
    geo.setIndex([0, 1, 2, 2, 1, 3])
    geo.computeVertexNormals()
    const m = new THREE.Mesh(geo, mat)
    m.receiveShadow = true
    return m
  }
  const concrete = new THREE.MeshStandardMaterial({ color: '#2b2f37', roughness: 0.95 })
  const steel = new THREE.MeshStandardMaterial({ color: '#3b414c', roughness: 0.5, metalness: 0.6 })
  const stripMat = new THREE.MeshStandardMaterial({ color: '#ffffff', emissive: '#fff4dc', emissiveIntensity: 2.2 })
  const stands: [number, number, number, number, number][] = [
    [0, -LENGTH / 2 - 16, WIDTH + 30, 0, 0], [0, LENGTH / 2 + 16, WIDTH + 30, 0, Math.PI],
    [-WIDTH / 2 - 16, 0, LENGTH + 30, 0, Math.PI / 2], [WIDTH / 2 + 16, 0, LENGTH + 30, 0, -Math.PI / 2],
  ]
  stands.forEach(([x, z, len, , rot], si) => {
    const stand = new THREE.Group()
    const lower = crowdTex(si * 2 + 1)
    lower.repeat.set(len / 26, 1.6)
    const upper = crowdTex(si * 2 + 2)
    upper.repeat.set(len / 26, 1.4)
    const seatsLow = new THREE.MeshStandardMaterial({ map: lower, roughness: 0.9, emissive: '#ffffff', emissiveMap: lower, emissiveIntensity: 0.12, side: THREE.DoubleSide })
    const seatsHigh = new THREE.MeshStandardMaterial({ map: upper, roughness: 0.9, emissive: '#ffffff', emissiveMap: upper, emissiveIntensity: 0.1, side: THREE.DoubleSide })
    stand.add(slope(len, 9, 1.6, -12, 13.5, seatsLow))
    const front = new THREE.Mesh(new THREE.BoxGeometry(len, 1.7, 0.6), concrete)
    front.position.set(0, 0.85, 9.2)
    const fascia = new THREE.Mesh(new THREE.BoxGeometry(len, 2.6, 1), concrete)
    fascia.position.set(0, 14.8, -12.6)
    const fasciaStrip = new THREE.Mesh(new THREE.BoxGeometry(len, 0.22, 0.2), stripMat)
    fasciaStrip.position.set(0, 15.9, -12.05)
    stand.add(front, fascia, fasciaStrip)
    stand.add(slope(len, -13, 16.2, -31, 27.5, seatsHigh))
    const back = new THREE.Mesh(new THREE.BoxGeometry(len, 30, 1), concrete)
    back.position.set(0, 15, -31.8)
    stand.add(back)
    const roof = new THREE.Mesh(new THREE.BoxGeometry(len, 0.5, 38), new THREE.MeshStandardMaterial({ color: '#9fb4ff', roughness: 0.15, metalness: 0.5, transparent: true, opacity: 0.1, depthWrite: false }))
    roof.position.set(0, 33, -13)
    roof.rotation.x = -0.06
    const roofEdge = new THREE.Mesh(new THREE.BoxGeometry(len, 0.7, 0.7), steel)
    roofEdge.position.set(0, 34.1, 5.8)
    const roofLight = new THREE.Mesh(new THREE.BoxGeometry(len - 4, 0.18, 0.18), stripMat)
    roofLight.position.set(0, 33.6, 5.6)
    stand.add(roof, roofEdge, roofLight)
    for (let px = -len / 2 + 6; px <= len / 2 - 6; px += 16) {
      const post = new THREE.Mesh(new THREE.BoxGeometry(0.5, 34, 0.5), steel)
      post.position.set(px, 17, -31.2)
      stand.add(post)
    }
    stand.position.set(x, 0, z)
    stand.rotation.y = rot
    scene.add(stand)
  })

  const ledCanvas = document.createElement('canvas')
  ledCanvas.width = 2048
  ledCanvas.height = 64
  const lg = ledCanvas.getContext('2d')!
  lg.fillStyle = '#05070b'
  lg.fillRect(0, 0, 2048, 64)
  lg.font = '900 44px "Big Shoulders Display", Impact, sans-serif'
  lg.textBaseline = 'middle'
  let lx = 16
  for (const [i, part] of [...ticker, ...ticker].entries()) {
    lg.fillStyle = i % 2 ? '#ff4614' : '#f6f0e2'
    lg.fillText(part.toUpperCase(), lx, 34)
    lx += lg.measureText(part.toUpperCase()).width + 60
    if (lx > 2048) break
  }
  const ledTex = new THREE.CanvasTexture(ledCanvas)
  ledTex.colorSpace = THREE.SRGBColorSpace
  ledTex.wrapS = THREE.RepeatWrapping
  ledTex.repeat.set(2, 1)
  for (const [x, z, len, rot] of [[0, LENGTH / 2 + 4, WIDTH + 6, Math.PI], [0, -LENGTH / 2 - 4, WIDTH + 6, 0], [-WIDTH / 2 - 4, 0, LENGTH, Math.PI / 2], [WIDTH / 2 + 4, 0, LENGTH, -Math.PI / 2]] as const) {
    const led = new THREE.Mesh(new THREE.BoxGeometry(len, 1.1, 0.3), new THREE.MeshStandardMaterial({ map: ledTex, emissive: '#ffffff', emissiveMap: ledTex, emissiveIntensity: 0.9 }))
    led.position.set(x, 0.55, z)
    led.rotation.y = rot
    scene.add(led)
  }

  scene.add(new THREE.HemisphereLight('#9fb4ff', '#1a120a', 0.35))
  for (const [x, z] of [[-1, -1], [1, -1], [-1, 1], [1, 1]] as const) {
    const tower = new THREE.Mesh(new THREE.CylinderGeometry(0.6, 0.9, 46, 8), new THREE.MeshStandardMaterial({ color: '#3a3f4a' }))
    const tx = x * (WIDTH / 2 + 22), tz = z * (LENGTH / 2 + 22)
    tower.position.set(tx, 23, tz)
    const panel = new THREE.Mesh(new THREE.BoxGeometry(8, 4, 1), new THREE.MeshStandardMaterial({ color: '#ffffff', emissive: '#fff6d8', emissiveIntensity: 2.5 }))
    panel.position.set(tx, 47, tz)
    panel.lookAt(0, 0, 0)
    const light = new THREE.SpotLight('#fff3dc', 2600, 260, Math.PI / 5, 0.5, 1.4)
    light.position.set(tx, 47, tz)
    light.target.position.set(0, 0, 0)
    light.castShadow = true
    light.shadow.mapSize.set(1024, 1024)
    light.shadow.bias = -0.0004
    scene.add(tower, panel, light, light.target)
  }
  return { scene, ledTex }
}

let fadeTex: THREE.CanvasTexture | null = null
/** Stands a player on the pitch as his own cut-out: a camera-facing billboard of his photo (through the same-origin
 * image proxy), its lower edge faded into the turf. The modelled figure stays until the photo arrives. */
export function addPhoto(holder: THREE.Object3D, fig: THREE.Object3D, code: number | null | undefined, size = 7.6) {
  if (!code) return
  if (!fadeTex) {
    const c = document.createElement('canvas')
    c.width = 4
    c.height = 256
    const g = c.getContext('2d')!
    const gr = g.createLinearGradient(0, 0, 0, 256)
    gr.addColorStop(0, '#ffffff')
    gr.addColorStop(0.72, '#ffffff')
    gr.addColorStop(1, '#000000')
    g.fillStyle = gr
    g.fillRect(0, 0, 4, 256)
    fadeTex = new THREE.CanvasTexture(c)
  }
  const photo = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, opacity: 0, alphaMap: fadeTex }))
  photo.center.set(0.5, 0.02)
  photo.scale.set(size, size, 1)
  holder.add(photo)
  new THREE.TextureLoader().load(`/img?u=${encodeURIComponent(`https://resources.premierleague.com/premierleague25/photos/players/500x500/${code}.png`)}`, (tex) => {
    tex.colorSpace = THREE.SRGBColorSpace
    photo.material.map = tex
    photo.material.opacity = 1
    photo.material.needsUpdate = true
    fig.visible = false
  })
}

export function Stadium3D({ players, ticker, height = 560 }: { players: StadiumPlayer[]; ticker: string[]; height?: number }) {
  const mount = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()

  useEffect(() => {
    const el = mount.current
    if (!el || players.length === 0) return
    const w = el.clientWidth
    const renderer = stadiumRenderer(el, w, height)

    const { scene, ledTex } = stadiumScene(ticker)
    const camera = new THREE.PerspectiveCamera(40, w / height, 0.5, 600)

    const placed = spots(players)
    const clickable: THREE.Object3D[] = []
    const rings: THREE.Mesh[] = []
    for (const p of players) {
      const at = placed.get(p.player_id)
      if (!at) continue
      const club = clubColors(p.team_code)
      const holder = new THREE.Group()
      holder.position.set(at[0], 0, at[1])
      const fig = figure(club.primary, club.accent, p.position === 'GKP')
      fig.rotation.y = Math.PI
      holder.add(fig)
      addPhoto(holder, fig, p.photo_code)
      holder.traverse((o) => { o.userData.player_id = p.player_id })
      clickable.push(holder)
      const tag = plate(p.name, p.xp, p.captain)
      tag.center.set(0.5, 1)
      tag.scale.set(10, 2.5, 1)
      tag.position.set(at[0], 0.4, at[1] + 2.2)
      scene.add(holder, tag)
      if (p.captain || p.vice) {
        const ring = new THREE.Mesh(new THREE.TorusGeometry(2.4, 0.18, 8, 48), new THREE.MeshStandardMaterial({ color: p.captain ? '#e8a800' : '#cfcfcf', emissive: p.captain ? '#e8a800' : '#888888', emissiveIntensity: p.captain ? 1.2 : 0.4, metalness: 0.6, roughness: 0.3 }))
        ring.rotation.x = Math.PI / 2
        ring.position.set(at[0], 0.15, at[1])
        rings.push(ring)
        scene.add(ring)
      }
    }
    const ball = new THREE.Mesh(new THREE.SphereGeometry(0.55, 24, 16), new THREE.MeshStandardMaterial({ color: '#ffffff', roughness: 0.35 }))
    ball.castShadow = true
    scene.add(ball)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.maxPolarAngle = Math.PI * 0.46
    controls.minDistance = 30
    controls.maxDistance = 190
    controls.target.set(0, 0, 8)
    controls.autoRotate = true
    controls.autoRotateSpeed = 0.35

    const from = new THREE.Vector3(-150, 140, -170)
    const to = new THREE.Vector3(0, 26, 66)
    camera.position.copy(from)
    let t0: number | null = null
    let flying = true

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
    const onMove = (e: PointerEvent) => {
      const r = renderer.domElement.getBoundingClientRect()
      mouse.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1)
      ray.setFromCamera(mouse, camera)
      renderer.domElement.style.cursor = ray.intersectObjects(clickable, true).length ? 'pointer' : 'grab'
    }
    renderer.domElement.addEventListener('pointerdown', onDown)
    renderer.domElement.addEventListener('pointerup', onUp)
    renderer.domElement.addEventListener('pointermove', onMove)
    controls.addEventListener('start', () => { flying = false; controls.autoRotate = false })

    let raf = 0
    const tick = (now: number) => {
      raf = requestAnimationFrame(tick)
      if (flying) {
        if (t0 === null) t0 = now
        const k = Math.min((now - t0) / 3200, 1)
        const e = 1 - Math.pow(1 - k, 3)
        camera.position.lerpVectors(from, to, e)
        camera.lookAt(controls.target)
        if (k >= 1) flying = false
      } else {
        controls.update()
      }
      for (const r of rings) r.rotation.z = now / 900
      ledTex.offset.x = (now / 9000) % 1
      ball.position.set(Math.sin(now / 1400) * 1.5, 0.55 + Math.abs(Math.sin(now / 260)) * 1.6, 1.5 + Math.cos(now / 1400) * 1.5)
      renderer.render(scene, camera)
    }
    raf = requestAnimationFrame(tick)

    const onResize = () => {
      const nw = el.clientWidth
      renderer.setSize(nw, height)
      camera.aspect = nw / height
      camera.updateProjectionMatrix()
    }
    window.addEventListener('resize', onResize)
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('resize', onResize)
      controls.dispose()
      disposeStadium(renderer, scene)
      el.removeChild(renderer.domElement)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(players), ticker.join('|'), height, navigate])

  return <div ref={mount} className="w-full overflow-hidden" style={{ height }} />
}
