// 動作詞庫的載入（ADR 0051）：只有核可清單登記過，而且演出檔、模型、檢查器都和核可時一樣的演出才載入，其餘略過並記一行（進 ui.log）。
// 比對雜湊的那一份內容直接交給畫面，不再讀第二次檔案，避免比對之後又被換掉。
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { EXPRESSIONS, GESTURES } from '../../domain/character.js';
import { checkerFingerprint, CLIPS, MANIFEST, modelFingerprint, performanceProblems } from '../../shared/motion-library.js';

const VOCAB = { expressions: Object.values(EXPRESSIONS), gestures: Object.values(GESTURES).filter(g => g !== GESTURES.none) };
/** 這個模型的詞庫資料夾：<repo>/data/motions/<模型檔名>（不進版控）；root＝desktop/ */
export const libraryDir = (root, modelPath) => path.join(root, '..', 'data', 'motions', path.basename(modelPath, '.model3.json'));
const sha256 = (data) => createHash('sha256').update(data).digest('hex');

/**
 * 載入核可的演出；沒有詞庫（沒有清單）回傳空陣列，畫面照沒有詞庫的樣子演。任何錯誤都只會少載入，不會拋出
 * @param {{ dir: string, modelPath: string, root: string, log?: (line: string) => void }} opts dir＝data/motions/<角色>；root＝desktop/
 * @returns {{ name: string, intent: string, tone: string, weight: number, motion: any, expression: string, gesture: { name: string, at: number, off: number } | null }[]}
 */
export function loadMotionLibrary({ dir, modelPath, root, log = console.warn }) {
  const file = path.join(dir, MANIFEST), skip = (name, why) => { log(`[motion] 略過 ${name}：${why}`); };
  if (!modelPath || !fs.existsSync(file)) return [];
  let entries, model, checker;
  try {
    entries = JSON.parse(fs.readFileSync(file, 'utf8')).entries;
    if (!entries || typeof entries !== 'object' || Array.isArray(entries)) throw new Error('清單格式不對');
    const home = path.dirname(modelPath);
    model = modelFingerprint(fs.readdirSync(home, { recursive: true, encoding: 'utf8' }), (name) => fs.readFileSync(path.join(home, name)), sha256);
    checker = checkerFingerprint((name) => fs.readFileSync(path.join(root, 'dev', 'motion-gate', name), 'utf8'), sha256);
  } catch (e) { skip(MANIFEST, `讀不到核可清單、模型或檢查器（${e.message}）`); return []; }

  const loaded = [], folder = path.join(dir, CLIPS);
  let files = [];
  try { files = fs.readdirSync(folder).filter(name => name.endsWith('.json')).sort(); } catch { /* 沒有資料夾＝沒有檔案，登記過的在下面記 */ }
  for (const name of files) {
    const entry = Object.hasOwn(entries, name) ? entries[name] : null;
    if (!entry) { skip(name, '沒有核可'); continue; }
    if (entry.model !== model) { skip(name, '模型和核可時不同，要重新核可'); continue; }
    if (entry.checker !== checker) { skip(name, '檢查器和核可時不同，要重新核可'); continue; }
    try {
      const bytes = fs.readFileSync(path.join(folder, name));
      if (sha256(bytes) !== entry.sha256) { skip(name, '內容和核可時不同'); continue; }
      const performance = JSON.parse(bytes.toString('utf8')), problems = performanceProblems(performance, VOCAB);
      if (problems.length) { skip(name, problems.join('；')); continue; }
      loaded.push({ name: name.slice(0, -'.json'.length), ...performance });
    } catch (e) { skip(name, `讀不到（${e.message}）`); }
  }
  for (const name of Object.keys(entries)) if (!files.includes(name)) skip(name, '核可過，但檔案不見了');
  return loaded;
}
