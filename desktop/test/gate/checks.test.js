// 動作檢查器（dev/motion-gate/，ADR 0051）：不需要模型檔的部分——片段工具、檔案檢查、幾何量測、變體距離、缺陷彙整。
// 接上真模型的完整驗證是 node dev/motion-gate/cli.js selftest。
import test from 'node:test';
import assert from 'node:assert/strict';
import { checkDistinct, checkFile, describe, LIMITS, VERSION } from '../../dev/motion-gate/checks.js';
import { buildClip, curveAt, mapPoints, resampleClip, stretchClip } from '../../dev/motion-gate/clip.js';
import { DEFECTS, drawDefect, FILE_DEFECTS, randomFrom, summarize } from '../../dev/motion-gate/defects.js';
import { createGeometry, distance } from '../../dev/motion-gate/view.js';
import { goodClip, params } from '../support/motion-gate.js';

/** 把 b 的曲線併進 a */
function merge(a, b) {
  const Meta = { ...a.Meta }, Curves = [...a.Curves, ...b.Curves];
  Meta.CurveCount = Curves.length;
  Meta.TotalSegmentCount = Curves.reduce((n, c) => n + (c.Segments.length - 2) / 7, 0);
  Meta.TotalPointCount = Meta.TotalSegmentCount * 3 + Curves.length;
  return { ...a, Meta, Curves };
}
const checksOf = (motion) => checkFile({ motion }, params).map(f => f.check);

test('門檻凍結：改任何一項都要升 VERSION（重跑全部樣本、換保留組，ADR 0051）', () => {
  assert.deepEqual({ VERSION, ...LIMITS }, { VERSION: 2, duration: [0.8, 4], fade: 0.2, jump: 0.08, edge: 0.17, reversal: 6, rise: 0.56, fall: 0.34,
    attack: 0.04, settle: 0.085, moved: 8.5, speed: 1.6, held: 0.5, flip: 0.003, stretch: 1.2, join: 1.5, distance: 0.37 });
  assert.ok(Object.isFrozen(LIMITS) && Object.isFrozen(LIMITS.duration));
});

test('curveAt：線性、階梯、反向階梯、貝茲，超出頭尾回端點的值', () => {
  assert.equal(curveAt([0, 0, 0, 1, 10], 0.25), 2.5);
  assert.equal(curveAt([0, 1, 2, 1, 10], 0.9), 1);
  assert.equal(curveAt([0, 1, 3, 1, 10], 0.1), 10);
  assert.ok(Math.abs(curveAt([0, 0, 1, 0.42, 0, 0.58, 10, 1, 10], 0.5) - 5) < 1e-4);
  assert.equal(curveAt([0, 3, 0, 1, 10], -1), 3);
  assert.equal(curveAt([0, 3, 0, 1, 10], 9), 10);
});

test('buildClip 產生的檔案計數正確，拉長、取樣之後也通過檔案檢查', () => {
  assert.deepEqual(checksOf(goodClip()), []);
  assert.deepEqual(checksOf(stretchClip(goodClip(), 1.2)), []);
  assert.deepEqual(checksOf(resampleClip(goodClip(), 120, (_t, v) => v)), []);
});

test('檔案檢查：格式、計數、不存在或不可寫的參數、範圍、階梯，都說出是哪個參數', () => {
  const broken = (edit) => { const c = goodClip(); edit(c); return checkFile({ motion: c }, params); };
  const cases = [
    [c => { c.Meta.TotalPointCount++; }, 'Meta.TotalPointCount'], [c => { c.Meta.CurveCount = 9; }, 'Meta.CurveCount'],
    [c => { c.Curves[0].Id = 'tail'; }, 'tail'], [c => { c.Curves[0].Id = 'hair'; }, 'hair'], [c => { c.Curves[0].Id = 'seam'; }, 'seam'],
    [c => { c.Curves[0].Id = 'sleeve'; }, 'sleeve'], [c => { c.Curves[1].Id = 'head'; }, 'head'], [c => { c.Curves[0].Segments[3] = null; }, 'head'],
    [c => { c.Curves[0].Segments.pop(); }, 'head'], [c => { c.Curves[1].Segments[1] = 31; }, 'arm'], [c => { c.Curves[0].Segments = []; }, 'head'],
    [c => { c.Curves[0] = { Target: 'Parameter', Id: 'head', Segments: [0, 0, 2, 1, 5] }; }, 'head'], [c => { c.Curves[0].Target = 'Other'; }, 'head'],
  ];
  for (const [edit, where] of cases) {
    const failures = broken(edit);
    assert.ok(failures.length > 0 && failures.every(f => f.check === '檔案'), edit.toString());
    assert.ok(failures.some(f => f.where === where), `${edit} 應該指出 ${where}，得到 ${JSON.stringify(failures)}`);
  }
  for (const junk of [null, {}, { Meta: {} }, { Meta: {}, Curves: [null] }]) assert.equal(checkFile({ motion: junk }, params)[0].check, '檔案');
});

test('每一類檔案缺陷都由對應的項目抓到，並帶秒數與參數（假參數表、20 個種子）', () => {
  const tools = { params, inject: new Set(['head', 'arm']) };
  for (const [name, { make, target }] of Object.entries(FILE_DEFECTS)) {
    for (let n = 0; n < 20; n++) {
      const random = randomFrom(1000 + n), { bad: motion } = drawDefect(() => make(goodClip(), random, tools, n), name), failures = checkFile({ motion }, params);
      assert.ok(failures.some(f => [target].flat().includes(f.check)), `${name} #${n}：${failures.map(describe).join('；') || '沒有失敗'}`);
    }
  }
  const jump = checkFile({ motion: FILE_DEFECTS.跳格.make(goodClip(), randomFrom(3), tools, 0) }, params).find(f => f.check === '跳格');
  assert.ok(['head', 'arm'].includes(jump.where) && jump.at > 0 && jump.value > LIMITS.jump);
  assert.match(describe(jump), /^跳格｜第 [\d.]+ 秒 (head|arm)｜.+：[\d.]+（門檻 ≤ 0\.08）$/);
});

test('瞬移時剛好晃過預設姿勢的注入不算數，會重抽；一直抽不到就拋錯', () => {
  const wave = buildClip(2.4, { head: Array.from({ length: 13 }, (_, i) => [i * 0.2, i === 3 || i === 0 || i === 12 ? 0 : 12]) });
  const at = (r) => FILE_DEFECTS.起勢太急.make(wave, () => r, { params });   // cut＝時長的 0.25＋0.2r
  assert.equal(at(0), null);
  assert.ok(checkFile({ motion: at(0.6) }, params).some(f => f.check === '起勢太急'));
  assert.throws(() => drawDefect(() => null, '測試'), /重抽 20 次/);
});

test('眼皮、眼球可以瞬間變化，不算跳格；同樣的變化放在頭上就算', () => {
  const add = (id, frames) => { const c = goodClip(); c.Curves = c.Curves.filter(x => x.Id !== id); return checksOf(merge(c, buildClip(2.4, { [id]: frames }))); };
  assert.deepEqual(add('lid', [[0, 1], [1, 1], [1.01, 0], [1.1, 1]]), []);
  assert.deepEqual(add('gaze', [[0, 0], [1, 0], [1.005, 0.3], [2, 0]]), []);
  assert.deepEqual(add('head', [[0, 0], [1, 0], [1.005, 9], [2, 0]]), ['跳格']);
});

// 兩個 40×40 的方形部位，各 9 個頂點、8 個三角形；第二個是臉
const grid = (x0) => Array.from({ length: 9 }, (_, i) => [x0 + (i % 3) * 20, Math.floor(i / 3) * 20]).flat();
const TRIANGLES = [0, 1, 3, 1, 4, 3, 1, 2, 4, 2, 5, 4, 3, 4, 6, 4, 7, 6, 4, 5, 7, 5, 8, 7];
const parts = { count: 2, offsets: [0, 18, 36], ids: ['body', 'eye'], triangles: [TRIANGLES, TRIANGLES] };
const pose = (edit = (_v) => {}, o = [1, 1]) => { const v = Float32Array.from([...grid(0), ...grid(100)]); edit(v); return { v, o: Float32Array.from(o) }; };
const geometry = createGeometry({ parts, base: pose(), face: Uint8Array.from([0, 1]), physics: new Uint8Array(2) });

test('幾何：翻面、拉伸、位移都說出是哪個部位，臉不算拉伸與速度', () => {
  assert.deepEqual(geometry.solid, [0]);
  assert.deepEqual(geometry.flip(pose()), { value: 0, part: null });
  const folded = geometry.flip(pose(v => { for (let j = 0; j < 18; j += 2) if (v[j] > 20) v[j] = 40 - v[j]; }));
  assert.deepEqual(folded, { value: 0.5, part: 'body' });
  assert.equal(geometry.areaWhere(0, k => grid(0)[k * 2] >= 20), 0.5);
  const wide = geometry.stretch(pose(v => { for (let j = 0; j < 18; j += 2) v[j] *= 2; }));
  assert.ok(wide.part === 'body' && wide.value > 1.3);
  assert.equal(geometry.stretch(pose(v => { for (let j = 18; j < 36; j++) v[j] *= 3; })).part, null);
  const moved = pose(v => { v[8] += 3; v[9] += 4; v[20] += 50; });
  assert.deepEqual(geometry.speed(pose(), moved), { value: 5, part: 'body' });
  assert.equal(geometry.speed(pose(), pose(v => { v[8] += 9; }, [0.2, 1])).value, 0, '正在切換的圖層不算');
});

test('變體距離：只差幅度＝0，不同部位接近 1；太像的指出是哪一支', () => {
  const track = (axis, gain) => Array.from({ length: 20 }, (_, k) => { const w = new Float32Array(6); w[axis] = gain * Math.sin(k / 19 * Math.PI); return w; });
  assert.ok(distance(track(0, 1), track(0, 3)) < 1e-6);
  assert.ok(distance(track(0, 1), track(3, 1)) > 0.9);
  const failures = checkDistinct(track(0, 1), [{ name: 'same', shape: track(0, 2) }, { name: 'other', shape: track(3, 1) }]);
  assert.deepEqual(failures.map(f => [f.check, f.where]), [['變體太像', 'same']]);
});

test('自我檢查的彙整：漏掉一個、待機被當成動作、底稿結果變了，都算不通過；不計的不算抓到', () => {
  const samples = { groups: { g: { clips: ['a'] } }, clips: { a: {} } };
  const defect = (name, extra = {}) => ({ kind: 'defect', group: 'g', defect: name, base: 'a', caught: true, onTarget: true, skipped: false, note: '', ...extra });
  const rows = [...DEFECTS.map(name => defect(name)), { kind: 'fake', group: 'g', base: 'a', way: 'w', distance: 0.1 },
    { kind: 'idle', group: 'g', moved: 3, speed: 0.4, mistaken: false }, { kind: 'clean', base: 'a', got: [], expected: [], same: true, note: '' }];
  assert.equal(summarize(rows, samples).ok, true);
  assert.equal(summarize([...rows, defect('跳格', { caught: false })], samples).ok, false);
  assert.equal(summarize([...rows, defect('跳格', { caught: false, skipped: true })], samples).ok, true);
  assert.equal(summarize(rows.filter(r => r.defect !== '跳格'), samples).ok, false, '整類沒有樣本不可以算通過');
  assert.equal(summarize([...rows, { kind: 'idle', group: 'g', moved: 9, speed: 2, mistaken: true }], samples).ok, false);
  assert.equal(summarize([...rows, { kind: 'fake', group: 'g', base: 'a', way: 'w', distance: 0.5 }], samples).ok, false);
  assert.equal(summarize([...rows, { kind: 'clean', base: 'a', got: ['跳格'], expected: [], same: false, note: '' }], samples).ok, false);
});

test('mapPoints 不改原本的片段', () => {
  const c = goodClip(), before = JSON.stringify(c);
  mapPoints(c, (t, v) => [t, v * 2]);
  assert.equal(JSON.stringify(c), before);
});
