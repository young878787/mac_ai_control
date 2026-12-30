// 自我檢查：對底稿注入已知的壞法，確認檢查器抓得到（ADR 0051）。底稿、分組與種子放在詞庫資料夾的 samples.json（不進版控）。
// 抓到＝出現底稿自己沒有的失敗項目。底稿本來就卡在同一項時分不出來，記成「不計」，不算抓到也不算漏掉。
import { GESTURES } from '../../domain/character.js';
import { checkFile, checkJoin, checkView, checkPerformance, describe, LIMITS, shapeOf } from './checks.js';
import { cloneClip, curveAt, mapPoints, resampleClip, scaleClip, stretchClip } from './clip.js';
import { distance } from './view.js';

const PER_BASE = 12;                            // 檔案類：每支底稿注入幾次
const VIEW_COUNT = 30;                          // 畫面類：每組每類注入幾次
const VIEW_CHUNK = 10, IDLE_COUNT = 60, IDLE_CHUNK = 15;
const FADES = '淡入淡出為零';
const SNAPPED = 0.25;                           // 起勢、收回太急：瞬移的幅度至少是這支動作峰值的這麼多
const REDRAWS = 20;                             // 注入沒有真的弄壞畫面時最多重抽幾次
const FOLDED = 0.01;                            // 摺線外側完整的三角形至少占部位這麼多面積，才算真的翻面

/** 可重現的亂數（mulberry32） */
export function randomFrom(seed) {
  let s = seed;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = Math.imul(s ^ (s >>> 15), s | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const between = (random, a, b) => a + (b - a) * random();
const choose = (random, list) => list[Math.floor(list.length * random())];
const sign = (random) => (random() < 0.5 ? -1 : 1);

/** 只改一條曲線：edit(t, v, half) → v，結果夾在範圍內 */
function editOne(clip, random, { params, inject }, prepare) {
  const id = choose(random, clip.Curves.map(c => c.Id).filter(x => inject.has(x)));
  const edit = prepare(params.half(id), clip.Meta.Duration);
  return resampleClip(clip, 60, (t, v, curve) => (curve === id ? params.clamp(id, edit(t, v, (x) => params.clamp(id, x))) : v));
}
/**
 * 所有曲線在 cut 之前（或之後）用很短的時間接回預設值。cut 剛好落在動作晃過預設姿勢的瞬間時，瞬移的幅度和待機的晃動差不多
 * （實測 0.4～0.9 px／幀，待機 0.66），沒有弄壞畫面，回傳 null 表示要重抽
 */
function snap(clip, params, cut, width, ending) {
  const curves = clip.Curves.filter(c => c.Id in params.index);
  const size = (t) => Math.hypot(...curves.map(c => (curveAt(c.Segments, t) - params.neutral(c.Id)) / params.half(c.Id)));
  const peak = Math.max(...Array.from({ length: 101 }, (_, i) => size(i / 100 * clip.Meta.Duration)));
  if (size(cut) < SNAPPED * peak) return null;
  const source = Object.fromEntries(clip.Curves.map(c => [c.Id, c.Segments]));
  return resampleClip(clip, 120, (t, _v, id) => {
    const neutral = params.neutral(id), held = curveAt(source[id], ending ? Math.min(t, cut) : Math.max(t, cut));
    if (ending) return t <= cut ? held : t >= cut + width ? neutral : held + (neutral - held) * (t - cut) / width;
    return t >= cut ? held : t <= cut - width ? neutral : neutral + (held - neutral) * (t - cut + width) / width;
  });
}

/** 檔案類缺陷：target＝應該抓到它的項目（拉長超過 8 秒會先被「檔案」擋下，所以有兩個）；make(clip, random, { params, inject }, n) → 壞掉的片段；沒有弄壞時回傳 null，要重抽 */
export const FILE_DEFECTS = {
  跳格: { target: '跳格', make: (clip, random, tools) => editOne(clip, random, tools, (half, T) => {
    const from = between(random, 0.2, 0.6) * T, width = between(random, 0.1, 0.5), jump = between(random, 0.25, 0.8) * half * sign(random);
    return (t, v, clamp) => (t >= from && t < from + width ? (clamp(v + jump) === v ? v - jump : v + jump) : v);
  }) },
  超出範圍: { target: '檔案', make: (clip, random, { params, inject }) => {
    const id = choose(random, clip.Curves.map(c => c.Id).filter(x => inject.has(x))), { Segments } = clip.Curves.find(c => c.Id === id), neutral = params.neutral(id);
    const peak = Math.max(...Array.from({ length: 100 }, (_, i) => Math.abs(curveAt(Segments, i / 100 * clip.Meta.Duration) - neutral)));
    const gain = between(random, 1.1, 2) * params.half(id) / peak;
    return mapPoints(clip, (t, v, curve) => [t, curve === id ? neutral + (v - neutral) * gain : v]);
  } },
  結尾不歸位: { target: '結尾不歸位', make: (clip, random, tools) => editOne(clip, random, tools, (half, T) => {
    const offset = between(random, 0.25, 0.9) * half * sign(random);
    return (t, v) => v + offset * Math.min(1, Math.max(0, (t / T - 0.3) / 0.5));
  }) },
  開頭不歸位: { target: '開頭不歸位', make: (clip, random, tools) => editOne(clip, random, tools, (half, T) => {
    const offset = between(random, 0.25, 0.9) * half * sign(random);
    return (t, v) => v + offset * Math.max(0, 1 - t / T / 0.5);
  }) },
  高頻抖動: { target: '抖動', make: (clip, random, tools) => editOne(clip, random, tools, (half, T) => {
    const hz = between(random, 7, 13), size = between(random, 0.03, 0.1) * half;
    return (t, v) => v + size * Math.sin(2 * Math.PI * hz * t) * Math.min(1, t * 4, (T - t) * 4);
  }) },
  慢動作沒有重點: { target: ['時長', '檔案'], make: (clip, random) => stretchClip(clip, between(random, 2.5, 4)) },
  淡入淡出為零: { target: '淡入淡出', make: (clip, random) => { const out = cloneClip(clip); out.Meta.FadeInTime = out.Meta.FadeOutTime = between(random, 0, 0.05); return out; } },
  收回太急: { target: '收回太急', make: (clip, random, { params }) => snap(clip, params, clip.Meta.Duration * between(random, 0.45, 0.6), between(random, 0.03, 0.1), true) },
  起勢太急: { target: '起勢太急', make: (clip, random, { params }) => snap(clip, params, clip.Meta.Duration * between(random, 0.25, 0.45), between(random, 0.03, 0.08), false) },
  格式或參數錯誤: { target: '檔案', make: (clip, random, { params }, n) => {
    const out = cloneClip(clip), curve = choose(random, out.Curves);
    const ways = [
      () => { out.Meta.TotalSegmentCount += 3; },
      () => { curve.Id = 'NotInModel'; },
      () => { curve.Id = [...params.physicsOut][0]; },
      () => { curve.Id = [...params.locked][0]; },
      () => { curve.Segments[3] = null; },
      () => { curve.Id = choose(random, [...params.gestureOnly]); },
      () => { curve.Segments.pop(); },
      () => { out.Curves.push(cloneClip(curve)); out.Meta.CurveCount++; },
    ];
    ways[n % ways.length]();
    return out;
  } },
};

/**
 * 直接改頂點 0.2 秒：合法參數範圍內做不出來的壞畫面，用來證明量得到。edit(v, 部位索引) 回傳有沒有真的弄壞。
 * warp.real＝部位當時看得見而且真的弄壞了；不是的話這次注入不算數，要重抽
 */
function warpPart(view, random, prepare) {
  const { solid } = view.geometry, i = choose(random, solid), from = between(random, 0.2, 1.2), edit = prepare();
  const warp = (g, t) => {
    if (t < from || t > from + 0.2) return;
    if (edit(g.v, i) && g.o[i] >= 0.5) warp.real = true;
  };
  warp.real = false;
  return warp;
}

/** 畫面類缺陷：make(performance, random, { params, view }) → { performance, warp? } */
export const VIEW_DEFECTS = {
  幅度趨近零: { target: '看不見', make: (p, random, { params }) => ({ performance: { ...p, gesture: null, motion: scaleClip(p.motion, between(random, 0, 0.15), params) } }) },
  手臂閃現: { target: '手臂閃現', make: (p, random) => {
    const name = choose(random, Object.values(GESTURES).filter(g => g !== GESTURES.none)), at = between(random, 0, 0.5);
    return { performance: { ...p, gesture: { name, at, off: at + between(random, 0.1, 0.45) } } };
  } },
  網格翻面: { target: '網格翻面', make: (p, random, { view }) => ({ performance: p, warp: warpPart(view, random, () => {
    const at = between(random, 0.25, 0.7), { offsets } = view.geometry;
    return (v, i) => {                          // 沿一條直線把部位的一側摺到另一側
      const a = offsets[i], b = offsets[i + 1], xs = [];
      for (let j = a; j < b; j += 2) xs.push(v[j]);
      const fold = xs.sort((x, y) => x - y)[Math.floor(xs.length * at)];
      // 只有左右兩排頂點的細長部位，外側沒有完整的三角形，摺過去只是變窄，沒有翻面
      const folded = view.geometry.areaWhere(i, (vertex) => v[a + vertex * 2] > fold);
      for (let j = a; j < b; j += 2) if (v[j] > fold) v[j] = 2 * fold - v[j];
      return folded >= FOLDED;
    };
  }) }) },
  過度拉伸: { target: '過度拉伸', make: (p, random, { view }) => ({ performance: p, warp: warpPart(view, random, () => {
    const gain = between(random, 1.8, 3), axis = random() < 0.5 ? 0 : 1, { offsets } = view.geometry;
    return (v, i) => {
      const a = offsets[i], b = offsets[i + 1];
      let center = 0;
      for (let j = a + axis; j < b; j += 2) center += v[j];
      center /= (b - a) / 2;
      for (let j = a + axis; j < b; j += 2) v[j] = center + (v[j] - center) * gain;
      return true;
    };
  }) }) },
};
export const DEFECTS = Object.freeze([...Object.keys(FILE_DEFECTS), ...Object.keys(VIEW_DEFECTS)]);

/** 換個幅度、快慢、雜訊或微調一個參數：看起來還是同一支，要被判成太像 */
const FAKES = {
  幅度與快慢: (p, random, { params }) => {
    const pace = between(random, 0.85, 1.15), motion = stretchClip(scaleClip(p.motion, between(random, 0.7, 1.3), params), pace);
    return { ...p, motion, gesture: p.gesture && { ...p.gesture, off: p.gesture.off * pace } };
  },
  加雜訊: (p, random) => { const phase = random() * 6; return { ...p, motion: mapPoints(p.motion, (t, v) => [t, v + 0.5 * Math.sin(t * 5 + phase)]) }; },
  單一參數微調: (p, random) => { const id = choose(random, p.motion.Curves).Id, gain = 1 + 0.3 * random(); return { ...p, motion: mapPoints(p.motion, (t, v, curve) => [t, curve === id ? v * gain : v]) }; },
};

/** 重抽到 make 真的弄壞為止；回傳 { bad, redrawn } */
export function drawDefect(make, label) {
  for (let redrawn = 0; redrawn <= REDRAWS; redrawn++) { const bad = make(); if (bad) return { bad, redrawn }; }
  throw new Error(`${label}：重抽 ${REDRAWS} 次都沒有弄壞畫面`);
}

/** 切成可以平行跑的工作，慢的排前面 */
export function selftestJobs(samples) {
  const jobs = [], groups = Object.entries(samples.groups);
  for (const [group] of groups) {
    jobs.push({ kind: 'pairs', group });
    for (const defect of Object.keys(VIEW_DEFECTS)) for (let from = 0; from < VIEW_COUNT; from += VIEW_CHUNK) jobs.push({ kind: 'view', group, defect, from, to: from + VIEW_CHUNK });
    for (let from = 0; from < IDLE_COUNT; from += IDLE_CHUNK) jobs.push({ kind: 'idle', group, from, to: from + IDLE_CHUNK });
  }
  for (const [group, { clips }] of groups) for (const base of clips) jobs.push({ kind: 'fakes', group, base }, { kind: 'join', group, base });
  for (const base of Object.keys(samples.clips)) jobs.push({ kind: 'clean', base });
  for (const [group] of groups) for (const defect of Object.keys(FILE_DEFECTS)) jobs.push({ kind: 'file', group, defect });
  return jobs;
}

/** 在一個程序裡跑工作：底稿自己的檢查結果只算一次 */
export function createRunner({ runtime, view, samples }) {
  const { params } = runtime, tools = { params, view, inject: new Set(samples.inject) }, known = new Map();
  const performance = (name) => {
    const { motionOf, motion, expression, gesture } = samples.clips[name];
    return { motion: motionOf ? runtime.clips[motionOf] : motion, expression, gesture };
  };
  const names = (failures) => new Set(failures.map(f => f.check));
  function baseline(kind, name) {
    const key = `${kind}/${name}`;
    if (!known.has(key)) known.set(key, names(kind === 'file' ? checkFile(performance(name), params) : checkView(performance(name), view).failures));
    return known.get(key);
  }
  function verdict(job, base, target, failures) {
    const targets = [target].flat(), own = baseline(job.kind, base), fresh = [...names(failures)].filter(check => !own.has(check));
    return { kind: 'defect', group: job.group, defect: job.defect, base, caught: fresh.length > 0, onTarget: targets.some(t => fresh.includes(t)),
      skipped: !fresh.length && targets.some(t => own.has(t)), note: failures.map(describe).join('；').slice(0, 200) };
  }

  const run = {
    file({ group, defect, ...job }) {
      const { clips, seed } = samples.groups[group], { make, target } = FILE_DEFECTS[defect], order = DEFECTS.indexOf(defect), rows = [];
      clips.forEach((base, k) => {
        for (let i = 0; i < PER_BASE; i++) {
          const n = k * PER_BASE + i, random = randomFrom(seed + 7919 * order + n);
          const { bad: motion, redrawn } = drawDefect(() => make(performance(base).motion, random, tools, n), `${group} ${defect} ${base}`);
          rows.push({ ...verdict({ ...job, group, defect }, base, target, checkFile({ ...performance(base), motion }, params)), redrawn });
        }
      });
      return rows;
    },
    view({ group, defect, from, to, ...job }) {
      const { clips, seed } = samples.groups[group], { make, target } = VIEW_DEFECTS[defect], rows = [];
      for (let i = from; i < to; i++) {
        const base = clips[i % clips.length], random = randomFrom(seed + 7919 * DEFECTS.indexOf(defect) + i * 13);
        const { bad: failures, redrawn } = drawDefect(() => {
          const { performance: bad, warp = null } = make(performance(base), random, tools), result = checkView(bad, view, { warp });
          return warp && !warp.real ? null : result.failures;
        }, `${group} ${defect} ${base}`);
        rows.push({ ...verdict({ ...job, group, defect }, base, target, failures), redrawn });
      }
      return rows;
    },
    join({ group, base }) {
      const p = performance(base), motion = FILE_DEFECTS[FADES].make(p.motion, randomFrom(samples.groups[group].seed + 77)), bad = { ...p, motion };
      const failures = checkJoin(bad, view, checkView(bad, view).measured);
      return [{ kind: 'join', group, base, caught: failures.length > 0, note: failures.map(describe).join('；') }];
    },
    idle({ group, from, to }) {
      return Array.from({ length: to - from }, (_, i) => {
        const m = view.measure({ seed: samples.groups[group].seed + from + i, span: 3 });
        return { kind: 'idle', group, moved: m.moved.value, speed: m.speed.value, mistaken: m.moved.value >= LIMITS.moved && m.speed.value >= LIMITS.speed };
      });
    },
    fakes({ group, base }) {
      const p = performance(base), shape = shapeOf(p, view), { clips, seed } = samples.groups[group];
      return Object.entries(FAKES).map(([way, make], k) => ({ kind: 'fake', group, base, way,
        distance: distance(shape, shapeOf(make(p, randomFrom(seed + 333 + clips.indexOf(base) * 3 + k), tools), view)) }));
    },
    pairs({ group }) {
      const shapes = samples.groups[group].clips.map(name => ({ name, shape: shapeOf(performance(name), view) }));
      return shapes.flatMap((a, i) => shapes.slice(i + 1).map(b => ({ kind: 'pair', group, pair: `${a.name}／${b.name}`, distance: distance(a.shape, b.shape) })));
    },
    clean({ base }) {
      const failures = checkPerformance(performance(base), params, view), got = [...names(failures)].sort(), expected = [...(samples.clips[base].expect ?? [])].sort();
      return [{ kind: 'clean', base, got, expected, same: JSON.stringify(got) === JSON.stringify(expected), note: failures.map(describe).join('；') }];
    },
  };
  return (job) => run[job.kind](job);
}

/** 彙整：lines＝要印的文字；ok＝漏掉 0、假變體全抓到、待機沒被當成動作、底稿結果和記錄的一致 */
export function summarize(rows, samples) {
  const of = (kind) => rows.filter(r => r.kind === kind), lines = [], problems = [];
  for (const group of Object.keys(samples.groups)) {
    lines.push(`【${group}】${samples.groups[group].clips.length} 支底稿`);
    for (const defect of DEFECTS) {
      const all = of('defect').filter(r => r.group === group && r.defect === defect), counted = all.filter(r => !r.skipped), missed = counted.filter(r => !r.caught);
      if (!counted.length) problems.push(`${group} ${defect}：沒有可以計算的樣本`);
      lines.push(`  ${defect}：抓到 ${counted.length - missed.length}/${counted.length}，對應項目 ${counted.filter(r => r.onTarget).length}` + (all.length > counted.length ? `，不計 ${all.length - counted.length}` : '')
        + (all.some(r => r.redrawn) ? `，重抽 ${all.reduce((sum, r) => sum + (r.redrawn ?? 0), 0)}` : ''));
      for (const r of missed) problems.push(`漏掉 ${group} ${defect} ${r.base}：${r.note || '沒有任何失敗'}`);
    }
  }
  const joins = of('join'), idle = of('idle'), fakes = of('fake'), pairs = of('pair'), alike = fakes.filter(r => r.distance < LIMITS.distance);
  const close = pairs.filter(r => r.distance < LIMITS.distance);
  lines.push(`銜接（關掉淡入淡出、只看畫面，參考）：抓到 ${joins.filter(r => r.caught).length}/${joins.length}`);
  lines.push(`待機被當成動作：${idle.filter(r => r.mistaken).length}/${idle.length}`);
  lines.push(`假變體判成太像：${alike.length}/${fakes.length}，最大距離 ${Math.max(...fakes.map(r => r.distance)).toFixed(3)}`);
  lines.push(`不同動作判成太像（參考）：${close.length}/${pairs.length}${close.map(r => `，${r.pair} ${r.distance.toFixed(3)}`).join('')}`);
  for (const r of idle.filter(x => x.mistaken)) problems.push(`待機被當成動作：${r.group} P95 ${r.moved.toFixed(1)}、${r.speed.toFixed(2)}`);
  for (const r of fakes.filter(x => x.distance >= LIMITS.distance)) problems.push(`假變體沒抓到：${r.base} ${r.way} ${r.distance.toFixed(3)}`);
  for (const r of of('clean')) {
    lines.push(`${r.got.length ? '不通過' : '通過　'} ${r.base}${r.note ? `：${r.note}` : ''}`);
    if (!r.same) problems.push(`底稿結果和記錄的不同：${r.base} 現在是 [${r.got}]，記錄是 [${r.expected}]`);
  }
  const defects = of('defect').filter(r => !r.skipped);
  lines.push(`合計：${DEFECTS.length} 類缺陷，抓到 ${defects.filter(r => r.caught).length}/${defects.length}，漏掉 ${defects.filter(r => !r.caught).length}`);
  return { lines, problems, ok: problems.length === 0 };
}
