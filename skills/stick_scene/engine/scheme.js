/* stick_scene: animated schemes in the stick-scene ink style.
   STICK_SCHEME.build(id, scheme, timing) registers window.SCENES[id] and returns { ok, errors, layout }.
   timing is in beat-local seconds: { intro: [t0, t1], steps: [[t0, t1], …] one per item, end: [t0, t1], dur, last }.
   The board is drawn under a camera that flies to the card being explained and pulls back for the finale. Every
   card has an icon medal, and a little figure peeks over its corner, pops up when its card comes, acts it out and
   then watches the others. The presenter, if any, stands in the bottom-left corner in screen space.
   Load after stick.js (window.RIG), layout.js (window.STICK_LAYOUT) and icons.js (window.STICK_ICONS). */
(function () {
  const R = window.RIG, L = window.STICK_LAYOUT, IC = window.STICK_ICONS;
  const { C, E, P, mix, fig, inkFill, rr, ln, poly, seg, breathe, clamp, lerp, L2, partial, strokePath, arrowHead, sparks, pole, toLocal, circle, hash, wline } = R;
  const PAPER = '#fffdf8';
  const BOLD = (s) => `700 ${s}px 'Balsamiq Sans', 'Comic Sans MS', system-ui, sans-serif`;
  const PAL = [
    { fill: '#fef3c7', chip: '#fde68a' },
    { fill: '#e0f2fe', chip: '#bae6fd' },
    { fill: '#dcfce7', chip: '#bbf7d0' },
    { fill: '#fce7f3', chip: '#fbcfe8' },
    { fill: '#ede9fe', chip: '#ddd6fe' },
    { fill: '#ffedd5', chip: '#fed7aa' },
    { fill: '#ccfbf1', chip: '#99f6e4' },
    { fill: '#ffe4e6', chip: '#fecdd3' },
  ];
  const BALL = '#fcd34d', WIN = '#bbf7d0', WIN_INK = '#15803d';
  const BOT = { ink: '#d97757', far: '#e8b7a3', col: '#d97757', dark: '#a8553a' };
  // Screen space = the stage at zoom 1, in world units. The camera keeps what it shows inside these boxes.
  const VIEW = { x0: -186, x1: 186, y0: -195, y1: 30 };
  const VIEW_HOST = { x0: -122, x1: 186, y0: -195, y1: 30 };
  const HOST = { x: -164, s: 0.8 };
  const MOVE = 0.55; // seconds the camera takes to fly to the next card
  const AS = 0.5; // actors' scale
  const REG = {};

  let mg = null;
  function measure(s, size) {
    mg = mg || document.createElement('canvas').getContext('2d');
    mg.font = BOLD(size);
    return mg.measureText(s).width;
  }
  function btext(g, s, x, y, size, col, align) {
    g.font = BOLD(size);
    g.fillStyle = col || C.ink;
    g.textAlign = align || 'center';
    g.textBaseline = 'alphabetic';
    g.fillText(s, x, y);
  }
  const along = (pts, k) => {
    const p = partial(pts, clamp(k, 0.0001, 1));
    return p[p.length - 1];
  };
  const bump = (x) => (x <= 0 || x >= 1 ? 0 : Math.sin(Math.PI * x));
  const viewport = (presenter) => Object.assign({}, presenter === 'none' ? VIEW : VIEW_HOST);
  function rgba(hex, a) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
  }
  // The outline of a rounded rectangle as a polyline, clockwise from the top-left, so it can be drawn on.
  function perimeter(x, y, w, h, r) {
    const pts = [];
    const arc = (cx, cy, a0) => {
      for (let i = 0; i <= 6; i++) {
        const a = a0 + (i / 6) * (Math.PI / 2);
        pts.push([cx + Math.cos(a) * r, cy + Math.sin(a) * r]);
      }
    };
    arc(x + w - r, y + r, -Math.PI / 2);
    arc(x + w - r, y + h - r, 0);
    arc(x + r, y + h - r, Math.PI / 2);
    arc(x + r, y + r, Math.PI);
    pts.push([x + w - r, y]);
    return pts;
  }

  // ------------------------------------------------------------------ build
  function build(id, scheme, timing) {
    const lay = L.layout(scheme, measure);
    if (!lay.ok) {
      return { ok: false, errors: lay.errors };
    }
    const presenter = scheme.presenter || 'none';
    const X = { id, lay, timing, form: lay.form, presenter, V: viewport(presenter) };
    X.cards = cardsOf(lay);
    X.cams = cameras(X);
    X.doodles = doodles(lay);
    REG[id] = X;
    (window.SCENES = window.SCENES || {})[id] = {
      dur: timing.dur,
      width: L.WIDTH,
      label: scheme.title || 'scheme',
      draw(g, S) {
        draw(g, S, X);
      },
    };
    return { ok: true, layout: lay };
  }

  // Which card belongs to which step, its colours and its actor.
  function cardsOf(lay) {
    const out = [];
    const colour = (k) => PAL[((k % PAL.length) + PAL.length) % PAL.length];
    for (const n of lay.nodes) {
      if (n.kind === 'when') {
        continue;
      }
      let step = n.i, pal = colour(n.i);
      if (lay.form === 'compare') {
        pal = n.kind === 'head' ? colour(n.col * 3 + 1) : n.kind === 'crit' ? { fill: '#f5f5f4', chip: '#e7e5e4' } : { fill: '#ffffff', chip: '#f5f5f4' };
      }
      const mode = actMode(n.icon);
      out.push({ n, step, pal, mode, bot: n.icon === 'robot', hat: !!(n.actor && hash(n.i * 7.3 + (n.col || 0) * 3.1 + 2) > 0.62) });
    }
    return out;
  }
  function actMode(icon) {
    if (['check', 'trophy', 'star', 'smile', 'gift', 'rocket', 'flag'].includes(icon)) {
      return 'cheer';
    }
    if (['chat', 'phone', 'mail'].includes(icon)) {
      return 'phone';
    }
    if (['bulb', 'question', 'search', 'warning'].includes(icon)) {
      return 'think';
    }
    if (['money', 'heart', 'key', 'apple', 'coffee', 'camera', 'cart', 'gift'].includes(icon)) {
      return 'hold';
    }
    if (!icon || ['person', 'team', 'robot'].includes(icon)) {
      return 'wave';
    }
    return 'point';
  }

  // ------------------------------------------------------------------ camera
  function unionBox(boxes) {
    return boxes.reduce((a, b) => ({ x0: Math.min(a.x0, b.x0), y0: Math.min(a.y0, b.y0), x1: Math.max(a.x1, b.x1), y1: Math.max(a.y1, b.y1) }), { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity });
  }
  const boxOf = (n, m = 5) => ({ x0: n.x - m, y0: n.y - (n.crown || 0) - m, x1: n.x + n.w + m, y1: n.y + n.h + m });
  function focusBoxOf(X, i) {
    const lay = X.lay;
    if (lay.form === 'compare') {
      return unionBox(lay.nodes.filter((n) => n.i === i).map((n) => boxOf(n, 6)));
    }
    if (lay.form === 'funnel') {
      const l = lay.extras.levels.find((v) => v.i === i);
      const ch = L.chipOf(l.iconR);
      const vw = l.value ? measure(l.value, 14) : 0;
      return { x0: Math.min(l.cx - l.topW / 2, l.iconX - ch) - 6, y0: l.y - 8, x1: Math.max(l.cx + l.topW / 2, l.valueX + vw) + 6, y1: l.y + l.h + 8 };
    }
    const own = lay.nodes.filter((n) => n.i === i && n.kind !== 'head');
    const parts = own.map((n) => boxOf(n, 6));
    if (lay.form === 'timeline') {
      const ax = lay.extras.axis;
      parts.push({ x0: ax.points[i] - 8, y0: ax.y - 8, x1: ax.points[i] + 8, y1: ax.y + 8 });
    }
    return unionBox(parts);
  }
  function cameras(X) {
    const V = X.V, B = X.lay.bounds;
    const vw = V.x1 - V.x0, vh = V.y1 - V.y0, vcx = (V.x0 + V.x1) / 2, vcy = (V.y0 + V.y1) / 2;
    const zOver = Math.min((vw * 0.94) / (B.x1 - B.x0), (vh * 0.94) / (B.y1 - B.y0), 1.25);
    const over = { fx: (B.x0 + B.x1) / 2, fy: (B.y0 + B.y1) / 2, z: zOver, sx: vcx, sy: vcy };
    const steps = X.timing.steps.map((_, i) => {
      const fb = focusBoxOf(X, i);
      const w = fb.x1 - fb.x0, h = fb.y1 - fb.y0;
      const fit = Math.min((vw * 0.9) / w, (vh * 0.9) / h);
      const want = Math.min((vw * 0.62) / w, (vh * 0.6) / h);
      const z = Math.min(fit, Math.max(zOver * 1.12, Math.min(want, zOver * 1.9, 1.85)));
      return { fx: (fb.x0 + fb.x1) / 2, fy: (fb.y0 + fb.y1) / 2, z, sx: vcx, sy: vcy, box: fb };
    });
    return { over, steps };
  }
  function blend(a, b, k) {
    return { fx: lerp(a.fx, b.fx, k), fy: lerp(a.fy, b.fy, k), z: a.z * Math.pow(b.z / a.z, k), sx: lerp(a.sx, b.sx, k), sy: lerp(a.sy, b.sy, k) };
  }
  // A move between far-apart cards pulls back a little on the way, like a camera operator would.
  function swoop(a, b, k) {
    const c = blend(a, b, E.io(k));
    const d = Math.hypot(b.fx - a.fx, b.fy - a.fy) * Math.min(a.z, b.z);
    c.z *= 1 - 0.16 * clamp(d / 240, 0, 1) * Math.sin(Math.PI * k);
    return c;
  }
  const PUSH = 0.05;
  function cameraAt(X, T) {
    const tm = X.timing, cams = X.cams, n = tm.steps.length;
    let c;
    if (!n || T < tm.steps[0][0]) {
      c = Object.assign({}, cams.over);
      c.z *= lerp(0.93, 1, E.out(seg(T, 0, tm.intro[1])));
    } else if (T < tm.end[0]) {
      let i = tm.steps.findIndex(([a, b]) => T >= a && T < b);
      i = i < 0 ? n - 1 : i;
      const [a, b] = tm.steps[i];
      const from = i === 0 ? cams.over : Object.assign({}, cams.steps[i - 1], { z: cams.steps[i - 1].z * (1 + PUSH) });
      const k = seg(T, a, a + MOVE);
      c = k < 1 ? swoop(from, cams.steps[i], k) : Object.assign({}, cams.steps[i]);
      c.z *= 1 + PUSH * E.sm(seg(T, a + MOVE, b));
    } else {
      const last = cams.steps[n - 1];
      const from = Object.assign({}, last, { z: last.z * (1 + PUSH) });
      const k = seg(T, tm.end[0], tm.end[0] + 0.6);
      c = k < 1 ? swoop(from, cams.over, k) : Object.assign({}, cams.over);
      c.z *= 1 + 0.03 * E.sm(seg(T, tm.end[0] + 0.6, tm.end[1]));
      if (!tm.last) {
        c.z *= 1 + 2.4 * E.in(seg(T, tm.end[1] - 0.35, tm.end[1]));
      }
    }
    c.screen = (p) => [c.sx + (p[0] - c.fx) * c.z, c.sy + (p[1] - c.fy) * c.z];
    return c;
  }
  function applyCam(g, c) {
    g.translate(c.sx, c.sy);
    g.scale(c.z, c.z);
    g.translate(-c.fx, -c.fy);
  }

  // ------------------------------------------------------------------ background: faint doodles of the topic, with parallax
  function doodles(lay) {
    const B = lay.bounds;
    const icons = [...new Set(lay.nodes.map((n) => n.icon).filter(Boolean))];
    if (!icons.length) {
      icons.push('star', 'bulb');
    }
    const out = [];
    for (let j = 0; j < 22 && out.length < 12; j++) {
      const x = lerp(B.x0 - 70, B.x1 + 70, hash(j * 3.1 + 1.7)), y = lerp(B.y0 - 50, B.y1 + 50, hash(j * 5.7 + 2.3));
      if (lay.nodes.some((n) => x > n.x - 18 && x < n.x + n.w + 18 && y > n.y - n.crown - 18 && y < n.y + n.h + 18)) {
        continue;
      }
      out.push({ x, y, icon: icons[out.length % icons.length], r: 7 + hash(j + 0.4) * 4, rot: (hash(j + 9.1) - 0.5) * 0.7, ph: hash(j + 4.2) * 6 });
    }
    return out;
  }
  function background(g, X, cam, t) {
    const B = X.lay.bounds;
    const k = 0.45;
    const c = { fx: lerp((B.x0 + B.x1) / 2, cam.fx, k), fy: lerp((B.y0 + B.y1) / 2, cam.fy, k), z: 1 + (cam.z - 1) * k, sx: cam.sx, sy: cam.sy };
    g.save();
    applyCam(g, c);
    g.globalAlpha *= 0.11;
    for (const d of X.doodles) {
      g.save();
      g.translate(d.x, d.y + Math.sin(t * 0.9 + d.ph) * 2);
      g.rotate(d.rot);
      IC.draw(g, d.icon, 0, 0, d.r, t + d.ph, { bg: PAPER });
      g.restore();
    }
    g.restore();
    // a few sparkles twinkling on the paper
    g.save();
    for (let j = 0; j < 7; j++) {
      const x = lerp(-180, 180, hash(j * 2.3 + 5)), y = lerp(-190, 20, hash(j * 4.1 + 1));
      const a = Math.pow(Math.max(0, Math.sin(t * 1.3 + j * 1.7)), 3) * 0.45;
      if (a > 0.02) {
        g.globalAlpha = a;
        ln(g, x - 3, y, x + 3, y, 1.2, '#f59e0b');
        ln(g, x, y - 3, x, y + 3, 1.2, '#f59e0b');
      }
    }
    g.restore();
  }

  // ------------------------------------------------------------------ cards
  function ghost(g, n, a) {
    if (a <= 0) {
      return;
    }
    g.save();
    g.globalAlpha *= a;
    g.setLineDash([5, 4]);
    rr(g, n.x, n.y, n.w, n.h, Math.min(9, n.h / 2));
    g.strokeStyle = '#cbc6bd';
    g.lineWidth = 1.5;
    g.stroke();
    g.setLineDash([]);
    g.restore();
  }
  // s: { k: draw-in 0..1, act: 0..1 (being explained), done: 0..1, t, pal, fill (override), win, bounce, num }
  function card(g, n, s) {
    const r = Math.min(9, n.h / 2);
    ghost(g, n, 1 - clamp(s.k * 2, 0, 1));
    if (s.k <= 0) {
      return;
    }
    const kOut = E.out(seg(s.k, 0, 0.45));
    const kFill = E.io(seg(s.k, 0.2, 0.62));
    const kText = seg(s.k, 0.45, 0.95);
    const pop = 1 + 0.07 * bump(seg(s.k, 0.55, 1)) + 0.028 * s.act * (0.5 + 0.5 * Math.sin(s.t * 4.2)) + 0.07 * (s.bounce || 0);
    g.save();
    g.translate(n.cx, n.cy);
    g.scale(pop, pop);
    g.translate(-n.cx, -n.cy);
    // halo rings while it is being explained
    if (s.act > 0.01) {
      for (let j = 0; j < 2; j++) {
        const q = ((s.t * 0.9 + j * 0.5) % 1);
        const m = 2 + q * 9;
        g.save();
        g.globalAlpha *= s.act * (1 - q) * 0.9;
        rr(g, n.x - m, n.y - m, n.w + 2 * m, n.h + 2 * m, r + m);
        g.strokeStyle = s.pal.chip;
        g.lineWidth = 2.4;
        g.stroke();
        g.restore();
      }
    }
    const fill = s.win > 0 ? WIN : s.fill || s.pal.fill;
    if (kFill > 0) {
      g.save();
      g.globalAlpha *= clamp(kFill * 1.5, 0, 1);
      rr(g, n.x + 2.6, n.y + 3, n.w, n.h, r);
      g.fillStyle = 'rgba(20,20,20,0.82)';
      g.fill();
      g.restore();
      g.save();
      rr(g, n.x, n.y, n.w, n.h, r);
      g.clip();
      g.fillStyle = PAPER;
      g.fillRect(n.x - 1, n.y - 1, n.w + 2, n.h + 2);
      g.fillStyle = fill;
      g.fillRect(n.x - 1, n.y - 1, (n.w + 2) * kFill, n.h + 2);
      g.restore();
    }
    const lw = 1.9 + 0.7 * s.act;
    if (kOut >= 1) {
      rr(g, n.x, n.y, n.w, n.h, r);
      inkFill(g, null, lw, s.win > 0 ? WIN_INK : C.ink);
    } else {
      strokePath(g, partial(perimeter(n.x, n.y, n.w, n.h, r), kOut), lw, C.ink);
    }
    // the text, line by line
    if (kText > 0) {
      let y = n.y + n.padTop;
      n.lines.forEach((line, j) => {
        const q = seg(kText, j * 0.15, j * 0.15 + 0.55);
        if (q > 0) {
          g.save();
          g.globalAlpha *= q;
          btext(g, line, n.cx, y + n.lineH / 2 + n.size * 0.36 + (1 - E.out(q)) * 5, n.size, s.win > 0 ? '#14532d' : C.ink);
          g.restore();
        }
        y += n.lineH;
      });
    }
    // the medal: icon (or the number) on the top edge
    const showNum = n.num != null && !n.icon;
    if (n.chip && (n.icon || showNum)) {
      const z = E.back(seg(s.k, 0.3, 0.72));
      if (z > 0.01) {
        const cy = n.y + 1;
        g.save();
        g.translate(n.cx, cy);
        g.scale(z, z);
        circle(g, 0, 0, n.chip);
        inkFill(g, s.pal.chip, 1.8);
        if (n.icon) {
          IC.draw(g, n.icon, 0, 0, n.iconR * 0.9, s.t * (0.6 + 0.6 * s.act), { bg: s.pal.chip });
        } else {
          btext(g, String(n.num), 0, n.chip * 0.38, n.chip * 1.15);
        }
        g.restore();
      }
    }
    // the step number in the corner, turning into a tick when the step is done
    if (n.num != null && !showNum) {
      const z = E.back(seg(s.k, 0.6, 0.95));
      if (z > 0.01) {
        const bx = n.x + 3, by = n.y + 3, br = 7.2;
        g.save();
        g.translate(bx, by);
        g.scale(z, z);
        circle(g, 0, 0, br);
        const d = s.done || 0;
        inkFill(g, d > 0.5 ? '#22c55e' : C.ink, 1.4, C.ink);
        if (d > 0.5) {
          strokePath(g, partial([[-3.4, 0.2], [-0.8, 2.8], [3.6, -2.6]], clamp((d - 0.5) * 2.4, 0.05, 1)), 1.9, '#ffffff');
        } else {
          btext(g, String(n.num), 0, 3.6, 10, '#ffffff');
        }
        g.restore();
      }
    }
    g.restore();
    // a burst of sparks as it lands
    if (s.k > 0.5 && s.k < 1) {
      const q = seg(s.k, 0.5, 1);
      g.save();
      g.globalAlpha *= 1 - q;
      for (let j = 0; j < 8; j++) {
        const a = (j / 8) * Math.PI * 2 + 0.3;
        const rx = n.w / 2 + 4 + q * 12, ry = n.h / 2 + 4 + q * 10;
        const x0 = n.cx + Math.cos(a) * rx, y0 = n.cy + Math.sin(a) * ry;
        ln(g, x0, y0, x0 + Math.cos(a) * 5, y0 + Math.sin(a) * 5, 1.5, '#f59e0b');
      }
      g.restore();
    }
  }

  // ------------------------------------------------------------------ actors peeking over the cards
  // s: { up 0..1, mode, t, look (-1..1), cheer 0..1, act 0..1, bot, hat, icon, sad }
  function actor(g, n, s) {
    if (!n.actor || s.up <= 0.001) {
      return;
    }
    const ax = n.x + n.w - 13;
    const base = n.y - 9 + 110.5 * AS;
    const hop = -Math.abs(Math.sin(s.t * 7)) * 3.5 * s.cheer;
    const feet = lerp(base + 36, base, clamp(s.up, 0, 1.2)) + hop;
    let pose = breathe(P({ head: [s.look * 5, -116], hF: [6, -60], hB: [-5, -60] }), s.t + n.i);
    let wave = 0, held = null, above = null;
    const act = s.act;
    if (act > 0) {
      let p = null;
      if (s.mode === 'wave') {
        wave = act;
      } else if (s.mode === 'cheer') {
        p = P({ hF: [15, -137 + Math.sin(s.t * 9) * 3], hB: [-13, -135 - Math.sin(s.t * 9) * 3], head: [0, -117] });
      } else if (s.mode === 'phone') {
        p = P({ hF: [8, -113], head: [4 + Math.sin(s.t * 3) * 1.5, -116], hB: [-6, -62] });
        held = 'phone';
      } else if (s.mode === 'think') {
        p = P({ hF: [7, -104], head: [3, -115], hB: [-8, -96] });
        above = s.icon === 'bulb' ? 'bulb' : 'question';
      } else if (s.mode === 'hold') {
        p = P({ hF: [12, -134], head: [3, -117], hB: [-6, -62] });
        held = s.icon;
      } else {
        p = P({ hF: [-24, -100 + Math.sin(s.t * 5) * 2], head: [-5, -114], hB: [-6, -62] });
      }
      if (p) {
        pose = mix(pose, p, act);
      }
    }
    if (s.cheer > 0) {
      pose = mix(pose, P({ hF: [15, -138], hB: [-13, -136], head: [0, -117] }), s.cheer);
    }
    if (s.sad > 0) {
      pose = mix(pose, P({ hF: [10, -70], hB: [-9, -70], head: [3, -108] }), s.sad);
    }
    const o = { s: AS, shadow: false, wave, wt: s.t * 1.4, hat: s.hat && !s.bot };
    if (s.bot) {
      Object.assign(o, { ink: BOT.ink, far: BOT.far, bot: { col: BOT.col, dark: BOT.dark, glow: 0.3 + 0.7 * act, blink: s.t, happy: s.cheer > 0.5 } });
    }
    g.save();
    g.beginPath();
    g.rect(n.x - 40, n.y - 80, n.w + 80, 80 + n.h * 0.45);
    g.clip();
    const J = fig(g, pose, ax, feet, o);
    g.restore();
    if (held && act > 0.4) {
      const h = J.w.handF;
      g.save();
      g.globalAlpha *= seg(act, 0.4, 0.8);
      if (held === 'phone') {
        rr(g, h[0] - 2.2, h[1] - 4.5, 4.4, 7.4, 1.2);
        inkFill(g, C.ink, 1);
      } else {
        IC.draw(g, held, h[0], h[1] - 5, 5.5, s.t, { bg: PAPER });
      }
      g.restore();
    }
    if (above && act > 0.3) {
      const hd = J.w.head;
      const z = E.back(seg(act, 0.3, 0.8));
      g.save();
      g.translate(hd[0] + 4, hd[1] - 11 + Math.sin(s.t * 3) * 1.2);
      g.scale(z, z);
      IC.draw(g, above, 0, 0, 5.2, s.t, { bg: PAPER });
      g.restore();
    }
  }

  // ------------------------------------------------------------------ links, balls, trails
  function ghostLink(g, pts, a) {
    if (a <= 0) {
      return;
    }
    g.save();
    g.globalAlpha *= a * 0.9;
    g.setLineDash([3, 5]);
    strokePath(g, pts, 1.4, '#cbc6bd');
    g.setLineDash([]);
    g.restore();
  }
  function link(g, pts, k, t, flow) {
    if (k <= 0) {
      return;
    }
    const path = partial(pts, k);
    strokePath(g, path, 2.2, C.ink);
    const p1 = path[path.length - 1], p0 = path[path.length - 2] || pts[0];
    if (Math.hypot(p1[0] - p0[0], p1[1] - p0[1]) > 0.01) {
      arrowHead(g, p1, Math.atan2(p1[1] - p0[1], p1[0] - p0[0]), 7.5, 2.2);
    }
    // once drawn, little dots keep flowing along it
    if (flow && k >= 1) {
      for (let j = 0; j < 2; j++) {
        const q = (t * 0.7 + j * 0.5) % 1;
        const p = along(pts, q);
        g.save();
        g.globalAlpha *= 0.55 * Math.sin(Math.PI * q);
        circle(g, p[0], p[1], 1.8);
        g.fillStyle = '#f59e0b';
        g.fill();
        g.restore();
      }
    }
  }
  function ball(g, pts, k) {
    if (k <= 0 || k >= 1) {
      return;
    }
    for (let j = 4; j >= 1; j--) {
      const q = k - j * 0.045;
      if (q <= 0) {
        continue;
      }
      const p = along(pts, E.io(q));
      g.save();
      g.globalAlpha *= 0.12 * (5 - j);
      circle(g, p[0], p[1], 4.6 - j * 0.6);
      g.fillStyle = BALL;
      g.fill();
      g.restore();
    }
    const p = along(pts, E.io(k));
    circle(g, p[0], p[1], 4.8);
    inkFill(g, BALL, 1.5);
    circle(g, p[0] - 1.4, p[1] - 1.4, 1.2);
    g.fillStyle = '#ffffff';
    g.fill();
  }

  // ------------------------------------------------------------------ one frame
  function draw(g, S, X) {
    const tm = X.timing;
    const T = S.on ? S.u * tm.dur : 0;
    const t = S.t || T;
    const st = tm.steps, n = st.length;
    const cur = st.findIndex(([a, b]) => T >= a && T < b);
    const ctx = {
      T, t, cur, n,
      start: (i) => (i < 0 ? tm.intro[0] : i < n ? st[i][0] : tm.end[0]),
      next: (i) => (i < n - 1 ? st[i + 1][0] : tm.end[0]),
      cam: cameraAt(X, T),
    };
    const fadeOut = tm.last ? 1 - seg(T, tm.dur - 0.32, tm.dur) : 1 - seg(T, tm.dur - 0.3, tm.dur);
    g.save();
    g.globalAlpha *= fadeOut;
    background(g, X, ctx.cam, t);
    g.save();
    applyCam(g, ctx.cam);
    FORMS[X.form](g, X, ctx);
    g.restore();
    if (X.presenter !== 'none') {
      host(g, S, X, ctx);
    }
    if (tm.last) {
      confetti(g, T - (tm.end[0] + 0.45), tm.end[1] - tm.end[0]);
    }
    g.restore();
  }

  // The state of card c at time T: how far it is drawn, whether it is being explained, done, cheering.
  function cardState(X, c, ctx, at) {
    const { T, t } = ctx;
    const tm = X.timing;
    const a = at ?? ctx.start(c.step);
    const b = ctx.next(c.step);
    const k = seg(T, a + 0.22, a + 0.82);
    const act = T < tm.end[0] ? seg(T, a + 0.3, a + 0.6) * (1 - seg(T, b, b + 0.25)) : 0;
    const done = seg(T, b, b + 0.35);
    const e = tm.end[0];
    const rank = c.step + (c.n.col || 0) * 0.5;
    const bounce = bump(seg(T, e + 0.4 + rank * 0.08, e + 0.75 + rank * 0.08));
    const cheer = tm.last ? E.soft(seg(T, e + 0.45 + rank * 0.06, e + 0.8 + rank * 0.06)) * (1 - seg(T, tm.end[1] - 0.6, tm.end[1] - 0.2)) : 0;
    const cardOn = X.cards.find((q) => q.step === ctx.cur && q.n.kind !== 'head');
    const look = cardOn && cardOn !== c ? clamp((cardOn.n.cx - c.n.cx) / 60, -1, 1) : 0;
    return { k, act, done, bounce, cheer, look, up: E.back(seg(T, a + 0.62, a + 1.0)), t };
  }
  function drawCard(g, X, c, ctx, s, extra) {
    actor(g, c.n, Object.assign({ mode: c.mode, bot: c.bot, hat: c.hat, icon: c.n.icon, sad: 0 }, s, extra || {}));
    card(g, c.n, Object.assign({ pal: c.pal, t: s.t }, s, extra || {}));
  }
  function ghostsIn(T, i) {
    return E.out(seg(T, 0.04 * i, 0.04 * i + 0.3));
  }

  const FORMS = {
    flow(g, X, ctx) {
      const { lay } = X;
      const { T, t } = ctx;
      lay.links.forEach((l, j) => {
        const a = ctx.start(l.to);
        const k = E.io(seg(T, a, a + 0.5));
        ghostLink(g, l.pts, ghostsIn(T, j) * (1 - k));
        link(g, l.pts, k, t, true);
      });
      X.cards.forEach((c, j) => {
        const s = cardState(X, c, ctx);
        s.k = Math.max(s.k, 0);
        if (s.k <= 0) {
          ghost(g, c.n, ghostsIn(T, j));
          return;
        }
        drawCard(g, X, c, ctx, s);
      });
      lay.links.forEach((l) => {
        const a = ctx.start(l.to);
        ball(g, l.pts, seg(T, a, a + 0.5));
      });
    },
    cycle(g, X, ctx) {
      const { lay, timing } = X;
      const { T, t } = ctx;
      const cn = lay.extras.center;
      const e0 = timing.end[0];
      // the ring itself, faint, so the loop reads from the first frame
      g.save();
      g.globalAlpha *= 0.5 * ghostsIn(T, 0);
      g.setLineDash([3, 6]);
      g.beginPath();
      g.ellipse(cn.cx, cn.cy, cn.rx, cn.ry, 0, 0, Math.PI * 2);
      g.strokeStyle = '#d6d1c8';
      g.lineWidth = 1.4;
      g.stroke();
      g.setLineDash([]);
      g.restore();
      lay.links.forEach((l, j) => {
        const closing = j === lay.links.length - 1;
        const a = closing ? e0 : ctx.start(l.to);
        const k = E.io(seg(T, a, a + 0.5));
        link(g, l.pts, k, t, true);
      });
      // when the ring closes a ball keeps running round it, and the centre spins: it repeats
      const lap = T - (e0 + 0.55);
      if (lap > 0) {
        const all = lay.links.flatMap((l) => l.pts);
        for (let j = 0; j < 2; j++) {
          const q = ((lap * 0.55 + j * 0.5) % 1);
          const p = along(all, q);
          circle(g, p[0], p[1], 4.4);
          inkFill(g, BALL, 1.4);
        }
      }
      const spin = E.back(seg(T, e0 + 0.2, e0 + 0.7));
      if (spin > 0) {
        g.save();
        g.translate(cn.cx, cn.cy);
        g.scale(spin, spin);
        g.rotate(t * 1.6);
        R.arcArrow(g, 0, 0, cn.r, -Math.PI * 0.1, Math.PI * 0.75, { lw: 2.2 });
        R.arcArrow(g, 0, 0, cn.r, Math.PI * 0.9, Math.PI * 1.75, { lw: 2.2 });
        g.restore();
      }
      X.cards.forEach((c, j) => {
        const s = cardState(X, c, ctx);
        if (s.k <= 0) {
          ghost(g, c.n, ghostsIn(T, j));
          return;
        }
        drawCard(g, X, c, ctx, s);
      });
      lay.links.forEach((l, j) => {
        const closing = j === lay.links.length - 1;
        const a = closing ? e0 : ctx.start(l.to);
        ball(g, l.pts, seg(T, a, a + 0.5));
      });
    },
    tree(g, X, ctx) {
      const { lay } = X;
      const { T, t } = ctx;
      lay.links.forEach((l, j) => {
        const a = ctx.start(l.to);
        const k = E.io(seg(T, a, a + 0.45));
        ghostLink(g, l.pts, ghostsIn(T, j + 1) * (1 - k));
        link(g, l.pts, k, t, false);
      });
      X.cards.forEach((c, j) => {
        const s = cardState(X, c, ctx);
        if (s.k <= 0) {
          ghost(g, c.n, ghostsIn(T, j));
          return;
        }
        drawCard(g, X, c, ctx, s);
      });
      lay.links.forEach((l) => {
        const a = ctx.start(l.to);
        ball(g, l.pts, seg(T, a, a + 0.45));
      });
    },
    compare(g, X, ctx) {
      const { lay, timing } = X;
      const { T, t } = ctx;
      const tbl = lay.extras.table;
      const wins = tbl.colCx.map((_, k) => lay.nodes.filter((nd) => nd.kind === 'cell' && nd.win && nd.col === k).length);
      const best = Math.max(...wins);
      const champ = wins.filter((w) => w === best).length === 1 ? wins.indexOf(best) : -1;
      const e0 = timing.end[0];
      // who won the row being explained right now
      const rowWin = (k) => {
        if (ctx.cur < 0) {
          return 0;
        }
        const a = timing.steps[ctx.cur][0];
        const w = lay.nodes.find((nd) => nd.kind === 'cell' && nd.i === ctx.cur && nd.col === k);
        return w && w.win ? seg(T, a + 1.0, a + 1.3) : 0;
      };
      const rowLose = (k) => {
        if (ctx.cur < 0) {
          return 0;
        }
        const a = timing.steps[ctx.cur][0];
        const anyWin = lay.nodes.some((nd) => nd.kind === 'cell' && nd.i === ctx.cur && nd.win);
        const w = lay.nodes.find((nd) => nd.kind === 'cell' && nd.i === ctx.cur && nd.col === k);
        return anyWin && w && !w.win ? seg(T, a + 1.0, a + 1.3) * 0.8 : 0;
      };
      X.cards.forEach((c, j) => {
        const nd = c.n;
        if (nd.kind === 'head') {
          const a = timing.intro[0] + 0.05 + nd.col * 0.12;
          const s = cardState(X, c, ctx, a);
          s.k = seg(T, a, a + 0.5);
          s.up = E.back(seg(T, a + 0.3, a + 0.65));
          s.act = Math.max(rowWin(nd.col), T >= e0 && nd.col === champ ? 1 : 0);
          s.cheer = Math.max(rowWin(nd.col), T >= e0 + 0.3 && (nd.col === champ || champ < 0) ? s.cheer || 1 : 0) * (1 - seg(T, timing.end[1] - 0.6, timing.end[1] - 0.2));
          s.mode = 'cheer';
          s.sad = T < e0 ? rowLose(nd.col) : 0;
          s.done = 0;
          drawCard(g, X, c, ctx, s);
          if (nd.col === champ) {
            const z = E.back(seg(T, e0 + 0.5, e0 + 0.9));
            if (z > 0) {
              g.save();
              g.translate(nd.cx - nd.chip - 9, nd.y - 2);
              g.scale(z, z);
              g.rotate(-0.25);
              poly(g, [[-7, 4], [-8, -5], [-3.5, -1], [0, -7], [3.5, -1], [8, -5], [7, 4]], true);
              inkFill(g, '#fcd34d', 1.5);
              g.restore();
            }
          }
          return;
        }
        const a = timing.steps[nd.i][0];
        const s = cardState(X, c, ctx);
        if (nd.kind === 'crit') {
          s.k = seg(T, a + 0.15, a + 0.6);
          if (s.k <= 0) {
            ghost(g, nd, ghostsIn(T, j));
            return;
          }
          card(g, nd, Object.assign({}, s, { pal: c.pal, act: ctx.cur === nd.i ? s.act : 0 }));
          return;
        }
        // a cell flips in, the winner turns green and gets a tick
        const f = seg(T, a + 0.4 + nd.col * 0.16, a + 0.75 + nd.col * 0.16);
        if (f <= 0) {
          ghost(g, nd, ghostsIn(T, j));
          return;
        }
        const won = nd.win ? seg(T, a + 0.95, a + 1.25) : 0;
        g.save();
        g.translate(nd.cx, nd.cy);
        g.scale(Math.max(0.02, Math.abs(Math.cos((1 - E.io(f)) * Math.PI / 2))), 1);
        g.translate(-nd.cx, -nd.cy);
        card(g, nd, { k: 1, act: 0, done: 0, t, pal: c.pal, win: won, bounce: s.bounce });
        g.restore();
        if (nd.win) {
          R.tickBadge(g, nd.x + nd.w - 1, nd.y + 1, seg(T, a + 1.0, a + 1.4), 7.5);
        }
      });
    },
    timeline(g, X, ctx) {
      const { lay, timing } = X;
      const { T, t } = ctx;
      const ax = lay.extras.axis;
      const ka = E.io(seg(T, 0.05, timing.intro[1] + 0.1));
      if (ka > 0) {
        wline(g, partial([[ax.x0, ax.y], [ax.x1, ax.y]], ka), 2.4, C.ink, 0.6, 3);
        if (ka >= 1) {
          arrowHead(g, [ax.x1, ax.y], 0, 8, 2.4);
        }
      }
      for (let i = 0; i < ctx.n; i++) {
        const px = ax.points[i];
        const from = i === 0 ? ax.x0 : ax.points[i - 1];
        const a = timing.steps[i][0];
        const kt = seg(T, a, a + 0.5);
        const reached = seg(T, a + 0.45, a + 0.7);
        circle(g, px, ax.y, 4.4 + 1.6 * E.back(reached));
        inkFill(g, reached > 0 ? BALL : PAPER, 1.8);
        if (reached > 0 && reached < 1) {
          g.save();
          g.globalAlpha *= 1 - reached;
          circle(g, px, ax.y, 6 + reached * 12);
          g.strokeStyle = '#f59e0b';
          g.lineWidth = 2;
          g.stroke();
          g.restore();
        }
        if (kt > 0 && kt < 1) {
          // a ball rolling along the axis, spinning as it goes
          const x = lerp(from, px, E.io(kt));
          circle(g, x, ax.y - 5.6, 5.4);
          inkFill(g, BALL, 1.5);
          const ang = (x - from) / 5.4;
          ln(g, x, ax.y - 5.6, x + Math.cos(ang) * 4.6, ax.y - 5.6 + Math.sin(ang) * 4.6, 1.3);
        }
        const box = lay.nodes.find((nd) => nd.i === i && nd.kind === 'item');
        const wh = lay.nodes.find((nd) => nd.i === i && nd.kind === 'when');
        const kc = seg(T, a + 0.3, a + 0.6);
        if (kc > 0) {
          const yA = box.up ? box.y + box.h : box.y - (box.crown || 0);
          g.save();
          g.setLineDash([2, 4]);
          strokePath(g, partial([[px, ax.y + (box.up ? -6 : 6)], [px, yA + (box.up ? 3 : -3)]], kc), 1.4, '#78716c');
          g.setLineDash([]);
          g.restore();
        }
        const c = X.cards.find((q) => q.n === box);
        const s = cardState(X, c, ctx);
        if (s.k <= 0) {
          ghost(g, box, ghostsIn(T, i));
        } else {
          drawCard(g, X, c, ctx, s);
        }
        if (wh) {
          const kw = E.back(seg(T, a + 0.4, a + 0.75));
          if (kw > 0) {
            g.save();
            g.translate(wh.cx, wh.cy);
            g.scale(kw, kw);
            const w = wh.w + 6, h = wh.h + 2;
            rr(g, -w / 2, -h / 2, w, h, h / 2);
            inkFill(g, C.ink, 1.2);
            btext(g, wh.lines[0], 0, wh.size * 0.36, wh.size, '#ffffff');
            g.restore();
          }
        }
      }
    },
    funnel(g, X, ctx) {
      const { lay, timing } = X;
      const { T, t } = ctx;
      const lv = lay.extras.levels;
      const top = lv[0].y;
      lv.forEach((l, j) => {
        const a = timing.steps[l.i][0];
        const k = seg(T, a + 0.2, a + 0.65);
        const pts = [[l.cx - l.topW / 2, l.y], [l.cx + l.topW / 2, l.y], [l.cx + l.botW / 2, l.y + l.h], [l.cx - l.botW / 2, l.y + l.h]];
        if (k <= 0) {
          g.save();
          g.globalAlpha *= ghostsIn(T, j);
          g.setLineDash([5, 4]);
          poly(g, pts, true);
          g.strokeStyle = '#cbc6bd';
          g.lineWidth = 1.5;
          g.stroke();
          g.setLineDash([]);
          g.restore();
          return;
        }
        const act = ctx.cur === l.i ? seg(T, a + 0.3, a + 0.6) : 0;
        const pal = PAL[j % PAL.length];
        const bounce = bump(seg(T, timing.end[0] + 0.35 + j * 0.08, timing.end[0] + 0.7 + j * 0.08));
        g.save();
        g.translate(l.cx, l.cy);
        g.scale(1 + 0.05 * bounce + 0.02 * act * (0.5 + 0.5 * Math.sin(t * 4.2)), 1 + 0.05 * bounce);
        g.translate(-l.cx, -l.cy);
        poly(g, pts.map((p) => [p[0] + 2.6, p[1] + 3]), true);
        g.fillStyle = `rgba(20,20,20,${0.82 * k})`;
        g.fill();
        g.save();
        poly(g, pts, true);
        g.clip();
        g.fillStyle = PAPER;
        g.fillRect(l.cx - l.topW / 2 - 2, l.y - 2, l.topW + 4, l.h + 4);
        g.fillStyle = pal.fill;
        g.fillRect(l.cx - l.topW / 2 - 2, l.y - 2, (l.topW + 4) * E.io(k), l.h + 4);
        g.restore();
        poly(g, pts, true);
        inkFill(g, null, 1.9 + 0.7 * act);
        const nd = lay.nodes.find((m) => m.i === l.i);
        const kt = seg(k, 0.4, 1);
        if (kt > 0) {
          g.save();
          g.globalAlpha *= kt;
          let y = nd.cy - (nd.lines.length * nd.lineH) / 2;
          for (const line of nd.lines) {
            btext(g, line, nd.cx, y + nd.lineH / 2 + nd.size * 0.36, nd.size);
            y += nd.lineH;
          }
          g.restore();
        }
        g.restore();
        if (l.iconR) {
          const z = E.back(seg(T, a + 0.35, a + 0.75));
          if (z > 0) {
            g.save();
            g.translate(l.iconX, l.cy);
            g.scale(z, z);
            circle(g, 0, 0, L.chipOf(l.iconR));
            inkFill(g, pal.chip, 1.8);
            IC.draw(g, l.icon, 0, 0, l.iconR * 0.9, t, { bg: pal.chip });
            g.restore();
          }
        }
        if (l.value) {
          const q = seg(T, a + 0.4, a + 1.1);
          if (q > 0) {
            g.save();
            g.globalAlpha *= clamp(q * 3, 0, 1);
            btext(g, countUp(l.value, E.out(q)), l.valueX, l.cy + 5, 14, C.ink, 'left');
            g.restore();
          }
        }
        // dots pour in from the top; fewer reach the lower levels
        const many = Math.max(2, 9 - j * 2);
        for (let d = 0; d < many; d++) {
          const q = seg(T, a + 0.05 + d * 0.07, a + 0.85 + d * 0.07);
          if (q <= 0 || q >= 1) {
            continue;
          }
          const y = lerp(top - 30, l.cy, E.in(q));
          const x = l.cx + (hash(d * 3.3 + j) - 0.5) * l.botW * 0.8 * (1 - q * 0.6);
          g.save();
          g.globalAlpha *= 1 - seg(q, 0.8, 1);
          circle(g, x, y, 2.8);
          inkFill(g, PAL[(d + j) % PAL.length].chip, 1.1);
          g.restore();
        }
      });
    },
  };

  // "10 000" counts up from 0 keeping its spaces; anything not a plain number just appears.
  function countUp(value, k) {
    const m = /^(\D*?)(\d[\d\s]*)(\D*)$/.exec(value);
    if (!m || k >= 1) {
      return value;
    }
    const digits = m[2].replace(/\s/g, '');
    const nNum = Number(digits);
    const shown = String(Math.round(nNum * k));
    const spaced = /\s/.test(m[2]) ? shown.replace(/\B(?=(\d{3})+(?!\d))/g, ' ') : shown;
    return m[1] + spaced + m[3];
  }

  // ------------------------------------------------------------------ confetti for the finale (screen space)
  const CONF = ['#fcd34d', '#93c5fd', '#86efac', '#f9a8d4', '#c4b5fd', '#fdba74', '#fca5a5'];
  function confetti(g, dt, len) {
    if (dt <= 0) {
      return;
    }
    g.save();
    g.globalAlpha *= 1 - seg(dt, len - 0.9, len - 0.45);
    for (let j = 0; j < 46; j++) {
      const d = dt - hash(j * 1.7) * 0.35;
      if (d <= 0) {
        continue;
      }
      const x = lerp(-190, 190, hash(j * 2.9 + 1)) + Math.sin(d * 3 + j) * 7 + (hash(j + 5) - 0.5) * 30 * d;
      const y = -215 - hash(j * 3.7 + 2) * 50 + d * (95 + hash(j + 3) * 80);
      if (y > 45) {
        continue;
      }
      g.save();
      g.translate(x, y);
      g.rotate(d * (3 + hash(j + 8) * 6) + j);
      const w = 3.2 + hash(j + 11) * 3;
      g.fillStyle = CONF[j % CONF.length];
      g.fillRect(-w / 2, -1.4, w, 2.8);
      g.restore();
    }
    g.restore();
  }

  // ------------------------------------------------------------------ the presenter in the corner
  function host(g, S, X, ctx) {
    const { T, t, cur, cam } = ctx;
    const tm = X.timing;
    const [i0, i1] = tm.intro;
    const [e0, e1] = tm.end;
    const x0 = HOST.x;
    // a soft spot of paper behind the presenter, so the board never runs through them
    const grd = g.createRadialGradient(x0, -50, 26, x0, -50, 96);
    grd.addColorStop(0, rgba(PAPER, 0.97));
    grd.addColorStop(1, rgba(PAPER, 0));
    g.fillStyle = grd;
    g.fillRect(x0 - 100, -160, 210, 200);
    g.save();
    g.globalAlpha *= 0.9;
    wline(g, [[-198, 0], [-126, 0]], 2.2, C.ink, 0.6, 5);
    g.restore();
    const target = (i) => {
      const c = X.cards.find((q) => q.step === i && q.n.kind !== 'head') || X.cards.find((q) => q.step === i);
      return c ? cam.screen([c.n.cx, c.n.cy]) : null;
    };
    let pose = breathe(P({ hF: [9, -52], hB: [-5, -50] }), t);
    let y = 0;
    let pointK = 0, aim = null;
    if (cur >= 0) {
      const a = tm.steps[cur][0];
      aim = target(cur);
      pointK = cur > 0 ? 1 : E.soft(seg(T, a, a + 0.4));
      y -= 4.5 * bump(seg(T, a, a + 0.24));
    } else if (T >= e0 && ctx.n) {
      aim = target(ctx.n - 1);
      pointK = 1 - E.soft(seg(T, e0, e0 + 0.35));
    }
    if (aim && pointK > 0) {
      const lt = toLocal(aim, x0, 0, HOST.s, 1);
      const sh = [0, -89];
      const d = [lt[0] - sh[0], lt[1] - sh[1]];
      const len = Math.hypot(d[0], d[1]) || 1;
      const hand = [sh[0] + (d[0] / len) * 40, sh[1] + (d[1] / len) * 40];
      const talk = Math.sin(t * 6) * 3;
      pose = mix(pose, P({ hF: hand, head: [4 + (d[0] / len) * 3, -116 + (d[1] / len) * 2], chest: [2, -90], hB: [-8, -60 + talk] }), pointK);
    }
    const cheer = tm.last ? E.soft(seg(T, e0 + 0.25, e0 + 0.6)) * (1 - E.soft(seg(T, e1 - 0.8, e1 - 0.3))) : 0;
    if (cheer > 0) {
      pose = mix(pose, P({ hF: [14, -134], hB: [-10, -132], head: [2, -118] }), cheer);
      y -= 9 * bump(seg(T, e0 + 0.35, e0 + 0.75)) + 7 * bump(seg(T, e0 + 0.8, e0 + 1.15));
    }
    // entrance: hops in from below the floor at the very start of the video
    const enter = X.first === false ? 1 : E.back(seg(T, i0, i0 + 0.4));
    y += (1 - enter) * 60;
    const waveK = E.soft(seg(T, i0 + 0.15, i0 + 0.35)) * (1 - E.soft(seg(T, i1 + 0.2, i1 + 0.5)));
    const o = { s: HOST.s, wave: waveK, wt: T - i0, floor: 0 };
    if (X.presenter === 'robot') {
      Object.assign(o, { ink: BOT.ink, far: BOT.far, bot: { col: BOT.col, dark: BOT.dark, glow: pointK * 0.8, blink: t, happy: cheer > 0.5 } });
    }
    g.save();
    g.beginPath();
    g.rect(-200, -220, 120, 220);
    g.clip();
    const J = fig(g, pose, x0, y, o);
    g.restore();
    if (aim && pointK > 0.4 && enter >= 1) {
      const hand = J.w.handF;
      const dx = aim[0] - hand[0], dy = aim[1] - hand[1], dist = Math.hypot(dx, dy) || 1;
      const L0 = Math.min(26, dist - 8) * clamp((pointK - 0.4) / 0.6, 0, 1);
      if (L0 >= 8) {
        pole(g, hand, [hand[0] + (dx / dist) * L0, hand[1] + (dy / dist) * L0], 3.2);
        R.frontArm && R.frontArm(g, J);
      }
    }
    sparks(g, x0 + 4, y - 112, seg(T, e0 + 0.35, e0 + 1.05), 15, 7);
  }

  window.STICK_SCHEME = {
    build,
    measure,
    viewport,
    cameraAt: (id, T) => cameraAt(REG[id], T),
    focusBox: (id, i) => REG[id].cams.steps[i].box,
    boardBounds: (id) => REG[id].lay.bounds,
    setFirst: (id, first) => {
      REG[id].first = first;
    },
  };
})();
