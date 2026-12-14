/* stick_scene: ink-style icons for the scheme cards. Each one is drawn in a 24-unit box around the origin and
   moves a little on its own (a clock ticks, a gear turns, chat dots type), so a card that is just sitting there
   still looks alive. STICK_ICONS.draw(g, name, x, y, r, t, o) draws icon `name` with radius r at (x, y);
   t is the time in seconds, o.bg the colour behind it (for cut-outs). Unknown names draw nothing and return false.
   The names and the words that pick them live in layout.js (pickIcon). Load after stick.js. */
(function (root) {
  const R = root.RIG;
  const { C, TAU } = R;
  const K = {
    paper: '#ffffff', butter: '#fde68a', gold: '#fcd34d', amber: '#f59e0b', sky: '#bae6fd', blue: '#93c5fd',
    mint: '#bbf7d0', green: '#86efac', pink: '#fbcfe8', red: '#fca5a5', redInk: '#dc2626', peach: '#fed7aa',
    orange: '#fdba74', lav: '#ddd6fe', steel: '#e5e7eb', grey: '#9ca3af', wood: '#e9d5b5', cyan: '#67e8f9',
  };
  const LW = 1.7;
  const P = (g, pts, close) => {
    g.beginPath();
    g.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i++) {
      g.lineTo(pts[i][0], pts[i][1]);
    }
    if (close) {
      g.closePath();
    }
  };
  const ci = (g, x, y, r) => {
    g.beginPath();
    g.arc(x, y, Math.max(0.01, r), 0, TAU);
  };
  const ink = (g, fill, lw) => R.inkFill(g, fill, lw ?? LW, C.ink);
  const st = (g, pts, lw, col) => R.strokePath(g, pts, lw ?? LW, col || C.ink);
  const rr = (g, x, y, w, h, r, fill, lw) => {
    R.rr(g, x, y, w, h, r);
    ink(g, fill, lw);
  };
  const dot = (g, x, y, r, col) => {
    ci(g, x, y, r);
    g.fillStyle = col || C.ink;
    g.fill();
  };
  const tx = (g, s, x, y, size, col) => {
    g.font = `700 ${size}px 'Balsamiq Sans', 'Comic Sans MS', sans-serif`;
    g.fillStyle = col || C.ink;
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    g.fillText(s, x, y);
  };
  const arc = (g, x, y, r, a0, a1, lw, col) => {
    g.beginPath();
    g.arc(x, y, r, a0, a1);
    g.strokeStyle = col || C.ink;
    g.lineWidth = lw ?? LW;
    g.lineCap = 'round';
    g.stroke();
  };
  const alpha = (g, a, fn) => {
    g.save();
    g.globalAlpha *= Math.max(0, Math.min(1, a));
    fn();
    g.restore();
  };
  const turn = (g, x, y, a, fn) => {
    g.save();
    g.translate(x, y);
    g.rotate(a);
    g.translate(-x, -y);
    fn();
    g.restore();
  };
  const scaleAt = (g, x, y, sx, sy, fn) => {
    g.save();
    g.translate(x, y);
    g.scale(sx, sy);
    g.translate(-x, -y);
    fn();
    g.restore();
  };
  const wave = (t, f, ph) => Math.sin(t * f + (ph || 0));
  const beat = (t, per) => Math.pow(Math.max(0, Math.sin(((t % per) / per) * Math.PI)), 6);
  function bust(g, x, y, s, fill) {
    g.save();
    g.translate(x, y);
    g.scale(s, s);
    g.beginPath();
    g.moveTo(-8.5, 11);
    g.quadraticCurveTo(-8.5, 1.6, 0, 1.6);
    g.quadraticCurveTo(8.5, 1.6, 8.5, 11);
    g.closePath();
    ink(g, fill || K.sky);
    dot(g, 0, -5, 5);
    g.restore();
  }

  const ICONS = {
    person(g, t) {
      bust(g, 0, 0, 1, K.sky);
    },
    team(g, t) {
      bust(g, -6.5, 1.5, 0.72, K.mint);
      bust(g, 6.5, 1.5, 0.72, K.lav);
      bust(g, 0, 0.5, 0.92, K.sky);
    },
    robot(g, t, o) {
      const glow = 0.55 + 0.45 * wave(t, 4);
      st(g, [[0, -6], [0, -10]], 1.5);
      alpha(g, glow, () => dot(g, 0, -11.5, 3.2, K.gold));
      ci(g, 0, -11.2, 1.9);
      ink(g, K.gold, 1.3);
      rr(g, -9, -6, 18, 14, 4, K.steel);
      rr(g, -6.6, -3.4, 13.2, 7, 3, C.ink, 1.2);
      const blink = (t % 3.1) < 0.12 ? 0.15 : 1;
      scaleAt(g, 0, 0.1, 1, blink, () => {
        dot(g, -2.8, 0.1, 1.5, K.cyan);
        dot(g, 2.8, 0.1, 1.5, K.cyan);
      });
      rr(g, -10.8, -2.5, 1.8, 5, 0.8, K.steel, 1.1);
      rr(g, 9, -2.5, 1.8, 5, 0.8, K.steel, 1.1);
      rr(g, -5, 8, 10, 3.5, 1.4, K.steel, 1.3);
    },
    chat(g, t) {
      g.beginPath();
      const x0 = -10.5, y0 = -9, w = 21, h = 15, r = 4.5;
      g.moveTo(x0 + r, y0);
      g.arcTo(x0 + w, y0, x0 + w, y0 + h, r);
      g.arcTo(x0 + w, y0 + h, x0, y0 + h, r);
      g.lineTo(-1, y0 + h);
      g.lineTo(-6.5, y0 + h + 5.5);
      g.lineTo(-5.5, y0 + h);
      g.arcTo(x0, y0 + h, x0, y0, r);
      g.arcTo(x0, y0, x0 + w, y0, r);
      g.closePath();
      ink(g, K.paper);
      for (let i = 0; i < 3; i++) {
        const up = Math.max(0, wave(t, 7, -i * 0.9)) * 1.8;
        dot(g, -5 + i * 5, -1.5 - up, 1.5);
      }
    },
    mail(g, t) {
      const lift = Math.max(0, wave(t, 2.2)) * 1.2;
      rr(g, -11, -7.5 - lift * 0.3, 22, 15, 2, K.paper);
      st(g, [[-10.5, -6.5], [0, 1.2 - lift], [10.5, -6.5]], 1.5);
      st(g, [[-10.5, 6.8], [-3.2, 0.2]], 1.1, K.grey);
      st(g, [[10.5, 6.8], [3.2, 0.2]], 1.1, K.grey);
      ci(g, 7.5, -8.5, 2.8);
      ink(g, K.red, 1.2);
    },
    phone(g, t) {
      rr(g, -6.5, -11, 13, 22, 3, C.ink, 1.4);
      rr(g, -4.9, -8.6, 9.8, 15.2, 1.4, K.sky, 0.9);
      dot(g, 0, 8.8, 1, K.paper);
      const k = (t * 1.6) % 1;
      alpha(g, 1 - k, () => arc(g, 7, -7, 3 + k * 4, -1.1, 0.6, 1.4));
      alpha(g, 1 - ((k + 0.5) % 1), () => arc(g, 7, -7, 3 + ((k + 0.5) % 1) * 4, -1.1, 0.6, 1.4));
    },
    doc(g, t) {
      P(g, [[-8, -11], [3.5, -11], [8.5, -6], [8.5, 11], [-8, 11]], true);
      ink(g, K.paper);
      st(g, [[3.5, -11], [3.5, -6], [8.5, -6]], 1.3);
      g.fillStyle = K.butter;
      g.fillRect(-5.5, -4.6, 11 * (0.4 + 0.6 * (0.5 + 0.5 * wave(t, 1.8))), 3.2);
      st(g, [[-5, -3], [5, -3]], 1.3, K.grey);
      st(g, [[-5, 1.5], [5, 1.5]], 1.3, K.grey);
      st(g, [[-5, 6], [2, 6]], 1.3, K.grey);
    },
    check(g, t) {
      const z = 1 + 0.06 * beat(t, 1.6);
      scaleAt(g, 0, 0, z, z, () => {
        ci(g, 0, 0, 10.5);
        ink(g, K.green);
        st(g, [[-5, 0.5], [-1.5, 4.5], [5.5, -4]], 2.6);
      });
    },
    list(g, t) {
      rr(g, -8.5, -9, 17, 20, 2.2, K.paper);
      rr(g, -3.6, -11, 7.2, 4, 1.3, K.steel, 1.2);
      const done = Math.floor((t * 1.1) % 4.2);
      for (let i = 0; i < 3; i++) {
        const y = -3.4 + i * 5.1;
        rr(g, -6, y - 1.8, 3.6, 3.6, 0.8, K.paper, 1.1);
        if (i < done) {
          st(g, [[-5.4, y], [-4.3, y + 1.1], [-2.3, y - 1.4]], 1.3, K.redInk);
        }
        st(g, [[-0.5, y], [5.6, y]], 1.3, K.grey);
      }
    },
    clock(g, t) {
      ci(g, 0, 0, 10.5);
      ink(g, K.paper);
      for (let i = 0; i < 4; i++) {
        const a = (i * TAU) / 4;
        st(g, [[Math.cos(a) * 8.2, Math.sin(a) * 8.2], [Math.cos(a) * 9.4, Math.sin(a) * 9.4]], 1.3);
      }
      const m = t * 1.7 - Math.PI / 2, h = t * 0.14 + 0.6;
      st(g, [[0, 0], [Math.cos(m) * 7, Math.sin(m) * 7]], 1.5);
      st(g, [[0, 0], [Math.cos(h) * 4.6, Math.sin(h) * 4.6]], 2.1);
      dot(g, 0, 0, 1.3);
    },
    calendar(g, t) {
      R.rr(g, -10, -8.5, 20, 19, 2.6);
      g.save();
      g.clip();
      g.fillStyle = K.paper;
      g.fillRect(-11, -9, 22, 21);
      g.fillStyle = K.red;
      g.fillRect(-11, -9, 22, 6.3);
      g.restore();
      R.rr(g, -10, -8.5, 20, 19, 2.6);
      ink(g, null);
      st(g, [[-10, -2.3], [10, -2.3]], 1.2);
      rr(g, -6.2, -11.2, 2.2, 5, 1, C.ink, 0.8);
      rr(g, 4, -11.2, 2.2, 5, 1, C.ink, 0.8);
      const on = Math.floor(t * 0.9) % 6;
      for (let i = 0; i < 6; i++) {
        const x = -5.8 + (i % 3) * 5.8, y = 1.6 + Math.floor(i / 3) * 4.8;
        if (i === on) {
          ci(g, x, y, 2.5);
          ink(g, K.butter, 1.1);
        } else {
          dot(g, x, y, 1, K.grey);
        }
      }
    },
    money(g, t) {
      ci(g, 4, 3.5, 7.5);
      ink(g, K.amber);
      const sx = 0.2 + 0.8 * Math.abs(Math.cos(t * 2.1));
      scaleAt(g, -2, -2, sx, 1, () => {
        ci(g, -2, -2, 8.5);
        ink(g, K.gold);
        ci(g, -2, -2, 6.2);
        ink(g, null, 1);
      });
      if (sx > 0.55) {
        scaleAt(g, -2, -2, sx, 1, () => tx(g, '$', -2, -1.6, 10));
      }
    },
    chart(g, t) {
      st(g, [[-10.5, -10.5], [-10.5, 10], [10.5, 10]], 1.6);
      const base = [6, 10, 15], cols = [K.sky, K.mint, K.butter];
      for (let i = 0; i < 3; i++) {
        const h = base[i] * (0.82 + 0.18 * (0.5 + 0.5 * wave(t, 2.4, i * 1.3)));
        rr(g, -7.5 + i * 5.6, 9.2 - h, 4.2, h, 1, cols[i], 1.3);
      }
      st(g, [[-8, -1.5], [-3, -5.5], [1, -3.5], [8.5, -10]], 1.5, K.redInk);
      R.arrowHead(g, [8.5, -10], Math.atan2(-6.5, 7.5), 4.2, 1.5, K.redInk);
    },
    gear(g, t) {
      const a0 = t * 1.1;
      const pts = [];
      for (let i = 0; i < 8; i++) {
        const a = a0 + (i * TAU) / 8;
        pts.push([Math.cos(a - 0.2) * 7.6, Math.sin(a - 0.2) * 7.6]);
        pts.push([Math.cos(a - 0.13) * 10.6, Math.sin(a - 0.13) * 10.6]);
        pts.push([Math.cos(a + 0.13) * 10.6, Math.sin(a + 0.13) * 10.6]);
        pts.push([Math.cos(a + 0.2) * 7.6, Math.sin(a + 0.2) * 7.6]);
      }
      P(g, pts, true);
      ink(g, K.steel, 1.5);
      ci(g, 0, 0, 3.4);
      ink(g, K.paper, 1.4);
    },
    search(g, t) {
      const dx = Math.cos(t * 2.4) * 1.2, dy = Math.sin(t * 2.4) * 1.2;
      g.save();
      g.translate(dx, dy);
      st(g, [[2.6, 2.6], [9.5, 9.5]], 3.6);
      ci(g, -2.5, -2.5, 7.2);
      ink(g, K.sky, 1.9);
      arc(g, -2.5, -2.5, 4.4, -2.6, -1.7, 1.3, K.paper);
      g.restore();
    },
    bulb(g, t) {
      const on = 0.5 + 0.5 * wave(t, 3);
      alpha(g, on, () => {
        for (let i = 0; i < 5; i++) {
          const a = -Math.PI / 2 + (i - 2) * 0.62;
          st(g, [[Math.cos(a) * 9.5, -3 + Math.sin(a) * 9.5], [Math.cos(a) * 12, -3 + Math.sin(a) * 12]], 1.4, K.amber);
        }
      });
      ci(g, 0, -3, 7.4);
      ink(g, on > 0.5 ? K.gold : K.butter);
      st(g, [[-2.2, -2], [-1, -4.4], [1, -2], [2.2, -4.4]], 1.1, K.amber);
      rr(g, -3.8, 3.6, 7.6, 3.2, 1, K.steel, 1.3);
      rr(g, -3, 6.8, 6, 3, 1.2, K.steel, 1.3);
    },
    rocket(g, t) {
      const f = 0.75 + 0.3 * Math.abs(wave(t, 23));
      g.save();
      g.translate(0, wave(t, 3) * 0.8);
      g.rotate(0.62);
      P(g, [[-3, 5.5], [0, 5.5 + 7 * f], [3, 5.5]], true);
      ink(g, K.orange, 1.2);
      P(g, [[-1.5, 5.5], [0, 5.5 + 4 * f], [1.5, 5.5]], true);
      g.fillStyle = K.butter;
      g.fill();
      P(g, [[-4.6, 0.5], [-8.6, 7], [-4.6, 5.2]], true);
      ink(g, K.red, 1.3);
      P(g, [[4.6, 0.5], [8.6, 7], [4.6, 5.2]], true);
      ink(g, K.red, 1.3);
      g.beginPath();
      g.moveTo(0, -12);
      g.quadraticCurveTo(6, -6, 4.6, 5.6);
      g.lineTo(-4.6, 5.6);
      g.quadraticCurveTo(-6, -6, 0, -12);
      ink(g, K.paper);
      ci(g, 0, -3, 2.3);
      ink(g, K.sky, 1.3);
      g.restore();
    },
    target(g, t) {
      ci(g, 0, 0, 10.5);
      ink(g, K.red);
      ci(g, 0, 0, 7);
      ink(g, K.paper, 1.3);
      ci(g, 0, 0, 3.4);
      ink(g, K.red, 1.3);
      const w = Math.sin(t * 10) * 0.06 * (1 - ((t * 0.5) % 1));
      turn(g, 0, 0, w, () => {
        st(g, [[0, 0], [10.5, -10.5]], 1.7);
        st(g, [[8, -12.4], [10.5, -10.5], [12.4, -8]], 1.4);
      });
    },
    bell(g, t) {
      const a = wave(t, 4.2) * 0.24;
      turn(g, 0, -10, a, () => {
        ci(g, 0, -10, 1.8);
        ink(g, K.gold, 1.3);
        g.beginPath();
        g.moveTo(-8.4, 5.5);
        g.quadraticCurveTo(-8, -8.6, 0, -8.6);
        g.quadraticCurveTo(8, -8.6, 8.4, 5.5);
        g.lineTo(10, 7.6);
        g.lineTo(-10, 7.6);
        g.closePath();
        ink(g, K.butter);
        dot(g, Math.sin(t * 4.2 - 0.6) * 1.6, 9.6, 2.2);
      });
    },
    lock(g, t) {
      arc(g, 0, -3.5, 5.4, Math.PI, 0, 2.6);
      st(g, [[-5.4, -3.5], [-5.4, -1]], 2.6);
      st(g, [[5.4, -3.5], [5.4, -1]], 2.6);
      rr(g, -8.5, -1.5, 17, 12.5, 2.6, K.gold);
      dot(g, 0, 3.2, 1.9);
      st(g, [[0, 3.6], [0, 7]], 1.7);
    },
    shield(g, t) {
      g.beginPath();
      g.moveTo(0, -11);
      g.quadraticCurveTo(5, -8, 9.5, -8.4);
      g.quadraticCurveTo(10, 4, 0, 11);
      g.quadraticCurveTo(-10, 4, -9.5, -8.4);
      g.quadraticCurveTo(-5, -8, 0, -11);
      ink(g, K.mint);
      const k = (t * 0.7) % 1;
      R.strokePath(g, R.partial([[-4.5, -0.5], [-1.2, 3], [5, -4]], Math.min(1, k * 3)), 2.3, C.ink);
    },
    warning(g, t) {
      const z = 1 + 0.05 * Math.max(0, wave(t, 6));
      scaleAt(g, 0, 1, z, z, () => {
        P(g, [[0, -10.5], [11, 9], [-11, 9]], true);
        g.lineJoin = 'round';
        ink(g, K.gold, 1.8);
        st(g, [[0, -3.8], [0, 2.8]], 2.4);
        dot(g, 0, 5.8, 1.4);
      });
    },
    fire(g, t) {
      const sy = 1 + 0.07 * wave(t, 13), sx = 1 + 0.05 * wave(t, 9, 1);
      scaleAt(g, 0, 11, sx, sy, () => {
        g.beginPath();
        g.moveTo(0, 11);
        g.bezierCurveTo(-9, 11, -10.5, 1, -4.5, -4.5);
        g.bezierCurveTo(-4.4, -0.5, -2, 1, -1.4, 1);
        g.bezierCurveTo(-2.6, -5, 0.6, -9.5, 3, -11.5);
        g.bezierCurveTo(3, -5, 10.5, -2, 8.6, 4.6);
        g.bezierCurveTo(7.6, 9, 4, 11, 0, 11);
        ink(g, K.orange);
        g.beginPath();
        g.moveTo(0, 10.5);
        g.bezierCurveTo(-4.6, 10.5, -5, 4.5, -1.6, 1.6);
        g.bezierCurveTo(-1, 3.6, 0.6, 4, 0.8, 4);
        g.bezierCurveTo(0.6, 1, 2, -1, 3, -2);
        g.bezierCurveTo(3.4, 1.4, 5.6, 3.2, 4.6, 6.6);
        g.bezierCurveTo(4, 9.2, 2.2, 10.5, 0, 10.5);
        g.fillStyle = K.butter;
        g.fill();
      });
    },
    heart(g, t) {
      const z = 1 + 0.12 * beat(t, 1.1);
      scaleAt(g, 0, 1, z, z, () => {
        g.beginPath();
        g.moveTo(0, 9.5);
        g.bezierCurveTo(-12, 1.5, -9.5, -10.5, 0, -4.5);
        g.bezierCurveTo(9.5, -10.5, 12, 1.5, 0, 9.5);
        ink(g, K.red);
        arc(g, -4.6, -3.2, 2.4, 3.6, 4.6, 1.3, K.paper);
      });
    },
    star(g, t) {
      turn(g, 0, 0.5, wave(t, 2.2) * 0.1, () => {
        R.star(g, 0, 0.8, 11, 5, 0.47);
        g.lineJoin = 'round';
        ink(g, K.gold);
      });
      const k = (t * 0.8) % 1;
      alpha(g, Math.sin(Math.PI * k), () => {
        st(g, [[8.5, -10], [8.5, -6.5]], 1.2, K.amber);
        st(g, [[6.75, -8.25], [10.25, -8.25]], 1.2, K.amber);
      });
    },
    trophy(g, t) {
      arc(g, -6.8, -4.6, 3.6, Math.PI * 0.5, Math.PI * 1.5, 1.6);
      arc(g, 6.8, -4.6, 3.6, -Math.PI * 0.5, Math.PI * 0.5, 1.6);
      g.beginPath();
      g.moveTo(-7, -10);
      g.lineTo(7, -10);
      g.lineTo(6.2, -2);
      g.quadraticCurveTo(5.4, 3.8, 0, 4.2);
      g.quadraticCurveTo(-5.4, 3.8, -6.2, -2);
      g.closePath();
      ink(g, K.gold);
      rr(g, -1.6, 4, 3.2, 3.6, 0.6, K.gold, 1.3);
      rr(g, -6, 7.6, 12, 3.4, 1.2, K.amber, 1.4);
      const k = (t * 0.6) % 1;
      alpha(g, Math.sin(Math.PI * k), () => st(g, [[-3.5, -7.5], [-3, -3]], 1.6, K.paper));
    },
    cart(g, t) {
      const y = Math.abs(wave(t, 5)) * -0.6;
      g.save();
      g.translate(0, y);
      rr(g, -6.5, -11, 5.2, 4.8, 0.9, K.butter, 1.2);
      ci(g, 2, -8.8, 2.6);
      ink(g, K.red, 1.2);
      P(g, [[-10, -6.2], [9, -6.2], [6.6, 3.2], [-7.6, 3.2]], true);
      ink(g, K.sky);
      st(g, [[-10, -6.2], [-11.6, -10]], 1.6);
      st(g, [[-7.6, 3.2], [-6.6, 6.2], [6.6, 6.2]], 1.6);
      g.restore();
      dot(g, -4.6, 8.8, 2);
      dot(g, 4.2, 8.8, 2);
    },
    truck(g, t) {
      const y = wave(t, 18) * 0.3;
      alpha(g, 0.6 + 0.4 * wave(t, 6), () => {
        st(g, [[-15, -3], [-13, -3]], 1.3, K.grey);
        st(g, [[-15.5, 1], [-13, 1]], 1.3, K.grey);
      });
      g.save();
      g.translate(0, y);
      rr(g, -11, -8, 13.5, 13, 1.4, K.paper);
      R.rr(g, 2.5, -3.5, 8.6, 8.5, 2);
      ink(g, K.sky);
      rr(g, 5, -1.6, 4.2, 3.2, 0.7, K.paper, 1.1);
      g.restore();
      for (const x of [-6, 6.4]) {
        ci(g, x, 6.6, 2.6);
        ink(g, C.ink, 1);
        dot(g, x, 6.6, 0.9, K.paper);
      }
    },
    globe(g, t) {
      ci(g, 0, 0, 10.5);
      ink(g, K.sky);
      g.save();
      ci(g, 0, 0, 10.5);
      g.clip();
      const k = (t * 0.5) % 1;
      for (const off of [0, 0.5]) {
        const ph = ((k + off) % 1) * Math.PI;
        const rx = Math.abs(Math.cos(ph)) * 10.5;
        g.beginPath();
        g.ellipse(0, 0, Math.max(0.3, rx), 10.5, 0, 0, TAU);
        g.strokeStyle = C.ink;
        g.lineWidth = 1.1;
        g.stroke();
      }
      st(g, [[-10.5, 0], [10.5, 0]], 1.1);
      st(g, [[-8.8, -5.5], [8.8, -5.5]], 1);
      st(g, [[-8.8, 5.5], [8.8, 5.5]], 1);
      g.restore();
      ci(g, 0, 0, 10.5);
      ink(g, null);
    },
    cloud(g, t) {
      g.save();
      g.translate(wave(t, 1.2) * 0.9, 0);
      g.beginPath();
      g.arc(-5, 2.5, 5.4, Math.PI * 0.5, Math.PI * 1.45);
      g.arc(0.5, -2.5, 6.6, Math.PI * 1.1, Math.PI * 1.95);
      g.arc(6, 2.5, 5, Math.PI * 1.55, Math.PI * 0.5);
      g.closePath();
      ink(g, K.paper);
      const k = (t * 0.9) % 1;
      alpha(g, Math.sin(Math.PI * k), () => st(g, [[0, 4 + k * 5], [0, 6 + k * 5]], 1.4, K.blue));
      g.restore();
    },
    database(g, t) {
      g.beginPath();
      g.moveTo(-8.5, -7);
      g.lineTo(-8.5, 7.5);
      g.ellipse(0, 7.5, 8.5, 3, 0, Math.PI, 0, true);
      g.lineTo(8.5, -7);
      g.closePath();
      ink(g, K.steel);
      for (const y of [-2, 3]) {
        g.beginPath();
        g.ellipse(0, y, 8.5, 3, 0, 0, Math.PI);
        g.strokeStyle = C.ink;
        g.lineWidth = 1.2;
        g.stroke();
      }
      g.beginPath();
      g.ellipse(0, -7, 8.5, 3, 0, 0, TAU);
      ink(g, K.sky);
      const on = Math.floor(t * 2) % 3;
      dot(g, 5.6, [-3.2, 1.8, 6.8][on] + 2.2, 1.1, K.green);
    },
    book(g, t) {
      const flip = Math.max(0, wave(t, 1.6));
      P(g, [[0, -6.5], [-10.5, -8.5], [-10.5, 7.5], [0, 9.5]], true);
      ink(g, K.paper);
      P(g, [[0, -6.5], [10.5, -8.5], [10.5, 7.5], [0, 9.5]], true);
      ink(g, K.paper);
      for (let i = 0; i < 3; i++) {
        st(g, [[-8.5, -4 + i * 3.6], [-2.2, -3 + i * 3.6]], 1, K.grey);
        st(g, [[2.2, -3 + i * 3.6], [8.5, -4 + i * 3.6]], 1, K.grey);
      }
      if (flip > 0.05) {
        P(g, [[0, -6.5], [10.5 * (1 - flip * 1.6), -8.5 - flip * 3], [10.5 * (1 - flip * 1.6), 7.5 - flip * 3], [0, 9.5]], true);
        ink(g, K.butter, 1.2);
      }
      st(g, [[0, -6.5], [0, 9.5]], 1.5);
    },
    home(g, t) {
      const k = (t * 0.7) % 1;
      alpha(g, 1 - k, () => {
        ci(g, 6.4 + k * 1.5, -11 - k * 6, 1.2 + k * 1.2);
        ink(g, K.paper, 1);
      });
      rr(g, 4.5, -9, 2.8, 5, 0.5, K.red, 1.3);
      rr(g, -8, -1, 16, 11.5, 1, K.paper);
      P(g, [[-10.5, 0], [0, -9.5], [10.5, 0]], true);
      g.lineJoin = 'round';
      ink(g, K.red);
      rr(g, -2.4, 3.6, 4.8, 6.9, 1, K.wood, 1.3);
      rr(g, 3.4, 1.6, 3.2, 3.2, 0.5, K.sky, 1.1);
    },
    pin(g, t) {
      const y = -Math.abs(wave(t, 3.2)) * 1.8;
      g.beginPath();
      g.ellipse(0, 11, 4 - y * 0.3, 1.2, 0, 0, TAU);
      g.fillStyle = 'rgba(0,0,0,0.15)';
      g.fill();
      g.save();
      g.translate(0, y);
      g.beginPath();
      g.moveTo(0, 10);
      g.bezierCurveTo(-3, 5, -8, 1, -8, -3.6);
      g.arc(0, -3.6, 8, Math.PI, 0);
      g.bezierCurveTo(8, 1, 3, 5, 0, 10);
      ink(g, K.red);
      ci(g, 0, -3.6, 3);
      ink(g, K.paper, 1.3);
      g.restore();
    },
    camera(g, t) {
      rr(g, -4.6, -9, 9.2, 4, 1, K.steel, 1.3);
      rr(g, -11, -6, 22, 15.5, 2.8, K.steel);
      ci(g, 0, 2, 5.6);
      ink(g, C.ink, 1.2);
      ci(g, 0, 2, 3.4);
      ink(g, K.sky, 1);
      dot(g, -1.1, 0.9, 0.9, K.paper);
      const flash = (t % 2.4) < 0.12 ? 1 : 0.35;
      alpha(g, flash, () => rr(g, 6, -4, 3.2, 2.2, 0.5, K.butter, 1));
    },
    video(g, t) {
      const z = 1 + 0.05 * beat(t, 1.4);
      scaleAt(g, 0, 0, z, z, () => {
        rr(g, -11, -8, 22, 16, 4, K.red);
        P(g, [[-3.2, -4.8], [5.4, 0], [-3.2, 4.8]], true);
        g.lineJoin = 'round';
        ink(g, K.paper, 1.4);
      });
    },
    megaphone(g, t) {
      for (let i = 0; i < 2; i++) {
        const k = (t * 1.3 + i * 0.5) % 1;
        alpha(g, 1 - k, () => arc(g, 7, -1, 3.5 + k * 5, -0.7, 0.7, 1.4));
      }
      st(g, [[-3, 3], [-1, 9]], 2.2);
      P(g, [[-6, -3.2], [6.5, -9.5], [6.5, 7.5], [-6, 3.2]], true);
      g.lineJoin = 'round';
      ink(g, K.orange);
      rr(g, -10, -3.6, 4.4, 7.2, 1.2, K.steel, 1.4);
    },
    lightning(g, t) {
      const f = (t % 1.7) < 0.1 ? 1.12 : 1;
      scaleAt(g, 0, 0, f, f, () => {
        P(g, [[2.5, -11.5], [-7.5, 1.5], [-1, 1.5], [-3.2, 11.5], [7.5, -2.6], [1, -2.6], [4.8, -11.5]], true);
        g.lineJoin = 'round';
        ink(g, K.gold);
      });
    },
    moon(g, t, o) {
      ci(g, -1, 1, 9);
      ink(g, K.butter);
      g.save();
      ci(g, -1, 1, 9);
      g.clip();
      ci(g, 4, -3, 7.2);
      g.fillStyle = (o && o.bg) || K.paper;
      g.fill();
      g.lineWidth = LW;
      g.strokeStyle = C.ink;
      g.stroke();
      g.restore();
      for (let i = 0; i < 2; i++) {
        const k = (t * 0.45 + i * 0.5) % 1;
        alpha(g, Math.sin(Math.PI * k), () => tx(g, 'z', 6 + k * 4, -4 - k * 9, 5 + k * 3));
      }
    },
    key(g, t) {
      turn(g, 0, 0, -0.55 + wave(t, 2.5) * 0.08, () => {
        rr(g, -1, -1.5, 12, 3, 1.2, K.gold, 1.4);
        rr(g, 6.2, 1.4, 2, 3.2, 0.5, K.gold, 1.2);
        rr(g, 9, 1.4, 2, 2.4, 0.5, K.gold, 1.2);
        ci(g, -5.5, 0, 5);
        ink(g, K.gold);
        ci(g, -5.5, 0, 1.8);
        ink(g, K.paper, 1.2);
      });
    },
    apple(g, t) {
      turn(g, 0, 9, wave(t, 2) * 0.05, () => {
        g.beginPath();
        g.moveTo(0, -5);
        g.bezierCurveTo(-4, -8.4, -10.4, -6, -9.8, 1);
        g.bezierCurveTo(-9.2, 8.2, -4, 10.8, 0, 9.2);
        g.bezierCurveTo(4, 10.8, 9.2, 8.2, 9.8, 1);
        g.bezierCurveTo(10.4, -6, 4, -8.4, 0, -5);
        ink(g, K.red);
        st(g, [[0, -5], [1.2, -10]], 1.7);
        g.beginPath();
        g.ellipse(4.6, -8.6, 3.6, 1.8, -0.5, 0, TAU);
        ink(g, K.green, 1.2);
        arc(g, -4.5, -0.5, 3.4, 3.4, 4.5, 1.3, K.paper);
      });
    },
    coffee(g, t) {
      for (let i = 0; i < 2; i++) {
        const k = (t * 0.6 + i * 0.5) % 1;
        alpha(g, Math.sin(Math.PI * k), () => {
          const x = -3 + i * 5;
          st(g, [[x, -4 - k * 6], [x + 1.4, -6.5 - k * 6], [x, -9 - k * 6]], 1.2, K.grey);
        });
      }
      arc(g, 7.6, 2.6, 3.4, -Math.PI / 2, Math.PI / 2, 1.8);
      R.rr(g, -8.5, -3, 15, 11, 2.6);
      ink(g, K.paper);
      g.beginPath();
      g.ellipse(-1, 10, 10.5, 1.8, 0, 0, TAU);
      ink(g, K.steel, 1.3);
    },
    car(g, t) {
      const y = wave(t, 16) * 0.25;
      g.save();
      g.translate(0, y);
      P(g, [[-11.5, 4], [-11.5, -0.6], [-7.5, -1.6], [-4, -7], [5, -7], [8.4, -1.6], [11.5, -0.6], [11.5, 4]], true);
      g.lineJoin = 'round';
      ink(g, K.red);
      P(g, [[-6, -1.8], [-3.4, -5.4], [-0.5, -5.4], [-0.5, -1.8]], true);
      ink(g, K.sky, 1.1);
      P(g, [[1, -1.8], [1, -5.4], [4.4, -5.4], [6.6, -1.8]], true);
      ink(g, K.sky, 1.1);
      g.restore();
      for (const x of [-6, 6]) {
        ci(g, x, 5, 2.8);
        ink(g, C.ink, 1);
        dot(g, x, 5, 1, K.paper);
      }
    },
    plane(g, t) {
      g.save();
      g.translate(0, wave(t, 2.4) * 1.2);
      g.rotate(-0.35);
      P(g, [[-2, 0], [3, -10], [6.4, -10], [3.8, 0]], true);
      ink(g, K.sky, 1.4);
      P(g, [[-2, 0], [3, 10], [6.4, 10], [3.8, 0]], true);
      ink(g, K.sky, 1.4);
      P(g, [[-9.5, 0], [-11.5, -5.5], [-8.6, -5.5], [-6, 0]], true);
      ink(g, K.sky, 1.3);
      R.rr(g, -11, -2, 22.5, 4, 2);
      ink(g, K.paper, 1.5);
      g.restore();
    },
    flag(g, t) {
      const s = wave(t, 4) * 1.6;
      g.beginPath();
      g.moveTo(-6.5, -10);
      g.quadraticCurveTo(-1, -12 + s, 9, -9.5 - s * 0.5);
      g.lineTo(9, -1 - s * 0.5);
      g.quadraticCurveTo(-1, -3.5 + s, -6.5, -1.5);
      g.closePath();
      ink(g, K.green);
      st(g, [[-6.5, -11], [-6.5, 11.5]], 2.2);
      dot(g, -6.5, -11.5, 1.6);
    },
    gift(g, t) {
      const lid = Math.max(0, wave(t, 2.6)) * 1.6;
      rr(g, -9, -2.5, 18, 13, 1.5, K.red);
      g.fillStyle = K.butter;
      g.fillRect(-1.6, -2.5, 3.2, 13);
      st(g, [[-1.6, -2.5], [-1.6, 10.5]], 1.1);
      st(g, [[1.6, -2.5], [1.6, 10.5]], 1.1);
      g.save();
      g.translate(0, -lid);
      for (const sx of [-1, 1]) {
        g.beginPath();
        g.ellipse(sx * 3.4, -8.6, 3.6, 2.3, sx * 0.5, 0, TAU);
        ink(g, K.butter, 1.3);
      }
      rr(g, -10.5, -7, 21, 4.6, 1.2, K.red);
      g.restore();
    },
    pencil(g, t) {
      const k = (t * 0.8) % 1;
      st(g, R.partial([[-10, 10], [-6, 8.6], [-2, 10.2], [2, 8.8]], k), 1.3, K.blue);
      turn(g, 0, 0, -0.78, () => {
        g.save();
        g.translate(-2 + k * 2.5, 0);
        rr(g, -6, -2.6, 13, 5.2, 0.6, K.butter, 1.4);
        rr(g, 7, -2.6, 3, 5.2, 0.8, K.pink, 1.3);
        P(g, [[-6, -2.6], [-10.6, 0], [-6, 2.6]], true);
        ink(g, K.peach, 1.3);
        dot(g, -10, 0, 0.9);
        g.restore();
      });
    },
    laptop(g, t) {
      rr(g, -8.8, -9, 17.6, 12, 1.6, C.ink, 1.3);
      R.rr(g, -7.4, -7.6, 14.8, 9.2, 0.8);
      g.fillStyle = K.sky;
      g.fill();
      const k = Math.floor(t * 2.5) % 4;
      for (let i = 0; i < 3; i++) {
        st(g, [[-5.6 + (i === 1 ? 1.5 : 0), -5.4 + i * 2.6], [-5.6 + [8, 6, 4][i] * (i <= k ? 1 : 0.25), -5.4 + i * 2.6]], 1.1, i === 1 ? K.redInk : C.ink);
      }
      P(g, [[-11, 4], [11, 4], [9, 8], [-9, 8]], true);
      g.lineJoin = 'round';
      ink(g, K.steel, 1.4);
    },
    question(g, t) {
      turn(g, 0, 0, wave(t, 3) * 0.12, () => {
        ci(g, 0, 0, 10.5);
        ink(g, K.butter);
        tx(g, '?', 0, 0.8, 15);
      });
    },
    smile(g, t) {
      ci(g, 0, 0, 10.5);
      ink(g, K.gold);
      const blink = (t % 2.9) < 0.12 ? 0.2 : 1;
      scaleAt(g, 0, -2.6, 1, blink, () => {
        dot(g, -3.6, -2.6, 1.5);
        dot(g, 3.6, -2.6, 1.5);
      });
      arc(g, 0, 0.4, 5.6, 0.18 * Math.PI, 0.82 * Math.PI, 1.9);
    },
  };

  function draw(g, name, x, y, r, t, o) {
    const fn = ICONS[name];
    if (!fn || r <= 0) {
      return false;
    }
    g.save();
    g.translate(x, y);
    g.scale(r / 12, r / 12);
    g.lineCap = 'round';
    g.lineJoin = 'round';
    fn(g, t || 0, o || {});
    g.restore();
    return true;
  }
  root.STICK_ICONS = { draw, names: Object.keys(ICONS), K };
})(typeof self !== 'undefined' ? self : this);
