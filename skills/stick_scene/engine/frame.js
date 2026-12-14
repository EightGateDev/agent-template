/* stick_scene: the video frame. Builds the beats of a story into a timeline and draws any moment of it.
   __setup(story, narr) -> { ok, errors } | { ok, total, segments }   (narr: { "<segment key>": seconds of voice })
   __frame(t) draws the frame at t seconds; render.mjs screenshots #frame after each call.
   Segment keys are shared with handler.py: b<beat>:intro, b<beat>:s<item>, b<beat>:end, b<beat>:scene. */
(function () {
  // Brisk on purpose (owner, 17.11: the first version was «дуже повільні»): a step lasts as long as its caption
  // takes to read at ~30 characters a second, never under 1.6 s or over 3 s.
  const INTRO = 0.6, END = 1.8, END_MID = 1.2, LEAD = 0.3, TAIL = 0.9, PAD = 0.35, FADE = 0.2;
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const seg = (u, a, b) => clamp((u - a) / (b - a), 0, 1);
  const readDur = (c) => clamp(0.85 + String(c || '').replace(/\*\*/g, '').length * 0.032, 1.6, 3.0);
  const beats = [];
  let total = 0, lastCap = null, lastDots = null;
  const esc = (s) => String(s).replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[ch]);
  // **word** in a caption gets a highlighter stroke.
  const marked = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, '<mark>$1</mark>');
  const plain = (s) => String(s || '').replace(/\*\*/g, '');

  function capSize(s) {
    const n = plain(s).length;
    return n <= 55 ? 48 : n <= 90 ? 42 : n <= 130 ? 37 : 33;
  }

  window.__setup = async function (story, narr) {
    narr = narr || {};
    try {
      await Promise.all([document.fonts.load("400 24px 'Balsamiq Sans'"), document.fonts.load("700 24px 'Balsamiq Sans'")]);
    } catch (e) {}
    const errors = [];
    const title = String(story.title || '').trim();
    const tEl = document.getElementById('title');
    tEl.innerHTML = title ? `<span>${esc(title)}</span>` : '';
    tEl.style.fontSize = (title.length > 38 ? 42 : 52) + 'px';
    document.getElementById('frame').classList.toggle('notitle', !title);
    const nd = (key, base) => (narr[key] ? Math.max(base, narr[key] + PAD) : base);
    let t = 0;
    const nBeats = (story.beats || []).length;
    (story.beats || []).forEach((b, bi) => {
      const where = story.beats.length > 1 ? `сцена ${bi + 1}: ` : '';
      if (b.scheme) {
        const sc = Object.assign({ presenter: story.presenter }, b.scheme);
        const items = Array.isArray(sc.items) ? sc.items : [];
        const segs = [];
        let lt = 0;
        const push = (key, d, caption, step) => {
          segs.push({ key, t0: lt, t1: lt + d, caption, step });
          lt += d;
        };
        push(`b${bi}:intro`, nd(`b${bi}:intro`, INTRO), (sc.intro && sc.intro.caption) || '', -1);
        items.forEach((it, i) => {
          const cap = (it && (it.caption || it.text)) || '';
          push(`b${bi}:s${i}`, nd(`b${bi}:s${i}`, readDur(cap)), cap, i);
        });
        const last = bi === nBeats - 1;
        push(`b${bi}:end`, nd(`b${bi}:end`, last ? END : END_MID), (sc.end && sc.end.caption) || '', items.length);
        const timing = {
          intro: [segs[0].t0, segs[0].t1],
          steps: segs.slice(1, -1).map((s) => [s.t0, s.t1]),
          end: [segs[segs.length - 1].t0, lt],
          dur: lt,
          last,
        };
        const id = `__scheme_${bi}`;
        const res = window.STICK_SCHEME.build(id, sc, timing);
        if (!res.ok) {
          res.errors.forEach((e) => errors.push(where + e));
          return;
        }
        window.STICK_SCHEME.setFirst(id, bi === 0);
        beats.push({ kind: 'scheme', id, t0: t, t1: t + lt, n: items.length, segs: segs.map((s) => Object.assign({}, s, { t0: s.t0 + t, t1: s.t1 + t })) });
        t += lt;
      } else if (b.scene) {
        const def = (window.SCENES || {})[b.id];
        if (!def || typeof def.draw !== 'function') {
          errors.push(`${where}у файлі сценки немає SCENES['${b.id}'] з draw() — перевір id і помилки вище`);
          return;
        }
        const dur = Number(def.dur) > 0 ? Number(def.dur) : 6;
        const key = `b${bi}:scene`;
        let len = LEAD + dur + TAIL;
        if (narr[key]) {
          len = Math.max(len, narr[key] + 0.8);
        }
        beats.push({ kind: 'scene', id: b.id, lead: LEAD, dur, t0: t, t1: t + len, n: 0, segs: [{ key, t0: t, t1: t + len, caption: b.caption || '', step: -1 }] });
        t += len;
      } else {
        errors.push(`${where}потрібно scheme або scene`);
      }
    });
    if (!errors.length && !beats.length) {
      errors.push('порожня історія: beats не має жодної сцени');
    }
    if (errors.length) {
      return { ok: false, errors };
    }
    total = t;
    const stage = document.getElementById('stage');
    for (const bt of beats) {
      const cv = document.createElement('canvas');
      stage.appendChild(cv);
      cv.style.display = 'block';
      // Schemes draw their own floor under their own camera; free scenes keep the stage's ground.
      window.STICK.add(cv, bt.id, bt.kind === 'scheme' ? { always: true, t0: 0, ground: false, floor: false } : { always: true, t0: 0 });
      cv.style.display = 'none';
      bt.cv = cv;
    }
    return { ok: true, total, segments: beats.flatMap((b) => b.segs.map((s) => ({ key: s.key, t0: s.t0, t1: s.t1, caption: s.caption }))) };
  };

  window.__frame = function (t) {
    const bt = beats.find((b) => t >= b.t0 && t < b.t1) || beats[beats.length - 1];
    for (const b of beats) {
      const show = b === bt ? 'block' : 'none';
      if (b.cv.style.display !== show) {
        b.cv.style.display = show;
      }
    }
    const lt = t - bt.t0;
    if (bt.kind === 'scheme') {
      window.STICK.at(bt.cv, { u: clamp(lt / (bt.t1 - bt.t0), 0, 0.99999), t, n: 0, since: 99 });
    } else if (lt < bt.lead) {
      window.STICK.at(bt.cv, { idle: t, since: 99 });
    } else if (lt < bt.lead + bt.dur) {
      window.STICK.at(bt.cv, { u: (lt - bt.lead) / bt.dur, t, n: 0 });
    } else {
      window.STICK.at(bt.cv, { idle: t, since: lt - bt.lead - bt.dur });
    }
    const sg = bt.segs.find((s) => t >= s.t0 && t < s.t1) || bt.segs[bt.segs.length - 1];
    const cap = document.getElementById('capt');
    if (sg.caption !== lastCap) {
      cap.innerHTML = marked(sg.caption);
      cap.parentElement.style.fontSize = capSize(sg.caption) + 'px';
      lastCap = sg.caption;
    }
    const prev = bt.segs[bt.segs.indexOf(sg) - 1];
    const same = prev && prev.caption === sg.caption;
    const kc = same ? 1 : clamp((t - sg.t0) / FADE, 0, 1);
    cap.style.opacity = kc.toFixed(3);
    cap.style.transform = `translateY(${((1 - kc) * (1 - kc) * 26).toFixed(1)}px)`;
    cap.style.setProperty('--hl', seg(t, sg.t0 + 0.2, sg.t0 + 0.55).toFixed(3));
    // the title pops in with a highlighter stroke, the bar on top shows how much is left
    const tEl = document.getElementById('title');
    const kt = seg(t, 0, 0.3);
    tEl.style.transform = `scale(${(0.9 + 0.1 * (1 - (1 - kt) * (1 - kt))).toFixed(3)})`;
    tEl.style.opacity = kt.toFixed(3);
    tEl.style.setProperty('--hl', seg(t, 0.15, 0.6).toFixed(3));
    document.getElementById('prog').style.width = (clamp(t / total, 0, 1) * 100).toFixed(2) + '%';
    const dots = document.getElementById('dots');
    const key = bt.kind === 'scheme' && bt.n > 1 ? `${bt.id}:${sg.step}` : '';
    if (key !== lastDots) {
      lastDots = key;
      dots.innerHTML = '';
      if (key) {
        for (let i = 0; i < bt.n; i++) {
          const d = document.createElement('i');
          d.className = 'dot' + (i < sg.step ? ' done' : i === sg.step ? ' on' : '');
          dots.appendChild(d);
        }
      }
    }
  };

  window.__total = () => total;
})();
