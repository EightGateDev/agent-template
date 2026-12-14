#!/usr/bin/env bun
/**
 * Instagram DM channel for Claude Code.
 *
 * Polls an events queue (fed by the Meta webhook; you host it, see channel/README.md) and pushes incoming
 * IG DMs + comments into the active Claude Code session as
 * `notifications/claude/channel` events. Facebook Page DMs/comments are polled straight from Graph.
 * Provides a `reply` tool that posts back straight through the IG Graph API.
 *
 * Without INSTAGRAM_EVENTS_URL there is no Instagram queue: only Facebook polling and the reply tool work.
 *
 * Adapted for agent-template HOME isolation: reads .env from HOME (= AGENT_DIR).
 */

import { Server } from '@modelcontextprotocol/sdk/server/index.js'
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js'
import {
  ListToolsRequestSchema,
  CallToolRequestSchema,
} from '@modelcontextprotocol/sdk/types.js'
import { readFileSync, writeFileSync, existsSync, appendFileSync, mkdirSync, statSync } from 'fs'
import { join, dirname } from 'path'
import { createHash } from 'crypto'
import {
  activePause, clientMessage, defaultPaths, isOwnEcho, loadPaused, ourSameText, pauseForHuman, pauseHours, recordSent,
  refusal,
} from './handover'
import { isStale, maxDmAgeMin, newPulse, notePoll, pulsePath, writePulse } from './pulse'

// -------------------------------------------------------------------------
// Paths — HOME is set to AGENT_DIR by start.sh (per-agent isolation)
// -------------------------------------------------------------------------

const HERE = import.meta.dir ?? dirname(new URL(import.meta.url).pathname)
const HOME = process.env.HOME ?? process.env.AGENT_DIR ?? ''

// .env lives at AGENT_DIR root (same file Python MCP server uses)
const ENV_PATH = join(HOME, '.env')
// State file under AGENT_DIR/.claude/ to avoid git-tracking noise
const STATE_FILE = join(HOME, '.claude', 'ig_channel_state.json')

function log(msg: string) {
  const ts = new Date().toISOString()
  process.stderr.write(`[ig-channel ${ts.slice(11, 19)}] ${msg}\n`)
  try {
    appendFileSync(join(HERE, 'debug.log'), `${ts} ${msg}\n`, 'utf8')
  } catch {
    // logging must never break the plugin
  }
}

// -------------------------------------------------------------------------
// Tiny .env reader (no extra deps — keeps install minimal)
// -------------------------------------------------------------------------

function readEnv(path: string): Record<string, string> {
  if (!existsSync(path)) return {}
  const result: Record<string, string> = {}
  for (const rawLine of readFileSync(path, 'utf8').split('\n')) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const m = line.match(/^([A-Z0-9_]+)\s*=\s*(.*)$/i)
    if (!m) continue
    let v = m[2].trim()
    if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
      v = v.slice(1, -1)
    }
    result[m[1]] = v
  }
  return result
}

const env = readEnv(ENV_PATH)
// Credentials are `let`: the OAuth tools write them into .env while this plugin is already
// running; reading .env once at start would leave a freshly connected Instagram without Direct
// until the agent happened to restart. refreshEnvIfChanged() picks them up on the next poll.
let IG_TOKEN = env.INSTAGRAM_ACCESS_TOKEN ?? ''
let IG_USER_ID = env.INSTAGRAM_USER_ID ?? ''
let IG_PAGE_ID = env.INSTAGRAM_PAGE_MESSAGING_ID ?? ''

// Facebook goes straight to Graph — there is no queue for it (see file header).
let FB_TOKEN = env.FACEBOOK_PAGE_TOKEN ?? ''
let FB_PAGE_ID = env.FACEBOOK_PAGE_ID ?? ''
const GRAPH = env.FACEBOOK_GRAPH_URL ?? 'https://graph.facebook.com/v21.0'

// Your own events queue (a small HTTPS service that receives Meta's webhook and hands the events out;
// the contract is in channel/README.md). Empty = no Instagram polling.
let EVENTS_ENDPOINT = env.INSTAGRAM_EVENTS_URL ?? ''
const IG_GRAPH = env.INSTAGRAM_GRAPH_URL ?? 'https://graph.instagram.com/v21.0'
const POLL_INTERVAL_MS = 5000
// The first poll waits while Claude Code is still starting: a channel notification that arrives then is
// lost, and the queue has already acked the event (a DM handed over right after connect would never
// reach the agent). Events just wait in the queue meanwhile.
const STARTUP_GRACE_MS = Math.max(0, Number(env.INSTAGRAM_STARTUP_GRACE_S ?? 60) || 0) * 1000
const POLL_BATCH_MAX = 50

// A manager answering from the account pauses the agent in that dialog — see handover.ts.
const HANDOVER = defaultPaths(HOME)
let PAUSE_HOURS = pauseHours(env)

// The pulse (state of the last polls) and the stale-DM cut-off — see pulse.ts.
let MAX_DM_AGE_MIN = maxDmAgeMin(env)
const PULSE_PATH = pulsePath(HOME)
const pulse = newPulse(Date.now(), process.pid)
let queueError = ''
function savePulse() {
  try {
    writePulse(PULSE_PATH, pulse)
  } catch (err) {
    log(`pulse write failed: ${err}`)
  }
}

function noteSent(mid: string, to: string, text: string) {
  try {
    recordSent(HANDOVER, mid, to, text)
  } catch (err) {
    log(`sent.jsonl write failed: ${err}`)
  }
}

const OWN_IDS = new Set<string>()
function rebuildOwnIds() {
  OWN_IDS.clear()
  if (IG_USER_ID) OWN_IDS.add(IG_USER_ID)
  if (IG_PAGE_ID) OWN_IDS.add(IG_PAGE_ID)
  if (FB_PAGE_ID) OWN_IDS.add(FB_PAGE_ID)
}
rebuildOwnIds()

function envMtime(): number {
  try {
    return statSync(ENV_PATH).mtimeMs
  } catch {
    return 0
  }
}
let envMtimeMs = envMtime()

/** Re-read .env when it changed — a fresh OAuth token starts working within one poll. */
function refreshEnvIfChanged() {
  const m = envMtime()
  if (m === envMtimeMs) return
  envMtimeMs = m
  const fresh = readEnv(ENV_PATH)
  const hadIg = IG_TOKEN
  const hadFb = FB_TOKEN
  IG_TOKEN = fresh.INSTAGRAM_ACCESS_TOKEN ?? ''
  IG_USER_ID = fresh.INSTAGRAM_USER_ID ?? ''
  IG_PAGE_ID = fresh.INSTAGRAM_PAGE_MESSAGING_ID ?? ''
  FB_TOKEN = fresh.FACEBOOK_PAGE_TOKEN ?? ''
  FB_PAGE_ID = fresh.FACEBOOK_PAGE_ID ?? ''
  EVENTS_ENDPOINT = fresh.INSTAGRAM_EVENTS_URL ?? ''
  PAUSE_HOURS = pauseHours(fresh)
  MAX_DM_AGE_MIN = maxDmAgeMin(fresh)
  rebuildOwnIds()
  if (IG_TOKEN !== hadIg) {
    log(IG_TOKEN ? `.env: Instagram token ${hadIg ? 'replaced' : 'appeared'} — IG user ${IG_USER_ID || '?'}, polling the queue with it now`
                 : '.env: Instagram token removed — Instagram side idle')
  }
  if (FB_TOKEN !== hadFb) log(FB_TOKEN ? '.env: Facebook Page token updated' : '.env: Facebook Page token removed')
}

if (!IG_TOKEN || !IG_USER_ID) {
  log('WARNING: INSTAGRAM_ACCESS_TOKEN/USER_ID missing from .env — Instagram side idle until OAuth')
}
if (!EVENTS_ENDPOINT) {
  log('INSTAGRAM_EVENTS_URL not set — Instagram DMs/comments are not polled (Facebook polling and the reply tool still work)')
}
if (!FB_TOKEN || !FB_PAGE_ID) {
  log('WARNING: FACEBOOK_PAGE_TOKEN/PAGE_ID missing from .env — Facebook side idle until OAuth')
}

// Which platform an inbound id came from, so `reply` sends back the way the
// message arrived instead of guessing. Rebuilt as events land; an id we have
// never seen falls back to Instagram, which is how it behaved before Facebook
// existed here.
const ORIGIN = new Map<string, 'ig' | 'fb'>()

// -------------------------------------------------------------------------
// State (dedup by message_id / comment_id)
// -------------------------------------------------------------------------

type StateMap = Record<string, true>

function loadState(): StateMap {
  if (!existsSync(STATE_FILE)) return {}
  try {
    return JSON.parse(readFileSync(STATE_FILE, 'utf8'))
  } catch {
    return {}
  }
}

function saveState(state: StateMap) {
  try {
    // Ensure .claude dir exists (may not exist on very first run)
    mkdirSync(dirname(STATE_FILE), { recursive: true })
  } catch { /* ignore */ }
  writeFileSync(STATE_FILE, JSON.stringify(state, null, 2), 'utf8')
}

const state: StateMap = loadState()

// -------------------------------------------------------------------------
// MCP Server
// -------------------------------------------------------------------------

const mcp = new Server(
  { name: 'instagram-dm', version: '1.0.0' },
  {
    capabilities: {
      tools: {},
      experimental: {
        'claude/channel': {},
      },
    },
    instructions: [
      'Instagram DM + comments channel. Inbound events arrive as <channel source="instagram-dm" kind="dm|comment" chat_id="..." user_id="..." user="..." ts="..." [message_id="..." | comment_id="..." media_id="..."]>...</channel>.',
      '',
      'For DMs: chat_id is the sender id (IGSID on Instagram, PSID on Messenger) — reply via the `reply` tool with the same id. The tool routes to the platform the message came from; you do not choose.',
      'For comments: kind="comment" is Instagram — `instagram_reply_comment(comment_id, text)`; kind="fb_comment" is a Facebook Page post — `facebook_reply_comment(comment_id, text)`.',
      '',
      "Photos, voice messages, videos and files sent in Direct are downloaded before you see the DM: image_path is the first photo, image_paths lists every photo (comma-separated) — Read each one; file_path / file_paths hold video, audio and other files. A DM with no text arrives as a placeholder such as «(фото без підпису)». attachment_urls (space-separated) are the ones we could not download — fetch them yourself if you need them; attachment_kinds lists Meta's type for every attachment (image, audio, video, file, share, ig_reel, story_mention…).",
      '',
      'A manager can take a dialog over: when someone answers a customer from the Instagram account itself (the app or Meta Business Suite), that dialog pauses for you — the customer\'s new messages are held, not delivered, and `reply` to that chat_id is refused — until INSTAGRAM_HUMAN_PAUSE_HOURS (24 by default) after the manager\'s last message, or until the owner hands it back. The first message after the pause carries human_context: what the manager and the customer wrote meanwhile — continue from there and never repeat what the manager already said. Owner asks to give a dialog back, or to stop answering someone: `python skills/instagram/dm_pause.py resume <chat_id>` / `pause <chat_id>`; `status` lists paused dialogs.',
      '',
      'Always reply through the `reply` tool — Claude Code transcript output does not reach Instagram. The token may expire (60 days) or be invalidated (error 190); when that happens, re-OAuth via the social-media MCP tool `instagram_get_auth_url` then `instagram_exchange_code(code)`.',
    ].join('\n'),
  },
)

// -------------------------------------------------------------------------
// Tools — only `reply` (DM out). Comments replies live in social-media MCP.
// -------------------------------------------------------------------------

mcp.setRequestHandler(ListToolsRequestSchema, async () => ({
  tools: [
    {
      name: 'reply',
      description:
        'Reply with an Instagram DM. Pass `recipient_id` from the inbound <channel> tag\'s chat_id (= sender IGSID). Must be within 24h of recipient\'s last message to you. Text only — a picture (price list, mockup) goes through the social-media MCP tool `instagram_send_dm` with `image_path` or `image_url`.',
      inputSchema: {
        type: 'object',
        properties: {
          recipient_id: {
            type: 'string',
            description: 'Sender IGSID from the inbound channel meta.chat_id / user_id',
          },
          text: {
            type: 'string',
            description: 'Reply text',
          },
        },
        required: ['recipient_id', 'text'],
      },
    },
  ],
}))

mcp.setRequestHandler(CallToolRequestSchema, async (req) => {
  const args = (req.params.arguments ?? {}) as Record<string, unknown>
  try {
    switch (req.params.name) {
      case 'reply': {
        const recipientId = String(args.recipient_id ?? '')
        const text = String(args.text ?? '')
        if (!recipientId || !text) {
          throw new Error('recipient_id and text are required')
        }
        const paused = activePause(loadPaused(HANDOVER), recipientId)
        if (paused) throw new Error(refusal(recipientId, paused))
        // Send it back the way it came in. Replying to a Messenger PSID through
        // the Instagram API fails with an unhelpful error, and the agent has no
        // way to know which platform a bare id belongs to.
        if (ORIGIN.get(recipientId) === 'fb') {
          if (!FB_TOKEN || !FB_PAGE_ID) {
            throw new Error('FACEBOOK_PAGE_TOKEN/PAGE_ID missing — run facebook_get_auth_url to connect')
          }
          const fr = await fetch(`${GRAPH}/${FB_PAGE_ID}/messages`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              recipient: { id: recipientId },
              message: { text },
              messaging_type: 'RESPONSE',
              access_token: FB_TOKEN,
            }),
          })
          const fd = (await fr.json()) as any
          if (fd?.error) {
            const msg = fd.error.message ?? String(fd.error)
            const code = fd.error.code
            if (code === 190) {
              throw new Error(
                `Page token invalidated (190): "${msg}". Re-OAuth via social-media MCP: facebook_get_auth_url → facebook_exchange_code.`,
              )
            }
            if (code === 10 || String(msg).includes('24')) {
              throw new Error(
                `Outside the 24-hour window: "${msg}". Do not retry — escalate to the owner in Telegram instead.`,
              )
            }
            throw new Error(`Facebook API error ${code ?? ''}: ${msg}`)
          }
          return {
            content: [{ type: 'text', text: `Messenger sent. message_id=${fd?.message_id ?? '?'}` }],
          }
        }
        if (!IG_TOKEN || !IG_USER_ID) {
          throw new Error('INSTAGRAM_ACCESS_TOKEN/USER_ID missing — run instagram_get_auth_url to connect')
        }
        // Noted BEFORE the send: Meta's echo of this message may reach the queue before the
        // response does, and an echo we cannot match reads as a manager taking the dialog over.
        noteSent('', recipientId, text)
        const r = await fetch(`${IG_GRAPH}/${IG_USER_ID}/messages?access_token=${encodeURIComponent(IG_TOKEN)}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            recipient: { id: recipientId },
            message: { text },
          }),
        })
        const bodyText = await r.text()
        let data: any
        try {
          data = JSON.parse(bodyText)
        } catch {
          throw new Error(`Instagram returned non-JSON (HTTP ${r.status}): ${bodyText.slice(0, 200)}`)
        }
        if (data?.error) {
          const msg = data.error.message ?? String(data.error)
          const code = data.error.code
          if (code === 190) {
            throw new Error(
              `Token invalidated (190): "${msg}". Re-OAuth via social-media MCP: instagram_get_auth_url → instagram_exchange_code.`,
            )
          }
          const sub = data.error.error_subcode
          // 100/2534037 on every send — another app connected to the account
          // owns the dialog (Conversation Routing). Only the owner's Meta settings can change that.
          if (sub === 2534037 || String(msg).includes('thread owner')) {
            throw new Error(
              `Instagram не дає писати в цей діалог: ним керує інший застосунок, підключений до акаунта (Conversation Routing). Повтор не допоможе. Власнику: Meta Business Suite → Налаштування → Розширені налаштування повідомлень (Advanced messaging / Conversation routing) → застосунком за замовчуванням для Instagram поставити свій застосунок (або вимкнути інший застосунок для Direct). Meta: ${code}/${sub}: ${msg}`,
            )
          }
          if (code === 10 || sub === 2534022) {
            throw new Error(`Outside the 24-hour window: "${msg}". Do not retry — escalate to the owner in Telegram instead.`)
          }
          throw new Error(`Instagram API error ${code ?? ''}/${sub ?? ''}: ${msg}`)
        }
        const msgId = data?.message_id ?? data?.id ?? '?'
        if (msgId !== '?') noteSent(String(msgId), recipientId, text)
        return {
          content: [{ type: 'text', text: `DM sent. message_id=${msgId}` }],
        }
      }
      default:
        throw new Error(`Unknown tool: ${req.params.name}`)
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err)
    return {
      content: [{ type: 'text', text: `ERROR: ${msg}` }],
      isError: true,
    }
  }
})

// -------------------------------------------------------------------------
// Facebook — polled straight from Graph, because no queue exists for it
// -------------------------------------------------------------------------

async function graph(path: string, params: Record<string, string>): Promise<any> {
  const url = new URL(`${GRAPH}${path}`)
  for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v)
  url.searchParams.set('access_token', FB_TOKEN)
  const r = await fetch(url.toString(), { method: 'GET' })
  const body = (await r.json()) as any
  if (body?.error) {
    const code = body.error.code
    const msg = body.error.message ?? String(body.error)
    if (code === 190) {
      log('FB page token invalidated (190) — re-OAuth via facebook_get_auth_url')
    } else {
      log(`FB graph ${path} error ${code ?? r.status}: ${String(msg).slice(0, 160)}`)
    }
    return null
  }
  return body
}

/** Inbound Messenger messages, newest conversations first. */
async function fetchFacebookMessages(): Promise<QueueEvent[]> {
  if (!FB_TOKEN || !FB_PAGE_ID) return []
  const body = await graph(`/${FB_PAGE_ID}/conversations`, {
    fields: 'participants,updated_time,messages.limit(10){id,message,from,created_time}',
    limit: '20',
    platform: 'messenger',
  })
  const out: QueueEvent[] = []
  for (const convo of body?.data ?? []) {
    for (const m of convo?.messages?.data ?? []) {
      const fromId = String(m?.from?.id ?? '')
      // Our own outbound sits in the same thread; skip it or the agent answers itself.
      if (!fromId || fromId === FB_PAGE_ID) continue
      if (!m?.message) continue
      out.push({
        kind: 'fb_dm',
        sender_id: fromId,
        username: m?.from?.name,
        text: String(m.message),
        created_at: Math.floor(new Date(m.created_time ?? Date.now()).getTime() / 1000),
        raw: { message: { mid: String(m.id ?? '') } },
      })
    }
  }
  return out
}

/** Comments under the Page's own posts. */
async function fetchFacebookComments(): Promise<QueueEvent[]> {
  if (!FB_TOKEN || !FB_PAGE_ID) return []
  const body = await graph(`/${FB_PAGE_ID}/feed`, {
    fields: 'id,comments.limit(25){id,message,from,created_time}',
    limit: '15',
  })
  const out: QueueEvent[] = []
  for (const post of body?.data ?? []) {
    for (const c of post?.comments?.data ?? []) {
      const fromId = String(c?.from?.id ?? '')
      if (!fromId || fromId === FB_PAGE_ID) continue
      if (!c?.message) continue
      out.push({
        kind: 'fb_comment',
        sender_id: fromId,
        username: c?.from?.name,
        text: String(c.message),
        comment_id: String(c.id ?? ''),
        media_id: String(post.id ?? ''),
        created_at: Math.floor(new Date(c.created_time ?? Date.now()).getTime() / 1000),
      })
    }
  }
  return out
}

// -------------------------------------------------------------------------
// Queue polling — pushes notifications/claude/channel for new events
// -------------------------------------------------------------------------

type QueueEvent = {
  kind?: string
  recipient_id?: string
  sender_id?: string
  text?: string
  username?: string
  comment_id?: string
  media_id?: string
  created_at?: number
  raw?: { message?: { mid?: string } }
  /** DM media from the queue: Meta's type + a CDN url (photo-only DMs carry text ''). */
  attachments?: Array<{ type?: string; url?: string }>
  /** kind=echo: Meta's sending app, when the echo names one (diagnostics only). */
  app_id?: string
}

function eventUid(ev: QueueEvent): string {
  if (ev.kind === 'comment' || ev.kind === 'fb_comment') return `c:${ev.comment_id ?? ''}`
  const mid = ev.raw?.message?.mid
  if (mid) return `m:${mid}`
  return `x:${ev.sender_id ?? ''}:${ev.created_at ?? ''}`
}

async function fetchEvents(): Promise<QueueEvent[]> {
  if (!EVENTS_ENDPOINT) {
    // No queue configured: Instagram DMs/comments are not polled (Facebook and the reply tool still work).
    queueError = ''
    return []
  }
  if (!IG_TOKEN) {
    queueError = 'no token'
    return []
  }
  try {
    const url = new URL(EVENTS_ENDPOINT)
    url.searchParams.set('access_token', IG_TOKEN)
    url.searchParams.set('ack', 'true')
    url.searchParams.set('max', String(POLL_BATCH_MAX))
    // What the account itself sent, too — a manager's message pauses the dialog (handover.ts).
    url.searchParams.set('echo', '1')
    const r = await fetch(url.toString(), { method: 'GET' })
    if (r.status === 401) {
      queueError = '401'
      log('token invalidated (401) — re-OAuth needed via social-media MCP instagram_get_auth_url')
      return []
    }
    if (!r.ok) {
      queueError = `HTTP ${r.status}`
      log(`queue HTTP ${r.status}: ${(await r.text()).slice(0, 160)}`)
      return []
    }
    const body = (await r.json()) as { events?: QueueEvent[] }
    queueError = ''
    return body?.events ?? []
  } catch (err) {
    queueError = `fetch: ${err instanceof Error ? err.message : String(err)}`.slice(0, 160)
    log(`queue fetch error: ${err instanceof Error ? err.message : String(err)}`)
    return []
  }
}

// -------------------------------------------------------------------------
// Direct media — a photo can be the whole message (a mockup, an order): download it so the
// agent can Read it, the same way the Telegram plugin hands over image_path.
// -------------------------------------------------------------------------

// Outside ~/.claude on purpose: a Read under .claude/ makes Claude Code re-attach .claude/CLAUDE.md with
// every @-import as nested memory (hundreds of K tokens) — same move as the Telegram inbox.
const INBOX_DIR = join(HOME, 'inbox', 'instagram-dm')
const MEDIA_MAX_BYTES = 25 * 1024 * 1024
const MEDIA_TIMEOUT_MS = 20_000

const EXT_BY_MIME: Record<string, string> = {
  'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/png': 'png', 'image/webp': 'webp',
  'image/gif': 'gif', 'image/heic': 'heic', 'image/heif': 'heif',
  'video/mp4': 'mp4', 'video/quicktime': 'mov', 'video/webm': 'webm',
  'audio/mpeg': 'mp3', 'audio/mp4': 'm4a', 'audio/aac': 'aac', 'audio/ogg': 'ogg',
  'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/webm': 'weba',
  'application/pdf': 'pdf',
}
const EXT_BY_TYPE: Record<string, string> = { image: 'jpg', video: 'mp4', audio: 'm4a' }
// Someone else's post, reel or story passed along — not a file the customer made.
const SHARE_TYPES = new Set(['share', 'ig_reel', 'reel', 'story_mention', 'ig_post', 'ig_story', 'post'])

/** A filesystem-safe stand-in for the message id (mids are long base64 with shared prefixes). */
function safeMid(mid: string): string {
  return createHash('sha1').update(mid).digest('hex').slice(0, 12)
}

function isImage(type: string, mime: string): boolean {
  return mime ? mime.startsWith('image/') : type === 'image' || type === 'animated_image'
}

/** What the attachment is, for the placeholder: image / video / audio / file / share. */
function mediaCategory(type: string, mime: string): string {
  if (SHARE_TYPES.has(type)) return 'share'
  if (isImage(type, mime)) return 'image'
  if (mime.startsWith('video/') || type === 'video') return 'video'
  if (mime.startsWith('audio/') || type === 'audio') return 'audio'
  return 'file'
}

function ukPlural(n: number, one: string, few: string, many: string): string {
  const d10 = n % 10, d100 = n % 100
  if (d10 === 1 && d100 !== 11) return one
  if (d10 >= 2 && d10 <= 4 && (d100 < 12 || d100 > 14)) return few
  return many
}

/** «(фото без підпису)», «(2 фото)», «(голосове повідомлення)», «(відео)», «(файл)», … */
function mediaPlaceholder(categories: string[]): string {
  const count = (k: string) => categories.filter((c) => c === k).length
  const images = count('image'), audios = count('audio'), videos = count('video')
  const files = count('file'), shares = count('share')
  if (images === 1 && categories.length === 1) return '(фото без підпису)'
  const parts: string[] = []
  if (images) parts.push(images === 1 ? 'фото' : `${images} фото`)
  if (audios) parts.push(audios === 1 ? 'голосове повідомлення' : `${audios} ${ukPlural(audios, 'голосове', 'голосові', 'голосових')}`)
  if (videos) parts.push(videos === 1 ? 'відео' : `${videos} відео`)
  if (files) parts.push(files === 1 ? 'файл' : `${files} ${ukPlural(files, 'файл', 'файли', 'файлів')}`)
  if (shares) parts.push('поширений допис/рілс')
  return parts.length ? `(${parts.join(', ')})` : '(вкладення)'
}

/** One attachment to INBOX_DIR, or null (bad status, too big, timeout) — never throws. */
async function downloadMedia(url: string, base: string, i: number, type: string): Promise<{ path: string; mime: string } | null> {
  try {
    const r = await fetch(url, { redirect: 'follow', signal: AbortSignal.timeout(MEDIA_TIMEOUT_MS) })
    if (!r.ok || !r.body) {
      log(`media ${i}: HTTP ${r.status}`)
      return null
    }
    const declared = Number(r.headers.get('content-length') ?? 0)
    if (declared > MEDIA_MAX_BYTES) {
      log(`media ${i}: ${declared} B is over the ${MEDIA_MAX_BYTES} B cap — left as a url`)
      return null
    }
    const chunks: Uint8Array[] = []
    let total = 0
    const reader = r.body.getReader()
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      total += value.byteLength
      if (total > MEDIA_MAX_BYTES) {
        try { await reader.cancel() } catch { /* already closed */ }
        log(`media ${i}: passed the ${MEDIA_MAX_BYTES} B cap while downloading — left as a url`)
        return null
      }
      chunks.push(value)
    }
    const mime = (r.headers.get('content-type') ?? '').split(';')[0].trim().toLowerCase()
    const ext = EXT_BY_MIME[mime] ?? EXT_BY_TYPE[type] ?? 'bin'
    mkdirSync(INBOX_DIR, { recursive: true })
    const path = join(INBOX_DIR, `${base}-${i}.${ext}`)
    writeFileSync(path, Buffer.concat(chunks))
    return { path, mime }
  } catch (err) {
    log(`media ${i}: download failed — ${err instanceof Error ? err.message : String(err)}`)
    return null
  }
}

/** Something the account itself sent: the agent's own reply, or a person — then the dialog pauses. */
function handleEcho(ev: QueueEvent) {
  const to = String(ev.recipient_id ?? '')
  const mid = String(ev.raw?.message?.mid ?? '')
  if (!to || !mid) return
  const uid = `e:${mid}`
  if (state[uid]) return
  state[uid] = true
  const at = (ev.created_at ?? Math.floor(Date.now() / 1000)) * 1000
  const text = (ev.text ?? '').trim()
  if (isOwnEcho(HANDOVER, mid, to, text, at)) return
  const kinds = (ev.attachments ?? []).map((a) => mediaCategory(String(a.type ?? 'file').toLowerCase(), ''))
  const shown = text || (kinds.length ? mediaPlaceholder(kinds) : '(без тексту)')
  // The same words the agent itself sent here a moment ago: a person duplicated our message.
  // Said first in the line, so the agent reading human_context never takes the copy for its own.
  const twin = ourSameText(HANDOVER, to, text, at)
  const said = twin
    ? `[копія мого повідомлення ${new Date(Number(twin.ts ?? at)).toISOString().slice(11, 19)} UTC — надіслав менеджер, не я] ${shown}`
    : shown
  const e = pauseForHuman(HANDOVER, to, said, at, PAUSE_HOURS)
  log(
    `echo from a person (app ${ev.app_id ?? '?'}) → dialog ${to} paused until ${e.until ?? 'the owner resumes it'}` +
      (twin ? ` — the same words the agent sent (mid …${String(twin.mid).slice(-12)}): a person duplicated it` : ''),
  )
}

async function deliver(ev: QueueEvent) {
  if (ev.kind === 'echo') return handleEcho(ev)
  const text = (ev.text ?? '').trim()
  const senderId = String(ev.sender_id ?? '')
  const attachments = (ev.attachments ?? []).filter(
    (a) => typeof a?.url === 'string' && a.url.startsWith('https://'),
  )
  if ((!text && !attachments.length) || !senderId) return
  if (OWN_IDS.has(senderId)) return

  const uid = eventUid(ev)
  if (uid && state[uid]) return
  if (isStale(ev.created_at, MAX_DM_AGE_MIN, Date.now())) {
    // After an outage: not answered at all rather than answered days late.
    if (uid) state[uid] = true
    pulse.skipped_stale += 1
    pulse.skipped_at = Date.now()
    log(`${ev.kind ?? 'dm'} skipped (stale, ${new Date((ev.created_at ?? 0) * 1000).toISOString()} > ${MAX_DM_AGE_MIN} min): ${senderId} → ${text.slice(0, 40)}`)
    return
  }
  // Marked BEFORE the first await: a download can outlive the poll interval, and the next
  // poll must never hand the same DM to the agent a second time.
  if (uid) state[uid] = true
  ORIGIN.set(senderId, (ev.kind ?? '').startsWith('fb') ? 'fb' : 'ig')

  // Instagram Direct only: a dialog a manager took over is theirs until the pause ends.
  let humanContext: string | undefined
  if ((ev.kind ?? 'dm') === 'dm') {
    const at = (ev.created_at ?? Math.floor(Date.now() / 1000)) * 1000
    const shown = text || mediaPlaceholder(attachments.map((a) => mediaCategory(String(a.type ?? 'file').toLowerCase(), '')))
    const gate = clientMessage(HANDOVER, senderId, shown, at)
    if (gate.hold) {
      log(`dm held: ${senderId} is with a manager until ${gate.until ?? 'the owner resumes it'} → ${shown.slice(0, 60)}`)
      return
    }
    humanContext = gate.context
  }

  const tsIso = new Date((ev.created_at ?? Math.floor(Date.now() / 1000)) * 1000).toISOString()
  const meta: Record<string, string> = {
    kind: ev.kind ?? 'dm',
    chat_id: senderId,
    user_id: senderId,
    user: ev.username ?? senderId,
    ts: tsIso,
  }
  if (ev.kind === 'comment') {
    if (ev.comment_id) meta.comment_id = String(ev.comment_id)
    if (ev.media_id) meta.media_id = String(ev.media_id)
  } else {
    const mid = ev.raw?.message?.mid
    if (mid) meta.message_id = mid
    if (humanContext) meta.human_context = humanContext
  }

  let content = text
  let saved = 0
  if (attachments.length) {
    const base = safeMid(ev.raw?.message?.mid || uid || `${senderId}:${ev.created_at ?? Date.now()}`)
    const images: string[] = []
    const files: string[] = []
    const failed: string[] = []
    const categories: string[] = []
    for (const [i, a] of attachments.entries()) {
      const type = String(a.type ?? 'file').toLowerCase()
      const got = await downloadMedia(a.url as string, base, i, type)
      categories.push(mediaCategory(type, got?.mime ?? ''))
      if (!got) {
        failed.push(a.url as string)
        continue
      }
      ;(isImage(type, got.mime) ? images : files).push(got.path)
    }
    saved = images.length + files.length
    if (!content) content = mediaPlaceholder(categories)
    // Same keys and format as the Telegram plugin's albums (patches/telegram_plugin.py).
    meta.attachment_kinds = attachments.map((a) => String(a.type ?? 'file')).join(',')
    if (images.length) meta.image_path = images[0]
    if (images.length > 1) meta.image_paths = images.join(',')
    if (files.length) meta.file_path = files[0]
    if (files.length > 1) meta.file_paths = files.join(',')
    if (failed.length) meta.attachment_urls = failed.join(' ')
  }

  log(`${meta.kind} in: ${senderId} → ${content.slice(0, 60)}`
    + (attachments.length ? ` [${attachments.length} attachment(s), saved ${saved}]` : ''))

  const payload = {
    method: 'notifications/claude/channel' as const,
    params: { content, meta },
  }

  void mcp
    .notification(payload)
    .then(() => {
      pulse.delivered_at = Date.now()
      pulse.delivered += 1
      log('notification delivered')
    })
    .catch((err) => {
      log(`notification deliver FAILED: ${err}`)
    })
}

async function pollOnce() {
  refreshEnvIfChanged()
  // Instagram from the queue, Facebook straight from Graph. One failing side
  // must not silence the other: a dead Page token used to be the kind of thing
  // that quietly stopped Instagram too.
  const [queued, fbDms, fbComments] = await Promise.all([
    fetchEvents().catch((e) => { log(`ig queue failed: ${e}`); return [] as QueueEvent[] }),
    fetchFacebookMessages().catch((e) => { log(`fb dms failed: ${e}`); return [] as QueueEvent[] }),
    fetchFacebookComments().catch((e) => { log(`fb comments failed: ${e}`); return [] as QueueEvent[] }),
  ])
  const events = [...queued, ...fbDms, ...fbComments]
  if (!events.length) return
  log(`got ${events.length} new event(s) (ig-queue ${queued.length}, fb ${fbDms.length}+${fbComments.length})`)
  // In order, one at a time: a DM's text and the photo after it must reach the agent in the
  // order they were sent, and a download in flight holds the next event (pollBusy guards ticks).
  for (const ev of events) {
    try {
      await deliver(ev)
    } catch (err) {
      log(`deliver failed: ${err}`)
    }
  }
  try {
    saveState(state)
  } catch (err) {
    log(`state save failed: ${err}`)
  }
}

// -------------------------------------------------------------------------
// Bootstrap
// -------------------------------------------------------------------------

await mcp.connect(new StdioServerTransport())
log(`instagram-dm channel server started (stdio) — IG user ${IG_USER_ID || '(not connected)'}, polling every ${POLL_INTERVAL_MS / 1000}s after ${STARTUP_GRACE_MS / 1000}s`)

let pollBusy = false
async function pollTick() {
  if (pollBusy) return
  pollBusy = true
  try {
    await pollOnce()
  } finally {
    pollBusy = false
    notePoll(pulse, queueError, Date.now())
    savePulse()
  }
}
let pollTimer: ReturnType<typeof setInterval> | undefined
// INSTAGRAM_CHANNEL_POLL=off (process env of one session, never .env): this session keeps the reply
// tool but leaves the queue to another session — the queue acks on fetch, so two pollers would split
// the DMs between two sessions.
const POLL_OFF = process.env.INSTAGRAM_CHANNEL_POLL === 'off'
if (POLL_OFF) log('INSTAGRAM_CHANNEL_POLL=off — tools only, another session polls the queue')
const startTimer = setTimeout(() => {
  if (POLL_OFF) return
  void pollTick()
  pollTimer = setInterval(pollTick, POLL_INTERVAL_MS)
}, STARTUP_GRACE_MS)

function stopPolling() {
  clearTimeout(startTimer)
  if (pollTimer) clearInterval(pollTimer)
}

// Graceful shutdown — Claude Code closes stdin to terminate the plugin.
process.stdin.on('end', () => {
  stopPolling()
  log('stdin EOF — shutting down')
  process.exit(0)
})
process.on('SIGTERM', () => { stopPolling(); process.exit(0) })
process.on('SIGINT', () => { stopPolling(); process.exit(0) })

process.on('unhandledRejection', (err) => { log(`unhandled rejection: ${err}`) })
process.on('uncaughtException', (err) => { log(`uncaught exception: ${err}`) })
