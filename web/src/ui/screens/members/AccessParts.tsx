// "Konten und Zugänge" (accounts and access) of the members page, for an admin (ADR-1811; `core/org/access.ts`): one
// summary above the member card and, in the member table itself, the figures of each person and its details on
// request - no second list (E-61) and a compact page (E-70). Every figure is the hub's.
//
// - `useAccess`: reads on entry, when the membership log changes, after a reconnect, when the page is shown again and
//   every `REFRESH_MS` while it is visible (`useFreshReload`), and every `COUNTING_MS` while the hub's job counts the
//   totals; a failed read shows its failure, never an earlier read as if it were current.
// - `AccessSummary`: the hub's totals as its job counted them - the accounts and roles, the permanent access as one
//   number with its split into sign-in passkeys (a disc) and agent pairings (a square), a legend in words and an
//   `aria-hidden` bar of theme tokens, the valid browser sessions apart, the inactive items apart, the organization's
//   devices apart with the link to the devices page -, the time of the count (relative, the exact time on request),
//   "counting" before the first count and while a newer one runs, and "stale" for a count older than `STALE_MS`.
// - `accessColumns`: the hub's figures of each person as columns of the member table (passkeys, agent pairings,
//   permanent, sessions); a member the hub did not send (a cut list) shows "–", a disabled account says so.
// - `AccessDetail`: the disclosure of a row (`Disclosure`, keyboard and screen reader): registration where the hub
//   gives it, membership since, each numbered passkey and agent pairing with its kind and times, the valid browser
//   sessions per passkey in a nested disclosure with the hub's count of the unlisted ones, the inactive items. The
//   workgroups stay in the row's own column (one presentation, E-61). Times are relative with the exact time on request
//   (C7), a validity as the time until it ends; a time the hub withheld reads "private" with its reason, never a zero.
import { type ReactNode, useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { parseTime } from '../../../core/encoding/time';
import { formatNumber } from '../../../core/i18n';
import type { MemberRow } from '../../../core/org/members';
import {
  type AccessCounts,
  type AccessOverview,
  type AccessPasskey,
  loadAccess,
  type MemberAccessInfo,
} from '../../../core/org/access';
import { requestErrorCode } from '../../../core/requests/client';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Card } from '../../calm/Card';
import { Disclosure } from '../../calm/Disclosure';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Column } from '../../calm/ResponsiveTable';
import { useReason } from '../../settings/sections/github/reason';

/** How often a visible page reads the access again, how soon while the hub's job counts the totals, and when a count
 *  counts as stale. */
export const REFRESH_MS = 60_000;
export const COUNTING_MS = 5_000;
export const STALE_MS = 3 * REFRESH_MS;

export interface AccessRead {
  /** Null while the first read runs, after a failure and for a reader who is no admin. */
  readonly value: AccessOverview | null;
  /** The code of the last read's failure, null when it succeeded or runs. */
  readonly error: string | null;
  readonly loading: boolean;
  readonly reload: () => void;
}

/** The accounts and access of `org` for an admin (`enabled`); `version` changes when the membership log does. */
export function useAccess(org: string, enabled: boolean, version: unknown): AccessRead {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const [read, setRead] = useState<{
    readonly key: string;
    readonly value: AccessOverview | null;
    readonly error: string | null;
  } | null>(null);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  useFreshReload(app.store, reload, REFRESH_MS, { focus: true });
  useEffect(() => {
    if (!enabled) return undefined;
    let live = true;
    loadAccess(app.tasks, org).then(
      (value) => live && setRead({ key: org, value, error: null }),
      // a failed read shows its failure, never an earlier read as if it were current (owner rule 2026-12-10)
      (error: unknown) => live && setRead({ key: org, value: null, error: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, enabled, version, round]);
  const current = enabled && read !== null && read.key === org ? read : null;
  const counting = current?.value?.counting === true;
  // while the hub's job counts the totals, the next read comes soon instead of in a minute
  useEffect(() => {
    if (!counting) return undefined;
    const timer = setTimeout(reload, COUNTING_MS);
    return () => clearTimeout(timer);
  }, [counting, current, reload]);
  return { value: current?.value ?? null, error: current?.error ?? null, loading: enabled && current === null, reload };
}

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

const QUIET = 'text-sm text-gray-600';
const NUMBER = 'text-3xl font-semibold tabular-nums leading-tight text-gray-900';
const SPLIT_SEGMENTS = 24;

/** The split bar: as many segments of each kind as their share of `SPLIT_SEGMENTS`, at least one per kind that has any. */
function SplitBar({ passkeys, agents }: Pick<AccessCounts, 'passkeys' | 'agents'>) {
  const total = passkeys + agents;
  if (total === 0) return null;
  const shown = Math.min(total, SPLIT_SEGMENTS);
  let first = Math.round((passkeys / total) * shown);
  if (passkeys > 0 && first === 0) first = 1;
  if (agents > 0 && first === shown) first = shown - 1;
  return (
    <div className="flex h-3 min-w-0 gap-0.5" aria-hidden="true" data-testid="members.accounts.split.bar">
      {Array.from({ length: shown }, (_, index) => (
        <span
          key={index}
          className={`h-3 flex-1 ${index < first ? 'rounded-full bg-theme-access-passkey' : 'rounded-sm bg-theme-access-agent'}`}
        />
      ))}
    </div>
  );
}

function StateLine({ read }: { readonly read: AccessRead }) {
  const { t } = useI18n();
  const reason = useReason();
  if (read.error !== null)
    return (
      <div className="flex flex-wrap items-center gap-2 px-4 py-3" role="alert" data-testid="members.accounts.failed">
        <p className="text-sm text-red-800" data-code={read.error}>
          {t('members.accounts.failed', { reason: reason(read.error) })}
        </p>
        <button type="button" className="min-h-11 text-sm text-blue-800 underline" onClick={read.reload}>
          {t('members.accounts.retry')}
        </button>
      </div>
    );
  return (
    <p className={`px-4 py-3 ${QUIET}`} role="status" data-testid="members.accounts.loading">
      {t('members.accounts.loading')}
    </p>
  );
}

/** The summary above the member card (module comment); nothing for a reader who is no admin (`not_found`). */
export function AccessSummary({
  org,
  read,
  now,
}: {
  readonly org: string;
  readonly read: AccessRead;
  readonly now: number;
}) {
  const { t, locale } = useI18n();
  const plural = useCountText();
  if (read.error === 'not_found') return null;
  const value = read.value;
  if (value === null)
    return (
      <Card title={t('members.accounts.title')} testId="members.accounts">
        <StateLine read={read} />
      </Card>
    );
  const totals = value.totals;
  if (totals === null)
    return (
      <Card title={t('members.accounts.title')} testId="members.accounts">
        <p className={`px-4 py-3 ${QUIET}`} role="status" data-testid="members.accounts.counting">
          {t('members.accounts.counting')}
        </p>
      </Card>
    );
  const { accounts, access, inactive, devices } = totals;
  const asOf = parseTime(totals.asOf);
  const stale = now - asOf > STALE_MS;
  const meta = t('members.accounts.meta', {
    accounts: plural('members.accounts.count', accounts.total),
    admins: plural('members.accounts.admins', accounts.admins),
    members: plural('members.accounts.members', accounts.members),
  });
  const inactiveParts = [
    ...(inactive.passkeys > 0 ? [plural('members.accounts.inactive.passkeys', inactive.passkeys)] : []),
    ...(inactive.agents > 0 ? [plural('members.accounts.inactive.agents', inactive.agents)] : []),
  ];
  return (
    <Card title={t('members.accounts.title')} testId="members.accounts">
      <div className="flex min-w-0 flex-col gap-4 p-4">
        <p className={QUIET} data-testid="members.accounts.meta">
          {meta}
        </p>
        <div className="grid min-w-0 grid-cols-2 items-center gap-4 rounded-xl bg-gray-50 p-4 md:grid-cols-[auto_1fr_auto] md:gap-6">
          <div data-testid="members.accounts.permanent">
            <div className={NUMBER}>{formatNumber(access.permanent, locale)}</div>
            <div className="text-sm">{t('members.accounts.permanent')}</div>
          </div>
          <div
            className="col-span-2 row-start-2 flex min-w-0 flex-col gap-2 md:col-span-1 md:row-start-auto"
            data-testid="members.accounts.split"
          >
            <div className="flex flex-wrap justify-between gap-2 text-sm">
              <span className="inline-flex items-center gap-2" data-testid="members.accounts.split.passkeys">
                <AccessMark kind="passkey" />
                {plural('members.accounts.passkeys', access.passkeys)}
              </span>
              <span className="inline-flex items-center gap-2" data-testid="members.accounts.split.agents">
                <AccessMark kind="agent" />
                {plural('members.accounts.agents', access.agents)}
              </span>
            </div>
            <SplitBar passkeys={access.passkeys} agents={access.agents} />
          </div>
          <div className="border-l border-gray-200 pl-4 md:pl-6" data-testid="members.accounts.sessions">
            <div className={NUMBER}>{formatNumber(access.sessions, locale)}</div>
            <div className="text-sm">{t('members.accounts.sessions')}</div>
          </div>
        </div>
        <p className={QUIET} data-testid="members.accounts.inactive">
          {inactiveParts.length === 0
            ? t('members.accounts.inactive.none')
            : t('members.accounts.inactive', { list: inactiveParts.join(', ') })}
        </p>
        <p className={`flex flex-wrap items-center gap-x-3 ${QUIET}`} data-testid="members.accounts.devices">
          <span>
            {t('members.accounts.devices', {
              platform: plural('members.accounts.devices.platform', devices.platform),
              org: plural('members.accounts.devices.org', devices.org),
            })}
          </span>
          <Link
            className="inline-flex min-h-11 items-center text-blue-800 underline"
            to={`/o/${encodeURIComponent(org)}/devices`}
          >
            {t('members.accounts.devices.link')}
          </Link>
        </p>
        {value.truncated && (
          <p className={QUIET} data-testid="members.accounts.truncated">
            {t('members.accounts.truncated')}
          </p>
        )}
        <p
          className={`flex flex-wrap items-center gap-x-2 ${QUIET}`}
          data-testid="members.accounts.as-of"
          data-stale={String(stale)}
          data-counting={String(value.counting)}
        >
          <span>{t(stale ? 'members.accounts.stale' : 'members.accounts.as-of')}</span>
          <TimeLabel at={asOf} now={now} testId="members.accounts.as-of.time" />
          {value.counting && <span role="status">{t('members.accounts.recounting')}</span>}
        </p>
        <p className={QUIET}>{t('members.accounts.restricted.note')}</p>
      </div>
    </Card>
  );
}

const UNKNOWN = '–';

function CountCell({
  info,
  field,
  unit,
}: {
  readonly info: MemberAccessInfo | undefined;
  readonly field: keyof AccessCounts;
  readonly unit: string;
}) {
  const { t, locale } = useI18n();
  const plural = useCountText();
  if (info === undefined) return <span data-testid={`members.item.${field}`}>{UNKNOWN}</span>;
  if (info.counts === null)
    return (
      <span className="text-sm text-gray-600" data-testid={`members.item.${field}`} data-disabled="true">
        {t('members.accounts.disabled.short')}
      </span>
    );
  const value = info.counts[field];
  return (
    <span className="inline-flex items-center gap-1" data-testid={`members.item.${field}`}>
      {field === 'passkeys' && value > 0 && <AccessMark kind="passkey" />}
      {field === 'agents' && value > 0 && <AccessMark kind="agent" />}
      <span className={field === 'permanent' ? 'font-semibold' : undefined}>{formatNumber(value, locale)}</span>
      <span className="md:hidden">{plural(unit, value)}</span>
    </span>
  );
}

/** The figures of the member table (module comment), after the role. */
export function accessColumns(t: (key: string) => string, overview: AccessOverview): readonly Column<MemberRow>[] {
  const info = (row: MemberRow) => overview.members.get(row.id);
  const value = (row: MemberRow, field: keyof AccessCounts) => info(row)?.counts?.[field] ?? -1;
  const column = (field: keyof AccessCounts, unit: string): Column<MemberRow> => ({
    id: `access-${field}`,
    header: t(`members.accounts.column.${field}`),
    kind: 'num',
    sortable: true,
    sortValue: (row) => value(row, field),
    cell: (row) => <CountCell info={info(row)} field={field} unit={unit} />,
  });
  return [
    column('passkeys', 'members.accounts.unit.passkeys'),
    column('agents', 'members.accounts.unit.agents'),
    column('permanent', 'members.accounts.unit.permanent'),
    column('sessions', 'members.accounts.unit.sessions'),
  ];
}

function When({
  at,
  now,
  testId,
  until = false,
}: {
  readonly at: string | null;
  readonly now: number;
  readonly testId: string;
  /** A validity: the time until it ends. */
  readonly until?: boolean;
}) {
  const { t } = useI18n();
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

const ENTRY =
  'grid min-w-0 grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)] items-center gap-2 border-b border-gray-200 py-2 text-sm';
const ENTRY_HEAD = `${ENTRY} text-xs text-gray-600`;

function Sessions({
  passkeys,
  total,
  unlisted,
  now,
}: {
  readonly passkeys: readonly AccessPasskey[];
  /** The hub's count of the member's valid sessions and of those beyond the listed ones. */
  readonly total: number;
  readonly unlisted: number;
  readonly now: number;
}) {
  const { t } = useI18n();
  const plural = useCountText();
  if (total === 0) return <p className={QUIET}>{t('members.accounts.no-sessions')}</p>;
  return (
    <Disclosure summary={plural('members.accounts.valid-sessions', total)} testId="members.accounts.detail.sessions">
      <div className={ENTRY_HEAD} aria-hidden="true">
        <span>{t('members.accounts.session.sign-in')}</span>
        <span>{t('members.accounts.session.start')}</span>
        <span>{t('members.accounts.session.until')}</span>
      </div>
      <ul className="min-w-0">
        {passkeys.flatMap((passkey) =>
          passkey.sessionList.map((session, index) => (
            <li key={`${passkey.number}-${index}`} className={ENTRY} data-testid="members.accounts.detail.session">
              <span>{t('members.accounts.passkey', { number: String(passkey.number) })}</span>
              <span>
                <span className="sr-only">{t('members.accounts.session.start')}: </span>
                <When at={session.startedAt} now={now} testId="members.accounts.detail.session.start" />
              </span>
              <span>
                <span className="sr-only">{t('members.accounts.session.until')}: </span>
                <When at={session.expiresAt} now={now} until testId="members.accounts.detail.session.until" />
              </span>
            </li>
          )),
        )}
      </ul>
      {unlisted > 0 && (
        <p className={QUIET} data-testid="members.accounts.detail.sessions.more">
          {plural('members.accounts.sessions.more', unlisted)}
        </p>
      )}
    </Disclosure>
  );
}

function Entry({
  mark,
  label,
  sub,
  setUp,
  used,
  now,
}: {
  readonly mark: 'passkey' | 'agent';
  readonly label: string;
  readonly sub: string;
  readonly setUp: string | null;
  readonly used: string | null;
  readonly now: number;
}) {
  const { t } = useI18n();
  return (
    <li className={ENTRY} data-testid={`members.accounts.detail.${mark}`}>
      <span className="flex min-w-0 items-center gap-2">
        <AccessMark kind={mark} />
        <span className="min-w-0 break-words">
          {label}
          <span className="block text-xs text-gray-600">{sub}</span>
        </span>
      </span>
      <span>
        <span className="sr-only">{t('members.accounts.entry.set-up')}: </span>
        <When at={setUp} now={now} testId={`members.accounts.detail.${mark}.set-up`} />
      </span>
      <span>
        <span className="sr-only">{t('members.accounts.entry.last-used')}: </span>
        <When at={used} now={now} testId={`members.accounts.detail.${mark}.used`} />
      </span>
    </li>
  );
}

/** The details of one member (module comment). */
function DetailBody({ info, now }: { readonly info: MemberAccessInfo; readonly now: number }) {
  const { t } = useI18n();
  const plural = useCountText();
  const registeredRestricted = info.restricted.includes('registered_at');
  const lines: ReactNode[] = [];
  lines.push(
    <span key="registered" data-testid="members.accounts.detail.registered">
      {registeredRestricted || info.registeredAt === null ? (
        t('members.accounts.registered.private')
      ) : (
        <>
          {t('members.accounts.registered')}{' '}
          <When at={info.registeredAt} now={now} testId="members.accounts.detail.registered.time" />
        </>
      )}
    </span>,
  );
  if (info.joinedAt !== null)
    lines.push(
      <span key="joined" data-testid="members.accounts.detail.joined">
        {t('members.accounts.joined')}{' '}
        <When at={info.joinedAt} now={now} testId="members.accounts.detail.joined.time" />
      </span>,
    );
  const inactive = info.inactive;
  const inactiveParts =
    inactive === null
      ? []
      : [
          ...(inactive.passkeys > 0 ? [plural('members.accounts.inactive.passkeys', inactive.passkeys)] : []),
          ...(inactive.agents > 0 ? [plural('members.accounts.inactive.agents', inactive.agents)] : []),
        ];
  return (
    <div className="flex min-w-0 flex-col gap-2 rounded-lg bg-gray-50 p-3" data-testid="members.accounts.detail.body">
      <p className={`flex flex-wrap gap-x-4 gap-y-1 ${QUIET}`}>{lines}</p>
      {!info.enabled ? (
        <p className={QUIET} data-testid="members.accounts.detail.disabled">
          {t('members.accounts.disabled')}
        </p>
      ) : (
        <>
          {info.passkeys.length + info.agents.length === 0 ? (
            <p className={QUIET} data-testid="members.accounts.detail.none">
              {t('members.accounts.no-access')}
            </p>
          ) : (
            <>
              <div className={ENTRY_HEAD} aria-hidden="true">
                <span>{t('members.accounts.entry.access')}</span>
                <span>{t('members.accounts.entry.set-up')}</span>
                <span>{t('members.accounts.entry.last-used')}</span>
              </div>
              <ul className="min-w-0">
                {info.passkeys.map((passkey) => (
                  <Entry
                    key={`p${passkey.number}`}
                    mark="passkey"
                    label={t('members.accounts.passkey', { number: String(passkey.number) })}
                    sub={plural('members.accounts.session-count', passkey.sessions)}
                    setUp={passkey.createdAt}
                    used={passkey.lastUsedAt}
                    now={now}
                  />
                ))}
                {info.agents.map((agent) => (
                  <Entry
                    key={`a${agent.number}`}
                    mark="agent"
                    label={t('members.accounts.agent', { number: String(agent.number) })}
                    sub={t(`members.accounts.paired-${agent.kind}`)}
                    setUp={agent.activatedAt ?? agent.createdAt}
                    used={agent.lastUsedAt}
                    now={now}
                  />
                ))}
              </ul>
            </>
          )}
          <Sessions
            passkeys={info.passkeys}
            total={info.counts?.sessions ?? 0}
            unlisted={info.sessionsUnlisted}
            now={now}
          />
          <p className={QUIET} data-testid="members.accounts.detail.inactive">
            {inactiveParts.length === 0
              ? t('members.accounts.inactive.none')
              : t('members.accounts.inactive', { list: inactiveParts.join(', ') })}
          </p>
        </>
      )}
      {info.restricted.includes('times') && (
        <p className="text-xs text-gray-600">{t('members.accounts.private.why')}</p>
      )}
    </div>
  );
}

/** The disclosure of a member's access in its row (inline: the toggle beside the name, the detail on its own line). */
export function AccessDetail({
  info,
  name,
  now,
}: {
  readonly info: MemberAccessInfo | undefined;
  readonly name: string;
  readonly now: number;
}) {
  const { t } = useI18n();
  const plural = useCountText();
  if (info === undefined) return null;
  const counts = info.counts;
  const label =
    counts === null
      ? t('members.accounts.row.disabled', { name })
      : t('members.accounts.row', {
          name,
          permanent: plural('members.accounts.permanent-count', counts.permanent),
          passkeys: plural('members.accounts.passkeys', counts.passkeys),
          agents: plural('members.accounts.agents', counts.agents),
          sessions: plural('members.accounts.valid-sessions', counts.sessions),
        });
  // above the link of the name, which covers its whole row (`ROW_HIT`): the toggle and the details stay reachable
  return (
    <div className="relative z-10 min-w-0 basis-full" data-testid="members.item.keys">
      <Disclosure
        summary={
          <span className="text-sm font-normal text-gray-700">
            {t('members.accounts.details')}
            <span className="sr-only">: {label}</span>
          </span>
        }
        testId="members.item.access-detail"
      >
        <DetailBody info={info} now={now} />
      </Disclosure>
    </div>
  );
}
