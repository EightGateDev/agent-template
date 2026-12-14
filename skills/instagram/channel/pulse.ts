/**
 * The channel's pulse and the stale-DM cut-off.
 *
 * pulse.json — written after every poll, for whatever watches the agent (or for you with `cat`): a poll
 * loop that stopped, a queue that keeps failing (401 = re-OAuth) and a DM handed to the session that the
 * session never took all show up there. Nothing reads it by default.
 *
 * INSTAGRAM_MAX_DM_AGE_MIN — a DM older than that when the poll picks it up is not handed to the
 * agent: after a long outage the customers must not get a pile of answers to questions from days
 * ago. 0 / unset = off.
 */
import { mkdirSync, renameSync, writeFileSync } from 'fs'
import { dirname, join } from 'path'

export type Pulse = {
  /** Last poll finished (ms). */
  ts: number
  /** Last poll the queue answered 2xx (ms); 0 = not yet. */
  ok_at: number
  /** Why the queue failed last time ('' = it did not): '401', 'HTTP 502', 'fetch: …', 'no token'. */
  error: string
  /** Since when the queue has been failing without a break (ms); 0 = it is not. */
  error_since: number
  /** Last notification the session accepted (ms); 0 = none since start. */
  delivered_at: number
  delivered: number
  /** DMs skipped as stale since start, and when the last one was. */
  skipped_stale: number
  skipped_at: number
  started_at: number
  pid: number
}

export function pulsePath(home: string): string {
  return join(home, '.claude', 'channels', 'instagram-dm', 'pulse.json')
}

export function newPulse(now: number, pid: number): Pulse {
  return {
    ts: now, ok_at: 0, error: '', error_since: 0, delivered_at: 0, delivered: 0,
    skipped_stale: 0, skipped_at: 0, started_at: now, pid,
  }
}

/** One poll's queue outcome: '' = 2xx, anything else = why not. */
export function notePoll(p: Pulse, error: string, now: number): void {
  p.ts = now
  if (!error) {
    p.ok_at = now
    p.error = ''
    p.error_since = 0
    return
  }
  if (!p.error_since) p.error_since = now
  p.error = error
}

export function writePulse(path: string, p: Pulse): void {
  mkdirSync(dirname(path), { recursive: true })
  const tmp = `${path}.tmp`
  writeFileSync(tmp, JSON.stringify(p), 'utf8')
  renameSync(tmp, path)
}

export function maxDmAgeMin(env: Record<string, string | undefined>): number {
  const n = Number(env.INSTAGRAM_MAX_DM_AGE_MIN ?? 0)
  return Number.isFinite(n) && n > 0 ? n : 0
}

/** created_at is Meta's, in seconds; an event without one is never stale. */
export function isStale(createdAtS: number | undefined, maxAgeMin: number, now: number): boolean {
  if (!maxAgeMin || !createdAtS) return false
  return now - createdAtS * 1000 > maxAgeMin * 60_000
}
