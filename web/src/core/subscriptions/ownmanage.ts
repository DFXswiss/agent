// Every own subscription of the user of both providers as "Manage subscriptions" lists them (06-web.md section 8.2): one
// list with one shape, each item naming its provider (`programOf`).
//
// - The `claude_subscription` records: `loadSubscriptions` of `credentials/subscriptions.ts`.
// - The own `openai_subscription` login, while the hub has `multi_agent` on: its record (`GET
//   /v1/me/credentials/openai_subscription`), verified and opened here like every own record. It is the subscription of
//   the user's own sessions (`primary`), as the primary record of the other provider is. No token leaves this module.
// - Whether that login has to be renewed by a person is the hub's `need`, never a guess of the browser (owner rule
//   2026-12-10). The hub names it only in the summary of the subscriptions (source `program`), which is read for a
//   login that holds a token. Until it is there, and when it does not come, there is no verdict (`unchecked`), so a
//   refused login never shows as logged in. The summary also carries the hub's verdict on the record, which comes
//   before its need: one the hub does not verify is `unverifiable` (without a code: the hub names none) and is not
//   named by what it claims, as `programRow` of `subscriptions.ts` shows it.
// - Neither provider waits for the other: every row is handed on as soon as it is read (`Reading.onPart`), and a failure
//   stays where it is. A listed record or a summary that cannot be read is its row's (`unchecked`); where nobody can say
//   which subscriptions of a provider there are - its list, its one record or the keys cannot be read -, the rows of the
//   other one stay and the list says that it is not whole (`failed`).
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
import { PROGRAM_KIND, programEmail } from './addresses';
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
  /** Whether `items` are all of them as the last read found them: false while a read runs, the first one or a further
   *  one, and after a failure. */
  readonly whole: boolean;
  /** Why the subscriptions of a provider could not be read, null without a failure. */
  readonly failed: string | null;
}

/** Whether the read of `item` failed. A record whose author no log names yet was read: reading it again does not bring
 *  the log. */
const failedRead = (item: Subscription): boolean =>
  item.status === 'unchecked' && item.code !== null && item.code !== 'author_not_writer';

/** Why a listed subscription of `found` could not be read, null when none failed so far. */
export const unreadCode = (found: OwnManaged): string | null => found.items.find(failedRead)?.code ?? null;

/** What the summary names of the own login `id`, null when it names none. */
async function accountOf(context: RequestsContext, id: string, live: () => boolean): Promise<Account | null> {
  const summary = await loadSummary(context, [], null, context.now(), 'general', undefined, live, false);
  return summary.general!.accounts.find((item) => item.source === 'program' && item.key === id) ?? null;
}

/** The reading of a subscription as the list orders by it (`byRoom`), from its windows in the summary. */
function readingOf(account: Account | null): SubscriptionReading | null {
  if (account === null || account.measuredAt === null) return null;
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

/** The own `openai_subscription` login (module comment), no row without one. `onPart` gets it before its need is known,
 *  unless the page shows it already (`shown`). */
async function loadOwnProgram(
  context: RequestsContext,
  userId: string,
  identity: Identity,
  onPart: (rows: Rows) => void,
  shown: Rows,
  live: () => boolean,
): Promise<Rows> {
  const record = await fetchRecord(context, PROGRAM_KIND);
  if (record === null) return [];
  const keys = await ownKeys(context, userId, identity);
  const header = isRecord(record) && isRecord(record.header) ? record.header : {};
  const base = {
    id: textOr(header.id) ?? PROGRAM_KIND,
    program: 'openai' as const,
    primary: true,
    use: null,
    mailbox: null,
    reading: null,
  };
  let body: Record<string, unknown>;
  try {
    body = (await openRecord(context, PROGRAM_KIND, record, keys)).body as Record<string, unknown>;
  } catch (error) {
    const code = requestErrorCode(error);
    const { me, orgs } = context.store.getState();
    const known = meOrgs(me.profile).map((item) => item.org_id);
    // an author the logs do not name is no verdict while a log is missing (ADR-082 section 9.14)
    const open = code === 'author_not_writer' && logsIncomplete(orgs, known);
    return [{ ...base, name: null, note: null, email: null, status: open ? 'unchecked' : 'unverifiable', code }];
  }
  const named = { ...base, name: textOr(body.name), note: textOr(body.note), email: programEmail(body) };
  if (body.token === undefined) return [{ ...named, status: 'not_logged_in', code: null }];
  if (shown.length === 0) onPart([{ ...named, status: 'unchecked', code: null }]);
  let account: Account | null;
  try {
    account = await accountOf(context, base.id, live);
  } catch (error) {
    return [{ ...named, status: 'unchecked', code: requestErrorCode(error) }];
  }
  if (account?.verdict === 'unverifiable')
    return [{ ...base, name: null, note: null, email: null, status: 'unverifiable', code: null }];
  const blocked = (account?.program?.need?.blocker ?? null) !== null;
  return [{ ...named, reading: readingOf(account), status: blocked ? 'login_needed' : 'logged_in', code: null }];
}

const ONCE: Reading<OwnManaged> = { shown: null, onPart: () => undefined, live: () => true };

/** Every own subscription of both providers (module comment), most room first; `unauthorized` without an identity. */
export async function loadOwnManaged(
  context: RequestsContext,
  { shown, onPart, live }: Reading<OwnManaged> = ONCE,
): Promise<OwnManaged> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  // a row whose read failed before is read again: its failure is over until the next answer
  const shownOf = (program: Program): Rows =>
    (shown?.items ?? [])
      .filter((item) => programOf(item) === program)
      .map((item) => (failedRead(item) ? { ...item, code: null } : item));
  const rows: Record<Program, Rows> = { claude: shownOf('claude'), openai: shownOf('openai') };
  let failed: string | null = null;
  const found = (whole: boolean): OwnManaged => ({
    items: [...rows.claude, ...rows.openai].sort(byRoom),
    whole: whole && failed === null,
    failed,
  });
  // never whole before the read has ended: the rows of the read before stay, but nobody knows yet whether they still hold
  const part = () => onPart(found(false));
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
    read('openai', (onRows) =>
      both ? loadOwnProgram(context, userId, identity, onRows, rows.openai, live) : Promise.resolve([]),
    ),
  ]);
  return found(true);
}
