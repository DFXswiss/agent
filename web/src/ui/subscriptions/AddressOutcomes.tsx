// What became of the page's own writes of the members' addresses (ADR-1892 section 6c, `writeAddresses` of
// `core/subscriptions/addresses.ts`), in two places and never as a list of records:
//
// - `AddressOutcomes`, above the subscriptions: one line per kind of outcome a person acts on - a record that did not
//   open here (`unreadable`), an organization whose current key the browser does not hold (`unwritable`), a refusal of
//   the hub with its reason (`failed`, one line per reason) - with how many records it concerns and the step that works.
//   The kinds are a closed set, so the summary has a handful of lines; it never shows more than `OVERVIEW_LIMIT` (calm
//   pages C3): the reasons of the hub beyond them are counted on one line. A stale write loads the page again instead
//   and a written one needs nothing: neither has a line.
// - `AddressNote`, on the subscription's own row, below its title, which already names the reason of an address the
//   reader cannot see: why the record's address was not stored for the members. The rows of "My subscriptions" read
//   it from `AddressNotes` (the page's own outcomes, by record ID); the section of an organization passes its own.
//
// Neither names an ID or an address: the row names the subscription.
import { createContext, useContext } from 'react';
import { formatNumber } from '../../core/i18n';
import type { AddressOutcome } from '../../core/subscriptions/addresses';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import '../../core/i18n/lazy/subscriptions';

/** An outcome a person acts on: neither written nor loaded again. */
export type AddressIssue =
  | { readonly id: string; readonly status: 'unreadable' | 'unwritable' }
  | Extract<AddressOutcome, { readonly status: 'failed' }>;

/** The outcomes a person acts on: neither written nor loaded again. */
export const addressIssues = (outcomes: readonly AddressOutcome[]): AddressIssue[] =>
  outcomes.filter((outcome): outcome is AddressIssue => outcome.status !== 'written' && outcome.status !== 'stale');

/** One line of the summary: a kind of outcome (a refusal with its reason; `code` null for the reasons counted
 *  together), and how many records it concerns. */
export interface IssueLine {
  readonly kind: AddressIssue['status'];
  readonly code: string | null;
  readonly count: number;
}

const KINDS: readonly AddressIssue['status'][] = ['unreadable', 'unwritable', 'failed'];

/** The lines of the summary (module comment): the kinds in a fixed order, the refusals by reason in the order they
 *  came; at most `OVERVIEW_LIMIT`, the reasons beyond them counted on one last line. */
export function issueLines(outcomes: readonly AddressOutcome[]): IssueLine[] {
  const counted = new Map<string, IssueLine>();
  for (const outcome of addressIssues(outcomes)) {
    const code = outcome.status === 'failed' ? outcome.code : null;
    const key = `${outcome.status}:${code ?? ''}`;
    const known = counted.get(key);
    counted.set(key, { kind: outcome.status, code, count: (known?.count ?? 0) + 1 });
  }
  const lines = [...counted.values()].sort((a, b) => KINDS.indexOf(a.kind) - KINDS.indexOf(b.kind));
  if (lines.length <= OVERVIEW_LIMIT) return lines;
  const kept = lines.slice(0, OVERVIEW_LIMIT - 1);
  const rest = lines.slice(OVERVIEW_LIMIT - 1).reduce((sum, line) => sum + line.count, 0);
  return [...kept, { kind: 'failed', code: null, count: rest }];
}

/** The summary above the subscriptions (module comment); nothing while no outcome needs a person. */
export function AddressOutcomes({
  outcomes,
  testId,
}: {
  readonly outcomes: readonly AddressOutcome[];
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const reason = useReason();
  const lines = issueLines(outcomes);
  if (lines.length === 0) return null;
  const text = (line: IssueLine): string => {
    const n = formatNumber(line.count, locale);
    if (line.kind !== 'failed') return t(`subscriptions.address.summary.${line.kind}`, { n });
    return line.code === null
      ? t('subscriptions.address.summary.failed-other', { n })
      : t('subscriptions.address.summary.failed', { n, reason: reason(line.code) });
  };
  return (
    <div className="flex flex-col gap-1 px-4 text-sm text-gray-700" role="status" data-testid={testId}>
      <p className="font-medium">{t('subscriptions.address.write.title')}</p>
      <ul className="flex flex-col gap-1 [overflow-wrap:anywhere]">
        {lines.map((line) => (
          <li
            key={`${line.kind}:${line.code ?? ''}`}
            data-testid={`${testId}.line`}
            data-kind={line.kind}
            data-count={line.count}
            {...(line.code !== null && { 'data-code': line.code })}
          >
            {text(line)}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The issues of the page's own writes by record ID (`AddressNote`); empty outside a page that writes. */
export const AddressNotes = createContext<ReadonlyMap<string, readonly AddressIssue[]>>(new Map());

/** The issues of `outcomes` by record ID, for `AddressNotes`. */
export function notesById(outcomes: readonly AddressOutcome[]): ReadonlyMap<string, readonly AddressIssue[]> {
  const notes = new Map<string, AddressIssue[]>();
  for (const issue of addressIssues(outcomes)) notes.set(issue.id, [...(notes.get(issue.id) ?? []), issue]);
  return notes;
}

/** On a subscription's own row: why its address was not stored for the members (module comment), from `issues`, else
 *  from the page's `AddressNotes`; nothing when it was. One record may be both `unwritable` in one organization and
 *  refused in another: one sentence each, in one line. */
export function AddressNote({
  id,
  issues,
  testId,
}: {
  readonly id: string;
  readonly issues?: readonly AddressIssue[];
  readonly testId: string;
}) {
  const { t } = useI18n();
  const reason = useReason();
  const page = useContext(AddressNotes);
  const found = issues ?? page.get(id) ?? [];
  if (found.length === 0) return null;
  const text = found
    .map((issue) =>
      issue.status === 'failed'
        ? t('subscriptions.address.row.failed', { reason: reason(issue.code) })
        : t(`subscriptions.address.row.${issue.status}`),
    )
    .join(' ');
  return (
    <span
      className="block text-sm font-normal text-red-800"
      data-testid={testId}
      data-record={id}
      data-status={found.map((issue) => issue.status).join(' ')}
    >
      {text}
    </span>
  );
}
