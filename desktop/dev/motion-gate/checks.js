// 硬檢查（手冊 §5）：項目、門檻與判定。門檻凍結在 VERSION 裡：要改就升版、重跑全部樣本並換新的保留組（ADR 0051）。
// 通過只代表沒有已知的壞法，不代表好看或自然。
import { MOTIONS } from '../../domain/character.js';
import { lintClip, measureCurves } from './curves.js';
import { distance } from './view.js';

export const VERSION = 2;
export const LIMITS = Object.freeze({
  duration: Object.freeze([0.8, 4]), fade: 0.2, jump: 0.08, edge: 0.17, reversal: 6, rise: 0.56, fall: 0.34, attack: 0.04, settle: 0.085,
  moved: 8.5, speed: 1.6, held: 0.5, flip: 0.003, stretch: 1.2, join: 1.5, distance: 0.37,
});

const STAGE = MOTIONS.happy;                    // 重播時借用這個語意動作的位置播演出，不是真的「開心」動作
const VIEW_SEED = 9;

/**
 * 一筆演出：{ motion: motion3 JSON, expression?: 語意表情, gesture?: { name: 語意手勢, at, off（秒，相對動作開始） } | null }
 * @typedef {{ motion: any, expression?: string | null, gesture?: { name: string, at: number, off: number } | null }} Performance
 * @typedef {{ check: string, at: number | null, where: string | null, value: any, limit: any, message: string }} Failure
 *   at＝動作開始後第幾秒；where＝參數或部位
 */

/** @returns {Failure} */
const failure = (check, message, { at = null, where = null, value = null, limit = null } = {}) => ({ check, at, where, value, limit, message });
const round = (x, digits) => Number(x.toFixed(digits));

/** 演出 → 重播事件：動作、表情、手勢與手勢收回 */
export function eventsOf({ expression, gesture }, at = 1) {
  /** @type {{ at: number, motion?: string, expression?: string, gesture?: string, mode?: string }[]} */
  const events = [{ at, motion: STAGE, expression, mode: 'success' }];
  if (gesture) events.push({ at: at + gesture.at, gesture: gesture.name }, { at: at + gesture.off, gesture: 'none' });
  return events;
}
export const stageClip = (performance) => ({ [STAGE]: performance.motion });

/** 只看動作檔 */
export function checkFile(performance, params) {
  const broken = lintClip(performance.motion, params);
  if (broken.length) return broken.map(b => failure('檔案', b.message, b));
  const meta = performance.motion.Meta, m = measureCurves(performance.motion, params), L = LIMITS, out = [];
  const [shortest, longest] = L.duration;
  if (meta.Duration < shortest || meta.Duration > longest) out.push(failure('時長', '秒數', { value: round(meta.Duration, 2), limit: `${shortest}～${longest}` }));
  const fade = Math.min(meta.FadeInTime ?? 1, meta.FadeOutTime ?? 1);
  if (fade < L.fade) out.push(failure('淡入淡出', '秒數', { value: round(fade, 2), limit: `≥ ${L.fade}` }));
  const over = (name, item, limit, what, digits = 2) => { if (item.value > limit) out.push(failure(name, what, { ...item, at: round(item.at, 2), value: round(item.value, digits), limit: `≤ ${limit}` })); };
  const under = (name, item, limit, what) => { if (item.value < limit) out.push(failure(name, what, { ...item, at: round(item.at, 2), value: round(item.value, 3), limit: `≥ ${limit}` })); };
  over('跳格', m.jump, L.jump, '1/60 秒變化與前後的差', 3);
  over('開頭不歸位', m.start, L.edge, '離預設值');
  over('結尾不歸位', m.end, L.edge, '離預設值');
  over('抖動', m.reversal, L.reversal, '0.5 秒內來回次數', 0);
  over('起勢太急', m.rise, L.rise, '0.1 秒內合計幅度增加比例');
  under('起勢太急', m.attack, L.attack, '從 1/5 高度爬升的秒數');
  over('收回太急', m.fall, L.fall, '0.1 秒內合計幅度減少比例');
  under('收回太急', m.settle, L.settle, '降到 1/5 高度的秒數');
  return out;
}

/** 重播一次看畫面。warp 只給缺陷注入用 */
export function checkView(performance, view, { seed = VIEW_SEED, warp = null } = {}) {
  const m = view.measure({ clip: stageClip(performance), seed, span: Math.min(performance.motion.Meta.Duration, 4), events: eventsOf(performance), warp });
  const L = LIMITS, out = [];
  const add = (name, what, { value, at, part }, limit, digits) => out.push(failure(name, what, { at, where: part, value: round(value, digits), limit }));
  if (m.moved.value < L.moved) add('看不見', '位移 P95（px）', m.moved, `≥ ${L.moved}`, 1);
  if (m.speed.value < L.speed) add('沒有重點', '最快一幀的位移（px／幀）', m.speed, `≥ ${L.speed}`, 2);
  if (performance.gesture && m.held < L.held) {
    out.push(failure('手臂閃現', '手勢完全舉起的秒數', { at: performance.gesture.at, where: performance.gesture.name, value: round(m.held, 2), limit: `≥ ${L.held}` }));
  }
  if (m.flip.value > L.flip) add('網格翻面', '翻面的面積比', m.flip, `≤ ${L.flip}`, 3);
  if (m.stretch.value > L.stretch) add('過度拉伸', '邊長倍率', m.stretch, `≤ ${L.stretch}`, 2);
  return { failures: out, measured: m };
}

/** 銜接的六種情況：待機兩個時間點、接在兩支動作中途、中途被兩支動作打斷 */
function joinCases(performance) {
  const T = performance.motion.Meta.Duration, cases = [];
  [11, 12].forEach((seed, i) => { const onset = 1 + i * 1.7; cases.push({ name: `從待機切入（${i + 1}）`, seed, onset, events: eventsOf(performance, onset), span: T + 1 }); });
  for (const other of [MOTIONS.shake, MOTIONS.surprised]) {
    cases.push({ name: `接在 ${other} 中途`, seed: 13, onset: 1.8, events: [{ at: 1, motion: other, mode: 'success' }, ...eventsOf(performance, 1.8)], span: T + 1 });
  }
  for (const [other, portion] of /** @type {[string, number][]} */ ([[MOTIONS.shake, 0.3], [MOTIONS.surprised, 0.55]])) {
    const cut = 1 + T * portion;
    cases.push({ name: `被 ${other} 打斷`, seed: 14, onset: 1, span: T,
      events: [...eventsOf(performance).filter(e => e.at < cut), { at: cut, motion: other }, ...(performance.gesture ? [{ at: cut, gesture: 'none' }] : [])] });
  }
  return cases;
}

/** 銜接時每幀位移比單獨播放多多少。measured＝checkView 的量測 */
export function checkJoin(performance, view, measured) {
  const runs = joinCases(performance).map(({ name, ...options }) => ({ name, speed: view.measure({ clip: stageClip(performance), full: false, ...options }).speed }));
  const alone = Math.min(measured.speed.value, runs[0].speed.value);
  return runs.filter(r => r.speed.value - alone > LIMITS.join).map(({ name, speed }) =>
    failure('銜接', `${name}時每幀多出的位移（px／幀）`, { at: speed.at, where: speed.part, value: round(speed.value - alone, 2), limit: `≤ ${LIMITS.join}` }));
}

/** 全部檢查；檔案格式錯就不重播。回傳失敗清單，空陣列＝通過 */
export function checkPerformance(performance, params, view) {
  const file = checkFile(performance, params);
  if (file.some(f => f.check === '檔案')) return file;
  const { failures, measured } = checkView(performance, view);
  return [...file, ...failures, ...checkJoin(performance, view, measured)];
}

/** 變體的樣子，比距離用 */
export const shapeOf = (performance, view) => view.shape({ clip: stageClip(performance), events: eventsOf(performance), span: performance.motion.Meta.Duration + 0.4 });

/** 和其他變體比距離；others：[{ name, shape }]。太像的每一支一筆失敗 */
export function checkDistinct(shape, others) {
  return others.map(o => ({ name: o.name, d: distance(shape, o.shape) })).filter(o => o.d < LIMITS.distance)
    .map(o => failure('變體太像', `和 ${o.name} 的距離`, { where: o.name, value: round(o.d, 3), limit: `≥ ${LIMITS.distance}` }));
}

/** 一行說明：項目、秒數、部位、量到的值與門檻 */
export function describe({ check, at, where, value, limit, message }) {
  const place = [at === null ? '' : `第 ${at} 秒`, where ?? ''].filter(Boolean).join(' ');
  const numbers = value === null ? '' : `：${value}（門檻 ${limit}）`;
  return `${check}｜${place ? `${place}｜` : ''}${message}${numbers}`;
}
