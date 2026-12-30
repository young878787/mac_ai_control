// 演出的抽選（ADR 0051）：意圖 → 這次演哪一支。純邏輯，亂數由呼叫端傳入。
// 先照比例抽調性，再在那個調性裡依權重抽；不連續重複同一支，最近演過的降權（做法同注意力導演的閒置動作）。
import { TONES } from '../shared/motion-library.js';
import { pickWeighted, RECENT_DECAY } from './attention.js';

const RECENT = 4;                               // 記最近幾支

/**
 * @param {{ performances: any[], random: () => number }} options performances：每筆要有 intent、tone、weight，其餘欄位原樣交回
 */
export function createRepertoire({ performances, random }) {
  const recent = [];
  return {
    /** 沒有這個意圖的演出回傳 null，由呼叫端照沒有詞庫的樣子演；只有一支時只能重複它 */
    pick(intent) {
      const all = performances.filter(p => p.intent === intent), last = recent[recent.length - 1];
      if (!all.length) return null;
      const pool = all.length > 1 ? all.filter(p => p !== last) : all;
      const tones = Object.keys(TONES).filter(tone => pool.some(p => p.tone === tone));
      const tone = pickWeighted(tones, tones.map(name => TONES[name]), random), variants = pool.filter(p => p.tone === tone);
      const chosen = pickWeighted(variants, variants.map(p => p.weight * RECENT_DECAY ** recent.filter(r => r === p).length), random);
      recent.push(chosen);
      if (recent.length > RECENT) recent.shift();
      return chosen;
    },
  };
}
