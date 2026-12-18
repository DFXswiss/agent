// One shard of the Playwright suite (`plan.ts`): `node e2e/shards/run.ts <shard>` in web/ runs `playwright test` with
// the shard's arguments, the list reporter and a JSON report, then copies what the job `merge` needs into `shard-out/`
// - the JSON report, the raw browser coverage and the volume files - also when tests failed, and exits with
// Playwright's exit code.
import { spawnSync } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { E2E_RAW } from '../fixtures/coverage-options.ts';
import { WEB_DIR } from '../fixtures/env.ts';
import { runDir } from '../volume/completeness.ts';
import { COVERAGE_OUT, REPORT_FILE, SHARD_OUT, SHARD_VARIABLE, shardOf, VOLUME_OUT } from './plan.ts';

const shard = shardOf(process.argv[2] ?? '');
const out = join(WEB_DIR, SHARD_OUT);
rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
const args = ['test', ...shard.args, '--reporter=list,json'];
console.log(`shard ${shard.name}: playwright ${args.join(' ')}`);
const run = spawnSync(join(WEB_DIR, 'node_modules', '.bin', 'playwright'), args, {
  cwd: WEB_DIR,
  stdio: 'inherit',
  env: { ...process.env, [SHARD_VARIABLE]: shard.name, PLAYWRIGHT_JSON_OUTPUT_FILE: join(out, REPORT_FILE) },
});
const raw = join(WEB_DIR, E2E_RAW);
if (existsSync(raw)) cpSync(raw, join(out, COVERAGE_OUT), { recursive: true });
if (existsSync(runDir(WEB_DIR))) cpSync(runDir(WEB_DIR), join(out, VOLUME_OUT), { recursive: true });
process.exit(run.status ?? 1);
