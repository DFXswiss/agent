// The device double of the suite (scripts/hub_test_director.py, decision WEB-04): platform devices with real keys and
// scripted session transitions, as the runner would report them. Specs that use it run in the `devices` project, one
// at a time: every new device takes the first place among the platform candidates.
import { expect } from '@playwright/test';
import { directorOrigin } from '../fixtures/env.ts';
import type { TestAgent } from './agent.ts';

async function call(method: string, path: string, body?: unknown): Promise<unknown> {
  const response = await fetch(`${directorOrigin()}${path}`, {
    method,
    headers: { 'content-type': 'application/json' },
    ...(body !== undefined && { body: JSON.stringify(body) }),
  });
  const data = (await response.json()) as unknown;
  if (!response.ok) throw new Error(`director ${method} ${path}: ${JSON.stringify(data)}`);
  return data;
}

/** A new certified platform device (online by default; `poolReady` 0 gives an 8 s estimate, more a 3 s one; `free` 0
 *  leaves it without free memory; `cpuUsePct`: it reports that CPU use and its measured, promised and queued
 *  memory as a current runner does, CAPACITY-STATE and E-71; `cores` false: without its cores; `queued`: VMs of 8 GiB
 *  waiting in its queue; `promisedFull`: all memory for VMs promised while the RAM is free). Every online device of the
 *  double reports a load measurement with each heartbeat - this CPU use, else 10 %, and the used share of its VM
 *  memory - because the hub places no session on a device without a fresh load score (ADR-819). Every device of the
 *  double runs a current runner: it reports the hub's minimum runner version (`MINIMUM` of
 *  src/agent_hub/device/runner_version.py), because the hub gives no work to a device below it or with none (KONZEPT
 *  E-89). It also has the device class sold (`SOLD` of src/agent_hub/vm_size.py): a device without a class takes no
 *  work (ADR-1085 D15). `features`: what it announces besides the double's own (`FEATURES`), for example the second
 *  program's login. */
export async function newDevice(
  options: {
    features?: readonly string[];
    online?: boolean;
    poolReady?: number;
    free?: number;
    cpuUsePct?: number;
    cores?: boolean;
    queued?: number;
    promisedFull?: boolean;
  } = {},
): Promise<string> {
  const answer = (await call('POST', '/devices', {
    online: options.online ?? true,
    pool_ready: options.poolReady ?? 0,
    free: options.free ?? 8,
    ...(options.cpuUsePct !== undefined && { cpu_use_pct: options.cpuUsePct }),
    ...(options.cores !== undefined && { cores: options.cores }),
    ...(options.queued !== undefined && { queued: options.queued }),
    ...(options.promisedFull !== undefined && { promised_full: options.promisedFull }),
    ...(options.features !== undefined && { features: options.features }),
  })) as { device_id: string };
  return answer.device_id;
}

export async function setOnline(device: string, online: boolean): Promise<void> {
  await call('POST', `/devices/${device}/online`, { online });
}

export interface MainSession {
  readonly session_id: string;
  readonly device_id: string | null;
  readonly state: string;
}

/** The task's main session (waits until the task exists and, with `placed`, until it has a device). */
export async function mainSession(task: string, placed = true): Promise<MainSession> {
  let found: MainSession | null = null;
  await expect
    .poll(
      async () => {
        found = (await call('GET', `/tasks/${task}/session`).catch(() => null)) as MainSession | null;
        return found !== null && (!placed || found.device_id !== null);
      },
      { timeout: 20_000 },
    )
    .toBe(true);
  return found!;
}

/** Reports `states` for the session, the first at once, then one every `intervalMs` (`reason` for a final `failed`). */
export async function walk(
  session: string,
  states: readonly string[],
  options: { reason?: string; intervalMs?: number } = {},
): Promise<void> {
  await call('POST', `/sessions/${session}/transitions`, {
    states,
    reason: options.reason ?? null,
    interval_ms: options.intervalMs ?? 0,
  });
}

/** The task ID of a task page URL (with or without a `tab`, e.g. `?tab=terminal` after the composer sent). */
export const TASK_PATH = /\/o\/[0-9a-f-]{36}\/t\/([0-9a-f-]{36})(?:\?tab=[a-z]+)?$/;

export interface HubAnswer {
  readonly status: number;
  readonly body: unknown;
}

/** The session's device registers the keys of `agent` (`TestAgent.session`) for the main orchestrator; `forged`: the
 *  hub shows the browser a device signature of another key (a hub that swapped the device key). */
export async function registerOrchestrator(
  session: string,
  drawn: { readonly agent: TestAgent; readonly pop: string; readonly fp: string },
  forged = false,
): Promise<HubAnswer> {
  return (await call('POST', `/sessions/${session}/orchestrator`, {
    pairing_id: drawn.agent.id,
    pub: drawn.agent.keys.public(),
    pop: drawn.pop,
    fp: drawn.fp,
    forged,
  })) as HubAnswer;
}

/** The session device's view of its orchestrator pairing (`GET /v1/device/sessions/{id}/orchestrator`). */
export async function orchestratorView(session: string): Promise<HubAnswer> {
  return (await call('GET', `/sessions/${session}/orchestrator`)) as HubAnswer;
}

/**
 * `count` further people of `org`, each the owner of one open task in workgroup `wg` (KOR-52, the situation view by
 * person with hundreds of people): the director writes the hub's rows directly (people that never sign in, tasks
 * without sealed events – their titles read "unverifiable"/loading, which the volume spec does not look at). Returns
 * the owners.
 */
export async function seedPeople(org: string, wg: string, count: number): Promise<string[]> {
  const answer = (await call('POST', `/orgs/${org}/people`, { wg, count })) as { owners: string[] };
  return answer.owners;
}
