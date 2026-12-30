// 演出的抽選（domain/repertoire.js）與狀態機接上詞庫後的行為（ADR 0051）。
import test from 'node:test';
import assert from 'node:assert/strict';
import { createController, EXPRESSION_MS, EXPRESSIONS, GESTURES, MOTIONS } from '../../domain/character.js';
import { createRepertoire } from '../../domain/repertoire.js';
import { createRandom } from '../../renderer/animation/ambient.js';

const variant = (name, tone = 'lively', weight = 1, intent = 'success') => ({ name, tone, weight, intent });
const draw = (performances, n = 1000, seed = 7) => {
  const r = createRepertoire({ performances, random: createRandom(seed) });
  return Array.from({ length: n }, () => r.pick('success'));
};
const count = (picks, test_) => picks.filter(test_).length;
const POOL = [...['a', 'b', 'c', 'd', 'e', 'f'].map(n => variant(n)), ...['x', 'y', 'z'].map(n => variant(n, 'tsundere'))];

test('抽 1000 次：不連續重複、每個變體都抽得到、調性約 7：3', () => {
  for (const seed of [1, 2, 3]) {
    const picks = draw(POOL, 1000, seed);
    assert.equal(count(picks, (p, i) => i > 0 && p === picks[i - 1]), 0);
    for (const p of POOL) assert.ok(picks.includes(p), p.name);
    const share = count(picks, p => p.tone === 'tsundere') / picks.length;
    assert.ok(share > 0.25 && share < 0.35, `傲嬌 ${share}`);
  }
});

test('權重大的抽到較多次；某個調性只剩剛演過的那支時換另一個調性', () => {
  const picks = draw([variant('often', 'lively', 5), variant('rare'), variant('other')]);
  assert.ok(count(picks, p => p.name === 'often') > count(picks, p => p.name === 'rare') * 1.3);
  const two = draw([variant('a'), variant('x', 'tsundere')], 100);
  assert.equal(count(two, (p, i) => i > 0 && p === two[i - 1]), 0);
});

test('空詞庫、沒有這個意圖：null；只有一支：一直是它', () => {
  assert.equal(createRepertoire({ performances: [], random: () => 0.5 }).pick('success'), null);
  assert.equal(createRepertoire({ performances: [variant('a', 'lively', 1, 'other')], random: () => 0.5 }).pick('success'), null);
  assert.deepEqual(draw([variant('a')], 3).map(p => p.name), ['a', 'a', 'a']);
});

const T0 = 1_000_000;
const ok = (extra = {}) => ({ type: 'result', ok: true, replies: [], steps: [{ logs: ['✅ 已開啟'] }], ...extra });
const act = (extra = {}) => ({ motion: 'library/a', seconds: 3, expression: EXPRESSIONS.starEyes, gesture: null, ...extra });
const brief = (effects) => effects.filter(e => e.type !== 'pose').map(e => `${e.type}:${e.name}`);

test('沒有詞庫、抽不到：和原本的點頭＋開心完全相同', () => {
  const plain = createController(), empty = createController({ perform: () => null });
  for (const [ev, at] of [[ok(), 0], [ok({ replies: ['好'] }), 5000], [{ type: 'result', ok: false }, 9000]]) {
    assert.deepEqual(empty.handle(ev, T0 + at), plain.handle(ev, T0 + at));
    for (let t = at; t < at + 4000; t += 250) assert.deepEqual(empty.tick(T0 + t), plain.tick(T0 + t));
    assert.deepEqual(empty.snapshot(T0 + at), plain.snapshot(T0 + at));
  }
  assert.deepEqual(brief(createController().handle(ok(), T0)), [`motion:${MOTIONS.nod}`, `expression:${EXPRESSIONS.happy}`]);
});

test('成功、沒有文字回覆：照抽到的演；有文字回覆、失敗都不抽', () => {
  const asked = [], c = createController({ perform: (intent) => { asked.push(intent); return act(); } });
  assert.deepEqual(brief(c.handle(ok(), T0)), ['motion:library/a', `expression:${EXPRESSIONS.starEyes}`]);
  assert.equal(c.snapshot(T0).mode, 'success');
  c.handle(ok({ replies: ['今天多雲'] }), T0 + 5000);
  c.handle({ type: 'result', ok: false }, T0 + 9000);
  assert.deepEqual(asked, ['success']);
});

test('表情維持到動作播完，短的至少維持原本的時間', () => {
  for (const [seconds, ms] of [[3, 3000], [1, EXPRESSION_MS]]) {
    const c = createController({ perform: () => act({ seconds }) });
    c.handle(ok(), T0);
    assert.deepEqual(brief(c.tick(T0 + ms - 1)), []);
    assert.deepEqual(brief(c.tick(T0 + ms)), [`expression:${EXPRESSIONS.neutral}`]);
    assert.equal(c.snapshot(T0 + ms).mode, 'idle');
  }
});

test('手勢照演出的時間舉起與收回', () => {
  const now = createController({ perform: () => act({ gesture: { name: GESTURES.armLeftUp, at: 0, off: 1.8 } }) });
  assert.ok(brief(now.handle(ok(), T0)).includes(`gesture:${GESTURES.armLeftUp}`));
  assert.deepEqual(brief(now.tick(T0 + 1799)), []);
  assert.deepEqual(brief(now.tick(T0 + 1800)), [`gesture:${GESTURES.none}`]);
  const later = createController({ perform: () => act({ gesture: { name: GESTURES.chinRest, at: 0.4, off: 2 } }) });
  assert.ok(!brief(later.handle(ok(), T0)).some(e => e.startsWith('gesture')));
  assert.deepEqual(brief(later.tick(T0 + 399)), []);
  assert.deepEqual(brief(later.tick(T0 + 400)), [`gesture:${GESTURES.chinRest}`]);
  assert.deepEqual(brief(later.tick(T0 + 2000)), [`gesture:${GESTURES.none}`]);
});

test('手勢還沒舉起就被別的事打斷：不再舉；停格太久錯過整段也不舉', () => {
  const perform = () => act({ gesture: { name: GESTURES.chinRest, at: 0.4, off: 1 } });
  const raised = (c, from) => { const out = []; for (let t = from; t < from + 1500; t += 50) out.push(...brief(c.tick(T0 + t))); return out.includes(`gesture:${GESTURES.chinRest}`); };
  const again = createController({ perform });
  again.handle(ok(), T0);
  again.handle({ type: 'executing' }, T0 + 200);
  assert.equal(raised(again, 200), false);
  const failed = createController({ perform });
  failed.handle(ok(), T0);
  failed.handle({ type: 'result', ok: false }, T0 + 200);
  assert.equal(raised(failed, 200), false);
  const frozen = createController({ perform });
  frozen.handle(ok(), T0);
  assert.equal(raised(frozen, 1000), false);
});
