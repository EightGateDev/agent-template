// node packages/agent-template/skills/stick_scene/tests/layout.test.mjs
// Pure layout of animated schemes: positions, wrapping, limits, icons, room for the little actors. No browser needed.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const L = require('../engine/layout.js');

// Balsamiq Sans averages ~0.52 em per character; good enough to test the geometry.
const measure = (s, size) => s.length * size * 0.52;

function inside(b, R) {
  return b.x >= R.x0 - 0.01 && b.x + b.w <= R.x1 + 0.01 && b.y >= R.top - 0.01 && b.y + b.h <= R.bottom + 0.01;
}
function overlap(a, b, gap = 4) {
  return !(a.x + a.w + gap <= b.x || b.x + b.w + gap <= a.x || a.y + a.h + gap <= b.y || b.y + b.h + gap <= a.y);
}
function assertClean(res) {
  assert.equal(res.ok, true, JSON.stringify(res.errors));
  const R = res.region;
  for (const n of res.nodes) {
    assert.ok(inside(n, R), `node ${n.i}/${n.kind} outside region: ${JSON.stringify(n)}`);
  }
  for (let a = 0; a < res.nodes.length; a++) {
    for (let b = a + 1; b < res.nodes.length; b++) {
      assert.ok(!overlap(res.nodes[a], res.nodes[b], 2), `nodes ${a} and ${b} overlap`);
    }
  }
  // Over a card's top edge sit its icon medal and the actor peeking over the corner: that strip (the crown)
  // stays free of other cards and inside the region.
  for (const n of res.nodes.filter((m) => m.crown > 0)) {
    const z = L.crownZone(n);
    assert.ok(z.y >= R.top - 0.01, `crown of ${n.i} sticks out of the region`);
    for (const m of res.nodes) {
      if (m !== n) {
        assert.ok(!overlap(z, m, 0), `crown of node ${n.i}/${n.kind} collides with node ${m.i}/${m.kind}`);
      }
    }
  }
  const B = res.bounds;
  for (const n of res.nodes) {
    assert.ok(n.x >= B.x0 - 0.01 && n.x + n.w <= B.x1 + 0.01 && n.y >= B.y0 - 0.01 && n.y + n.h <= B.y1 + 0.01, 'bounds hold every node');
  }
}
const items = (...t) => t.map((text) => ({ text }));

test('wrap breaks on words and keeps every line within the width', () => {
  const lines = L.wrap('Менеджер перевіряє заявку клієнта', 70, 14, measure);
  assert.ok(lines.length >= 2);
  for (const l of lines) {
    assert.ok(measure(l, 14) <= 70, l);
  }
  assert.equal(lines.join(' '), 'Менеджер перевіряє заявку клієнта');
});

test('fitBox shrinks the font for one long word and fails past the minimum', () => {
  const ok = L.fitBox('Автоматизація', { maxW: 100 }, measure);
  assert.ok(!ok.error && ok.size < 15 && ok.w <= 100, JSON.stringify(ok));
  const bad = L.fitBox('Надзвичайнодовгесловощоневлазитьніяк', { maxW: 80 }, measure);
  assert.ok(bad.error);
});

test('the icon is picked from what the label is about', () => {
  const cases = {
    'Клієнт пише в чат': 'person',
    'Агент відповідає за 5 хвилин': 'robot',
    'Асистент': 'robot',
    'Оплата рахунку': 'money',
    'Нагадую про дедлайни': 'bell',
    'Закриті задачі в CS': 'check',
    'Терміново': 'fire',
    'Термін здачі': 'clock',
    'Запуск реклами': 'rocket',
    'Бриф': 'doc',
    'ТЗ': 'doc',
    'Налаштування': 'gear',
    'Тест': 'search',
    'Правки': 'pencil',
    'Команда': 'team',
    'Стежу за відповідями і тишею в чатах': 'search',
    'Доставка до дверей': 'truck',
    'Кожен день о 9:00': 'calendar',
    'Ескізи': 'pencil',
  };
  for (const [text, want] of Object.entries(cases)) {
    assert.equal(L.pickIcon({ text }), want, text);
  }
  assert.equal(L.pickIcon({ text: 'Щось xyz' }), null);
  assert.equal(L.pickIcon({ text: 'Етап 2', caption: 'Менеджер дзвонить клієнту' }), 'flag', 'the label first');
  assert.equal(L.pickIcon({ text: 'Етап два', icon: 'rocket' }), 'rocket', 'an explicit icon wins');
  assert.equal(L.pickIcon({ text: 'Клієнт', icon: 'none' }), null, '"none" switches it off');
  assert.equal(L.pickIcon({ text: 'Клієнт', icon: 'unicorn' }), 'person', 'an unknown name falls back to the picked one');
  for (const name of L.ICONS) {
    assert.match(name, /^[a-z]+$/);
  }
});

test('flow of 3 gets icons on top of the text, numbered cards and an actor on each', () => {
  const res = L.layout({ form: 'flow', items: items('Клієнт пише', 'Агент розбирає', 'Готово') }, measure);
  assertClean(res);
  for (const [i, n] of res.nodes.entries()) {
    assert.ok(n.iconR > 0, 'has an icon');
    // The medal sits on the top edge: its lower half needs room inside the card above the text.
    assert.ok(n.padTop >= n.chip - 1 && n.h >= n.padTop + n.lines.length * n.lineH, 'room for the medal and the text');
    assert.equal(n.num, i + 1);
    assert.equal(n.actor, true);
  }
  assert.deepEqual(res.nodes.map((n) => n.icon), ['person', 'robot', 'check']);
});

test('flow of 4 snakes into two rows of two, all links connect', () => {
  const res = L.layout({ form: 'flow', items: items('Клієнт пише', 'Агент розбирає', 'Менеджер підтверджує', 'Готово') }, measure);
  assertClean(res);
  const [a, b, c, d] = res.nodes;
  assert.ok(Math.abs(a.cy - b.cy) < 0.01 && c.cy > a.cy, 'first two on top row, third below');
  assert.ok(c.cx > d.cx, 'second row runs right to left');
  assert.equal(res.links.length, 3);
  const down = res.links[1];
  assert.ok(Math.abs(down.pts[0][0] - down.pts[down.pts.length - 1][0]) < 0.01, 'row change is a vertical arrow');
});

test('a crowded flow of 6 long labels still fits: icons shrink before anything fails', () => {
  const res = L.layout({ form: 'flow', items: items('Заявка з сайту', 'Дзвінок менеджера', 'Комерційна пропозиція', 'Договір і передоплата', 'Оплата рахунку', 'Запуск проєкту') }, measure);
  assertClean(res);
  for (const n of res.nodes) {
    assert.ok(n.lines.length <= 3);
  }
});

test('flow rejects too many steps and too long a label, naming the item', () => {
  const many = L.layout({ form: 'flow', items: items('1', '2', '3', '4', '5', '6', '7') }, measure);
  assert.equal(many.ok, false);
  assert.match(many.errors.join(' '), /6/);
  const long = L.layout({ form: 'flow', items: items('Коротко', 'Цей пункт написано так довго що він ніяк не влазить у маленький блок схеми на екрані телефона навіть дрібним шрифтом') }, measure);
  assert.equal(long.ok, false);
  assert.match(long.errors.join(' '), /пункт 2/);
});

test('an explicit icon is kept, "none" leaves the card with its number only', () => {
  const res = L.layout({ form: 'flow', items: [{ text: 'Етап А', icon: 'rocket' }, { text: 'Клієнт', icon: 'none' }, { text: 'Етап В' }] }, measure);
  assertClean(res);
  assert.equal(res.nodes[0].icon, 'rocket');
  assert.equal(res.nodes[1].icon, null);
  assert.equal(res.nodes[2].icon, 'flag');
});

test('actors can be switched off for the whole scheme', () => {
  const res = L.layout({ form: 'flow', actors: false, items: items('А', 'Б') }, measure);
  assertClean(res);
  assert.ok(res.nodes.every((n) => !n.actor));
});

test('cycle of 5 sits on a ring with a link from every node to the next', () => {
  const res = L.layout({ form: 'cycle', items: items('План', 'Робота', 'Перевірка', 'Висновки', 'Покращення') }, measure);
  assertClean(res);
  assert.equal(res.links.length, 5);
  assert.equal(res.links[4].to, 0);
  for (const l of res.links) {
    assert.ok(l.pts.length >= 2);
  }
  assert.ok(res.extras.center);
});

test('tree puts children below their parent and links each child once', () => {
  const res = L.layout({
    form: 'tree',
    items: [
      { text: 'Власник' },
      { text: 'Продажі', parent: 0 },
      { text: 'Маркетинг', parent: 0 },
      { text: 'Підтримка', parent: 0 },
      { text: 'Менеджер 1', parent: 1 },
      { text: 'Менеджер 2', parent: 1 },
    ],
  }, measure);
  assertClean(res);
  const n = res.nodes;
  assert.ok(n[1].cy > n[0].cy && n[4].cy > n[1].cy);
  assert.ok(n[4].cx < n[5].cx);
  assert.equal(res.links.length, 5);
  assert.ok(n.every((m) => m.num == null), 'a tree is not a sequence: no numbers');
});

test('a typical tree (8 nodes, three levels, real labels) fits with its actors', () => {
  const res = L.layout({
    form: 'tree',
    items: [
      { text: 'Асистент' },
      { text: 'Аня', parent: 0, caption: 'Ані: задачі з дедлайном' },
      { text: 'Іван', parent: 0, caption: 'Івану: підтримка й сповіщення в особисті' },
      { text: 'Клієнти', parent: 0 },
      { text: 'Закриті задачі в CS', parent: 1 },
      { text: 'Нагадую про дедлайни', parent: 1 },
      { text: 'Тихі й гарячі чати', parent: 2 },
      { text: 'Прийняв, у роботі', parent: 3 },
    ],
  }, (s, size) => s.length * size * 0.56);
  assertClean(res);
  assert.equal(res.iconR, 10.5, 'full-size icons still fit');
  assert.equal(res.nodes[1].icon, 'person', 'in an org chart a bare name is a person');
  assert.equal(res.nodes[2].icon, 'person');
});

test('tree rejects a parent that comes later', () => {
  const res = L.layout({ form: 'tree', items: [{ text: 'А' }, { text: 'Б', parent: 2 }, { text: 'В', parent: 0 }] }, measure);
  assert.equal(res.ok, false);
  assert.match(res.errors.join(' '), /пункт 2/);
});

test('compare lays a header, criteria and cells in a grid; the options get the actors', () => {
  const res = L.layout({
    form: 'compare',
    columns: ['Підписка', 'Разова оплата'],
    items: [
      { text: 'Ціна на старті', cells: ['низька', 'висока'], win: 0 },
      { text: 'Оновлення', cells: ['включені', 'окремо'], win: 0 },
      { text: 'Власність', cells: ['оренда', 'назавжди'], win: 1 },
    ],
  }, measure);
  assertClean(res);
  const heads = res.nodes.filter((x) => x.kind === 'head');
  assert.equal(heads.length, 2);
  assert.ok(heads.every((h) => h.actor));
  assert.equal(res.nodes.filter((x) => x.kind === 'crit').length, 3);
  const cells = res.nodes.filter((x) => x.kind === 'cell');
  assert.equal(cells.length, 6);
  assert.equal(cells.filter((x) => x.win).length, 3);
  assert.ok(cells.every((c) => !c.actor));
});

test('compare needs cells for every column', () => {
  const res = L.layout({ form: 'compare', columns: ['А', 'Б'], items: [{ text: 'Ціна', cells: ['1'] }] }, measure);
  assert.equal(res.ok, false);
});

test('timeline of 5 alternates labels around one axis; only the cards above it carry actors', () => {
  const res = L.layout({
    form: 'timeline',
    items: [
      { when: 'Пн', text: 'Бриф' },
      { when: 'Вт', text: 'Ескізи' },
      { when: 'Ср', text: 'Правки' },
      { when: 'Чт', text: 'Верстка' },
      { when: 'Пт', text: 'Запуск' },
    ],
  }, measure);
  assertClean(res);
  const ax = res.extras.axis;
  const boxes = res.nodes.filter((x) => x.kind === 'item');
  assert.ok(boxes[0].cy < ax.y && boxes[1].cy > ax.y, 'alternate sides');
  assert.equal(res.nodes.filter((x) => x.kind === 'when').length, 5);
  for (const b of boxes) {
    assert.equal(!!b.actor, b.cy < ax.y);
  }
});

test('funnel levels narrow from top to bottom, with an icon and the value beside each level', () => {
  const res = L.layout({
    form: 'funnel',
    items: [
      { text: 'Побачили рекламу', value: '10 000' },
      { text: 'Перейшли', value: '1 200' },
      { text: 'Залишили заявку', value: '150' },
      { text: 'Купили', value: '40' },
    ],
  }, measure);
  assertClean(res);
  const lv = res.extras.levels;
  assert.equal(lv.length, 4);
  for (let i = 1; i < lv.length; i++) {
    assert.ok(lv[i].topW < lv[i - 1].topW);
  }
  const B = res.bounds;
  for (const l of lv) {
    assert.ok(l.iconX - l.iconR >= B.x0 - 0.01, 'icon inside the bounds');
    assert.ok(l.valueX + measure(l.value, 14) <= B.x1 + 0.01, 'value inside the bounds');
  }
});

test('unknown form is an error, not a crash', () => {
  const res = L.layout({ form: 'spiral', items: items('А', 'Б') }, measure);
  assert.equal(res.ok, false);
  assert.match(res.errors.join(' '), /flow/);
});
