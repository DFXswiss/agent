// Every own subscription of the user of both providers as "Manage subscriptions" lists them (06-web.md section 8.2): one
// list with one shape, each item naming its provider (`programOf`).
//
// - The `claude_subscription` records: `loadSubscriptions` of `credentials/subscriptions.ts`.
// - The own `openai_subscription` login, while the hub has `multi_agent` on: its record (`GET
//   /v1/me/credentials/openai_subscription`), verified and opened here like every own record. It is the subscription of
//   the user's own sessions (`primary`), as the primary record of the other provider is. No token leaves this module.
// - Whether that login has to be renewed by a person is the hub's `need`, never a guess of the browser (owner rule
//   2026-12-10). The hub names it only in the summary of the subscriptions (source `program`), which is read for a
//   login that holds a token, for at most `SUMMARY_MS`. A summary that does not come gives no verdict (`unchecked`),
//   so a refused login never shows as logged in.
import { meOrgs } from '../account/session';
import { byRoom, loadSubscriptions, type Subscription, type SubscriptionReading } from '../credentials/subscriptions';
import { fetchRecord, openRecord, ownKeys } from '../credentials/records';
import { formatTime } from '../encoding/time';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import { multiAgentOn } from '../tasks/combination';
import { PROGRAM_KIND, programEmail } from './addresses';
import { type Account, loadSummary } from './summary';

/** How long the list waits for the summary, in ms. */
export const SUMMARY_MS = 5000;

/** What the summary names of the own login `id`: null when it names none, `unread` when the summary did not come. */
async function accountOf(context: RequestsContext, id: string): Promise<Account | 'unread' | null> {
  const until = context.now() + SUMMARY_MS;
  const live = () => context.now() < until;
  try {
    const summary = await loadSummary(context, [], null, context.now(), 'general', undefined, live, false);
    return summary.general!.accounts.find((item) => item.source === 'program' && item.key === id) ?? null;
  } catch {
    return 'unread';
  }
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

/** The own `openai_subscription` login (module comment), null without one. */
async function loadOwnProgram(context: RequestsContext): Promise<Subscription | null> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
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
  };
  const blank = { name: null, note: null, email: null, reading: null };
  let body: Record<string, unknown>;
  try {
    body = (await openRecord(context, PROGRAM_KIND, record, keys)).body as Record<string, unknown>;
  } catch (error) {
    const code = requestErrorCode(error);
    const { me, orgs } = context.store.getState();
    const known = meOrgs(me.profile).map((item) => item.org_id);
    // an author the logs do not name is no verdict while a log is missing (ADR-082 section 9.14)
    const open = code === 'author_not_writer' && logsIncomplete(orgs, known);
    return { ...base, ...blank, status: open ? 'unchecked' : 'unverifiable', code };
  }
  const words = { name: textOr(body.name), note: textOr(body.note), email: programEmail(body) };
  if (body.token === undefined) return { ...base, ...words, reading: null, status: 'not_logged_in', code: null };
  const account = await accountOf(context, base.id);
  if (account === 'unread') return { ...base, ...blank, status: 'unchecked', code: 'unavailable' };
  const blocked = (account?.program?.need?.blocker ?? null) !== null;
  return {
    ...base,
    ...words,
    reading: readingOf(account),
    status: blocked ? 'login_needed' : 'logged_in',
    code: null,
  };
}

/** Every own subscription of both providers (module comment), most room first. */
export async function loadOwnManaged(context: RequestsContext): Promise<Subscription[]> {
  const program = multiAgentOn(context.store.getState()) ? loadOwnProgram(context) : null;
  const [listed, own] = await Promise.all([loadSubscriptions(context), program]);
  return own === null ? listed : [...listed, own].sort(byRoom);
}
