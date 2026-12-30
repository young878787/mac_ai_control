// 詞庫的檔案（ADR 0051）：使用者的標記（baseline.json）、核可（manifest.json）、預覽。格式與指紋的約定在 shared/motion-library.js。
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { EXPRESSIONS, GESTURES } from '../../domain/character.js';
import { checkerFingerprint, CLIPS, MANIFEST, modelFingerprint, performanceProblems } from '../../shared/motion-library.js';
import { checkDistinct, checkPerformance, describe, eventsOf, shapeOf, stageClip, VERSION } from './checks.js';
import { createPainter, encodeApng } from './draw.js';
import { DESKTOP, readJSON } from './runtime.js';

export const GOOD = '好', BAD = '不要';
const BASELINE = 'baseline.json', PREVIEW = 'preview';
const PREVIEW_HZ = 30, PREVIEW_EVERY = 2;       // 模擬 30 fps，每 2 幀存一張
const LEAD_S = 0.6, TAIL_S = 0.8;                // 預覽在動作前後留的待機
const VOCAB = { expressions: Object.values(EXPRESSIONS), gestures: Object.values(GESTURES).filter(g => g !== GESTURES.none) };
/** 每一項沒過時先試什麼（手冊 §6）；鍵是 checks.js 的項目名稱 */
export const HINTS = Object.freeze({
  檔案: '照訊息修動作檔的格式、參數或範圍',
  時長: '總長改到 0.8～4 秒',
  淡入淡出: '淡入淡出用 0.35 秒',
  跳格: '刪掉多餘的關鍵影格，改用起訖速度為 0 的曲線',
  開頭不歸位: '所有曲線的起點設回預設值',
  結尾不歸位: '所有曲線的終點設回預設值',
  抖動: '刪掉多餘的關鍵影格，改用起訖速度為 0 的曲線',
  起勢太急: '拉長蓄力到重點的時間',
  收回太急: '拉長收回，至少留 0.6 秒',
  看不見: '加大手臂外張，再加頭身；不要只加表情',
  沒有重點: '縮短蓄力到重點的時間，不是加大幅度',
  手臂閃現: '手勢維持拉長到 1 秒以上',
  網格翻面: '降低那一秒帶動這個部位的參數幅度',
  過度拉伸: '降低那一秒帶動這個部位的參數幅度',
  銜接: '降低重點幅度或停留時間；淡入淡出用 0.35 秒',
  變體太像: '換動作的部位或方向；只改幅度、快慢不會過',
});
const sha256 = (data) => createHash('sha256').update(data).digest('hex');

/** 先寫暫存檔再改名：寫到一半中斷不會留下壞掉的清單 */
function writeJSON(file, data) {
  fs.writeFileSync(`${file}.tmp`, `${JSON.stringify(data, null, 1)}\n`);
  fs.renameSync(`${file}.tmp`, file);
}

/** 現在的模型與檢查器指紋 */
export function fingerprints(modelPath) {
  const home = path.dirname(modelPath);
  return {
    model: modelFingerprint(fs.readdirSync(home, { recursive: true, encoding: 'utf8' }), (name) => fs.readFileSync(path.join(home, name)), sha256),
    checker: checkerFingerprint((name) => fs.readFileSync(path.join(DESKTOP, 'dev', 'motion-gate', name), 'utf8'), sha256),
  };
}

/** 讀一支演出並檢查。shape＝和其他變體比距離用的軌跡；檔案壞到不能重播時是 null */
export function inspect(file, { runtime, view }) {
  const bytes = fs.readFileSync(file), base = { file, sha256: sha256(bytes), intent: null, failures: [], shape: null };
  let performance;
  try { performance = JSON.parse(bytes.toString('utf8')); } catch (e) { return { ...base, problems: [`不是 JSON：${e.message}`] }; }
  const problems = performanceProblems(performance, VOCAB);
  if (problems.length) return { ...base, problems };
  const failures = checkPerformance(performance, runtime.params, view);
  return { ...base, intent: performance.intent, problems, failures, shape: failures.some(f => f.check === '檔案') ? null : shapeOf(performance, view) };
}

/** 預覽動畫：前後各留一段待機，看得到怎麼切進來、怎麼收回去 */
export function createPreviewer(runtime) {
  const draw = createPainter(runtime);
  return (file, out) => {
    const performance = readJSON(file), frames = [];
    let k = 0;
    runtime.play({ seconds: LEAD_S + performance.motion.Meta.Duration + TAIL_S, clip: stageClip(performance), events: eventsOf(performance, LEAD_S),
      seed: 9, hz: PREVIEW_HZ, onFrame: () => { if (k++ % PREVIEW_EVERY === 0) frames.push(draw()); } });
    fs.writeFileSync(out, encodeApng(frames, PREVIEW_HZ / PREVIEW_EVERY));
    return out;
  };
}

/** @param {string} dir data/motions/<角色> */
export function createLibrary(dir) {
  const at = (name) => path.join(dir, name), read = (name, empty) => (fs.existsSync(at(name)) ? readJSON(at(name)) : empty);
  const marks = () => read(BASELINE, { marks: {} }).marks, entries = () => read(MANIFEST, { entries: {} }).entries;
  const clipPath = (name) => path.join(dir, CLIPS, name);
  return {
    marks, entries,
    previewDir() { fs.mkdirSync(at(PREVIEW), { recursive: true }); return at(PREVIEW); },
    /** 記下使用者的標記，連同檢查結果（以檔案雜湊對應：改過內容就要重新看過）。檢查結果不在這裡顯示，免得影響判斷 */
    mark(mark, results) {
      const all = marks();
      for (const r of results) all[r.sha256] = { name: path.basename(r.file), mark, version: VERSION, problems: r.problems, failures: r.failures };
      writeJSON(at(BASELINE), { marks: all });
    },
    /** 核可過、檔案還在的演出（和新的比距離用），不含 except */
    approved: (except) => Object.keys(entries()).filter(name => !except.includes(name) && fs.existsSync(clipPath(name))).map(clipPath),
    /** 詞庫資料夾裡所有的演出檔 */
    clips: () => (fs.existsSync(at(CLIPS)) ? fs.readdirSync(at(CLIPS)).filter(name => name.endsWith('.json')).sort().map(clipPath) : []),
    /**
     * 整個詞庫的違規與修法，不改任何檔案。errors＝硬檢查沒過，要修；warnings＝還沒核可、和核可過的太像，留著也沒關係，但不能入庫
     * @param {any[]} results inspect 的結果 @returns {{ name: string, errors: string[], warnings: string[] }[]}
     */
    lint(results) {
      const manifest = entries(), withHint = (f) => `${describe(f)}\n    修法：${HINTS[f.check]}`;
      const isApproved = (r) => manifest[path.basename(r.file)]?.sha256 === r.sha256;
      const accepted = results.filter(r => r.shape && isApproved(r));
      return results.map(r => {
        const same = r.shape && !isApproved(r) ? accepted.filter(o => o.intent === r.intent).map(o => ({ name: path.basename(o.file), shape: o.shape })) : [];
        return { name: path.basename(r.file), errors: [...r.problems, ...r.failures.map(withHint)], warnings: checkDistinct(r.shape, same).map(withHint) };
      });
    },
    /**
     * 逐支核可：格式、硬檢查、使用者標過「好」、和同意圖的變體夠不一樣，全部成立才寫進清單。
     * @param {any[]} results inspect 的結果 @param {any[]} others 已核可的 inspect 結果 @returns {{ name: string, reasons: string[] }[]}
     */
    approve(results, others, { model, checker }) {
      const seen = marks(), accepted = [...others], manifest = entries();
      const report = results.map(r => {
        const name = path.basename(r.file), reasons = [...r.problems, ...r.failures.map(describe)];
        if (path.resolve(r.file) !== path.resolve(clipPath(name))) reasons.push(`檔案要放在 ${path.join(dir, CLIPS)}`);
        const mark = seen[r.sha256]?.mark;
        if (mark !== GOOD) reasons.push(mark ? `使用者標的是「${mark}」` : `使用者還沒看過這一版（要先標「${GOOD}」）`);
        if (r.shape) {
          const same = accepted.filter(o => o.intent === r.intent && o.shape).map(o => ({ name: path.basename(o.file), shape: o.shape }));
          reasons.push(...checkDistinct(r.shape, same).map(describe));
        }
        if (!reasons.length) { accepted.push(r); manifest[name] = { sha256: r.sha256, model, checker }; }
        return { name, reasons };
      });
      if (report.some(r => !r.reasons.length)) writeJSON(at(MANIFEST), { entries: manifest });
      return report;
    },
  };
}
