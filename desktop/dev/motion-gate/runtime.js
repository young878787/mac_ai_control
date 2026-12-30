// 離線重播：在 Node 裡載入真的 Cubism Core 與模型，照正式的每幀順序跑（animator、程序層、注意力導演、固定步長物理都直接用正式的檔案），
// 只有 PIXI 是空殼。沒有 GPU 畫面、裁切遮罩、30→60 fps 內插與掉幀（手冊 §8）。
// 模型裡的名稱只從解析後的 rig 與模型檔拿（ADR 0034）。
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { createAttention } from '../../domain/attention.js';
import { EXPRESSIONS, GESTURES, MOTIONS, PEEK_RATIO } from '../../domain/character.js';
import { createRandom } from '../../renderer/animation/ambient.js';
import { createAnimator } from '../../renderer/animation/animator.js';
import { createProcedural, motionBlinks } from '../../renderer/animation/procedural.js';
import { createFixedPhysics } from '../../renderer/engine/physics-clock.js';
import { checkRig } from '../../rig/check.js';
import { rigFor } from '../../rig/index.js';

export const DESKTOP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const REPO = path.dirname(DESKTOP);
const MODEL_SUFFIX = '.model3.json';
const WARM_S = 3;                               // 開始記錄之前先跑這麼久，讓程序層與頭髮穩定
const globals = /** @type {any} */ (globalThis);

export const readJSON = (file) => JSON.parse(fs.readFileSync(file, 'utf8'));
/** 模型檔名去掉副檔名＝詞庫資料夾的名稱 */
export const roleOf = (modelPath) => path.basename(modelPath, MODEL_SUFFIX);
/** 這個角色的詞庫資料夾（不進版控） */
export const libraryDir = (modelPath) => path.join(REPO, 'data', 'motions', roleOf(modelPath));

/** 找模型：指定的 → 環境變數 → repo 底下唯一一個有 rig profile 的；找不到或不只一個就拋錯 */
export function findModel(given = process.env.MAC_AI_UI_MODEL) {
  if (given) {
    if (!fs.existsSync(given)) throw new Error(`找不到模型：${given}`);
    return path.resolve(given);
  }
  const found = [];
  const walk = (dir, depth) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isFile() && entry.name.endsWith(MODEL_SUFFIX) && rigFor(`/${entry.name}`)) found.push(full);
      else if (entry.isDirectory() && depth > 0 && !entry.name.startsWith('.') && full !== DESKTOP) walk(full, depth - 1);
    }
  };
  walk(REPO, 3);
  if (found.length !== 1) throw new Error(found.length ? `有 ${found.length} 個模型，用 --model 指定：\n${found.join('\n')}` : '找不到模型，用 --model 指定 model3.json');
  return found[0];
}

/** 載入 Cubism Core 與 pixi-live2d-display（需要的 PIXI 類別給空殼），掛到 globalThis.PIXI 給正式的 animator 用 */
async function loadCubism() {
  if (globals.PIXI?.live2d) return;
  const core = path.join(DESKTOP, 'vendor', 'live2dcubismcore.min.js');
  if (!fs.existsSync(core)) throw new Error(`缺少 Cubism Core：${core}`);
  const nodeRequire = createRequire(path.join(DESKTOP, 'package.json'));
  const log = console.log;
  console.log = () => {};                        // Core 與套件載入時會印版本
  try {
    new Function('require', '__dirname', '__filename', 'module', `${fs.readFileSync(core, 'utf8')};globalThis.Live2DCubismCore=Live2DCubismCore;`)(nodeRequire, DESKTOP, DESKTOP, {});
    const deadline = Date.now() + 15000;
    for (;;) {
      try { if (globals.Live2DCubismCore.Version.csmGetVersion()) break; } catch { /* 還沒初始化完 */ }
      if (Date.now() > deadline) throw new Error('Cubism Core 載入逾時');
      await new Promise(r => setTimeout(r, 10));
    }
    class Emitter { on() {} once() {} emit() {} off() {} removeAllListeners() {} }
    class Empty { set() {} }
    globals.window ??= globalThis;
    const shell = { utils: { EventEmitter: Emitter, url: {} }, Matrix: Empty, Point: Empty, ObservablePoint: Empty, Container: class {},
      Transform: Empty, Texture: Empty, BaseTexture: Empty };
    const live2d = /** @type {any} */ ({});
    const source = fs.readFileSync(path.join(DESKTOP, 'node_modules', 'pixi-live2d-display', 'dist', 'cubism4.js'), 'utf8');
    new Function('exports', 'module', 'require', source)(live2d, { exports: live2d }, (name) => (name === '@pixi/utils' ? shell.utils : shell));
    live2d.CubismFramework.startUp?.({ logFunction() {}, loggingLevel: 5 });
    live2d.CubismFramework.initialize?.();
    globals.PIXI = { ...shell, live2d };
  } finally { console.log = log; }
}

/** 參數資料（curves.js 的 Params）：範圍、半幅，以及哪些參數不能寫、不算身體幅度 */
export function paramTable({ ids, defaults, mins, maxs, physicsOut, rig, lipSyncIds }) {
  const index = Object.fromEntries(ids.map((id, i) => [id, i]));
  const { eyeOpen, eyeROpen, breath, eyeX, eyeY } = rig.params;
  return {
    index, physicsOut: new Set(physicsOut), gestureOnly: new Set(rig.gestureOnly), locked: new Set(rig.locked),
    still: new Set([eyeOpen, eyeROpen, breath, ...lipSyncIds]), gaze: new Set([eyeX, eyeY]),
    range: (id) => /** @type {[number, number]} */ ([mins[index[id]], maxs[index[id]]]),
    neutral: (id) => defaults[index[id]],
    half: (id) => Math.max(maxs[index[id]] - defaults[index[id]], defaults[index[id]] - mins[index[id]]),
    clamp: (id, v) => Math.min(maxs[index[id]], Math.max(mins[index[id]], v)),
  };
}

/** @param {string} modelPath model3.json 的路徑 */
export async function createRuntime(modelPath) {
  await loadCubism();
  const L = globals.PIXI.live2d, dir = path.dirname(modelPath), file = path.basename(modelPath);
  const settings = readJSON(modelPath), refs = settings.FileReferences;
  const physicsJSON = readJSON(path.join(dir, refs.Physics));
  const poseJSON = refs.Pose ? readJSON(path.join(dir, refs.Pose)) : null;
  const moc = fs.readFileSync(path.join(dir, refs.Moc));
  const core = L.CubismMoc.create(moc.buffer.slice(moc.byteOffset, moc.byteOffset + moc.byteLength)).createModel(), raw = core.getModel();
  const canvas = raw.canvasinfo, ids = Array.from(raw.parameters.ids), values = raw.parameters.values;
  const defaults = Float32Array.from(raw.parameters.defaultValues), mins = raw.parameters.minimumValues, maxs = raw.parameters.maximumValues;
  const vocab = { motions: Object.values(MOTIONS), expressions: Object.values(EXPRESSIONS), gestures: Object.values(GESTURES).filter(g => g !== GESTURES.none) };
  const { rig } = checkRig({ file, model3: settings, paramIds: ids, canvas: { width: canvas.CanvasWidth, height: canvas.CanvasHeight } }, vocab, rigFor(`/${file}`));
  const group = (name) => settings.Groups?.find(g => g.Name === name)?.Ids || [];
  const eyeBlinkIds = group('EyeBlink'), lipSyncIds = group('LipSync');
  const params = paramTable({ ids, defaults, mins, maxs, rig, lipSyncIds, physicsOut: physicsJSON.PhysicsSettings.flatMap(s => s.Output.map(o => o.Destination.Id)) });
  const pxPerUnit = canvas.PixelsPerUnit * (2048 / canvas.CanvasWidth) * (rig.layout.height / rig.layout.region.h);   // Core 單位 → 出場大小的畫面 px
  /** 模型自己的動作（語意名稱 → motion3） */
  const clips = Object.fromEntries(Object.entries(rig.motions).map(([semantic, name]) => [semantic, readJSON(path.join(dir, refs.Motions[name][0].File))]));
  const expressions = Object.fromEntries((refs.Expressions || []).map(e => [e.Name, readJSON(path.join(dir, e.File))]));
  const P = Object.fromEntries(Object.entries(rig.params).map(([key, id]) => [key, ids.indexOf(id)]));

  const d = raw.drawables, count = d.count, offsets = [0];
  for (let i = 0; i < count; i++) offsets.push(offsets[i] + d.vertexPositions[i].length);
  /** 目前所有頂點（畫面 px）與各部位不透明度 */
  function grab() {
    const v = new Float32Array(offsets[count]);
    for (let i = 0; i < count; i++) { const s = d.vertexPositions[i]; for (let j = 0; j < s.length; j++) v[offsets[i] + j] = s[j] * pxPerUnit; }
    return { v, o: Float32Array.from(d.opacities) };
  }
  /** 只設幾個參數（其餘預設值）時的樣子；量完要自己再呼叫一次 posed({}) 還原 */
  function posed(changes) {
    values.set(defaults);
    for (const [id, value] of Object.entries(changes)) if (id in params.index) values[params.index[id]] = value;
    core.update();
    return grab();
  }

  /**
   * 重播一次。events：[{ at 秒, motion?, expression?, gesture?, mode? }]（語意名稱）；clip：語意動作 → 換成這個 motion3；
   * onFrame(t) 在每幀 core.update() 之後呼叫，只有 t ≥ from 才更新 Core 與呼叫（Core 的輸出只看當下參數，前面的幀不用算頂點）。
   */
  function play({ seconds, events = [], clip = {}, seed = 1, hz = 30, from = 0, onFrame }) {
    const motions = Object.fromEntries(Object.entries(rig.motions).map(([semantic, name]) => [name, clip[semantic] ?? clips[semantic]]));
    values.set(defaults);
    const physics = createFixedPhysics(L.CubismPhysics.create(physicsJSON), core, physicsJSON);
    const blinkMotions = new Set(Object.entries(rig.motions).filter(([, name]) => motionBlinks(motions[name], rig.params.eyeOpen)).map(([semantic]) => semantic));
    const procedural = createProcedural({ index: P, defaults, minimums: mins, maximums: maxs, seed, blinkMotions });
    const attention = createAttention({ random: createRandom((seed ^ 0x9e3779b9) >>> 0) });
    const animator = createAnimator({ rig, idle: MOTIONS.idle, noGesture: GESTURES.none, peekRatio: PEEK_RATIO, size: { w: 520, h: 640 },
      model: { scale: { set() {} }, x: 0, y: 0 }, internal: { width: canvas.CanvasWidth }, core, raw, defaults, ids, P, motions, expressions,
      eyeBlinkIds, lipSyncIds, physics, procedural, partPose: poseJSON ? L.CubismPose.create(poseJSON) : null });
    for (let i = 0; i < 120; i++) { values.set(defaults); physics.evaluate(core, 1 / 60); }   // 和 role/app.js 一樣先讓頭髮穩定
    animator.startMotion(MOTIONS.idle); animator.startExpression(EXPRESSIONS.neutral);
    animator.setPose('out', 0.001); animator.updatePose(performance.now() + 1);               // 直接站在出場位置
    const queue = [...events].sort((a, b) => a.at - b.at), dt = 1 / hz, frames = Math.round((WARM_S + seconds) * hz);
    let next = 0, mode = 'idle';
    for (let f = 0; f < frames; f++) {
      const t = f * dt - WARM_S;
      while (next < queue.length && queue[next].at <= t + 1e-9) {
        const e = queue[next++];
        if (e.motion) animator.startMotion(e.motion);
        if (e.expression) animator.startExpression(e.expression);
        if (e.gesture) animator.startGesture(e.gesture);
        if (e.mode) mode = e.mode;
      }
      animator.advance(dt);
      const decided = attention.update(animator.time * 1000, { pose: 'out', mode, motion: animator.activeSemantic(), inputOpen: false });
      animator.compute(dt, { pose: 'out' }, 0, decided);
      if (t >= from - 1e-9) { core.update(); onFrame?.(t); }
      animator.settleIdle();
    }
  }

  return { modelPath, dir, file, settings, rig, raw, core, params, values, clips, expressions, lipSyncIds, pxPerUnit, canvas,
    parts: { count, offsets, ids: Array.from(d.ids), triangles: d.indices }, grab, posed, play };
}
