#!/usr/bin/env node
// stick_scene renderer: a story JSON -> a silent MP4 + its timeline, or a contact sheet PNG, or just a check.
//   node render.mjs --story s.json [--narr n.json] --out v.mp4 --timeline t.json [--fps 30]
//   node render.mjs --story s.json [--narr n.json] --sheet sheet.png
//   node render.mjs --story s.json --check
// Prints one JSON line: {ok:true, …} or {ok:false, errors:[…]}. Exit 3 = the story needs fixing, 1/4 = our side.
// Needs `playwright` (NODE_PATH) with its headless shell (PLAYWRIGHT_BROWSERS_PATH) and ffmpeg on PATH.
import { createRequire } from 'node:module';
import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { resolve, dirname, extname, sep, delimiter } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import { cpus } from 'node:os';

const SKILL = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const MIME = { '.js': 'text/javascript', '.mjs': 'text/javascript', '.html': 'text/html', '.ttf': 'font/ttf', '.json': 'application/json' };
const SIZE = 1080;
// The page is laid out at 1080 and captured smaller: 720 is plenty for a phone and capture is most of the time.
const OUT = Math.max(360, Math.min(1080, Number(process.env.STICK_OUT || 720)));
// Frames are captured by several pages at once (8-core builder: 1080p 74 ms/frame on one page, 720p 23 ms on four).
const WORKERS = Math.max(1, Math.min(4, Number(process.env.STICK_WORKERS || cpus().length - 1)));

const args = {};
for (let i = 2; i < process.argv.length; i++) {
  const k = process.argv[i].replace(/^--/, '');
  const v = process.argv[i + 1];
  if (v === undefined || v.startsWith('--')) {
    args[k] = true;
  } else {
    args[k] = v;
    i++;
  }
}

let browser = null;
function say(o) {
  process.stdout.write(JSON.stringify(o) + '\n');
}
async function fail(code, errors) {
  say({ ok: false, errors });
  if (browser) {
    await browser.close().catch(() => {});
  }
  process.exit(code);
}

function playwright() {
  const tries = [process.cwd(), ...(process.env.NODE_PATH || '').split(delimiter).filter(Boolean).map((p) => resolve(p, '..'))];
  for (const base of tries) {
    try {
      return createRequire(resolve(base, 'x.js'))('playwright');
    } catch {}
  }
  return null;
}

function ffmpeg(argv) {
  const ff = spawn(process.env.STICK_FFMPEG || 'ffmpeg', ['-hide_banner', '-loglevel', 'error', '-y', ...argv], { stdio: ['pipe', 'ignore', 'pipe'] });
  let err = '';
  ff.stderr.on('data', (d) => {
    err += d;
  });
  const done = new Promise((r) => ff.on('close', (code) => r({ code, err })));
  const write = async (buf) => {
    if (!ff.stdin.write(buf)) {
      await new Promise((r) => ff.stdin.once('drain', r));
    }
  };
  return { write, end: () => ff.stdin.end(), done };
}

async function main() {
  if (!args.story) {
    return fail(1, ['need --story <file.json>']);
  }
  const story = JSON.parse(readFileSync(args.story, 'utf8'));
  const narr = args.narr ? JSON.parse(readFileSync(args.narr, 'utf8')) : {};
  const pw = playwright();
  if (!pw) {
    return fail(1, ['playwright не знайдено: перевір STICK_RENDER_HOME / NODE_PATH (install_runtime.sh)']);
  }
  // No vsync in a headless capture loop: every frame would otherwise wait for the next 60 Hz tick.
  browser = await pw.chromium.launch({ headless: true, args: ['--disable-frame-rate-limit', '--disable-gpu-vsync'] });
  const errs = [];
  const scenes = (story.beats || []).map((b) => (b && b.scene ? resolve(String(b.scene)) : null));
  for (let i = 0; i < scenes.length; i++) {
    if (scenes[i] && !existsSync(scenes[i])) {
      return fail(3, [`сцена ${i + 1}: файлу ${scenes[i]} немає`]);
    }
  }
  async function openPage() {
    const page = await browser.newPage({ viewport: { width: SIZE, height: SIZE }, deviceScaleFactor: 1 });
    page.on('pageerror', (e) => errs.push(e.message));
    page.on('console', (m) => {
      if (m.type() === 'error' && !/favicon/.test(m.text())) {
        errs.push(m.text());
      }
    });
    await page.route('http://stick.local/**', async (route) => {
      const u = new URL(route.request().url());
      let p = null;
      const m = u.pathname.match(/^\/scene\/(\d+)\.js$/);
      if (m) {
        p = scenes[Number(m[1])];
      } else if (/^\/(engine|vendor)\//.test(u.pathname)) {
        const f = resolve(SKILL, '.' + decodeURIComponent(u.pathname));
        if (f.startsWith(SKILL + sep)) {
          p = f;
        }
      }
      if (!p || !existsSync(p)) {
        return route.fulfill({ status: 404, body: 'not found' });
      }
      return route.fulfill({ path: p, contentType: MIME[extname(p)] || 'application/octet-stream' });
    });
    await page.goto('http://stick.local/engine/page.html');
    for (let i = 0; i < scenes.length; i++) {
      if (scenes[i]) {
        await page.addScriptTag({ url: `http://stick.local/scene/${i}.js` }).catch((e) => errs.push(`сцена ${i + 1}: ${e.message}`));
      }
    }
    if (errs.length) {
      return { page, setup: { ok: false, errors: errs.map((e) => `помилка в коді сценки: ${e}`) } };
    }
    const setup = await page.evaluate(([s, n]) => window.__setup(s, n), [story, narr]);
    const cdp = await page.context().newCDPSession(page);
    const shot = async (scale) => {
      const r = await cdp.send('Page.captureScreenshot', { format: 'jpeg', quality: 90, clip: { x: 0, y: 0, width: SIZE, height: SIZE, scale: scale ?? OUT / SIZE }, optimizeForSpeed: true });
      return Buffer.from(r.data, 'base64');
    };
    return { page, setup, shot };
  }
  const first = await openPage();
  const { page, setup } = first;
  if (!setup.ok || errs.length) {
    return fail(3, [...(setup.errors || []), ...errs]);
  }
  if (args.check) {
    say({ ok: true, total: setup.total, segments: setup.segments });
    return browser.close();
  }
  const shot = () => first.shot(1);

  if (args.sheet) {
    const times = [];
    for (const s of setup.segments) {
      const d = s.t1 - s.t0;
      if (/:scene$/.test(s.key)) {
        for (const k of [0.15, 0.3, 0.45, 0.6, 0.75, 0.9]) {
          times.push(s.t0 + d * k);
        }
      } else {
        times.push(s.t0 + Math.min(1.4, d * 0.8));
      }
    }
    const pick = times.length <= 12 ? times : times.filter((_, i) => i % Math.ceil(times.length / 12) === 0);
    const cols = Math.min(4, pick.length), rows = Math.ceil(pick.length / cols);
    const ff = ffmpeg(['-f', 'image2pipe', '-c:v', 'mjpeg', '-i', '-', '-vf', `scale=400:400,tile=${cols}x${rows}:padding=10:margin=10:color=white`, '-frames:v', '1', resolve(args.sheet)]);
    let last = null;
    for (const t of pick) {
      await page.evaluate((x) => window.__frame(x), t);
      last = await shot();
      await ff.write(last);
    }
    for (let i = pick.length; i < cols * rows; i++) {
      await ff.write(last);
    }
    ff.end();
    const r = await ff.done;
    await browser.close();
    if (r.code !== 0) {
      return fail(4, ['ffmpeg: ' + r.err.slice(-400)]);
    }
    if (errs.length) {
      return fail(3, errs);
    }
    return say({ ok: true, sheet: resolve(args.sheet), moments: pick.map((t) => Math.round(t * 10) / 10), total: setup.total });
  }

  if (!args.out) {
    return fail(1, ['need --out <video.mp4> (or --sheet / --check)']);
  }
  const fps = Number(args.fps || 30);
  const frames = Math.ceil(setup.total * fps);
  const started = Date.now();
  const pages = [first];
  for (let w = 1; w < WORKERS; w++) {
    const p = await openPage();
    if (!p.setup.ok) {
      return fail(3, p.setup.errors || errs);
    }
    pages.push(p);
  }
  // JPEG frames are full-range; phones and Telegram expect limited-range yuv420p, or blacks and whites shift.
  const ff = ffmpeg(['-f', 'image2pipe', '-framerate', String(fps), '-c:v', 'mjpeg', '-i', '-', '-vf', 'scale=in_range=full:out_range=limited,format=yuv420p', '-color_range', 'tv', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '21', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', resolve(args.out)]);
  // Each page takes every WORKERS-th frame; frames go to ffmpeg strictly in order.
  const ready = new Map();
  let next = 0;
  let writing = Promise.resolve();
  const flush = () => {
    writing = writing.then(async () => {
      while (ready.has(next)) {
        const buf = ready.get(next);
        ready.delete(next);
        next++;
        await ff.write(buf);
      }
    });
    return writing;
  };
  await Promise.all(pages.map(async (p, w) => {
    for (let i = w; i < frames && !errs.length; i += pages.length) {
      while (i - next > pages.length * 12) {
        await writing;
        await new Promise((r) => setTimeout(r, 2));
      }
      await p.page.evaluate((x) => window.__frame(x), i / fps);
      ready.set(i, await p.shot());
      flush();
    }
  }));
  await flush();
  ff.end();
  const r = await ff.done;
  await browser.close();
  browser = null;
  if (errs.length) {
    return fail(3, errs.map((e) => `помилка під час анімації: ${e}`));
  }
  if (r.code !== 0) {
    return fail(4, ['ffmpeg: ' + r.err.slice(-400)]);
  }
  if (args.timeline) {
    writeFileSync(args.timeline, JSON.stringify({ total: setup.total, fps, frames, segments: setup.segments }));
  }
  say({ ok: true, out: resolve(args.out), total: setup.total, frames, size: OUT, workers: pages.length, render_s: Math.round((Date.now() - started) / 100) / 10 });
}

main().catch((e) => fail(1, [String((e && e.stack) || e)]));
