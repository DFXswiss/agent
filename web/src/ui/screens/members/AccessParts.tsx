// "Konten und Zugänge" (accounts and access) of the members page, for an admin (ADR-1811; `core/org/access.ts`): one
// summary above the member card and, in the member table itself, the figures of each person and its details on
// request - no second list (E-61) and a compact page (E-70). Every figure is the hub's.
//
// - `useAccess`: reads on entry, when the membership log changes, after a reconnect, when the page is shown again and
//   every `REFRESH_MS` while it is visible (`useFreshReload`), and every `COUNTING_MS` while the hub's job counts the
//   totals; a failed read shows its failure, never an earlier read as if it were current.
// - `AccessSummary`: the hub's totals as its job counted them, built from the calm blocks (C14, C6): `ReadState` for
//   loading and a failure, `Overview` with five figures - accounts (the roles as its hint), permanent access, sign-in
//   passkeys (a disc), connected agents (a square), valid browser sessions - and, closed until asked for (its
//   remainder), the split of the permanent access as an `aria-hidden` bar of theme tokens with its legend, the inactive
//   items and the organization's devices with the link to the devices page (why other members' times are private
//   stands behind the (i) of the card's title);
//   then the time of the count (relative, the exact time on request) and the hub's `counting` while a count runs. The
//   client decides no state of its own: whether the totals are current is the hub's `counting`.
// - `accessColumns`: the hub's figures of each person as one column of the member table, "permanent (passkeys +
//   agents) · sessions", one element per row (KOR-35); a member the hub did not send (a cut list) shows "–", a
//   disabled account says so.
// - `AccessDialog`: a person's details in a read-only dialog (the shared sheet, keyboard and screen reader), opened
//   from the row's menu so a row stays as light as the page's element budget needs (KOR-35): the figures in a
//   sentence, registration where the hub gives it, membership since, each numbered passkey and connected agent with its
//   kind and times, the valid browser sessions per passkey in a disclosure with the hub's count of the unlisted ones,
//   the inactive items. Both lists are card tables of `ResponsiveTable`; on a phone a time names its column itself. The workgroups stay in the row's own column (one presentation, E-61). Times are relative with the exact time on request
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
  type AccessTotals,
  loadAccess,
  type MemberAccessInfo,
} from '../../../core/org/access';
import { requestErrorCode } from '../../../core/requests/client';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { Card } from '../../calm/Card';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import { TimeLabel } from '../../calm/TimeLabel';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { type Figure, Overview } from '../../calm/Overview';
import { ReadState } from '../../calm/ReadState';
import { Dialog } from './Dialog';

/** How often a visible page reads the access again, and how soon while the hub's job counts the totals. */
export const REFRESH_MS = 60_000;
export const COUNTING_MS = 5_000;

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
  // while the hub's job counts the totals, the next read comes soon instead of in a minute - only while the page is
  // visible: a hidden page reads nothing, and its return reads at once (`useFreshReload`)
  useEffect(() => {
    if (!counting) return undefined;
    const timer = setTimeout(() => {
      if (document.visibilityState !== 'hidden') reload();
    }, COUNTING_MS);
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

/** The split of the permanent access, its legend in words (no count: the figures above give them), the inactive items,
 *  the organization's devices with the way to their details and why other members' times are private: the summary's
 *  detail, closed until asked for (C6). */
function SummaryDetail({ org, totals }: { readonly org: string; readonly totals: AccessTotals }) {
  const { t } = useI18n();
  const plural = useCountText();
  const { access, inactive, devices } = totals;
  const inactiveParts = [
    ...(inactive.passkeys > 0 ? [plural('members.accounts.inactive.passkeys', inactive.passkeys)] : []),
    ...(inactive.agents > 0 ? [plural('members.accounts.inactive.agents', inactive.agents)] : []),
  ];
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="members.accounts.detail">
      <div className="flex min-w-0 flex-col gap-2" data-testid="members.accounts.split">
        <div className="flex flex-wrap justify-between gap-2 text-sm">
          <span className="inline-flex items-center gap-2" data-testid="members.accounts.split.passkeys">
            <AccessMark kind="passkey" />
            {t('members.accounts.column.passkeys')}
          </span>
          <span className="inline-flex items-center gap-2" data-testid="members.accounts.split.agents">
            <AccessMark kind="agent" />
            {t('members.accounts.column.agents')}
          </span>
        </div>
        <SplitBar passkeys={access.passkeys} agents={access.agents} />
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
    </div>
  );
}

/** A figure's number with the mark of its kind (decorative; the label names the kind). */
function Marked({ kind, value }: { readonly kind: 'passkey' | 'agent'; readonly value: string }) {
  return (
    <span className="inline-flex items-center gap-2">
      <AccessMark kind={kind} />
      {value}
    </span>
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
  const totals = value?.totals ?? null;
  const number = (figure: number) => formatNumber(figure, locale);
  const figures: Figure[] =
    totals === null
      ? []
      : [
          {
            id: 'accounts',
            label: t('members.accounts.figure.accounts'),
            value: number(totals.accounts.total),
            hint: t('members.accounts.roles', {
              admins: plural('members.accounts.admins', totals.accounts.admins),
              members: plural('members.accounts.members', totals.accounts.members),
            }),
          },
          { id: 'permanent', label: t('members.accounts.permanent'), value: number(totals.access.permanent) },
          {
            id: 'passkeys',
            label: t('members.accounts.column.passkeys'),
            value: <Marked kind="passkey" value={number(totals.access.passkeys)} />,
          },
          {
            id: 'agents',
            label: t('members.accounts.column.agents'),
            value: <Marked kind="agent" value={number(totals.access.agents)} />,
          },
          { id: 'sessions', label: t('members.accounts.sessions'), value: number(totals.access.sessions) },
        ];
  return (
    <Card
      title={t('members.accounts.title')}
      info={
        <Info topic={t('members.accounts.title')} testId="members.accounts.info">
          {t('members.accounts.restricted.note')}
        </Info>
      }
      testId="members.accounts"
    >
      <div className="flex min-w-0 flex-col gap-3 p-4">
        <ReadState
          read={{ answer: value, error: read.error, reload: read.reload }}
          failed="members.accounts.failed"
          loading="members.accounts.loading"
          testId="members.accounts"
        />
        {value !== null && totals === null && (
          <p className={QUIET} role="status" data-testid="members.accounts.counting">
            {t('members.accounts.counting')}
          </p>
        )}
        {totals !== null && (
          <Overview
            figures={figures}
            remainder={{ label: t('members.accounts.more'), content: <SummaryDetail org={org} totals={totals} /> }}
            testId="members.accounts.overview"
          />
        )}
        {value?.truncated === true && (
          <p className={QUIET} data-testid="members.accounts.truncated">
            {t('members.accounts.truncated')}
          </p>
        )}
        {totals !== null && (
          <p
            className={`flex flex-wrap items-center gap-x-2 ${QUIET}`}
            data-testid="members.accounts.as-of"
            data-counting={String(value!.counting)}
          >
            <span>{t('members.accounts.as-of')}</span>
            <TimeLabel at={parseTime(totals.asOf)} now={now} testId="members.accounts.as-of.time" />
            {value!.counting && <span role="status">{t('members.accounts.recounting')}</span>}
          </p>
        )}
      </div>
    </Card>
  );
}

const UNKNOWN = '–';

/** The phone's label of the cell: a card table shows no head on a phone, so the cell names itself there by its own
 *  `data-label` (generated content, no element), as `ResponsiveTable` labels its stacked cells. */
const CELL_LABEL = 'max-md:before:mr-1 max-md:before:text-gray-600 max-md:before:content-[attr(data-label)]';

/** One member's figures in one cell: permanent (passkeys + agents) · sessions. One element per row, because up to 100
 *  rows stand on the page (KOR-35, ADR-086 section 1): four columns with their units and marks cost about 1,200
 *  elements and widened the table until its rows wrapped (ADR-1811 section 4). */
function AccessCell({ info }: { readonly info: MemberAccessInfo | undefined }) {
  const { t, locale } = useI18n();
  const label = t('members.accounts.column.access-short');
  if (info === undefined)
    return (
      <span className={CELL_LABEL} data-label={label} data-testid="members.item.permanent">
        {UNKNOWN}
      </span>
    );
  if (info.counts === null)
    return (
      <span
        className={`text-sm text-gray-600 ${CELL_LABEL}`}
        data-label={label}
        data-testid="members.item.permanent"
        data-disabled="true"
      >
        {t('members.accounts.disabled.short')}
      </span>
    );
  const { permanent, passkeys, agents, sessions } = info.counts;
  return (
    <span className={`whitespace-nowrap ${CELL_LABEL}`} data-label={label} data-testid="members.item.permanent">
      {t('members.accounts.cell', {
        permanent: formatNumber(permanent, locale),
        passkeys: formatNumber(passkeys, locale),
        agents: formatNumber(agents, locale),
        sessions: formatNumber(sessions, locale),
      })}
    </span>
  );
}

/** The figures of the member table (module comment), after the role: one column, ordered by the permanent access. */
export function accessColumns(t: (key: string) => string, overview: AccessOverview): readonly Column<MemberRow>[] {
  const info = (row: MemberRow) => overview.members.get(row.id);
  return [
    {
      id: 'access-permanent',
      header: t('members.accounts.column.access'),
      kind: 'num',
      sortable: true,
      sortValue: (row) => info(row)?.counts?.permanent ?? -1,
      cell: (row) => <AccessCell info={info(row)} />,
    },
  ];
}

function When({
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

/** A valid session of a member, under the passkey it signed in with. */
interface SessionRow {
  readonly key: string;
  readonly passkey: number;
  readonly startedAt: string | null;
  readonly expiresAt: string | null;
}

function Sessions({
  passkeys,
  total,
  unlisted,
  now,
  withheld,
}: {
  readonly passkeys: readonly AccessPasskey[];
  /** The hub's count of the member's valid sessions and of those beyond the listed ones. */
  readonly total: number;
  readonly unlisted: number;
  readonly now: number;
  readonly withheld: boolean;
}) {
  const { t } = useI18n();
  const plural = useCountText();
  if (total === 0) return <p className={QUIET}>{t('members.accounts.no-sessions')}</p>;
  const rows: SessionRow[] = passkeys.flatMap((passkey) =>
    passkey.sessionList.map((session, index) => ({
      key: `${passkey.number}-${index}`,
      passkey: passkey.number,
      startedAt: session.startedAt,
      expiresAt: session.expiresAt,
    })),
  );
  const start = t('members.accounts.session.start');
  const until = t('members.accounts.session.until');
  const columns: readonly Column<SessionRow>[] = [
    {
      id: 'sign-in',
      header: t('members.accounts.session.sign-in'),
      kind: 'title',
      cell: (row) => t('members.accounts.passkey', { number: String(row.passkey) }),
    },
    {
      id: 'start',
      header: start,
      kind: 'time',
      cell: (row) => (
        <TimeCell label={start}>
          <When at={row.startedAt} now={now} withheld={withheld} testId="members.accounts.detail.session.start" />
        </TimeCell>
      ),
    },
    {
      id: 'until',
      header: until,
      kind: 'time',
      cell: (row) => (
        <TimeCell label={until}>
          <When at={row.expiresAt} now={now} until withheld={withheld} testId="members.accounts.detail.session.until" />
        </TimeCell>
      ),
    },
  ];
  return (
    <Disclosure summary={plural('members.accounts.valid-sessions', total)} testId="members.accounts.detail.sessions">
      {/* every listed session: the hub lists at most 20 per passkey and counts the rest */}
      <ResponsiveTable
        label={plural('members.accounts.valid-sessions', total)}
        columns={columns}
        rows={rows}
        getKey={(row) => row.key}
        limit={rows.length}
        rowAttributes={() => ({ 'data-testid': 'members.accounts.detail.session' })}
        testId="members.accounts.detail.session-table"
      />
      {unlisted > 0 && (
        <p className={QUIET} data-testid="members.accounts.detail.sessions.more">
          {plural('members.accounts.sessions.more', unlisted)}
        </p>
      )}
    </Disclosure>
  );
}

/** A passkey or an agent of a member, numbered per member by the hub. */
interface EntryRow {
  readonly mark: 'passkey' | 'agent';
  readonly label: string;
  readonly sub: string;
  readonly setUp: string | null;
  readonly used: string | null;
}

/** The member's passkeys and agents in one card table: access, set up, last used. */
function Entries({
  rows,
  now,
  withheld,
}: {
  readonly rows: readonly EntryRow[];
  readonly now: number;
  readonly withheld: boolean;
}) {
  const { t } = useI18n();
  const setUp = t('members.accounts.entry.set-up');
  const used = t('members.accounts.entry.last-used');
  const columns: readonly Column<EntryRow>[] = [
    {
      id: 'access',
      header: t('members.accounts.entry.access'),
      kind: 'title',
      cell: (row) => (
        <span className="flex min-w-0 items-center gap-2">
          <AccessMark kind={row.mark} />
          <span className="min-w-0 break-words">
            {row.label}
            <span className="block text-xs font-normal text-gray-600">{row.sub}</span>
          </span>
        </span>
      ),
    },
    {
      id: 'set-up',
      header: setUp,
      kind: 'time',
      cell: (row) => (
        <TimeCell label={setUp}>
          <When at={row.setUp} now={now} withheld={withheld} testId={`members.accounts.detail.${row.mark}.set-up`} />
        </TimeCell>
      ),
    },
    {
      id: 'used',
      header: used,
      kind: 'time',
      cell: (row) => (
        <TimeCell label={used}>
          <When at={row.used} now={now} withheld={withheld} testId={`members.accounts.detail.${row.mark}.used`} />
        </TimeCell>
      ),
    },
  ];
  return (
    <ResponsiveTable
      label={t('members.accounts.permanent')}
      columns={columns}
      rows={rows}
      getKey={(row) => `${row.mark}-${row.label}`}
      limit={rows.length}
      rowAttributes={(row) => ({ 'data-testid': `members.accounts.detail.${row.mark}` })}
      testId="members.accounts.detail.entries"
    />
  );
}

/** The details of one member (module comment). */
function DetailBody({ info, now }: { readonly info: MemberAccessInfo; readonly now: number }) {
  const { t } = useI18n();
  const plural = useCountText();
  const counts = info.counts;
  const registeredRestricted = info.restricted.includes('registered_at');
  const withheld = info.restricted.includes('times');
  // the registration where the hub gives it, and when the member joined this organization (always given)
  const lines: ReactNode[] = [
    <span key="registered" data-testid="members.accounts.detail.registered">
      {registeredRestricted || info.registeredAt === null ? (
        t('members.accounts.registered.private')
      ) : (
        <>
          {t('members.accounts.registered')}{' '}
          <When at={info.registeredAt} now={now} withheld={false} testId="members.accounts.detail.registered.time" />
        </>
      )}
    </span>,
    <span key="joined" data-testid="members.accounts.detail.joined">
      {t('members.accounts.joined')}{' '}
      <When at={info.joinedAt} now={now} withheld={false} testId="members.accounts.detail.joined.time" />
    </span>,
  ];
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
      {/* a disabled account: the hub sends no figures (`counts` null) and no items */}
      {counts === null ? (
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
            <Entries
              now={now}
              withheld={withheld}
              rows={[
                ...info.passkeys.map((passkey): EntryRow => ({
                  mark: 'passkey',
                  label: t('members.accounts.passkey', { number: String(passkey.number) }),
                  sub: plural('members.accounts.session-count', passkey.sessions),
                  setUp: passkey.createdAt,
                  used: passkey.lastUsedAt,
                })),
                ...info.agents.map((agent): EntryRow => ({
                  mark: 'agent',
                  label: t('members.accounts.agent', { number: String(agent.number) }),
                  sub: t(`members.accounts.paired-${agent.kind}`),
                  setUp: agent.activatedAt ?? agent.createdAt,
                  used: agent.lastUsedAt,
                })),
              ]}
            />
          )}
          <Sessions
            passkeys={info.passkeys}
            total={counts.sessions}
            unlisted={info.sessionsUnlisted}
            now={now}
            withheld={withheld}
          />
          <p className={QUIET} data-testid="members.accounts.detail.inactive">
            {inactiveParts.length === 0
              ? t('members.accounts.inactive.none')
              : t('members.accounts.inactive', { list: inactiveParts.join(', ') })}
          </p>
        </>
      )}
      {withheld && <p className="text-xs text-gray-600">{t('members.accounts.private.why')}</p>}
    </div>
  );
}

/** A member's access in a read-only dialog, opened from its row's menu ("Show access"): the row itself holds only the
 *  hub's figures, so the page keeps its element budget (KOR-35); the dialog says the figures in a sentence first. */
export function AccessDialog({
  info,
  name,
  now,
  onClose,
}: {
  readonly info: MemberAccessInfo;
  readonly name: string;
  readonly now: number;
  readonly onClose: () => void;
}) {
  const { t } = useI18n();
  const plural = useCountText();
  const counts = info.counts;
  const summary =
    counts === null
      ? t('members.accounts.row.disabled', { name })
      : t('members.accounts.row', {
          name,
          permanent: plural('members.accounts.permanent-count', counts.permanent),
          passkeys: plural('members.accounts.passkeys', counts.passkeys),
          agents: plural('members.accounts.agents', counts.agents),
          sessions: plural('members.accounts.valid-sessions', counts.sessions),
        });
  return (
    <Dialog
      title={t('members.accounts.dialog.title', { name })}
      testId="members.accounts.dialog"
      dismiss={t('members.accounts.dialog.close')}
      onClose={onClose}
    >
      <p className="text-sm" data-testid="members.accounts.dialog.summary">
        {summary}
      </p>
      <DetailBody info={info} now={now} />
    </Dialog>
  );
}
