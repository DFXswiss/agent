// The part "Made on production by your agents" of the section "Connected agents" (ADR-5312 section 12): what the
// agents with full access of the signed-in person made with their own keys – the approval keys they registered, the
// deploy devices bound to them, the approvals of a release they gave and the signatures of a deploy they stored –,
// read from the Agent API alone (`core/agents/production.ts`). Every row names its agent and says that the agent
// acted for the person: it is never shown as the person's own gesture. An approval or a signature says whether it
// counts after the reader's own check of the verified log, and why not otherwise. Each kind shows its newest ten
// rows and says when there are more. The person acts from the row's menu: "Take over" makes a device theirs, so it
// no longer ends with the agent, and "Disconnect agent" opens the dialog that revokes the agent.
//
// A read that failed is shown with its own reason and "Try again": a hub that did not answer is never shown as a
// missing right.
import { type ReactNode, useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  type AgentKey,
  loadMade,
  type Made,
  type MadeApproval,
  type MadeDevice,
  type MadeSignature,
  type Standing,
  takeOver,
} from '../../../../core/agents/production';
import { exactTime } from '../../../../core/calm/time';
import '../../../../core/i18n/lazy/agents';
import { requestErrorCode } from '../../../../core/requests/client';
import type { AgentEntry } from '../../../../core/store/slices/agents';
import { OVERVIEW_LIMIT } from '../../../calm/Overview';
import { type Column, ResponsiveTable } from '../../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../../calm/RowMenu';
import { StateLabel } from '../../../calm/StateLabel';
import type { Tone } from '../../../calm/tone';
import { useI18n } from '../../../i18n';
import { targetsPath } from '../../../release/DeployTargetsSection';
import { PART, PART_TITLE } from '../../../screens/task/look';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';

/** The ring of a row's standing: it counts, it does not count, or nobody could check it yet. */
const STANDING_TONE: Readonly<Record<Standing, Tone>> = {
  counts: 'good',
  key_unknown: 'bad',
  agent_unproven: 'bad',
  log_unavailable: 'warn',
};

const LINK = 'text-blue-800 underline';
const SUB = 'text-xs font-normal text-gray-500';
const FAILED = 'flex flex-wrap items-center gap-2';
/** The characters of a request's ID a row shows; the whole ID is the cell's title. */
const SHORT = 12;

interface Rows {
  readonly made: Made | null;
  readonly code: string | null;
}

/** What the person's agents made, read again whenever `turn` changes; a failure keeps the rows read before. */
function useMade(turn: number): Rows {
  const { app } = useAppEnv();
  const [rows, setRows] = useState<Rows>({ made: null, code: null });
  useEffect(() => {
    let current = true;
    loadMade(app.tasks).then(
      (made) => {
        if (current) setRows({ made, code: null });
      },
      (error: unknown) => {
        if (current) setRows((before) => ({ made: before.made, code: requestErrorCode(error) }));
      },
    );
    return () => {
      current = false;
    };
  }, [app, turn]);
  return rows;
}

const NO_MORE = { devices: false, approvals: false, signatures: false } as const;
const keyOfKey = (row: AgentKey): string => row.agentId;
const keyOfDevice = (row: MadeDevice): string => row.targetId;
const keyOfApproval = (row: MadeApproval): string =>
  `${row.agentId}/${row.org}/${row.wg}/${row.number}/${row.requestId}`;
const keyOfSignature = (row: MadeSignature): string => `${row.agentId}/${row.targetId}/${row.requestId}`;

/** The rows of one kind as a card table: the newest ten, and a line that says when there are more; nothing without a
 *  row. */
function Kind<T>(props: {
  readonly kind: 'keys' | 'devices' | 'approvals' | 'signatures';
  readonly columns: readonly Column<T>[];
  readonly rows: readonly T[];
  /** Whether the hub has more rows of the kind than it answered. */
  readonly more: boolean;
  readonly getKey: (row: T) => string;
}) {
  const { kind, rows } = props;
  const { t } = useI18n();
  if (rows.length === 0) return null;
  const title = t(`agents.made.${kind}`);
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid={`agents.made.${kind}`}>
      <h4 className="text-xs font-semibold text-gray-700">{title}</h4>
      {/* the card table spans the card's width as the design's tables in a card do */}
      <div className="-mx-4 min-w-0">
        <ResponsiveTable
          label={title}
          columns={props.columns}
          rows={rows}
          limit={OVERVIEW_LIMIT}
          getKey={props.getKey}
          testId={`agents.made.${kind}.table`}
        />
      </div>
      {(props.more || rows.length > OVERVIEW_LIMIT) && (
        <p className={SUB} data-testid={`agents.made.${kind}.more`}>
          {t('agents.made.more', { count: String(OVERVIEW_LIMIT) })}
        </p>
      )}
    </div>
  );
}

export function Production(props: {
  /** The connected agents the section shows, for the names of the rows. */
  readonly entries: readonly AgentEntry[];
  /** Changes whenever the section reads its agents again. */
  readonly turn: number;
  readonly onDisconnect: (entry: AgentEntry) => void;
}) {
  const { entries, onDisconnect } = props;
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  const [again, setAgain] = useState(0);
  const [failure, setFailure] = useState<string | null>(null);
  const { made, code } = useMade(props.turn + again);
  const reload = useCallback(() => setAgain((value) => value + 1), []);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  const entryOf = (agentId: string) => entries.find((entry) => entry.agentId === agentId);
  const nameOf = (agentId: string) => entryOf(agentId)?.label?.name ?? t('agents.unknown');
  const by = (agentId: string): ReactNode => (
    <span className={SUB} data-testid="agents.made.by" data-agent={agentId}>
      {t('agents.made.by', { name: nameOf(agentId) })}
    </span>
  );
  const time = (at: string): ReactNode => <time dateTime={at}>{exactTime(Date.parse(at), { locale, timeZone })}</time>;
  const standing = (row: { readonly standing: Standing }): ReactNode => (
    <StateLabel
      label={t(`agents.made.standing.${row.standing}`)}
      tone={STANDING_TONE[row.standing]}
      code={row.standing}
      testId="agents.made.standing"
    />
  );
  const take = async (device: MadeDevice) => {
    setFailure(null);
    try {
      await takeOver(app.tasks, device);
    } catch (error) {
      setFailure(requestErrorCode(error));
    }
    reload();
  };
  const menu = (agentId: string, first: readonly RowMenuItem[] = []): ReactNode => {
    const entry = entryOf(agentId);
    const disconnect: RowMenuItem[] =
      entry === undefined
        ? []
        : [
            {
              id: 'disconnect',
              label: t('agents.made.disconnect'),
              danger: true,
              testId: 'agents.made.disconnect',
              onSelect: () => onDisconnect(entry),
            },
          ];
    const items = [...first, ...disconnect];
    return items.length === 0 ? null : <RowMenu name={nameOf(agentId)} testId="agents.made.menu" items={items} />;
  };
  const actions = <T extends { readonly agentId: string }>(first?: (row: T) => readonly RowMenuItem[]): Column<T> => ({
    id: 'menu',
    header: t('agents.col.actions'),
    kind: 'menu',
    cell: (row) => menu(row.agentId, first?.(row)),
  });

  const keys: Column<AgentKey>[] = [
    {
      id: 'key',
      header: t('agents.made.col.key'),
      kind: 'title',
      cell: (row) => (
        <span className="flex min-w-0 flex-col">
          <span className="break-all font-mono text-xs" title={row.line}>
            {row.fingerprint}
          </span>
          {by(row.agentId)}
        </span>
      ),
    },
    { id: 'at', header: t('agents.made.col.at'), kind: 'time', cell: (row) => time(row.createdAt) },
    actions(),
  ];
  const devices: Column<MadeDevice>[] = [
    {
      id: 'device',
      header: t('agents.made.col.device'),
      kind: 'title',
      cell: (row) => (
        <span className="flex min-w-0 flex-col">
          <Link className={LINK} to={targetsPath(row.org, row.wg)} title={row.targetId}>
            {t('agents.made.device', { id: row.targetId.slice(-SHORT) })}
          </Link>
          {by(row.agentId)}
        </span>
      ),
    },
    { id: 'at', header: t('agents.made.col.at'), kind: 'time', cell: (row) => time(row.createdAt) },
    actions((row) => [
      {
        id: 'take-over',
        label: t('agents.made.take-over'),
        testId: 'agents.made.take-over',
        onSelect: () => void take(row),
      },
    ]),
  ];
  const approvals: Column<MadeApproval>[] = [
    {
      id: 'release',
      header: t('agents.made.col.release'),
      kind: 'title',
      cell: (row) => (
        <span className="flex min-w-0 flex-col">
          <span title={row.requestId}>{t('agents.made.release', { number: String(row.number) })}</span>
          <span className={SUB}>{t(`agents.made.state.${row.state}`)}</span>
          {by(row.agentId)}
        </span>
      ),
    },
    { id: 'standing', header: t('agents.made.col.standing'), kind: 'status', cell: standing },
    { id: 'at', header: t('agents.made.col.at'), kind: 'time', cell: (row) => time(row.at) },
    actions(),
  ];
  const signatures: Column<MadeSignature>[] = [
    {
      id: 'request',
      header: t('agents.made.col.request'),
      kind: 'title',
      cell: (row) => (
        <span className="flex min-w-0 flex-col">
          <span title={row.requestId}>{t('agents.made.request', { id: row.requestId.slice(0, SHORT) })}</span>
          {by(row.agentId)}
        </span>
      ),
    },
    { id: 'standing', header: t('agents.made.col.standing'), kind: 'status', cell: standing },
    { id: 'at', header: t('agents.made.col.at'), kind: 'time', cell: (row) => time(row.at) },
    actions(),
  ];

  const agents = made?.agents ?? [];
  const more = made?.more ?? NO_MORE;
  const keyRows = agents.flatMap((agent) => (agent.key === null ? [] : [agent.key]));
  const deviceRows = agents.flatMap((agent) => agent.devices);
  const approvalRows = agents.flatMap((agent) => agent.approvals);
  const signatureRows = agents.flatMap((agent) => agent.signatures);
  const none = keyRows.length + deviceRows.length + approvalRows.length + signatureRows.length === 0;

  return (
    <section className={PART} data-testid="agents.made">
      <h3 className={PART_TITLE}>{t('agents.made.title')}</h3>
      <p className="text-sm text-gray-700">{t('agents.made.intro')}</p>
      {code !== null && (
        <div role="alert" className={FAILED} data-testid="agents.made.failed" data-code={code}>
          <span>{t('agents.made.failed', { reason: reason(code) })}</span>
          <button type="button" className="min-h-11 underline" onClick={reload} data-testid="agents.made.retry">
            {t('agents.retry')}
          </button>
        </div>
      )}
      {failure !== null && (
        <p role="alert" data-testid="agents.made.take-over.failed" data-code={failure}>
          {t('agents.made.take-over.failed', { reason: reason(failure) })}
        </p>
      )}
      {made === null && code === null && <p data-testid="agents.made.loading">{t('agents.made.loading')}</p>}
      {made !== null && none && <p data-testid="agents.made.none">{t('agents.made.none')}</p>}
      <Kind kind="keys" columns={keys} rows={keyRows} more={false} getKey={keyOfKey} />
      <Kind kind="devices" columns={devices} rows={deviceRows} more={more.devices} getKey={keyOfDevice} />
      <Kind kind="approvals" columns={approvals} rows={approvalRows} more={more.approvals} getKey={keyOfApproval} />
      <Kind
        kind="signatures"
        columns={signatures}
        rows={signatureRows}
        more={more.signatures}
        getKey={keyOfSignature}
      />
    </section>
  );
}
