// 動作詞庫（ADR 0051）：檢查器（dev/motion-gate/）寫、主程序（main/motion/library.js）讀的共同約定。
// 純資料與純函式：讀檔與雜湊由呼叫端傳進來，指紋的算法只寫在這裡，才不會兩邊算出不同的結果。

export const INTENTS = Object.freeze(['success']);                       // 目前只實驗「成功」
export const TONES = Object.freeze({ lively: 0.7, tsundere: 0.3 });       // 調性 → 被抽到的比例（活潑 7、傲嬌 3）
export const PERFORMANCE_MAX_S = 10;                                     // 一筆演出最長幾秒
export const MANIFEST = 'manifest.json';                                 // 核可清單：{ entries: { <演出檔名>: { sha256, model, checker } } }
export const CLIPS = 'clips';                                            // 演出檔的資料夾
/** 會影響檢查結果的檢查器檔案（在 dev/motion-gate/ 底下）；改任何一個，核可過的都要重新核可 */
export const CHECKER_FILES = Object.freeze(['checks.js', 'clip.js', 'curves.js', 'runtime.js', 'view.js']);
/** 會影響檢查結果的模型檔（貼圖不影響動作） */
const isModelFile = (name) => /\.(moc3|physics3\.json|model3\.json|exp3\.json)$/.test(name);

const combine = (names, digest, hash) => hash(names.map(name => `${name.replaceAll('\\', '/')}:${digest(name)}`).sort().join('\n'));
/** 檢查器的指紋。read(檔名) → 文字；換行不同（git 的 autocrlf）不算改過 */
export const checkerFingerprint = (read, hash) => combine([...CHECKER_FILES], (name) => hash(read(name).replace(/\r\n/g, '\n')), hash);
/** 模型的指紋。names＝模型資料夾底下所有檔案的相對路徑，read(路徑) → 內容 */
export const modelFingerprint = (names, read, hash) => combine(names.filter(isModelFile), (name) => hash(read(name)), hash);

const isText = (v) => typeof v === 'string' && v.length > 0;

/**
 * 演出檔的格式檢查（不含動作本身，那是硬檢查的事），回傳問題的陣列。
 * 演出＝{ intent, tone, weight, motion（motion3.json 內容）, expression, gesture: { name, at, off } | null }，表情與手勢是語意名稱
 * @param {any} p
 * @param {{ expressions: readonly string[], gestures: readonly string[] }} vocab
 */
export function performanceProblems(p, { expressions, gestures }) {
  if (!p || typeof p !== 'object') return ['不是演出檔'];
  const bad = [], seconds = p.motion?.Meta?.Duration;
  if (!INTENTS.includes(p.intent)) bad.push(`intent 要是 ${INTENTS.join('、')}，現在是 ${p.intent}`);
  if (!isText(p.tone) || !Object.hasOwn(TONES, p.tone)) bad.push(`tone 要是 ${Object.keys(TONES).join('、')}，現在是 ${p.tone}`);
  if (!(Number.isFinite(p.weight) && p.weight > 0)) bad.push(`weight 要是大於 0 的數字，現在是 ${p.weight}`);
  if (!expressions.includes(p.expression)) bad.push(`沒有這個表情：${p.expression}`);
  if (!Number.isFinite(seconds) || !Array.isArray(p.motion?.Curves)) bad.push('motion 要是 motion3.json 的內容');
  else if (p.motion.Meta.Loop) bad.push('motion 不能循環（Meta.Loop 要是 false）');
  else if (seconds > PERFORMANCE_MAX_S) bad.push(`動作 ${seconds} 秒，一筆演出最長 ${PERFORMANCE_MAX_S} 秒`);
  const g = p.gesture;
  if (g !== null && !(g && gestures.includes(g.name) && Number.isFinite(g.at) && Number.isFinite(g.off) && g.at >= 0 && g.off > g.at)) {
    bad.push('gesture 要是 null 或 { name, at, off }（秒，off 要晚於 at）');
  } else if (g && g.off > PERFORMANCE_MAX_S) bad.push(`手勢到第 ${g.off} 秒，一筆演出最長 ${PERFORMANCE_MAX_S} 秒`);
  return bad;
}
