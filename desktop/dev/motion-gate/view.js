// 畫面量測（手冊 §5 的「看得見」到「變體差異」）：重播時逐幀看頂點位置。每一項都帶秒數與部位。
// createGeometry 只吃三角形與頂點，不認得模型；createView 接上 runtime.js 的重播。

const HZ = 30;
const HIDDEN = 0.05, SHOWN = 0.5;               // 不透明度：低於 HIDDEN 當作看不見，高於 SHOWN 當作看得見
const FACE_PX = 0.3, PHYSICS_PX = 0.5;          // 動眼、嘴、眉（或物理輸出）時移動超過這麼多的部位，歸到臉（或物理）
const JOIN_LEAD_S = 0.01;

const area2 = (v, a, b, c) => ((v[b] - v[a]) * (v[c + 1] - v[a + 1]) - (v[c] - v[a]) * (v[b + 1] - v[a + 1])) / 2;

/**
 * @param {{ parts: { count: number, offsets: number[], ids: string[], triangles: ArrayLike<ArrayLike<number>> },
 *           base: { v: Float32Array, o: Float32Array }, face: Uint8Array, physics: Uint8Array }} options
 *   base＝預設姿勢；face、physics＝臉（眼、嘴、眉）與物理部位的遮罩
 */
export function createGeometry({ parts, base, face, physics }) {
  const { count, offsets, triangles, ids } = parts;
  const areas = Array.from({ length: count }, (_, i) => {
    const t = triangles[i], o = offsets[i];
    return Float64Array.from({ length: t.length / 3 }, (_, k) => area2(base.v, o + t[k * 3] * 2, o + t[k * 3 + 1] * 2, o + t[k * 3 + 2] * 2));
  });
  const size = areas.map(a => a.reduce((sum, x) => sum + Math.abs(x), 0));
  function edges(v, i) {
    const t = triangles[i], o = offsets[i];
    let sum = 0;
    for (let k = 0; k < t.length; k += 3) for (let q = 0; q < 3; q++) {
      const a = o + t[k + q] * 2, b = o + t[k + (q + 1) % 3] * 2;
      sum += Math.hypot(v[a] - v[b], v[a + 1] - v[b + 1]);
    }
    return sum;
  }
  const length = Array.from({ length: count }, (_, i) => edges(base.v, i));
  const worst = (start) => ({ value: start, part: /** @type {string | null} */ (null) });
  const keep = (w, value, i) => { if (value > w.value) { w.value = value; w.part = ids[i]; } };

  return {
    count, offsets, ids, size,
    /** 看得見、夠大、不是臉的部位（缺陷注入挑對象用） */
    solid: Array.from({ length: count }, (_, i) => i).filter(i => base.o[i] > SHOWN && size[i] > 60 && !face[i]),
    /** 三個頂點都符合 inside(部位內第幾個頂點) 的三角形，占該部位多少面積 */
    areaWhere(i, inside) {
      const t = triangles[i];
      return areas[i].reduce((sum, a, k) => sum + (inside(t[k * 3]) && inside(t[k * 3 + 1]) && inside(t[k * 3 + 2]) ? Math.abs(a) : 0), 0) / size[i];
    },
    /** 翻面的面積占該部位多少，取最嚴重的部位 */
    flip(g) {
      const w = worst(0);
      for (let i = 0; i < count; i++) {
        if (g.o[i] < HIDDEN || size[i] < 5) continue;
        const t = triangles[i], o = offsets[i];
        let flipped = 0;
        for (let k = 0; k < areas[i].length; k++) {
          if (area2(g.v, o + t[k * 3] * 2, o + t[k * 3 + 1] * 2, o + t[k * 3 + 2] * 2) * areas[i][k] < 0) flipped += Math.abs(areas[i][k]);
        }
        keep(w, flipped / size[i], i);
      }
      return w;
    },
    /** 部位所有三角形邊長總和相對預設姿勢的倍率（變長或縮短都算），取最誇張的部位 */
    stretch(g) {
      const w = worst(1);
      for (let i = 0; i < count; i++) {
        if (g.o[i] < SHOWN || size[i] < 20 || face[i]) continue;
        const ratio = edges(g.v, i) / length[i];
        keep(w, Math.max(ratio, 1 / ratio), i);
      }
      return w;
    },
    /** 兩幀之間位移最大的頂點（不含臉與物理部位、不含正在切換的圖層） */
    speed(a, b) {
      const w = worst(0);
      for (let i = 0; i < count; i++) {
        if (physics[i] || face[i] || a.o[i] < SHOWN || b.o[i] < SHOWN) continue;
        for (let j = offsets[i]; j < offsets[i + 1]; j += 2) keep(w, Math.hypot(a.v[j] - b.v[j], a.v[j + 1] - b.v[j + 1]), i);
      }
      return w;
    },
    /** 所有可見頂點位移的 P95；part＝平均移動最多的部位 */
    moved(a, b) {
      const all = new Float64Array(offsets[count] / 2), w = worst(-1);
      let n = 0;
      for (let i = 0; i < count; i++) {
        if ((a.o[i] < HIDDEN && b.o[i] < HIDDEN) || Math.abs(a.o[i] - b.o[i]) > SHOWN) continue;
        const from = n;
        let sum = 0;
        for (let j = offsets[i]; j < offsets[i + 1]; j += 2) { const q = Math.hypot(a.v[j] - b.v[j], a.v[j + 1] - b.v[j + 1]); all[n++] = q; sum += q; }
        if (n > from && size[i] >= 20) keep(w, sum / (n - from), i);
      }
      if (!n) return { value: 0, part: null };
      return { value: all.subarray(0, n).sort()[Math.min(n - 1, Math.floor(n * 0.95))], part: w.part };
    },
    /** 各部位重心 [x, y, 看不看得見]，變體比對用 */
    centroids(g) {
      const c = new Float32Array(count * 3);
      for (let i = 0; i < count; i++) {
        const n = (offsets[i + 1] - offsets[i]) / 2;
        if (g.o[i] < SHOWN || !n) continue;
        let x = 0, y = 0;
        for (let j = offsets[i]; j < offsets[i + 1]; j += 2) { x += g.v[j]; y += g.v[j + 1]; }
        c[i * 3] = x / n; c[i * 3 + 1] = y / n; c[i * 3 + 2] = 1;
      }
      return c;
    },
  };
}

const dot = (a, b) => { let sum = 0; for (let i = 0; i < a.length; i++) sum += a[i] * b[i]; return sum; };

/** 兩段重心軌跡的 DTW 距離（±30% 時間伸縮，先消掉整體幅度）：0＝同一支，約 1＝完全不同 */
export function distance(A, B) {
  const energy = (s) => Math.sqrt(s.reduce((sum, x) => sum + dot(x, x), 0)) || 1;
  const ea = energy(A), eb = energy(B), n = A.length, m = B.length, band = Math.ceil(Math.max(n, m) * 0.3);
  const cost = (a, b) => { let sum = 0; for (let k = 0; k < a.length; k++) { const d = a[k] / ea - b[k] / eb; sum += d * d; } return sum; };
  let previous = new Float64Array(m + 1).fill(Infinity);
  previous[0] = 0;
  for (let i = 1; i <= n; i++) {
    const row = new Float64Array(m + 1).fill(Infinity), middle = Math.round(i * m / n);
    for (let j = Math.max(1, middle - band); j <= Math.min(m, middle + band); j++) {
      row[j] = cost(A[i - 1], B[j - 1]) + Math.min(previous[j], row[j - 1], previous[j - 1]);
    }
    previous = row;
  }
  return Math.sqrt(previous[m] / 2);
}

/** @param {Awaited<ReturnType<typeof import('./runtime.js').createRuntime>>} runtime */
export function createView(runtime) {
  const { rig, params, parts, posed, play, grab, values, raw } = runtime;
  const base = posed({}), maxs = raw.parameters.maximumValues;
  /** 逐一套用參數，標出移動超過 px 的部位 */
  function movedBy(changes, px) {
    const mask = new Uint8Array(parts.count);
    for (const change of changes) {
      const g = posed(change);
      for (let i = 0; i < parts.count; i++) for (let j = parts.offsets[i]; j < parts.offsets[i + 1] && !mask[i]; j++) if (Math.abs(g.v[j] - base.v[j]) > px) mask[i] = 1;
    }
    return mask;
  }
  const { eyeOpen, eyeROpen, eyeX, eyeY, browLY, browRY } = rig.params;
  const face = movedBy([{ [eyeOpen]: 0 }, { [eyeROpen]: 0 }, ...[eyeX, eyeY, browLY, browRY, ...runtime.lipSyncIds, ...rig.mouth].map(id => ({ [id]: 1 }))], FACE_PX);
  const physics = movedBy([...params.physicsOut].map(id => ({ [id]: maxs[params.index[id]] })), PHYSICS_PX);
  posed({});
  const geometry = createGeometry({ parts, base, face, physics });
  const gestureIndex = [...params.gestureOnly].map(id => params.index[id]);

  /**
   * 重播並量 onset 之後 span 秒。speed 每幀最大位移；其餘只在 full 時量：moved P95 位移（相對 onset 的姿勢）、flip、stretch、held 手勢完全舉起的秒數。
   * at＝相對 onset 的秒數。warp(g, t)：直接改頂點（只有缺陷注入用）
   */
  function measure({ clip, seed, onset = 1, span, events = [], full = true, warp = null }) {
    const item = (value) => ({ value, at: 0, part: /** @type {string | null} */ (null) });
    const m = { speed: item(0), moved: item(0), flip: item(0), stretch: item(1), held: 0 };
    const most = (slot, { value, part }, t) => { if (value > slot.value) Object.assign(slot, { value, part, at: Math.round((t - onset) * 100) / 100 }); };
    let first = null, previous = null;
    play({ seconds: onset + span, seed, clip, events, hz: HZ, from: onset - JOIN_LEAD_S - 1 / HZ, onFrame: (t) => {
      const g = grab();
      warp?.(g, t - onset);
      if (previous && t > onset - JOIN_LEAD_S) {
        most(m.speed, geometry.speed(previous, g), t);
        if (full) {
          if (gestureIndex.some(i => values[i] >= 0.9)) m.held += 1 / HZ;
          most(m.flip, geometry.flip(g), t);
          most(m.stretch, geometry.stretch(g), t);
        }
      }
      previous = g;
      if (!full || t < onset - 1e-6) return;
      if (!first) { first = { v: g.v.slice(), o: g.o.slice() }; return; }
      // 起點看不見、後來才出現的圖層（舉起的手臂）：從出現的位置開始算位移，切換本身不算移動
      for (let i = 0; i < parts.count; i++) if (first.o[i] < SHOWN && g.o[i] >= SHOWN) {
        first.o[i] = 1;
        for (let j = parts.offsets[i]; j < parts.offsets[i + 1]; j++) first.v[j] = g.v[j];
      }
      most(m.moved, geometry.moved(first, g), t);
    } });
    return m;
  }

  /** 變體的樣子：同一個亂數種子下，有演和沒演的部位重心差（10 Hz，大部位權重高） */
  function shape({ clip, events, span, seed = 5 }) {
    const record = (options) => {
      const out = [];
      let n = 0;
      play({ seconds: span + 1, seed, hz: HZ, ...options, onFrame: () => { if (n++ % 3 === 0) out.push(geometry.centroids(grab())); } });
      return out;
    };
    const still = record({ events: events.filter(e => e.mode).map(({ at, mode }) => ({ at, mode })) }), acted = record({ clip, events });
    return acted.map((a, k) => {
      const b = still[k], w = new Float32Array(parts.count * 3);
      for (let i = 0; i < parts.count; i++) {
        const weight = Math.sqrt(geometry.size[i]) / 40, x = i * 3;
        if (a[x + 2] && b[x + 2]) { w[x] = (a[x] - b[x]) * weight; w[x + 1] = (a[x + 1] - b[x + 1]) * weight; }
        else if (a[x + 2] !== b[x + 2]) w[x + 2] = 25 * weight * (a[x + 2] - b[x + 2]);
      }
      return w;
    });
  }

  return { geometry, measure, shape };
}
