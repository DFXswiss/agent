// The task handling of the web client against the contract's fixtures (ADR-1012; contracts/fixtures/api): every
// valid answer of the organization's setting and of a task's change is read, every invalid one of the setting refused,
// the requests the client sends are the contract's valid requests, and the hub's configuration names the switch.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import {
  type Handling,
  isHandling,
  parseOrgHandling,
  saveOrgHandling,
  setTaskHandling,
  taskHandling,
  taskHandlingOn,
} from '../../../src/core/tasks/handling';
import { WEB_DIR } from '../../helpers';
import { taskWorld } from './world';

const FIXTURES = join(WEB_DIR, '../contracts/fixtures/api');
const read = (path: string): unknown => JSON.parse(readFileSync(join(FIXTURES, path), 'utf8'));
const all = (dir: string): [string, unknown][] =>
  readdirSync(join(FIXTURES, dir))
    .filter((name) => name.endsWith('.json'))
    .sort()
    .map((name) => [name, read(join(dir, name))]);

describe("the organization's setting of the contract", () => {
  it.each([...all('org-task-handling.response/valid'), ...all('org-task-handling-put.response/valid')])(
    'reads the valid answer %s',
    (_name, body) => {
      const parsed = parseOrgHandling(body);
      const wire = body as {
        settings: { default_handling: string; default_modes?: string[] };
        stored: boolean;
        set_at: string | null;
      };
      expect(parsed.settings.defaultHandling).toBe(wire.settings.default_handling);
      expect(parsed.settings.defaultModes).toEqual(wire.settings.default_modes);
      expect(parsed.stored).toBe(wire.stored);
      expect(parsed.setAt).toBe(wire.set_at === null ? null : Date.parse(wire.set_at));
    },
  );

  it.each([...all('org-task-handling.response/invalid'), ...all('org-task-handling-put.response/invalid')])(
    'refuses the invalid answer %s',
    (_name, body) => {
      expect(() => parseOrgHandling(body)).toThrow(HubError);
    },
  );

  it.each(all('org-task-handling-put.request/valid'))('sends the valid request %s', async (_name, request) => {
    const t = await taskWorld();
    const path = `PUT /v1/orgs/${t.org}/task-handling`;
    t.client.on(path, () => read('org-task-handling-put.response/valid/stored.json'));
    const { default_modes: modes, ...wire } = request as Record<string, string> & { default_modes?: string[] };
    await saveOrgHandling(t.context, t.org, {
      orchestratorModel: wire.orchestrator_model!,
      executorModel: wire.executor_model!,
      sessionModel: wire.session_model!,
      defaultHandling: wire.default_handling as Handling,
      ...(modes !== undefined && { defaultModes: modes }),
    });
    expect(t.client.of(path)[0]!.body).toEqual(request);
  });
});

describe("a task's change of the contract", () => {
  it.each(all('task-handling-put.request/valid'))('sends the valid request %s', async (_name, request) => {
    const t = await taskWorld();
    const answer = read('task-handling-put.response/valid/basic.json') as { task: TaskRow };
    const task = answer.task.task_id;
    t.client.on(`PUT /v1/tasks/${task}/handling`, () => answer);
    const handling = (request as { handling: string }).handling;
    expect(isHandling(handling)).toBe(true);
    const row = await setTaskHandling(t.context, task, handling as Handling);
    expect(t.client.of(`PUT /v1/tasks/${task}/handling`)[0]!.body).toEqual(request);
    expect(taskHandling(row)).toBe(answer.task.handling);
    expect(t.store.getState().tasks.tasks[task]).toEqual(answer.task);
  });

  it('refuses an answer without the task, and names no handling of an unknown value', async () => {
    const t = await taskWorld();
    const task = (read('task-handling-put.response/valid/basic.json') as { task: TaskRow }).task.task_id;
    t.client.on(`PUT /v1/tasks/${task}/handling`, () => read('task-handling-put.response/invalid/missing-task.json'));
    await expect(setTaskHandling(t.context, task, 'todo')).rejects.toThrow(HubError);
    const unknown = read('task-handling-put.response/invalid/handling-unknown.json') as { task: TaskRow };
    expect(taskHandling(unknown.task)).toBeNull();
  });
});

describe('the switch of the contract', () => {
  it('is on only with the configuration that names it', () => {
    const store = createStore();
    setConfig(store, read('config.response/valid/features-task-handling.json') as PlatformConfig);
    expect(taskHandlingOn(store.getState())).toBe(true);
    for (const name of ['basic.json', 'features-off.json']) {
      setConfig(store, read(`config.response/valid/${name}`) as PlatformConfig);
      expect(taskHandlingOn(store.getState())).toBe(false);
    }
  });
});
