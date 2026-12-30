// 動作詞庫的命令列（ADR 0051，用法見 docs/guides/character-motion.md）。在 desktop/ 執行：node dev/motion-gate/cli.js <指令>
import { fork } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { checkPerformance, describe, VERSION } from './checks.js';
import { createRunner, selftestJobs, summarize } from './defects.js';
import { createRuntime, findModel, libraryDir, readJSON } from './runtime.js';
import { createView } from './view.js';

const SELF = fileURLToPath(import.meta.url);
const USAGE = `用法：node dev/motion-gate/cli.js <指令> [--model <model3.json>]
  check <檔案…>     逐支跑硬檢查，列出原因、秒數、部位、量到的值與門檻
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
  const size = Math.min(jobs.length, Math.max(1, os.availableParallelism() - 2)), results = new Array(jobs.length);
  let next = 0, left = size;
  return /** @type {Promise<any[]>} */ (new Promise((resolve, reject) => {
    const children = Array.from({ length: size }, () => fork(SELF, ['worker', mode, '--model', modelPath, ...extra]));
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
  const handle = { selftest: () => createRunner({ runtime, view, samples: samplesOf(modelPath, seed) }) }[mode]();
  process.on('message', async (job) => {
    if (job === null) { process.disconnect(); return; }
    try { process.send({ result: await handle(job) }); } catch (e) { process.send({ error: e.stack }); }
  });
  process.send({ ready: true });
}

const commands = {
  async check(modelPath, files) {
    if (!files.length) throw new Error('要給檔案');
    const { runtime, view } = await open(modelPath);
    let failed = 0;
    for (const file of files) {
      const started = performance.now(), failures = checkPerformance(readJSON(file), runtime.params, view);
      if (failures.length) failed++;
      console.log(`${failures.length ? '不通過' : '通過'} ${path.basename(file)}（${((performance.now() - started) / 1000).toFixed(1)} 秒）${failures.map(f => `\n  ${describe(f)}`).join('')}`);
    }
    return failed ? 1 : 0;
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
