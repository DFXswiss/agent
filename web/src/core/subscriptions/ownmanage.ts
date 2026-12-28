// Every own subscription of the user of both providers as "Manage subscriptions" lists them (06-web.md section 8.2): one
// list with one shape, each item naming its provider (`programOf`).
//
// - The `claude_subscription` records: `loadSubscriptions` of `credentials/subscriptions.ts`.
// - The own `openai_subscription` login, while the hub has `multi_agent` on: its record (`GET
//   /v1/me/credentials/openai_subscription`), verified and opened here like every own record. It is the subscription of
//   the user's own sessions (`primary`), as the primary record of the other provider is. No token leaves this module.
//   It is named by the address its record holds, else by the one the hub holds sealed for its owner; without any it is
//   in no list (`ownStored`, ADR-1892 section 6e).
// - Whether that login may be listed, and whether a person has to renew it, is the hub's word, never a guess of the
//   browser (owner rule 2026-12-10): both are in the summary of the subscriptions (source `program`). The summary names
//   the login once its first measurement has an outcome (ADR-1892 section 6d), whatever its record holds; one it does
//   not name is in no list, and there is no row before the summary was read. When the summary cannot be read, the row
//   stays, without a verdict on a login that holds a token (`unchecked`), so a refused one never shows as logged in.
// - Neither provider waits for the other: every row is handed on as soon as it is read (`Reading.onPart`), a row shown
//   before stays while it is read again, and a failure stays where it is. A listed record or a summary that cannot be
//   read is its row's (`unchecked`); where nobody can say which subscriptions of a provider there are - its list, its
//   one record or the keys cannot be read -, the rows of the other one stay and the list says that it is not whole
//   (`failed`).
import { meOrgs } from '../account/session';
import {
  byRoom,
  loadSubscriptions,
  type Program,
  type Subscription,
  type SubscriptionReading,
} from '../credentials/subscriptions';
import { fetchRecord, openRecord, ownKeys } from '../credentials/records';
import type { Identity } from '../crypto/keys';
import { formatTime } from '../encoding/time';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import { multiAgentOn } from '../tasks/combination';
import { ownStored, PROGRAM_KIND, programEmail } from './addresses';
import { programOf } from './orgmanage';
import { type Account, loadSummary } from './summary';

/** One read of a list that is handed on in parts. */
export interface Reading<T> {
  /** What the page shows from an earlier read, null at the first one. */
  readonly shown: T | null;
  readonly onPart: (part: T) => void;
  /** False once nobody waits for this read any more. */
  readonly live: () => boolean;
}

export interface OwnManaged {
  /** The own subscriptions, most room first. */
  readonly items: readonly Subscription[];
  /** Whether `items` are all of them: false while the first read runs and after a failure. */
  readonly whole: boolean;
  /** Why the subscriptions of a provider could not be read, null without a failure. */
  readonly failed: string | null;
}

/** Why a listed subscription of `found` could not be read, null when every one was. A record whose author no log names
 *  yet was read: reading it again does not bring the log. */
export const unreadCode = (found: OwnManaged): string | null =>
  found.items.find((item) => item.status === 'unchecked' && item.code !== null && item.code !== 'author_not_writer')
    ?.code ?? null;

/** What the summary names of the own login `id`, null when it names none. */
async function accountOf(context: RequestsContext, id: string, live: () => boolean): Promise<Account | null> {
  const summary = await loadSummary(context, [], null, context.now(), 'general', undefined, live, false);
  return summary.general!.accounts.find((item) => item.source === 'program' && item.key === id) ?? null;
}

/** The reading of a subscription as the list orders by it (`byRoom`), from its windows in the summary. */
function readingOf(account: Account): SubscriptionReading | null {
  if (account.measuredAt === null) return null;
  const windows = [...account.factors, ...account.uncounted];
  const used = (name: string) => windows.find((item) => item.window === name)?.usedPercent ?? null;
  const resets = (name: string) => {
    const at = windows.find((item) => item.window === name)?.resetsAt ?? null;
    return at === null ? null : formatTime(at);
  };
  return {
    measuredAt: formatTime(account.measuredAt),
    deviceId: null,
    unreadable: account.unreadable,
    weekPercent: used('seven_day'),
    weekResetsAt: resets('seven_day'),
    windowPercent: used('five_hour'),
    windowResetsAt: resets('five_hour'),
  };
}

const textOr = (value: unknown): string | null => (typeof value === 'string' ? value : null);

type Rows = readonly Subscription[];

/** The own `openai_subscription` login as its record alone names it, null without one and for one without an address. One
 *  that holds a token has no verdict yet: `unchecked` without a code. */
async function recordRow(context: RequestsContext, userId: string, identity: Identity): Promise<Subscription | null> {
  const record = await fetchRecord(context, PROGRAM_KIND);
  if (record === null) return null;
  const keys = await ownKeys(context, userId, identity);
  const header = isRecord(record) && isRecord(record.header) ? record.header : {};
  const base = {
    id: textOr(header.id) ?? PROGRAM_KIND,
    program: 'openai' as const,
    primary: true,
    use: null,
    mailbox: null,
    reading: null,
    failure: null,
  };
  let opened: Awaited<ReturnType<typeof openRecord>>;
  try {
    opened = await openRecord(context, PROGRAM_KIND, record, keys);
  } catch (error) {
    const code = requestErrorCode(error);
    const { me, orgs } = context.store.getState();
    const known = meOrgs(me.profile).map((item) => item.org_id);
    // an author the logs do not name is no verdict while a log is missing (ADR-082 section 9.14)
    const open = code === 'author_not_writer' && logsIncomplete(orgs, known);
    return { ...base, name: null, note: null, email: null, status: open ? 'unchecked' : 'unverifiable', code };
  }
  const body = opened.body as Record<string, unknown>;
  let email = programEmail(body);
  if (email === null) {
    const target = { id: base.id, version: opened.header.version as number, owner: userId };
    const stored = await ownStored(context, target, keys);
    if (stored.missing) return null;
    email = stored.email;
  }
  const status = body.token === undefined ? 'not_logged_in' : 'unchecked';
  return { ...base, name: textOr(body.name), note: textOr(body.note), email, status, code: null };
}

/** The own `openai_subscription` login with what the summary names of it (module comment), no row for one it does not
 *  name. A record without an ID cannot be looked up there: its row says why it is not verifiable. */
async function loadOwnProgram(
  context: RequestsContext,
  userId: string,
  identity: Identity,
  live: () => boolean,
): Promise<Rows> {
  const row = await recordRow(context, userId, identity);
  if (row === null) return [];
  if (row.id === PROGRAM_KIND) return [row];
  // only a login that holds a token takes its verdict from the summary
  const open = row.status === 'unchecked' && row.code === null;
  let account: Account | null;
  try {
    account = await accountOf(context, row.id, live);
  } catch (error) {
    return [open ? { ...row, code: requestErrorCode(error) } : row];
  }
  if (account === null) return [];
  const measured = { ...row, reading: readingOf(account), failure: account.failure };
  if (!open) return [measured];
  const blocked = (account.program?.need?.blocker ?? null) !== null;
  return [{ ...measured, status: blocked ? 'login_needed' : 'logged_in' }];
}

const ONCE: Reading<OwnManaged> = { shown: null, onPart: () => undefined, live: () => true };

/** Every own subscription of both providers (module comment), most room first; `unauthorized` without an identity. */
export async function loadOwnManaged(
  context: RequestsContext,
  { shown, onPart, live }: Reading<OwnManaged> = ONCE,
): Promise<OwnManaged> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const shownOf = (program: Program): Rows => (shown?.items ?? []).filter((item) => programOf(item) === program);
  const rows: Record<Program, Rows> = { claude: shownOf('claude'), openai: shownOf('openai') };
  let failed: string | null = null;
  const found = (whole: boolean): OwnManaged => ({
    items: [...rows.claude, ...rows.openai].sort(byRoom),
    whole: whole && failed === null,
    failed,
  });
  const part = () => onPart(found(shown?.whole === true));
  const read = async (program: Program, load: (onRows: (next: Rows) => void) => Promise<Rows>) => {
    const set = (next: Rows) => {
      rows[program] = next;
      part();
    };
    try {
      set(await load(set));
    } catch (error) {
      failed ??= requestErrorCode(error);
      part();
    }
  };
  const both = multiAgentOn(context.store.getState());
  // the failure of the read before is over
  if (shown !== null) part();
  await Promise.all([
    read('claude', (onRows) => loadSubscriptions(context, onRows, rows.claude)),
    read('openai', () => (both ? loadOwnProgram(context, userId, identity, live) : Promise.resolve([]))),
  ]);
  return found(true);
}
