// One shard of the Playwright suite (`plan.ts`): `node e2e/shards/run.ts <shard>` in web/ runs `playwright test` with
// the shard's arguments, the list reporter and a JSON report, then copies what the job `merge` needs into `shard-out/`
// - the JSON report, the raw browser coverage and the volume files - also when tests failed, and exits with
// Playwright's exit code.
import { spawnSync } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { E2E_RAW } from '../fixtures/coverage-options.ts';
import { WEB_DIR } from '../fixtures/env.ts';
import { runDir } from '../volume/completeness.ts';
import { COVERAGE_OUT, REPORT_FILE, SHARD_OUT, SHARD_VARIABLE, shardOf, VOLUME_OUT } from './plan.ts';

/**
 * Runs the shard `name` in `webDir` with the Playwright binary `playwright` and fills `<webDir>/shard-out/`; returns
 * Playwright's exit code (1 when it did not start). An unknown shard throws.
 */
export function runShard(
  name: string,
  webDir: string = WEB_DIR,
  playwright: string = join(webDir, 'node_modules', '.bin', 'playwright'),
): number {
  const shard = shardOf(name);
  const out = join(webDir, SHARD_OUT);
  rmSync(out, { recursive: true, force: true });
  mkdirSync(out, { recursive: true });
  const args = ['test', ...shard.args, '--reporter=list,json'];
  console.log(`shard ${shard.name}: playwright ${args.join(' ')}`);
  const run = spawnSync(playwright, args, {
    cwd: webDir,
    stdio: 'inherit',
    env: { ...process.env, [SHARD_VARIABLE]: shard.name, PLAYWRIGHT_JSON_OUTPUT_FILE: join(out, REPORT_FILE) },
  });
  const raw = join(webDir, E2E_RAW);
  if (existsSync(raw)) cpSync(raw, join(out, COVERAGE_OUT), { recursive: true });
  if (existsSync(runDir(webDir))) cpSync(runDir(webDir), join(out, VOLUME_OUT), { recursive: true });
  return run.status ?? 1;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) process.exit(runShard(process.argv[2] ?? ''));
