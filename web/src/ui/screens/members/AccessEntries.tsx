// The single passkeys, connected agents and valid browser sessions of one member (06-web.md section 7.1, ADR-1811), for
// an admin: the first ten of a list in the member's dialog (`EntryPreview`, with the hub's total and the way to all of
// them) and the columns both the dialog and the list page (`MemberAccessScreen.tsx`) lay their rows out from.
import { type ReactNode, useCallback, useMemo, useState } from 'react';
import { parseTime } from '../../../core/encoding/time';
import { formatNumber } from '../../../core/i18n';
import { type AccessEntry, type EntryKind, readEntries } from '../../../core/org/access';
import { PREVIEW } from '../../../core/org/pages';
import { Overview } from '../../calm/Overview';
import { type HubReadView, ReadState } from '../../calm/ReadState';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { memberAccessPath } from './paths';
import { usePagedList } from './usePagedList';

/** A count with its singular or plural text (`<key>.one`, `<key>.other`, `{count}` in the reader's locale). */
export function useCountText(): (key: string, value: number) => string {
  const { t, locale } = useI18n();
  return useCallback(
    (key: string, value: number) =>
      t(`${key}.${value === 1 ? 'one' : 'other'}`, { count: formatNumber(value, locale) }),
    [t, locale],
  );
}

const MARK = 'inline-block h-2.5 w-2.5 shrink-0';
const PASSKEY_MARK = `${MARK} rounded-full bg-theme-access-passkey`;
const AGENT_MARK = `${MARK} rounded-sm bg-theme-access-agent`;

/** The mark of a sign-in passkey (a disc) or an agent pairing (a square); decorative, the text names the kind. */
export function AccessMark({ kind }: { readonly kind: 'passkey' | 'agent' }) {
  return (
    <span
      className={kind === 'passkey' ? PASSKEY_MARK : AGENT_MARK}
      aria-hidden="true"
      data-testid={`members.accounts.mark.${kind}`}
    />
  );
}

export function When({
  at,
  now,
  testId,
  until = false,
  withheld,
}: {
  readonly at: string | null;
  readonly now: number;
  readonly testId: string;
  /** A validity: the time until it ends. */
  readonly until?: boolean;
  /** The hub withheld the member's times (`restricted` names `times`): a missing time is private. Otherwise a missing
   *  time is one that does not exist - an access never used. */
  readonly withheld: boolean;
}) {
  const { t } = useI18n();
  if (at === null && !withheld)
    return (
      <span className="text-sm text-gray-600" data-testid={testId} data-private="false">
        {t('members.accounts.never-used')}
      </span>
    );
  if (at === null)
    return (
      <span
        className="text-sm text-gray-600"
        title={t('members.accounts.private.why')}
        data-testid={testId}
        data-private="true"
      >
        {t('members.accounts.private')}
      </span>
    );
  // relative, with the exact local time on request by mouse, keyboard and touch (C7)
  return <TimeLabel at={parseTime(at)} variant={until ? 'until' : 'relative'} now={now} testId={testId} />;
}

/** A time cell of the dialog's tables: on a phone the card table shows no head, so the cell names its column itself;
 *  from `md` the column's head names it. */
function TimeCell({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <span className="inline-flex flex-wrap items-baseline gap-1">
      <span className="font-sans md:hidden">{label}</span>
      {children}
    </span>
  );
}

type Passkey = Extract<AccessEntry, { readonly kind: 'passkey' }>;
type Agent = Extract<AccessEntry, { readonly kind: 'agent' }>;
type Session = Extract<AccessEntry, { readonly kind: 'session' }>;

export const entryKey = (row: AccessEntry): string => row.place;
export const entryAttributes = (row: AccessEntry) => ({ 'data-testid': `members.accounts.detail.${row.kind}` });

/** One list of a member, page by page of `limit` rows, and its state as `ReadState` shows it. */
export function useEntries(org: string, user: string, kind: EntryKind, limit: number, active = true) {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  const read = useCallback(
    (before: string | null) => readEntries(app.tasks, { org, user, kind }, before, limit),
    [app, org, user, kind, limit],
  );
  const list = usePagedList(read, entryKey, turn, active);
  const reload = useCallback(() => setTurn((value) => value + 1), []);
  return { list, state: { answer: list.rows, error: list.code, reload } };
}

/** The words of an entry: what it is, and the line below it ('' for a session, which has none). */
export function useEntryWords() {
  const { t } = useI18n();
  const plural = useCountText();
  return useMemo(
    () => ({
      label: (row: AccessEntry): string =>
        row.kind === 'session'
          ? t('members.accounts.passkey', { number: String(row.passkey) })
          : t(`members.accounts.${row.kind}`, { number: String(row.number) }),
      sub: (row: AccessEntry): string => {
        if (row.kind === 'session') return '';
        return row.kind === 'passkey'
          ? plural('members.accounts.session-count', row.sessions)
          : t(`members.accounts.paired-${row.agent}`);
      },
    }),
    [t, plural],
  );
}

/** The columns of a list of `kind`: what it is, and its two times. Every row of such a list has this kind
 *  (`readEntries`), so the columns name the fields of its form. */
export function useEntryColumns(kind: EntryKind, now: number): readonly Column<AccessEntry>[] {
  const { t } = useI18n();
  const { label, sub } = useEntryWords();
  return useMemo(() => {
    const time = <T extends AccessEntry>(
      id: string,
      header: string,
      at: (row: T) => string | null,
      until = false,
    ): Column<T> => ({
      id,
      header,
      kind: 'time',
      cell: (row) => (
        <TimeCell label={header}>
          <When
            at={at(row)}
            now={now}
            until={until}
            withheld={row.withheld}
            testId={`members.accounts.detail.${kind}.${id}`}
          />
        </TimeCell>
      ),
    });
    if (kind === 'session') {
      const columns: readonly Column<Session>[] = [
        {
          id: 'sign-in',
          header: t('members.accounts.session.sign-in'),
          kind: 'title',
          cell: label,
        },
        time('start', t('members.accounts.session.start'), (row) => row.startedAt),
        time('until', t('members.accounts.session.until'), (row) => row.expiresAt, true),
      ];
      return columns as readonly Column<AccessEntry>[];
    }
    const setUp = (row: Passkey | Agent) => (row.kind === 'agent' ? (row.activatedAt ?? row.createdAt) : row.createdAt);
    const columns: readonly Column<Passkey | Agent>[] = [
      {
        id: 'access',
        header: t('members.accounts.entry.access'),
        kind: 'title',
        cell: (row) => (
          <span className="flex min-w-0 items-center gap-2">
            <AccessMark kind={row.kind} />
            <span className="min-w-0 break-words">
              {label(row)}
              <span className="block text-xs font-normal text-gray-600">{sub(row)}</span>
            </span>
          </span>
        ),
      },
      time('set-up', t('members.accounts.entry.set-up'), setUp),
      time('used', t('members.accounts.entry.last-used'), (row) => row.lastUsedAt),
    ];
    return columns as readonly Column<AccessEntry>[];
  }, [t, label, sub, kind, now]);
}

/** The reading or the failure of a list. */
export function EntriesState({ state }: { readonly state: HubReadView }) {
  return (
    <ReadState
      read={state}
      failed="members.accounts.failed"
      loading="members.accounts.loading"
      testId="members.accounts.entries"
    />
  );
}

/** The first ten of a list in the member's dialog, and the way to all of them. */
export function EntryPreview(props: {
  readonly org: string;
  readonly user: string;
  readonly kind: EntryKind;
  readonly now: number;
}) {
  const { org, user, kind, now } = props;
  const { t } = useI18n();
  const { list, state } = useEntries(org, user, kind, PREVIEW);
  const columns = useEntryColumns(kind, now);
  if (list.rows === null || list.code !== null) return <EntriesState state={state} />;
  return (
    <Overview
      total={list.total}
      more={list.more}
      allTo={memberAccessPath(org, user, kind)}
      testId={`members.accounts.${kind}s`}
    >
      <ResponsiveTable
        label={t(`members.accounts.kind.${kind}`)}
        columns={columns}
        rows={list.rows}
        getKey={entryKey}
        rowAttributes={entryAttributes}
        testId={`members.accounts.detail.${kind}-table`}
      />
    </Overview>
  );
}
