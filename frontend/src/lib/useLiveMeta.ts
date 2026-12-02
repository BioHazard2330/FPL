import { useLive } from './liveStore'
import type { LiveSnapshot } from './types'

/** The app-wide live snapshot, from the shared stream (`liveStore.ts`). Null until the first snapshot lands; a failed
 * read keeps the last real one. */
export function useLiveMeta(): LiveSnapshot | null {
  return useLive().snapshot
}
