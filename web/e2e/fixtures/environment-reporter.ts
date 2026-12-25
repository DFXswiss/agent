// The log of a run against a running system (07-testing.md section 6.1): JSON lines on stdout, also for a run that passed.
// Every line carries the ID of the run (`run`) and its `type`: `run` (once, the last line), `test`, `step`, `request`,
// `console` and `error`. Nothing is aggregated, and every address and text is redacted first (`test-environments.ts`).
// A test without the log of the request guard, or one that never ended, fails the run. What the tests print is dropped,
// since a secret in it may have any form. Nothing else is kept: the notes Playwright writes about a failed test
// (`error-context.md` with the raw error and the page) are removed as soon as the test ended.
import { randomUUID } from 'node:crypto';
import { rmSync } from 'node:fs';
import { join, sep } from 'node:path';
import type { FullResult, Reporter, Suite, TestCase, TestError, TestResult, TestStep } from '@playwright/test/reporter';
import { passOn, Refused, TimedOut } from './environment-client.ts';
import { forgetRequests } from './environment-pace.ts';
import {
  ENVIRONMENT_LOG,
  redactText,
  requestRecord,
  resolveEnvironmentRun,
  type LogRecord,
  type RequestFields,
} from './test-environments.ts';
import { topicsOf, type Topic } from './topics.ts';

const errorText = (error: TestError | undefined): string | null =>
  error ? redactText(error.message ?? error.value ?? 'error') : null;

const titleOf = (test: TestCase): string => redactText(test.titlePath().filter(Boolean).join(' > '));

type Version = { version: unknown; commit: unknown } | null;

export default class EnvironmentReporter implements Reporter {
  private readonly run = resolveEnvironmentRun(process.env);
  private readonly id = randomUUID();
  private readonly start = new Date();
  private readonly problems: string[] = [];
  private readonly counts: Record<string, number> = {};
  private readonly waiting = new Set<TestCase>();
  private topics = new Map<TestCase, Topic>();
  private versions: Promise<[Version, Version]> = Promise.resolve([null, null]);

  printsToStdio(): boolean {
    return true;
  }

  private emit(record: LogRecord): void {
    process.stdout.write(`${JSON.stringify({ run: this.id, ...record })}\n`);
  }

  onBegin(_config: unknown, suite: Suite): void {
    const tests = suite.allTests();
    for (const test of tests) this.waiting.add(test);
    this.topics = topicsOf(tests).topics;
    this.versions = Promise.all([
      this.readBuild('app version', '/build-manifest.json'),
      this.readBuild('API version', '/v1/health'),
    ]);
  }

  /**
   * Which build answers: `version` and `commit` of the web build and of the hub; a run without them fails. (Not named
   * `version`: Playwright calls a reporter's method of that name itself.)
   */
  private async readBuild(what: string, path: string): Promise<Version> {
    const url = `${this.run.origin}${path}`;
    const log = (fields: Omit<RequestFields, 'source' | 'method' | 'url'>) =>
      this.emit({ test: null, ...requestRecord({ source: 'reporter', method: 'GET', url, ...fields }) });
    try {
      const answer = await passOn(this.run, 'GET', url);
      log({ answer, outcome: 'finished' });
      const { version, commit } = JSON.parse(answer.body.toString('utf8')) as Record<string, unknown>;
      if (answer.status === 200 && typeof commit === 'string') return { version, commit };
      this.problems.push(`no ${what}: ${path} answered ${answer.status}`);
    } catch (error) {
      const reason = (error as Error).message;
      if (!(error instanceof SyntaxError))
        log({
          outcome: error instanceof Refused ? 'blocked' : error instanceof TimedOut ? 'timed_out' : 'failed',
          reason,
        });
      this.problems.push(`no ${what}: ${path}: ${redactText(reason)}`);
    }
    return null;
  }

  onStepEnd(test: TestCase, _result: TestResult, step: TestStep): void {
    this.emit({
      type: 'step',
      test: titleOf(test),
      name: redactText(step.title),
      category: step.category,
      start: step.startTime.toISOString(),
      duration_ms: step.duration,
      result: step.error ? 'failed' : 'passed',
      error: errorText(step.error),
    });
  }

  onTestEnd(test: TestCase, result: TestResult): void {
    this.waiting.delete(test);
    this.counts[result.status] = (this.counts[result.status] ?? 0) + 1;
    // only files of this run: Playwright also attaches a versioned file, such as an expected screenshot, by its path
    for (const { path } of result.attachments)
      if (path?.startsWith(join(this.run.outputDir, sep))) rmSync(path, { force: true });
    const title = titleOf(test);
    const log = result.attachments.find((attachment) => attachment.name === ENVIRONMENT_LOG)?.body;
    const { records, violations, waited } = (
      log === undefined ? { records: [], violations: [], waited: 0 } : JSON.parse(log.toString('utf8'))
    ) as { records: LogRecord[]; violations: string[]; waited: number };
    this.emit({
      type: 'test',
      test: title,
      file: test.location.file,
      topic: this.topics.get(test) ?? null,
      result: result.status,
      // the test began after the wait of the pace. Playwright leaves the wait out of `duration` itself, as the time of a
      // fixture with a timeout of its own
      start: new Date(result.startTime.getTime() + waited).toISOString(),
      waited_ms: waited,
      duration_ms: result.duration,
      error: errorText(result.error),
    });
    if (log === undefined && result.status !== 'skipped')
      this.problems.push(`"${title}" has no log of the request guard`);
    for (const record of records) this.emit({ test: title, ...record });
    this.problems.push(...violations);
  }

  onError(error: TestError): void {
    const message = errorText(error)!;
    this.problems.push(message);
    this.emit({ type: 'error', message });
  }

  async onEnd(result: FullResult): Promise<{ status: FullResult['status'] }> {
    const [app, api] = await this.versions;
    forgetRequests(this.run);
    if (this.waiting.size > 0) this.problems.push(`${this.waiting.size} tests never ended`);
    const status = result.status === 'passed' && this.problems.length > 0 ? 'failed' : result.status;
    const end = new Date();
    this.emit({
      type: 'run',
      environment: this.run.name,
      start: this.start.toISOString(),
      end: end.toISOString(),
      duration_ms: end.getTime() - this.start.getTime(),
      result: status,
      app_version: app,
      api_version: api,
      tests: this.counts,
      artifacts: null,
      problems: this.problems,
    });
    if (status !== 'passed')
      process.stderr.write(`Run on ${this.run.name} ${status}\n${this.problems.map((text) => `- ${text}\n`).join('')}`);
    return { status };
  }
}
