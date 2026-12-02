import { useEffect, useState, useSyncExternalStore } from 'react'
import { fetchLiveSnapshot } from './api'
import type { LiveSnapshot } from './types'

/** ONE live channel for the whole app (2026-12-02). Every header, rail and live screen used to run its own poll of
 * `/live_snapshot.json` (three at once on Live, every 10-15s), while the server's `/events` stream - which pushes the
 * snapshot the moment the poller rewrites it, every match event and every change event - had no listener at all. Now a
 * single EventSource feeds a shared store; a slow poll stays as the fallback while the stream is down. */

export interface WireItem {
  id: string
  channel: 'change_event' | 'match_event'
  kind: string
  name: string | null
  player_id: number | null
  detail: string
  severity: string
  at: number
}

type Listener = () => void

let snapshot: LiveSnapshot | null = null
let error: Error | null = null
let connected = false
let started = false
let wire: WireItem[] = []
const listeners = new Set<Listener>()
const wireListeners = new Set<(w: WireItem) => void>()

const FALLBACK_POLL_MS = 20000
const STREAM_POLL_MS = 120000

function emit() {
  for (const l of listeners) l()
}

async function refresh() {
  try {
    snapshot = await fetchLiveSnapshot()
    error = null
  } catch (e) {
    if (!snapshot) error = e as Error
  }
  emit()
}

const changeListeners = new Set<() => void>()
let changeTimer: number | null = null

/** Called (debounced 4s) after the stream reports a change event; returns the unsubscribe. */
export function onDataChange(cb: () => void): () => void {
  start()
  changeListeners.add(cb)
  return () => {
    changeListeners.delete(cb)
  }
}

function pushWire(item: WireItem) {
  wire = [item, ...wire].slice(0, 40)
  for (const l of wireListeners) l(item)
  if (item.channel === 'change_event') {
    if (changeTimer !== null) window.clearTimeout(changeTimer)
    changeTimer = window.setTimeout(() => {
      changeTimer = null
      for (const l of changeListeners) l()
    }, 4000)
  }
  emit()
}

function describe(msg: Record<string, unknown>): string {
  const t = String(msg.event_type ?? '')
  const o = msg.old_value as string | null
  const n = msg.new_value as string | null
  if (t === 'price_change' && o != null && n != null) {
    const diff = (Number(n) - Number(o)) / 10
    return Number.isFinite(diff) ? `price ${diff > 0 ? 'up' : 'down'} £${Math.abs(diff).toFixed(1)}m to £${(Number(n) / 10).toFixed(1)}m` : `price ${o} → ${n}`
  }
  if (t === 'status_change') return `status ${o ?? '?'} → ${n ?? '?'}`
  if (n && n.length < 120) return n.replace(/_/g, ' ')
  return t.replace(/_/g, ' ')
}

function start() {
  if (started) return
  started = true
  refresh()
  let poll = window.setInterval(refresh, FALLBACK_POLL_MS)
  const setPoll = (ms: number) => {
    window.clearInterval(poll)
    poll = window.setInterval(refresh, ms)
  }
  if (typeof EventSource === 'undefined') return
  const open = () => {
    const es = new EventSource('/events')
    es.onopen = () => {
      connected = true
      setPoll(STREAM_POLL_MS)
      emit()
    }
    es.onerror = () => {
      connected = false
      setPoll(FALLBACK_POLL_MS)
      emit()
      if (es.readyState === EventSource.CLOSED) window.setTimeout(open, 5000)
    }
    es.onmessage = (ev) => {
      let msg: Record<string, unknown>
      try {
        msg = JSON.parse(ev.data)
      } catch {
        return
      }
      if (msg.channel === 'snapshot' && msg.snapshot) {
        snapshot = msg.snapshot as LiveSnapshot
        error = null
        emit()
      } else if (msg.channel === 'change_event') {
        pushWire({
          id: `c${msg.entity_id}-${msg.event_type}-${msg.detected_at}`,
          channel: 'change_event',
          kind: String(msg.event_type ?? ''),
          name: (msg.web_name as string | null) ?? null,
          player_id: (msg.entity_id as number | null) ?? null,
          detail: describe(msg),
          severity: String(msg.severity ?? 'low').toLowerCase(),
          at: Date.now(),
        })
      } else if (msg.channel === 'match_event') {
        pushWire({
          id: `m${msg.id}`,
          channel: 'match_event',
          kind: String(msg.event_type ?? ''),
          name: (msg.web_name as string | null) ?? null,
          player_id: (msg.player_id as number | null) ?? null,
          detail: `${msg.minute != null ? `${msg.minute}' ` : ''}${String(msg.description ?? msg.event_type ?? '')}`,
          severity: 'high',
          at: Date.now(),
        })
      }
    }
  }
  open()
}

// Rehearsal: `fplRehearse(playerId)` in the browser console plays a goal for that player through the same path a real
// one takes (wire card, takeover), so the matchday graphics can be seen before a match.
if (typeof window !== 'undefined') {
  ;(window as unknown as { fplRehearse: (pid: number, name?: string) => void }).fplRehearse = (pid, name) => {
    const s = snapshot?.squad?.find((x) => x.player_id === pid)
    pushWire({ id: `rehearse-${Date.now()}`, channel: 'match_event', kind: 'Goal', name: name ?? s?.web_name ?? null, player_id: pid,
      detail: `${Math.floor(Math.random() * 80) + 5}' Goal — ${name ?? s?.web_name ?? 'player'} (rehearsal)`, severity: 'high', at: Date.now() })
  }
}

// `fplRehearseShot()` adds a made-up shot to a made-up match of your eleven in this browser's copy of the snapshot (the
// next real snapshot replaces it), so the Arena's shot flights can be seen before kickoff.
if (typeof window !== 'undefined') {
  ;(window as unknown as { fplRehearseShot: (outcome?: string) => void }).fplRehearseShot = (outcome = 'Goal') => {
    if (!snapshot) return
    const prev = snapshot.active_matches?.find((m) => m.match_id === -1)
    const shot = { minute: 10 + Math.floor(Math.random() * 80), x: 80 + Math.random() * 20, y: 20 + Math.random() * 28, xg: 0.1 + Math.random() * 0.5,
      outcome, is_on_target: outcome !== 'Miss', team_id: 1, player_name: 'Rehearsal', xgot: null, goal_crossed_y: 31 + Math.random() * 6, goal_crossed_z: Math.random() * 2.2 }
    const match = { ...(prev ?? { match_id: -1, fotmob_match_id: null, status: 'LIVE', home_team_id: 1, away_team_id: 2, home_code: null, away_code: null,
      home_short: 'REH', away_short: 'EAR', home_score: 0, away_score: 0, live_minute: null, is_squad_match: true, team_stats: { home: null, away: null },
      momentum: [], shots: [], my_players: [] }), shots: [...(prev?.shots ?? []), shot] }
    snapshot = { ...snapshot, active_matches: [...(snapshot.active_matches ?? []).filter((m) => m.match_id !== -1), match as never] }
    emit()
  }
}

function subscribe(l: Listener) {
  start()
  listeners.add(l)
  return () => {
    listeners.delete(l)
  }
}

let version = 0
let cached: { snapshot: LiveSnapshot | null; error: Error | null; connected: boolean; wire: WireItem[]; v: number } = {
  snapshot: null, error: null, connected: false, wire: [], v: 0,
}
function getState() {
  if (cached.snapshot !== snapshot || cached.error !== error || cached.connected !== connected || cached.wire !== wire) {
    cached = { snapshot, error, connected, wire, v: ++version }
  }
  return cached
}

export function useLive() {
  return useSyncExternalStore(subscribe, getState, getState)
}

/** The same shape `useFetch` gives, so screens that read the snapshot keep their loading and error states. */
export function useLiveState():
  | { status: 'loading' }
  | { status: 'error'; error: Error }
  | { status: 'ready'; data: LiveSnapshot } {
  const s = useLive()
  if (s.snapshot) return { status: 'ready', data: s.snapshot }
  if (s.error) return { status: 'error', error: s.error }
  return { status: 'loading' }
}

export function useWire(onItem?: (w: WireItem) => void) {
  const s = useLive()
  const [, force] = useState(0)
  useEffect(() => {
    if (!onItem) return
    const f = (w: WireItem) => {
      onItem(w)
      force((x) => x + 1)
    }
    wireListeners.add(f)
    return () => {
      wireListeners.delete(f)
    }
  }, [onItem])
  return s.wire
}
