/**
 * Regenerates src/api/types.ts from the backend OpenAPI schema:
 *   1. `python -m app.openapi_dump --out <tmp>/openapi.json` inside ../backend (the backend's venv)
 *   2. openapi-typescript <tmp>/openapi.json -o src/api/types.ts
 * The intermediate spec lives in a temp dir and is removed afterwards.
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const backend = resolve(frontend, '../backend');
const python = resolve(backend, '.venv/bin/python');
const dumpModule = resolve(backend, 'app/openapi_dump.py');
const outPath = resolve(frontend, 'src/api/types.ts');
const cli = resolve(frontend, 'node_modules/.bin/openapi-typescript');

function fail(message) {
  console.error(`gen:types 失败：${message}`);
  process.exit(1);
}

if (!existsSync(python)) fail(`找不到后端虚拟环境 ${python}。请先在 backend/ 下安装依赖（scripts/setup.sh）。`);
if (!existsSync(dumpModule)) fail(`后端还没有 app/openapi_dump.py（${dumpModule}），无法导出 OpenAPI。`);

const workDir = mkdtempSync(join(tmpdir(), 'learning-os-openapi-'));
const specPath = join(workDir, 'openapi.json');
try {
  try {
    execFileSync(python, ['-m', 'app.openapi_dump', '--out', specPath], { cwd: backend, stdio: 'inherit' });
  } catch {
    fail('后端导出 OpenAPI 时出错，见上方输出。');
  }
  try {
    execFileSync(cli, [specPath, '-o', outPath], { cwd: frontend, stdio: 'inherit' });
  } catch {
    fail('openapi-typescript 生成类型时出错，见上方输出。');
  }
  console.log(`已生成 ${outPath}`);
} finally {
  rmSync(workDir, { recursive: true, force: true });
}
