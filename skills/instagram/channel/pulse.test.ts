// bun test skills/instagram/channel/pulse.test.ts
import { describe, expect, test } from 'bun:test'
import { mkdtempSync, readFileSync } from 'fs'
import { tmpdir } from 'os'
import { join } from 'path'

import { isStale, maxDmAgeMin, newPulse, notePoll, pulsePath, writePulse } from './pulse'

const T0 = Date.parse('2026-12-10T10:00:00Z')

describe('stale DM cut-off', () => {
  test('off unless set to a positive number', () => {
    expect(maxDmAgeMin({})).toBe(0)
    expect(maxDmAgeMin({ INSTAGRAM_MAX_DM_AGE_MIN: '0' })).toBe(0)
    expect(maxDmAgeMin({ INSTAGRAM_MAX_DM_AGE_MIN: 'abc' })).toBe(0)
    expect(maxDmAgeMin({ INSTAGRAM_MAX_DM_AGE_MIN: '60' })).toBe(60)
  })

  test('a DM from two days ago is stale, one from ten minutes ago is not', () => {
    expect(isStale(T0 / 1000 - 2 * 86400, 60, T0)).toBe(true)
    expect(isStale(T0 / 1000 - 600, 60, T0)).toBe(false)
  })

  test('off, or no timestamp — never stale', () => {
    expect(isStale(T0 / 1000 - 2 * 86400, 0, T0)).toBe(false)
    expect(isStale(undefined, 60, T0)).toBe(false)
  })
})

describe('pulse', () => {
  test('a failing queue keeps the time it started failing; a good poll clears it', () => {
    const p = newPulse(T0, 1)
    notePoll(p, '401', T0 + 5_000)
    notePoll(p, '401', T0 + 10_000)
    expect(p.error).toBe('401')
    expect(p.error_since).toBe(T0 + 5_000)
    expect(p.ok_at).toBe(0)
    notePoll(p, '', T0 + 15_000)
    expect(p.error).toBe('')
    expect(p.error_since).toBe(0)
    expect(p.ok_at).toBe(T0 + 15_000)
    expect(p.ts).toBe(T0 + 15_000)
  })

  test('written as JSON under .claude/channels/instagram-dm', () => {
    const home = mkdtempSync(join(tmpdir(), 'ig-pulse-'))
    const path = pulsePath(home)
    expect(path.endsWith(join('.claude', 'channels', 'instagram-dm', 'pulse.json'))).toBe(true)
    writePulse(path, newPulse(T0, 42))
    expect(JSON.parse(readFileSync(path, 'utf8')).pid).toBe(42)
  })
})
