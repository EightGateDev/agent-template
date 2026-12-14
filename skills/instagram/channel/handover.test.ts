// bun test skills/instagram/channel/handover.test.ts
import { describe, expect, test } from 'bun:test'
import { mkdtempSync } from 'fs'
import { tmpdir } from 'os'
import { join } from 'path'

import {
  activePause, clientMessage, defaultPaths, formatContext, isOwnEcho, loadPaused, ourSameText, pauseForHuman,
  pauseHours, recordSent, refusal, savePaused,
} from './handover'

const H = 3_600_000
const T0 = Date.parse('2026-10-08T12:00:00Z')

function paths() {
  return defaultPaths(mkdtempSync(join(tmpdir(), 'ig-handover-')))
}

describe('own echo or a person', () => {
  test('our reply is known by its mid', () => {
    const p = paths()
    recordSent(p, 'mid-1', '555', 'Доброго дня!', T0)
    expect(isOwnEcho(p, 'mid-1', '555', 'інший текст', T0 + 5 * 60_000)).toBe(true)
  })

  test('the echo can land before Meta answered the send — the text recorded up front covers it', () => {
    const p = paths()
    recordSent(p, '', '555', 'Ціна 450 грн', T0)
    expect(isOwnEcho(p, 'mid-x', '555', ' Ціна 450 грн ', T0 + 2_000)).toBe(true)
  })

  test("a manager's message is not ours — other text, other customer, or long after", () => {
    const p = paths()
    recordSent(p, 'mid-1', '555', 'Ціна 450 грн', T0)
    expect(isOwnEcho(p, 'mid-2', '555', 'Це менеджер, допоможу', T0 + 60_000)).toBe(false)
    expect(isOwnEcho(p, 'mid-3', '556', 'Ціна 450 грн', T0 + 60_000)).toBe(false)
    expect(isOwnEcho(p, 'mid-4', '555', 'Ціна 450 грн', T0 + 2 * H)).toBe(false)
    expect(isOwnEcho(p, 'mid-5', '555', '', T0)).toBe(false) // a sticker from a person
  })

  // The agent's message, then a manager's copy of the same script seven seconds later.
  test('a manager sending our very words right after us is a person, not us', () => {
    const p = paths()
    recordSent(p, '', '555', 'Зробимо! 🫶', T0)
    recordSent(p, 'm-ours', '555', 'Зробимо! 🫶', T0 + 900)
    expect(isOwnEcho(p, 'm-ours', '555', 'Зробимо! 🫶', T0 + 700)).toBe(true)
    expect(isOwnEcho(p, 'm-manager', '555', 'Зробимо! 🫶', T0 + 7_500)).toBe(false)
    expect(ourSameText(p, '555', 'Зробимо! 🫶', T0 + 7_500)?.mid).toBe('m-ours')
  })

  // The manager's copy reached Meta 0.8 s before ours; both echoes were read after our send returned.
  test("a manager's copy created before ours is still a person once our send has its mid", () => {
    const p = paths()
    recordSent(p, '', '555', 'Ось реквізити', T0)
    recordSent(p, 'm-ours', '555', 'Ось реквізити', T0 + 1_000)
    expect(isOwnEcho(p, 'm-manager', '555', 'Ось реквізити', T0 + 230)).toBe(false)
    expect(isOwnEcho(p, 'm-ours', '555', 'Ось реквізити', T0 + 1_000)).toBe(true)
  })

  test('two sends of the same words are both ours, a third copy is not', () => {
    const p = paths()
    recordSent(p, '', '555', 'Так 🙂', T0)
    recordSent(p, 'a', '555', 'Так 🙂', T0 + 900)
    recordSent(p, '', '555', 'Так 🙂', T0 + 5_000)
    recordSent(p, 'b', '555', 'Так 🙂', T0 + 5_900)
    expect(isOwnEcho(p, 'a', '555', 'Так 🙂', T0 + 1_000)).toBe(true)
    expect(isOwnEcho(p, 'b', '555', 'Так 🙂', T0 + 6_000)).toBe(true)
    expect(isOwnEcho(p, 'c', '555', 'Так 🙂', T0 + 8_000)).toBe(false)
  })

  test('nothing of ours with these words — no duplicate to point at', () => {
    const p = paths()
    recordSent(p, '', '555', 'Ціна 450 грн', T0) // still in flight, no mid yet
    expect(ourSameText(p, '555', 'Ціна 450 грн', T0 + 2_000)).toBeNull()
    expect(ourSameText(p, '555', '', T0)).toBeNull()
  })
})

describe('the pause', () => {
  test('a manager pauses the dialog for N hours after their LAST message', () => {
    const p = paths()
    pauseForHuman(p, '555', 'Привіт, я менеджер', T0, 24)
    expect(activePause(loadPaused(p), '555', T0 + 23 * H)).not.toBeNull()
    pauseForHuman(p, '555', 'ще одне', T0 + 10 * H, 24)
    const e = activePause(loadPaused(p), '555', T0 + 30 * H)!
    expect(e.since).toBe(new Date(T0).toISOString())
    expect(e.until).toBe(new Date(T0 + 34 * H).toISOString())
    expect(activePause(loadPaused(p), '555', T0 + 35 * H)).toBeNull()
    expect(activePause(loadPaused(p), '556', T0)).toBeNull()
  })

  test("while paused the customer's messages are held; the first one after carries what was said", () => {
    const p = paths()
    pauseForHuman(p, '555', 'Привіт, я менеджер Оля', T0, 24)
    expect(clientMessage(p, '555', 'А доставка скільки?', T0 + H)).toEqual({ hold: true, until: new Date(T0 + 24 * H).toISOString() })
    const after = clientMessage(p, '555', 'Ау?', T0 + 25 * H)
    expect(after.hold).toBe(false)
    if (after.hold) throw new Error('unreachable')
    expect(after.context).toBe('12:00 менеджер: Привіт, я менеджер Оля\n13:00 клієнт: А доставка скільки?')
    // handed over once — the next message is plain again
    expect(clientMessage(p, '555', 'дякую', T0 + 26 * H)).toEqual({ hold: false })
  })

  test("an owner's open-ended pause is not shortened by a manager writing", () => {
    const p = paths()
    savePaused(p, { '555': { since: new Date(T0).toISOString(), until: null, by: 'owner', context: [] } })
    pauseForHuman(p, '555', 'відповів сам', T0 + H, 24)
    const e = activePause(loadPaused(p), '555', T0 + 1000 * H)!
    expect(e.until).toBeNull()
    expect(e.by).toBe('owner')
  })

  test('a dialog nobody paused is untouched', () => {
    const p = paths()
    expect(clientMessage(p, '777', 'привіт', T0)).toEqual({ hold: false })
    expect(loadPaused(p)).toEqual({})
  })

  test('the refusal names the dialog, the end of the pause and how the owner gives it back', () => {
    const p = paths()
    const e = pauseForHuman(p, '555', 'я тут', T0, 24)
    const msg = refusal('555', e)
    expect(msg).toContain('Менеджер сам веде цей діалог (555)')
    expect(msg).toContain('2026-10-09 12:00 UTC')
    expect(msg).toContain('dm_pause.py resume 555')
  })
})

test('pause length comes from INSTAGRAM_HUMAN_PAUSE_HOURS, 24 by default', () => {
  expect(pauseHours({})).toBe(24)
  expect(pauseHours({ INSTAGRAM_HUMAN_PAUSE_HOURS: '6' })).toBe(6)
  expect(pauseHours({ INSTAGRAM_HUMAN_PAUSE_HOURS: 'abc' })).toBe(24)
})

test('context keeps the newest lines within its size', () => {
  const lines = Array.from({ length: 40 }, (_, i) => ({
    who: 'client' as const, text: 'x'.repeat(290), ts: new Date(T0 + i * 60_000).toISOString(),
  }))
  const out = formatContext(lines)!
  expect(out.length).toBeLessThanOrEqual(2000)
  expect(out.endsWith('x'.repeat(290))).toBe(true)
  expect(out.split('\n').at(-1)!.startsWith('12:39')).toBe(true)
})
