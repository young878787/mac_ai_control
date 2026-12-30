// 動作檔的靜態檢查與曲線量測（手冊 §5 的「檔案」到「收回太急」）。純函式：只看 motion3 內容與參數資料，不重播、不碰檔案。
// 曲線以 240 Hz 取樣，數值除以參數的半幅（預設值到較遠一端）；「合計幅度」＝所有參數正規化後的平方和開根號，不含眼睛開合、呼吸、張嘴。
import { curveAt } from './clip.js';

/**
 * 參數資料（runtime.js 從模型讀，測試可以自己造）：
 * @typedef {{ index: Record<string, number>, range(id: string): [number, number], neutral(id: string): number, half(id: string): number,
 *             clamp(id: string, v: number): number, physicsOut: Set<string>, gestureOnly: Set<string>, locked: Set<string>,
 *             still: Set<string>, gaze: Set<string> }} Params
 *   still＝眼睛開合、呼吸、張嘴（不算身體幅度）；gaze＝眼球（可以瞬間移動，不查跳格）
 */

const HZ = 240;
const REVERSAL = 0.012;                       // 正規化後反向超過這個量才算一次來回
const LEVELS = [0.8, 0.6, 0.45, 0.35, 0.25, 0.15];   // 起勢、收回時間量幾個高度，取最快的
const SPAN = 24;                              // 0.1 秒

/** 檔案檢查：格式、計數、參數、範圍。回傳 [{ where, value?, limit?, message }]，空陣列＝合格 */
export function lintClip(clip, params) {
  const bad = [];
  const add = (where, message, value = null, limit = null) => bad.push({ where, message, value, limit });
  const meta = clip?.Meta, curves = clip?.Curves;
  if (!meta || !Array.isArray(curves)) { add(null, '缺 Meta 或 Curves'); return bad; }
  if (!(meta.Duration > 0.5 && meta.Duration <= 8)) add('Meta.Duration', `時長 ${meta.Duration} 秒不能重播`, meta.Duration, '0.5～8');
  if (meta.CurveCount !== curves.length) add('Meta.CurveCount', `CurveCount 寫 ${meta.CurveCount}，實際 ${curves.length}`, meta.CurveCount, curves.length);
  let segments = 0, points = 0;
  const seen = new Set();
  for (const curve of curves) {
    const s = curve?.Segments, id = curve?.Id;
    // eslint-disable-next-line local/model-agnostic -- PartOpacity 是 motion3 格式的 Target 名稱，不是模型裡的參數
    if (!['Parameter', 'Model', 'PartOpacity'].includes(curve?.Target)) add(id, `不認得的 Target ${curve?.Target}`);
    if (seen.has(curve?.Target + id)) add(id, '重複的曲線');
    seen.add(curve?.Target + id);
    if (!Array.isArray(s) || s.length < 2 || s.some(x => typeof x !== 'number' || !Number.isFinite(x))) { add(id, '含非有限數值'); continue; }
    points++;
    let i = 2, last = s[0], stepped = false, broken = false;
    const values = [s[1]];
    while (i < s.length) {
      const n = s[i] === 1 ? 3 : [0, 2, 3].includes(s[i]) ? 1 : 0;
      if (!n || i + n * 2 >= s.length) { broken = true; break; }
      if (s[i] >= 2) stepped = true;
      for (let q = 0; q < n; q++) values.push(s[i + 2 + q * 2]);
      const t = s[i + n * 2 - 1];
      if (t < last - 1e-6) broken = true;
      last = t; segments++; points += n; i += 1 + n * 2;
    }
    if (broken) add(id, '區段格式錯誤');
    if (last > meta.Duration + 1e-3) add(id, `最後一點 ${last} 秒超過時長`, last, meta.Duration);
    if (curve.Target !== 'Parameter') continue;
    if (!(id in params.index)) { add(id, '模型沒有這個參數'); continue; }
    if (params.physicsOut.has(id)) add(id, '不可寫物理輸出');
    if (params.locked.has(id)) add(id, '不可寫這個參數');
    if (params.gestureOnly.has(id)) add(id, '手臂切換要走手勢層');
    const [low, high] = params.range(id), min = Math.min(...values), max = Math.max(...values);
    if (min < low - 1e-3 || max > high + 1e-3) add(id, `超出範圍 ${min}～${max}`, min < low - 1e-3 ? min : max, `${low}～${high}`);
    if (stepped) add(id, '用了階梯區段');
  }
  if (segments !== meta.TotalSegmentCount) add('Meta.TotalSegmentCount', `TotalSegmentCount 寫 ${meta.TotalSegmentCount}，實際 ${segments}`, meta.TotalSegmentCount, segments);
  if (points !== meta.TotalPointCount) add('Meta.TotalPointCount', `TotalPointCount 寫 ${meta.TotalPointCount}，實際 ${points}`, meta.TotalPointCount, points);
  return bad;
}

/** 0.5 秒內最多來回幾次；回傳 { count, at }（at＝那段的開頭，秒） */
function reversals(x) {
  const turns = [];
  let last = x[0], direction = 0;
  for (let i = 1; i < x.length; i++) {
    const d = x[i] - last;
    if (direction >= 0 && d < -REVERSAL) { if (direction) turns.push(i / HZ); direction = -1; last = x[i]; }
    else if (direction <= 0 && d > REVERSAL) { if (direction) turns.push(i / HZ); direction = 1; last = x[i]; }
    else if ((direction > 0 && d > 0) || (direction < 0 && d < 0)) last = x[i];
  }
  let count = 0, at = 0;
  for (let a = 0; a < turns.length; a++) {
    let b = a;
    while (b < turns.length && turns[b] < turns[a] + 0.5) b++;
    if (b - a > count) { count = b - a; at = turns[a]; }
  }
  return { count, at };
}

/**
 * 曲線量測。每一項是 { value, at（秒）, where（參數；合計幅度的項目是 null） }。
 * jump 跳格、start／end 頭尾離預設值、reversal 來回次數、rise／fall 0.1 秒內增減比例、attack／settle 爬升與收回秒數。
 */
export function measureCurves(clip, params) {
  const n = Math.floor(clip.Meta.Duration * HZ) + 1;
  const item = (value) => ({ value, at: 0, where: /** @type {string | null} */ (null) });
  const r = { jump: item(0), start: item(0), end: item(0), reversal: item(0), rise: item(0), fall: item(0), attack: item(9), settle: item(9) };
  const most = (slot, value, at, where = null) => { if (value > slot.value) Object.assign(slot, { value, at, where }); };
  const least = (slot, value, at) => { if (value < slot.value) Object.assign(slot, { value, at }); };
  const squares = new Float64Array(n);

  for (const { Target, Id: id, Segments } of clip.Curves) {
    if (Target !== 'Parameter' || !(id in params.index) || params.physicsOut.has(id) || params.still.has(id)) continue;
    const half = params.half(id), neutral = params.neutral(id), x = new Float64Array(n);
    for (let i = 0; i < n; i++) { x[i] = (curveAt(Segments, i / HZ) - neutral) / half; squares[i] += x[i] * x[i]; }
    most(r.start, Math.abs(x[0]), 0, id);
    most(r.end, Math.abs(x[n - 1]), (n - 1) / HZ, id);
    if (!params.gaze.has(id)) {
      // 1/60 秒的變化和前後兩段的平均差多少；有正負號，方向相反的跳格不會被動作本身抵銷
      const step = (i) => (i >= 4 && i < n ? x[i] - x[i - 4] : null);
      for (let i = 4; i < n; i++) {
        const before = step(i - 8), after = step(i + 8), here = step(i);
        most(r.jump, Math.abs(here - (before === null || after === null ? before ?? after ?? 0 : (before + after) / 2)), i / HZ, id);
      }
    }
    const { count, at } = reversals(x);
    most(r.reversal, count, at, id);
  }

  const total = Array.from(squares, Math.sqrt), peak = Math.max(...total) || 1;
  const first = (level) => Math.max(0, total.findIndex(v => v >= level * peak));
  const last = (level) => { let i = n - 1; while (i > 0 && total[i] < level * peak) i--; return i; };
  for (const level of LEVELS) {
    least(r.attack, (first(level) - first(level / 5)) / HZ, first(level / 5) / HZ);
    least(r.settle, (last(level / 5) - last(level)) / HZ, last(level) / HZ);
  }
  for (let i = last(0.8); i < n - 1; i++) most(r.fall, (total[i] - total[Math.min(n - 1, i + SPAN)]) / peak, i / HZ);
  for (let i = 1; i <= first(0.8); i++) most(r.rise, (total[i] - total[Math.max(0, i - SPAN)]) / peak, Math.max(0, i - SPAN) / HZ);
  return r;
}
