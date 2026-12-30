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
