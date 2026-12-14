/**
 * A manager takes over an Instagram Direct dialog.
 *
 * When somebody answers a customer from the business account itself — a manager in the Instagram
 * app or in Meta Business Suite — the agent steps back from that dialog and stays out of it.
 *
 *  - Meta reports every message the account sends as an echo. The agent's own sends are written
 *    to sent.jsonl BEFORE they go out (and again with Meta's mid after), by `reply` in server.ts
 *    and by the skill's send_dm (utils/handover.py) — so an echo found there is the agent, and any
 *    other echo is a person.
 *  - A person's echo pauses that dialog until PAUSE_HOURS after their LAST message (each new one
 *    extends it), or until the owner hands it back: `python skills/instagram/dm_pause.py resume <id>`.
 *  - While paused the customer's messages are kept here, not delivered, and `reply` to that
 *    dialog is refused. The first customer message after the pause carries what the manager and
 *    the customer wrote meanwhile, so the agent picks the conversation up instead of restarting it.
 *
 * paused.json is shared with utils/handover.py — same keys on both sides.
 */
import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'fs'
import { dirname, join } from 'path'

export type Paths = { sent: string; paused: string }

export function defaultPaths(home: string): Paths {
  const dir = join(home, '.claude', 'channels', 'instagram-dm')
  return { sent: join(dir, 'sent.jsonl'), paused: join(dir, 'paused.json') }
}

export type ContextLine = { who: 'manager' | 'client'; text: string; ts: string }

export type PauseEntry = {
  since: string
  /** ISO time the pause ends; null = until someone resumes it (an owner's pause). */
  until: string | null
  by: 'manager' | 'owner'
  last_human?: string
  context: ContextLine[]
}

export type PauseMap = Record<string, PauseEntry>

export const DEFAULT_PAUSE_HOURS = 24
/** An echo with the same text to the same customer this close to our send is our own message. */
const OWN_TEXT_WINDOW_MS = 10 * 60 * 1000
const SENT_KEEP_MS = 7 * 86_400_000
const CONTEXT_KEEP = 30
const CONTEXT_LINE_MAX = 300
const CONTEXT_TOTAL_MAX = 2000

export function pauseHours(env: Record<string, string | undefined>): number {
  const n = Number(env.INSTAGRAM_HUMAN_PAUSE_HOURS)
  return Number.isFinite(n) && n > 0 ? n : DEFAULT_PAUSE_HOURS
}

/** Note an outgoing message — call it before the send (mid '') and again with Meta's mid after. */
export function recordSent(p: Paths, mid: string, to: string, text: string, now = Date.now()): void {
  mkdirSync(dirname(p.sent), { recursive: true })
  appendFileSync(p.sent, JSON.stringify({ mid, to, text, ts: now }) + '\n', 'utf8')
}

export type Sent = { mid?: string; to?: string; text?: string; ts?: number }

function recentSent(p: Paths, at: number): Sent[] {
  if (!existsSync(p.sent)) return []
  const out: Sent[] = []
  for (const line of readFileSync(p.sent, 'utf8').split('\n').slice(-3000)) {
    if (!line.trim()) continue
    try {
      const s = JSON.parse(line) as Sent
      if (Math.abs(at - Number(s.ts ?? 0)) <= SENT_KEEP_MS) out.push(s)
    } catch {
      // a torn line from a crash must not hide the rest
    }
  }
  return out
}

function sameText(p: Paths, to: string, text: string, at: number): Sent[] {
  const t = text.trim()
  if (!t) return []
  return recentSent(p, at).filter(
    (s) => s.to === to && (s.text ?? '').trim() === t && Math.abs(at - Number(s.ts ?? 0)) <= OWN_TEXT_WINDOW_MS,
  )
}

/**
 * Did the agent send this? By Meta's mid — or by the same text to the same customer, but only while that send is
 * still in flight: noted up front, its mid not back yet. Once every send of these words has its mid, an echo with
 * another mid is a person who sent the same words. Example: a manager sends the same script from
 * the app seconds before / after the agent; matching by text alone took the manager's copy for the agent's, the
 * dialog never registered the manager, and the agent then told the owner the duplicate was its own.
 */
export function isOwnEcho(p: Paths, mid: string, to: string, text: string, at = Date.now()): boolean {
  if (mid && recentSent(p, at).some((s) => s.mid === mid)) return true
  const same = sameText(p, to, text, at)
  const inFlight = same.filter((s) => !s.mid).length - same.filter((s) => s.mid).length
  return inFlight > 0
}

/** The agent's own recent send of these very words to this customer — a person's echo matching it is a duplicate. */
export function ourSameText(p: Paths, to: string, text: string, at = Date.now()): Sent | null {
  return sameText(p, to, text, at).filter((s) => s.mid).pop() ?? null
}

export function loadPaused(p: Paths): PauseMap {
  if (!existsSync(p.paused)) return {}
  try {
    const m = JSON.parse(readFileSync(p.paused, 'utf8'))
    return m && typeof m === 'object' ? (m as PauseMap) : {}
  } catch {
    return {}
  }
}

export function savePaused(p: Paths, m: PauseMap): void {
  mkdirSync(dirname(p.paused), { recursive: true })
  const tmp = `${p.paused}.tmp`
  writeFileSync(tmp, JSON.stringify(m, null, 2), 'utf8')
  renameSync(tmp, p.paused)
}

/** The pause in force for this dialog, or null — an expired entry only holds context. */
export function activePause(m: PauseMap, id: string, now = Date.now()): PauseEntry | null {
  const e = m[id]
  if (!e) return null
  if (e.until && Date.parse(e.until) <= now) return null
  return e
}

function line(who: ContextLine['who'], text: string, at: number): ContextLine {
  return { who, text: text.slice(0, CONTEXT_LINE_MAX), ts: new Date(at).toISOString() }
}

/** A person wrote from the account: pause (or extend the pause of) this dialog. */
export function pauseForHuman(p: Paths, id: string, text: string, at: number, hours: number): PauseEntry {
  const m = loadPaused(p)
  const prev = m[id]
  const live = activePause(m, id, at)
  const ownerHold = live?.by === 'owner' && live.until === null
  const entry: PauseEntry = {
    since: live ? live.since : new Date(at).toISOString(),
    until: ownerHold ? null : new Date(at + hours * 3_600_000).toISOString(),
    by: live?.by === 'owner' ? 'owner' : 'manager',
    last_human: new Date(at).toISOString(),
    context: [...(prev?.context ?? []), line('manager', text, at)].slice(-CONTEXT_KEEP),
  }
  m[id] = entry
  savePaused(p, m)
  return entry
}

export type Gate = { hold: true; until: string | null } | { hold: false; context?: string }

/**
 * A customer's message. Paused → keep it, deliver nothing. Pause over → deliver it with what was
 * said meanwhile (once — the entry is gone after). Never paused → deliver as is.
 */
export function clientMessage(p: Paths, id: string, text: string, at = Date.now()): Gate {
  const m = loadPaused(p)
  const e = m[id]
  if (!e) return { hold: false }
  if (activePause(m, id, at)) {
    e.context = [...e.context, line('client', text, at)].slice(-CONTEXT_KEEP)
    savePaused(p, m)
    return { hold: true, until: e.until }
  }
  delete m[id]
  savePaused(p, m)
  return { hold: false, context: formatContext(e.context) }
}

export function formatContext(lines: ContextLine[]): string | undefined {
  if (!lines.length) return undefined
  const out: string[] = []
  let size = 0
  for (const l of [...lines].reverse()) {
    const hhmm = l.ts.slice(11, 16)
    const row = `${hhmm} ${l.who === 'manager' ? 'менеджер' : 'клієнт'}: ${l.text}`
    if (size + row.length > CONTEXT_TOTAL_MAX) break
    out.unshift(row)
    size += row.length + 1
  }
  return out.join('\n')
}

/** What `reply` says when the dialog is the manager's (UTC times; the agent converts if it needs). */
export function refusal(id: string, e: PauseEntry): string {
  const who = e.by === 'owner' ? 'Власник поставив цей діалог на паузу' : 'Менеджер сам веде цей діалог'
  const till = e.until ? `до ${e.until.slice(0, 16).replace('T', ' ')} UTC` : 'доки власник не поверне його'
  return `${who} (${id}) — не пиши туди ${till}. Повідомлення клієнта тим часом не приходять тобі; ` +
    `після паузи перше з них принесе human_context. Повернути раніше — лише за словом власника: ` +
    `python skills/instagram/dm_pause.py resume ${id}`
}
