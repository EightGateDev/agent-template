// node packages/agent-template/skills/stick_scene/tests/engine.test.mjs
// The drawing code without a browser: every icon and every scheme form is drawn frame by frame on a stand-in canvas
// that rejects NaN, and the camera is checked to keep the card being explained on screen.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { resolve, dirname } from 'node:path';

const SKILL = resolve(dirname(fileURLToPath(import.meta.url)), '..');

// A 2D context that accepts every call, measures text roughly and throws on a non-finite coordinate.
function fakeCtx() {
  const state = { font: '400 10px x', fillStyle: '#000', strokeStyle: '#000', lineWidth: 1, globalAlpha: 1, textAlign: 'left', textBaseline: 'alphabetic', lineCap: 'butt', lineJoin: 'miter', shadowBlur: 0, shadowColor: '', globalCompositeOperation: 'source-over' };
  const finite = (name, args) => {
    for (const a of args) {
      if (typeof a === 'number' && !Number.isFinite(a)) {
        throw new Error(`${name}(${args.join(', ')}): non-finite argument`);
      }
    }
  };
  const grad = { addColorStop() {} };
  const target = {
    measureText(s) {
      const m = /(\d+(?:\.\d+)?)px/.exec(state.font);
      return { width: String(s).length * (m ? Number(m[1]) : 10) * 0.55 };
    },
    createLinearGradient: (...a) => (finite('createLinearGradient', a), grad),
    createRadialGradient: (...a) => (finite('createRadialGradient', a), grad),
    getLineDash: () => [],
    canvas: { width: 1080, height: 680 },
  };
  return new Proxy(target, {
    get(t, k) {
      if (k in t) {
        return t[k];
      }
      if (k in state) {
        return state[k];
      }
      return (...args) => finite(String(k), args);
    },
    set(t, k, v) {
      if (k === 'globalAlpha' && !Number.isFinite(v)) {
        throw new Error('globalAlpha non-finite');
      }
      state[k] = v;
      return true;
    },
  });
}

function load() {
  const g = { console };
  g.window = g;
  g.self = g;
  g.document = { createElement: () => ({ getContext: () => fakeCtx() }) };
  vm.createContext(g);
  const stick = readFileSync(resolve(SKILL, 'vendor/runtime/stick.js'), 'utf8').split('// ---------------------------------------------------------------- stage')[0];
  vm.runInContext(stick, g, { filename: 'stick.js' });
  for (const f of ['engine/layout.js', 'engine/icons.js', 'engine/scheme.js']) {
    vm.runInContext(readFileSync(resolve(SKILL, f), 'utf8'), g, { filename: f });
  }
  return g;
}

// The same beat timing frame.js builds: a short intro, one segment per item, an end.
function timing(n, last = true) {
  const intro = [0, 0.6];
  const steps = [];
  let t = intro[1];
  for (let i = 0; i < n; i++) {
    steps.push([t, t + 2]);
    t += 2;
  }
  const end = [t, t + (last ? 1.8 : 1.2)];
  return { intro, steps, end, dur: end[1], last };
}

const SAMPLES = {
  flow3: { form: 'flow', items: [{ text: 'Клієнт пише' }, { text: 'Агент розбирає' }, { text: 'Готово' }] },
  flow6: { form: 'flow', items: ['Заявка з сайту', 'Дзвінок менеджера', 'Комерційна пропозиція', 'Договір', 'Оплата рахунку', 'Запуск проєкту'].map((text) => ({ text })) },
  cycle5: { form: 'cycle', items: ['План', 'Робота', 'Перевірка', 'Висновки', 'Покращення'].map((text) => ({ text })) },
  tree8: {
    form: 'tree',
    items: [
      { text: 'Асистент' }, { text: 'Аня', parent: 0 }, { text: 'Іван', parent: 0 }, { text: 'Клієнти', parent: 0 },
      { text: 'Закриті задачі в CS', parent: 1 }, { text: 'Нагадую про дедлайни', parent: 1 }, { text: 'Тихі й гарячі чати', parent: 2 }, { text: 'Прийняв, у роботі', parent: 3 },
    ],
  },
  compare3: {
    form: 'compare', columns: ['Підписка', 'Разова оплата'],
    items: [{ text: 'Ціна на старті', cells: ['низька', 'висока'], win: 0 }, { text: 'Оновлення', cells: ['включені', 'окремо'], win: 0 }, { text: 'Власність', cells: ['оренда', 'назавжди'], win: 1 }],
  },
  timeline5: { form: 'timeline', items: [['Пн', 'Бриф'], ['Вт', 'Ескізи'], ['Ср', 'Правки'], ['Чт', 'Верстка'], ['Пт', 'Запуск']].map(([when, text]) => ({ when, text })) },
  funnel4: { form: 'funnel', items: [['Побачили рекламу', '10 000'], ['Перейшли', '1 200'], ['Залишили заявку', '150'], ['Купили', '40']].map(([text, value]) => ({ text, value })) },
};

test('every icon the layout can pick has a drawing, and each one draws cleanly over time', () => {
  const g = load();
  const ctx = fakeCtx();
  for (const name of g.STICK_LAYOUT.ICONS) {
    for (const t of [0, 0.37, 1.9, 7.3]) {
      assert.equal(g.STICK_ICONS.draw(ctx, name, 10, -20, 10.5, t, { bg: '#fff' }), true, name);
    }
  }
  assert.equal(g.STICK_ICONS.draw(ctx, 'unicorn', 0, 0, 10, 0), false);
});

for (const [name, scheme] of Object.entries(SAMPLES)) {
  for (const presenter of ['person', 'robot', 'none']) {
    test(`${name} with presenter ${presenter} draws every frame`, () => {
      const g = load();
      const tm = timing(scheme.items.length);
      const res = g.STICK_SCHEME.build(`s_${name}`, Object.assign({ presenter }, scheme), tm);
      assert.equal(res.ok, true, JSON.stringify(res.errors));
      const def = g.SCENES[`s_${name}`];
      assert.equal(def.dur, tm.dur);
      const ctx = fakeCtx();
      for (let T = 0; T < tm.dur; T += 1 / 15) {
        def.draw(ctx, { t: T + 3, u: T / tm.dur, on: true, n: 0, since: 99, st: {}, w: 1, wave: 0, wt: -1 });
      }
    });
  }
}

test('a beat that is not the last one also draws its zoom-through exit', () => {
  const g = load();
  const tm = timing(3, false);
  const res = g.STICK_SCHEME.build('mid', SAMPLES.flow3, tm);
  assert.equal(res.ok, true);
  const ctx = fakeCtx();
  for (let T = tm.end[0]; T < tm.dur; T += 0.05) {
    g.SCENES.mid.draw(ctx, { t: T, u: T / tm.dur, on: true, n: 0, since: 99, st: {} });
  }
});

test('the camera keeps the card being explained on screen, and the finale shows the whole board', () => {
  const g = load();
  for (const [name, scheme] of Object.entries(SAMPLES)) {
    for (const presenter of ['person', 'none']) {
      const tm = timing(scheme.items.length);
      const id = `cam_${name}_${presenter}`;
      g.STICK_SCHEME.build(id, Object.assign({ presenter }, scheme), tm);
      const V = g.STICK_SCHEME.viewport(presenter);
      const inView = (p, m = 0) => p[0] >= V.x0 - m && p[0] <= V.x1 + m && p[1] >= V.y0 - m && p[1] <= V.y1 + m;
      tm.steps.forEach(([a, b], i) => {
        const cam = g.STICK_SCHEME.cameraAt(id, (a + b) / 2 + 0.3);
        const box = g.STICK_SCHEME.focusBox(id, i);
        for (const p of [[box.x0, box.y0], [box.x1, box.y1]]) {
          assert.ok(inView(cam.screen(p), 2), `${id}: step ${i + 1} is off screen: ${JSON.stringify(cam.screen(p))} vs ${JSON.stringify(V)}`);
        }
      });
      const fin = g.STICK_SCHEME.cameraAt(id, tm.end[0] + 0.9);
      const B = g.STICK_SCHEME.boardBounds(id);
      for (const p of [[B.x0, B.y0], [B.x1, B.y1]]) {
        assert.ok(inView(fin.screen(p), 3), `${id}: the finale crops the board`);
      }
    }
  }
});
