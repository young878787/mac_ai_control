// motion3 片段的純函式：取樣、由關鍵影格產生、逐點修改、重新取樣。不碰檔案與模型；參數資料由呼叫端傳入（runtime.js 的 params）。
// Segments 格式：先是起點 (t, v)，之後每段＝類型＋點：0 線性、2 階梯、3 反向階梯各 1 個點，1 貝茲 3 個點。

const BEZIER = 1;
const pointsOf = (type) => (type === BEZIER ? 3 : 1);

/** 曲線在 t 秒的值；t 在起點之前回起點的值，超過終點回終點的值 */
export function curveAt(segments, t) {
  let x0 = segments[0], y0 = segments[1], i = 2;
  if (t <= x0) return y0;
  while (i < segments.length) {
    const type = segments[i];
    if (type === BEZIER) {
      const x3 = segments[i + 5], y3 = segments[i + 6];
      if (t <= x3) {
        const xa = segments[i + 1], ya = segments[i + 2], xb = segments[i + 3], yb = segments[i + 4];
        let low = 0, high = 1, m = 0;
        for (let n = 0; n < 24; n++) {
          m = (low + high) / 2;
          const u = 1 - m;
          if (u * u * u * x0 + 3 * u * u * m * xa + 3 * u * m * m * xb + m * m * m * x3 < t) low = m; else high = m;
        }
        const u = 1 - m;
        return u * u * u * y0 + 3 * u * u * m * ya + 3 * u * m * m * yb + m * m * m * y3;
      }
      x0 = x3; y0 = y3; i += 7;
    } else {
      const x1 = segments[i + 1], y1 = segments[i + 2];
      if (t <= x1) {
        if (type === 0) return y0 + (y1 - y0) * (t - x0) / (x1 - x0 || 1);
        return type === 2 && t < x1 ? y0 : y1;
      }
      x0 = x1; y0 = y1; i += 3;
    }
  }
  return y0;
}

export const cloneClip = (clip) => structuredClone(clip);

/**
 * 關鍵影格 → motion3。每一段都是起訖速度為 0 的貝茲。
 * @param {number} duration 秒
 * @param {Record<string, [number, number][]>} keys 參數 → [[秒, 值], …]
 * @param {number} [fade] 淡入淡出（秒）
 */
export function buildClip(duration, keys, fade = 0.35) {
  let segments = 0, points = 0;
  const Curves = Object.entries(keys).map(([Id, frames]) => {
    const out = [frames[0][0], frames[0][1]];
    points++;
    for (let i = 1; i < frames.length; i++) {
      const [t0, v0] = frames[i - 1], [t1, v1] = frames[i], d = t1 - t0;
      out.push(BEZIER, +(t0 + d * 0.42).toFixed(4), v0, +(t1 - d * 0.42).toFixed(4), v1, t1, v1);
      segments++; points += 3;
    }
    return { Target: 'Parameter', Id, Segments: out };
  });
  return { Version: 3, Meta: { Duration: duration, Fps: 30, Loop: false, AreBeziersRestricted: true, CurveCount: Curves.length,
    TotalSegmentCount: segments, TotalPointCount: points, UserDataCount: 0, TotalUserDataSize: 0, FadeInTime: fade, FadeOutTime: fade }, Curves };
}

/** 每個點（含貝茲控制點）經過 change(t, v, id) → [t, v]；只動參數曲線，回傳新片段 */
export function mapPoints(clip, change) {
  const out = cloneClip(clip);
  for (const curve of out.Curves) {
    if (curve.Target !== 'Parameter') continue;
    const s = curve.Segments;
    [s[0], s[1]] = change(s[0], s[1], curve.Id);
    for (let i = 2; i < s.length; i += 1 + pointsOf(s[i]) * 2) {
      for (let q = 0; q < pointsOf(s[i]); q++) { const a = i + 1 + q * 2; [s[a], s[a + 1]] = change(s[a], s[a + 1], curve.Id); }
    }
  }
  return out;
}

/** 幅度乘上 gain（以預設值為中心，夾在參數範圍內） */
export const scaleClip = (clip, gain, params) => mapPoints(clip, (t, v, id) => [t, params.clamp(id, params.neutral(id) + (v - params.neutral(id)) * gain)]);

/** 時間拉長 k 倍 */
export function stretchClip(clip, k) {
  const out = mapPoints(clip, (t, v) => [t * k, v]);
  out.Meta.Duration *= k;
  return out;
}

/** 每秒 hz 點重新取樣成折線，每個點經過 change(t, v, id) → v（注入跳格、雜訊用） */
export function resampleClip(clip, hz, change) {
  const out = cloneClip(clip), duration = out.Meta.Duration, n = Math.round(duration * hz);
  for (const curve of out.Curves) {
    const s = [];
    for (let i = 0; i <= n; i++) {
      const t = i / n * duration, v = change(t, curveAt(curve.Segments, t), curve.Id);
      if (i) s.push(0, t, v); else s.push(t, v);
    }
    curve.Segments = s;
  }
  out.Meta.TotalSegmentCount = n * out.Curves.length;
  out.Meta.TotalPointCount = (n + 1) * out.Curves.length;
  return out;
}
