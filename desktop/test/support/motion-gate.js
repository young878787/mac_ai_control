// 動作檢查器測試的共用零件：假的參數表（不需要模型檔）與一支會通過檔案檢查的動作。
import { buildClip } from '../../dev/motion-gate/clip.js';

const RANGES = { head: [-30, 30], arm: [-10, 30], lid: [0, 1], gaze: [-1, 1], hair: [-1, 1], sleeve: [0, 1], seam: [0, 1] };
const NEUTRAL = { lid: 1 };
const ids = Object.keys(RANGES);

/** curves.js 的 Params：head、arm 是身體，lid 眼皮，gaze 眼球，hair 物理輸出，sleeve 手臂切換，seam 禁寫 */
export const params = {
  index: Object.fromEntries(ids.map((id, i) => [id, i])),
  physicsOut: new Set(['hair']), gestureOnly: new Set(['sleeve']), locked: new Set(['seam']), still: new Set(['lid']), gaze: new Set(['gaze']),
  range: (id) => RANGES[id],
  neutral: (id) => NEUTRAL[id] ?? 0,
  half: (id) => Math.max(RANGES[id][1] - (NEUTRAL[id] ?? 0), (NEUTRAL[id] ?? 0) - RANGES[id][0]),
  clamp: (id, v) => Math.min(RANGES[id][1], Math.max(RANGES[id][0], v)),
};

/** 蓄力 → 重點 → 停留 → 收回 */
export const goodClip = () => buildClip(2.4, {
  head: [[0, 0], [0.3, -6], [0.8, 18], [1.4, 16], [2.3, 0]],
  arm: [[0, 0], [0.3, -2], [0.8, 26], [1.4, 24], [2.3, 0]],
});
