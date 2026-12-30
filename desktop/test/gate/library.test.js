// 詞庫：只有核可過、而且演出檔、模型、檢查器都沒變的才載入（main/motion/library.js）；核可要全部條件成立（dev/motion-gate/library.js）。
// 用暫存資料夾裡的假模型與假檢查器，不需要模型檔。
import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { BAD, createLibrary, GOOD, HINTS } from '../../dev/motion-gate/library.js';
import { loadMotionLibrary } from '../../main/motion/library.js';
import { CHECKER_FILES, checkerFingerprint, CLIPS, MANIFEST, modelFingerprint, performanceProblems, PERFORMANCE_MAX_S } from '../../shared/motion-library.js';
import { goodClip } from '../support/motion-gate.js';

const VOCAB = { expressions: ['happy', 'neutral'], gestures: ['armLeftUp'] };
const sha256 = (data) => createHash('sha256').update(data).digest('hex');
const performance = (extra = {}) => ({ intent: 'success', tone: 'lively', weight: 1, motion: goodClip(), expression: 'happy', gesture: null, ...extra });

/** 暫存的角色：模型、檢查器與詞庫；t 結束時刪掉 */
function setup(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'motion-library-')), log = [];
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const dir = path.join(root, 'library'), home = path.join(root, 'model'), modelPath = path.join(home, 'm.model3.json'), checker = path.join(root, 'dev', 'motion-gate');
  for (const d of [path.join(dir, CLIPS), path.join(home, 'expressions'), checker]) fs.mkdirSync(d, { recursive: true });
  for (const [name, text] of [['m.model3.json', '{}'], ['m.moc3', 'moc'], ['m.physics3.json', '{}'], ['expressions/happy.exp3.json', '{}'], ['texture.png', 'png']]) fs.writeFileSync(path.join(home, name), text);
  for (const name of CHECKER_FILES) fs.writeFileSync(path.join(checker, name), `// ${name}\nexport {};\n`);
  const clip = (name) => path.join(dir, CLIPS, name);
  const prints = () => ({ model: modelFingerprint(fs.readdirSync(home, { recursive: true, encoding: 'utf8' }), (name) => fs.readFileSync(path.join(home, name)), sha256),
    checker: checkerFingerprint((name) => fs.readFileSync(path.join(checker, name), 'utf8'), sha256) });
  return { root, dir, home, modelPath, checker, clip, log, prints, library: createLibrary(dir),
    write: (name, p = performance()) => { fs.writeFileSync(clip(name), JSON.stringify(p)); return clip(name); },
    load: () => { log.length = 0; return loadMotionLibrary({ dir, modelPath, root, log: (line) => log.push(line) }); } };
}
/** inspect 的結果（不跑真的檢查）：axis 決定軌跡的方向，不同方向的距離接近 1 */
function inspected(file, axis, { failures = [], problems = [] } = {}) {
  const shape = Array.from({ length: 20 }, (_, k) => { const w = new Float32Array(6); w[axis] = Math.sin(k / 19 * Math.PI); return w; });
  return { file, sha256: sha256(fs.readFileSync(file)), intent: 'success', problems, failures, shape };
}
/** 標「好」並核可兩支 */
function approved(t) {
  const s = setup(t), results = [inspected(s.write('a.json'), 0), inspected(s.write('b.json', performance({ weight: 2 })), 3)];
  s.library.mark(GOOD, results);
  assert.deepEqual(s.library.approve(results, [], s.prints()).map(r => r.reasons), [[], []]);
  return s;
}

test('核可過而且沒變：載入同一份內容，名稱是檔名', (t) => {
  const s = approved(t), loaded = s.load();
  assert.deepEqual(loaded, [{ name: 'a', ...performance() }, { name: 'b', ...performance({ weight: 2 }) }]);
  assert.deepEqual(s.log, []);
});

test('演出檔自己寫了 name：名稱仍然是檔名', (t) => {
  const s = setup(t), result = inspected(s.write('a.json', performance({ name: 'b' })), 0);
  s.library.mark(GOOD, [result]);
  s.library.approve([result], [], s.prints());
  assert.deepEqual(s.load().map(p => p.name), ['a']);
});

test('演出檔改 1 byte：只有那一支載入不到，記一行', (t) => {
  const s = approved(t), bytes = fs.readFileSync(s.clip('a.json'));
  bytes[bytes.length - 2] ^= 1;
  fs.writeFileSync(s.clip('a.json'), bytes);
  assert.deepEqual(s.load().map(p => p.name), ['b']);
  assert.equal(s.log.length, 1);
  assert.match(s.log[0], /a\.json：內容和核可時不同/);
});

test('沒登記的檔案載入不到', (t) => {
  const s = approved(t);
  s.write('c.json');
  assert.deepEqual(s.load().map(p => p.name), ['a', 'b']);
  assert.match(s.log.join(), /c\.json：沒有核可/);
});

test('模型改過（moc3、物理、表情）：全部載入不到；換貼圖不影響', (t) => {
  for (const name of ['m.moc3', 'm.physics3.json', 'expressions/happy.exp3.json']) {
    const s = approved(t);
    fs.appendFileSync(path.join(s.home, name), ' ');
    assert.deepEqual(s.load(), [], name);
    assert.match(s.log[0], /模型和核可時不同/);
  }
  const s = approved(t);
  fs.appendFileSync(path.join(s.home, 'texture.png'), ' ');
  assert.equal(s.load().length, 2);
});

test('檢查器改過任何一個檔：全部載入不到；只有換行不同不算', (t) => {
  for (const name of CHECKER_FILES) {
    const s = approved(t);
    fs.appendFileSync(path.join(s.checker, name), '// 改過\n');
    assert.deepEqual(s.load(), [], name);
    assert.match(s.log[0], /檢查器和核可時不同/);
  }
  const s = approved(t), file = path.join(s.checker, CHECKER_FILES[0]);
  fs.writeFileSync(file, fs.readFileSync(file, 'utf8').replaceAll('\n', '\r\n'));
  assert.equal(s.load().length, 2);
});

test('沒有詞庫是正常情況，不記錄；清單壞掉、檔案不見、檢查器不在，都只是少載入', (t) => {
  const s = setup(t);
  assert.deepEqual([s.load(), s.log], [[], []]);
  for (const text of ['', '{', '{}', '{"entries":[]}', 'null']) {
    fs.writeFileSync(path.join(s.dir, MANIFEST), text);
    assert.deepEqual(s.load(), [], text);
    assert.equal(s.log.length, 1, text);
  }
  const lost = approved(t);
  fs.rmSync(lost.clip('a.json'));
  assert.deepEqual(lost.load().map(p => p.name), ['b']);
  assert.match(lost.log.join(), /a\.json：核可過，但檔案不見了/);
  fs.rmSync(lost.checker, { recursive: true });
  assert.deepEqual(lost.load(), []);
});

test('清單和內容對得上，但格式不對的演出也不載入', (t) => {
  const s = approved(t), text = JSON.stringify(performance({ expression: 'nobody' })), file = path.join(s.dir, MANIFEST);
  fs.writeFileSync(s.clip('a.json'), text);
  const manifest = JSON.parse(fs.readFileSync(file, 'utf8'));
  manifest.entries['a.json'].sha256 = sha256(text);
  fs.writeFileSync(file, JSON.stringify(manifest));
  assert.deepEqual(s.load().map(p => p.name), ['b']);
  assert.match(s.log[0], /沒有這個表情：nobody/);
});

test('40 支比對不超過 100 ms（不含模型大小的影響，真模型在實跑量）', (t) => {
  const s = setup(t), results = Array.from({ length: 40 }, (_, i) => inspected(s.write(`p${i}.json`, performance({ weight: i + 1 })), 0));
  const manifest = Object.fromEntries(results.map(r => [path.basename(r.file), { sha256: r.sha256, ...s.prints() }]));
  fs.writeFileSync(path.join(s.dir, MANIFEST), JSON.stringify({ entries: manifest }));
  const times = Array.from({ length: 5 }, () => { const from = process.hrtime.bigint(); assert.equal(s.load().length, 40); return Number(process.hrtime.bigint() - from) / 1e6; });
  assert.ok(Math.min(...times) <= 100, `最快 ${Math.min(...times).toFixed(1)} ms`);
});

test('核可：沒標、標「不要」、硬檢查沒過、格式不對、和別支太像，都不寫入並說明原因', (t) => {
  const s = setup(t), file = s.write('a.json'), manifest = path.join(s.dir, MANIFEST);
  const reasons = (result, others = []) => s.library.approve([result], others, s.prints())[0].reasons.join('；');
  assert.match(reasons(inspected(file, 0)), /還沒看過這一版/);
  s.library.mark(BAD, [inspected(file, 0)]);
  assert.match(reasons(inspected(file, 0)), /標的是「不要」/);
  s.library.mark(GOOD, [inspected(file, 0)]);
  const jump = { check: '跳格', at: 0.5, where: 'head', value: 0.3, limit: 0.08, message: '1/60 秒的變化' };
  assert.match(reasons(inspected(file, 0, { failures: [jump] })), /^跳格｜第 0\.5 秒 head/);
  assert.match(reasons(inspected(file, 0, { problems: ['weight 要是大於 0 的數字'] })), /weight/);
  const other = inspected(s.write('b.json', performance({ weight: 2 })), 0);
  assert.match(reasons(inspected(file, 0), [other]), /變體太像.*b\.json/);
  assert.equal(reasons(inspected(file, 0), [{ ...other, intent: 'other' }]), '', '不同意圖不比');
  fs.rmSync(manifest);
  const outside = path.join(s.dir, 'a.json');
  fs.copyFileSync(file, outside);
  assert.match(reasons(inspected(outside, 0)), /檔案要放在/);
  assert.equal(fs.existsSync(manifest), false, '沒有一支核可就不寫清單');
});

test('標「好」之後改過內容：標記不算數；同一批裡太像的只收第一支', (t) => {
  const s = setup(t), file = s.write('a.json');
  s.library.mark(GOOD, [inspected(file, 0)]);
  s.write('a.json', performance({ weight: 3 }));
  assert.match(s.library.approve([inspected(file, 0)], [], s.prints())[0].reasons.join(), /還沒看過這一版/);
  const pair = [inspected(file, 0), inspected(s.write('b.json'), 0)];
  s.library.mark(GOOD, pair);
  const [first, second] = s.library.approve(pair, [], s.prints());
  assert.deepEqual(first.reasons, []);
  assert.match(second.reasons.join(), /變體太像/);
  assert.deepEqual(Object.keys(s.library.entries()), ['a.json']);
});

test('lint：沒過的列違規並附修法，和核可過的太像只提醒；核可過的不和自己比，改過內容就重新比', (t) => {
  const s = approved(t), lint = (...results) => s.library.lint(results), a = inspected(s.clip('a.json'), 0), b = inspected(s.clip('b.json'), 3);
  assert.deepEqual(lint(a, b).map(r => [r.errors, r.warnings]), [[[], []], [[], []]]);
  const slow = { check: '沒有重點', at: 0.5, where: 'face', value: 0.8, limit: '≥ 1.6', message: '最快一幀的位移' };
  const report = lint(a, b, inspected(s.write('c.json'), 0, { failures: [slow] }), inspected(s.write('d.json'), 1, { problems: ['weight 要是大於 0 的數字'] }));
  assert.match(report[2].errors.join(), /^沒有重點｜第 0\.5 秒 face.*0\.8（門檻 ≥ 1\.6）\n +修法：縮短/);
  assert.match(report[2].warnings.join(), /^變體太像｜a\.json.*\n +修法：/);
  assert.deepEqual([report[3].errors, report[3].warnings], [['weight 要是大於 0 的數字'], []]);
  s.write('b.json', performance({ weight: 5 }));
  assert.match(lint(a, inspected(s.clip('b.json'), 0))[1].warnings.join(), /a\.json/);
  assert.deepEqual(s.library.clips().map(file => path.basename(file)), ['a.json', 'b.json', 'c.json', 'd.json']);
});

test('每一項硬檢查都有修法，沒有多餘的', () => {
  const source = fs.readFileSync(new URL('../../dev/motion-gate/checks.js', import.meta.url), 'utf8');
  const names = [...source.matchAll(/\b(?:failure|over|under|add)\('([^']+)'/g)].map(m => m[1]);
  assert.deepEqual([...new Set(names)].sort(), Object.keys(HINTS).sort());
});

test('演出格式：意圖、調性、權重、表情、手勢、長度上限', () => {
  const bad = (extra) => performanceProblems(performance(extra), VOCAB).length;
  assert.deepEqual(performanceProblems(performance(), VOCAB), []);
  assert.deepEqual(performanceProblems(performance({ gesture: { name: 'armLeftUp', at: 0, off: 1 } }), VOCAB), []);
  const long = goodClip(); long.Meta.Duration = PERFORMANCE_MAX_S + 0.1;
  for (const extra of [{ intent: 'nope' }, { tone: 'toString' }, { tone: null }, { weight: 0 }, { weight: '1' }, { expression: 'x' }, { motion: null }, { motion: long },
    { gesture: undefined }, { gesture: { name: 'none', at: 0, off: 1 } }, { gesture: { name: 'armLeftUp', at: 1, off: 1 } }, { gesture: { name: 'armLeftUp', at: 0, off: 11 } }]) {
    assert.equal(bad(extra), 1, JSON.stringify(extra).slice(0, 80));
  }
  assert.equal(performanceProblems(null, VOCAB).length, 1);
});
