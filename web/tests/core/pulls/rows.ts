// Hub rows of pull-request links with bodies sealed like the device or a person seals them (KOR-48), for the core
// and UI tests of the pull-request views.
import { prLinkBodyKey, prLinkKey, prLinkTag, sealPrLink } from '../../../src/core/crypto/context';
import type { Secret } from '../../../src/core/crypto/secret';
import { epochKey, WG } from '../../../src/core/log/state';
import type { TaskWorld } from '../tasks/world';

export const SESSION = '0190f000-0000-7000-8000-0000000000a1';
export const LINKED_AT = '2026-11-24T12:00:00.000Z';

export interface RowOptions {
  readonly task: string;
  readonly ref: { readonly repo: string; readonly number: number };
  /** The person who linked it; absent: the device's session. */
  readonly linkedBy?: string;
  readonly wg?: string;
  /** The device's session found the pull request open already (CI-02). */
  readonly adopted?: boolean;
  /** What the hub knows became of it (PR-LINKS), at `ENDED_AT`; absent: nothing. */
  readonly outcome?: 'merged' | 'closed';
}

/** GitHub's time of an outcome of `sealedRow`. */
export const ENDED_AT = '2026-12-05T08:30:00.000Z';

interface Answer {
  readonly link?: unknown;
  readonly involved?: unknown;
}
const isRow = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null;

/** The hub's page of who took part (`GET /v1/me/pr-involvement?limit=…`) for the answers of `tags` under their epochs:
 *  its tasks in the hub's order (the one that took part last first), their total and the time of the first review;
 *  `extra` replaces what a test says otherwise, such as the next page. */
export function tookPart(
  t: TaskWorld,
  tags: readonly { readonly tag: string; readonly epoch?: number; readonly answer: Answer }[],
  extra: Record<string, unknown> = {},
) {
  const last = new Map<unknown, string>();
  const reviews: string[] = [];
  for (const { answer } of tags) {
    const rows = [
      ...(Array.isArray(answer.involved) ? (answer.involved as unknown[]) : []).filter(isRow),
      ...(isRow(answer.link) ? [{ task_id: answer.link.task_id, at: answer.link.created_at, role: 'created' }] : []),
    ];
    for (const row of rows) {
      const at = String(row.at);
      if (at > (last.get(row.task_id) ?? '')) last.set(row.task_id, at);
      if (row.role === 'reviewed') reviews.push(at);
    }
  }
  const tasks = [...last].sort(([, a], [, b]) => b.localeCompare(a)).map(([task_id]) => ({ task_id, org_id: t.org }));
  return {
    places: tags.map(({ tag, epoch = 1, answer }) => ({ wg_id: t.wg, org_id: t.org, epoch, tag, answer })),
    tasks,
    unread: [],
    total: tasks.length,
    next_before: null,
    first_review_at: reviews.sort()[0] ?? null,
    ...extra,
  };
}

/** The workgroup key of epoch 1 the world's user holds. */
export const wgKey = (t: TaskWorld, wg = t.wg): Secret => t.world.held.get(t.me.id)!.get(epochKey(WG, wg, 1))!;

/** A `pr_link_row` of epoch 1 with its sealed body. */
export async function sealedRow(t: TaskWorld, options: RowOptions) {
  const wg = options.wg ?? t.wg;
  const key = wgKey(t, wg);
  const { repo, number } = options.ref;
  const tag = await prLinkTag(await prLinkKey(key), repo, number);
  const linkedBy = options.linkedBy ?? null;
  const origin = linkedBy !== null ? `user:${linkedBy}` : `device:${SESSION}`;
  const sealed = await sealPrLink(await prLinkBodyKey(key), {
    wgId: wg,
    epoch: 1,
    tag,
    taskId: options.task,
    origin,
    repo,
    number,
    adopted: options.adopted === true,
  });
  return {
    epoch: 1,
    tag,
    sealed,
    task_id: options.task,
    session_id: linkedBy === null ? SESSION : null,
    linked_by: linkedBy,
    created_at: LINKED_AT,
    outcome: options.outcome ?? null,
    outcome_at: options.outcome === undefined ? null : ENDED_AT,
  };
}
