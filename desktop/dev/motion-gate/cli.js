// 動作詞庫的命令列（ADR 0051，用法見 docs/guides/character-motion.md）。在 desktop/ 執行：node dev/motion-gate/cli.js <指令>
import { fork } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { describe, VERSION } from './checks.js';
import { createRunner, selftestJobs, summarize } from './defects.js';
import { BAD, createLibrary, createPreviewer, fingerprints, GOOD, inspect } from './library.js';
import { createRuntime, findModel, libraryDir, readJSON } from './runtime.js';
import { createView } from './view.js';

const SELF = fileURLToPath(import.meta.url);
const USAGE = `用法：node dev/motion-gate/cli.js <指令> [--model <model3.json>]
  check <檔案…>     逐支跑硬檢查，列出原因、秒數、部位、量到的值與門檻
  lint              掃整個詞庫，列出每支動作的違規與修法；和核可過的太像只提醒。有違規結束碼 1（npm run lint:motion）
  preview <檔案…>   產生預覽動畫（APNG）與 index.html，用瀏覽器開；不顯示檢查結果
  mark 好|不要 <檔案…>  記下使用者看過預覽後的標記（連同檢查結果，但不顯示）
  baseline          標記和檢查結果的對照；標「好」卻被擋的列出原因
  approve <檔案…>   檢查通過、使用者標「好」、和同意圖的變體夠不一樣，才寫進核可清單
  selftest [--seed <整數>]
                    注入已知的缺陷，確認檢查器抓得到（平行跑，約 1 分鐘）；--seed 換一批沒看過的亂數`;

async function open(modelPath) {
  const runtime = await createRuntime(modelPath);
  return { runtime, view: createView(runtime) };
}
/** 自我檢查的底稿；shift 把每組的亂數種子往後移，換一批沒看過的缺陷 */
const samplesOf = (modelPath, shift = 0) => {
  const file = path.join(libraryDir(modelPath), 'samples.json');
  if (!fs.existsSync(file)) throw new Error(`沒有自我檢查的底稿：${file}`);
  const samples = readJSON(file);
  for (const group of Object.values(samples.groups)) group.seed += shift * 1e6;
  return samples;
};

/** 用幾個子程序分著跑 jobs；子程序優先權低於一般程式，留兩個核心給使用者 */
function runPool(modelPath, mode, jobs, extra = []) {
  if (!jobs.length) return Promise.resolve([]);
  const size = Math.min(jobs.length, Math.max(1, os.availableParallelism() - 2)), results = new Array(jobs.length);
  let next = 0, left = size;
  return /** @type {Promise<any[]>} */ (new Promise((resolve, reject) => {
    const children = Array.from({ length: size }, () => fork(SELF, ['worker', mode, '--model', modelPath, ...extra], { serialization: 'advanced' }));
    const fail = (error) => { for (const child of children) child.kill(); reject(error); };
    for (const child of children) {
      let current = -1, finished = false;
      try { os.setPriority(child.pid, os.constants.priority.PRIORITY_BELOW_NORMAL); } catch { /* 改不了就用一般優先權 */ }
      child.on('message', (/** @type {any} */ message) => {
        if (message.error) { fail(new Error(message.error)); return; }
        if (current >= 0) results[current] = message.result;
        current = next++;
        if (current < jobs.length) child.send(jobs[current]); else { finished = true; child.send(null); }
      });
      child.on('error', fail);
      child.on('exit', (code) => {
        if (!finished) fail(new Error(`子程序提早結束（${code}）：${JSON.stringify(jobs[current] ?? '載入中')}`));
        else if (--left === 0) resolve(results);
      });
    }
  }));
}

/** 子程序：載入一次模型，之後一件一件跑。mode → 工作函式 */
async function worker(modelPath, mode, { seed }) {
  const { runtime, view } = await open(modelPath);
  const handle = {
    selftest: () => createRunner({ runtime, view, samples: samplesOf(modelPath, seed) }),
    inspect: () => (file) => inspect(file, { runtime, view }),
    preview: () => { const preview = createPreviewer(runtime); return ({ file, out }) => preview(file, out); },
  }[mode]();
  process.on('message', async (job) => {
    if (job === null) { process.disconnect(); return; }
    try { process.send({ result: await handle(job) }); } catch (e) { process.send({ error: e.stack }); }
  });
  process.send({ ready: true });
}

const need = (files) => {
  if (!files.length) throw new Error('要給檔案');
  for (const file of files) if (!fs.existsSync(file)) throw new Error(`找不到檔案：${file}`);
  return files.map(file => path.resolve(file));
};
const failed = (r) => [...r.problems, ...r.failures.map(describe)];
const list = (reasons) => reasons.map(r => `\n  ${r}`).join('');

const commands = {
  async check(modelPath, files) {
    const results = await runPool(modelPath, 'inspect', need(files));
    for (const r of results) console.log(`${failed(r).length ? '不通過' : '通過'} ${path.basename(r.file)}${list(failed(r))}`);
    return results.some(r => failed(r).length) ? 1 : 0;
  },
  async lint(modelPath) {
    const library = createLibrary(libraryDir(modelPath)), report = library.lint(await runPool(modelPath, 'inspect', library.clips()));
    for (const { name, errors, warnings } of report) {
      if (errors.length + warnings.length) console.log(`${name}${list([...errors.map(e => `✗ ${e}`), ...warnings.map(w => `⚠ ${w}`)])}`);
    }
    const count = (key) => report.reduce((n, r) => n + r[key].length, 0), errors = count('errors');
    console.log(`${report.length} 支：違規 ${errors} 項（${report.filter(r => r.errors.length).length} 支），提醒 ${count('warnings')} 項（檢查器 v${VERSION}）`);
    return errors ? 1 : 0;
  },
  async preview(modelPath, files) {
    const dir = createLibrary(libraryDir(modelPath)).previewDir();
    const names = need(files).map(file => ({ file, out: path.join(dir, `${path.basename(file, '.json')}.png`) }));
    await runPool(modelPath, 'preview', names);
    const page = path.join(dir, 'index.html'), figures = names.map(({ out }) => path.basename(out)).map(name =>
      `<figure><img src="${encodeURIComponent(name)}" alt=""><figcaption>${path.basename(name, '.png').replace(/[<&]/g, '')}</figcaption></figure>`);
    fs.writeFileSync(page, `<!doctype html><meta charset="utf-8"><title>動作預覽</title>\n<style>body{display:flex;flex-wrap:wrap;gap:16px;font:20px sans-serif}figure{margin:0;text-align:center}</style>\n${figures.join('\n')}\n`);
    console.log(`${names.length} 支，用瀏覽器開：${page}`);
    return 0;
  },
  async mark(modelPath, [mark, ...files]) {
    if (mark !== GOOD && mark !== BAD) throw new Error(`標記要是「${GOOD}」或「${BAD}」`);
    const results = await runPool(modelPath, 'inspect', need(files));
    createLibrary(libraryDir(modelPath)).mark(mark, results);
    console.log(`已記下 ${results.length} 支「${mark}」`);
    return 0;
  },
  async baseline(modelPath) {
    const marks = Object.values(createLibrary(libraryDir(modelPath)).marks()), blocked = marks.filter(m => m.mark === GOOD && failed(m).length);
    for (const m of marks) console.log(`${m.mark}｜${failed(m).length ? '不通過' : '通過'}（檢查器 v${m.version}）｜${m.name}`);
    console.log(`共 ${marks.length} 支有標記：「${GOOD}」${marks.filter(m => m.mark === GOOD).length}，其中被擋 ${blocked.length}；「${BAD}」卻通過 ${marks.filter(m => m.mark === BAD && !failed(m).length).length}`);
    for (const m of blocked) console.log(`標「${GOOD}」卻被擋：${m.name}${list(failed(m))}`);
    return 0;
  },
  async approve(modelPath, files) {
    const library = createLibrary(libraryDir(modelPath)), paths = need(files), others = library.approved(paths.map(file => path.basename(file)));
    const results = await runPool(modelPath, 'inspect', [...paths, ...others]);
    const report = library.approve(results.slice(0, paths.length), results.slice(paths.length), fingerprints(modelPath));
    for (const { name, reasons } of report) console.log(`${reasons.length ? '沒有核可' : '已核可'} ${name}${list(reasons)}`);
    return report.some(r => r.reasons.length) ? 1 : 0;
  },
  async selftest(modelPath, _files, { seed }) {
    const started = Date.now(), samples = samplesOf(modelPath, seed);
    const rows = (await runPool(modelPath, 'selftest', selftestJobs(samples), ['--seed', String(seed)])).flat(), { lines, problems, ok } = summarize(rows, samples);
    console.log(lines.join('\n'));
    for (const problem of problems) console.log(`✗ ${problem}`);
    console.log(`${ok ? '通過' : '不通過'}（檢查器 v${VERSION}，${Math.round((Date.now() - started) / 1000)} 秒）`);
    return ok ? 0 : 1;
  },
};

export async function main(argv) {
  const { values, positionals: [command, ...rest] } = parseArgs({ args: argv, allowPositionals: true, options: { model: { type: 'string' }, seed: { type: 'string', default: '0' } } });
  const options = { seed: Number(values.seed) };
  if (!Number.isInteger(options.seed)) throw new Error('--seed 要是整數');
  if (command !== 'worker' && !Object.hasOwn(commands, command ?? '')) { console.error(USAGE); return 2; }
  const modelPath = findModel(values.model);
  if (command === 'worker') { await worker(modelPath, rest[0], options); return null; }
  return commands[command](modelPath, rest, options);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main(process.argv.slice(2)).then((code) => { if (code !== null) process.exitCode = code; }, (e) => { console.error(`失敗：${e.message}`); process.exitCode = 1; });
}
